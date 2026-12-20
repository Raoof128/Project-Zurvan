//! `zurvan_read_page`, the resources and the prompts — ports of
//! `scripts/mcp_tools.tool_zurvan_read_page` and `scripts/mcp_resources.py`,
//! with the read allow-list of design §5 in front of every file read.

use crate::config::{allow_raw, Config};
use crate::security::{is_readable_path, open_target, unsafe_path_error, Refusal};
use crate::text::{read_universal, ReadError};
use std::path::Path;

/// A page larger than this is delivered in slices rather than refused.
pub const PAGE_SLICE_CHARS: usize = 24_000;
/// `resource_file` refuses files above this many BYTES (Python `os.path.getsize`).
pub const RESOURCE_FILE_MAX_BYTES: u64 = 256 * 1024;

fn not_found(path: &str) -> String {
    format!("Error: File {path} not found. Locate it with zurvan_search first.")
}

fn read_error(cfg: &Config, path: &str, e: ReadError) -> String {
    match e {
        ReadError::Binary => "Error: File appears to be binary.".to_string(),
        ReadError::NotFound => not_found(path),
        ReadError::IsDir => format!("Error reading file: [Errno 21] Is a directory: '{}'", cfg.root.join(path).display()),
        ReadError::Io(msg) => format!("Error reading file: {msg}"),
    }
}

/// The checked, canonical file to open, or the Python-shaped error text.
fn checked(cfg: &Config, path: &str) -> Result<std::path::PathBuf, String> {
    if !is_readable_path(&cfg.root, path, allow_raw()) {
        return Err(unsafe_path_error(path));
    }
    match open_target(&cfg.root, path, allow_raw()) {
        Ok(p) => Ok(p),
        Err(Refusal::NotFound) => Err(not_found(path)),
        Err(Refusal::Unsafe) => Err(unsafe_path_error(path)),
    }
}

/// `scripts/mcp_resources.resource_file`.
pub fn resource_file(cfg: &Config, path: &str) -> String {
    let target = match checked(cfg, path) {
        Ok(p) => p,
        Err(e) => return e,
    };
    if let Ok(m) = std::fs::metadata(&target) {
        if m.is_file() && m.len() > RESOURCE_FILE_MAX_BYTES {
            return "Error: File too large (> 256 KB). Read it in slices with \
                    zurvan_read_page(path, offset=0) and advance the offset it returns."
                .to_string();
        }
    }
    match read_universal(&target) {
        Ok(s) => s,
        Err(e) => read_error(cfg, path, e),
    }
}

// Reopen and recheck the file even on a hit. A seek hint only applies
// to a particular inode, length and modification/change timestamps.
type Version = (u64, u64, u64, i64, i64, i64, i64);
type Cursor = (Version, usize, u64);
static CURSORS: std::sync::Mutex<std::collections::VecDeque<Cursor>> = std::sync::Mutex::new(std::collections::VecDeque::new());

fn next_char(reader: &mut impl std::io::BufRead) -> std::io::Result<Option<char>> {
    let Some(&first) = reader.fill_buf()?.first() else { return Ok(None) };
    let width = match first {
        0..=127 => 1,
        194..=223 => 2,
        224..=239 => 3,
        _ => 4,
    };
    let mut bytes = [0; 4];
    reader.read_exact(&mut bytes[..width])?;
    let ch = std::str::from_utf8(&bytes[..width]).map_err(|_| std::io::ErrorKind::InvalidData)?.chars().next();
    if ch == Some('\r') {
        if reader.fill_buf()?.first() == Some(&b'\n') {
            reader.consume(1);
        }
        return Ok(Some('\n'));
    }
    Ok(ch)
}

