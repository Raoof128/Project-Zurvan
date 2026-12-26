import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
_retry = os.environ.pop("_ZURVAN_PYTHON_RETRY", None) if __name__ == "__main__" else None
try:
    import yaml  # noqa: F401 — the first dependency a bare interpreter lacks
except ImportError:
    # The launcher alone opts into fallback. Keep this guard strictly around
    # the dependency import: repeating an action after an error could write
    # twice. If neither interpreter works, report the original python3 error.
    if _retry in ("python", "python3") and not os.environ.get("ZURVAN_PYTHON"):
        if _retry == "python":
            os.environ["_ZURVAN_PYTHON_RETRY"] = "python3"
        try:
            os.execvp(_retry, [_retry, os.path.abspath(__file__), *sys.argv[1:]])
        except OSError:
            # The fallback interpreter disappeared after the launcher's check.
            pass
    # 2026-09-23: `python3 scripts/cli.py` under Homebrew's python3 died here
    # with a traceback, and the agent that hit it went on to import
    # `scripts.memory` directly. Name the launcher instead.
    sys.stderr.write(
        f"Zurvan's dependencies (PyYAML) are not installed for {sys.executable}.\n"
        "Run the CLI through the launcher, which picks an interpreter that has "
        "them:\n"
        f"  {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'zurvan')} "
        "<command> ...\n"
        "(it lives at scripts/zurvan; set ZURVAN_PYTHON to override the choice),"
        " or `uv run python scripts/cli.py ...`.\n")
    sys.exit(2)

import argparse
import subprocess
from pathlib import Path

from scripts.config import PROJECT_ROOT


# Keep the dispatch hooks replaceable by callers. Import their implementations
# only when used so help and argument errors need no knowledge or search stack.
def add_note(*args, **kwargs):
    from scripts.memory import add_note
    return add_note(*args, **kwargs)


def add_decision(*args, **kwargs):
    from scripts.memory import add_decision
    return add_decision(*args, **kwargs)


def add_question(*args, **kwargs):
    from scripts.memory import add_question
    return add_question(*args, **kwargs)


def search_memory(*args, **kwargs):
    from scripts.context_export import search_memory
    return search_memory(*args, **kwargs)


def _run_script(script_name: str, extra_args: list[str] | None = None,
                env: dict[str, str] | None = None) -> None:
    """Run a helper script with the current interpreter from the repo root and
    propagate its exit code. Previously these used a bare `python` and
    CWD-relative paths (broken from any other directory) and always exited 0
    even when the child failed (e.g. `zurvan eval search --min-top3`)."""
    # Helpers belong to this installation. The store may contain unrelated
    # scripts and a relative override must stay pinned when the child changes cwd.
    helper = Path(__file__).resolve().parent / script_name
    cmd = [sys.executable, str(helper)] + (extra_args or [])
    store = PROJECT_ROOT
    if os.environ.get("ZURVAN_ROOT"):
        store = Path(os.environ["ZURVAN_ROOT"]).resolve()
        env = {**(env or {}), "ZURVAN_ROOT": str(store)}
    # Preserve the original subprocess signature for ordinary CLI calls.
    extra = {"env": {**os.environ, **env}} if env else {}
    result = subprocess.run(cmd, cwd=str(store), **extra)
    if result.returncode != 0:
        sys.exit(result.returncode)

def _resolved_gold(value):
    """`--gold` defaults to None: the instrument cleartext is local-only.

    Resolving here rather than in the parser keeps the repo-relative path out of
    argparse defaults, where it would have been baked in at import time.
    """
    if value:
        return value
    from scripts.instruments import gold_path
    return str(gold_path())


def _split_global_project(args_list):
    """(workspace, remaining args): `--project X` switches workspace only when
    it comes BEFORE the subcommand.

    It used to be popped from anywhere, which shadowed `decision add
    --project`, the subject flag: the subcommand never saw it and the CLI
    re-executed itself in another workspace. On 2026-09-23 an agent that needed
    that flag imported `scripts.memory` instead, and three logical writes
    became six revisions. After the subcommand, `--project` is the
    subcommand's.
    """
    i = 0
    while i < len(args_list) and args_list[i].startswith("--"):
        if args_list[i] == "--project" and i + 1 < len(args_list):
            return args_list[i + 1], args_list[:i] + args_list[i + 2:]
        i += 2 if args_list[i] == "--project-root" else 1
    return None, args_list


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return number


def _register_project(subparsers) -> None:
    project_parser = subparsers.add_parser("project", help="Manage workspaces")
    project_sub = project_parser.add_subparsers(dest="action")
    
    p_reg = project_sub.add_parser("register")
    p_reg.add_argument("--name", required=True)
    p_reg.add_argument("--path", required=True)
    p_reg.add_argument("--force", action="store_true")
    
    project_sub.add_parser("list")
    project_sub.add_parser("current")
    
    p_use = project_sub.add_parser("use")
    p_use.add_argument("name")
    
    p_doc = project_sub.add_parser("doctor")
    p_doc.add_argument("name")
    
    p_snap = project_sub.add_parser("snapshot")
    p_snap.add_argument("name")
    
    p_search_all = project_sub.add_parser("search-all")
    p_search_all.add_argument("query")
    p_search_all.add_argument("--hybrid", action="store_true")
    p_search_all.add_argument("--limit", type=int, default=10)
    p_search_all.add_argument("--projects", nargs="+")
    p_search_all.add_argument("--strict", action="store_true")
    p_search_all.add_argument("--verbose", action="store_true")
    
    p_context_all = project_sub.add_parser("context-all")
    p_context_all.add_argument("--topic", required=True)
    p_context_all.add_argument("--hybrid", action="store_true")
    p_context_all.add_argument("--graph", action="store_true")
    p_context_all.add_argument("--limit", type=int, default=10)
    p_context_all.add_argument("--projects", nargs="+")
    p_context_all.add_argument("--strict", action="store_true")
    p_context_all.add_argument("--verbose", action="store_true")
    
    p_fed = project_sub.add_parser("federation")
    p_fed_sub = p_fed.add_subparsers(dest="fed_action")
    
    fed_stats = p_fed_sub.add_parser("stats")
    fed_stats.add_argument("--verbose", action="store_true")
    
    fed_doc = p_fed_sub.add_parser("doctor")
    fed_doc.add_argument("--strict", action="store_true")
    fed_doc.add_argument("--verbose", action="store_true")
    
    p_dec_all = project_sub.add_parser("decisions-all")
    p_dec_all.add_argument("--projects", nargs="+")
    p_dec_all.add_argument("--strict", action="store_true")
    p_dec_all.add_argument("--verbose", action="store_true")
    
    p_dec_sim = project_sub.add_parser("decisions-similar")
    p_dec_sim.add_argument("query")
    p_dec_sim.add_argument("--projects", nargs="+")
    p_dec_sim.add_argument("--limit", type=int, default=10)
    p_dec_sim.add_argument("--strict", action="store_true")
    p_dec_sim.add_argument("--verbose", action="store_true")
    
    p_dec_conf = project_sub.add_parser("decisions-conflicts")
    p_dec_conf.add_argument("--projects", nargs="+")
    p_dec_conf.add_argument("--strict", action="store_true")
    p_dec_conf.add_argument("--verbose", action="store_true")
    
    p_dec_stale = project_sub.add_parser("decisions-stale")
    p_dec_stale.add_argument("--days", type=int, default=90)
    p_dec_stale.add_argument("--projects", nargs="+")
    p_dec_stale.add_argument("--strict", action="store_true")
    p_dec_stale.add_argument("--verbose", action="store_true")
    
    p_dec_mem = project_sub.add_parser("decision-memory")
    p_dec_mem_sub = p_dec_mem.add_subparsers(dest="dec_action")
    p_dec_mem_rebuild = p_dec_mem_sub.add_parser("rebuild")
    p_dec_mem_rebuild.add_argument("--projects", nargs="+")
    p_dec_mem_rebuild.add_argument("--strict", action="store_true")
    p_dec_mem_rebuild.add_argument("--verbose", action="store_true")

    p_radar = project_sub.add_parser("radar")
    p_radar_sub = p_radar.add_subparsers(dest="radar_action")
    
    p_radar_scan = p_radar_sub.add_parser("scan")
    p_radar_scan.add_argument("--projects", nargs="+")
    p_radar_scan.add_argument("--strict", action="store_true")
    p_radar_scan.add_argument("--verbose", action="store_true")
    
    p_radar_contradictions = p_radar_sub.add_parser("contradictions")
    p_radar_contradictions.add_argument("--projects", nargs="+")
    p_radar_contradictions.add_argument("--strict", action="store_true")
    p_radar_contradictions.add_argument("--verbose", action="store_true")
    
    p_radar_policies = p_radar_sub.add_parser("policies")
    p_radar_policies.add_argument("--projects", nargs="+")
    p_radar_policies.add_argument("--strict", action="store_true")
    p_radar_policies.add_argument("--verbose", action="store_true")
    
    p_radar_drift = p_radar_sub.add_parser("drift")
    p_radar_drift.add_argument("--projects", nargs="+")
    p_radar_drift.add_argument("--strict", action="store_true")
    p_radar_drift.add_argument("--verbose", action="store_true")
    
    p_radar_report = p_radar_sub.add_parser("report")
    p_radar_report.add_argument("--projects", nargs="+")
    p_radar_report.add_argument("--strict", action="store_true")
    p_radar_report.add_argument("--verbose", action="store_true")
    p_radar_report.add_argument("--format", choices=["markdown"], default="markdown")


