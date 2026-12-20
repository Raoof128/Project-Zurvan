"""Z3a §5.3: answer exact structured keys from a store view's page files.

One data source: the page files of a `StoreView` (the live store root, or a
measurement snapshot's frozen `wiki/`), so a measurement resolves against the
same bytes its frozen index was built from. Claim pages are generated from the
claim ledger, so their front matter is the ledger's rendering. Nothing here
writes.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from scripts.mcp_security import readable_target
from scripts.request_context import ScopeError, check_scope

ROOT_FILES = ("README.md", "AGENTS.md", "CLAUDE.md", "CHANGELOG.md")
MAX_AMBIGUOUS = 10
MIN_PREFIX = 12
_FRONT_MAX_LINES = 80


@dataclass(frozen=True)
class StoreView:
    root: Path
    index_path: Path
    project: str


@dataclass(frozen=True)
class Resolution:
    status: str          # hit | miss | ambiguous | n/a
    pages: tuple
    dropped: int = 0
    claim_status: str | None = None


def view_for_store(handle) -> StoreView:
    return StoreView(Path(handle.root), Path(handle.search_db), handle.project or "home")


def view_for_snapshot(path, project: str) -> StoreView:
    path = Path(path)
    return StoreView(path, path / "search.sqlite", project)


def _front(path: Path) -> dict:
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            if fh.readline().strip() != "---":
                return out
            for _ in range(_FRONT_MAX_LINES):
                line = fh.readline()
                if not line or line.strip() == "---":
                    break
                key, sep, value = line.partition(":")
                if sep and key and not key.startswith((" ", "\t", "-")):
                    out[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _dir_key(*dirs: Path) -> tuple:
    key = []
    for d in dirs:
        try:
            key.append((str(d), d.stat().st_mtime_ns))
            with os.scandir(d) as it:
                key.extend((e.path, e.stat().st_mtime_ns) for e in it if e.is_dir(follow_symlinks=False))
        except OSError:
            key.append((str(d), None))
    return tuple(sorted(key, key=lambda kv: kv[0]))


_CACHE: dict = {}


def _cached(view: StoreView, name: str, dirs: tuple, build):
    key = (str(view.root), name)
    stamp = _dir_key(*dirs)
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    value = build()
    _CACHE[key] = (stamp, value)
    return value


def page_list(view: StoreView) -> tuple:
    root = Path(view.root)

    def build():
        pages = []
        for top in ("wiki", "docs"):
            base = root / top
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames.sort()
                for name in filenames:
                    if name.endswith(".md"):
                        pages.append(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))
        pages.extend(f for f in ROOT_FILES if (root / f).is_file())
        return tuple(sorted(pages))

    return _cached(view, "pages", (root / "wiki", root / "docs"), build)


def allowed_page_list(view: StoreView, candidates=None, *, limit: int | None = None) -> tuple:
    """Filter stored names in rank order, before deciding uniqueness or applying a cap.

    Only the directory listing is cached. A deep symlink or file can change
    without invalidating its stamp, so recheck each candidate before use.
    """
    pages = page_list(view) if candidates is None else candidates
    kept = []
    for page in pages:
        if limit is not None and len(kept) >= limit:
            break
        target = readable_target(page, root=view.root)
        if target is not None and os.path.isfile(target):
            kept.append(page)
    return tuple(kept)


def _claim_map(view: StoreView) -> dict:
    base = Path(view.root) / "wiki" / "claims"

    def build():
        out = {}
        if not base.is_dir():
            return out
        for path in sorted(base.glob("*.md")):
            fm = _front(path)
            rel = f"wiki/claims/{path.name}"
            status = fm.get("status") or None
            for key in (fm.get("claim_id"), fm.get("legacy_id"), path.stem):
                if key and (key.startswith("clm_") or key.startswith("claim-")):
                    out.setdefault(key, (rel, status))
        return out

    return _cached(view, "claims", (base,), build)


def _hash_map(view: StoreView) -> dict:
    base = Path(view.root) / "wiki" / "sources"

    def build():
        out = {}
        if not base.is_dir():
            return out
        for path in sorted(base.glob("*.md")):
            h = _front(path).get("hash", "").lower()
            if h:
                out.setdefault(h, f"wiki/sources/{path.name}")
        return out

    return _cached(view, "hashes", (base,), build)


def _allowed(view: StoreView, pages) -> tuple:
    kept = tuple(p for p in pages if readable_target(p, root=view.root) is not None)
    return kept, len(pages) - len(kept)


def resolve(ctx, view: StoreView, r) -> Resolution:
    check_scope(ctx)
    if view.project not in ctx.allowed_projects:
        raise ScopeError("OUT_OF_SCOPE", "the store view is outside the request context")

    if r.query_class == "exact_identifier" and r.key_kind == "claim":
        cmap = _claim_map(view)
        found = [cmap[k] for k in r.keys if k in cmap]
        if not found:
            return Resolution("miss", ())
        pages, dropped = _allowed(view, tuple(dict.fromkeys(p for p, _ in found)))
        # Re-read the status from the page itself: the cached map is stamped by directory
        # mtimes, and an in-place rewrite (superseded, retracted) does not move them.
        statuses = [_front(Path(view.root) / p).get("status") or None for p in pages]
        from scripts.claim_visibility import NONCURRENT
        status = next((s for s in statuses if s in NONCURRENT), statuses[0] if statuses else None)
        return Resolution("hit" if pages else "miss", pages, dropped, status)

    if r.query_class == "exact_identifier" and r.key_kind == "decision":
        candidates = tuple(f"wiki/decisions/{k}.md" for k in r.keys
                           if (Path(view.root) / "wiki" / "decisions" / f"{k}.md").is_file())
        pages, dropped = _allowed(view, candidates)
        return Resolution("hit" if pages else "miss", pages, dropped)

    if r.query_class == "hash":
        hmap = _hash_map(view)
        matches = []
        for key in r.keys:
            if len(key) == 64 and key in hmap:
                matches.append(hmap[key])
            elif len(key) >= MIN_PREFIX:
                matches.extend(page for h, page in hmap.items() if h.startswith(key))
        matches = tuple(dict.fromkeys(matches))
        if not matches:
            return Resolution("miss", ())
        pages, dropped = _allowed(view, matches[:MAX_AMBIGUOUS])
        if not pages:
            return Resolution("miss", (), dropped)
        return Resolution("ambiguous" if len(matches) > 1 else "hit", pages, dropped)

    return Resolution("n/a", ())
