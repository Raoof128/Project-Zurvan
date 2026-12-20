"""Plan a snapshot refresh and patch only an unpublished SQLite clone."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from scripts import chunk, knowledge_scope, sqlite_publish
from scripts.embed import EmbeddingIdentity
from scripts.immutable_bytes import clone_file

# Bump when the source inventory, chunk identity or FTS layout changes.
FORMAT = 1


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _contract() -> str:
    # Include the implementation as well as settings. A tokenizer or parser
    # change must not leave a mixture of old and new chunks in one database.
    code = [
        hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        for name in (
            "chunk.py",
            "claim_visibility.py",
            "embed.py",
            "rebuild_search_index.py",
            "incremental_search.py",
        )
    ]
    return _digest(
        [FORMAT, knowledge_scope.SCOPE_VERSION, chunk.MAX_CHUNK_CHARS, sqlite3.sqlite_version, code]
    )


def _schema(con: sqlite3.Connection) -> str:
    return _digest(
        con.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE name NOT IN ('index_meta','sqlite_autoindex_index_meta_1') ORDER BY type,name"
        ).fetchall()
    )


def generation_of(path: Path) -> tuple | None:
    if any(os.path.lexists(str(path) + suffix) for suffix in sqlite_publish.SIDECARS):
        raise RuntimeError("search index has a sidecar")
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o222:
        raise RuntimeError("incremental refresh requires an immutable regular search index")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _inventory(root: Path) -> dict[str, str]:
    # The knowledge ledger covers wiki/, but docs/ and the root documents
    # are searchable too. Both status readers compare mtimes against the
    # newest indexed chunk. Keep touches visible and hash every frozen file
    # independently to catch equal-size replacements with preserved times.
    out = {}
    for rel in chunk.scan_markdown_files(root, strict=True):
        path = root / rel
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            digest = hashlib.sha256()
            while block := stream.read(128 * 1024):
                digest.update(block)
            mode = stat.S_IMODE(info.st_mode)
            out[rel] = f"{mode:o}:{info.st_mtime_ns}:{digest.hexdigest()}"
    return out


@dataclass
class Refresh:
    destination: Path
    generation: tuple | None
    inputs: dict[str, str]
    contract: str
    patch: bool = False
    reason: str = "no baseline"
    remove: set[str] = field(default_factory=set)
    insert: set[str] = field(default_factory=set)
    counts: Counter[str] = field(default_factory=Counter)
    copy_method: str | None = None

    def check(self) -> None:
        if generation_of(self.destination) != self.generation:
            raise RuntimeError("published search generation changed during refresh")

    def clone(self, build: str) -> None:
        self.check()
        self.copy_method = clone_file(self.destination, build)
        self.check()
        st = os.lstat(build)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or (st.st_dev, st.st_ino) == self.generation[:2]
        ):
            raise RuntimeError("refresh candidate must be an independent inode")
        os.chmod(build, 0o600)

    def chunks(self, root: Path) -> Iterator[dict]:
        for path in self.inputs:
            if path in self.insert:
                yield from chunk.extract_chunks_from_markdown(path, base_dir=root)

    def stamp(self, con: sqlite3.Connection) -> dict:
        inventory = {path: [digest, self.counts[path]] for path, digest in self.inputs.items()}
        # Keep paths out of the general-purpose metadata/status interface.
        if not self.patch:
            con.execute(
                """CREATE TABLE refresh_sources(
                path TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, chunks INTEGER NOT NULL
            ) WITHOUT ROWID"""
            )
        con.executemany(
            "INSERT INTO refresh_sources VALUES(?,?,?)",
            ((p, *inventory[p]) for p in sorted(self.insert)),
        )
        return {
            "refresh_contract": self.contract,
            "refresh_schema": _schema(con),
            "refresh_digest": _digest(inventory),
        }


def plan(
    destination: str,
    root: Path,
    stamp: dict,
    prior: sqlite3.Connection | None,
    identity: EmbeddingIdentity,
    generation: tuple | None,
) -> Refresh:
    path = Path(destination)
    state = Refresh(path, generation, _inventory(root), _contract())
    state.check()
    state.insert = set(state.inputs)
    if not stamp.get("built_from_manifest"):
        state.reason = "no ledger snapshot"
        return state
    if prior is None or state.generation is None:
        return state
    state.reason = "incompatible baseline"
    try:
        meta = dict(prior.execute("SELECT key,value FROM index_meta"))
        revision = int(meta["built_from_revision"])
        if revision > int(stamp["built_from_revision"]):
            raise RuntimeError("a newer search revision is already published")
        if (
            not meta["built_from_manifest"]
            or not meta["built_from_snapshot"]
            or meta["built_from_atomicity"] != stamp["built_from_atomicity"]
            or (
                revision == int(stamp["built_from_revision"])
                and meta["built_from_manifest"] != stamp["built_from_manifest"]
            )
            or meta["embedding_identity"] != identity.to_json()
            or meta["refresh_contract"] != state.contract
            or meta["refresh_schema"] != _schema(prior)
            or prior.execute("PRAGMA journal_mode").fetchone() != ("delete",)
        ):
            return state
        old = {
            p: [digest, n]
            for p, digest, n in prior.execute("SELECT path,fingerprint,chunks FROM refresh_sources")
        }
        if meta["refresh_digest"] != _digest(old):
            return state
    except (KeyError, TypeError, ValueError, sqlite3.DatabaseError):
        return state
    unchanged = {p for p, digest in state.inputs.items() if p in old and old[p][0] == digest}
    remove = set(old) - unchanged
    insert = set(state.inputs) - unchanged
    if not worthwhile(len(remove | insert), max(len(old), len(state.inputs))):
        state.reason = "large change"
        return state
    state.patch = True
    state.reason = "compatible snapshot"
    state.remove, state.insert = remove, insert
    state.counts.update({p: old[p][1] for p in unchanged})
    return state


def worthwhile(changed: int, total: int) -> bool:
    """Allow small batches and prefer a clean build for broad changes."""
    # The development crossover was between 1/8 and 1/4 of the corpus.
    return changed <= max(8, total // 8)


def remove_pages(con: sqlite3.Connection, paths: set[str]) -> dict[str, str]:
    # Remember only IDs and hashes. The read-only prior still owns the vector
    # and text, so a rename can reuse its embedding without copying provenance.
    removed = {}
    # External-content FTS5 needs the old indexed values including heading,
    # before deleting the content. Reinsert a whole edited page in source
    # order so first-chunk selection remains independent of global rowid gaps.
    for path in sorted(paths):
        removed.update(
            con.execute("SELECT content_hash,chunk_id FROM chunks WHERE source_path=?", (path,))
        )
        con.execute(
            """INSERT INTO chunks_fts(chunks_fts,rowid,chunk_id,heading,text)
                       SELECT 'delete',rowid,chunk_id,heading,text FROM chunks WHERE source_path=?""",
            (path,),
        )
        con.execute(
            "DELETE FROM embeddings WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE source_path=?)",
            (path,),
        )
        con.execute("DELETE FROM chunks WHERE source_path=?", (path,))
        con.execute("DELETE FROM refresh_sources WHERE path=?", (path,))
    con.execute("DROP TABLE index_meta")
    return removed


def validate(con: sqlite3.Connection, refresh: Refresh) -> None:
    if con.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("foreign key check failed on search candidate")
    # Both tables allocate a row together. Check that invariant before
    # constructing the dense Rust matrix from potentially sparse rowids.
    if con.execute(
        """SELECT 1 FROM embeddings e LEFT JOIN chunks c ON c.rowid=e.rowid
                      WHERE c.chunk_id IS NULL OR c.chunk_id!=e.chunk_id LIMIT 1"""
    ).fetchone():
        raise RuntimeError("embedding row mapping disagrees with chunks")
    # COUNT(*) and the rank-zero FTS check cannot detect stale postings.
    con.execute("INSERT INTO chunks_fts(chunks_fts,rank) VALUES('integrity-check',1)")
    counts = dict(con.execute("SELECT source_path,count(*) FROM chunks GROUP BY source_path"))
    if counts != {p: n for p, n in refresh.counts.items() if n}:
        raise RuntimeError("candidate chunk counts disagree with the source inventory")


def stream_cache(con: sqlite3.Connection, cache) -> None:
    # Rust packs a dense matrix in embedding-row order and stores actual
    # chunk rowids in its tail. Neither SQLite table has to be dense.
    rows = con.execute(
        """SELECT e.chunk_id,c.rowid,e.vector FROM embeddings e
                      JOIN chunks c ON c.rowid=e.rowid AND c.chunk_id=e.chunk_id ORDER BY e.rowid"""
    )
    for ordinal, (cid, rowid, blob) in enumerate(rows, 1):
        cache.append(cid, rowid, ordinal, blob)