def _register_evidence(subparsers) -> None:
    evidence_parser = subparsers.add_parser("evidence", help="Manage evidence packs")
    evidence_sub = evidence_parser.add_subparsers(dest="evidence_action")

    e_compile = evidence_sub.add_parser(
        "compile", help="Compile a read-only, token-budgeted JSON evidence pack"
    )
    e_compile.add_argument("--topic", required=True)
    e_compile.add_argument("--model", required=True, help="Target reasoner model name")
    e_compile.add_argument("--tokenizer", type=Path, required=True, help="Local tokenizer.json")
    e_compile.add_argument("--context-limit", type=int, required=True)
    e_compile.add_argument("--budget", type=int, required=True, help="Maximum evidence tokens")
    e_compile.add_argument("--reserved-system-tokens", type=int, default=0)
    e_compile.add_argument("--reserved-output-tokens", type=int, default=0)
    e_compile.add_argument("--limit", type=int, default=10, help="Planner shortlist size (1–50)")
    e_compile.add_argument("--max-per-source", type=int, default=2)
    e_compile.add_argument(
        "--compact-ids", action="store_true",
        help="Use pack-local citation IDs and keep full candidate digests in the trace",
    )
    
    e_build = evidence_sub.add_parser("build")
    e_build.add_argument("--topic", required=True)
    e_build.add_argument("--projects", nargs="+")
    e_build.add_argument("--hybrid", action="store_true")
    e_build.add_argument("--graph", action="store_true")
    e_build.add_argument("--include-decisions", action="store_true")
    e_build.add_argument("--include-policy-radar", action="store_true")
    e_build.add_argument("--limit", type=int, default=20)
    e_build.add_argument("--no-redact", action="store_false", dest="redact", default=True)
    e_build.add_argument("--verbose", action="store_true")
    
    e_list = evidence_sub.add_parser("list")
    
    e_inspect = evidence_sub.add_parser("inspect")
    e_inspect.add_argument("pack_id")
    
    e_export = evidence_sub.add_parser("export")
    e_export.add_argument("pack_id")
    e_export.add_argument("--format", choices=["markdown", "json"], default="markdown")
    e_export.add_argument("--output-dir")
    
    e_redact = evidence_sub.add_parser("redact")
    e_redact.add_argument("pack_id")


def _register_report(subparsers) -> None:
    report_parser = subparsers.add_parser("report", help="Compose structured reports")
    report_sub = report_parser.add_subparsers(dest="report_action")
    
    r_compose = report_sub.add_parser("compose")
    r_compose.add_argument("--pack", required=True)
    r_compose.add_argument("--template", default="evidence_digest", 
                          choices=["executive_summary", "technical_audit", "research_brief", "decision_log", "risk_review", "evidence_digest"])
    r_compose.add_argument("--format", default="markdown")
    r_compose.add_argument("--allow-unsafe", action="store_true", help="Allow unredacted output")
    
    r_list = report_sub.add_parser("list")
    
    r_inspect = report_sub.add_parser("inspect")
    r_inspect.add_argument("report_id")
    
    r_export = report_sub.add_parser("export")
    r_export.add_argument("report_id")
    r_export.add_argument("--format", choices=["markdown", "json"], default="markdown")
    r_export.add_argument("--output-dir")
    r_export.add_argument("--allow-unsafe", action="store_true")
    
    r_validate = report_sub.add_parser("validate")
    r_validate.add_argument("report_id")


def _register_review(subparsers) -> None:
    review_parser = subparsers.add_parser("review", help="Local Report Review Workbench")
    review_sub = review_parser.add_subparsers(dest="review_action")
    
    rev_serve = review_sub.add_parser("serve")
    rev_serve.add_argument("--host", default="127.0.0.1")
    rev_serve.add_argument("--port", type=int, default=8765)
    rev_serve.add_argument("--allow-lan", action="store_true")
    rev_serve.add_argument("--open", action="store_true")
    
    rev_list = review_sub.add_parser("list")
    
    rev_open = review_sub.add_parser("open")
    rev_open.add_argument("report_id")
    
    rev_audit = review_sub.add_parser("audit")
    rev_audit.add_argument("report_id", nargs="?")
    
    rev_index = review_sub.add_parser("index")
    rev_index.add_argument("action", choices=["rebuild"])
    
    rev_checklist = review_sub.add_parser("checklist")
    rev_checklist.add_argument("report_id")


def _register_publish(subparsers) -> None:
    publish_parser = subparsers.add_parser("publish", help="Export and package reports")
    publish_sub = publish_parser.add_subparsers(dest="publish_action", required=True)
    
    pub_export = publish_sub.add_parser("export")
    pub_export.add_argument("report_id")
    pub_export.add_argument("--format", choices=["markdown", "json", "html", "pdf", "docx"], default="markdown")
    pub_export.add_argument("--output-dir")
    pub_export.add_argument("--force", action="store_true")
    pub_export.add_argument("--verbose", action="store_true")
    
    pub_bundle = publish_sub.add_parser("bundle")
    pub_bundle.add_argument("report_id")
    pub_bundle.add_argument("--format", choices=["directory", "zip"], default="directory")
    pub_bundle.add_argument("--output-dir")
    pub_bundle.add_argument("--force", action="store_true")
    pub_bundle.add_argument("--verbose", action="store_true")
    
    pub_cit = publish_sub.add_parser("citations")
    pub_cit.add_argument("report_id")
    
    pub_val = publish_sub.add_parser("validate")
    pub_val.add_argument("report_id")


def _register_trace(subparsers) -> None:
    trace_parser = subparsers.add_parser("trace", help="Inspect and replay audit traces")
    trace_sub = trace_parser.add_subparsers(dest="trace_action")

    trace_sub.add_parser("list", help="List saved traces")

    trace_inspect = trace_sub.add_parser("inspect", help="Print a trace JSON document")
    trace_inspect.add_argument("trace_id")

    trace_validate = trace_sub.add_parser("validate", help="Validate a trace JSON document")
    trace_validate.add_argument("trace_id")

    trace_replay = trace_sub.add_parser("replay", help="Render a deterministic trace replay")
    trace_replay.add_argument("trace_id")
    trace_prune = trace_sub.add_parser("prune", help="Apply trace retention (never touches git-tracked traces)")
    trace_prune.add_argument("--days", type=_non_negative_int, default=30)
    trace_prune.add_argument("--keep", type=_non_negative_int, default=500)
    trace_prune.add_argument("--dry-run", action="store_true")
    trace_parser.set_defaults(_command_help=trace_parser.print_help)


def _register_remember(subparsers) -> None:
    remember_parser = subparsers.add_parser("remember", help="Remember a project note")
    remember_parser.add_argument("--type", choices=["note", "summary", "finding"], default="note")
    remember_parser.add_argument("--title", required=True, help="Title of the memory")
    remember_parser.add_argument("--body", required=True, help="Body text")
    remember_parser.add_argument("--tags", nargs="+", default=[], help="Tags")


def _register_decision(subparsers) -> None:
    decision_parser = subparsers.add_parser("decision", help="Manage decisions")
    decision_sub = decision_parser.add_subparsers(dest="action")
    dec_set = decision_sub.add_parser(
        "set-project",
        help="Set the `project:` subject of existing decision pages, inside the ledger "
             "(never hand-edit wiki/decisions)")
    dec_set.add_argument("pages", nargs="+")
    dec_set.add_argument("--project", required=True, dest="subject_project")
    dec_sup = decision_sub.add_parser(
        "supersede", help="Link a decision as superseded by a newer one, inside the ledger (IOU-Z2-2)")
    dec_sup.add_argument("old", help="decision page path or slug")
    dec_sup.add_argument("--by", required=True, dest="new", help="the superseding decision (path or slug)")
    dec_sup.add_argument("--reason", required=True)
    dec_hist = decision_sub.add_parser("history", help="A decision's supersession chain (read-only)")
    dec_hist.add_argument("decision", help="decision page path or slug")
    dec_add = decision_sub.add_parser("add")
    dec_add.add_argument("--title", required=True)
    dec_add.add_argument("--reason", required=True)
    dec_add.add_argument("--status", required=True)
    dec_add.add_argument("--tags", nargs="+", default=[])
    dec_add.add_argument(
        "--project",
        help="Subject project for the `project:` field, which public_repo_guard "
             "uses as a publication control. Defaults to the registered project "
             "containing the working directory, NOT the globally selected one. "
             "Must be a registered-style slug (lowercase, digits, '-', '_'); "
             "anything else is refused and nothing is written. Only a "
             "`--project` BEFORE the subcommand switches workspace.",
    )


