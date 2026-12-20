//! One-shot writes and evaluation. Only claim reads share a worker.

use crate::config::Config;
use crate::security::READONLY_ERROR;
use serde_json::{json, Map, Value};
use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

pub const MISSING_PYTHON: &str =
    "Error: write tools need ZURVAN_PYTHON (an absolute interpreter path); run scripts/install_mcp_config.py --engine rust.";
/// `tool_zurvan_claim_add`'s own refusal text for an unsafe source, verbatim.
pub const CLAIM_SOURCE_ERROR: &str =
    "Error: Source path fails safety checks (e.g. no absolute paths, no ../, no raw/ without flag).";
pub const WRITE_TIMEOUT: Duration = Duration::from_secs(120);
pub const EVAL_TIMEOUT: Duration = Duration::from_secs(1800);
const PROGRESS_EVERY: Duration = Duration::from_secs(2);
/// How long a timed-out bridge gets after SIGTERM before SIGKILL: a write
/// killed outright can leave the ledger SUSPECT mid-operation.
const STOP_GRACE: Duration = Duration::from_secs(5);
/// How much of the bridge's stderr an error carries.
const STDERR_TAIL: usize = 2048;

/// SIGTERM, a grace period, then SIGKILL; always reaped.
fn stop(child: &mut std::process::Child) {
    // SAFETY: kill(2) with our own child's pid and a constant signal.
    unsafe {
        libc::kill(child.id() as libc::pid_t, libc::SIGTERM);
    }
    let asked = Instant::now();
    while asked.elapsed() < STOP_GRACE {
        if let Ok(Some(_)) = child.try_wait() {
            return;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    let _ = child.kill();
    let _ = child.wait();
}

/// Bridge tool name for an MCP tool, and whether it writes.
pub fn bridge_tool(mcp_name: &str) -> Option<(&'static str, bool)> {
    Some(match mcp_name {
        "zurvan_remember" => ("remember", true),
        "zurvan_decision_add" => ("decision_add", true),
        "zurvan_decision_set_project" => ("decision_set_project", true),
        "zurvan_decision_supersede" => ("decision_supersede", true),
        "zurvan_claim_add" => ("claim_add", true),
        "zurvan_claim_supersede" => ("claim_supersede", true),
        "zurvan_claim_retract" => ("claim_retract", true),
        "zurvan_claim_show" => ("claim_show", false),
        "zurvan_claim_history" => ("claim_history", false),
        "zurvan_question_add" => ("question_add", true),
        "zurvan_eval_search" => ("eval_search", false),
        "zurvan_validate_gold" => ("validate_gold", false),
        _ => return None,
    })
}

fn is_write(tool: &str) -> bool {
    matches!(
        tool,
        "remember"
            | "decision_add"
            | "decision_set_project"
            | "decision_supersede"
            | "claim_add"
            | "claim_supersede"
            | "claim_retract"
            | "question_add"
    )
}

/// Where and how the bridge runs. `code_root` holds `scripts/` (the build's
/// repo, or ZURVAN_CODE_ROOT); `store_root` is the store (ZURVAN_ROOT).
#[derive(Debug, Clone)]
pub struct BridgeEnv {
    pub python: Option<PathBuf>,
    pub code_root: PathBuf,
    pub store_root: PathBuf,
    pub readonly: bool,
    /// The client's own PYTHONPATH, kept after the code root.
    pub extra_pythonpath: Option<String>,
}

impl BridgeEnv {
    pub fn from_env(cfg: &Config) -> BridgeEnv {
        let python = std::env::var("ZURVAN_PYTHON").ok().filter(|p| !p.is_empty()).map(PathBuf::from).filter(|p| p.is_absolute());
        let code_root = std::env::var("ZURVAN_CODE_ROOT")
            .ok()
            .filter(|p| !p.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(env!("ZURVAN_BUILD_ROOT")));
        BridgeEnv {
            python,
            code_root,
            store_root: cfg.root.clone(),
            readonly: crate::config::readonly(),
            extra_pythonpath: std::env::var("PYTHONPATH").ok().filter(|p| !p.is_empty()),
        }
    }
}

/// Refusals and transport failures propagate independently of successful text.
pub fn call(
    env: &BridgeEnv,
    tool: &str,
    args: &Map<String, Value>,
    timeout: Duration,
    on_progress: &dyn Fn(u64, u64),
) -> Result<(String, Option<i64>), String> {
    // The read-only gate is checked HERE, before any process exists, with
    // the exact text Python's enforce_read_only returns.
    if is_write(tool) && env.readonly {
        return Err(READONLY_ERROR.to_string());
    }
    // Design §5: `claim_add` reads its `source` to verify the evidence, so the
    // source is held to the same allow-list as `zurvan_read_page`. Python
    // checks only `is_safe_path`, which let a claim copy `.git/config` or a
    // `sources/` document into a readable claim page (final review I1).
    // Z2: `claim_supersede` reads its `source` exactly like `claim_add`.
    if tool == "claim_add" || tool == "claim_supersede" {
        let source = args.get("source").and_then(Value::as_str).unwrap_or("");
        if !crate::security::is_readable_path(&env.store_root, source, crate::config::allow_raw()) {
            return Err(CLAIM_SOURCE_ERROR.to_string());
        }
    }
    let start = Instant::now();
    let mut worker = Worker::start(env, false)?;
    let reply = worker.exchange(tool, args, start, timeout, on_progress)?;
    decode(reply)
}

fn decode(reply: Value) -> Result<(String, Option<i64>), String> {
    if reply.get("ok") != Some(&Value::Bool(true)) {
        return Err(reply["error"].as_str().unwrap_or("unknown bridge error").into());
    }
    let text = reply["text"].as_str().ok_or("missing bridge text")?.to_owned();
    if reply["is_error"] == true {
        return Err(text);
    }
    Ok((text, reply["revision"].as_i64()))
}

#[derive(Default)]
pub struct ClaimReader(std::sync::Mutex<Option<Worker>>);

impl ClaimReader {
    pub fn call(
        &self,
        env: &BridgeEnv,
        tool: &str,
        args: &Map<String, Value>,
        timeout: Duration,
        progress: &dyn Fn(u64, u64),
    ) -> Result<(String, Option<i64>), String> {
        if !matches!(tool, "claim_show" | "claim_history") {
            return Err(READONLY_ERROR.into());
        }
        let start = Instant::now();
        let mut slot = loop {
            if start.elapsed() >= timeout {
                return Err("claim reader queue timed out".into());
            }
            match self.0.try_lock() {
                Ok(guard) => break guard,
                Err(std::sync::TryLockError::Poisoned(_)) => return Err("claim reader unavailable".into()),
                Err(_) => std::thread::sleep(Duration::from_millis(2)),
            }
        };
        // Take ownership for the exchange. A broken stream is discarded, so
        // the next request cannot receive a late response to a previous call.
        let mut worker = match slot.take() {
            Some(mut w) => match w.child.try_wait().map_err(|e| e.to_string())? {
                None => w,
                Some(_) => Worker::start(env, true)?,
            },
            _ => Worker::start(env, true)?,
        };
        let reply = worker.exchange(tool, args, start, timeout, progress)?;
        *slot = Some(worker);
        decode(reply)
    }
}

struct Worker {
    child: std::process::Child,
    persistent: bool,
}

impl Drop for Worker {
    fn drop(&mut self) {
        if !matches!(self.child.try_wait(), Ok(Some(_))) {
            stop(&mut self.child);
        }
    }
}

fn nonblocking(pipe: &impl std::os::fd::AsRawFd) -> Result<(), String> {
    let fd = pipe.as_raw_fd();
    // SAFETY: fd belongs to the borrowed parent end of our private pipe.
    unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFL);
        if flags < 0 || libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK) < 0 {
            return Err(std::io::Error::last_os_error().to_string());
        }
    }
    Ok(())
}

