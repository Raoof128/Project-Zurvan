"""Z3a §5.3: the direct resolver reads only a store view's page files."""
import os
import time

import pytest

from scripts.direct_resolver import StoreView, page_list, resolve, view_for_snapshot
from scripts.query_router import route
from scripts.request_context import RequestContext, ScopeError

FULL = "9d8119228fc361b63ce2c5bb0d0d166c2b70d5c457249928d32f2c43d960b7f7"
OTHER = "9d8119228fc3ffff" + "0" * 48


def _page(root, rel, front, body="body\n"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    head = "".join(f"{k}: {v}\n" for k, v in front.items())
    p.write_text(f"---\n{head}---\n\n{body}", encoding="utf-8")
    return p


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "store"
    _page(root, "wiki/claims/claim-0a1b2c3d.md",
          {"claim_id": '"clm_0123456789abcdef"', "legacy_id": '"claim-0a1b2c3d"', "status": '"superseded"'})
    _page(root, "wiki/claims/claim-1111aaaa.md",
          {"claim_id": '"clm_1111111111111111"', "status": '"asserted"'})
    _page(root, "wiki/decisions/some-decision-slug.md", {"title": "x"})
    _page(root, "wiki/sources/s1.md", {"title": "s1", "hash": FULL})
    _page(root, "wiki/sources/s2.md", {"title": "s2", "hash": OTHER})
    _page(root, "wiki/traces/t.md", {"title": "t"})
    _page(root, "docs/guide.md", {"title": "g"})
    (root / "README.md").write_text("# r\n", encoding="utf-8")
    return root


@pytest.fixture
def ctx():
    return RequestContext("t", frozenset({"READ"}), frozenset({"a"}))


@pytest.fixture
def view(store):
    return view_for_snapshot(store, "a")


def _r(q, root=None):
    exists = (lambda s: (root / "wiki/decisions" / f"{s}.md").is_file()) if root else (lambda s: False)
    return route(q, decision_exists=exists)


def test_claim_id_and_legacy_id_resolve(ctx, view):
    for key in ("clm_0123456789abcdef", "claim-0a1b2c3d"):
        res = resolve(ctx, view, _r(key))
        assert res.status == "hit" and res.pages == ("wiki/claims/claim-0a1b2c3d.md",)


def test_superseded_claim_reports_status(ctx, view):
    res = resolve(ctx, view, _r("clm_0123456789abcdef"))
    assert res.claim_status == "superseded"


def test_current_claim_reports_its_status(ctx, view):
    assert resolve(ctx, view, _r("clm_1111111111111111")).claim_status == "asserted"


def test_unknown_claim_is_miss(ctx, view):
    res = resolve(ctx, view, _r("clm_ffffffffffffffff"))
    assert res.status == "miss" and res.pages == ()


def test_decision_slug_resolves(ctx, view, store):
    res = resolve(ctx, view, _r("some-decision-slug", store))
    assert res.status == "hit" and res.pages == ("wiki/decisions/some-decision-slug.md",)


def test_full_hash_resolves(ctx, view):
    res = resolve(ctx, view, _r(FULL))
    assert res.status == "hit" and res.pages == ("wiki/sources/s1.md",)


def test_unique_prefix_resolves(ctx, view):
    assert resolve(ctx, view, _r(FULL[:20])).pages == ("wiki/sources/s1.md",)


def test_prefix_ambiguous(ctx, view):
    res = resolve(ctx, view, _r("9d8119228fc3"))
    assert res.status == "ambiguous"
    assert set(res.pages) == {"wiki/sources/s1.md", "wiki/sources/s2.md"}


def test_unknown_hash_is_miss(ctx, view):
    assert resolve(ctx, view, _r("ab12cd34ef56")).status == "miss"


def test_disallowed_path_dropped(ctx, view, monkeypatch):
    from scripts import direct_resolver
    monkeypatch.setattr(direct_resolver, "_claim_map",
                        lambda v: {"clm_0123456789abcdef": ("wiki/traces/t.md", "asserted")})
    res = resolve(ctx, view, _r("clm_0123456789abcdef"))
    assert res.pages == () and res.dropped == 1 and res.status == "miss"


def test_unsupported_scope_refused(view):
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"a"}), allowed_vaults=frozenset({"work"}))
    with pytest.raises(ScopeError) as e:
        resolve(ctx, view, _r("clm_0123456789abcdef"))
    assert e.value.code == "UNSUPPORTED_SCOPE"