def _register_boundary(subparsers) -> None:
    boundary_parser = subparsers.add_parser("boundary", help="Provenance-aware egress control")
    boundary_sub = boundary_parser.add_subparsers(dest="action")
    for _n, _h in (("build", "index protected sources"),
                   ("status", "store health and counts"),
                   ("scan-diff", "scan staged changes (the commit gate)"),
                   ("audit", "re-scan every tracked file")):
        boundary_sub.add_parser(_n, help=_h)
    b_scan = boundary_sub.add_parser("scan", help="scan one file")
    b_scan.add_argument("path")
    b_scan.add_argument("--sink", nargs="+", default=["PUBLIC_ARTIFACT"])
    b_rel = boundary_sub.add_parser("release", help="declassify one match for named sinks")
    b_rel.add_argument("--match-id", required=True)
    b_rel.add_argument("--sink", nargs="+", required=True)
    b_rel.add_argument("--reason", required=True)
    boundary_parser.set_defaults(_command_help=boundary_parser.print_help)


def _register_claim(subparsers) -> None:
    # zurvan claim ... (Z2 claim ledger: scripts/claim_cli.py)
    from scripts import claim_cli
    claim_cli.register(subparsers)


def _register_bench(subparsers) -> None:
    # zurvan bench rtbench ... (IOU-Z2-5 record-time benchmark: scripts/rtbench/cli.py)
    from scripts.rtbench import cli as rtbench_cli
    rtbench_cli.register(subparsers)


def _register_question(subparsers) -> None:
    question_parser = subparsers.add_parser("question", help="Manage open questions")
    question_sub = question_parser.add_subparsers(dest="action")
    q_add = question_sub.add_parser("add")
    q_add.add_argument("--question", required=True)
    q_add.add_argument("--reason", required=True)
    q_add.add_argument("--tags", nargs="+", default=[])
    q_resolve = question_sub.add_parser(
        "resolve", help="mark a question answered (appends to it; nothing is removed)")
    q_resolve.add_argument("question_id", help="the question's ID line, e.g. 3f2a9c1b")
    q_resolve.add_argument("--answer", required=True,
                           help="what settled it, ideally naming where (entry, commit, page)")


def _register_search(subparsers) -> None:
    search_parser = subparsers.add_parser("search", help="Search memory")
    search_parser.add_argument("query", help="Search query")
    search_parser.add_argument("--hybrid", action="store_true", help="Use hybrid search")
    search_parser.add_argument("--save", action="store_true", help="File results into wiki/syntheses/")
    search_parser.add_argument("--trace", action="store_true", help="Write an opt-in retrieval trace")
    search_parser.add_argument("--trace-id", help="Optional trace ID for deterministic audit runs")
    search_parser.add_argument("--trace-mode", choices=["summary", "full"], default=None,
                               help="summary (default): no raw query/snippets; full: raw text (local debugging). Implies --trace")
    search_parser.add_argument("--explain", action="store_true", help="Print per-stage timings")
    search_parser.add_argument("--json", action="store_true", dest="as_json",
                               help="Emit machine-parseable JSON (compact snippets) instead of text")
    search_parser.add_argument("--plan", action="store_true",
                               help="Z3a: route the query through the planner (resolver, exact lane, hybrid fill)")
    search_parser.add_argument("--intent", default=None,
                               help="Z3a planner intent (with --plan); unsupported intents say so")


def _register_context(subparsers) -> None:
    context_parser = subparsers.add_parser("context", help="Export context bundle")
    context_parser.add_argument("--topic", required=True)
    context_parser.add_argument("--limit", type=int, default=10)
    context_parser.add_argument("--hybrid", action="store_true", help="Use hybrid search")
    context_parser.add_argument("--graph", action="store_true", help="Expand graph neighbours")
    context_parser.add_argument("--depth", type=int, default=1, help="Graph expansion depth")
    context_parser.add_argument("--save", action="store_true", help="File answer back into wiki/syntheses/")
    context_parser.add_argument("--trace", action="store_true", help="Write an opt-in retrieval trace")
    context_parser.add_argument("--trace-id", help="Optional trace ID for deterministic audit runs")
    context_parser.add_argument("--trace-mode", choices=["summary", "full"], default=None,
                               help="summary (default): no raw query/snippets; full: raw text (local debugging). Implies --trace")
    context_parser.add_argument("--max-per-source", type=int, default=2,
                                help="Cap chunks per source file before budgeting (0 disables; default 2)")
    context_parser.add_argument(
        "--format",
        choices=["markdown", "table", "marp", "json"],
        default="markdown",
        dest="output_format",
        help="Output format for stdout. --save always writes canonical Markdown.",
    )


def _register_audit(subparsers) -> None:
    subparsers.add_parser("audit", help="Audit the wiki")


def _register_refresh(subparsers) -> None:
    refresh = subparsers.add_parser("refresh", help="Synchronize search and graph after edits")
    refresh.add_argument("action", choices=("once", "watch", "status", "install", "uninstall"))


def _register_index(subparsers) -> None:
    index_parser = subparsers.add_parser("index", help="Manage index")
    index_sub = index_parser.add_subparsers(dest="action")
    index_sub.add_parser("rebuild")
    index_search = index_sub.add_parser("search")
    index_search.add_argument("--prepare-cache", action="store_true",
                              help="Prepare Rust MCP vectors and metadata before publishing")
    index_search.add_argument("--path-index", action="store_true",
                              help="Index exact page paths for search --plan")
    index_search.add_argument("--incremental", action="store_true",
                              help="Update a private clone from a ledger snapshot, or seed a full path index")
    index_health_p = index_sub.add_parser(
        "health", help="Is the search index complete, consistent and real?")
    index_health_p.add_argument("--min-sources", type=int, default=0)
    index_health_p.add_argument("--min-chunks", type=int, default=1)
    index_health_p.add_argument("--deep", action="store_true",
                                help="also verify every vector's byte width")
    index_health_p.add_argument("--json", action="store_true", dest="as_json")


def _register_eval(subparsers) -> None:
    eval_parser = subparsers.add_parser("eval", help="Evaluation commands")
    eval_sub = eval_parser.add_subparsers(dest="action")
    
    eval_search_parser = eval_sub.add_parser("search", help="Evaluate search retrieval")
    eval_search_parser.add_argument("--gold", default=None)  # resolved by scripts.instruments
    eval_search_parser.add_argument("--hybrid", action="store_true")
    eval_search_parser.add_argument("--min-top3", type=float, default=0.0)
    eval_search_parser.add_argument("--json", action="store_true", dest="as_json")
    eval_search_parser.add_argument("--save-run", action="store_true", help="Save per-item rows (by index) for `zurvan eval movers`")

    eval_movers_parser = eval_sub.add_parser("movers", help="Items whose rank moved between two saved runs (by index)")
    eval_movers_parser.add_argument("run_a")
    eval_movers_parser.add_argument("run_b")

    eval_repro_parser = eval_sub.add_parser("reproduce", help="Score the gold set twice on one coherent Z0 snapshot; compare result digests")
    eval_repro_parser.add_argument("--gold", default=None)

    eval_provenance_parser = eval_sub.add_parser("provenance", help="Evaluate retrieval trace provenance")
    eval_provenance_parser.add_argument("--gold", default="eval/provenance_gold.jsonl")
    eval_provenance_parser.add_argument("--validate", action="store_true")
    eval_provenance_parser.add_argument("--min-source-recall", type=float, default=0.0)
    eval_provenance_parser.add_argument("--min-provenance-completeness", type=float, default=0.0)
    eval_provenance_parser.add_argument("--min-graph-context-presence", type=float, default=0.0)
    eval_provenance_parser.add_argument("--json", action="store_true", dest="as_json")
    
    eval_validate_parser = eval_sub.add_parser("validate-gold", help="Validate gold dataset")
    eval_validate_parser.add_argument("--gold", default=None)  # resolved by scripts.instruments

    # zurvan eval z1b  (sealed evaluation, Z1b; every refusal prints a CODE and exits 2)
    eval_planner_parser = eval_sub.add_parser("planner", help="Z3a: DEV per-stratum baseline vs planner on one snapshot")
    eval_planner_parser.add_argument("--snapshot", required=True, help="coherent measurement snapshot directory")
    eval_planner_parser.add_argument("--dev", default=None, help="DEV jsonl (default: the registered DEV set)")
    eval_planner_parser.add_argument("--out", default=None, help="write the report here (0600)")
    eval_planner_parser.add_argument("--project", default=None, help="the snapshot's project (default: home)")
    eval_planner_parser.add_argument("--hash-prefix", action="store_true",
                                     help="Z3a-H: also run T1 = phrase + hash prefix, recording the index SHA-256")
    eval_z1b_parser = eval_sub.add_parser("z1b", help="Sealed evaluation client (Z1b)")
    z1b_sub = eval_z1b_parser.add_subparsers(dest="z1b_action", required=True)
    z1b_sub.add_parser("status", help="Broker status (warns BROKER_STALE)")
    z1b_sub.add_parser("seal-check", help="Dev-identity and broker seal checks")
    z1b_run_p = z1b_sub.add_parser("run", help="Run one frozen commit on the sealed suite")
    z1b_run_p.add_argument("--commit", required=True)
    z1b_run_p.add_argument("--suite", choices=["holdout", "reserve"], required=True)
    z1b_run_p.add_argument("--declare", default=None, help="eval/z1b/declarations/<name>.json committed at --commit")
    z1b_run_p.add_argument("--final-acceptance", action="store_true", dest="final_acceptance")
    z1b_dev_p = z1b_sub.add_parser("dev", help="Run the DEV set locally against a corpus export")
    z1b_dev_p.add_argument("--dev", required=True, help="DEV jsonl (never a sealed set)")
    z1b_dev_p.add_argument("--corpus", required=True, help="local corpus export directory")
    z1b_promote_p = z1b_sub.add_parser("promote", help="HOLDOUT run with a predeclaration; records a PASS")
    z1b_promote_p.add_argument("--commit", required=True)
    z1b_promote_p.add_argument("--declaration", required=True)
    z1b_final_p = z1b_sub.add_parser("final-acceptance", help="RESERVE run after a recorded HOLDOUT PASS")
    z1b_final_p.add_argument("--commit", required=True)