fn slice(cfg: &Config, path: &str, offset: usize, limit: usize, whole: bool) -> Result<String, String> {
    use std::io::{BufRead, BufReader, ErrorKind, Seek, SeekFrom};
    use std::os::unix::fs::MetadataExt;
    let target = checked(cfg, path)?;
    let failure = |e: std::io::Error| {
        read_error(
            cfg,
            path,
            match e.kind() {
                ErrorKind::InvalidData | ErrorKind::UnexpectedEof => ReadError::Binary,
                ErrorKind::NotFound => ReadError::NotFound,
                _ => ReadError::Io(e.to_string()),
            },
        )
    };
    let file = std::fs::File::open(target).map_err(failure)?;
    let m = file.metadata().map_err(failure)?;
    if m.is_dir() {
        return Err(read_error(cfg, path, ReadError::IsDir));
    }
    let version = (m.dev(), m.ino(), m.len(), m.mtime(), m.mtime_nsec(), m.ctime(), m.ctime_nsec());
    let pos = CURSORS.lock().unwrap().iter().rev().find(|(v, o, _)| *v == version && *o == offset).map(|c| c.2);
    let mut reader = BufReader::new(file);
    if let Some(pos) = pos {
        reader.seek(SeekFrom::Start(pos)).map_err(failure)?;
    } else {
        for _ in 0..offset {
            if next_char(&mut reader).map_err(failure)?.is_none() {
                break;
            }
        }
    }
    let mut chunk = String::new();
    let mut end = offset;
    for _ in 0..limit {
        let Some(ch) = next_char(&mut reader).map_err(failure)? else { break };
        chunk.push(ch);
        end += 1;
    }
    let more = !reader.fill_buf().map_err(failure)?.is_empty();
    if whole && offset == 0 && !more {
        return Ok(chunk);
    }
    if chunk.is_empty() {
        return Ok(format!("[end of {path} — offset {offset} is past the end]"));
    }
    let mut header = format!("[{path} — characters {offset}-{end}]");
    if more {
        let pos = reader.stream_position().map_err(failure)?;
        let mut cursors = CURSORS.lock().unwrap();
        if cursors.len() >= 128 {
            cursors.pop_front();
        }
        cursors.push_back((version, end, pos));
        header.push_str(&format!(" More: call again with offset={end}."));
    }
    Ok(format!("{header}\n{chunk}"))
}

pub fn read_file_slice(cfg: &Config, path: &str, offset: usize, limit: usize) -> String {
    slice(cfg, path, offset, limit, false).unwrap_or_else(|error| error)
}

pub fn read_page(cfg: &Config, path: &str, offset: Option<i64>, limit: Option<i64>) -> Result<String, String> {
    let offset = offset.unwrap_or(0).max(0) as usize;
    let limit = limit.unwrap_or(PAGE_SLICE_CHARS as i64).clamp(1, PAGE_SLICE_CHARS as i64) as usize;
    slice(cfg, path, offset, limit, true)
}

/// `get_static_resource` for the fixed wiki/eval resources. The file is held
/// to the read allow-list and opened by its canonical path, like every other
/// reader (final review I4: a symlink planted at `wiki/log.md` was served).
fn static_resource(cfg: &Config, rel: &str) -> String {
    let abs = cfg.root.join(rel);
    let target = match open_target(&cfg.root, rel, false) {
        Ok(p) => p,
        Err(Refusal::NotFound) => return format!("Error: Resource {} not found.", abs.display()),
        Err(Refusal::Unsafe) => return unsafe_path_error(rel),
    };
    let abs: &Path = &abs;
    match read_universal(&target) {
        Ok(s) => s,
        Err(ReadError::NotFound) => format!("Error: Resource {} not found.", abs.display()),
        Err(ReadError::Binary) => "Error reading resource: 'utf-8' codec can't decode the file".to_string(),
        Err(ReadError::IsDir) => format!("Error reading resource: [Errno 21] Is a directory: '{}'", abs.display()),
        Err(ReadError::Io(m)) => format!("Error reading resource: {m}"),
    }
}

