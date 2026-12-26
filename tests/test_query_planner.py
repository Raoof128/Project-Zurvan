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


def test_oversized_decision_slug_keeps_original_semantic_query(ctx, view):
    # Valid as a query, too long for a decision page filename on APFS or ext4.
    query = "a-b-" * 63 + "abcd"
    calls = []

    def search(text, limit):
        calls.append((text, limit))
        return [chunk("semantic")]

    result = plan_search(ctx, query, view=view, limit=3, hybrid_fn=search)
    assert result.route.query_class == "semantic"
    assert "decision_slug" not in result.route.rules_fired
    assert calls == [(query, 3)]
    assert result.results == [chunk("semantic")]


def test_oversized_decision_key_is_a_miss_when_resolved_directly(ctx, view):
    from scripts.direct_resolver import resolve
    from scripts.query_router import route

    routed = route("long-" + "s" * 500, decision_exists=lambda _: True)
    assert routed.key_kind == "decision"
    result = resolve(ctx, view, routed)
    assert result.status == "miss" and not result.pages


def test_decision_probe_preserves_unrelated_io_errors(ctx, view, monkeypatch):
    import errno
    from pathlib import Path

    def broken(path):
        raise OSError(errno.EIO, "decision probe failed")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "is_file", broken)
        with pytest.raises(OSError, match="decision probe failed"):
            plan_search(ctx, "some-decision-slug", view=view, hybrid_fn=lambda q, n: [])


def test_routed_policy_id(ctx, view):
    assert plan_search(ctx, CLAIM, view=view, hybrid_fn=lambda q, n: []).policy_id == "routed_tiers_v2"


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
    assert ev["policy_id"] == "routed_tiers_v2" and "lanes" in ev


def test_plan_event_type_is_allowed():
    from scripts.trace_schema import ALLOWED_EVENT_TYPES
    assert "retrieval.plan" in ALLOWED_EVENT_TYPES


# ---- final-review fix pass (2026-12-13) ----------------------------------------------------------

def _fresh_store(tmp_path, pages):
    root = tmp_path / "s"
    for rel, text in pages.items():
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
    return root


def _claim_page(status):
    return (f'---\ntype: "claim"\nauthority: "structured"\nclaim_id: "{CLAIM}"\nstatus: "{status}"\n---\n\n'
            "# Claim\nThe refuses_run_marker broker refuses a run once the budget is spent.\n")


def test_superseded_claim_is_reported_not_current(ctx, tmp_path):
    root = _fresh_store(tmp_path, {"wiki/claims/claim-0a1b2c3d.md": _claim_page("asserted")})
    (root / "wiki/claims/claim-0a1b2c3d.md").write_text(_claim_page("superseded"), encoding="utf-8")
    r = plan_search(ctx, CLAIM, view=view_for_snapshot(root, "a"), hybrid_fn=lambda q, n: [])
    assert r.status == "not_current" and r.claim_status == "superseded"
    assert r.results and r.results[0]["tier"] == "T0"


def test_t1_drops_hidden_claim_pages(ctx, tmp_path):
    root = _fresh_store(tmp_path, {"wiki/claims/claim-0a1b2c3d.md": _claim_page("asserted"),
                                   "wiki/notes/n.md": "# N\n\nAlso refuses_run_marker here.\n"})
    (root / "wiki/claims/claim-0a1b2c3d.md").write_text(_claim_page("retracted"), encoding="utf-8")
    r = plan_search(ctx, "refuses_run_marker", view=view_for_snapshot(root, "a"), hybrid_fn=lambda q, n: [])
    assert [c["source_path"] for c in r.results] == ["wiki/notes/n.md"]


def test_semantic_default_matches_search_hybrid(ctx, view, monkeypatch):
    from scripts.hybrid_search import search_hybrid
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    q = "prose about ranking and memory"
    direct = search_hybrid(q, limit=10, db_path=str(view.index_path))
    assert direct and plan_search(ctx, q, view=view).results == direct


def test_t0_interleaves_ambiguous_pages(ctx, tmp_path):
    body = "\n\n".join(f"## Part {i}\n\nSection {i} text." for i in range(8))
    root = _fresh_store(tmp_path, {
        "wiki/sources/s1.md": "---\nhash: 9d8119228fc3" + "1" * 52 + "\n---\n\n# S1\n\n" + body + "\n",
        "wiki/sources/s2.md": "---\nhash: 9d8119228fc3" + "2" * 52 + "\n---\n\n# S2\n\n" + body + "\n",
    })
    r = plan_search(ctx, "9d8119228fc3", view=view_for_snapshot(root, "a"), limit=4, hybrid_fn=lambda q, n: [])
    assert {c["source_path"] for c in r.results} == {"wiki/sources/s1.md", "wiki/sources/s2.md"}


