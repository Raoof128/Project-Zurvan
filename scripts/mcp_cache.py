"""Prepare Rust's ZVEC0001 and final-path metadata during a search rebuild.

Only a brand new SQLite build may feed this writer. Its embedding inserts are
in rowid order. Keep the small tail tables in memory, never the vector matrix.
The SQLite rename is the sole point at which readers can select these files.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

from scripts.embed import EmbeddingIdentity
from scripts.sqlite_publish import PublicationError, SIDECARS, _fsync_dir as _sync_dir, _fsync_file

HEADER = 128
ID_BYTES = 64


def _generation(path: Path) -> dict[str, int]:
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise PublicationError("expected a regular file for cache publication")
    return dict(dev=st.st_dev, ino=st.st_ino, size=st.st_size, mtime_ns=st.st_mtime_ns)


def _key(*parts: object) -> str:
    # Match store::persisted_path and vectors::cache_key exactly, including
    # empty optional fields. Only the metadata key includes the final path.
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()


class StagedCache:
    def __init__(self, destination: str, identity: EmbeddingIdentity):
        self.destination = Path(destination).absolute()
        self.directory = self.destination.parent / "cache"
        self.identity = identity
        self.ids = bytearray()
        self.rowids = bytearray()
        self.files: list[tuple[Path, dict]] = []
        self.stack = ExitStack()
        self.generation: dict | None = None

    def _temporary(self) -> BinaryIO:
        file = self.stack.enter_context(
            tempfile.NamedTemporaryFile(
                dir=self.directory, prefix=".zurvan-preparing-", buffering=1 << 20
            )
        )
        fcntl.flock(file, fcntl.LOCK_SH)
        return file

    def __enter__(self) -> StagedCache:
        self.directory.mkdir(mode=0o700, exist_ok=True)
        st = self.directory.lstat()
        if (
            not stat.S_ISDIR(st.st_mode)
            or st.st_uid != os.getuid()
            or stat.S_IMODE(st.st_mode) != 0o700
        ):
            raise PublicationError("cache directory must be owned, mode 0700 and not a symlink")
        try:
            # The per-PID SQLite sweep alone leaves a window where two writers
            # could both see an empty directory. This lock also covers cleanup.
            fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self.stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.previous = self._published()
            self._cleanup(abandoned_only=True)
            self.vector = self._temporary()
            self.vector.write(bytes(HEADER))
            return self
        except BaseException:
            self.stack.close()
            raise

    def _published(self) -> dict | None:
        try:
            return _generation(self.destination)
        except FileNotFoundError:
            return None

    def _cleanup(self, *, abandoned_only: bool) -> None:
        """Keep two generations and every leased map. Cleanup is best effort."""
        try:
            entries = list(self.directory.iterdir())
            for path in entries:
                if re.fullmatch(r"[.]zurvan-preparing-[a-z0-9_]{8}", path.name):
                    self._remove_unleased(path)
            if abandoned_only:
                return
            for pattern, keep in (
                (r"vectors-[0-9a-f]{64}[.]zvec", 2),
                (r"meta-[0-9a-f]{32}[.]json", 4),
            ):
                files = [p for p in entries if re.fullmatch(pattern, p.name)]
                files.sort(key=lambda p: p.lstat().st_mtime_ns, reverse=True)
                for path in files[keep:]:
                    self._remove_unleased(path)
        except OSError:
            # Concurrent Rust pruning or a read-only directory can defer GC.
            pass

    @staticmethod
    def _remove_unleased(path: Path) -> None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                st = os.fstat(fd)
                if stat.S_ISREG(st.st_mode) and os.path.samestat(st, path.lstat()):
                    path.unlink()
            finally:
                os.close(fd)
        except OSError:
            pass

    def __exit__(self, exc_type, exc, tb):
        try:
            # A directory sync may fail AFTER the DB swap. Never withdraw
            # the cache for a generation readers can already see.
            if exc_type and self.files and self._published() != self.generation:
                for path, expected in self.files:
                    try:
                        if _generation(path) == expected:
                            path.unlink()
                    except FileNotFoundError:
                        pass
            if exc_type is None:
                self._cleanup(abandoned_only=False)
        finally:
            self.stack.close()

    def append(self, chunk_id: str, chunk_rowid: int, embedding_rowid: int, blob: bytes) -> None:
        if embedding_rowid != len(self.rowids) // 8 + 1 or chunk_rowid <= 0:
            raise PublicationError("unexpected cache row mapping")
        if not chunk_id or not chunk_id.isascii() or "\0" in chunk_id or len(chunk_id) > ID_BYTES:
            raise PublicationError("invalid cache chunk ID")
        if len(blob) != self.identity.dimension * 4:
            raise PublicationError("unexpected cache vector width")
        self.vector.write(blob)
        self.ids.extend(chunk_id.encode("ascii").ljust(ID_BYTES, b"\0"))
        self.rowids.extend(struct.pack("<q", chunk_rowid))

    def _install(self, file: BinaryIO, name: str, size: int) -> None:
        file.flush()
        _fsync_file(file.name)
        expected = _generation(Path(file.name))
        if expected["size"] != size or expected["ino"] != os.fstat(file.fileno()).st_ino:
            raise PublicationError("cache file changed during preparation")
        target = self.directory / name
        # Link the complete file without clobbering an existing mmap or
        # another writer's result. The temporary name goes away on close.
        os.link(file.name, target, follow_symlinks=False)
        self.files.append((target, expected))

    def prepare(self, staged: str, stamp: dict, stats: dict) -> None:
        self.staged = Path(staged)
        self.generation = _generation(self.staged)
        if self.staged.lstat().st_nlink != 1:
            raise PublicationError("staged search index must have a private inode")
        ident = self.identity
        n = len(self.rowids) // 8
        space = dict(provider=ident.provider, model=ident.model, dimension=ident.dimension, rows=n)
        if (
            not n
            or stats["chunks"] != n
            or stats["embeddings"] != n
            or stats["spaces"] != [space]
            or stamp["embedding_identity"] != ident.to_json()
        ):
            raise PublicationError("staged cache does not match the validated embedding space")
        meta = dict(
            generation=self.generation,
            chunks=n,
            files=stats["sources"],
            embeddings=n,
            provider=ident.provider,
            model=ident.model,
            max_indexed_at=stats["indexed_at"],
            built_from_revision=(
                int(stamp["built_from_revision"]) if "built_from_revision" in stamp else None
            ),
            built_at=stamp["built_at"],
            built_from_manifest=stamp.get("built_from_manifest"),
            embedding_identity=stamp["embedding_identity"],
        )
        key = _key(
            meta["built_from_manifest"] or "",
            *self.generation.values(),
            meta["built_at"],
            ident.provider,
            ident.model,
        )
        meta_key = _key(self.destination, *self.generation.values())[:32]
        # Previously reserved bytes let new loaders check the entire stamped
        # identity. Existing ZVEC0001 readers ignore this extension.
        fingerprint = hashlib.sha256(stamp["embedding_identity"].encode()).digest()
        header = struct.pack(
            "<8sI4xQ64s32s8x", b"ZVEC0001", ident.dimension, n, key.encode(), fingerprint
        )
        self.vector.write(self.ids)
        self.vector.write(self.rowids)
        self.vector.seek(0)
        self.vector.write(header)
        expected = HEADER + n * (ident.dimension * 4 + ID_BYTES + 8)
        self._install(self.vector, f"vectors-{key}.zvec", expected)
        manifest = self._temporary()
        payload = json.dumps(meta, separators=(",", ":")).encode()
        manifest.write(payload)
        self._install(manifest, f"meta-{meta_key}.json", len(payload))
        _sync_dir(self.directory)
        _sync_dir(self.directory.parent)

    def check(self) -> None:
        if (
            len(self.files) != 2
            or any(_generation(path) != gen for path, gen in self.files)
            or self._published() != self.previous
            or any(os.path.lexists(f"{self.staged}{suffix}") for suffix in SIDECARS)
            or _generation(self.staged) != self.generation
        ):
            raise PublicationError("generation changed before cache handover")