def _register_graph(subparsers) -> None:
    graph_parser = subparsers.add_parser("graph", help="Knowledge graph commands")
    graph_sub = graph_parser.add_subparsers(dest="action")
    
    graph_rebuild = graph_sub.add_parser("rebuild", help="Rebuild graph from files")
    graph_rebuild.add_argument("--profile", action="store_true",
                               help="Print aggregate graph build timings as JSON")
    graph_sub.add_parser("stats", help="Show graph stats")
    
    graph_neighbours_parser = graph_sub.add_parser("neighbours", help="Show neighbours of a node")
    graph_neighbours_parser.add_argument("path", help="Path or ID of the node")
    
    graph_expand_parser = graph_sub.add_parser("expand", help="Expand graph neighbours for context")
    graph_expand_parser.add_argument("path", help="Path or ID of the node")
    graph_expand_parser.add_argument("--depth", type=int, default=2, help="Depth to expand")
    
    graph_trace_parser = graph_sub.add_parser("trace", help="Trace node paths")
    graph_trace_parser.add_argument("path", help="Path or ID of the node")
    
    graph_export_parser = graph_sub.add_parser("export", help="Export graph")
    graph_export_parser.add_argument("--format", choices=["markdown", "dot"], required=True)
    graph_parser.set_defaults(_command_help=graph_parser.print_help)


def _register_session(subparsers) -> None:
    session_parser = subparsers.add_parser("session", help="Manage agent sessions")
    session_sub = session_parser.add_subparsers(dest="action")
    
    sess_start = session_sub.add_parser("start", help="Start a session")
    sess_start.add_argument("--topic", required=True)
    
    sess_close = session_sub.add_parser("close", help="Close a session")
    sess_close.add_argument("--topic", required=True)
    sess_close.add_argument("--summary", required=True)
    sess_close.add_argument("--checks", required=True)


def _register_agent(subparsers) -> None:
    agent_parser = subparsers.add_parser("agent", help="Agent workflows")
    agent_sub = agent_parser.add_subparsers(dest="action")
    
    agent_pref = agent_sub.add_parser("preflight", help="Agent preflight context")
    agent_pref.add_argument("--topic", required=True)
    agent_pref.add_argument("--hybrid", action="store_true")
    agent_pref.add_argument("--graph", action="store_true")
    agent_pref.add_argument("--limit", type=int, default=10)
    
    agent_prime_p = agent_sub.add_parser(
        "prime", help="Compact session-start orientation card (~300 tokens)")
    agent_prime_p.add_argument(
        "--for-project", default=None,
        help="Lean cross-project recall digest for this project name (~150 tokens)")
    agent_prime_p.add_argument(
        "--fix-stale", action="store_true",
        help="DEPRECATED, ignored: a session-start hook reports staleness and "
             "never repairs it (a hook-launched rebuild is killed with the "
             "session). Run `zurvan index search` yourself.")

    agent_post = agent_sub.add_parser("postedit", help="Agent post-edit log")
    agent_post.add_argument("--summary", required=True)
    agent_post.add_argument("--files", nargs="+", required=True)
    agent_post.add_argument("--checks", required=True)


def _register_version(subparsers) -> None:
    subparsers.add_parser("version", help="Print version and environment info")


def _register_doctor(subparsers) -> None:
    subparsers.add_parser("doctor", help="Run system health checks")


def _register_snapshot(subparsers) -> None:
    snapshot_parser = subparsers.add_parser("snapshot", help="Manage release snapshots")
    snapshot_sub = snapshot_parser.add_subparsers(dest="action")
    
    snap_create = snapshot_sub.add_parser("create", help="Create a snapshot")
    snap_create.add_argument("--include-raw", action="store_true")
    
    snapshot_sub.add_parser("list", help="List snapshots")
    
    snap_restore = snapshot_sub.add_parser("restore", help="Restore a snapshot")
    snap_restore.add_argument("snapshot_name")
    snap_restore.add_argument("--force", action="store_true")
    snapshot_parser.set_defaults(_command_help=snapshot_parser.print_help)


def _register_knowledge(subparsers) -> None:
    # zurvan knowledge — the revision ledger. NOT under `zurvan snapshot`:
    # that command builds release archives and `scripts/snapshot.py` is its
    # module. Colliding on that name once already cost a session.
    knowledge_parser = subparsers.add_parser(
        "knowledge", help="Knowledge revisions and reconciliation")
    knowledge_sub = knowledge_parser.add_subparsers(dest="action")
    knowledge_sub.add_parser("status", help="Current revision, state, atomicity")
    knowledge_sub.add_parser("doctor", help="Report orphaned mutations")
    knowledge_sub.add_parser(
        "bootstrap", help="Record this store's manifest as the drift baseline")
    k_callers = knowledge_sub.add_parser(
        "callers", help="Unresolved implicit callers still to be migrated")
    k_callers.add_argument("--strict", action="store_true",
                           help="exit 1 while any unresolved implicit caller "
                                "exists (Z0 gate item 3)")
    k_rec = knowledge_sub.add_parser("reconcile", help="Return the store to CLEAN")
    k_rec.add_argument("--accept", action="store_true",
                       help="record an explicit decision for an operation whose "
                            "completeness cannot be established mechanically")
    k_rec.add_argument("--actor", default="local:unknown")
    k_rec.add_argument("--reason", default=None)
    # Design §8 names `zurvan snapshot list|gc`; that is the release-archive
    # command above, so these live here (amendment 9.1).
    knowledge_sub.add_parser(
        "snapshots", help="Measurement and rebuild snapshots, their leases and GC verdicts")
    k_gc = knowledge_sub.add_parser(
        "gc", help="Reclaim snapshots whose lease expired AND whose owner is dead")
    k_gc.add_argument("--dry-run", action="store_true")
    knowledge_parser.set_defaults(_command_help=knowledge_parser.print_help)


_COMMANDS = {
    "project": _register_project,
    "evidence": _register_evidence,
    "report": _register_report,
    "review": _register_review,
    "publish": _register_publish,
    "trace": _register_trace,
    "remember": _register_remember,
    "decision": _register_decision,
    "boundary": _register_boundary,
    "claim": _register_claim,
    "bench": _register_bench,
    "question": _register_question,
    "search": _register_search,
    "context": _register_context,
    "audit": _register_audit,
    "refresh": _register_refresh,
    "index": _register_index,
    "eval": _register_eval,
    "graph": _register_graph,
    "session": _register_session,
    "agent": _register_agent,
    "version": _register_version,
    "doctor": _register_doctor,
    "snapshot": _register_snapshot,
    "knowledge": _register_knowledge,
}


def _build_parser(command: str | None = None) -> argparse.ArgumentParser:
    """Build the complete CLI for inventory, or just one known command family.

    Root help, unknown names and leading options take the full path. Once the
    first token names a command, argparse can only enter that one subtree.
    Keep the full metavar for root usage errors such as `version --unknown`.
    """
    parser = argparse.ArgumentParser(description="Zurvan - Local-first CLI Memory Interface")
    selected = _COMMANDS.get(command)
    subparsers = parser.add_subparsers(
        dest="command", help="Available commands",
        metavar="{" + ",".join(_COMMANDS) + "}" if selected else None,
    )
    if selected:
        selected(subparsers)
    else:
        for register in _COMMANDS.values():
            register(subparsers)
    return parser


def _main() -> None:
    project_name, args_list = _split_global_project(sys.argv[1:])
    project_root_override = None
    if "--project-root" in args_list:
        idx = args_list.index("--project-root")
        if idx + 1 < len(args_list):
            project_root_override = Path(args_list[idx + 1]).resolve()
            args_list.pop(idx)
            args_list.pop(idx)

    if project_name is not None:
        from scripts.workspace import resolve_project_root
        root = resolve_project_root(project_name)
        print(f"Running against project: {project_name}")
        cmd = [sys.executable, "scripts/cli.py"] + args_list
        sys.exit(subprocess.run(cmd, cwd=str(root)).returncode)

    parser = _build_parser(args_list[0] if args_list else None)
    args = parser.parse_args(args_list)
    if args.command is None:
        return parser.print_help()
    if args.command == "version":
        from scripts.version import print_version
        return print_version()

    if project_root_override is not None:
        import scripts.context_export as _context_export
        import scripts.wiki_merge as _wiki_merge
        _context_export.PROJECT_ROOT = project_root_override
        _wiki_merge.PROJECT_ROOT = project_root_override

    # One invocation is one logical operation. Start it only after parsing.
    # Keep every store command inside this boundary, including reads with
    # optional writes. Attribution comes from the write path, not the globally
    # selected workspace. No mutation row is created until a planned write.
    from scripts import knowledge_revision as kr
    with kr.operation(writer="cli"):
        return _dispatch(args, project_root_override)


