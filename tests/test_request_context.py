"""Z3a §5.1: an immutable request context; stores open only through it."""
import dataclasses

import pytest

from scripts.request_context import (RequestContext, ScopeError, ScopeWidening,
                                     check_scope, open_store)


def _ctx(**kw):
    return RequestContext("t", frozenset({"READ"}), frozenset(kw.pop("projects", {"a"})), **kw)


def test_narrow_only_shrinks():
    ctx = _ctx(projects={"a", "b"})
    assert ctx.narrow(allowed_projects=frozenset({"a"})).allowed_projects == {"a"}
    with pytest.raises(ScopeWidening):
        ctx.narrow(allowed_projects=frozenset({"a", "c"}))


def test_narrow_refuses_widening_any_set():
    ctx = _ctx()
    with pytest.raises(ScopeWidening):
        ctx.narrow(capabilities=frozenset({"READ", "WRITE"}))
    with pytest.raises(ScopeWidening):
        ctx.narrow(allowed_vaults=frozenset({"default", "work"}))


def test_context_is_frozen():
    ctx = _ctx()
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.allowed_projects = frozenset({"b"})


def test_digest_is_stable_and_order_free():
    a, b = _ctx(projects={"a", "b"}), _ctx(projects={"b", "a"})
    assert a.digest() == b.digest() and len(a.digest()) == 64
    assert a.digest() != _ctx(projects={"a"}).digest()


def test_unsupported_vault_fails_closed():
    with pytest.raises(ScopeError) as e:
        check_scope(_ctx(allowed_vaults=frozenset({"work"})))
    assert e.value.code == "UNSUPPORTED_SCOPE"


def test_unsupported_privacy_class_fails_closed():
    with pytest.raises(ScopeError) as e:
        check_scope(_ctx(allowed_privacy_classes=frozenset({"public", "secret"})))
    assert e.value.code == "UNSUPPORTED_SCOPE"


def test_default_scope_is_supported():
    check_scope(_ctx())


def test_out_of_scope_store_never_resolved(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr("scripts.store_handle.resolve_store", lambda *a, **k: called.append(a))
    with pytest.raises(ScopeError) as e:
        open_store(_ctx(), "b", root=tmp_path)
    assert e.value.code == "OUT_OF_SCOPE" and called == []


def test_in_scope_store_resolves(tmp_path):
    h = open_store(_ctx(), "a", root=tmp_path)
    assert h.root == tmp_path and h.project == "a"
