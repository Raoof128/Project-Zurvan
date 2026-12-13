"""Z3a §5.4–5.5: tiers, statuses, identity of the semantic route, the plan event."""
import json
import os

import pytest

from scripts.direct_resolver import view_for_snapshot
from scripts.embed import EmbeddingUnavailable
from scripts.query_planner import PlanResult, plan_event, plan_search
from scripts.rebuild_search_index import rebuild_search_index
from scripts.request_context import RequestContext, ScopeError

CLAIM = "clm_0123456789abcdef"
PAGES = {
    "wiki/claims/claim-0a1b2c3d.md": (
        f'---\ntype: "claim"\nclaim_id: "{CLAIM}"\nlegacy_id: "claim-0a1b2c3d"\nstatus: "asserted"\n---\n\n'
        "# Claim\nThe broker refuses a run once the budget is spent.\n"),
    "wiki/notes/code.md": "# Code\n\nCall search_hybrid( with a limit to rank chunks.\n",
    "wiki/notes/other.md": "# Other\n\nNothing exact here, only prose about ranking.\n",
    "wiki/decisions/some-decision-slug.md": "# Decision\n\nWe chose the slow path.\n",
}


@pytest.fixture(scope="module")
def view(tmp_path_factory):
    root = tmp_path_factory.mktemp("planner") / "store"
    for rel, text in PAGES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    saved = {k: os.environ.get(k) for k in ("ZURVAN_EMBED_PROVIDER", "ZURVAN_EMBED_MODEL")}
    os.environ["ZURVAN_EMBED_PROVIDER"], os.environ["ZURVAN_EMBED_MODEL"] = "mock", "mock_model"
    try:
        rebuild_search_index(str(root / "search.sqlite"), root=root)
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    return view_for_snapshot(root, "a")


@pytest.fixture
def ctx():
    return RequestContext("t", frozenset({"READ"}), frozenset({"a"}))


def chunk(cid, path="wiki/notes/other.md", score=0.5):
    return {"chunk_id": cid, "source_path": path, "heading": "", "text": "t", "hybrid_score": score}


def test_semantic_is_identity(ctx, view):
    sentinel = [chunk("c1")]
    r = plan_search(ctx, "how does the ledger work", view=view, hybrid_fn=lambda q, n: sentinel)
    assert isinstance(r, PlanResult)
    assert r.results is sentinel and r.policy_id == "weighted_sum_v1_kw0.2" and r.status == "ok"


def test_empty_query_is_identity(ctx, view):
    sentinel = []
    assert plan_search(ctx, "", view=view, hybrid_fn=lambda q, n: sentinel).results is sentinel


def test_semantic_exception_propagates(ctx, view):
    def boom(q, n):
        raise EmbeddingUnavailable("x")
    with pytest.raises(EmbeddingUnavailable):
        plan_search(ctx, "plain words here", view=view, hybrid_fn=boom)


def test_claim_tiers_order_and_dedupe(ctx, view):
    def hyb(q, n):
        t0 = plan_search(ctx, CLAIM, view=view, hybrid_fn=lambda q, n: []).results[0]["chunk_id"]
        return [chunk(t0, "wiki/claims/claim-0a1b2c3d.md", 0.9), chunk("z9", score=0.3)]
    r = plan_search(ctx, CLAIM, view=view, hybrid_fn=hyb)
    tiers = [c["tier"] for c in r.results]
    assert tiers[0] == "T0" and r.results[0]["hybrid_score"] == 1.0
    assert r.results[0]["source_path"] == "wiki/claims/claim-0a1b2c3d.md"
    assert tiers[-1] == "T2" and len({c["chunk_id"] for c in r.results}) == len(r.results)
    assert tiers == sorted(tiers)


def test_code_literal_is_t1(ctx, view):
    r = plan_search(ctx, "where is search_hybrid", view=view, hybrid_fn=lambda q, n: [chunk("z9")])
    assert r.route.query_class == "code" and r.results[0]["tier"] == "T1"
    assert r.results[0]["hybrid_score"] == 0.99 and r.results[0]["source_path"] == "wiki/notes/code.md"


def test_decision_slug_resolves_to_t0(ctx, view):
    r = plan_search(ctx, "some-decision-slug", view=view, hybrid_fn=lambda q, n: [])
    assert r.results and r.results[0]["source_path"] == "wiki/decisions/some-decision-slug.md"


def test_routed_policy_id(ctx, view):
    assert plan_search(ctx, CLAIM, view=view, hybrid_fn=lambda q, n: []).policy_id == "routed_tiers_v1"


def test_unknown_claim_is_not_found_with_fill(ctx, view):
    r = plan_search(ctx, "clm_ffffffffffffffff", view=view, hybrid_fn=lambda q, n: [chunk("c9")])
    assert r.status == "not_found" and [c["tier"] for c in r.results] == ["T2"]


def test_routed_degraded_keeps_t0_t1(ctx, view):
    def boom(q, n):
        raise EmbeddingUnavailable("x")
    r = plan_search(ctx, CLAIM, view=view, hybrid_fn=boom)
    assert r.status == "degraded" and r.results and all(c["tier"] != "T2" for c in r.results)


def test_future_intent_unsupported(ctx, view):
    r = plan_search(ctx, "anything", view=view, intent="contradiction", hybrid_fn=lambda q, n: [chunk("c")])
    assert r.status == "unsupported" and "contradiction" in r.reason and r.results == []


@pytest.mark.parametrize("intent", [None, "exact_lookup", "semantic_lookup", "code_lookup"])
def test_routable_intents(ctx, view, intent):
    assert plan_search(ctx, "plain words", view=view, intent=intent,
                       hybrid_fn=lambda q, n: []).status == "ok"


def test_bad_intent(ctx, view):
    with pytest.raises(ValueError, match="BAD_INTENT"):
        plan_search(ctx, "x", view=view, intent="zzz", hybrid_fn=lambda q, n: [])


def test_limit_respected(ctx, view):
    many = [chunk(f"c{i}") for i in range(30)]
    assert len(plan_search(ctx, CLAIM, view=view, limit=3, hybrid_fn=lambda q, n: many).results) == 3


def test_out_of_scope_view_refused(view):
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"b"}))
    with pytest.raises(ScopeError):
        plan_search(ctx, "plain words", view=view, hybrid_fn=lambda q, n: [])


def test_timings_present(ctx, view):
    t = plan_search(ctx, CLAIM, view=view, hybrid_fn=lambda q, n: []).timings
    assert {"route", "resolve", "t1", "t2", "planner_own"} <= set(t)


def test_plan_event_has_no_query_text(ctx, view):
    r = plan_search(ctx, CLAIM, view=view, hybrid_fn=lambda q, n: [])
    ev = plan_event(r, ctx)
    assert CLAIM not in json.dumps(ev) and ev["scope_digest"] == ctx.digest()
    assert ev["query_class"] == "exact_identifier" and ev["resolver"] == "hit"
    assert ev["policy_id"] == "routed_tiers_v1" and "lanes" in ev


def test_plan_event_type_is_allowed():
    from scripts.trace_schema import ALLOWED_EVENT_TYPES
    assert "retrieval.plan" in ALLOWED_EVENT_TYPES