def _dispatch(args: argparse.Namespace, project_root_override: Path | None) -> None:
    if args.command == "project":
        if args.action == "register":
            from scripts.project_registry import register_project
            register_project(args.name, args.path, args.force)
            from scripts.workspace import shorten_path
            print(f"✅ Registered project '{args.name}' at {shorten_path(args.path)}")
        elif args.action == "list":
            from scripts.project_registry import load_registry
            from scripts.workspace import is_valid_zurvan_project, shorten_path
            registry = load_registry()
            print("Registered Projects:")
            for name, data in registry["projects"].items():
                marker = "*" if name == registry.get("current") else " "
                path = data["path"]
                status = "✅" if is_valid_zurvan_project(path) else "❌ (missing/invalid)"
                print(f" {marker} {name:20} {shorten_path(path)} {status}")
        elif args.action == "current":
            from scripts.project_registry import get_current_project
            from scripts.workspace import shorten_path
            name, path = get_current_project()
            if name:
                print(f"Current project: {name} at {shorten_path(path)}")
            else:
                print("No current project.")
                sys.exit(1)
        elif args.action == "use":
            from scripts.project_registry import set_current_project, load_registry
            from scripts.workspace import is_valid_zurvan_project, shorten_path
            registry = load_registry()
            if args.name not in registry["projects"]:
                print(f"❌ Project '{args.name}' not found.")
                sys.exit(1)
            path = registry["projects"][args.name]["path"]
            if not is_valid_zurvan_project(path):
                print(f"❌ Warning: Project path is invalid or missing: {shorten_path(path)}")
            set_current_project(args.name)
            print(f"✅ Switched to project '{args.name}'")
        elif args.action == "doctor":
            from scripts.workspace import resolve_project_root
            root = resolve_project_root(args.name)
            print(f"Running doctor for project: {args.name}")
            sys.exit(subprocess.run([sys.executable, "scripts/cli.py", "doctor"], cwd=str(root)).returncode)
        elif args.action == "snapshot":
            from scripts.workspace import resolve_project_root
            root = resolve_project_root(args.name)
            print(f"Running snapshot for project: {args.name}")
            sys.exit(subprocess.run([sys.executable, "scripts/cli.py", "snapshot", "create"], cwd=str(root)).returncode)
        elif args.action == "search-all":
            from scripts.cross_project_search import cross_project_search
            import json
            res = cross_project_search(args.query, args.hybrid, args.limit, args.projects, args.strict, args.verbose)
            print(json.dumps(res, indent=2))
        elif args.action == "context-all":
            from scripts.cross_project_context import build_federated_context
            res = build_federated_context(args.topic, args.hybrid, args.graph, args.limit, args.projects, args.strict, args.verbose)
            print(res)
        elif args.action == "federation":
            if args.fed_action == "stats":
                from scripts.federation import get_federation_stats
                import json
                stats = get_federation_stats(args.verbose)
                print(json.dumps(stats, indent=2))
            elif args.fed_action == "doctor":
                from scripts.federation import run_federation_doctor
                success = run_federation_doctor(args.strict, args.verbose)
                if not success and args.strict:
                    sys.exit(1)
        elif args.action == "decisions-all":
            from scripts.decision_federation import collect_federated_decisions, format_decisions_all
            ds = collect_federated_decisions(args.projects, args.strict, args.verbose)
            print(format_decisions_all(ds))
        elif args.action == "decisions-similar":
            from scripts.decision_federation import collect_federated_decisions, format_similar_decisions
            ds = collect_federated_decisions(args.projects, args.strict, args.verbose)
            print(format_similar_decisions(ds, args.query, args.limit))
        elif args.action == "decisions-conflicts":
            from scripts.decision_federation import collect_federated_decisions, format_decision_conflicts
            ds = collect_federated_decisions(args.projects, args.strict, args.verbose)
            print(format_decision_conflicts(ds))
        elif args.action == "decisions-stale":
            from scripts.decision_federation import collect_federated_decisions, format_stale_decisions
            ds = collect_federated_decisions(args.projects, args.strict, args.verbose)
            print(format_stale_decisions(ds, args.days))
        elif args.action == "decision-memory" and getattr(args, "dec_action", None) == "rebuild":
            from scripts.decision_federation import rebuild_decision_memory
            count = rebuild_decision_memory(args.projects, args.strict, args.verbose)
            print(f"Rebuilt cache with {count} decisions.")
        elif args.action == "radar":
            from scripts.claim_federation import collect_federated_claims_and_policies
            from scripts.policy_radar import format_policy_scan, format_policy_coverage, format_policy_drift, generate_full_report, save_report_locally, analyze_policies
            from scripts.contradiction_radar import detect_contradictions, format_contradictions
            
            items = collect_federated_claims_and_policies(args.projects, args.strict, args.verbose)
            
            if args.radar_action == "scan":
                print(format_policy_scan(items))
            elif args.radar_action == "contradictions":
                conflicts = detect_contradictions(items)
                print(format_contradictions(conflicts))
            elif args.radar_action == "policies":
                analysis = analyze_policies(items)
                print(format_policy_coverage(analysis))
            elif args.radar_action == "drift":
                analysis = analyze_policies(items)
                print(format_policy_drift(analysis))
            elif args.radar_action == "report":
                report = generate_full_report(items)
                print(report)
                path = save_report_locally(report)
                print(f"\nReport saved to: {path}")
    elif args.command == "evidence" and args.evidence_action == "compile":
        import json
        from scripts.context_compiler import CompileError, Target, compile_pack
        from scripts.embed import EmbeddingSpaceMismatch, EmbeddingUnavailable
        from scripts.request_context import ScopeError, for_home

        target = Target(
            args.model, args.tokenizer, args.context_limit, args.budget,
            args.reserved_system_tokens, args.reserved_output_tokens,
        )
        try:
            result = compile_pack(
                for_home("cli", project_root_override), args.topic, target,
                root=project_root_override, limit=args.limit,
                max_per_source=args.max_per_source,
                compact_ids=args.compact_ids,
            )
        except (CompileError, ScopeError) as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(2)
        except (EmbeddingUnavailable, EmbeddingSpaceMismatch):
            print("SEMANTIC_SEARCH_UNAVAILABLE", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, ensure_ascii=False))
    elif args.command == "evidence":
        from scripts.evidence_pack import build_evidence_pack, list_evidence_packs, inspect_evidence_pack
        from scripts.evidence_export import export_evidence_pack, redact_existing_pack
        
        if args.evidence_action == "build":
            res = build_evidence_pack(
                args.topic, args.projects, args.hybrid, args.graph, 
                args.include_decisions, args.include_policy_radar, 
                args.limit, args.redact
            )
            print(f"Evidence pack created: {res['pack_id']}")
            print(f"Items collected: {res['item_count']}")
            if args.verbose:
                print(f"Output directory: {res['path']}")
                
        elif args.evidence_action == "list":
            packs = list_evidence_packs()
            if not packs:
                print("No evidence packs found.")
            else:
                for p in packs:
                    print(f"- {p['pack_id']} | Topic: '{p.get('topic', '')}' | Items: {p.get('item_count', 0)} | Created: {p.get('created_at', '')}")
                    
        elif args.evidence_action == "inspect":
            data = inspect_evidence_pack(args.pack_id)
            if not data:
                print(f"Pack {args.pack_id} not found.")
                sys.exit(1)
            manifest = data["manifest"]
            print(f"Pack ID: {manifest['pack_id']}")
            print(f"Topic: {manifest.get('topic', '')}")
            print(f"Items: {manifest.get('item_count', 0)}")
            print(f"Redaction: {manifest.get('redaction_status', 'unknown')}")
            
        elif args.evidence_action == "export":
            try:
                path = export_evidence_pack(args.pack_id, args.format, args.output_dir)
                print(f"Exported to {path}")
            except Exception as e:
                print(f"Export failed: {e}")
                sys.exit(1)
                
        elif args.evidence_action == "redact":
            if redact_existing_pack(args.pack_id):
                print(f"Redacted pack {args.pack_id}")
            else:
                print(f"Pack {args.pack_id} not found or already redacted.")
                
    elif args.command == "report":
        from scripts.report_compose import compose_report, list_reports, inspect_report, validate_report
        from scripts.report_export import export_report
        
        if args.report_action == "compose":
            rep = compose_report(args.pack, args.template, args.allow_unsafe)
            print(f"Report composed: {rep['report_id']}")
            
            for f in args.format.split(","):
                path = export_report(rep["report_id"], f, allow_unsafe=args.allow_unsafe)
                print(f"Exported {f}: {path}")
                
        elif args.report_action == "list":
            reps = list_reports()
            if not reps:
                print("No reports found.")
            for r in reps:
                print(f"- {r['report_id']} | Topic: '{r.get('topic','')}' | Template: {r.get('template','')} | Created: {r.get('created_at','')}")
                
        elif args.report_action == "inspect":
            data = inspect_report(args.report_id)
            if not data:
                print(f"Report {args.report_id} not found.")
                sys.exit(1)
            print(f"Report ID: {data['report_id']}")
            print(f"Topic: {data.get('topic', '')}")
            print(f"Template: {data.get('template', '')}")
            print(f"Source Pack: {data.get('source_pack_id', '')}")
            print(f"Redaction: {data.get('redaction_status', '')}")
            if data.get("warnings"):
                print("Warnings:")
                for w in data["warnings"]:
                    print(f" - {w}")
                    
        elif args.report_action == "export":
            try:
                path = export_report(args.report_id, args.format, args.output_dir, args.allow_unsafe)
                print(f"Exported to {path}")
            except Exception as e:
                print(f"Export failed: {e}")
                sys.exit(1)
                
        elif args.report_action == "validate":
            res = validate_report(args.report_id)
            if res["valid"]:
                print(f"Report {args.report_id} is valid.")
            else:
                print(f"Report {args.report_id} has issues:")
                for iss in res["issues"]:
                    print(f" - {iss}")
                sys.exit(1)
            
            if res.get("warnings"):
                print("Validation Warnings:")
                for w in res["warnings"]:
                    print(f" - {w}")
                    
    elif args.command == "review":
        if args.review_action == "serve":
            from scripts.review_server import run_server
            run_server(host=args.host, port=args.port, allow_lan=args.allow_lan, open_browser=args.open)
        elif args.review_action == "list":
            from scripts.report_compose import list_reports
            reps = list_reports()
            for r in reps:
                print(f"{r['report_id']} - {r['topic']}")
        elif args.review_action == "open":
            import webbrowser
            url = f"http://127.0.0.1:8765/reports/{args.report_id}"
            webbrowser.open(url)
            print(f"Opened {url}")
        elif args.review_action == "audit":
            if args.report_id:
                from scripts.review_audit import audit_report
                audit = audit_report(args.report_id)
                print(f"Audit Status for {args.report_id}: {audit['status'].upper()}")
                for w in audit["warnings"]: print(f"WARN: {w}")
                for f in audit["failures"]: print(f"FAIL: {f}")
            else:
                from scripts.review_audit import audit_all_reports
                audits = audit_all_reports()
                for a in audits:
                    print(f"{a['report_id']} - {a['status'].upper()}")
        elif args.review_action == "index":
            from scripts.review_index import rebuild_index
            idx = rebuild_index()
            print(f"Index rebuilt. {len(idx['reports'])} reports, {len(idx['packs'])} packs.")
        elif args.review_action == "checklist":
            import webbrowser
            url = f"http://127.0.0.1:8765/reports/{args.report_id}/checklist"
            webbrowser.open(url)
            print(f"Opened checklist for {args.report_id}")
            
    elif args.command == "publish":
        if args.publish_action == "export":
            from scripts.publication_export import export_publication
            out_dir = Path(args.output_dir) if args.output_dir else None
            try:
                out = export_publication(args.report_id, args.format, args.force, out_dir)
                print(f"Exported {args.format} to {out}")
            except Exception as e:
                print(f"Export failed: {e}")
                sys.exit(1)
        elif args.publish_action == "bundle":
            from scripts.publication_bundle import create_bundle
            out_dir = Path(args.output_dir) if args.output_dir else None
            try:
                out = create_bundle(args.report_id, args.format, args.force, out_dir)
                print(f"Created bundle at {out}")
            except Exception as e:
                print(f"Bundle failed: {e}")
                sys.exit(1)
        elif args.publish_action == "citations":
            from scripts.report_compose import inspect_report
            from scripts.evidence_pack import inspect_evidence_pack
            from scripts.publication_citations import generate_citation_appendix
            rep = inspect_report(args.report_id)
            if not rep:
                print("Report not found.")
                sys.exit(1)
            pack_id = rep.get("source_pack_id")
            pack = inspect_evidence_pack(pack_id) if pack_id else {}
            app = generate_citation_appendix(rep, pack)
            for c in app:
                print(f"[{c['evidence_id']}] {c['project']} / {c['relative_path']}")
                print(f"  {c['excerpt']}")
        elif args.publish_action == "validate":
            from scripts.review_audit import audit_report
            audit = audit_report(args.report_id)
            print(f"Validation Status: {audit['status'].upper()}")
            for w in audit["warnings"]: print(f"WARN: {w}")
            for f in audit["failures"]: print(f"FAIL: {f}")
            if audit["status"] == "fail": sys.exit(1)

    elif args.command == "trace":
        from scripts.trace_replay import replay_trace_file
        from scripts.trace_validate import validate_trace_file
        from scripts.trace_writer import TraceStore
        import json

        store = TraceStore(project_root=project_root_override or Path(__file__).parent.parent)
        if args.trace_action == "list":
            traces = store.list()
            if not traces:
                print("No traces found.")
            for trace in traces:
                print(
                    f"- {trace['trace_id']} | {trace['title']} | "
                    f"events: {trace['event_count']} | created: {trace['created_at']}"
                )
        elif args.trace_action == "inspect":
            try:
                print(json.dumps(store.read(args.trace_id), indent=2, sort_keys=True))
            except FileNotFoundError as exc:
                print(str(exc))
                sys.exit(1)
            except ValueError as exc:
                print(str(exc))
                sys.exit(1)
        elif args.trace_action == "validate":
            try:
                result = validate_trace_file(store.trace_path(args.trace_id))
            except ValueError as exc:
                print(str(exc))
                sys.exit(1)
            if result.valid:
                print(f"Trace {args.trace_id} is valid.")
            else:
                print(f"Trace {args.trace_id} has issues:")
                for issue in result.issues:
                    print(f" - {issue}")
                sys.exit(1)
        elif args.trace_action == "replay":
            try:
                print(replay_trace_file(store.trace_path(args.trace_id)), end="")
            except (FileNotFoundError, ValueError) as exc:
                print(str(exc))
                sys.exit(1)
        elif args.trace_action == "prune":
            result = store.prune(days=args.days, keep=args.keep, dry_run=args.dry_run)
            if result.refused:
                print(f"Refused: {result.refused}", file=sys.stderr)
                sys.exit(1)
            verb = "Would remove" if args.dry_run else "Removed"
            print(f"{verb} {len(result.removed)} trace file(s); kept {result.kept_tracked} tracked.")
        else:
            args._command_help()

                
    elif args.command == "boundary":
        import scripts.boundary as _b
        from contextlib import closing
        from scripts.boundary import store as _st, gitscan as _gs
        from scripts.boundary_guard import default_root as _broot
        root = _broot()
        act = getattr(args, "action", None)
        if act == "build":
            r = _b.build(root)
            print(f"Built {r.n_origins} origin(s), {r.n_fingerprints} fingerprints.")
            print(f"Manifest {r.manifest_digest[:16]}")
        elif act == "status":
            if not (root / "boundary.sqlite").is_file():
                print(f"NOT CONFIGURED (no store at {root})")
            else:
                with closing(_st.open_db(root)) as conn:
                    cfg = _st.read_config(conn)
                    n_o = conn.execute("SELECT count(*) FROM origins").fetchone()[0]
                    n_f = conn.execute("SELECT count(*) FROM fingerprints").fetchone()[0]
                    n_l = conn.execute("SELECT count(*) FROM literals").fetchone()[0]
                    try:
                        _st.validate(conn, root); health = "healthy"
                    except Exception as exc:                      # noqa: BLE001
                        health = f"{type(exc).__name__}: {exc}"
                print(f"store   {root}")
                print(f"config  k={cfg.k} w={cfg.w} T={cfg.threshold_bytes}")
                print(f"index   {n_o} origins, {n_f} fingerprints, {n_l} literals")
                print(f"health  {health}")
        elif act == "scan-diff":
            from scripts.boundary_guard import main as _guard
            sys.exit(_guard(boundary_root=root))
        elif act == "scan":
            data = open(args.path, "rb").read()
            v = _b.scan_blob(root, args.path, data, sink=args.sink)
            print(f"{args.path}: {'BLOCKED' if v.blocked else 'clean'}")
            for m in v.matches:
                print(f"  {m.detector} class={m.source_class} sink={m.sink} "
                      f"span={m.span_digest[:12]} match={m.match_id[:12]}")
        elif act == "release":
            # The library uses plain ValueError for a blank reason. Check it
            # here so unrelated errors remain visible. Domain exceptions can
            # include the supplied labels or the private store path.
            if not args.reason.strip():
                print("Release refused. Provide a nonblank --reason.", file=sys.stderr)
                sys.exit(2)
            try:
                rid = _b.release(root, match_id=args.match_id, sinks=args.sink,
                                 reason=args.reason)
            except _b.PolicyError:
                print("Release refused. Choose a supported --sink.", file=sys.stderr)
                sys.exit(2)
            except (_b.StateIntegrityError, _b.StaleStateError):
                print("Release refused. Check the store with `zurvan boundary status`.",
                      file=sys.stderr)
                sys.exit(1)
            print(f"released {rid[:12]} for {', '.join(args.sink)}")
        elif act == "audit":
            res = _gs.audit_tracked(root, Path.cwd())
            for f in res.blocked:
                print(f"  BLOCKED {f}")
            for f in res.unreadable:
                print(f"  UNREADABLE {f} (tracked, but could not be read: not audited)")
            print(f"audit: {len(res.blocked)} of {res.n_tracked} tracked files blocked"
                  + (f", {len(res.unreadable)} unreadable" if res.unreadable else ""))
        else:
            args._command_help()

    elif args.command == "remember":
        if add_note(args.title, args.body, args.tags) is False:
            sys.exit(1)
    elif args.command == "decision" and args.action == "set-project":
        from scripts.memory import InvalidProjectError, set_decision_project
        try:
            changed = set_decision_project(args.pages, args.subject_project)
        except (InvalidProjectError, ValueError) as exc:
            print(f"Error: {exc} Nothing was written.", file=sys.stderr)
            sys.exit(2)
        for path, old in changed:
            print(f"{path}: project {old} -> {args.subject_project}")
    elif args.command == "decision" and args.action == "supersede":
        from scripts.memory import DecisionRefused, supersede_decision
        try:
            old_p, new_p = supersede_decision(args.old, args.new, args.reason)
        except DecisionRefused as exc:
            print(f"Error: {exc.code}: {exc.detail}", file=sys.stderr)
            sys.exit(1)
        print(f"{old_p}: superseded by {Path(new_p).stem}")
    elif args.command == "decision" and args.action == "history":
        from scripts.memory import DecisionRefused, decision_chain
        try:
            chain = decision_chain(args.decision)
        except DecisionRefused as exc:
            print(f"Error: {exc.code}: {exc.detail}", file=sys.stderr)
            sys.exit(1)
        for slug, fm in chain:
            print(f"{slug}\t{fm.get('status', '?')}\t{fm.get('title', '')}")
    elif args.command == "decision" and args.action == "add":
        from scripts.memory import InvalidProjectError
        try:
            ok = add_decision(args.title, args.reason, args.status, args.tags,
                              project=getattr(args, "project", None))
        except InvalidProjectError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(2)
        if ok is False:
            sys.exit(1)
    elif args.command == "claim":
        from scripts import claim_cli
        code = claim_cli.dispatch(args)
        if code:
            sys.exit(code)
    elif args.command == "bench":
        from scripts.rtbench import cli as rtbench_cli
        code = rtbench_cli.dispatch(args)
        if code:
            sys.exit(code)
    elif args.command == "question" and args.action == "add":
        if add_question(args.question, args.reason, args.tags) is False:
            sys.exit(1)
    elif args.command == "question" and args.action == "resolve":
        from scripts.memory import QuestionError, resolve_question
        try:
            if resolve_question(args.question_id, args.answer) is False:
                sys.exit(1)
        except QuestionError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(2)
    elif args.command == "search" and getattr(args, "plan", False):
        _search_plan_cli(args)
    elif args.command == "search":
        from scripts.embed import EmbeddingSpaceMismatch, EmbeddingUnavailable
        try:
            search_memory(
                args.query,
                args.hybrid,
                save=getattr(args, "save", False),
                trace=getattr(args, "trace", False) or bool(getattr(args, "trace_mode", None)),
                trace_mode=getattr(args, "trace_mode", None) or "summary",
                trace_id=getattr(args, "trace_id", None),
                as_json=getattr(args, "as_json", False),
                explain=getattr(args, "explain", False),
            )
        except ValueError as exc:
            print(str(exc))
            sys.exit(1)
        except (EmbeddingUnavailable, EmbeddingSpaceMismatch) as exc:
            # stderr: `--json` consumers parse stdout (F4).
            print(f"Error: semantic search unavailable: {exc}", file=sys.stderr)
            sys.exit(1)
    elif args.command == "context":
        from scripts.embed import EmbeddingSpaceMismatch, EmbeddingUnavailable
        from scripts.context_export import export_context
        try:
            bundle = export_context(
                args.topic, args.limit, args.hybrid, args.graph, args.depth,
                save=getattr(args, "save", False),
                fmt=getattr(args, "output_format", "markdown"),
                trace=getattr(args, "trace", False) or bool(getattr(args, "trace_mode", None)),
                trace_mode=getattr(args, "trace_mode", None) or "summary",
                trace_id=getattr(args, "trace_id", None),
                max_per_source=getattr(args, "max_per_source", 2),
            )
        except ValueError as exc:
            print(str(exc))
            sys.exit(1)
        except (EmbeddingUnavailable, EmbeddingSpaceMismatch) as exc:
            print(f"Error: semantic search unavailable: {exc}", file=sys.stderr)
            sys.exit(1)
        print(bundle)
    elif args.command == "audit":
        _run_script("audit_wiki.py")
    elif args.command == "refresh":
        _run_script("auto_refresh.py", [args.action])
    elif args.command == "index" and args.action == "rebuild":
        # in-process, so the write lands inside this command's operation
        from scripts.rebuild_index import rebuild_index
        rebuild_index()
    elif args.command == "index" and args.action == "search":
        # `zurvan index search` is a PRODUCTION entry point, so it pins the
        # production embedding space rather than inheriting whatever shell it
        # was typed into. Without this the command fails outright from a plain
        # terminal (the rebuild refuses a mock canonical build) — correct, but
        # the fix belongs here: "pin the provider anywhere a rebuild can start"
        # (wiki/decisions/anything-that-can-start-a-zurvan-index-rebuild-mus).
        # An explicitly set variable still wins, and a mock one still gets
        # refused, which is the point.
        from scripts.index_health import CANONICAL_MODEL, CANONICAL_PROVIDER
        extra = ["--prepare-cache"] if args.prepare_cache else []
        if args.path_index:
            extra.append("--path-index")
        if args.incremental:
            extra.append("--incremental")
        _run_script("rebuild_search_index.py", extra, env={
            "ZURVAN_EMBED_PROVIDER": os.environ.get(
                "ZURVAN_EMBED_PROVIDER", CANONICAL_PROVIDER),
            "ZURVAN_EMBED_MODEL": os.environ.get(
                "ZURVAN_EMBED_MODEL", CANONICAL_MODEL),
        })
    elif args.command == "index" and args.action == "health":
        from scripts.index_health import main as index_health_main
        argv = ["--min-sources", str(args.min_sources),
                "--min-chunks", str(args.min_chunks)]
        if args.deep:
            argv.append("--deep")
        if getattr(args, "as_json", False):
            argv.append("--json")
        sys.exit(index_health_main(argv))
    elif args.command == "eval" and args.action == "search":
        _run_script("eval_search.py", [
            "--gold", _resolved_gold(args.gold),
            "--min-top3", str(args.min_top3),
        ] + (["--hybrid"] if args.hybrid else [])
          + (["--json"] if getattr(args, "as_json", False) else [])
          + (["--save-run"] if getattr(args, "save_run", False) else []))
    elif args.command == "eval" and args.action == "movers":
        from scripts.eval_datasets import DatasetNotEligible
        from scripts.eval_runs import load_run, movers
        try:
            moved = movers(load_run(args.run_a), load_run(args.run_b))
        except (DatasetNotEligible, ValueError) as exc:  # incl. an invalid registry state
            print(str(exc), file=sys.stderr)
            sys.exit(2)
        for m in moved:
            print(f"item {m['index']:>4}: rank {m['rank_a']} -> {m['rank_b']}")
        print(f"{len(moved)} item(s) moved.")
    elif args.command == "eval" and args.action == "reproduce":
        import json  # this function binds `json` locally elsewhere (line ~853)
        from scripts.build_snapshot import VERIFIED, SnapshotNotReady
        from scripts.eval_runs import reproduce
        try:
            out = reproduce(_resolved_gold(args.gold))
        except SnapshotNotReady as exc:
            print(f"SNAPSHOT_NOT_READY: {exc}", file=sys.stderr)
            sys.exit(2)
        print(json.dumps(out, indent=2))
        sys.exit(0 if out["equal"] and out["coherence"].get("status") == VERIFIED else 1)
    elif args.command == "eval" and args.action == "planner":
        import json
        from scripts import eval_planner
        report = eval_planner.main(args.snapshot, dev=args.dev, out=args.out, project=args.project,
                                   hash_prefix=args.hash_prefix)
        keys = ("baseline", "candidate", "routing", "misroutes", "identity_violations", "not_found",
                "latency_ms", "snapshot")
        if args.hash_prefix:
            shown = {v: {k: report[v][k] for k in keys} for v in ("phrase", "hash_prefix")}
            shown["hash_prefix"]["index_sha256"] = report["hash_prefix"]["index_sha256"]
        else:
            shown = {k: report[k] for k in keys}
        print(json.dumps(shown, indent=2, sort_keys=True))
    elif args.command == "eval" and args.action == "z1b":
        from scripts.z1b_client import client_cli_main
        sys.exit(client_cli_main(args))
    elif args.command == "eval" and args.action == "validate-gold":
        _run_script("eval_search.py", ["--gold", _resolved_gold(args.gold), "--validate"])
    elif args.command == "eval" and args.action == "provenance":
        from scripts.eval_provenance import run_provenance_evaluation, validate_gold_dataset
        if args.validate:
            validate_gold_dataset(_resolved_gold(args.gold))
        else:
            run_provenance_evaluation(
                _resolved_gold(args.gold),
                min_source_recall=args.min_source_recall,
                min_provenance_completeness=args.min_provenance_completeness,
                min_graph_context_presence=args.min_graph_context_presence,
                as_json=getattr(args, "as_json", False),
            )
    elif args.command == "graph":
        if args.action == "rebuild":
            _run_script("graph_build.py", ["--profile"] if args.profile else [])
        elif args.action == "stats":
            from scripts.graph_query import get_stats
            stats = get_stats()
            print(f"Graph stats: {stats['nodes']} nodes, {stats['edges']} edges")
        elif args.action == "neighbours":
            from scripts.graph_query import get_neighbours
            neighbours = get_neighbours(args.path)
            for n in neighbours:
                print(f"{n['from_title']} --[{n['edge_type']}]--> {n['to_title']}")
        elif args.action == "expand":
            from scripts.graph_context import expand_graph_context
            items = expand_graph_context([args.path], args.depth)
            for i in items:
                print(f"[{i['depth']}] {i['title']} ({i['node_type']}) - {i['relation']}")
        elif args.action == "trace":
            from scripts.graph_query import trace_node
            result = trace_node(args.path)
            print(f"Traced {result['nodes_visited']} nodes.")
        elif args.action == "export":
            _run_script("graph_export.py", ["--format", args.format])
        else:
            args._command_help()
    elif args.command == "session" and args.action == "start":
        from scripts.session import session_start
        print(session_start(args.topic))
    elif args.command == "session" and args.action == "close":
        from scripts.session import session_close
        print(session_close(args.topic, args.summary, args.checks))
    elif args.command == "agent" and args.action == "prime":
        from scripts.agent_workflow import agent_prime
        print(agent_prime(project=args.for_project, fix_stale=args.fix_stale))
    elif args.command == "agent" and args.action == "preflight":
        from scripts.agent_workflow import agent_preflight
        print(agent_preflight(args.topic, args.hybrid, args.graph, args.limit))
    elif args.command == "agent" and args.action == "postedit":
        from scripts.agent_workflow import agent_postedit
        print(agent_postedit(args.summary, args.files, args.checks))
    elif args.command == "doctor":
        from scripts.doctor import run_doctor
        sys.exit(run_doctor())
    elif args.command == "snapshot":
        if args.action == "create":
            from scripts.snapshot import create_snapshot
            create_snapshot(args.include_raw)
        elif args.action == "list":
            from scripts.snapshot import list_snapshots
            list_snapshots()
        elif args.action == "restore":
            from scripts.restore_snapshot import restore_snapshot
            restore_snapshot(args.snapshot_name, args.force)
        else:
            args._command_help()
    elif args.command == "knowledge":
        from scripts import knowledge_reconcile as krec
        from scripts import knowledge_revision as kr
        # Every read command here needs a ledger, and a store that has never
        # taken a write does not have one. That is a legitimate state, not an
        # error to traceback on — `status` caught it and `doctor` did not,
        # which only a run against the real store revealed. `callers` is in
        # this list for a different reason: without it, an empty inventory on a
        # store with no ledger prints "No unresolved implicit callers", which
        # reads as "migration complete" when the truth is "nothing recorded".
        if args.action in ("status", "doctor", "reconcile", "callers"):
            try:
                kr.current()
            except kr.LedgerError as exc:
                print(f"no ledger yet: nothing recorded ({exc})")
                return
        if args.action == "snapshots":
            from scripts import measurement_snapshot as ms
            rows = ms.list_snapshots()
            if not rows:
                print("no snapshots")
                return
            for r in rows:
                print(f"{r['snapshot_id']}  purpose={r['purpose']}  "
                      f"revision={r['knowledge_revision']}  coherence={r['coherence']}  "
                      f"gc={r['gc']} ({r['reason']})")
            return
        if args.action == "gc":
            from scripts import measurement_snapshot as ms
            for path in ms.collect_garbage(dry_run=args.dry_run):
                print(("would reclaim " if args.dry_run else "reclaimed ") + path)
            return
        if args.action == "status":
            rev = kr.current()
            print(f"revision:   {rev.revision}")
            print(f"state:      {rev.state}")
            print(f"atomicity:  {rev.atomicity}")
            print("baseline:   " + ("recorded" if rev.manifest_digest
                                    else "ABSENT — run `zurvan knowledge bootstrap`"))
            if rev.manifest_digest:
                # Read-only: reports the gap, never mints. Until 2026-09-28 a
                # hand edit left this command saying CLEAN with no hint.
                from scripts.knowledge_manifest import authoritative_manifest
                live = authoritative_manifest()
                if live == rev.manifest_digest:
                    print("drift:      none")
                elif rev.state != kr.CLEAN:
                    print("drift:      UNRECORDED — the store is SUSPECT; "
                          "reconcile first (the next write will not record it)")
                elif kr.scope_change():
                    old, new = kr.scope_change()
                    print(f"drift:      not comparable — the knowledge scope changed (v{old} "
                          f"to v{new}); the next write records the new baseline (an edit made "
                          "in this window cannot be told apart and is absorbed into it)")
                elif kr.mutations_in(kr.ACTIVE):
                    print("drift:      UNRECORDED — an operation is in flight; "
                          "the change may be its own writes")
                else:
                    print("drift:      UNRECORDED — the wiki changed outside the "
                          "mutation barrier (an editor, or a writer that bypasses "
                          "safe_write); the next write records it as "
                          "EXTERNAL_OBSERVED")
            from scripts import derived_health as dh
            for kind in ("search", "graph"):
                state, built, _, reason = dh.store_health(kind)
                line = f"{state}" + (f" (built from {built})" if built else "")
                print(f"{kind + ':':11} {line}" + (f" — {reason}" if reason else ""))
        elif args.action == "bootstrap":
            print(f"bootstrapped at revision {kr.bootstrap(actor='cli')}")
        elif args.action == "callers":
            callers = kr.implicit_callers()
            if not callers:
                print("No unresolved implicit callers.")
            for caller, count in sorted(callers.items(), key=lambda kv: -kv[1]):
                print(f"{count:6}  {caller}")
            if callers and args.strict:
                print(f"{len(callers)} unresolved implicit caller(s): Z0 gate "
                      "item 3 requires none")
                sys.exit(1)
        elif args.action == "doctor":
            reports = krec.inspect()
            rev = kr.current()
            if not reports:
                print(f"{rev.state} revision {rev.revision}; no orphans.")
            else:
                print(krec.format_report(reports, "NEEDS_REVIEW", rev.revision))
        elif args.action == "reconcile":
            result = krec.reconcile(accept=args.accept, actor=args.actor,
                                    reason=args.reason)
            print(krec.format_report(result["reports"], result["status"],
                                     result["revision"]))
            print(f"\nstatus: {result['status']}")
            if result["status"] == "NEEDS_REVIEW":
                raise SystemExit(1)
        else:
            args._command_help()
    else:
        _build_parser().print_help()


