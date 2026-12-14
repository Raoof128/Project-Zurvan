"""Z1b Task 15 tests: sealed authoring (spec s6; contract s3.12). No model is ever called: a scripted fake
ModelRunner stands in for `claude -p`, and the sealed layout is simulated under tmp_path."""
import copy
import contextlib
import hashlib
import io
import json
import os
import random
import re
import stat
import sys
import subprocess
from pathlib import Path

import pytest

from scripts.eval_seal import author as A
from scripts.eval_seal import sealed_store
from scripts.eval_seal import manifest as M
from scripts.eval_seal import spec as S
from scripts.eval_seal import sysenv
from scripts.eval_seal.codes import SealRefusal
from scripts.eval_seal.paths import SealPaths

REPO = Path(__file__).resolve().parents[1]
SPEC = S.load_spec(REPO / "eval" / "z1b" / "spec.json")
STRATA = S.STRATA
BY_ID = {e["id"]: e for e in SPEC["strata"]}
SSH_KEYGEN = "/usr/bin/ssh-keygen"
MODELS = {"author": "opus", "reviewer": "sonnet", "resolver": "haiku"}
TEMPLATES = {"author": "AUTHOR TEMPLATE", "reviewer": "REVIEWER TEMPLATE", "resolver": "RESOLVER TEMPLATE"}
RUBRIC = "PUBLIC RUBRIC TEXT"
DIFFS = ("easy", "medium", "hard")
FENCE = "`" * 3


# ---------------------------------------------------------------------------------------- world builders

def _t15_word(rng):
    cons, vow = "bcdfghjklmnprstvwx", "aeiou"
    return "".join(rng.choice(cons) + rng.choice(vow) for _ in range(rng.randint(3, 5)))


def _t15_query(tag, n_words=9):
    rng = random.Random("t15-query-" + tag)
    return " ".join(_t15_word(rng) for _ in range(n_words))


def _t15_corpus(tmp_path, n_pages=60) -> Path:
    corpus = tmp_path / "corpus"
    (corpus / "wiki" / "notes").mkdir(parents=True)
    (corpus / "docs").mkdir()
    for i in range(n_pages):
        (corpus / "wiki" / "notes" / ("n-%02d.md" % i)).write_text(
            "---\ntitle: Zzt Heading %02d Quorum\n---\n# Zzt Heading %02d Quorum\n\nbody text %d\n" % (i, i, i))
    (corpus / "docs" / "guide.md").write_text("# Guide\n\nplain\n")
    (corpus / "search.sqlite").write_bytes(b"\x00not markdown")
    return corpus


def _t15_target(i, kind="page", value=""):
    return {"page": "wiki/notes/n-%02d.md" % i, "source_id": None, "locator": {"kind": kind, "value": value}}


def _t15_item(stratum="semantic", query=None, targets=None, difficulty="medium", tag="x"):
    grading = BY_ID[stratum]["grading"]
    if targets is None:
        targets = [] if grading == "abstain" else [_t15_target(1)]
    return {
        "id": hashlib.sha256(("t15-" + tag).encode()).hexdigest()[:32], "stratum": stratum,
        "query": query if query is not None else _t15_query(tag), "targets": targets, "grading": grading,
        "difficulty": difficulty, "provenance": {"author": "opus", "reviewer": "sonnet"},
    }


def _t15_world(per=20):
    """Raw author output per stratum plus the truth table (query -> targets) the fake resolver uses."""
    raw, truth = {}, {}
    for si, sid in enumerate(STRATA):
        rows = []
        for i in range(per):
            q = _t15_query("%s-%d" % (sid, i))
            grading = BY_ID[sid]["grading"]
            n_targets = 0 if grading == "abstain" else (2 if grading == "set" else 1)
            targets = [{"page": "wiki/notes/n-%02d.md" % ((si * per + i + k) % 60),
                        "locator": {"kind": "page", "value": ""}} for k in range(n_targets)]
            rows.append({"query": q, "difficulty": DIFFS[i % 3], "targets": targets})
            truth[q] = targets
        raw[sid] = rows
    return {"raw": raw, "truth": truth}


class _T15Fake:
    """Scripted ModelRunner. Hooks may be replaced per test; every call is recorded."""

    def __init__(self, world, *, author=None, reviewer=None, resolver=None):
        self.world, self.calls = world, []
        self.author = author or (lambda sid, prompt: json.dumps({"candidates": world["raw"][sid]}))
        self.reviewer = reviewer or (lambda cands, prompt: json.dumps(
            {"verdicts": [{"n": c["n"], "keep": True, "reason": "fine"} for c in cands]}))
        self.resolver = resolver or self._resolve

    def _resolve(self, query, prompt):
        targets = self.world["truth"].get(query)
        if targets is None:
            return json.dumps({"results": []})
        return json.dumps({"results": [{"page": t["page"], "heading": None} for t in targets]})

    def __call__(self, role, model, prompt, *, cwd):
        self.calls.append((role, model, prompt, Path(cwd)))
        if role == "author":
            return self.author(re.search(r"^STRATUM_ID: (\w+)$", prompt, re.M).group(1), prompt)
        if role == "reviewer":
            return self.reviewer(json.loads(prompt.rsplit("CANDIDATES_JSON: ", 1)[1]), prompt)
        if role == "resolver":
            return self.resolver(prompt.rsplit("QUERY: ", 1)[1], prompt)
        raise AssertionError("unknown role " + role)


def _t15_suite(tmp_path, fake=None, dev=None, per=20, seed=7, **kw):
    corpus = _t15_corpus(tmp_path)
    fake = fake or _T15Fake(_t15_world(per))
    bundle = A.author_suite(SPEC, RUBRIC, dev or [], corpus, fake, MODELS, seed=seed, templates=TEMPLATES,
                            dev_sha256="d" * 64, **kw)
    return corpus, fake, bundle