/// A resource's text, or `None` for an unknown URI (a JSON-RPC error).
/// `graph_stats` is supplied by the caller (it needs the graph store).
pub fn resource(cfg: &Config, uri: &str, graph_stats: impl FnOnce() -> String) -> Option<String> {
    let wiki = |name: &str| static_resource(cfg, &format!("wiki/{name}"));
    Some(match uri {
        "zurvan://wiki/index" => wiki("index.md"),
        "zurvan://wiki/log" => wiki("log.md"),
        "zurvan://wiki/overview" => wiki("overview.md"),
        "zurvan://wiki/open-questions" => wiki("open-questions.md"),
        "zurvan://graph/stats" => graph_stats(),
        "zurvan://eval/baseline" => static_resource(cfg, "eval/README.md"),
        other => match other.strip_prefix("zurvan://file/") {
            Some(path) if !path.is_empty() => resource_file(cfg, path),
            _ => return None,
        },
    })
}

/// Prompt name → (description, text), copied verbatim from
/// `scripts/mcp_server.py` docstrings and `scripts/mcp_prompts.py`.
pub fn prompt(name: &str) -> Option<(&'static str, &'static str)> {
    Some(match name {
        "zurvan_project_brief" => (
            "Orientation brief: how to interact with the Zurvan knowledge engine.",
            "You are an agent interacting with the Zurvan Local-first AI knowledge engine. Zurvan holds project knowledge securely without internal LLMs. Read AGENTS.md for constraints and use zurvan_search to orient yourself.",
        ),
        "zurvan_pre_edit_context" => (
            "Checklist to gather relevant context before editing files.",
            "Before editing files, run zurvan_context or zurvan_search to understand the decisions, claims, and contradictions surrounding the topic. Ensure you respect past decisions recorded in Zurvan.",
        ),
        "zurvan_post_edit_memory" => (
            "Reminder to persist new decisions/claims/notes after an edit.",
            "If your edit made a new decision, claim, or note, use the write tools (if ZURVAN_MCP_READONLY=0) to record it into Zurvan so future agents will know.",
        ),
        "zurvan_research_audit" => (
            "Workflow for researching a topic thoroughly using search + graph expand.",
            "Run a search on the topic you are researching. Then use zurvan_graph_expand to find nearby concepts and notes to build a comprehensive picture before answering.",
        ),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Final review 2026-10-19 (I4): the fixed `wiki/` and `eval/` resources
    /// read the joined path directly, so a symlink planted at `wiki/log.md`
    /// or `eval/README.md` served whatever it pointed at, while
    /// `zurvan_read_page` refused the same file.
    #[test]
    fn static_resources_open_only_allow_listed_canonical_files() {
        let outside = tempfile::tempdir().unwrap();
        std::fs::write(outside.path().join("secret.md"), "OUTSIDE SECRET").unwrap();
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        for d in ["wiki", "eval", ".git"] {
            std::fs::create_dir_all(root.join(d)).unwrap();
        }
        std::fs::write(root.join(".git/config"), "GIT CONFIG SECRET").unwrap();
        std::fs::write(root.join("wiki/index.md"), "# Index\n").unwrap();
        std::os::unix::fs::symlink(outside.path().join("secret.md"), root.join("wiki/log.md")).unwrap();
        std::os::unix::fs::symlink(root.join(".git/config"), root.join("eval/README.md")).unwrap();
        let cfg = Config::resolve_from(Some(root.to_path_buf()), |_| None);
        assert_eq!(resource(&cfg, "zurvan://wiki/index", String::new).unwrap(), "# Index\n");
        for uri in ["zurvan://wiki/log", "zurvan://eval/baseline"] {
            let text = resource(&cfg, uri, String::new).unwrap();
            assert!(!text.contains("SECRET"), "{uri} served {text:?}");
            assert!(text.starts_with("Error"), "{uri}: {text:?}");
        }
        let missing = resource(&cfg, "zurvan://wiki/overview", String::new).unwrap();
        assert_eq!(missing, format!("Error: Resource {} not found.", cfg.root.join("wiki/overview.md").display()));
    }
}
