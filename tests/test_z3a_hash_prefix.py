"""Z3a-H (spec §5.7.3): the hash prefix lane, an FTS5 prefix query on the EXISTING word index.

A partial hash never matches as a phrase (the full hash is one token), but it begins that token, so
`"<key>"*` finds it. No table, column or file is added; the lane runs only for routed `hash` queries
and only when asked (`hash_prefix=True`).
"""
import hashlib
import os

import pytest

from scripts.direct_resolver import view_for_snapshot
from scripts.exact_lane import hash_prefix_hits, phrase_literal_hits
from scripts.query_planner import plan_search
from scripts.rebuild_search_index import rebuild_search_index
from scripts.request_context import RequestContext

FULL = "844ca49c08ce142c48cfaa7bec0e5b669d4a826eedcc76d43ac44e3c1dfce028"
GIT = "4c57ca1e0b9d2f7a6c3e5d8b1a0f9e7d6c5b4a39"
PREFIX = FULL[:16]
PAGES = {
    "wiki/notes/digest.md": f"# Digest\n\nThe signed manifest hashes to {FULL} on disk.\n",
    "wiki/notes/commit.md": f"# Commit\n\nThe fix landed as {GIT} on main.\n",
    "wiki/notes/other.md": "# Other\n\nNothing exact here, only prose about ranking.\n",
    "wiki/notes/code.md": "# Code\n\nCall search_hybrid( with a limit to rank chunks.\n",
    "wiki/notes/infix.md": f"# Infix\n\nThe id x{FULL[:20]}y is not a prefix match.\n",
}


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    root = tmp_path_factory.mktemp("hashprefix") / "store"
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


@pytest.fixture
def ctx():
    return RequestContext("t", frozenset({"READ"}), frozenset({"a"}))


def _paths(hits):
    return [h["source_path"] for h in hits]


def test_phrase_lane_misses_a_partial_hash(idx):
    # The failure §5.7.3 names: the full hash is one token, so the phrase query finds nothing.
    assert phrase_literal_hits(idx, PREFIX) == []


def test_prefix_lane_finds_a_partial_sha256(idx):
    assert _paths(hash_prefix_hits(idx, PREFIX)) == ["wiki/notes/digest.md"]


def test_prefix_lane_finds_a_partial_git_hash(idx):
    assert _paths(hash_prefix_hits(idx, GIT[:12])) == ["wiki/notes/commit.md"]


def test_prefix_lane_finds_the_full_hash_too(idx):
    assert _paths(hash_prefix_hits(idx, FULL)) == ["wiki/notes/digest.md"]


def test_prefix_lane_is_case_insensitive(idx):
    assert _paths(hash_prefix_hits(idx, PREFIX.upper())) == ["wiki/notes/digest.md"]


def test_prefix_lane_never_matches_inside_a_token(idx):
    # A key that sits inside a longer token is not a prefix of it: the lane does not claim substrings.
    assert hash_prefix_hits(idx, FULL[1:17]) == []


def test_every_hit_contains_the_key(idx):
    for h in hash_prefix_hits(idx, FULL[:12]):
        assert FULL[:12] in ((h["text"] or "") + " " + (h["heading"] or "")).lower()


@pytest.mark.parametrize("key", ["", "abc", "0123456789a", "z" * 16, PREFIX + "*", 'ab"cd' * 4,
                                 "0123456789abcdef OR x", "1" * 65, None, 12345678901234])
def test_a_key_that_is_not_12_to_64_hex_never_reaches_fts(idx, key):
    assert hash_prefix_hits(idx, key) == []


def test_cap_is_respected(tmp_path):
    root = tmp_path / "store"
    for i in range(8):
        p = root / f"wiki/notes/h{i}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        tail = hashlib.sha256(str(i).encode()).hexdigest()[:40]
        p.write_text(f"# H{i}\n\nDigest abcdef012345{tail} recorded.\n", encoding="utf-8")
    saved = {k: os.environ.get(k) for k in ("ZURVAN_EMBED_PROVIDER", "ZURVAN_EMBED_MODEL")}
    os.environ["ZURVAN_EMBED_PROVIDER"], os.environ["ZURVAN_EMBED_MODEL"] = "mock", "mock_model"
    try:
        rebuild_search_index(str(root / "search.sqlite"), root=root)
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    assert len(hash_prefix_hits(str(root / "search.sqlite"), "abcdef012345")) == 8
    assert len(hash_prefix_hits(str(root / "search.sqlite"), "abcdef012345", cap=3)) == 3