fn ready<T>(op: std::io::Result<T>) -> Result<Option<T>, String> {
    match op {
        Ok(value) => Ok(Some(value)),
        Err(e) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted) => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

impl Worker {
    fn start(env: &BridgeEnv, persistent: bool) -> Result<Self, String> {
        let python = env.python.as_ref().ok_or(MISSING_PYTHON)?;
        // Inherit cwd for decision project attribution. Preserve the client's
        // Python modules after our own checkout.
        let code = env.code_root.display().to_string();
        let pythonpath = match env.extra_pythonpath.as_deref() {
            Some(extra) if extra != code => format!("{code}:{extra}"),
            _ => code,
        };
        let mut command = Command::new(python);
        command.arg(env.code_root.join("scripts/mcp_bridge.py"));
        if persistent {
            command.arg("--claim-reader");
        }
        let child = command
            .env("PYTHONPATH", pythonpath)
            .env("ZURVAN_ROOT", &env.store_root)
            .env("ZURVAN_MCP_READONLY", if persistent || env.readonly { "1" } else { "0" })
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("cannot start the Python bridge ({}): {e}", python.display()))?;
        let worker = Self { child, persistent };
        nonblocking(worker.child.stdin.as_ref().unwrap())?;
        nonblocking(worker.child.stdout.as_ref().unwrap())?;
        nonblocking(worker.child.stderr.as_ref().unwrap())?;
        Ok(worker)
    }

    fn exchange(
        &mut self,
        tool: &str,
        args: &Map<String, Value>,
        start: Instant,
        timeout: Duration,
        on_progress: &dyn Fn(u64, u64),
    ) -> Result<Value, String> {
        let child = &mut self.child;
        let mut request = json!({"tool":tool,"args":args}).to_string();
        request.push('\n');
        let mut written = 0;
        let mut out = Vec::new();
        let mut tail = Vec::new();
        let mut buf = [0u8; 32768];
        let mut last_tick = start;
        // Pump all three pipes together under one deadline. No blocking input
        // write or reader join can outlive a child that handed off an fd.
        loop {
            if start.elapsed() >= timeout {
                return Err(format!("the Python bridge timed out after {} s", timeout.as_secs_f64()));
            }
            if last_tick.elapsed() >= PROGRESS_EVERY {
                on_progress(start.elapsed().as_secs(), timeout.as_secs());
                last_tick = Instant::now();
            }
            let mut busy = false;
            if let Some(input) = child.stdin.as_mut().filter(|_| written < request.len()) {
                match input.write(&request.as_bytes()[written..]) {
                    Err(e) if e.kind() == std::io::ErrorKind::BrokenPipe => {
                        child.stdin.take();
                    }
                    result => {
                        let n = ready(result)?.unwrap_or(0);
                        written += n;
                        busy = n > 0;
                        if !self.persistent && written == request.len() {
                            child.stdin.take();
                        }
                    }
                }
            }
            let stderr = ready(child.stderr.as_mut().unwrap().read(&mut buf))?;
            if let Some(n) = stderr {
                tail.extend_from_slice(&buf[..n]);
                tail.drain(..tail.len().saturating_sub(STDERR_TAIL));
                busy |= n > 0;
            }
            let stdout = ready(child.stdout.as_mut().unwrap().read(&mut buf))?;
            if let Some(n) = stdout {
                if out.len() + n > 16 * 1024 * 1024 {
                    return Err("bridge reply too large".into());
                }
                out.extend_from_slice(&buf[..n]);
                busy |= n > 0;
            }
            if self.persistent && written == request.len() && out.last() == Some(&b'\n') {
                break;
            }
            if stdout == Some(0) && stderr == Some(0) {
                if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
                    if !status.success() || written < request.len() || self.persistent || out.is_empty() {
                        return Err(format!("the Python bridge exited ({status}): {}", String::from_utf8_lossy(&tail).trim()));
                    }
                    break;
                }
            }
            if !busy {
                std::thread::sleep(Duration::from_millis(1));
            }
        }
        serde_json::from_slice(&out).map_err(|e| format!("the Python bridge wrote a bad reply ({e})"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Map, Value};
    use std::time::Duration;

    /// A fake bridge: `sh` runs `scripts/mcp_bridge.py` as a shell script.
    fn fake(body: &str) -> (tempfile::TempDir, BridgeEnv) {
        let dir = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(dir.path().join("scripts")).unwrap();
        std::fs::write(dir.path().join("scripts/mcp_bridge.py"), body).unwrap();
        let env = BridgeEnv {
            python: Some("/bin/sh".into()),
            code_root: dir.path().to_path_buf(),
            store_root: dir.path().to_path_buf(),
            readonly: false,
            extra_pythonpath: None,
        };
        (dir, env)
    }

    fn args(v: Value) -> Map<String, Value> {
        v.as_object().unwrap().clone()
    }

    #[test]
    fn readonly_gate_never_spawns() {
        let env = BridgeEnv {
            python: Some("/bin/false".into()),
            code_root: "/nonexistent".into(),
            store_root: "/nonexistent".into(),
            readonly: true,
            extra_pythonpath: None,
        };
        let text = call(&env, "decision_add", &args(json!({"title": "T"})), Duration::from_secs(5), &|_, _| {}).unwrap_err();
        assert_eq!(text, READONLY_ERROR);
    }

    #[test]
    fn eval_tools_are_not_gated_by_read_only() {
        // printf '%s', not echo: sh's echo would turn the JSON's \n into a real newline.
        let (_d, mut env) = fake("cat >/dev/null; printf '%s\\n' '{\"ok\": true, \"text\": \"Evaluates the Python reference retriever, not this server.\\nok\", \"revision\": null}'");
        env.readonly = true;
        let (text, rev) = call(&env, "validate_gold", &Map::new(), Duration::from_secs(10), &|_, _| {}).unwrap();
        assert!(text.starts_with("Evaluates the Python reference retriever"));
        assert_eq!(rev, None);
    }

    #[test]
    fn missing_python_message() {
        let env =
            BridgeEnv { python: None, code_root: "/x".into(), store_root: "/x".into(), readonly: false, extra_pythonpath: None };
        let text = call(&env, "remember", &Map::new(), Duration::from_secs(5), &|_, _| {}).unwrap_err();
        assert_eq!(text, MISSING_PYTHON);
        assert!(text.starts_with("Error"), "flagged isError by the A5 rule");
    }

    #[test]
    fn round_trip_reads_the_one_json_line() {
        let (_d, env) = fake("cat >/dev/null; echo 'noise on stderr' 1>&2; echo '{\"ok\": true, \"text\": \"Decision added successfully (project: zurvan): T\", \"revision\": 9}'");
        let out = call(&env, "decision_add", &args(json!({"title": "T"})), Duration::from_secs(10), &|_, _| {}).unwrap();
        assert_eq!(out, ("Decision added successfully (project: zurvan): T".to_string(), Some(9)));
    }

    #[test]
    fn request_reaches_the_bridge_on_stdin() {
        let (dir, env) =
            fake("cat > \"$(dirname \"$0\")/request.json\"; echo '{\"ok\": true, \"text\": \"done\", \"revision\": 3}'");
        call(&env, "question_add", &args(json!({"question": "q?"})), Duration::from_secs(10), &|_, _| {}).unwrap();
        let req: Value =
            serde_json::from_str(&std::fs::read_to_string(dir.path().join("scripts/request.json")).unwrap()).unwrap();
        assert_eq!(req, json!({"tool": "question_add", "args": {"question": "q?"}}));
    }

    /// Security review 2026-10-19: `decision_add` without `project=` stamps
    /// the subject from the WORKING DIRECTORY's registered project, which gates
    /// publication. The bridge must run where the server runs, never in the
    /// code checkout (a registered, public project).
    #[test]
    fn bridge_runs_in_the_servers_working_directory() {
        let (dir, env) = fake("cat >/dev/null; printf '{\"ok\": true, \"text\": \"%s\", \"revision\": null}\\n' \"$(pwd -P)\"");
        let (cwd, _) = call(&env, "decision_add", &Map::new(), Duration::from_secs(10), &|_, _| {}).unwrap();
        let here = std::env::current_dir().unwrap().canonicalize().unwrap();
        assert_eq!(std::path::PathBuf::from(&cwd), here);
        assert_ne!(std::path::PathBuf::from(&cwd), dir.path().canonicalize().unwrap(), "not the code root");
    }

    /// Final review 2026-10-19 (I1): design §5 applies the read allow-list to
    /// `zurvan_claim_add`'s `source`. Python checks only `is_safe_path`, so a
    /// claim quoting `.git/config` or `sources/` succeeded, copied the secret
    /// into a readable claim page, and made success-vs-failure a guess oracle.
    #[test]
    fn claim_add_source_is_allow_listed() {
        let (dir, env) =
            fake("cat >/dev/null; echo '{\"ok\": true, \"text\": \"Claim added successfully: leak\", \"revision\": 1}'");
        for (p, body) in [(".git/config", "SECRET"), ("sources/legal.md", "SECRET"), ("wiki/a.md", "ok")] {
            let f = dir.path().join(p);
            std::fs::create_dir_all(f.parent().unwrap()).unwrap();
            std::fs::write(f, body).unwrap();
        }
        for refused in [".git/config", "sources/legal.md", "wiki/traces/x.md", "../x", "/etc/passwd"] {
            let a = args(json!({"text": "leak", "source": refused, "evidence": "SECRET"}));
            let text = call(&env, "claim_add", &a, Duration::from_secs(10), &|_, _| {}).unwrap_err();
            assert_eq!(text, CLAIM_SOURCE_ERROR, "{refused}");
        }
        let a = args(json!({"text": "leak", "source": "wiki/a.md", "evidence": "ok"}));
        let (text, _) = call(&env, "claim_add", &a, Duration::from_secs(10), &|_, _| {}).unwrap();
        assert_eq!(text, "Claim added successfully: leak", "an allowed source still reaches Python");
    }

    /// Z2: the claim ledger tools are bridged to Python; supersede and retract
    /// write (read-only gate), show and history read.
    #[test]
    fn z2_claim_tools_are_bridged() {
        assert_eq!(bridge_tool("zurvan_claim_supersede"), Some(("claim_supersede", true)));
        assert_eq!(bridge_tool("zurvan_claim_retract"), Some(("claim_retract", true)));
        assert_eq!(bridge_tool("zurvan_decision_supersede"), Some(("decision_supersede", true)));
        assert!(is_write("decision_supersede"));
        assert_eq!(bridge_tool("zurvan_claim_show"), Some(("claim_show", false)));
        assert_eq!(bridge_tool("zurvan_claim_history"), Some(("claim_history", false)));
        assert!(is_write("claim_supersede") && is_write("claim_retract"));
        assert!(!is_write("claim_show") && !is_write("claim_history"));
    }

    /// Z2: `zurvan_claim_supersede`'s `source` is held to the same allow-list.
    #[test]
    fn claim_supersede_source_is_allow_listed() {
        let (dir, env) = fake("cat >/dev/null; echo '{\"ok\": true, \"text\": \"Claim superseded: a -> b\", \"revision\": 1}'");
        std::fs::create_dir_all(dir.path().join(".git")).unwrap();
        std::fs::write(dir.path().join(".git/config"), "SECRET").unwrap();
        for refused in [".git/config", "../x", "/etc/passwd", "wiki/traces/x.md"] {
            let a = args(json!({"old_claim_id": "clm_0000000000000000", "text": "t", "source": refused,
                                "evidence": "SECRET", "reason": "r"}));
            let text = call(&env, "claim_supersede", &a, Duration::from_secs(10), &|_, _| {}).unwrap_err();
            assert_eq!(text, CLAIM_SOURCE_ERROR, "{refused}");
        }
    }

    #[test]
    fn claim_add_read_only_error_comes_before_the_source_check() {
        let env = BridgeEnv {
            python: Some("/bin/false".into()),
            code_root: "/nonexistent".into(),
            store_root: "/nonexistent".into(),
            readonly: true,
            extra_pythonpath: None,
        };
        let a = args(json!({"source": ".git/config"}));
        let text = call(&env, "claim_add", &a, Duration::from_secs(5), &|_, _| {}).unwrap_err();
        assert_eq!(text, crate::security::READONLY_ERROR, "Python's decorator order: read-only first");
    }

    #[test]
    fn error_reply_and_timeout_are_errors() {
        let (_d, env) = fake("cat >/dev/null; echo '{\"ok\": false, \"error\": \"ValueError: nope\"}'");
        assert_eq!(call(&env, "remember", &Map::new(), Duration::from_secs(10), &|_, _| {}).unwrap_err(), "ValueError: nope");
        let (_d2, slow) = fake("sleep 5");
        let e = call(&slow, "remember", &Map::new(), Duration::from_millis(300), &|_, _| {}).unwrap_err();
        assert!(e.contains("timed out"), "{e}");
    }

    /// Final review minor 3: a timed-out write was SIGKILLed, which can leave
    /// the ledger SUSPECT mid-operation. It now gets SIGTERM and a grace period.
    #[test]
    fn timeout_asks_the_child_to_stop_before_killing_it() {
        let (dir, env) =
            fake("trap 'echo stopped > \"$(dirname \"$0\")/term\"; exit 0' TERM; cat >/dev/null; while :; do sleep 0.05; done");
        let e = call(&env, "remember", &Map::new(), Duration::from_millis(300), &|_, _| {}).unwrap_err();
        assert!(e.contains("timed out"), "{e}");
        assert!(dir.path().join("scripts/term").exists(), "SIGTERM first, so a write can finish its ledger step");
    }

    #[test]
    fn a_failed_bridge_reports_its_stderr_tail() {
        let (_d, env) = fake("cat >/dev/null; echo 'ModuleNotFoundError: No module named yaml' >&2; exit 1");
        let e = call(&env, "remember", &Map::new(), Duration::from_secs(10), &|_, _| {}).unwrap_err();
        assert!(e.contains("No module named yaml"), "{e}");
        assert!(e.contains("exit status: 1") || e.contains("exit code: 1"), "{e}");
    }

    #[test]
    fn a_bridge_that_exits_before_reading_is_an_error_naming_its_status() {
        let (_d, env) = fake("exit 3");
        let big = args(json!({"body": "x".repeat(4 << 20)}));
        let e = call(&env, "remember", &big, Duration::from_secs(10), &|_, _| {}).unwrap_err();
        assert!(e.contains("exit status: 3") || e.contains("exit code: 3"), "{e}");
    }

    #[test]
    fn pythonpath_is_prefixed_not_replaced() {
        let (dir, mut env) =
            fake("cat >/dev/null; printf '{\"ok\": true, \"text\": \"%s\", \"revision\": null}\\n' \"$PYTHONPATH\"");
        env.extra_pythonpath = Some("/opt/site-extra".into());
        let (text, _) = call(&env, "remember", &Map::new(), Duration::from_secs(10), &|_, _| {}).unwrap();
        assert_eq!(text, format!("{}:/opt/site-extra", dir.path().display()));
    }

    #[test]
    fn timeout_includes_stalled_stdin_and_inherited_pipes() {
        for body in ["exec sleep 3", "cat >/dev/null; sleep 3 & exit 0"] {
            let (_d, env) = fake(body);
            let a = args(json!({"body": "x".repeat(2_000_000)}));
            let start = Instant::now();
            let e = call(&env, "remember", &a, Duration::from_millis(300), &|_, _| {}).unwrap_err();
            assert!(e.contains("timed out"), "{e}");
            assert!(start.elapsed() < Duration::from_secs(2));
        }
    }

    #[test]
    fn claim_reader_reuses_only_reads_and_recovers_from_failure() {
        let (dir, env) = fake(
            r#"
            test "$1" = --claim-reader && test "$ZURVAN_MCP_READONLY" = 1 || exit 1
            while read -r req; do
              printf '{"ok":true,"text":"%s"}\n' "$$"
            done
        "#,
        );
        let reader = ClaimReader::default();
        let run = |tool| reader.call(&env, tool, &Map::new(), Duration::from_secs(3), &|_, _| {});
        assert_eq!(run("claim_add").unwrap_err(), READONLY_ERROR);
        let first = run("claim_show").unwrap();
        assert_eq!(run("claim_history").unwrap(), first);
        let script = dir.path().join("scripts/mcp_bridge.py");
        reader.0.lock().unwrap().take();
        std::fs::write(&script, "exit 2").unwrap();
        assert!(run("claim_show").is_err());
        std::fs::write(&script, r#"read -r req; echo '{"ok":true,"text":"fresh"}'"#).unwrap();
        assert_eq!(run("claim_history").unwrap().0, "fresh");
    }

    #[test]
    fn oversized_reply_is_refused() {
        let (_dir, env) = fake("cat >/dev/null; head -c 17000000 /dev/zero");
        let error = call(&env, "remember", &Map::new(), Duration::from_secs(10), &|_, _| {}).unwrap_err();
        assert!(error.contains("too large"));
    }
}
