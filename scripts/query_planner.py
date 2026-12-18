"""Z3a §5.4: the query planner above the unchanged hybrid engine.

`semantic` queries return `search_hybrid`'s list untouched (anti-goal: no change
for them). Routed queries get tiers: T0 resolver hits, T1 the literal-verified
exact lane, T2 the unchanged hybrid result as fill, de-duplicated by chunk id in
tier order. Scope is checked before anything is routed or opened.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from scripts.direct_resolver import Resolution, resolve
from scripts.embed import EmbeddingSpaceMismatch, EmbeddingUnavailable
from scripts.claim_visibility import NONCURRENT, page_is_hidden
from scripts.exact_lane import (LaneUnavailable, hash_prefix_hits, page_chunks, path_hits,
                                phrase_literal_hits)
from scripts.query_router import Route, route
from scripts.request_context import ScopeError, check_scope

SEMANTIC_POLICY = "weighted_sum_v1_kw0.2"
# v2 (Z3a.1): T1 goes above T2 only when it is selective; a literal that matches more than half
# the page no longer displaces the ranked list (Z3a-2 G2: two error strings lost a rank-1 answer).
ROUTED_POLICY = "routed_tiers_v2"
T0_SCORE, T1_SCORE = 1.0, 0.99
ROUTABLE_INTENTS = {None, "exact_lookup", "semantic_lookup", "code_lookup"}
UNSUPPORTED_INTENTS = {
    "temporal_state": "no temporal lane in Z3a (the claim ledger exists; the planner lane does not)",
    "contradiction": "the contradiction engine (Z7) is not built",
    "provenance": "no provenance lane in Z3a",
    "decision_rationale": "no decision-rationale lane in Z3a",
    "cross_project": "federated planning is not in Z3a",
    "global_synthesis": "community generations (Z8) are not built",
    "multi_hop_investigation": "the LAB graph/DRIFT capability (Z9) is not built",
}


@dataclass(frozen=True)
class PlanResult:
    status: str
    results: list
    route: Route | None
    resolution: Resolution | None
    policy_id: str
    timings: dict
    reason: str | None = None
    claim_status: str | None = None
    t1_selective: bool | None = None


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 3)


def _tag(chunks, tier, score=None):
    out = []
    for c in chunks:
        d = dict(c)
        d["tier"] = tier
        if score is not None:
            d["hybrid_score"] = score
        out.append(d)
    return out


def plan_search(ctx, query: str, *, view, limit: int = 10, intent: str | None = None,
                hybrid_fn=None, hide_root=None, hash_prefix: bool = False) -> PlanResult:
    check_scope(ctx)
    if view.project not in ctx.allowed_projects:
        raise ScopeError("OUT_OF_SCOPE", "the store view is outside the request context")
    if intent not in ROUTABLE_INTENTS and intent not in UNSUPPORTED_INTENTS:
        raise ValueError("BAD_INTENT")
    if hybrid_fn is None:
        from scripts.hybrid_search import search_hybrid

        def hybrid_fn(q, n):
            return search_hybrid(q, limit=n, db_path=str(view.index_path), hide_root=hide_root)

    timings = {"route": 0.0, "resolve": 0.0, "t1": 0.0, "t2": 0.0}
    if intent in UNSUPPORTED_INTENTS:
        return PlanResult("unsupported", [], None, None, ROUTED_POLICY, _own(timings),
                          f"{intent}: {UNSUPPORTED_INTENTS[intent]}")

    t = time.perf_counter()
    decisions = Path(view.root) / "wiki" / "decisions"
    r = route(query, decision_exists=lambda slug: (decisions / f"{slug}.md").is_file())
    timings["route"] = _ms(t)

    if r.query_class == "semantic":
        t = time.perf_counter()
        results = hybrid_fn(query, limit)
        timings["t2"] = _ms(t)
        return PlanResult("ok", results, r, None, SEMANTIC_POLICY, _own(timings))

    t = time.perf_counter()
    res = resolve(ctx, view, r)
    t0_pages = list(res.pages)
    t1_pages = []
    if r.query_class == "path":
        p0, p1 = path_hits(view, r.literal)
        t0_pages += [p for p in p0 if p not in t0_pages]
        t1_pages = list(p1)
    degraded = False
    try:
        tier0 = _interleave([page_chunks(view.index_path, p, limit) for p in t0_pages])
    except LaneUnavailable:
        tier0, degraded = [], True
    timings["resolve"] = _ms(t)

    t = time.perf_counter()
    try:
        tier1 = [c for p in t1_pages for c in page_chunks(view.index_path, p, 1)]
        tier1 += phrase_literal_hits(view.index_path, r.literal)
        if hash_prefix and r.query_class == "hash":  # Z3a-H §5.7.3; never on unless asked
            have = {c["chunk_id"] for c in tier1}
            for k in r.keys:
                for c in hash_prefix_hits(view.index_path, k):
                    if c["chunk_id"] not in have:
                        have.add(c["chunk_id"])
                        tier1.append(c)
    except LaneUnavailable:
        tier1, degraded = [], True
    # T1 is a search lane: a page that is no longer current knowledge is hidden, as the
    # hybrid lane hides it. T0 answers an explicit key and keeps it, with its status.
    tier1 = [c for c in tier1 if not page_is_hidden(view.root, c.get("source_path") or "")]
    timings["t1"] = _ms(t)

    t = time.perf_counter()
    try:
        tier2 = list(hybrid_fn(query, limit) or [])
    except (EmbeddingUnavailable, EmbeddingSpaceMismatch, sqlite3.Error, OSError):
        tier2, degraded = [], True
    timings["t2"] = _ms(t)

    # Selective: the literal matches at most half the page. Otherwise exact matching does not
    # discriminate, and the ranked list keeps the top while T1 only fills below it.
    t1_selective = len(tier1) <= limit // 2
    t1, t2 = _tag(tier1, "T1", T1_SCORE), _tag(tier2, "T2")
    merged, seen = [], set()
    for c in _tag(tier0, "T0", T0_SCORE) + (t1 + t2 if t1_selective else t2 + t1):
        if c["chunk_id"] in seen:
            continue
        seen.add(c["chunk_id"])
        merged.append(c)
        if len(merged) >= limit:
            break

    reason = None
    # A miss is authoritative only for a key the store would hold in full: a claim or
    # decision id, or a full sha256. A partial or 40-hex (git) hash is not (Z3a-2).
    authoritative = r.query_class == "exact_identifier" or (
        r.query_class == "hash" and any(len(k) == 64 for k in r.keys))
    if authoritative and res.status == "miss":
        status = "not_found"
    elif res.claim_status in NONCURRENT:
        status = "not_current"
    elif degraded:
        status = "degraded"
    elif t0_pages and not tier0:
        status, reason = "degraded", "a resolved page is not in the index (stale index: rebuild)"
    else:
        status = "ok"
    return PlanResult(status, merged, r, res, ROUTED_POLICY, _own(timings),
                      reason=reason,
                      claim_status=res.claim_status,
                      t1_selective=t1_selective)


def _interleave(lists) -> list:
    """Round-robin across resolved pages, so one long page cannot hide the others."""
    out, i = [], 0
    while any(i < len(x) for x in lists):
        out.extend(x[i] for x in lists if i < len(x))
        i += 1
    return out


def _own(timings: dict) -> dict:
    out = dict(timings)
    out["planner_own"] = round(timings["route"] + timings["resolve"] + timings["t1"], 3)
    return out


def plan_event(result: PlanResult, ctx) -> dict:
    """The `retrieval.plan` trace payload. No query text, no literal, no keys."""
    r, res = result.route, result.resolution
    lanes = []
    if r is not None and r.query_class != "semantic":
        lanes = ["resolver", "t1_exact", "t2_hybrid"]
    elif r is not None:
        lanes = ["t2_hybrid"]
    tiers = {}
    for c in result.results:
        tiers[c.get("tier", "T2")] = tiers.get(c.get("tier", "T2"), 0) + 1
    return {
        "query_class": r.query_class if r else None,
        "rules_fired": list(r.rules_fired) if r else [],
        "lanes": lanes,
        "resolver": res.status if res else "n/a",
        "status": result.status,
        "scope_digest": ctx.digest(),
        "policy_id": result.policy_id,
        "claim_status": result.claim_status,
        "t1_selective": result.t1_selective,
        "timings": result.timings,
        "result_tiers": tiers,
    }