def _t15_keygen(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    key = d / "signing_ed25519"
    subprocess.run([SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    return key


def _t15_signers(path: Path, key: Path) -> Path:
    pub = (key.parent / (key.name + ".pub")).read_text().split()
    path.write_text('zurvaneval namespaces="zurvan-z1b-manifest" %s %s\n' % (pub[0], pub[1]))
    return path


def _t15_fake_encrypt(plain: bytes, out: Path) -> None:
    Path(out).write_bytes(b"AGE-FAKE" + bytes(b ^ 0x5A for b in plain))


def _t15_fake_decrypt(path: Path) -> bytes:
    raw = Path(path).read_bytes()
    assert raw.startswith(b"AGE-FAKE")
    return bytes(b ^ 0x5A for b in raw[8:])


def _t15_seams(tmp_path):
    key = _t15_keygen(tmp_path / "keysrc")
    signers = _t15_signers(tmp_path / "allowed_signers", key)
    return dict(
        encrypt=_t15_fake_encrypt, sign=lambda p: M.sign(p, key),
        make_canaries=lambda n: ["zc-%024x" % (0xABC0 + i) for i in range(n)]), signers


def _t15_modes(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# ------------------------------------------------------------------------------------------------ runner

def test_t15_claude_argv_grants_only_read_grep_glob_and_loads_no_mcp():
    argv = A.author_claude_argv(Path("/Library/ZurvanEval/broker/bin/claude"), "opus",
                                Path("/Library/ZurvanEval/broker/empty-mcp.json"))
    assert argv[0] == "/Library/ZurvanEval/broker/bin/claude" and argv[1] == "-p"
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"
    denied = set(argv[argv.index("--disallowedTools") + 1].split(","))
    assert {"Bash", "WebFetch", "WebSearch", "Write", "Edit"} <= denied
    assert not denied & {"Read", "Grep", "Glob"}
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--mcp-config") + 1] == "/Library/ZurvanEval/broker/empty-mcp.json"


def test_t15_claude_argv_restricts_builtin_tools_and_denies_current_escape_tools():
    """2026-11-13: Claude Code renamed Task -> Agent (2.1.63) and added tools that reach the network or run
    commands (Artifact, Monitor, Skill, Workflow, RemoteTrigger, ...). `--tools` removes every built-in tool but
    the three from the model's context; the deny list names the current escape tools explicitly as well."""
    argv = A.author_claude_argv(Path("/b/claude"), "opus", Path("/b/empty-mcp.json"))
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    denied = set(argv[argv.index("--disallowedTools") + 1].split(","))
    assert {"Agent", "Task", "Monitor", "Skill", "Workflow", "Artifact", "RemoteTrigger", "EnterWorktree",
            "PowerShell", "ListMcpResourcesTool", "ReadMcpResourceTool", "NotebookEdit", "mcp__*"} <= denied
    assert not denied & {"Read", "Grep", "Glob"}


def test_t15_claude_argv_loads_no_project_settings_or_commands_from_the_corpus_cwd():
    """The author and resolver run with cwd = the corpus, whose root carries the repo's own CLAUDE.md,
    AGENTS.md and README.md. `-p` must not load project/local settings or skills from there."""
    argv = A.author_claude_argv(Path("/b/claude"), "opus", Path("/b/empty-mcp.json"))
    assert argv[argv.index("--setting-sources") + 1] == "user"
    assert "--disable-slash-commands" in argv


def test_t15_claude_env_disables_claude_md_and_auto_memory():
    assert A.AUTHOR_CLAUDE_ENV["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert A.AUTHOR_CLAUDE_ENV["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    sysenv.clean_env(Path("/h"), dict(A.AUTHOR_CLAUDE_ENV))   # every key passes the clean-env rules


def test_t15_claude_runner_reads_the_result_message_when_json_output_is_the_verbose_array(tmp_path):
    """Found live 2026-11-13: with `"verbose": true` in the user settings, `-p --output-format json` prints the
    whole message ARRAY (system init, assistant, ..., result). The runner takes the LAST `type: result` element,
    and still fails closed on an error result, an array with no result, or a non-string result."""
    def run_with(stdout_doc):
        def fake_run(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(stdout_doc).encode(), stderr=b"")
        return A.claude_runner(tmp_path / "b" / "bin" / "claude", tmp_path / "h", run=fake_run, sleep=lambda s: None)

    ok = [{"type": "system", "subtype": "init"}, {"type": "assistant", "message": {}},
          {"type": "result", "subtype": "success", "is_error": False, "result": "TEXT"}]
    assert run_with(ok)("author", "opus", "P", cwd=tmp_path) == "TEXT"
    for bad in ([{"type": "system"}], [], [{"type": "result", "is_error": True, "result": "x"}],
                [{"type": "result", "is_error": False, "result": 7}], ["result"]):
        with pytest.raises(SealRefusal):
            run_with(bad)("author", "opus", "P", cwd=tmp_path)


def test_t15_claude_argv_refuses_unsafe_model_names_and_relative_binaries():
    for bad in ("opus; rm -rf /", "--dangerously-skip-permissions", "", "a b", "x" * 81):
        with pytest.raises(ValueError):
            A.author_claude_argv(Path("/b/claude"), bad, Path("/b/empty-mcp.json"))
    with pytest.raises(ValueError):
        A.author_claude_argv(Path("claude"), "opus", Path("/b/empty-mcp.json"))


def test_t15_claude_runner_uses_clean_env_pinned_binary_and_corpus_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "leak-me")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/Users/dev/.claude")
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"result": "MODEL TEXT", "is_error": False}).encode(),
                                           stderr=b"")

    home = tmp_path / "evalhome"
    broker = tmp_path / "broker"
    runner = A.claude_runner(broker / "bin" / "claude", home, run=fake_run)
    out = runner("author", "opus", "THE PROMPT", cwd=tmp_path / "corpus")
    assert out == "MODEL TEXT"
    kw = seen["kw"]
    assert seen["argv"][0] == str(broker / "bin" / "claude")
    assert seen["argv"][seen["argv"].index("--mcp-config") + 1] == str(broker / "empty-mcp.json")
    assert kw["cwd"] == str(tmp_path / "corpus")
    assert kw["input"] == b"THE PROMPT" and "THE PROMPT" not in " ".join(seen["argv"])
    expect = sysenv.clean_env(home, {"DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                                     "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                                     "CLAUDE_CONFIG_DIR": str(home / "private" / "claude")})  # R18
    assert kw["env"] == expect
    assert "ANTHROPIC_API_KEY" not in kw["env"] and kw["env"]["HOME"] == str(home)
    assert "stdin" not in kw                     # the prompt is `input=`, never an inherited stdin
    assert kw["stderr"] in (subprocess.DEVNULL, subprocess.PIPE)


def test_t15_the_two_claude_env_names_are_not_reserved_by_clean_env():
    env = sysenv.clean_env(Path("/h"), {"DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
    assert env["DISABLE_AUTOUPDATER"] == "1" and env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


@pytest.mark.parametrize("proc", [
    subprocess.CompletedProcess([], 1, stdout=b"{}", stderr=b"SECRET-STDERR"),
    subprocess.CompletedProcess([], 0, stdout=json.dumps({"result": "x", "is_error": True}).encode(), stderr=b""),
])
def test_t15_claude_runner_failures_are_a_bare_internal_refusal(tmp_path, proc):
    calls, slept = [], []

    def run(argv, **kw):
        calls.append(argv)
        return proc

    runner = A.claude_runner(tmp_path / "bin" / "claude", tmp_path / "h", run=run, sleep=slept.append)
    with pytest.raises(SealRefusal) as ei:
        runner("author", "opus", "p", cwd=tmp_path)
    assert ei.value.code == "INTERNAL" and "SECRET" not in str(ei.value)
    # a persistent failure is retried a BOUNDED number of times, then fails closed
    assert len(calls) == A.AUTHOR_CALL_ATTEMPTS and slept == list(A.AUTHOR_RETRY_BACKOFF_S[:A.AUTHOR_CALL_ATTEMPTS - 1])


def test_t15_claude_runner_timeout_and_oserror_become_internal(tmp_path):
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    runner = A.claude_runner(tmp_path / "bin" / "claude", tmp_path / "h", run=boom, sleep=lambda s: None)
    with pytest.raises(SealRefusal) as ei:
        runner("author", "opus", "p", cwd=tmp_path)
    assert ei.value.code == "INTERNAL"


def _t15_flaky(fail_first, ok_text="MODEL TEXT", failure="exit1"):
    """A fake `run` that fails `fail_first` times (a transient infrastructure error), then succeeds."""
    calls = []

    def run(argv, **kw):
        calls.append(kw.get("input"))
        if len(calls) <= fail_first:
            if failure == "timeout":
                raise subprocess.TimeoutExpired(argv, 1)
            if failure == "oserror":
                raise OSError("ENOTFOUND")
            return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"API Error: Can't reach the API server")
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"result": ok_text, "is_error": False}).encode(),
                                           stderr=b"")
    return run, calls


@pytest.mark.parametrize("failure", ["exit1", "timeout", "oserror"])
def test_t15_claude_runner_retries_a_transient_failure_then_succeeds(tmp_path, failure):
    """Regression (operator run, 2026-10-05): one transient DNS failure (ENOTFOUND) on call 209 of a ~2 h sealed
    drafting run failed the WHOLE run, discarding every completed model call. A transient failure is now retried
    with backoff; the same prompt is re-sent unchanged and the result is the model's, never the child's stderr."""
    run, calls = _t15_flaky(1, failure=failure)
    slept = []
    runner = A.claude_runner(tmp_path / "bin" / "claude", tmp_path / "h", run=run, sleep=slept.append)
    assert runner("author", "opus", "THE PROMPT", cwd=tmp_path) == "MODEL TEXT"
    assert calls == [b"THE PROMPT", b"THE PROMPT"] and slept == [A.AUTHOR_RETRY_BACKOFF_S[0]]


def test_t15_claude_runner_retry_is_bounded_and_succeeds_on_the_last_attempt(tmp_path):
    run, calls = _t15_flaky(A.AUTHOR_CALL_ATTEMPTS - 1)
    runner = A.claude_runner(tmp_path / "bin" / "claude", tmp_path / "h", run=run, sleep=lambda s: None)
    assert runner("author", "opus", "p", cwd=tmp_path) == "MODEL TEXT"
    assert len(calls) == A.AUTHOR_CALL_ATTEMPTS
    run2, calls2 = _t15_flaky(A.AUTHOR_CALL_ATTEMPTS)          # one more failure than attempts: fail closed
    runner2 = A.claude_runner(tmp_path / "bin" / "claude", tmp_path / "h", run=run2, sleep=lambda s: None)
    with pytest.raises(SealRefusal) as ei:
        runner2("author", "opus", "p", cwd=tmp_path)
    assert ei.value.code == "INTERNAL" and "API Error" not in str(ei.value)
    assert len(calls2) == A.AUTHOR_CALL_ATTEMPTS
    assert 2 <= A.AUTHOR_CALL_ATTEMPTS <= 5                     # bounded: a retry storm is not a fix


# ---------------------------------------------------------------------------------------------- minhash

def _t15_pair_with_jaccard(target, ngram=5):
    """Two texts whose exact shingle Jaccard is closest to `target` (search over word swaps)."""
    rng = random.Random("pair-%s" % target)
    base_words = [_t15_word(rng) for _ in range(40)]
    a = " ".join(base_words)
    best = None
    for k in range(0, 41):
        words = list(base_words)
        for j in range(k):
            words[j] = _t15_word(rng) + "q"
        b = " ".join(words)
        sa, sb = A.author_shingles(a, ngram), A.author_shingles(b, ngram)
        exact = len(sa & sb) / len(sa | sb)
        if best is None or abs(exact - target) < abs(best[0] - target):
            best = (exact, a, b)
    return best


def test_t15_minhash_detects_jaccard_at_or_above_point_eight_and_not_at_or_below_point_three():
    hi_exact, a1, b1 = _t15_pair_with_jaccard(0.85)
    lo_exact, a2, b2 = _t15_pair_with_jaccard(0.25)
    assert hi_exact >= 0.8 and lo_exact <= 0.3
    est_hi = A.author_jaccard_est(A.author_minhash(a1), A.author_minhash(b1))
    est_lo = A.author_jaccard_est(A.author_minhash(a2), A.author_minhash(b2))
    assert est_hi >= A.AUTHOR_NEARDUP_THRESHOLD and est_lo < A.AUTHOR_NEARDUP_THRESHOLD
    assert abs(est_hi - hi_exact) < 0.15 and abs(est_lo - lo_exact) < 0.15


def test_t15_minhash_classification_is_stable_across_seeds():
    _, a1, b1 = _t15_pair_with_jaccard(0.85)
    _, a2, b2 = _t15_pair_with_jaccard(0.25)
    for seed in range(1, 21):
        hi = A.author_jaccard_est(A.author_minhash(a1, seed=seed), A.author_minhash(b1, seed=seed))
        lo = A.author_jaccard_est(A.author_minhash(a2, seed=seed), A.author_minhash(b2, seed=seed))
        assert hi >= A.AUTHOR_NEARDUP_THRESHOLD, seed
        assert lo < A.AUTHOR_NEARDUP_THRESHOLD, seed


def test_t15_minhash_is_deterministic_normalised_and_total():
    a = A.author_minhash("The  Quick, brown FOX!")
    assert a == A.author_minhash("the quick brown fox")
    assert len(a) == 128 and a != A.author_minhash("the quick brown fox", seed=2)
    assert A.author_jaccard_est(a, a) == 1.0
    assert len(A.author_minhash("")) == 128 and len(A.author_minhash("ab")) == 128
    with pytest.raises(ValueError):
        A.author_jaccard_est(a, A.author_minhash("x", num_perm=64))


# ------------------------------------------------------------------------------------------------ filters

def _t15_filter(cands, dev=None, tmp_path=None):
    corpus = _t15_corpus(tmp_path)
    return A.author_filters(cands, dev or [], corpus, SPEC)


def test_t15_filter_rejects_schema_defects(tmp_path):
    good = _t15_item(tag="g")
    bad = copy.deepcopy(_t15_item(tag="b"))
    del bad["difficulty"]
    extra = dict(_t15_item(tag="e"), notes="x")
    kept, counts = _t15_filter([good, bad, extra], tmp_path=tmp_path)
    assert kept == [good] and counts["bad_schema"] == 2


