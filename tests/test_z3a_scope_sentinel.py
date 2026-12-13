"""Z3a gate G4: a store outside the request context is never opened, and its
sentinel never reaches a candidate pool, a result or a plan event."""
import builtins
import json
import os
import sqlite3

import pytest

from scripts.direct_resolver import view_for_snapshot
from scripts.query_planner import plan_event, plan_search
from scripts.rebuild_search_index import rebuild_search_index
from scripts.request_context import RequestContext, ScopeError

SENTINEL = "zsentinelb9q7"
B_CLAIM = "clm_00000000000000bb"


def _build(root, pages):
    for rel, text in pages.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    rebuild_search_index(str(root / "search.sqlite"), root=root)


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    base = tmp_path_factory.mktemp("sentinel")
    saved = {k: os.environ.get(k) for k in ("ZURVAN_EMBED_PROVIDER", "ZURVAN_EMBED_MODEL")}
    os.environ["ZURVAN_EMBED_PROVIDER"], os.environ["ZURVAN_EMBED_MODEL"] = "mock", "mock_model"
    try:
        _build(base / "A", {"wiki/notes/a.md": "# A\n\nOrdinary notes about ranking and memory.\n"})
        _build(base / "B", {
            "wiki/notes/b.md": f"# B\n\nThe private marker {SENTINEL} lives only here.\n",
            "wiki/claims/claim-000000bb.md": (f'---\nclaim_id: "{B_CLAIM}"\nstatus: "asserted"\n---\n\n'
                                              f"# Claim\n{SENTINEL} is private.\n"),
        })
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    return base


@pytest.fixture
def ctx():
    return RequestContext("t", frozenset({"READ"}), frozenset({"A"}))


@pytest.fixture
def opened(monkeypatch):
    paths = []
    real_connect, real_open, real_scandir, real_walk = sqlite3.connect, builtins.open, os.scandir, os.walk

    def rec(p):
        paths.append(str(p))

    monkeypatch.setattr(sqlite3, "connect", lambda p, *a, **k: (rec(p), real_connect(p, *a, **k))[1])
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: (rec(p), real_open(p, *a, **k))[1])
    monkeypatch.setattr(os, "scandir", lambda p=".": (rec(p), real_scandir(p))[1])
    monkeypatch.setattr(os, "walk", lambda p, *a, **k: (rec(p), real_walk(p, *a, **k))[1])
    return paths


@pytest.mark.parametrize("query", [SENTINEL, B_CLAIM, "wiki/notes/b.md", "ordinary prose question"])
def test_out_of_scope_store_is_never_opened(stores, ctx, opened, query):
    with pytest.raises(ScopeError) as e:
        plan_search(ctx, query, view=view_for_snapshot(stores / "B", "B"))
    assert e.value.code == "OUT_OF_SCOPE"
    assert not any(str(stores / "B") in p for p in opened)


def test_in_scope_results_and_event_carry_no_sentinel(stores, ctx, monkeypatch):
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    view_a = view_for_snapshot(stores / "A", "A")
    r = plan_search(ctx, f"{B_CLAIM} {SENTINEL}", view=view_a)
    blob = json.dumps({"r": r.results, "e": plan_event(r, ctx)}, default=str)
    assert SENTINEL not in blob and B_CLAIM not in blob
    assert r.status == "not_found"
    assert all(c["source_path"].startswith("wiki/notes/a") for c in r.results)