def test_out_of_scope_view_refused(store):
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"b"}))
    with pytest.raises(ScopeError) as e:
        resolve(ctx, view_for_snapshot(store, "a"), _r("clm_0123456789abcdef"))
    assert e.value.code == "OUT_OF_SCOPE"


def test_non_key_route_is_na(ctx, view):
    res = resolve(ctx, view, _r("how are claims superseded"))
    assert res.status == "n/a" and res.pages == ()


def test_page_list_contents(view):
    pages = page_list(view)
    assert "wiki/decisions/some-decision-slug.md" in pages and "docs/guide.md" in pages
    assert "README.md" in pages and list(pages) == sorted(pages)


def test_page_list_sees_new_file(view, store):
    page_list(view)
    later = time.time() + 5
    _page(store, "wiki/decisions/new-one.md", {"title": "n"})
    os.utime(store / "wiki/decisions", (later, later))
    os.utime(store / "wiki", (later, later))
    assert "wiki/decisions/new-one.md" in page_list(view)


def test_view_paths(store):
    v = view_for_snapshot(store, "a")
    assert isinstance(v, StoreView) and v.index_path == store / "search.sqlite" and v.project == "a"


def test_any_noncurrent_key_status_is_reported(ctx, view):
    res = resolve(ctx, view, _r("clm_1111111111111111 and clm_0123456789abcdef"))
    assert res.status == "hit" and res.claim_status == "superseded" and len(res.pages) == 2


def test_cached_keys_are_rechecked_after_in_place_edits(store, ctx, view):
    claim = "clm_0123456789abcdef"
    for query, key, path in (
        (claim, claim, "wiki/claims/claim-0a1b2c3d.md"),
        (FULL[:20], FULL, "wiki/sources/s1.md"),
    ):
        route_info = _r(query)
        assert resolve(ctx, view, route_info).status == "hit"
        page = store / path
        page.write_text(page.read_text().replace(key, "removed"), encoding="utf-8")
        assert resolve(ctx, view, route_info).status == "miss"


def test_resolver_excludes_symlink_and_fifo_before_read(store, ctx, view, monkeypatch):
    from scripts import direct_resolver

    base = store / "wiki" / "sources"
    (base / "aa-alias.md").symlink_to(base / "s1.md")
    os.mkfifo(base / "aa-fifo.md")
    original = direct_resolver._front

    def guarded_read(path):
        assert not path.name.startswith("aa-")
        return original(path)

    monkeypatch.setattr(direct_resolver, "_front", guarded_read)
    assert resolve(ctx, view, _r(FULL)).pages == ("wiki/sources/s1.md",)


def test_swapped_metadata_directory_is_not_followed(store):
    from scripts.direct_resolver import _front

    page = store / "wiki/sources/s1.md"
    assert _front(page)["hash"] == FULL
    previous = store / "moved"
    page.parent.rename(previous)
    page.parent.symlink_to(previous, target_is_directory=True)
    assert _front(page) == {}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("length", [128, 4093, 4096, 5000, 65536])
def test_front_matter_fast_path_preserves_delimiter_and_cap(tmp_path, newline, length):
    from scripts.direct_resolver import _front

    page = tmp_path / "wiki/sources/test.md"
    page.parent.mkdir(parents=True)
    prefix = f"---{newline}name: "
    text = prefix + "a" * (length - len(prefix)) + newline
    text += f"hash: {FULL}{newline}---{newline}hash: body{newline}" + "x" * 70000
    page.write_bytes(text.encode())
    fields = _front(page)
    assert fields.get("hash") == (None if length == 65536 else FULL)
    assert len(fields["name"]) == length - len(prefix)
