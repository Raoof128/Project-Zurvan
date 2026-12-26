"""Check Python and Rust MCP plans against plan_search on a synthetic store.

Run ``python -m scripts.mcp_planner_parity --binary PATH`` with cached MiniLM
weights, or add ``--mock`` for a mechanics-only run. Use ``--server python``
or ``--server rust`` to run just one peer. ``--fixture-only`` leaves
a fresh store and authored eval_search cases in a new temporary directory.
No mode accepts a pre-existing store or an evaluation instrument.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from scripts.mcp_parity import DEFAULT_B, REPO, Peer

PROTOCOLS = ("2025-11-25", "2026-07-28")
HASH_A = "d7abc240317f" + "1" * 52
HASH_B = "d7abc240317f" + "2" * 52
BODY_HASH = "aa124bd34190de57" + "f" * 48
CLAIM = "clm_a123456789abcdef"
LEGACY = "claim-0123abcd"
OLD = "clm_b123456789abcdef"
REVOKED = "wiki/claims/change.md"
FORBIDDEN = "wiki/traces/forbidden.md"
HIDDEN_MARKER = "retired_probe"
PAGES = {
    "wiki/labs/guide.md": "# Orchards\n\nPicking pears before the first frost.",
    "docs/guide.md": "# Lanterns\n\nLamp oil and brass hurricane lanterns.",
    "docs/engine.md": (
        "# Turbines\n\nThe rotor calibration tool is tune_rotor with --dry-run.\n\n"
        "## Checks\n\nUse checkValve to verify the pressure sensor."
    ),
    "wiki/notes/café.md": "# Café\n\nFreshly roasted coffee beans.",
    "wiki/notes/reports.md": (
        "# Incident\n\nThe backup stalled with BufferOverflowError while reading wax tablets.\n"
        "See docs/engine.md for the procedure.\n\n"
        "## Retry\n\nThe second report said CACHE_TOO_WARM during archiving."
    ),
    "wiki/notes/sky.md": (
        f"# Trails\n\nThe meteor shower left a silver trail. Observation digest {BODY_HASH}."
    ),
    "wiki/notes/run.md": "# Telemetry\n\nThe recorder emitted trace-20240102T030405Z-flight.",
    "wiki/sources/a.md": f"---\nhash: {HASH_A}\n---\n# Tides\n\nA lunar tide chart.",
    "wiki/sources/b.md": f"---\nhash: {HASH_B}\n---\n# Moss\n\nMoisture levels in moss.",
    "wiki/claims/active.md": (
        f"---\nclaim_id: {CLAIM}\nlegacy_id: {LEGACY}\nauthority: structured\n"
        "status: asserted\n---\n# Depth\n\nThe coral reef is nine metres deep."
    ),
    "wiki/claims/old.md": (
        f"---\nclaim_id: {OLD}\nauthority: structured\nstatus: retracted\n---\n"
        "# Old depth\n\nDisputed record."
    ),
    REVOKED: (
        "---\nauthority: structured\nstatus: asserted\n---\n"
        f"# Withdrawn\n\nThe {HIDDEN_MARKER} counted violet butterflies."
    ),
    "wiki/decisions/choose-cedar.md": "# Choice\n\nUse cedar planks in the boat hull.",
    FORBIDDEN: "# Excluded trace\n\nRestrictedFixtureMarker",
}

# Ordinary authored examples for an eval_search before/after check. Separate
# from planner cases, which include missing targets and ordered tier assertions.
EVAL_CASES = {
    "picking pears before frost": "wiki/labs/guide.md",
    "oil for hurricane lanterns": "docs/guide.md",
    "rotor calibration tool": "docs/engine.md",
    "roasted coffee beans": "wiki/notes/café.md",
    "backup reading wax tablets": "wiki/notes/reports.md",
    "meteor shower": "wiki/notes/sky.md",
    "telemetry recorder": "wiki/notes/run.md",
    "lunar tide chart": "wiki/sources/a.md",
    "moisture levels in moss": "wiki/sources/b.md",
    "coral reef depth": "wiki/claims/active.md",
    "cedar boat hull": "wiki/decisions/choose-cedar.md",
    "pressure sensor": "docs/engine.md",
}


def environment(root: Path, mock: bool) -> dict[str, str]:
    # Keep the offline weights, never inherited store overrides or credentials.
    # An explicit Matplotlib cache avoids a macOS font inventory during the
    # first sentence-transformers import in a brand-new home directory.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR", "MPLCONFIGDIR") if k in os.environ}
    hf = os.getenv("HF_HOME") or str(Path.home() / ".cache/huggingface")
    env.update(
        HOME=str(root / "home"),
        HF_HOME=str(Path(hf).expanduser().resolve()),
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        RAYON_NUM_THREADS="2",
        PYTHONPATH=str(REPO),
        PYTHONDONTWRITEBYTECODE="1",
        ZURVAN_ROOT=str(root),
        ZURVAN_SEARCH_DB=str(root / "data/search.sqlite"),
        ZURVAN_CONFIG_DIR=str(root / "config"),
        ZURVAN_CODE_ROOT=str(REPO),
        ZURVAN_PYTHON=sys.executable,
        ZURVAN_MCP_READONLY="1",
        ZURVAN_MCP_ALLOW_RAW_READ="0",
        ZURVAN_EMBED_PROVIDER="mock" if mock else "sentence_transformers",
        ZURVAN_EMBED_MODEL="mock_model" if mock else "all-MiniLM-L6-v2",
    )
    return env


def build_fixture(root: Path, mock: bool) -> dict:
    root.mkdir(mode=0o700)  # Exclusive creation, including in fixture-only mode.
    env = environment(root, mock)
    (root / "home").mkdir()
    for rel, content in PAGES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "\n", encoding="utf-8")
    gold = root / "examples.jsonl"
    gold.write_text(
        "".join(
            json.dumps({"query": query, "expected_paths": [path]}) + "\n"
            for query, path in EVAL_CASES.items()
        ),
        encoding="utf-8",
    )
    entry = {"state": "DEV", "sha256": hashlib.sha256(gold.read_bytes()).hexdigest()}
    (root / "eval").mkdir()
    (root / "eval/datasets.json").write_text(
        json.dumps({"datasets": {"synthetic-planner": entry}}), encoding="utf-8"
    )
    # Invoke the publication worker directly so a timeout stops the builder.
    for cmd in (
        ("scripts.cli", "knowledge", "bootstrap"),
        ("scripts.rebuild_search_index", "--path-index"),
    ):
        subprocess.run(
            [sys.executable, "-m", *cmd],
            cwd=root,
            env=env,
            check=True,
            timeout=360,
            stdout=subprocess.DEVNULL,
        )
    db = Path(env["ZURVAN_SEARCH_DB"])
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM index_meta"))
        providers = conn.execute("SELECT DISTINCT provider FROM embeddings").fetchall()
        paths = {row[0] for row in conn.execute("SELECT DISTINCT source_path FROM chunks")}
    if providers != [(env["ZURVAN_EMBED_PROVIDER"],)] or paths != set(PAGES) - {
        "wiki/claims/old.md",
        FORBIDDEN,
    }:
        raise RuntimeError("fixture embedding provider or page coverage is incorrect")
    return {
        "root": str(root),
        "index": str(db),
        "gold": str(gold),
        "provider": providers[0][0],
        "revision": int(meta["built_from_revision"]),
        "manifest": meta["built_from_manifest"],
    }


@dataclass(frozen=True)
class Case:
    name: str
    query: str
    route: str
    first: str = "T2"
    status: str = "ok"
    limit: int = 6


CASES = (
    Case("path", "docs/engine.md", "path", "T0"),
    Case("relative", "././docs/engine.md", "path", "T0"),
    Case("unique_suffix", "engine.md", "path", "T0"),
    Case("ambiguous_suffix", "guide.md", "path", "T1"),
    Case("substring", "GUIDE.md", "path", "T1"),
    Case("unicode", "wiki/notes/café.md", "path", "T0"),
    Case("excluded_path", FORBIDDEN, "path"),
    Case("missing_path", "docs/absent.md", "path"),
    Case("hash", HASH_A, "hash", "T0"),
    Case("upper_prefix", HASH_A[:16].upper(), "hash", "T0"),
    Case("ambiguous_hash", HASH_B[:12], "hash", "T0"),
    Case("body_prefix", BODY_HASH[:16], "hash", "T1"),
    Case("missing_hash", "ab42" * 16, "hash", status="not_found"),
    Case("unknown_short_hash", "ab42" * 4, "hash"),
    Case("exception", "BufferOverflowError", "error_string", "T1"),
    Case("quoted_error", '"CACHE_TOO_WARM"', "error_string", "T1"),
    Case("flag", "use --dry-run", "code", "T1"),
    Case("function", "tune_rotor", "code", "T1"),
    Case("camel", "checkValve", "code", "T1"),
    Case("literal", '"silver trail"', "literal", "T1"),
    Case("trace", "trace-20240102T030405Z-flight", "literal", "T1"),
    Case("nonselective", "guide.md", "path", limit=2),
    Case("claim", CLAIM, "exact_identifier", "T0"),
    Case("legacy", LEGACY, "exact_identifier", "T0"),
    Case("decision", "choose-cedar", "exact_identifier", "T0"),
    Case("withdrawn", OLD, "exact_identifier", status="not_current"),
    Case("missing", "clm_d000000000000000", "exact_identifier", status="not_found"),
    Case("priority", f"{CLAIM} in docs/engine.md", "exact_identifier", "T0"),
    Case("hidden_exact", HIDDEN_MARKER, "code"),
    Case("hidden_semantic", "violet butterflies", "semantic"),
    Case("semantic", "what can I pick before the first frost", "semantic"),
)


def reference(root: Path, case: Case) -> tuple[dict, list[str]]:
    from scripts.direct_resolver import StoreView
    from scripts.query_planner import plan_search
    from scripts.request_context import RequestContext

    view = StoreView(root, root / "data/search.sqlite", "synthetic")
    ctx = RequestContext("parity", frozenset({"READ"}), frozenset({view.project}))
    plan = plan_search(ctx, case.query, view=view, limit=case.limit, hide_root=root)
    ids = [hit["chunk_id"] for hit in plan.results]
    paths = [hit["source_path"] for hit in plan.results]
    tiers = [hit.get("tier", "T2") for hit in plan.results]
    # Catch accidental changes to the fixture instead of accepting two empty
    # results, two identical leaks or a quietly disabled exact lane as parity.
    if (
        not plan.route
        or plan.route.query_class != case.route
        or plan.status != case.status
        or len(set(ids)) != case.limit
        or len(ids) != case.limit
        or tiers[0] != case.first
        or REVOKED in paths
        or FORBIDDEN in paths
    ):
        raise RuntimeError(f"{case.name}: reference failed fixture preconditions")
    return {
        "status": plan.status,
        "route": plan.route.query_class,
        "rules_fired": list(plan.route.rules_fired),
        "resolver": plan.resolution.status if plan.resolution else "n/a",
        "policy_id": plan.policy_id,
        "claim_status": plan.claim_status,
        "t1_selective": plan.t1_selective,
        "tiers": tiers,
        "chunk_ids": ids,
    }, paths


def differences(response: dict, expected: dict, paths: list[str]) -> list[str]:
    result = response.get("result")
    if (
        "error" in response
        or not isinstance(result, dict)
        or result.get("isError", False) is not False
    ):
        return ["tool_error"]
    actual = result.get("structuredContent")
    if not isinstance(actual, dict):
        return ["structuredContent"]
    # Require explicit nulls. JSON true must not compare equal to the number 1.
    failed = [
        key
        for key, value in expected.items()
        if key not in actual or type(actual[key]) is not type(value) or actual[key] != value
    ]
    text = actual.get("result")
    if not isinstance(text, str) or not text:
        return failed + ["result"]
    if result.get("content") != [{"type": "text", "text": text}]:
        failed.append("content")
    if (
        f"Plan: {expected['status']} ({expected['route']}), resolver {expected['resolver']}"
        not in text.splitlines()
    ):
        failed.append("rendered_status")
    if re.findall(r"^\d+\. (.+?) \(score ", text, re.MULTILINE) != paths:
        failed.append("rendered_paths")
    if any(
        marker in text for marker in (REVOKED, FORBIDDEN, HIDDEN_MARKER, "RestrictedFixtureMarker")
    ):
        failed.append("visibility")
    return failed


def incompatible_rejected(response: dict) -> bool:
    result = response.get("result")
    return (
        "error" not in response
        and isinstance(result, dict)
        and result.get("isError") is True
        and result.get("structuredContent") is None
        and any("hybrid=true" in part.get("text", "") for part in result.get("content", []))
    )


def check(root: Path, servers: dict[str, str], mock: bool) -> int:
    env = environment(root, mock)
    fixture = build_fixture(root, mock)
    # Leave the old, searchable chunks in place. Both exact and hybrid lanes
    # must check the current claim status when serving that generation.
    (root / REVOKED).write_text(
        PAGES[REVOKED].replace("status: asserted", "status: retracted") + "\n",
        encoding="utf-8",
    )
    # The reference imports config at module load. Isolate its model and
    # store the same way as both children, without retaining any overrides.
    original = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(env)
        expected = [(case, reference(root, case)) for case in CASES]
    finally:
        os.environ.clear()
        os.environ.update(original)
    print(json.dumps({k: fixture[k] for k in ("revision", "manifest", "provider")}))
    total_failed = 0
    for (name, command), protocol in product(servers.items(), PROTOCOLS):
        failed = 0
        with closing(Peer(command, env, protocol, cwd=root)) as peer:
            if "error" in peer.initialize:
                raise RuntimeError(f"{name} {protocol}: MCP initialization failed")
            for case, (fields, paths) in expected:
                args = {"query": case.query, "limit": case.limit, "hybrid": True, "plan": True}
                response = peer.request(
                    "tools/call", {"name": "zurvan_search", "arguments": args}, timeout=180
                )
                mismatch = differences(response, fields, paths)
                if mismatch:
                    failed += 1
                    print(f"FAIL {name} {protocol} {case.name} {','.join(mismatch)}")
            bad = {"query": "guide.md", "hybrid": False, "plan": True}
            response = peer.request(
                "tools/call", {"name": "zurvan_search", "arguments": bad}, timeout=90
            )
            if not incompatible_rejected(response):
                failed += 1
                print(f"FAIL {name} {protocol} incompatible_hybrid")
        print(f"{name} {protocol} {len(CASES) + 1 - failed} passed, {failed} failed")
        total_failed += failed
    return int(total_failed != 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path(DEFAULT_B))
    parser.add_argument("--server", choices=("both", "rust", "python"), default="both")
    parser.add_argument("--fixture-only", action="store_true")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args()
    try:
        if args.fixture_only:
            base = Path(tempfile.mkdtemp(prefix="planner-eval-")).resolve()
            print(json.dumps(build_fixture(base / "store", args.mock)))
            return 0
        servers = {}
        if args.server in ("both", "python"):
            servers["python"] = shlex.join([sys.executable, "-m", "scripts.mcp_server"])
        if args.server in ("both", "rust"):
            servers["rust"] = shlex.quote(str(args.binary.resolve(strict=True)))
        with tempfile.TemporaryDirectory(prefix="planner-parity-") as temp:
            return check(Path(temp).resolve() / "store", servers, args.mock)
    except (OSError, sqlite3.Error, RuntimeError, subprocess.SubprocessError, queue.Empty) as exc:
        print(f"Parity setup or transport failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