def _search_plan_cli(args):
    """`zurvan search --plan`: one planned query against the home store."""
    import json
    from scripts.context_export import _compact_result as _compact
    from scripts.direct_resolver import view_for_store
    from scripts.query_planner import plan_event, plan_search
    from scripts.request_context import ScopeError, for_home, home_project, open_store
    if getattr(args, "save", False):
        print("--save is not supported with --plan", file=sys.stderr)
        sys.exit(2)
    ctx = for_home("cli")
    try:
        handle = open_store(ctx, home_project())
        pr = plan_search(ctx, args.query, view=view_for_store(handle), intent=args.intent,
                         hide_root=handle.root)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
    except ScopeError as exc:
        print(exc.code, file=sys.stderr)
        sys.exit(2)
    route = pr.route
    trace_path = None
    if getattr(args, "trace", False) or getattr(args, "trace_mode", None):
        from scripts.context_export import _write_retrieval_trace
        trace_path = _write_retrieval_trace(
            command="search", query=args.query, mode="plan", limit=10, results=pr.results,
            trace_id=getattr(args, "trace_id", None), trace_mode=getattr(args, "trace_mode", None) or "summary",
            timings=pr.timings, extra_events=[("retrieval.plan", plan_event(pr, ctx))])
    if args.as_json:
        doc = {
            "status": pr.status,
            "route": {"query_class": route.query_class if route else None,
                      "rules_fired": list(route.rules_fired) if route else []},
            "policy_id": pr.policy_id,
            "reason": pr.reason,
            "claim_status": pr.claim_status,
            "results": [dict(_compact(c), tier=c.get("tier", "T2")) for c in pr.results],
        }
        if trace_path:
            doc["trace_path"] = trace_path
        if getattr(args, "explain", False):
            doc["timings_ms"] = pr.timings
        print(json.dumps(doc, indent=2))
        return
    print(f"status: {pr.status} | class: {route.query_class if route else '-'} | policy: {pr.policy_id}")
    if pr.claim_status:
        print(f"claim status: {pr.claim_status}")
    if pr.reason:
        print(f"reason: {pr.reason}")
    for i, c in enumerate(pr.results, 1):
        print(f"{i}. [{c.get('tier', 'T2')}] {c['source_path']} | Score: {c.get('hybrid_score', 'N/A')} "
              f"| Snippet: {(c.get('text') or '')[:100]}...")
    if getattr(args, "explain", False):
        print("\nStage timings (ms):")
        for name, value in pr.timings.items():
            print(f"  {name:<12} {value:>10.3f}")
    if trace_path:
        print(f"Trace written: {trace_path}")


def main() -> None:
    return _main()


if __name__ == "__main__":
    main()
