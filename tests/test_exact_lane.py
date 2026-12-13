"""Z3a §5.4 T1: phrase candidates, literal verification, page-list paths."""
import os

import pytest

from scripts.direct_resolver import view_for_snapshot
from scripts.exact_lane import page_chunks, path_hits, phrase_literal_hits
from scripts.rebuild_search_index import rebuild_search_index

PAGES = {
    "wiki/notes/code.md": "# Code\n\nCall search_hybrid( with a limit to rank chunks.\n",
    "wiki/notes/prose.md": "# Prose\n\nWe search hybrid ways of thinking about memory.\n",
    "wiki/notes/flag.md": "# Flag\n\nPass --require wiki,search to the capture.\n",
    "wiki/notes/require.md": "# Require\n\nThe capture may require a coherent store.\n",
    "wiki/notes/err.md": "# Err\n\nThe broker answered SUITE_RENEWAL_REQUIRED and charged nothing.\n",
    "wiki/decisions/x.md": "# X\n\nA decision about paths.\n",
    "wiki/decisions/x-longer-name.md": "# XL\n\nAnother decision.\n",
    "docs/guide/x.md": "# Guide\n\nGuide page.\n",
    "wiki/notes/multi.md": "# Multi\n\n" + "\n\n".join(f"## Part {i}\n\nSection {i} text about search_hybrid." for i in range(6)) + "\n",
}


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    root = tmp_path_factory.mktemp("exact") / "store"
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
    return root


@pytest.fixture(scope="module")
def idx(store):
    return str(store / "search.sqlite")


@pytest.fixture(scope="module")
def view(store):
    return view_for_snapshot(store, "a")


def _blob(h):
    return (h["text"] or "").lower() + " " + (h["heading"] or "").lower()


def test_literal_verification_filters_phrase_noise(idx):
    hits = phrase_literal_hits(idx, "search_hybrid")
    paths = {h["source_path"] for h in hits}
    assert "wiki/notes/code.md" in paths and "wiki/notes/prose.md" not in paths
    assert all("search_hybrid" in _blob(h) for h in hits)


def test_flag_literal_needs_punctuation(idx):
    hits = phrase_literal_hits(idx, "--require")
    assert {h["source_path"] for h in hits} == {"wiki/notes/flag.md"}


def test_error_code_literal(idx):
    assert {h["source_path"] for h in phrase_literal_hits(idx, "SUITE_RENEWAL_REQUIRED")} == {"wiki/notes/err.md"}


def test_case_insensitive(idx):
    assert phrase_literal_hits(idx, "suite_renewal_required")


def test_short_or_symbol_only_literal_skips(idx):
    assert phrase_literal_hits(idx, "ab") == [] and phrase_literal_hits(idx, "::") == []
    assert phrase_literal_hits(idx, "  ") == [] and phrase_literal_hits(idx, None) == []


@pytest.mark.parametrize("lit", ['say "hi"', "clm_*", "NEAR(a b)", "AND", '"""', "a OR b", "^x", "-x-"])
def test_hostile_literals_do_not_raise(idx, lit):
    phrase_literal_hits(idx, lit)


def test_cap_respected(idx):
    assert len(phrase_literal_hits(idx, "search_hybrid", cap=1)) == 1


def test_hit_shape(idx):
    h = phrase_literal_hits(idx, "SUITE_RENEWAL_REQUIRED")[0]
    assert {"chunk_id", "source_path", "heading", "text"} <= set(h)


def test_path_exact_and_tail(view):
    assert path_hits(view, "wiki/decisions/x.md")[0] == ("wiki/decisions/x.md",)
    t0, _ = path_hits(view, "decisions/x.md")
    assert t0 == ("wiki/decisions/x.md",)


def test_path_ambiguous_tail_is_t1(view):
    t0, t1 = path_hits(view, "x.md")
    assert t0 == () and set(t1) >= {"wiki/decisions/x.md", "docs/guide/x.md"}


def test_path_basename_is_t1_shortest_first(view):
    t0, t1 = path_hits(view, "x-longer")
    assert t0 == () and t1[0] == "wiki/decisions/x-longer-name.md"
    _, t1 = path_hits(view, "decisions/x")
    assert list(t1) == sorted(t1, key=lambda p: (len(p), p)) and len(t1) <= 10


def test_path_no_match(view):
    assert path_hits(view, "nowhere/at/all.md") == ((), ())


def test_page_chunks_in_rowid_order(idx):
    chunks = page_chunks(idx, "wiki/notes/multi.md", limit=50)
    assert len(chunks) >= 2 and all(c["source_path"] == "wiki/notes/multi.md" for c in chunks)
    assert page_chunks(idx, "wiki/notes/multi.md", limit=1) == chunks[:1]
    assert page_chunks(idx, "wiki/none.md", limit=5) == []


def test_page_rows_map_is_built_once_per_index(idx, monkeypatch):
    from scripts import exact_lane
    exact_lane._PAGE_ROWS.clear()
    calls = []
    real = exact_lane._scan_page_rows
    monkeypatch.setattr(exact_lane, "_scan_page_rows", lambda p: calls.append(p) or real(p))
    first = page_chunks(idx, "wiki/notes/multi.md", limit=50)
    assert page_chunks(idx, "wiki/notes/code.md", limit=5)
    assert page_chunks(idx, "wiki/notes/multi.md", limit=50) == first
    assert len(calls) == 1
