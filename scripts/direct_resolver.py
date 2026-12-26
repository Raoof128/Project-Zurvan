"""Z3a §5.3: answer exact structured keys from a store view's page files.

One data source: the page files of a `StoreView` (the live store root, or a
measurement snapshot's frozen `wiki/`), so a measurement resolves against the
same bytes its frozen index was built from. Claim pages are generated from the
claim ledger, so their front matter is the ledger's rendering. Nothing here
writes.
"""
from __future__ import annotations

import errno
import os
import stat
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


def decision_exists(view: StoreView, slug: str) -> bool:
    """A query can be longer than the filesystem's limit for one filename."""
    try:
        return (Path(view.root) / "wiki" / "decisions" / f"{slug}.md").is_file()
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG:
            raise
        return False


def _front(path: Path) -> dict:
    """Read bounded metadata from a regular page without following links."""
    out = {}
    try:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        # Callers only pass root/wiki/{claims,sources}/NAME.md. Open
        # components relative to the pinned root to reject a parent swap.
        fd = os.open(path.parents[2], flags | os.O_DIRECTORY)
        try:
            for part in path.parts[-3:-1]:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            with os.fdopen(os.open(path.name, flags, dir_fd=fd), "rb") as fh:
                if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                    return {}
                # A short complete header does not require decoding a 64 KiB body.
                # Only stop on a full delimiter line, retaining the exact 64 KiB
                # fallback for long, unterminated and unusual metadata.
                head = fh.read(4096)
                if len(head) == 4096 and b"\n---\n" not in head and b"\n---\r\n" not in head:
                    head += fh.read(65536 - len(head))
                lines = head.decode("utf-8", "replace").splitlines()
        finally:
            os.close(fd)
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    for line in lines[1:_FRONT_MAX_LINES + 1]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key and not key.startswith((" ", "\t", "-")):
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def _key_pages(base: Path):
    """Ignore redirected key directories, aliases and special files."""
    if base.parent.is_symlink() or base.is_symlink() or not base.is_dir():
        return
    for page in sorted(base.glob("*.md")):
        if not page.is_symlink() and page.is_file():
            yield page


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
        for path in _key_pages(base):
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
        for path in _key_pages(base):
            h = _front(path).get("hash", "").lower()
            if h:
                out.setdefault(h, f"wiki/sources/{path.name}")
        return out

    return _cached(view, "hashes", (base,), build)


def _allowed(view: StoreView, pages) -> tuple:
    kept = allowed_page_list(view, pages)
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
        current = {}
        for page in pages:
            name = Path(view.root) / page
            fm = _front(name)
            if any(k in (name.stem, fm.get("claim_id"), fm.get("legacy_id")) for k in r.keys):
                current[page] = fm.get("status") or None
        pages = tuple(current)
        statuses = list(current.values())
        from scripts.claim_visibility import NONCURRENT
        status = next((s for s in statuses if s in NONCURRENT), statuses[0] if statuses else None)
        return Resolution("hit" if pages else "miss", pages, dropped, status)

    if r.query_class == "exact_identifier" and r.key_kind == "decision":
        candidates = tuple(f"wiki/decisions/{k}.md" for k in r.keys if decision_exists(view, k))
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
        pages = tuple(
            page for page in pages
            if _front(Path(view.root) / page).get("hash", "").lower().startswith(r.keys)
        )
        if not pages:
            return Resolution("miss", (), dropped)
        return Resolution("ambiguous" if len(pages) > 1 else "hit", pages, dropped)

    return Resolution("n/a", ())
