"""Z3a §5.4 T1: the exact lane on the EXISTING index.

The word index (`porter unicode61`) drops punctuation, so a phrase query for
`--require` matches every "require" (30,577 chunks on the live store, gauntlet
13 Dec 2026). Phrase hits are therefore only CANDIDATES; a chunk is kept only
when its raw text or heading contains the literal itself, case-insensitively,
punctuation included. Paths resolve against the store view's page list, never
by a `LIKE` scan of `chunks` (10 s on the live store).
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
from urllib.parse import quote

from scripts.direct_resolver import allowed_page_list

MIN_LITERAL = 3
T1_PATH_CAP = 10


class LaneUnavailable(RuntimeError):
    """The index a lane needs is missing or unreadable: the planner reports `degraded`."""


def _connect(index_path):
    if not os.path.isfile(index_path):
        raise LaneUnavailable("index file is missing")
    return sqlite3.connect(f"file:{quote(str(index_path))}?mode=ro", uri=True)


def _usable(literal) -> bool:
    if not isinstance(literal, str):
        return False
    s = literal.strip()
    return len(s) >= MIN_LITERAL and any(c.isalnum() for c in s)


def phrase_literal_hits(index_path, literal, cap: int = 50, candidates: int = 200) -> list:
    if not _usable(literal):
        return []
    lit = literal.strip()
    return _verified_hits(index_path, '"' + lit.replace('"', '""') + '"', lit.lower(), cap, candidates)


_HASH_KEY = re.compile(r"[0-9a-f]{12,64}")


def hash_prefix_hits(index_path, key, cap: int = 50, candidates: int = 200) -> list:
    """Z3a-H (spec §5.7.3): chunks holding a token that BEGINS with `key`, on the existing word index.

    A partial hash is never a whole token, so the phrase lane finds nothing; the FTS5 prefix query
    `"<key>"*` does. Only a 12-64 character hex key reaches FTS5; anything else gives no hits."""
    if not isinstance(key, str):
        return []
    k = key.strip().lower()
    if not _HASH_KEY.fullmatch(k):
        return []
    return _verified_hits(index_path, f'"{k}"*', k, cap, candidates)


def _verified_hits(index_path, match, needle, cap, candidates) -> list:
    """Top `candidates` FTS5 matches by bm25, kept only when the raw text or heading contains
    `needle` (lowercase), up to `cap`."""
    try:
        con = _connect(index_path)
        try:
            ids = [r[0] for r in con.execute(
                "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ? "
                "ORDER BY bm25(chunks_fts), chunk_id LIMIT ?", (match, candidates))]
            if not ids:
                return []
            rows = {}
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                q = ("SELECT chunk_id, source_path, heading, text FROM chunks WHERE chunk_id IN (%s)"
                     % ",".join("?" * len(part)))
                for cid, sp, head, text in con.execute(q, part):
                    rows[cid] = {"chunk_id": cid, "source_path": sp, "heading": head, "text": text}
        finally:
            con.close()
    except sqlite3.OperationalError as exc:
        if "syntax error" in str(exc).lower():
            return []
        raise LaneUnavailable(str(exc)) from exc
    except sqlite3.Error as exc:
        raise LaneUnavailable(str(exc)) from exc
    out = []
    for cid in ids:
        row = rows.get(cid)
        if row and (needle in (row["text"] or "").lower() or needle in (row["heading"] or "").lower()):
            out.append(row)
            if len(out) >= cap:
                break
    return out


def path_hits(view, literal) -> tuple:
    if not isinstance(literal, str) or not literal.strip():
        return (), ()
    lit = literal.strip()
    while lit.startswith("./"):
        lit = lit[2:]
    pages = allowed_page_list(view)
    order = lambda p: (len(p), p)  # noqa: E731
    if lit in pages:
        return (lit,), ()
    tails = [p for p in pages if p.endswith("/" + lit)]
    if len(tails) == 1:
        return (tails[0],), ()
    if tails:
        return (), tuple(sorted(tails, key=order)[:T1_PATH_CAP])
    low = lit.lower()
    sub = [p for p in pages if low in p.lower()]
    return (), tuple(sorted(sub, key=order)[:T1_PATH_CAP])


# `chunks` has no index on source_path: an equality lookup is a full scan (7.4 s on
# the live store, 13 Dec 2026). The map path -> rowids is built once per index
# generation (file identity) and reused; a published index is never modified in
# place, so a new generation always has a new identity.
_PAGE_ROWS: dict = {}
_PAGE_ROWS_KEEP = 2  # baseline and candidate snapshots, or live + one snapshot
_PAGE_ROWS_LOCK = threading.Lock()


def _identity(index_path):
    st = os.stat(index_path)
    return (str(index_path), st.st_ino, st.st_mtime_ns, st.st_size)


def _scan_page_rows(index_path) -> dict:
    out: dict = {}
    con = _connect(index_path)
    try:
        for rowid, sp in con.execute("SELECT rowid, source_path FROM chunks ORDER BY rowid"):
            out.setdefault(sp, []).append(rowid)
    finally:
        con.close()
    return out


def _page_rows(index_path) -> dict:
    key = _identity(index_path)
    with _PAGE_ROWS_LOCK:
        hit = _PAGE_ROWS.pop(key, None)
        if hit is None:
            hit = _scan_page_rows(index_path)
        _PAGE_ROWS[key] = hit  # most recent last
        while len(_PAGE_ROWS) > _PAGE_ROWS_KEEP:
            _PAGE_ROWS.pop(next(iter(_PAGE_ROWS)))
    return hit


def page_chunks(index_path, page: str, limit: int) -> list:
    if not os.path.isfile(index_path):
        raise LaneUnavailable("index file is missing")
    try:
        rowids = _page_rows(index_path).get(page, [])[:max(int(limit), 0)]
        if not rowids:
            return []
        con = _connect(index_path)
        try:
            rows = con.execute(
                "SELECT chunk_id, source_path, heading, text FROM chunks WHERE rowid IN (%s) ORDER BY rowid"
                % ",".join("?" * len(rowids)), rowids).fetchall()
        finally:
            con.close()
    except (sqlite3.Error, OSError) as exc:
        raise LaneUnavailable(str(exc)) from exc
    # The map is keyed by file identity, the SELECT opens by path: keep only rows that
    # really belong to the page, so a replaced index can never hand back another page.
    return [{"chunk_id": c, "source_path": s, "heading": h, "text": t} for c, s, h, t in rows if s == page]
