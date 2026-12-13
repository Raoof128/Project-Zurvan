"""Z3a §5.4: the query planner above the unchanged hybrid engine.

`semantic` queries return `search_hybrid`'s list untouched (anti-goal: no change
for them). Routed queries get tiers: T0 resolver hits, T1 the literal-verified
exact lane, T2 the unchanged hybrid result as fill, de-duplicated by chunk id in
tier order. Scope is checked before anything is routed or opened.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from scripts.direct_resolver import Resolution, resolve
from scripts.embed import EmbeddingSpaceMismatch, EmbeddingUnavailable
from scripts.exact_lane import page_chunks, path_hits, phrase_literal_hits
from scripts.query_router import Route, route
from scripts.request_context import ScopeError, check_scope

SEMANTIC_POLICY = "weighted_sum_v1_kw0.2"
ROUTED_POLICY = "routed_tiers_v1"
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
                hybrid_fn=None, hide_root=None) -> PlanResult:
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
    tier0 = [c for p in t0_pages for c in page_chunks(view.index_path, p, limit)]
    timings["resolve"] = _ms(t)

    t = time.perf_counter()
    tier1 = [c for p in t1_pages for c in page_chunks(view.index_path, p, 1)]
    tier1 += phrase_literal_hits(view.index_path, r.literal)
    timings["t1"] = _ms(t)

    t = time.perf_counter()
    degraded = False
    try:
        tier2 = list(hybrid_fn(query, limit) or [])
    except (EmbeddingUnavailable, EmbeddingSpaceMismatch):
        tier2, degraded = [], True
    timings["t2"] = _ms(t)

    merged, seen = [], set()
    for c in _tag(tier0, "T0", T0_SCORE) + _tag(tier1, "T1", T1_SCORE) + _tag(tier2, "T2"):
        if c["chunk_id"] in seen:
            continue
        seen.add(c["chunk_id"])
        merged.append(c)
        if len(merged) >= limit:
            break

    is_key = r.query_class in ("exact_identifier", "hash")
    if is_key and res.status == "miss":
        status = "not_found"
    elif degraded:
        status = "degraded"
    else:
        status = "ok"
    return PlanResult(status, merged, r, res, ROUTED_POLICY, _own(timings))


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
        "timings": result.timings,
        "result_tiers": tiers,
    }
