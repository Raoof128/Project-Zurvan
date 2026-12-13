"""Z3a §5.1: the immutable request context every retrieval lane receives.

The planner may NARROW a context, never widen it. Enforcement in Z3a is at
store granularity (one index covers one store): a store is opened only through
`open_store`, which refuses a project outside the context before any file is
touched. Vaults and privacy classes other than the defaults are refused
(`UNSUPPORTED_SCOPE`): the registry carries no such metadata yet, so the only
honest answer is to fail closed.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from scripts import store_handle

DEFAULT_VAULTS = frozenset({"default"})
DEFAULT_PRIVACY = frozenset({"private"})
_SET_FIELDS = ("capabilities", "allowed_projects", "allowed_vaults", "allowed_privacy_classes")


class ScopeError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class ScopeWidening(ScopeError):
    def __init__(self, detail: str = ""):
        super().__init__("SCOPE_WIDENING", detail)


@dataclass(frozen=True)
class RequestContext:
    caller: str
    capabilities: frozenset
    allowed_projects: frozenset
    allowed_vaults: frozenset = field(default=DEFAULT_VAULTS)
    allowed_privacy_classes: frozenset = field(default=DEFAULT_PRIVACY)
    temporal_scope: object = None
    provenance_scope: object = None

    def narrow(self, **fields) -> "RequestContext":
        for name, value in fields.items():
            if name in _SET_FIELDS:
                value = frozenset(value)
                if not value <= getattr(self, name):
                    raise ScopeWidening(f"{name} may only shrink")
                fields[name] = value
            elif name in ("temporal_scope", "provenance_scope"):
                if getattr(self, name) is not None and value != getattr(self, name):
                    raise ScopeWidening(f"{name} is already set")
            else:
                raise ScopeWidening(f"{name} cannot be narrowed")
        return dataclasses.replace(self, **fields)

    def digest(self) -> str:
        doc = {name: sorted(getattr(self, name)) for name in _SET_FIELDS}
        doc.update(caller=self.caller, temporal_scope=self.temporal_scope,
                   provenance_scope=self.provenance_scope)
        blob = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def check_scope(ctx: RequestContext) -> None:
    if "READ" not in ctx.capabilities:
        raise ScopeError("MISSING_CAPABILITY", "retrieval needs READ")
    if ctx.allowed_vaults != DEFAULT_VAULTS or not ctx.allowed_privacy_classes <= DEFAULT_PRIVACY:
        raise ScopeError("UNSUPPORTED_SCOPE",
                         "only the default vault and the private class exist until the registry carries them")


def home_project(root=None) -> str:
    """The registry slug whose path is this store's root, else 'home'."""
    from scripts.config import PROJECT_ROOT
    from scripts.project_registry import load_registry
    base = Path(root if root is not None else PROJECT_ROOT).resolve()
    try:
        projects = load_registry().get("projects", {})
    except ValueError:
        projects = {}
    for slug, entry in sorted(projects.items()):
        path = entry.get("path") if isinstance(entry, dict) else None
        if path and Path(path).expanduser().resolve() == base:
            return slug
    return "home"


def for_home(caller: str, root=None) -> RequestContext:
    return RequestContext(caller, frozenset({"READ"}), frozenset({home_project(root)}))


def open_store(ctx: RequestContext, project: str, root=None):
    check_scope(ctx)
    if project not in ctx.allowed_projects:
        raise ScopeError("OUT_OF_SCOPE", "project is outside the request context")
    return store_handle.resolve_store(root, project)