def test_t15_filter_rejects_targets_missing_from_the_corpus(tmp_path):
    ghost = _t15_item(tag="ghost", targets=[dict(_t15_target(1), page="wiki/notes/nope.md")])
    ok = _t15_item(tag="ok")
    kept, counts = _t15_filter([ghost, ok], tmp_path=tmp_path)
    assert kept == [ok] and counts["target_missing"] == 1


def test_t15_filter_targets_are_store_relative_over_every_indexed_root(tmp_path):
    doc = _t15_item(tag="doc", targets=[dict(_t15_target(1), page="docs/guide.md")])
    wiki_relative = _t15_item(tag="wr", targets=[dict(_t15_target(1), page="notes/n-01.md")])
    kept, counts = _t15_filter([doc, wiki_relative], tmp_path=tmp_path)
    assert [k["id"] for k in kept] == [doc["id"]] and counts["target_missing"] == 1


def test_t15_filter_rejects_exact_duplicates_after_normalisation(tmp_path):
    a = _t15_item(tag="a", query="Alpha  bravo   Charlie delta")
    b = _t15_item(tag="b", query="alpha bravo charlie  DELTA ")
    kept, counts = _t15_filter([a, b], tmp_path=tmp_path)
    assert kept == [a] and counts["exact_dup"] == 1


def test_t15_filter_rejects_high_lexical_overlap(tmp_path):
    words = [_t15_word(random.Random("lex%d" % i)) for i in range(20)]
    a = _t15_item(tag="la", query=" ".join(words))
    b = _t15_item(tag="lb", query=" ".join(reversed(words)) + " extra")     # 20/21 shared tokens, reordered
    kept, counts = _t15_filter([a, b], tmp_path=tmp_path)
    assert kept == [a] and counts["lexical_overlap"] == 1


def _t15_near_pair():
    """17 words, one swapped for a word of the same length: token Jaccard 16/18 stays under the lexical
    threshold while the shingle Jaccard stays well above the MinHash threshold."""
    rng = random.Random("near")
    words = [_t15_word(rng) for _ in range(17)]
    a = " ".join(words)
    words2 = list(words)
    repl = _t15_word(rng)
    while len(repl) != len(words2[5]) or repl == words2[5]:
        repl = _t15_word(rng)
    words2[5] = repl
    return a, " ".join(words2)


def test_t15_filter_rejects_minhash_near_duplicates_between_candidates(tmp_path):
    qa, qb = _t15_near_pair()
    toks_a, toks_b = set(qa.split()), set(qb.split())
    assert len(toks_a & toks_b) / len(toks_a | toks_b) < A.AUTHOR_LEXICAL_THRESHOLD     # lexical alone misses it
    assert A.author_jaccard_est(A.author_minhash(qa), A.author_minhash(qb)) >= A.AUTHOR_NEARDUP_THRESHOLD
    a, b = _t15_item(tag="na", query=qa), _t15_item(tag="nb", query=qb)
    kept, counts = _t15_filter([a, b], tmp_path=tmp_path)
    assert kept == [a] and counts["near_dup"] == 1 and counts["lexical_overlap"] == 0


def test_t15_filter_keeps_unrelated_queries(tmp_path):
    items = [_t15_item(tag="k%d" % i) for i in range(30)]
    kept, counts = _t15_filter(items, tmp_path=tmp_path)
    assert len(kept) == 30 and sum(counts.values()) == 0


def test_t15_filter_rejects_a_candidate_near_identical_to_a_dev_item(tmp_path):
    qa, qb = _t15_near_pair()
    dev = [_t15_item(tag="dev1", query=qa)]
    near = _t15_item(tag="c1", query=qb)
    exact = _t15_item(tag="c2", query=qa)
    fine = _t15_item(tag="c3")
    kept, counts = _t15_filter([near, exact, fine], dev=dev, tmp_path=tmp_path)
    assert kept == [fine] and counts["dev_contamination"] == 2


@pytest.mark.parametrize("leaky", [
    "what does Zzt Heading 07 Quorum say about retries",                 # full title
    "where is wiki/notes/n-07.md described",                              # full page path
    "explain the quorum zzt heading again",                               # >=3 distinctive title tokens
])
def test_t15_filter_rejects_query_target_answer_leakage(tmp_path, leaky):
    item = _t15_item(tag="leak", query=leaky, targets=[_t15_target(7)])
    kept, counts = _t15_filter([item], tmp_path=tmp_path)
    assert kept == [] and counts["answer_leak"] == 1


def test_t15_filter_rejects_filename_stem_and_section_heading_leakage(tmp_path):
    corpus = _t15_corpus(tmp_path)
    (corpus / "wiki" / "notes" / "retry-backoff-policy.md").write_text("# Policy\n\n## Exponential Cooldown Window\n")
    stem = _t15_item(tag="stem", query="tell me about the retry backoff policy please",
                     targets=[dict(_t15_target(1), page="wiki/notes/retry-backoff-policy.md")])
    sect = _t15_item(tag="sect", query="what is the exponential cooldown window here",
                     targets=[dict(_t15_target(1), page="wiki/notes/retry-backoff-policy.md",
                                   locator={"kind": "section", "value": "Exponential Cooldown Window"})])
    kept, counts = A.author_filters([stem, sect], [], corpus, SPEC)
    assert kept == [] and counts["answer_leak"] == 2


def test_t15_leakage_check_does_not_reject_a_query_sharing_one_title_word(tmp_path):
    item = _t15_item(tag="ok1", query="how are quorum decisions settled across projects", targets=[_t15_target(7)])
    kept, counts = _t15_filter([item], tmp_path=tmp_path)
    assert kept == [item] and counts["answer_leak"] == 0


def test_t15_filter_does_not_mutate_inputs_and_reports_every_reason_key(tmp_path):
    items = [_t15_item(tag="m%d" % i) for i in range(3)]
    before = copy.deepcopy(items)
    _, counts = _t15_filter(items, tmp_path=tmp_path)
    assert items == before
    assert set(counts) == set(A.AUTHOR_REJECT_REASONS)
    assert all(re.fullmatch(r"[a-z][a-z0-9_]{0,39}", k) for k in counts)


# ------------------------------------------------------------------------------------------------ select

def _t15_pool(counts):
    """counts: {stratum: {difficulty: n}} -> accepted items."""
    out = []
    for sid, per in counts.items():
        for d, n in per.items():
            for i in range(n):
                out.append(_t15_item(stratum=sid, tag="%s-%s-%d" % (sid, d, i), difficulty=d))
    return out


def test_t15_select_takes_ten_then_five_per_stratum_balanced_by_difficulty():
    pool = _t15_pool({sid: {"easy": 12, "medium": 12, "hard": 12} for sid in STRATA})
    holdout, reserve, short = A.author_select(pool, SPEC, seed=3)
    assert len(holdout) == 160 and len(reserve) == 80 and short == []
    assert not {i["id"] for i in holdout} & {i["id"] for i in reserve}
    ex_h = [i for i in holdout if i["stratum"] == "exact_identifier"]
    assert sorted(i["difficulty"] for i in ex_h) == ["easy"] * 3 + ["hard"] * 2 + ["medium"] * 5
    ex_r = [i for i in reserve if i["stratum"] == "exact_identifier"]
    assert sorted(i["difficulty"] for i in ex_r) == ["easy"] * 2 + ["hard"] * 1 + ["medium"] * 2
    con_h = [i for i in holdout if i["stratum"] == "contradiction"]
    assert sorted(i["difficulty"] for i in con_h) == ["easy"] * 1 + ["hard"] * 5 + ["medium"] * 4


def test_t15_select_is_deterministic_for_a_seed_and_independent_of_input_order():
    pool = _t15_pool({sid: {"easy": 8, "medium": 8, "hard": 8} for sid in STRATA})
    h1, r1, s1 = A.author_select(pool, SPEC, seed=11)
    h2, r2, s2 = A.author_select(list(reversed(pool)), SPEC, seed=11)
    assert [i["id"] for i in h1] == [i["id"] for i in h2] and [i["id"] for i in r1] == [i["id"] for i in r2]
    h3, _, _ = A.author_select(pool, SPEC, seed=12)
    assert [i["id"] for i in h1] != [i["id"] for i in h3]


@pytest.mark.parametrize("have,hold,res", [(7, 7, 0), (10, 10, 0), (12, 10, 2), (15, 10, 5), (40, 10, 5), (0, 0, 0)])
def test_t15_select_fills_holdout_first_and_never_pads(have, hold, res):
    pool = _t15_pool({"hash": {"easy": have}}) if have else []
    holdout, reserve, short = A.author_select(pool, SPEC, seed=1)
    assert len([i for i in holdout if i["stratum"] == "hash"]) == hold
    assert len([i for i in reserve if i["stratum"] == "hash"]) == res
    rows = [r for r in short if r["stratum"] == "hash"]
    assert ({"pool": "holdout", "stratum": "hash", "have": hold, "need": 10} in rows) == (hold < 10)
    assert ({"pool": "reserve", "stratum": "hash", "have": res, "need": 5} in rows) == (res < 5)
    assert all(set(r) == {"pool", "stratum", "have", "need"} for r in short)
    assert all(r["stratum"] in STRATA for r in short)


def test_t15_select_reports_every_empty_stratum_short_in_both_pools():
    holdout, reserve, short = A.author_select([], SPEC, seed=1)
    assert holdout == [] and reserve == [] and len(short) == 32


def test_t15_select_fills_from_other_difficulties_when_one_bucket_is_empty():
    pool = _t15_pool({"hash": {"easy": 20, "medium": 20}})
    holdout, reserve, short = A.author_select(pool, SPEC, seed=1)
    assert len(holdout) == 10 and len(reserve) == 5 and short == [{"pool": p, "stratum": s, "have": 0, "need": n}
                                                                    for s in STRATA if s != "hash"
                                                                    for p, n in (("holdout", 10), ("reserve", 5))]


