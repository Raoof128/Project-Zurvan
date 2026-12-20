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
from bisect import bisect_left
from urllib.parse import quote

from scripts.direct_resolver import allowed_page_list, page_list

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
    lit = re.sub(r"^(?:\./)+", "", lit)
    if not lit:
        return (), ()
    # The full stored spelling wins. Check its permission directly instead
    # of opening every page in the store to construct the allowed list.
    names = page_list(view)
    pos = bisect_left(names, lit)
    if pos < len(names) and names[pos] == lit and allowed_page_list(view, (lit,)):
        return (lit,), ()

    def authorized(matches):
        ranked = sorted(matches, key=lambda p: (len(p), p))
        return allowed_page_list(view, ranked, limit=T1_PATH_CAP)

    # Match stored names first. Hidden names must neither create ambiguity
    # nor use up a slot in the list returned to the caller.
    suffix = "/" + lit
    tails = authorized(p for p in names if p.endswith(suffix))
    if len(tails) == 1:
        return tails, ()
    if tails:
        return (), tails
    low = lit.lower()
    return (), authorized(p for p in names if low in p.lower())


# Older published stores lack the path index. Retain their amortized lookup
# until the next opted-in rebuild, without ever modifying a reader's database.
_PAGE_ROWS: dict = {}
_PAGE_ROWS_KEEP = 2  # baseline and candidate snapshots, or live + one snapshot
_PAGE_ROWS_LOCK = threading.Lock()


def _identity(index_path):
    st = os.stat(index_path)
    return (str(index_path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _scan_page_rows(con: sqlite3.Connection) -> dict:
    out: dict = {}
    for rowid, sp in con.execute("SELECT rowid, source_path FROM chunks ORDER BY rowid"):
        out.setdefault(sp, []).append(rowid)
    return out


def _page_rows(con: sqlite3.Connection, key: tuple) -> dict:
    with _PAGE_ROWS_LOCK:
        hit = _PAGE_ROWS.pop(key, None)
        if hit is None:
            hit = _scan_page_rows(con)
        _PAGE_ROWS[key] = hit  # most recent last
        while len(_PAGE_ROWS) > _PAGE_ROWS_KEEP:
            _PAGE_ROWS.pop(next(iter(_PAGE_ROWS)))
    return hit


PAGE_SQL = (
    "SELECT chunk_id, source_path, heading, text FROM chunks "
    "WHERE source_path = ? ORDER BY rowid LIMIT ?"
)


def page_chunks(index_path, page: str, limit: int) -> list:
    """Hydrate an already authorized page, in original chunk order."""
    count = min(max(0, int(limit)), (1 << 63) - 1)
    try:
        generation = _identity(index_path)
        con = _connect(index_path)
        try:
            # Inspect and query the same open generation. A replacement can
            # add or remove the optional index without invalidating this call.
            indexed = any(
                row[1] == "chunks_by_source_path" and not row[4]
                for row in con.execute("PRAGMA index_list(chunks)")
            )
            # If a legacy file was replaced during open, its cache key is
            # uncertain. Run one uncached lookup on the pinned handle.
            if indexed or _identity(index_path) != generation:
                rows = con.execute(PAGE_SQL, (page, count)).fetchall()
            else:
                rowids = _page_rows(con, generation).get(page, [])[:count]
                if not rowids:
                    return []
                params = ",".join("?" * len(rowids))
                rows = con.execute(
                    "SELECT chunk_id, source_path, heading, text FROM chunks "
                    f"WHERE rowid IN ({params}) ORDER BY rowid", rowids
                ).fetchall()
        finally:
            con.close()
    except (sqlite3.Error, OSError) as exc:
        raise LaneUnavailable(str(exc)) from exc
    # Keep an independent page check on results from the legacy row map.
    return [{"chunk_id": c, "source_path": s, "heading": h, "text": t} for c, s, h, t in rows if s == page]