def test_partial_hash_miss_is_not_authoritative(ctx, view):
    r = plan_search(ctx, "ab12cd34ef56" + "0" * 28, view=view, hybrid_fn=lambda q, n: [chunk("c9")])
    assert r.route.query_class == "hash" and r.status == "ok"


def test_full_hash_miss_is_not_found(ctx, view):
    r = plan_search(ctx, "a1" * 32, view=view, hybrid_fn=lambda q, n: [])
    assert r.status == "not_found"


def test_t2_sqlite_error_is_degraded(ctx, view):
    import sqlite3

    def boom(q, n):
        raise sqlite3.OperationalError("disk I/O error")
    r = plan_search(ctx, CLAIM, view=view, hybrid_fn=boom)
    assert r.status == "degraded" and r.results


def test_missing_index_is_degraded_not_ok(ctx, tmp_path):
    root = tmp_path / "noidx"
    (root / "wiki" / "claims").mkdir(parents=True)
    (root / "wiki" / "claims" / "claim-0a1b2c3d.md").write_text(_claim_page("asserted"), encoding="utf-8")
    r = plan_search(ctx, CLAIM, view=view_for_snapshot(root, "a"), hybrid_fn=lambda q, n: [])
    assert r.status == "degraded"


# ---- deferred-minor fixes (no ranking or routing change) -----------------------------------------

def test_missing_read_capability_refused(view):
    ctx = RequestContext("t", frozenset(), frozenset({"a"}))
    with pytest.raises(ScopeError) as e:
        plan_search(ctx, "plain words", view=view, hybrid_fn=lambda q, n: [])
    assert e.value.code == "MISSING_CAPABILITY"


def test_resolved_page_absent_from_index_is_degraded(ctx, tmp_path):
    root = _fresh_store(tmp_path, {"wiki/notes/n.md": "# N\n\nprose\n"})
    (root / "wiki/claims").mkdir(parents=True)
    (root / "wiki/claims/claim-0a1b2c3d.md").write_text(_claim_page("asserted"), encoding="utf-8")
    r = plan_search(ctx, CLAIM, view=view_for_snapshot(root, "a"), hybrid_fn=lambda q, n: [])
    assert r.status == "degraded" and "not in the index" in (r.reason or "")


# ---- Z3a.1 selective T1 (2026-12-13): a literal that is everywhere must not displace the ranker -----

def _common_literal_store(tmp_path, n_pages):
    pages = {f"wiki/notes/log-{i:02d}.md": f"# Log {i}\n\nThe run ended with BROKER_TIMEOUT_EXCEEDED again.\n"
             for i in range(n_pages)}
    pages["wiki/notes/answer.md"] = "# Answer\n\nWhy the broker times out under host load.\n"
    return view_for_snapshot(_fresh_store(tmp_path, pages), "a")


def test_non_selective_literal_does_not_displace_the_ranked_list(ctx, tmp_path):
    view = _common_literal_store(tmp_path, 12)          # 12 literal hits > limit // 2
    top = chunk("ans", "wiki/notes/answer.md", 0.8)
    r = plan_search(ctx, "BROKER_TIMEOUT_EXCEEDED", view=view, hybrid_fn=lambda q, n: [top])
    assert r.route.query_class in ("error_string", "code")
    assert r.results[0]["chunk_id"] == "ans" and r.results[0]["tier"] == "T2"
    assert [c["tier"] for c in r.results[1:]] == ["T1"] * (len(r.results) - 1)   # T1 still fills


def test_selective_literal_stays_above_the_ranked_list(ctx, tmp_path):
    view = _common_literal_store(tmp_path, 3)           # 3 hits <= limit // 2
    top = chunk("ans", "wiki/notes/answer.md", 0.8)
    r = plan_search(ctx, "BROKER_TIMEOUT_EXCEEDED", view=view, hybrid_fn=lambda q, n: [top])
    assert [c["tier"] for c in r.results] == ["T1", "T1", "T1", "T2"]


def test_t1_selectivity_is_recorded_in_the_plan_event(ctx, tmp_path):
    view = _common_literal_store(tmp_path, 12)
    r = plan_search(ctx, "BROKER_TIMEOUT_EXCEEDED", view=view, hybrid_fn=lambda q, n: [])
    assert plan_event(r, ctx)["t1_selective"] is False