def test_t15_select_does_not_mutate_its_input():
    pool = _t15_pool({"hash": {"easy": 6, "medium": 6, "hard": 6}})
    before = copy.deepcopy(pool)
    A.author_select(pool, SPEC, seed=5)
    assert pool == before


# ------------------------------------------------------------------------------------------ author_suite

def test_t15_full_pipeline_with_a_fake_runner_fills_every_stratum(tmp_path):
    corpus, fake, bundle = _t15_suite(tmp_path)
    assert bundle["short"] == [] and bundle["coverage"]["ok"] is True
    assert len(bundle["holdout"]) == 160 and len(bundle["reserve"]) == 80
    assert bundle["accepted"] == 320
    assert bundle["models"] == MODELS
    for item in bundle["holdout"] + bundle["reserve"]:
        S.validate_item(item, SPEC)
        assert re.fullmatch(r"[0-9a-f]{32}", item["id"])
        assert item["provenance"] == {"author": "opus", "reviewer": "sonnet"}
    roles = [c[0] for c in fake.calls]
    assert roles.count("author") == 16 and roles.count("resolver") == 320 and roles.count("reviewer") >= 16
    assert all(c[3] == corpus for c in fake.calls)
    assert {c[0]: c[1] for c in fake.calls} == MODELS


def test_t15_opaque_ids_are_random_not_content_hashes(tmp_path):
    _, _, b1 = _t15_suite(tmp_path / "one")
    _, _, b2 = _t15_suite(tmp_path / "two")
    ids1, ids2 = {i["id"] for i in b1["holdout"]}, {i["id"] for i in b2["holdout"]}
    assert not ids1 & ids2
    for item in b1["holdout"][:20]:
        for blob in (item["query"], json.dumps(item["targets"], sort_keys=True)):
            assert item["id"] != hashlib.sha256(blob.encode()).hexdigest()[:32]


def test_t15_author_prompts_carry_no_dev_text_and_the_reviewer_is_a_separate_call(tmp_path):
    dev = [_t15_item(tag="dev-%d" % i, query=_t15_query("devq-%d" % i)) for i in range(5)]
    _, fake, bundle = _t15_suite(tmp_path, dev=dev)
    for role, model, prompt, cwd in fake.calls:
        for d in dev:
            assert d["query"] not in prompt
        if role == "author":
            assert TEMPLATES["author"] in prompt and RUBRIC in prompt
        if role == "reviewer":
            assert TEMPLATES["reviewer"] in prompt and model == "sonnet" and model != "opus"
    reviewer_prompts = [c[2] for c in fake.calls if c[0] == "reviewer"]
    assert len(set(reviewer_prompts)) == len(reviewer_prompts)


def test_t15_reviewer_rejection_drops_items(tmp_path):
    world = _t15_world()
    dropped = {r["query"] for r in world["raw"]["hash"][:8]}

    def reviewer(cands, prompt):
        return json.dumps({"verdicts": [{"n": c["n"], "keep": c["query"] not in dropped,
                                         "reason": "SENTINEL-WHY"} for c in cands]})

    _, fake, bundle = _t15_suite(tmp_path, fake=_T15Fake(world, reviewer=reviewer))
    kept_queries = {i["query"] for i in bundle["holdout"] + bundle["reserve"]}
    assert not kept_queries & dropped
    assert bundle["rejected"]["reviewer_rejected"] == 8 and bundle["accepted"] == 312
    assert len([i for i in bundle["holdout"] if i["stratum"] == "hash"]) == 10
    assert "SENTINEL-WHY" not in json.dumps(bundle["rejected"])


def test_t15_reviewer_silence_or_garbage_fails_closed(tmp_path):
    world = _t15_world()
    silent = _T15Fake(world, reviewer=lambda cands, prompt: json.dumps(
        {"verdicts": [{"n": c["n"], "keep": True} for c in cands if c["n"] % 2 == 0]}))
    _, _, b1 = _t15_suite(tmp_path / "a", fake=silent)
    assert b1["rejected"]["reviewer_rejected"] > 0 and b1["accepted"] < 320
    garbage = _T15Fake(world, reviewer=lambda cands, prompt: "I think these are all fine!")
    _, _, b2 = _t15_suite(tmp_path / "b", fake=garbage)
    assert b2["accepted"] == 0 and b2["coverage"]["ok"] is False
    truthy_string = _T15Fake(world, reviewer=lambda cands, prompt: json.dumps(
        {"verdicts": [{"n": c["n"], "keep": "yes"} for c in cands]}))
    _, _, b3 = _t15_suite(tmp_path / "c", fake=truthy_string)
    assert b3["accepted"] == 0


def test_t15_resolver_prompt_contains_only_the_query_never_a_target(tmp_path):
    _, fake, bundle = _t15_suite(tmp_path)
    prompts = [c for c in fake.calls if c[0] == "resolver"]
    assert prompts
    all_queries = {q for q in _t15_world()["truth"]}
    for role, model, prompt, cwd in prompts:
        assert model == "haiku"
        assert prompt.startswith(TEMPLATES["resolver"]) and RUBRIC not in prompt
        query = prompt.rsplit("QUERY: ", 1)[1]
        assert query in all_queries
        assert "wiki/" not in prompt and "docs/" not in prompt and ".md" not in prompt
        assert not [q for q in all_queries if q != query and q in prompt]
        assert "locator" not in prompt and "targets" not in prompt
    for item in bundle["holdout"]:
        assert item["id"] not in "".join(c[2] for c in prompts)


def test_t15_resolve_miss_drops_the_item(tmp_path):
    world = _t15_world()
    missed = {r["query"] for r in world["raw"]["code"][:5]}

    def resolver(query, prompt):
        if query in missed:
            return json.dumps({"results": [{"page": "wiki/notes/n-59.md", "heading": None}]})
        return _T15Fake._resolve(fk, query, prompt)

    fk = _T15Fake(world)
    fk.resolver = resolver
    _, _, bundle = _t15_suite(tmp_path, fake=fk)
    assert bundle["rejected"]["resolve_miss"] == 5 and bundle["accepted"] == 315
    assert not {i["query"] for i in bundle["holdout"] + bundle["reserve"]} & missed


def test_t15_resolver_hit_on_any_target_accepts_and_section_locators_need_the_heading(tmp_path):
    world = _t15_world(per=20)
    corpus = _t15_corpus(tmp_path)
    (corpus / "wiki" / "notes" / "n-00.md").write_text("# Zzt Heading 00 Quorum\n\n## Amber Gate Section\n")
    sect = [{"page": "wiki/notes/n-00.md", "locator": {"kind": "section", "value": "Amber Gate Section"}}]
    world["raw"]["hash"][0]["targets"] = sect
    world["truth"][world["raw"]["hash"][0]["query"]] = sect
    wrong_heading = _T15Fake(world, resolver=lambda q, p: json.dumps(
        {"results": [{"page": "wiki/notes/n-00.md", "heading": "Other"}]} if q == world["raw"]["hash"][0]["query"]
        else {"results": [{"page": t["page"], "heading": None} for t in world["truth"][q]]}))
    b = A.author_suite(SPEC, RUBRIC, [], corpus, wrong_heading, MODELS, seed=1, templates=TEMPLATES, dev_sha256="d" * 64)
    assert b["rejected"]["resolve_miss"] == 1
    right = _T15Fake(world, resolver=lambda q, p: json.dumps(
        {"results": [{"page": "wiki/notes/n-00.md", "heading": "Amber Gate Section"}]} if q == world["raw"]["hash"][0]["query"]
        else {"results": [{"page": t["page"], "heading": None} for t in world["truth"][q]]}))
    b2 = A.author_suite(SPEC, RUBRIC, [], corpus, right, MODELS, seed=1, templates=TEMPLATES, dev_sha256="d" * 64)
    assert b2["rejected"]["resolve_miss"] == 0


def test_t15_not_found_items_are_accepted_only_when_the_resolver_finds_nothing(tmp_path):
    world = _t15_world()
    nf = world["raw"]["not_found"]
    bad_q = nf[0]["query"]

    def resolver(query, prompt):
        if query == bad_q:
            return json.dumps({"results": [{"page": "wiki/notes/n-03.md", "heading": None}]})
        return json.dumps({"results": []}) if query in {r["query"] for r in nf} else _T15Fake._resolve(fk, query, prompt)

    fk = _T15Fake(world)
    fk.resolver = resolver
    _, _, bundle = _t15_suite(tmp_path, fake=fk)
    assert bundle["rejected"]["resolve_miss"] == 1
    assert len([i for i in bundle["holdout"] if i["stratum"] == "not_found"]) == 10


def test_t15_a_stratum_with_zero_survivors_yields_coverage_not_ok(tmp_path):
    world = _t15_world()
    fk = _T15Fake(world, author=lambda sid, prompt: json.dumps(
        {"candidates": [] if sid == "temporal" else world["raw"][sid]}))
    _, _, bundle = _t15_suite(tmp_path, fake=fk)
    assert bundle["coverage"]["ok"] is False
    assert {"pool": "holdout", "stratum": "temporal", "have": 0, "need": 10} in bundle["short"]
    assert {"pool": "reserve", "stratum": "temporal", "have": 0, "need": 5} in bundle["short"]
    assert len(bundle["holdout"]) == 150      # every other stratum is full: short is reported, never padded


def test_t15_unparseable_author_output_is_counted_not_fatal(tmp_path):
    world = _t15_world()
    fk = _T15Fake(world, author=lambda sid, prompt: "sorry, no JSON here" if sid == "alias" else json.dumps(
        {"candidates": world["raw"][sid]}))
    _, _, bundle = _t15_suite(tmp_path, fake=fk)
    # every failed attempt is counted: bounded re-asks in the first pass and in each bounded top-up round
    assert bundle["rejected"]["unparseable"] == A.AUTHOR_PARSE_ATTEMPTS * (1 + A.AUTHOR_TOPUP_ROUNDS)
    assert bundle["coverage"]["ok"] is False and any(x["stratum"] == "alias" for x in bundle["short"])


