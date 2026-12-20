"""Compare the optional path index with the legacy planner on isolated stores."""

from contextlib import closing
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import eval_planner, exact_lane, query_planner
from scripts.direct_resolver import StoreView
from scripts.rebuild_search_index import rebuild_search_index
from scripts.request_context import RequestContext, ScopeError

DEEP = "docs/" + "section/" * 12 + "راهنما.md"
CLAIM = "clm_0123456789abcdef"
HASH = "9d8119228fc3" + "a" * 52
MULTI = "wiki/notes/shared.md"
PAGES = {
    MULTI: "# Topic\n\n" + "\n\n".join(f"## Step {n}\n\nread_config step {n}" for n in range(12)),
    "docs/guide/shared.md": "# Errors\n\nConfigError from read_config",
    DEEP: "# Guide\n\nA nested guide",
    "wiki/notes/a'_%?.md": "# Bind\n\nCompare literal wildcards",
    "wiki/claims/item.md": f"---\nclaim_id: {CLAIM}\nstatus: asserted\n---\n# Decision\n\nClaim text",
    "wiki/sources/first.md": f"---\nhash: {HASH}\n---\n# Source\n\nFirst source",
    "wiki/traces/private.md": "# Private\n\nExcluded",
}
CTX = RequestContext("test", frozenset({"READ"}), frozenset({"example"}))


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    for name, body in PAGES.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    views = []
    for flag, name in [(False, "base.sqlite"), (True, "indexed.sqlite")]:
        db = tmp_path / "data" / name
        rebuild_search_index(str(db), root=tmp_path, path_index=flag)
        views.append(StoreView(tmp_path, db, "example"))
    return views


def test_selective_plan_and_no_generation_scan(pair, monkeypatch):
    base, indexed = pair
    with closing(exact_lane._connect(indexed.index_path)) as db:
        details = [
            r[-1] for r in db.execute("EXPLAIN QUERY PLAN " + exact_lane.PAGE_SQL, (MULTI, 3))
        ]
        assert any("SEARCH chunks USING INDEX chunks_by_source_path" in d for d in details)
        assert not any("SCAN" in d or "TEMP B-TREE" in d for d in details)
    pages = [MULTI, DEEP, "wiki/notes/a'_%?.md", "missing.md", "' OR 1=1 --", MULTI.upper()]
    expected = {p: exact_lane.page_chunks(base.index_path, p, 50) for p in pages}
    assert len(expected[MULTI]) >= 10 and expected[DEEP] and expected[pages[2]]
    monkeypatch.setattr(exact_lane, "_page_rows", lambda *_: pytest.fail("legacy map consulted"))
    eval_planner._prewarm(indexed)
    for p, hits in expected.items():
        for limit in (-1, 0, 1, 3, 50):
            assert exact_lane.page_chunks(indexed.index_path, p, limit) == hits[: max(limit, 0)]


@pytest.mark.parametrize(
    "query,kind",
    [
        (MULTI, "path"),
        (DEEP, "path"),
        ("./" + DEEP, "path"),
        ("guide/shared.md", "path"),
        ("shared.md", "path"),
        ("missing.md", "path"),
        ("read_config", "code"),
        ("ConfigError", "error_string"),
        (HASH[:12], "hash"),
        (CLAIM, "exact_identifier"),
    ],
)
def test_planner_matches_all_rows_scores_and_ties(pair, query, kind):
    def run(view):
        return query_planner.plan_search(CTX, query, view=view, limit=5, hide_root=view.root)

    a, b = map(run, pair)
    assert a.route.query_class == kind
    assert a.status == b.status == "ok"
    assert (a.route, a.resolution, a.t1_selective, a.results) == (
        b.route,
        b.resolution,
        b.t1_selective,
        b.results,
    )
    if query == "shared.md":
        assert [r["source_path"] for r in b.results[:2]] == ["docs/guide/shared.md", MULTI]
        assert [r["tier"] for r in b.results[:2]] == ["T1", "T1"]
    if query in (MULTI, DEEP, "./" + DEEP, CLAIM, HASH[:12]):
        assert b.results[0]["tier"] == "T0"