def test_missing_index_is_lane_unavailable(tmp_path):
    from scripts.exact_lane import LaneUnavailable
    with pytest.raises(LaneUnavailable):
        hash_prefix_hits(str(tmp_path / "nope.sqlite"), PREFIX)


# ---- planner -------------------------------------------------------------------------------------

def _no_hybrid(q, n):
    return []


def test_planner_on_by_default_after_adoption(ctx, view):
    # §5.7.4: the lane passed every §5.7.3 gate on DEV, so the opt-in planner uses it by default.
    pr = plan_search(ctx, f"which manifest hashes to {PREFIX}", view=view, hybrid_fn=_no_hybrid)
    assert pr.route.query_class == "hash"
    assert pr.results and pr.results[0]["source_path"] == "wiki/notes/digest.md"


def test_planner_hash_prefix_false_turns_the_lane_off(ctx, view):
    pr = plan_search(ctx, f"which manifest hashes to {PREFIX}", view=view, hybrid_fn=_no_hybrid,
                     hash_prefix=False)
    assert "wiki/notes/digest.md" not in _paths(pr.results)


def test_planner_hash_prefix_puts_the_hit_in_t1(ctx, view):
    pr = plan_search(ctx, f"which manifest hashes to {PREFIX}", view=view, hybrid_fn=_no_hybrid,
                     hash_prefix=True)
    assert pr.results and pr.results[0]["source_path"] == "wiki/notes/digest.md"
    assert pr.results[0]["tier"] == "T1"
    assert pr.status == "ok"


def test_planner_uses_every_hash_key(ctx, view):
    pr = plan_search(ctx, f"compare {PREFIX} with {GIT[:12]}", view=view, hybrid_fn=_no_hybrid,
                     hash_prefix=True)
    assert set(_paths(pr.results)) >= {"wiki/notes/digest.md", "wiki/notes/commit.md"}


def test_planner_does_not_duplicate_a_phrase_hit(ctx, view):
    pr = plan_search(ctx, f"the full digest {FULL}", view=view, hybrid_fn=_no_hybrid, hash_prefix=True)
    ids = [c["chunk_id"] for c in pr.results]
    assert len(ids) == len(set(ids))


def test_planner_ignores_the_flag_for_other_classes(ctx, view, monkeypatch):
    import scripts.query_planner as qp
    calls = []
    monkeypatch.setattr(qp, "hash_prefix_hits", lambda *a, **k: calls.append(a) or [])
    plan_search(ctx, "search_hybrid(", view=view, hybrid_fn=_no_hybrid, hash_prefix=True)
    assert calls == []


def test_a_key_ending_like_an_english_suffix_still_matches(tmp_path):
    # The word index is `porter unicode61`: a query term ending in "ed" or "e" is stemmed. Stemming only
    # shortens the prefix, so the match widens and literal verification keeps the right chunk.
    root = tmp_path / "store"
    for name, h in (("bed", "0123456789abed" + "9" * 26), ("bee", "0123456789abee" + "8" * 26),
                    ("near", "0123456789ab" + "7" * 28)):
        p = root / f"wiki/notes/{name}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {name}\n\nCommit {h} landed.\n", encoding="utf-8")
    saved = {k: os.environ.get(k) for k in ("ZURVAN_EMBED_PROVIDER", "ZURVAN_EMBED_MODEL")}
    os.environ["ZURVAN_EMBED_PROVIDER"], os.environ["ZURVAN_EMBED_MODEL"] = "mock", "mock_model"
    try:
        rebuild_search_index(str(root / "search.sqlite"), root=root)
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    db = str(root / "search.sqlite")
    assert _paths(hash_prefix_hits(db, "0123456789abed")) == ["wiki/notes/bed.md"]
    assert _paths(hash_prefix_hits(db, "0123456789abee")) == ["wiki/notes/bee.md"]