def test_t15_author_output_may_be_fenced_or_a_bare_list(tmp_path):
    world = _t15_world()

    def author(sid, prompt):
        body = json.dumps(world["raw"][sid])
        return (FENCE + "json\n" + body + "\n" + FENCE) if len(sid) % 2 else ("Here you go:\n" + body)

    _, _, bundle = _t15_suite(tmp_path, fake=_T15Fake(world, author=author))
    assert bundle["accepted"] == 320


def test_t15_forced_stratum_and_grading_cannot_be_chosen_by_the_author(tmp_path):
    world = _t15_world()
    rows = copy.deepcopy(world["raw"]["hash"])
    for r in rows:
        r.update(stratum="not_found", grading="abstain", id="f" * 32, provenance={"author": "x", "reviewer": "y"})
    fk = _T15Fake(world, author=lambda sid, prompt: json.dumps({"candidates": rows if sid == "hash" else world["raw"][sid]}))
    _, _, bundle = _t15_suite(tmp_path, fake=fk)
    hashes = [i for i in bundle["holdout"] + bundle["reserve"] if i["stratum"] == "hash"]
    assert len(hashes) == 15 and all(i["grading"] == "rank" and i["id"] != "f" * 32 for i in hashes)
    assert all(i["provenance"] == {"author": "opus", "reviewer": "sonnet"} for i in hashes)


def test_t15_prompt_digest_changes_with_any_template_or_rubric_byte(tmp_path):
    d0 = A.author_prompt_digest(RUBRIC, TEMPLATES)
    assert re.fullmatch(r"[0-9a-f]{64}", d0)
    assert A.author_prompt_digest(RUBRIC + "!", TEMPLATES) != d0
    for role in TEMPLATES:
        t = dict(TEMPLATES, **{role: TEMPLATES[role] + " "})
        assert A.author_prompt_digest(RUBRIC, t) != d0


def test_t15_audit_files_hold_prompts_and_raw_outputs_at_0600(tmp_path):
    audit = tmp_path / "authoring" / "run1"
    _, fake, _ = _t15_suite(tmp_path, per=20, audit_dir=audit)
    files = sorted(audit.iterdir())
    assert len(files) == 2 * len(fake.calls)
    assert all(_t15_modes(f) == 0o600 for f in files) and _t15_modes(audit) == 0o700
    blob = b"".join(f.read_bytes() for f in files)
    assert TEMPLATES["author"].encode() in blob and b"QUERY: " in blob


def test_t15_author_suite_validates_models_and_templates(tmp_path):
    corpus = _t15_corpus(tmp_path)
    fk = _T15Fake(_t15_world())
    with pytest.raises(ValueError):
        A.author_suite(SPEC, RUBRIC, [], corpus, fk, {"author": "opus"}, seed=1, templates=TEMPLATES, dev_sha256="d" * 64)
    with pytest.raises(ValueError):
        A.author_suite(SPEC, RUBRIC, [], corpus, fk, MODELS, seed=1, templates={"author": "x"}, dev_sha256="d" * 64)
    with pytest.raises(ValueError):
        A.author_suite(SPEC, RUBRIC, [], corpus, fk, dict(MODELS, reviewer="bad model;"), seed=1,
                       templates=TEMPLATES, dev_sha256="d" * 64)


# --------------------------------------------------------------------------------------------- seal_suite

def _t15_paths(tmp_path):
    p = SealPaths.for_root(tmp_path / "root")
    for d in (p.sets_dir, p.keys_dir, p.runs_dir, p.corpus_dir):
        d.mkdir(parents=True, exist_ok=True)
    return p


def test_t15_seal_suite_writes_ciphertext_a_signed_manifest_and_counts_only(tmp_path):
    paths = _t15_paths(tmp_path)
    corpus, fake, bundle = _t15_suite(tmp_path)
    seams, signers = _t15_seams(tmp_path)
    pub = A.seal_suite(bundle, paths, now=lambda: "2026-10-02T10:00:00Z", **seams)
    for f in (sealed_store.holdout_age(paths), sealed_store.reserve_age(paths),
              sealed_store.canaries_age(paths)):
        assert f.is_file() and _t15_modes(f) == 0o600
    assert _t15_modes(sealed_store.manifest(paths)) == 0o600
    cipher = sealed_store.holdout_age(paths).read_bytes()
    for item in bundle["holdout"][:10]:
        assert item["query"].encode() not in cipher
    dec = [json.loads(ln) for ln in _t15_fake_decrypt(sealed_store.holdout_age(paths)).decode().splitlines()]
    assert sorted(i["id"] for i in dec) == sorted(i["id"] for i in bundle["holdout"])
    sealed = M.verify(sealed_store.manifest(paths), sealed_store.manifest_sig(paths), signers)
    assert sealed == pub
    M.assert_no_per_item_digests(pub)
    assert pub["holdout_age_sha256"] == hashlib.sha256(cipher).hexdigest()
    assert pub["reserve_age_sha256"] == hashlib.sha256(sealed_store.reserve_age(paths).read_bytes()).hexdigest()
    assert pub["dev_sha256"] == "d" * 64
    assert pub["corpus_sha256"] == bundle["corpus_sha256"]
    assert pub["strata_counts"]["holdout"] == {s: 10 for s in STRATA}
    assert pub["strata_counts"]["reserve"] == {s: 5 for s in STRATA}
    assert pub["accepted"] == 320 and pub["short"] == [] and pub["sequence"] == 1
    assert pub["models"] == MODELS and pub["prompt_sha256"] == bundle["prompt_sha256"]
    assert pub["burn_ledger"] == [] and re.fullmatch(r"[0-9a-f]{16}", pub["suite_id"])
    dump = json.dumps(pub)
    for item in bundle["holdout"] + bundle["reserve"]:
        assert item["query"] not in dump and item["id"] not in dump


def test_t15_seal_suite_records_short_strata_in_the_manifest(tmp_path):
    world = _t15_world()
    fk = _T15Fake(world, author=lambda sid, prompt: json.dumps(
        {"candidates": [] if sid == "temporal" else world["raw"][sid]}))
    paths = _t15_paths(tmp_path)
    _, _, bundle = _t15_suite(tmp_path, fake=fk)
    seams, _ = _t15_seams(tmp_path)
    pub = A.seal_suite(bundle, paths, **seams)
    assert {"pool": "holdout", "stratum": "temporal", "have": 0, "need": 10} in pub["short"]
    assert pub["strata_counts"]["holdout"]["temporal"] == 0


def test_t15_seal_suite_calls_make_canaries_with_a_count_and_encrypts_them(tmp_path):
    paths = _t15_paths(tmp_path)
    _, _, bundle = _t15_suite(tmp_path)
    seams, _ = _t15_seams(tmp_path)
    asked = []

    def make(n):
        asked.append(n)
        return ["zc-%024x" % (0xF00 + i) for i in range(n)]

    A.seal_suite(bundle, paths, **dict(seams, make_canaries=make))
    assert asked == [A.AUTHOR_CANARIES]
    plain = _t15_fake_decrypt(sealed_store.canaries_age(paths)).decode().split()
    assert len(plain) == A.AUTHOR_CANARIES and len(set(plain)) == len(plain)


def test_t15_seal_suite_refuses_to_overwrite_an_existing_sealed_suite(tmp_path):
    paths = _t15_paths(tmp_path)
    _, _, bundle = _t15_suite(tmp_path)
    seams, _ = _t15_seams(tmp_path)
    A.seal_suite(bundle, paths, **seams)
    def _snap():
        return (sealed_store.active_seq(paths),
                sealed_store.holdout_age(paths).read_bytes(), sealed_store.reserve_age(paths).read_bytes(),
                sealed_store.manifest(paths).read_bytes(), sealed_store.manifest_sig(paths).read_bytes(),
                sealed_store.canaries_age(paths).read_bytes())
    before = _snap()
    with pytest.raises(SealRefusal) as ei:
        A.seal_suite(bundle, paths, **seams)
    assert ei.value.code == "BAD_ARGS"
    assert _snap() == before


def test_t15_seal_suite_requires_a_dev_digest_and_valid_canaries_and_working_encrypt(tmp_path):
    paths = _t15_paths(tmp_path)
    _, _, bundle = _t15_suite(tmp_path)
    seams, _ = _t15_seams(tmp_path)
    with pytest.raises(SealRefusal):
        A.seal_suite(dict(bundle, dev_sha256=None), paths, **seams)
    with pytest.raises(SealRefusal):
        A.seal_suite(bundle, paths, **dict(seams, make_canaries=lambda n: ["same"] * n))
    with pytest.raises(SealRefusal):
        A.seal_suite(bundle, paths, **dict(seams, encrypt=lambda plain, out: None))     # wrote nothing
    assert not sealed_store.manifest(paths).exists()


# ------------------------------------------------------------------------------------------- author_main

def _t15_argv(tmp_path, paths, extra=()):
    dev = paths.sets_dir / "dev-ref.jsonl"
    dev.write_text("".join(json.dumps(_t15_item(tag="dev%d" % i, query=_t15_query("devfile%d" % i))) + "\n"
                           for i in range(4)))
    return ["--spec", str(REPO / "eval" / "z1b" / "spec.json"), "--rubric", str(REPO / "eval" / "z1b" / "rubric.md"),
            "--prompts", str(REPO / "eval" / "z1b" / "prompts"), "--seed", "5",
            "--workspace", str(tmp_path / "author-ws"), *extra]


def _t15_run_main(tmp_path, fake, extra=(), **over):
    paths = _t15_paths(tmp_path)
    corpus = _t15_corpus(tmp_path / "c")
    for f in corpus.rglob("*"):
        if f.is_file():
            dest = paths.corpus_dir / f.relative_to(corpus)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(f.read_bytes())
    seams, signers = _t15_seams(tmp_path)
    argv = _t15_argv(tmp_path, paths, extra)
    # Rev 3 #2: draft (as zurvanauthor) writes the workspace bundle; seal (as zurvaneval) encrypts+signs.
    draft_over = {k: v for k, v in over.items() if k in ("runner", "now")}
    # In production draft (zurvanauthor) and seal (zurvaneval) are separate processes with separate stdout.
    # Here they share one process, so the draft's counts output is captured away; only the seal manifest
    # reaches capsys, matching the real seal-phase terminal.
    _draft_out = io.StringIO()
    with contextlib.redirect_stdout(_draft_out):
        rc_draft = A.author_main(["draft", *argv], paths=paths, runner=fake, **draft_over)
    if rc_draft >= 2:
        sys.stdout.write(_draft_out.getvalue())  # a draft refusal/internal is the result; surface its code
        return paths, signers, rc_draft
    seal_over = {k: v for k, v in over.items() if k in ("encrypt", "sign", "make_canaries", "now")}
    kw = dict(paths=paths, **seams)
    kw.update(seal_over)
    return paths, signers, A.author_main(["seal", *argv], **kw)