def test_scope_and_page_permissions_precede_lookup(pair, monkeypatch):
    _, view = pair

    def forbidden(*args):
        pytest.fail("must not hydrate blocked paths")

    monkeypatch.setattr(query_planner, "page_chunks", forbidden)
    wrong = StoreView(view.root, view.index_path, "other")
    with pytest.raises(ScopeError):
        query_planner.plan_search(CTX, MULTI, view=wrong)

    def search(q):
        return query_planner.plan_search(CTX, q, view=view, hybrid_fn=lambda *_: [])

    assert not search("wiki/traces/private.md").results
    # A deeply nested change need not invalidate the directory-list cache.
    assert exact_lane.path_hits(view, DEEP)[0] == (DEEP,)
    page = view.root / DEEP
    page.unlink()
    page.symlink_to(view.root / "wiki/traces/private.md")
    assert not search(DEEP).results
    assert not search("راهنما.md").results


@pytest.mark.parametrize("start", [0, 1])
def test_lookup_pins_the_open_generation(pair, monkeypatch, start):
    current, replacement = pair[start], pair[1 - start]
    page = current.root / MULTI
    old = exact_lane.page_chunks(current.index_path, MULTI, 2)
    page.write_text("# Replacement\n\nnew generation", encoding="utf-8")
    rebuild_search_index(
        str(replacement.index_path), root=replacement.root, path_index=not bool(start)
    )
    exact_lane._PAGE_ROWS.clear()
    original = exact_lane._connect

    def switch(path):
        db = original(path)
        if replacement.index_path.exists():
            os.replace(replacement.index_path, current.index_path)
        return db

    with monkeypatch.context() as patch:
        patch.setattr(exact_lane, "_connect", switch)
        assert exact_lane.page_chunks(current.index_path, MULTI, 2) == old
    assert "new generation" in exact_lane.page_chunks(current.index_path, MULTI, 2)[0]["text"]


def test_cli_combines_cache_and_path_index(tmp_path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki/example.md").write_text("# Test\n\nExample", encoding="utf-8")
    db = tmp_path / "data/search.sqlite"
    subprocess.run(
        [sys.executable, "-m", "scripts.cli", "index", "search", "--path-index", "--prepare-cache"],
        cwd=tmp_path,
        env=dict(
            os.environ,
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
            ZURVAN_ROOT=str(tmp_path),
            ZURVAN_SEARCH_DB=str(db),
            ZURVAN_CONFIG_DIR=str(tmp_path / "config"),
            ZURVAN_EMBED_PROVIDER="mock",
            ZURVAN_EMBED_MODEL="mock_model",
        ),
        timeout=30,
        check=True,
    )
    assert list((db.parent / "cache").glob("*.zvec"))
    with closing(exact_lane._connect(db)) as con:
        assert con.execute("PRAGMA index_info(chunks_by_source_path)").fetchall() == [
            (0, 1, "source_path")
        ]
        assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_unauthorized_tails_do_not_count_towards_the_cap(tmp_path):
    for n in range(12):
        for parent in ("wiki/traces", "docs/longer-directory"):
            page = tmp_path / parent / str(n) / "shared.md"
            page.parent.mkdir(parents=True)
            page.write_text("contents")
    view = StoreView(tmp_path, tmp_path / "unused.sqlite", "example")
    assert exact_lane.path_hits(view, "shared.md") == (
        (),
        tuple(f"docs/longer-directory/{n}/shared.md" for n in range(10)),
    )
    assert exact_lane.path_hits(view, "./") == ((), ())


def test_path_index_creation_failure_cannot_publish(pair, monkeypatch):
    import sqlite3
    from scripts import rebuild_search_index as builder

    base, _ = pair
    previous = base.index_path.stat().st_ino
    connect = sqlite3.connect

    def refuse_index(path, *args, **kwargs):
        con = connect(path, *args, **kwargs)
        if ".building-" in str(path):

            def authorize(action, name, *_):
                if action == sqlite3.SQLITE_CREATE_INDEX and name == "chunks_by_source_path":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            con.set_authorizer(authorize)
        return con

    monkeypatch.setattr(builder.sqlite3, "connect", refuse_index)
    with pytest.raises(sqlite3.DatabaseError, match="authorized"):
        rebuild_search_index(
            str(base.index_path), root=base.root, path_index=True, prepare_cache=True
        )
    assert base.index_path.stat().st_ino == previous
    assert not list(base.index_path.parent.glob("*.building-*"))
    assert not list((base.index_path.parent / "cache").iterdir())
