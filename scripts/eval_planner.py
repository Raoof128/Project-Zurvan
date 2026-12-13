"""Z3a §5.6: score today's hybrid engine and the planner on DEV, per stratum.

Both runs use ONE coherent measurement snapshot (its `search.sqlite` and frozen
`wiki/`). The candidate's T2 reuses the baseline's hybrid list for the same
query, so each item is embedded and scanned once. The report names items by
DEV index and stratum only: no query text, literal or key ever reaches it.
"""
from __future__ import annotations

import hashlib
import json
import os
import statistics
import time
from pathlib import Path

from scripts.direct_resolver import _claim_map, _hash_map, allowed_page_list, page_list, view_for_snapshot
from scripts.query_planner import plan_search
from scripts.request_context import RequestContext


def _plan(ctx, query, view, hybrid_fn):
    return plan_search(ctx, query, view=view, hybrid_fn=hybrid_fn)


def _to_rows(chunks) -> list:
    from scripts.z1b_candidate import chunk_to_page
    out = []
    for c in chunks or []:
        page = chunk_to_page(c.get("source_path"), "")
        if page is not None:
            heading = c.get("heading")
            out.append({"page": page, "heading": heading if isinstance(heading, str) else None,
                        "score": float(c.get("hybrid_score", 0.0))})
    return out


def _pct(values) -> dict:
    vals = sorted(values)
    if not vals:
        return {"p50": None, "p95": None, "n": 0}
    p95 = vals[min(len(vals) - 1, max(0, int(round(0.95 * len(vals))) - 1))]
    return {"p50": round(statistics.median(vals), 3), "p95": round(p95, 3), "n": len(vals)}


def _prewarm(view) -> None:
    from scripts.exact_lane import _page_rows
    _claim_map(view)
    _hash_map(view)
    page_list(view)
    allowed_page_list(view)
    if Path(view.index_path).is_file():
        _page_rows(view.index_path)


def _snapshot_identity(snap: Path) -> dict:
    manifest = snap / "manifest.json"
    out = {"name": snap.name}
    if manifest.is_file():
        out["manifest_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    return out


def run_dev(dev_path, snapshot_dir, *, hybrid_fn=None, project: str = "zurvan") -> dict:
    from scripts import z1b_client
    snap = Path(snapshot_dir)
    view = view_for_snapshot(snap, project)
    ctx = RequestContext("eval_planner", frozenset({"READ"}), frozenset({project}))
    if hybrid_fn is None:
        from scripts.hybrid_search import search_hybrid

        def hybrid_fn(q, n):
            return search_hybrid(q, limit=n, db_path=str(view.index_path))

    cache: dict = {}

    def cached(q, n):
        if (q, n) not in cache:
            t = time.perf_counter()
            res = list(hybrid_fn(q, n) or [])
            cache[(q, n)] = (res, round((time.perf_counter() - t) * 1000, 3))
        return cache[(q, n)][0]

    base_pages, base_ms = [], []

    def baseline_search(q):
        rows = _to_rows(cached(q, 10))
        base_pages.append(rows)
        base_ms.append(cache[(q, 10)][1])
        return rows

    base = z1b_client.client_dev(dev_path, snap, search=baseline_search)

    _prewarm(view)
    plans, cand_pages = [], []

    def candidate_search(q):
        pr = _plan(ctx, q, view, cached)
        plans.append(pr)
        rows = [] if pr.status == "not_found" else _to_rows(pr.results)
        cand_pages.append(rows)
        return rows

    cand = z1b_client.client_dev(dev_path, snap, search=candidate_search)

    base_rows, cand_rows = base.pop("rows", []), cand.pop("rows", [])
    strata = [r["stratum"] for r in base_rows]
    classes = [p.route.query_class if p.route else "unsupported" for p in plans]

    routing: dict = {}
    for s, c in zip(strata, classes):
        routing.setdefault(s, {}).setdefault(c, 0)
        routing[s][c] += 1

    latency: dict = {}
    for i, (c, p) in enumerate(zip(classes, plans)):
        slot = latency.setdefault(c, {"planner_own": [], "t2": []})
        slot["planner_own"].append(p.timings.get("planner_own", 0.0))
        slot["t2"].append(base_ms[i] if i < len(base_ms) else 0.0)

    exact = [i for i, c in enumerate(classes) if c in ("exact_identifier", "hash")]
    report = {
        "baseline": base,
        "candidate": cand,
        "routing": routing,
        "misroutes": [i for i, (s, c) in enumerate(zip(strata, classes)) if s == "semantic" and c != "semantic"],
        "identity_violations": [i for i, c in enumerate(classes)
                                if c == "semantic" and cand_pages[i] != base_pages[i]],
        "not_found": {
            "items": strata.count("not_found"),
            "exact_key_items": len(exact),
            "correct": sum(1 for i, s in enumerate(strata) if s == "not_found" and plans[i].status == "not_found"),
            "false_not_found": sum(1 for i, s in enumerate(strata)
                                   if s != "not_found" and plans[i].status == "not_found"),
        },
        "candidate_abstained_indexes": [i for i, p in enumerate(plans) if p.status == "not_found"],
        "latency_ms": {c: {k: _pct(v) for k, v in slot.items()} for c, slot in latency.items()},
        "movers": [{"index": i, "stratum": strata[i], "baseline_rank": b.get("rank"),
                    "candidate_rank": c.get("rank")}
                   for i, (b, c) in enumerate(zip(base_rows, cand_rows)) if b.get("rank") != c.get("rank")],
        "snapshot": _snapshot_identity(snap),
    }
    return report


def main(snapshot, dev=None, out=None, project=None) -> dict:
    from scripts.request_context import home_project
    from scripts.z1b_dev import dev_path
    report = run_dev(dev or dev_path(must_exist=True), snapshot, project=project or home_project())
    text = json.dumps(report, indent=2, sort_keys=True)
    if out:
        out = Path(out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)  # O_CREAT's mode applies only to a new file
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return report