def test_t15_author_main_prints_only_the_public_manifest_and_nothing_sealed(tmp_path, capsys):
    world = _t15_world()
    sentinel_q = world["raw"]["hash"][0]["query"]
    fk = _T15Fake(world, reviewer=lambda cands, prompt: json.dumps(
        {"verdicts": [{"n": c["n"], "keep": True, "reason": "SENTINEL-REVIEW-REASON-77"} for c in cands]}))
    paths, signers, rc = _t15_run_main(tmp_path, fk)
    cap = capsys.readouterr()
    assert rc == 0 and cap.err == ""
    out = json.loads(cap.out)
    assert out == M.verify(sealed_store.manifest(paths), sealed_store.manifest_sig(paths), signers)
    assert out["strata_counts"]["holdout"] == {s: 10 for s in STRATA}
    haystack = cap.out + cap.err
    for q in world["truth"]:
        assert q not in haystack
    for tag in ("SENTINEL-REVIEW-REASON-77", "wiki/notes", "n-0", "Zzt Heading", sentinel_q):
        assert tag not in haystack
    assert len(cap.out.splitlines()) == 1


def test_t15_author_main_keeps_prompts_and_raw_outputs_only_under_the_eval_home_at_0600(tmp_path):
    fk = _T15Fake(_t15_world())
    paths, _, rc = _t15_run_main(tmp_path, fk)
    assert rc == 0
    # Rev 3 #2: the plaintext author audit lives in the zurvanauthor WORKSPACE (author-owned), not the
    # eval home. The draft identity never writes under the key owner's home.
    runs = tmp_path / "author-ws" / "authoring"
    dirs = [d for d in runs.iterdir() if d.is_dir()]
    assert len(dirs) == 1 and _t15_modes(dirs[0]) == 0o700 and _t15_modes(runs) == 0o700
    # beside it, the run's identity (models + digests, no model text) that a resumed draft matches against
    assert [f.name for f in runs.iterdir() if not f.is_dir()] == [dirs[0].name + ".json"]
    assert _t15_modes(runs / (dirs[0].name + ".json")) == 0o600
    files = list(dirs[0].iterdir())
    assert len(files) == 2 * len(fk.calls) and all(_t15_modes(f) == 0o600 for f in files)
    for f in (sealed_store.holdout_age(paths), sealed_store.reserve_age(paths),
              sealed_store.canaries_age(paths)):
        assert _t15_modes(f) == 0o600


def test_t15_author_main_exit_code_is_nonzero_when_a_stratum_is_short(tmp_path, capsys):
    world = _t15_world()
    fk = _T15Fake(world, author=lambda sid, prompt: json.dumps(
        {"candidates": [] if sid == "path" else world["raw"][sid]}))
    paths, _, rc = _t15_run_main(tmp_path, fk)
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and {"pool": "holdout", "stratum": "path", "have": 0, "need": 10} in out["short"]


def test_t15_author_main_refusals_print_only_a_code_and_never_echo_arguments(tmp_path, capsys):
    paths = _t15_paths(tmp_path)
    rc = A.author_main(["--spec", "x", "--evil-flag-SENTINEL-ARG", "1"], paths=paths, runner=_T15Fake(_t15_world()))
    cap = capsys.readouterr()
    assert rc == 2 and cap.err == ""
    assert json.loads(cap.out) == {"ok": False, "code": "BAD_ARGS"}
    assert "SENTINEL" not in cap.out


@pytest.mark.parametrize("argv", [
    [], ["--spec"], ["--spec", "a", "--spec", "b"], ["--spec", "a", "--rubric", "b"],
    ["--seed", "notint"], ["--author-model", "bad model"], ["positional"],
])
def test_t15_author_main_rejects_malformed_argv(tmp_path, capsys, argv):
    paths = _t15_paths(tmp_path)
    rc = A.author_main(argv, paths=paths, runner=_T15Fake(_t15_world()))
    assert rc == 2 and json.loads(capsys.readouterr().out)["code"] == "BAD_ARGS"


def test_t15_author_main_requires_distinct_author_and_reviewer_models(tmp_path, capsys):
    fk = _T15Fake(_t15_world())
    paths, _, rc = _t15_run_main(tmp_path, fk, extra=("--author-model", "opus", "--reviewer-model", "opus"))
    assert rc == 2 and json.loads(capsys.readouterr().out)["code"] == "BAD_ARGS" and fk.calls == []


def test_t15_author_main_missing_dev_ref_is_refused_before_any_model_call(tmp_path, capsys):
    fk = _T15Fake(_t15_world())
    paths = _t15_paths(tmp_path)
    seams, _ = _t15_seams(tmp_path)
    argv = ["--spec", str(REPO / "eval" / "z1b" / "spec.json"), "--rubric", str(REPO / "eval" / "z1b" / "rubric.md"),
            "--prompts", str(REPO / "eval" / "z1b" / "prompts")]
    rc = A.author_main(argv, paths=paths, runner=fk, **seams)
    assert rc == 2 and json.loads(capsys.readouterr().out)["code"] == "BAD_ARGS" and fk.calls == []


def test_t15_author_main_internal_errors_go_to_the_sealed_log_not_the_streams(tmp_path, capsys):
    def boom(role, model, prompt, *, cwd):
        raise RuntimeError("SENTINEL-EXC-TEXT with query " + prompt[-30:])

    paths, _, rc = _t15_run_main(tmp_path, boom)
    cap = capsys.readouterr()
    assert rc == 3 and cap.err == "" and json.loads(cap.out) == {"ok": False, "code": "INTERNAL"}
    assert "SENTINEL" not in cap.out
    # 2026-12-14: the draft runs as zurvanauthor, which cannot write the eval home's runs/ (Rev 3 #2), so its
    # traceback goes to its own workspace; the old runs/ path silently dropped it in production.
    log = tmp_path / "author-ws" / "errors.log"
    assert log.is_file() and _t15_modes(log) == 0o600 and b"SENTINEL-EXC-TEXT" in log.read_bytes()
    assert not (paths.runs_dir / "errors.log").exists()
    assert not sealed_store.holdout_age(paths).exists() and not sealed_store.manifest(paths).exists()


def test_t15_author_main_public_out_copy_verifies_byte_for_byte(tmp_path, capsys):
    fk = _T15Fake(_t15_world())
    pub = tmp_path / "public"
    paths, signers, rc = _t15_run_main(tmp_path, fk, extra=("--public-out", str(pub)))
    assert rc == 0
    assert (pub / "manifest.json").read_bytes() == sealed_store.manifest(paths).read_bytes()
    M.verify(pub / "manifest.json", pub / "manifest.json.sig", signers)
    assert _t15_modes(pub / "manifest.json") == 0o644


def test_t15_author_main_dev_digest_is_the_whole_file_digest(tmp_path, capsys):
    fk = _T15Fake(_t15_world())
    paths, _, rc = _t15_run_main(tmp_path, fk)
    out = json.loads(capsys.readouterr().out)
    assert out["dev_sha256"] == hashlib.sha256((paths.sets_dir / "dev-ref.jsonl").read_bytes()).hexdigest()


def test_t15_the_wrapper_entry_point_is_author_main_not_main():
    assert callable(A.author_main) and not hasattr(A, "main")


def test_t15_production_runner_binary_is_the_pinned_broker_copy():
    p = SealPaths.real()
    assert A.author_default_claude(p) == p.broker_bin / "claude"
    assert ".local" not in str(A.author_default_claude(p))


# ------------------------------------------------------------------------------------- tracked prompts

@pytest.mark.parametrize("name", ["author", "reviewer", "resolver", "dev-author"])
def test_t15_tracked_prompts_are_public_and_content_free(name):
    text = (REPO / "eval" / "z1b" / "prompts" / (name + ".md")).read_text()
    assert len(text) > 400 and FENCE not in text
    assert not re.search(r"wiki/[a-z0-9_-]+/[a-z0-9_-]+\.md", text)       # no concrete page names
    assert not re.search(r"[0-9a-f]{32,}", text)                          # no digests or ids


def test_t15_tracked_rubric_names_every_stratum_and_the_leak_rules():
    text = (REPO / "eval" / "z1b" / "rubric.md").read_text()
    for sid in STRATA:
        assert sid in text
    assert FENCE not in text and "leak" in text.lower() and "ground" in text.lower()


def test_t15_the_role_prompts_state_their_output_format_and_the_resolver_stays_blind():
    root = REPO / "eval" / "z1b" / "prompts"
    assert "candidates" in (root / "author.md").read_text()
    assert "verdicts" in (root / "reviewer.md").read_text()
    resolver = (root / "resolver.md").read_text()
    assert "results" in resolver and "QUERY" in resolver
    assert "target" not in resolver.lower().replace("targeted", "")


def test_t15_templates_load_from_the_prompts_dir_and_refuse_missing_files(tmp_path):
    t = A.author_load_templates(REPO / "eval" / "z1b" / "prompts")
    assert set(t) == {"author", "reviewer", "resolver"} and all(t.values())
    with pytest.raises(SealRefusal) as ei:
        A.author_load_templates(tmp_path)
    assert ei.value.code == "BAD_ARGS"


# ------------------------------------------------------------------------------------- real age binary

@pytest.mark.skipif(not (os.path.exists("/opt/homebrew/bin/age") and os.path.exists("/opt/homebrew/bin/age-keygen")),
                    reason="age is not installed on this machine")
def test_t15_production_encrypt_round_trips_with_the_real_age_binary(tmp_path):
    paths = SealPaths.for_root(tmp_path / "root")
    paths.broker_bin.mkdir(parents=True)
    paths.keys_dir.mkdir(parents=True)
    (paths.broker_bin / "age").symlink_to("/opt/homebrew/bin/age")
    subprocess.run(["/opt/homebrew/bin/age-keygen", "-o", str(paths.keys_dir / "age.key")], check=True,
                   capture_output=True)
    paths.eval_home.mkdir(parents=True, exist_ok=True)
    out = tmp_path / "set.age"
    A.author_age_encrypt(paths)(b"sealed query text\n", out)
    assert out.is_file() and b"sealed query text" not in out.read_bytes()
    plain = subprocess.run(["/opt/homebrew/bin/age", "-d", "-i", str(paths.keys_dir / "age.key"), str(out)],
                           check=True, capture_output=True).stdout
    assert plain == b"sealed query text\n"


def test_t15_production_encrypt_failure_is_a_bare_internal_refusal(tmp_path):
    paths = SealPaths.for_root(tmp_path / "root")           # no age binary, no key: nothing to run
    with pytest.raises(SealRefusal) as ei:
        A.author_age_encrypt(paths)(b"x", tmp_path / "o.age")
    assert ei.value.code == "INTERNAL"


def test_t15_author_candidate_headroom_covers_the_measured_worst_stratum_yield():
    """Regression (operator run, 2026-10-05): with 20 candidates per stratum the real sealed drafting run came back
    SHORT -- RESERVE 79/80, one stratum yielding 14 of 20 (70%) after review + re-solve, every other stratum >= 15.
    A short suite FAILS gate 8 (never padded, never redefined). The minimums are unchanged; the author now drafts
    enough candidates that the worst measured per-stratum yield still fills HOLDOUT + RESERVE for every stratum."""
    import math
    spec = json.loads((Path(__file__).resolve().parent.parent / "eval" / "z1b" / "spec.json").read_text())
    worst_measured_yield = 14 / 20
    for s in spec["strata"]:
        need = s["min_holdout"] + s["min_reserve"]
        assert math.floor(A.AUTHOR_PER_STRATUM * worst_measured_yield) >= need, (s["id"], A.AUTHOR_PER_STRATUM, need)
    assert A.AUTHOR_PER_STRATUM <= 30                          # bounded: headroom, not an unbounded spend


# ------------------------------------------------------------------ re-ask + per-stratum top-up (operator run 2026-10-05)

def _t15_round_author(world, per, *, bad=None, bad_times=0):
    """An author hook that returns FRESH candidates on each call for a stratum (round-tagged queries, registered in
    the truth table so the fake resolver can resolve them). `bad`/`bad_times`: that stratum's first N replies are
    malformed JSON (an unescaped quote mid-object), as the real Opus reply was."""
    rounds = {}

    def author(sid, prompt):
        k = rounds.get(sid, 0)
        rounds[sid] = k + 1
        if sid == bad and k < bad_times:
            return '{"candidates": [{"query": "broken "quote" here", "difficulty": "easy"}]}'
        si = STRATA.index(sid)
        grading = BY_ID[sid]["grading"]
        n_t = 0 if grading == "abstain" else (2 if grading == "set" else 1)
        rows = []
        for i in range(per):
            q = _t15_query("%s-r%d-%d" % (sid, k, i))
            targets = [{"page": "wiki/notes/n-%02d.md" % ((si * per + i + j + k * 7) % 60),
                        "locator": {"kind": "page", "value": ""}} for j in range(n_t)]
            rows.append({"query": q, "difficulty": DIFFS[i % 3], "targets": targets})
            world["truth"][q] = targets
        return json.dumps({"candidates": rows})
    author.rounds = rounds
    return author


def _t15_need(sid):
    return BY_ID[sid]["min_holdout"] + BY_ID[sid]["min_reserve"]


def test_t15_author_reply_that_does_not_parse_is_re_asked(tmp_path):
    """Regression: one malformed author reply silently dropped a WHOLE stratum (hash: 0 of 15) on the real run.
    The author is re-asked; the stratum fills; the failed attempt is still counted as unparseable."""
    world = _t15_world(20)
    author = _t15_round_author(world, 20, bad="hash", bad_times=1)
    _c, fake, b = _t15_suite(tmp_path, fake=_T15Fake(world, author=author))
    assert author.rounds["hash"] == 2 and b["rejected"]["unparseable"] == 1
    # the re-ask is IMMEDIATE (before any review) -- not a later top-up round masking a dropped stratum
    roles = [(c[0], re.search(r"^STRATUM_ID: (\w+)$", c[2], re.M).group(1) if c[0] == "author" else None)
             for c in fake.calls]
    hash_calls = [i for i, (r, sid) in enumerate(roles) if r == "author" and sid == "hash"]
    first_review = next(i for i, (r, _s) in enumerate(roles) if r == "reviewer")
    assert len(hash_calls) == 2 and hash_calls[1] < first_review
    assert b["coverage"]["holdout"]["hash"] >= BY_ID["hash"]["min_holdout"]
    assert b["coverage"]["reserve"]["hash"] >= BY_ID["hash"]["min_reserve"]
    assert b["coverage"]["ok"] is True


def test_t15_author_re_ask_is_bounded_and_a_hopeless_stratum_stays_short(tmp_path):
    world = _t15_world(20)
    author = _t15_round_author(world, 20, bad="hash", bad_times=10 ** 6)
    _c, fake, b = _t15_suite(tmp_path, fake=_T15Fake(world, author=author))
    # initial attempts + each bounded top-up round's attempts, never more
    assert author.rounds["hash"] == A.AUTHOR_PARSE_ATTEMPTS * (1 + A.AUTHOR_TOPUP_ROUNDS)
    assert b["coverage"]["holdout"]["hash"] == 0 and b["coverage"]["ok"] is False      # short, never padded
    assert any(s["stratum"] == "hash" for s in b["short"])
    assert all(author.rounds[s] == 1 for s in STRATA if s != "hash")                    # nobody else re-asked


def test_t15_low_yield_stratum_is_topped_up_and_fills(tmp_path):
    """Regression: `semantic` yielded 13/24 on the real run (RESERVE short). A stratum below HOLDOUT+RESERVE after
    review + re-solve gets a fresh batch for THAT stratum only; the new candidates go through the same checks."""
    world = _t15_world(20)
    author = _t15_round_author(world, 20)

    def resolver(query, prompt):
        # round-0 semantic items mostly fail to re-solve (8 of 20 resolve); later rounds resolve normally
        tag = _t15_tag_of(world, query, "semantic")
        if tag.startswith("semantic-r0-") and int(tag.rsplit("-", 1)[1]) >= 8:
            return json.dumps({"results": []})
        return fake._resolve(query, prompt)
    fake = _T15Fake(world, author=author, resolver=resolver)
    _c, _f, b = _t15_suite(tmp_path, fake=fake)
    assert author.rounds["semantic"] == 2                                   # one top-up round was enough
    assert all(author.rounds[s] == 1 for s in STRATA if s != "semantic")    # extra calls only where needed
    assert b["coverage"]["reserve"]["semantic"] >= BY_ID["semantic"]["min_reserve"] and b["coverage"]["ok"] is True
    assert b["rejected"]["resolve_miss"] == 12


def test_t15_top_up_is_bounded_and_never_pads(tmp_path):
    world = _t15_world(20)
    author = _t15_round_author(world, 20)
    fake = _T15Fake(world, author=author)
    base = fake._resolve
    fake.resolver = lambda q, p: (json.dumps({"results": []}) if _t15_tag_of(world, q, "semantic").startswith("semantic-")
                                  else base(q, p))
    _c, _f, b = _t15_suite(tmp_path, fake=fake)
    assert author.rounds["semantic"] == 1 + A.AUTHOR_TOPUP_ROUNDS
    assert b["coverage"]["holdout"]["semantic"] == 0 and b["coverage"]["ok"] is False
    assert any(s["stratum"] == "semantic" for s in b["short"])
    assert 1 <= A.AUTHOR_TOPUP_ROUNDS <= 3 and 2 <= A.AUTHOR_PARSE_ATTEMPTS <= 5


def test_t15_top_up_candidates_are_deduplicated_against_earlier_rounds(tmp_path):
    """A top-up reply that repeats round-1 questions adds nothing: every repeat is rejected as a duplicate of an
    item already kept (filters run over earlier-kept + new, earlier wins), so nothing is double-counted."""
    world = _t15_world(20)
    calls = {"n": 0}

    def author(sid, prompt):
        if sid == "semantic":
            calls["n"] += 1
        return json.dumps({"candidates": world["raw"][sid]})               # identical every round
    fake = _T15Fake(world, author=author)
    base = fake._resolve
    sem = {r["query"] for r in world["raw"]["semantic"]}
    misses = set(sorted(sem)[8:])                                         # 12 of 20 semantic miss re-solve
    fake.resolver = lambda q, p: json.dumps({"results": []}) if q in misses else base(q, p)
    _c, _f, b = _t15_suite(tmp_path, fake=fake)
    assert calls["n"] == 1 + A.AUTHOR_TOPUP_ROUNDS
    assert b["rejected"]["exact_dup"] == 20 * A.AUTHOR_TOPUP_ROUNDS       # every repeat rejected
    assert b["accepted"] == 15 * 20 + 8                                   # no duplicate ever accepted


def _t15_tag_of(world, query, sid):
    """Recover the generator tag of a query (round-tagged author hook) -- test helper only."""
    for k in range(0, 8):
        for i in range(0, 64):
            for s in STRATA:
                if _t15_query("%s-r%d-%d" % (s, k, i)) == query:
                    return "%s-r%d-%d" % (s, k, i)
    return ""


# ------------------------------------------------------------------ corpus-quote filter (operator gate 2026-10-05)

_T15_LONG = ("the integrity sweep verifies every sealed generation digest before promotion and records "
             "0f3c9a7e5b2d4f61a8c0e9b7d3f2a1c4e6b8d0f2a4c6e8b0d2f4a6c8e0b2d4f6 as the pinned value")


def _t15_quote_corpus(tmp_path):
    corpus = _t15_corpus(tmp_path)
    (corpus / "wiki" / "notes" / "n-05.md").write_text("# Zzt Heading 05 Quorum\n\n" + _T15_LONG + "\n")
    return corpus


def test_t15_corpus_quote_ids_flags_a_query_that_quotes_a_page_and_spares_a_paraphrase(tmp_path):
    """Regression: the real leak scan burned 8 sealed items -- queries quoting >=64 informative corpus bytes
    (e.g. a full sha256) that development transcripts contained because a DEV-authoring agent had READ the page.
    The authoring filter uses the scanner's own matcher, so it rejects exactly what the scanner would flag."""
    corpus = _t15_quote_corpus(tmp_path)
    quoting = _t15_item("hash", query="which value does " + _T15_LONG[60:170] + " name", tag="q1")
    paraphrase = _t15_item("hash", query="which digest gets pinned when a generation is swept and promoted",
                           tag="q2")
    whole = _t15_item("semantic", query=_T15_LONG[:120], tag="q3")                 # the page contains it whole
    got = A.author_corpus_quote_ids([quoting, paraphrase, whole], corpus)
    assert got == {quoting["id"], whole["id"]}


def test_t15_suite_rejects_corpus_quotes_and_accepts_nothing_the_scanner_would_burn(tmp_path):
    """Composition: whatever the author ACCEPTS, the real scan.scan() over a transcript that contains every
    corpus page (what a DEV-authoring session's tool results look like) reports no item hit."""
    from scripts.eval_seal import scan as S
    world = _t15_world(20)
    sid = "hash"
    bad_q = "which value does " + _T15_LONG[60:170] + " name"
    # EXACTLY min_holdout + min_reserve candidates in this stratum: an unfiltered quote would HAVE to be selected,
    # so the assertions below cannot pass vacuously by the quote simply not being drawn
    need = BY_ID[sid]["min_holdout"] + BY_ID[sid]["min_reserve"]
    world["raw"][sid] = [{"query": bad_q, "difficulty": "easy",
                          "targets": [{"page": "wiki/notes/n-05.md", "locator": {"kind": "page", "value": ""}}]}] \
        + world["raw"][sid][:need - 1]
    world["truth"][bad_q] = world["raw"][sid][0]["targets"]
    corpus = _t15_quote_corpus(tmp_path)
    fake = _T15Fake(world)
    b = A.author_suite(SPEC, RUBRIC, [], corpus, fake, MODELS, seed=7, templates=TEMPLATES, dev_sha256="d" * 64)
    assert b["rejected"]["corpus_quote"] >= 1
    accepted = b["holdout"] + b["reserve"]
    assert bad_q not in {i["query"] for i in accepted}
    transcript = tmp_path / "transcripts"
    transcript.mkdir()
    blob = "".join(p.read_text(errors="replace") for p in sorted(corpus.rglob("*.md")))
    (transcript / "session.jsonl").write_text(blob)
    res = S.scan([str(transcript)], [], {i["id"]: i["query"] for i in accepted})
    assert res["hits"] == [], res["hits"]                                         # nothing the scanner would burn


def test_t15_corpus_quote_is_a_named_rejection_reason():
    assert "corpus_quote" in A.AUTHOR_REJECT_REASONS


# ---- resumable drafting (2026-12-14): a stopped draft replays its recorded calls instead of paying again ----

class _T15Stop(Exception):
    pass


def _t15_stopping(fake, after):
    """Wraps a fake runner so that the call after `after` successful calls fails like a spent usage limit."""
    def run(role, model, prompt, *, cwd):
        if len(fake.calls) >= after:
            raise SealRefusal("INTERNAL")
        return fake(role, model, prompt, cwd=cwd)
    return run


def test_t15_a_stopped_draft_resumes_from_its_recorded_calls_and_matches_an_uninterrupted_run(tmp_path):
    corpus = _t15_corpus(tmp_path)
    ws = tmp_path / "ws" / "authoring"
    whole = _T15Fake(_t15_world(20))
    full = A.author_suite(SPEC, RUBRIC, [], corpus, whole, MODELS, seed=7, templates=TEMPLATES, dev_sha256="d" * 64)
    first = _T15Fake(_t15_world(20))
    with pytest.raises(SealRefusal):
        A.author_suite(SPEC, RUBRIC, [], corpus, _t15_stopping(first, 100), MODELS, seed=7, templates=TEMPLATES,
                       dev_sha256="d" * 64, audit_dir=ws / "run1")
    assert len(first.calls) == 100
    second = _T15Fake(_t15_world(20))
    bundle = A.author_suite(SPEC, RUBRIC, [], corpus, second, MODELS, seed=7, templates=TEMPLATES,
                            dev_sha256="d" * 64, audit_dir=ws / "run2")
    total = 100 + len(second.calls)
    assert bundle["replayed"] == 100
    assert total == bundle["replayed"] + len(second.calls)
    # drafting is deterministic given the replies: the resumed run sends exactly the uninterrupted run's
    # remaining prompts (selection itself is seeded over random ids, so the chosen items are not compared)
    assert [c[:3] for c in second.calls] == [c[:3] for c in whole.calls[100:]]
    assert bundle["rejected"] == full["rejected"] and bundle["accepted"] == full["accepted"]
    # the resumed run's own record is complete, so a third stop-and-resume can replay all of it
    assert len(list((ws / "run2").glob("*.out.txt"))) == total


def test_t15_resume_chains_across_two_stops(tmp_path):
    corpus = _t15_corpus(tmp_path)
    ws = tmp_path / "ws" / "authoring"
    for name, after in (("run1", 60), ("run2", 150)):
        fake = _T15Fake(_t15_world(20))
        with pytest.raises(SealRefusal):
            A.author_suite(SPEC, RUBRIC, [], corpus, _t15_stopping(fake, after), MODELS, seed=7,
                           templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / name)
    last = _T15Fake(_t15_world(20))
    bundle = A.author_suite(SPEC, RUBRIC, [], corpus, last, MODELS, seed=7, templates=TEMPLATES,
                            dev_sha256="d" * 64, audit_dir=ws / "run3")
    assert bundle["replayed"] == 60 + 150


def test_t15_no_replay_when_the_models_differ(tmp_path):
    corpus = _t15_corpus(tmp_path)
    ws = tmp_path / "ws" / "authoring"
    with pytest.raises(SealRefusal):
        A.author_suite(SPEC, RUBRIC, [], corpus, _t15_stopping(_T15Fake(_t15_world(20)), 50), MODELS, seed=7,
                       templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / "run1")
    other = dict(MODELS, author="claude-opus-other")
    fake = _T15Fake(_t15_world(20))
    bundle = A.author_suite(SPEC, RUBRIC, [], corpus, fake, other, seed=7, templates=TEMPLATES,
                            dev_sha256="d" * 64, audit_dir=ws / "run2")
    assert bundle["replayed"] == 0 and fake.calls[0][0] == "author"


def test_t15_no_replay_when_the_corpus_changed(tmp_path):
    corpus = _t15_corpus(tmp_path)
    ws = tmp_path / "ws" / "authoring"
    with pytest.raises(SealRefusal):
        A.author_suite(SPEC, RUBRIC, [], corpus, _t15_stopping(_T15Fake(_t15_world(20)), 50), MODELS, seed=7,
                       templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / "run1")
    page = sorted(p for p in corpus.rglob("*.md"))[0]
    page.write_text(page.read_text() + "\nedited\n")
    bundle = A.author_suite(SPEC, RUBRIC, [], corpus, _T15Fake(_t15_world(20)), MODELS, seed=7,
                            templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / "run2")
    assert bundle["replayed"] == 0


def test_t15_replay_stops_at_the_first_prompt_that_differs_and_goes_live(tmp_path):
    corpus = _t15_corpus(tmp_path)
    ws = tmp_path / "ws" / "authoring"
    with pytest.raises(SealRefusal):
        A.author_suite(SPEC, RUBRIC, [], corpus, _t15_stopping(_T15Fake(_t15_world(20)), 80), MODELS, seed=7,
                       templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / "run1")
    (ws / "run1" / "0031-resolver.prompt.txt").write_text("a prompt this run will never send")
    fake = _T15Fake(_t15_world(20))
    bundle = A.author_suite(SPEC, RUBRIC, [], corpus, fake, MODELS, seed=7, templates=TEMPLATES,
                            dev_sha256="d" * 64, audit_dir=ws / "run2")
    assert bundle["replayed"] == 30


def test_t15_replay_ignores_a_half_written_last_call_and_symlinks(tmp_path):
    corpus = _t15_corpus(tmp_path)
    ws = tmp_path / "ws" / "authoring"
    with pytest.raises(SealRefusal):
        A.author_suite(SPEC, RUBRIC, [], corpus, _t15_stopping(_T15Fake(_t15_world(20)), 40), MODELS, seed=7,
                       templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / "run1")
    (ws / "run1" / "0040-resolver.out.txt").unlink()            # a crash between the two writes of call 40
    os.symlink(str(ws / "run1"), str(ws / "linked"))
    (ws / "linked.json").write_bytes((ws / "run1.json").read_bytes())
    bundle = A.author_suite(SPEC, RUBRIC, [], corpus, _T15Fake(_t15_world(20)), MODELS, seed=7,
                            templates=TEMPLATES, dev_sha256="d" * 64, audit_dir=ws / "run2")
    assert bundle["replayed"] == 39


def test_t15_without_an_audit_dir_nothing_is_replayed(tmp_path):
    _, _, bundle = _t15_suite(tmp_path)
    assert bundle["replayed"] == 0


def test_t15_draft_main_resumes_in_the_same_workspace_and_reports_the_replay_count(tmp_path, capsys):
    fake = _T15Fake(_t15_world(24))
    paths, _, rc = _t15_run_main(tmp_path, _t15_stopping(fake, 70))
    assert rc == 2
    capsys.readouterr()
    again = _T15Fake(_t15_world(24))
    argv = _t15_argv(tmp_path, paths)
    rc = A.author_main(["draft", *argv], paths=paths, runner=again)
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert rc in (0, 1) and out["replayed"] == 70
