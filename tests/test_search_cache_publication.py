"""Cache publication on disposable stores only. No installed server or live wiki."""

import errno
import json
import os
import sqlite3
import struct
from contextlib import closing

import pytest

from scripts import rebuild_search_index as builder
from scripts import sqlite_publish as publication


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    for slug in ("alpha", "beta", "gamma"):
        (wiki / f"{slug}.md").write_text(f"# Title\n\n{slug} discussion", encoding="utf8")
    return tmp_path / "data" / "search.sqlite"


def build(db_path, prepare=True):
    return builder.rebuild_search_index(
        str(db_path), root=db_path.parent.parent, prepare_cache=prepare
    )


def test_only_the_closed_candidate_uses_mapped_health_reads(store, monkeypatch):
    from scripts import index_health

    statements = []
    connect = sqlite3.connect

    def traced_connect(path, *args, **kwargs):
        conn = connect(path, *args, **kwargs)
        conn.set_trace_callback(lambda sql: statements.append((str(path), sql)))
        return conn

    monkeypatch.setattr(sqlite3, "connect", traced_connect)
    build(store)
    mapped = [path for path, sql in statements if sql.startswith("PRAGMA mmap_size=")]
    assert mapped == [f"{store.as_uri()}{publication.BUILD_SUFFIX}{os.getpid()}?mode=ro"]
    assert (mapped[0], "PRAGMA integrity_check") in statements
    statements.clear()
    reference = index_health.inspect_index(store, deep=True)
    assert not any("mmap_size" in sql for _, sql in statements)
    assert index_health.inspect_index(store, deep=True, map_candidate=True) == reference


def test_mapped_health_still_rejects_wrong_width(store, monkeypatch):
    original = builder._build

    def malformed(path, *args, **kwargs):
        counts = original(path, *args, **kwargs)
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("UPDATE embeddings SET vector = x'00'")
            conn.commit()
        return counts

    build(store)
    previous = store.stat().st_ino
    monkeypatch.setattr(builder, "_build", malformed)
    with pytest.raises(RuntimeError, match="validation failed"):
        build(store)
    assert store.stat().st_ino == previous


def test_cache_matches_sqlite_before_swap(store, monkeypatch):
    build(store, False)
    previous = store.stat().st_ino
    (store.parents[1] / "wiki/alpha.md").write_text("changed topic", encoding="utf8")
    real_replace = publication._replace
    cache = store.parent / "cache"

    def check(staged, dest):
        assert store.stat().st_ino == previous
        (meta_path,) = cache.glob("meta-*.json")
        (vector_path,) = cache.glob("vectors-*.zvec")
        meta = json.loads(meta_path.read_text())
        assert meta["generation"]["ino"] == os.stat(staged).st_ino
        assert cache.stat().st_mode & 0o777 == 0o700
        for p in (vector_path, meta_path):
            assert p.stat().st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(f"file:{staged}?mode=ro", uri=True)) as conn:
            rows = conn.execute(
                "SELECT e.chunk_id,e.vector,c.rowid FROM embeddings e "
                "JOIN chunks c USING(chunk_id) ORDER BY e.rowid"
            ).fetchall()
            assert (
                meta["embedding_identity"]
                == dict(conn.execute("SELECT key,value FROM index_meta"))["embedding_identity"]
            )
        data = vector_path.read_bytes()
        assert struct.unpack_from("<8sI4xQ", data) == (b"ZVEC0001", 384, len(rows))
        assert data[24:88].decode() == vector_path.stem.removeprefix("vectors-")
        assert data[128:] == (
            b"".join(r[1] for r in rows)
            + b"".join(r[0].encode().ljust(64, b"\x00") for r in rows)
            + b"".join(struct.pack("<q", r[2]) for r in rows)
        )
        real_replace(staged, dest)

    monkeypatch.setattr(publication, "_replace", check)
    result = build(store)
    assert result["reused"] and result["computed"]
    assert store.stat().st_ino != previous


@pytest.mark.parametrize("failure", ["write", "sync", "replace", "changed", "removed", "full"])
def test_preparation_failure_preserves_prior_publication(store, monkeypatch, failure):
    from scripts import mcp_cache

    build(store)
    cache = store.parent / "cache"
    before = {p.name: p.read_bytes() for p in cache.iterdir()}
    old = store.stat().st_ino

    def fail(*args):
        raise OSError("injected failure")

    if failure == "write":
        monkeypatch.setattr(mcp_cache.StagedCache, "append", fail)
    elif failure == "full":
        # The vector file is already linked when the metadata write fails.
        sync_file = mcp_cache._fsync_file

        def no_space(path):
            if any(p.name not in before for p in cache.glob("*.zvec")):
                raise OSError(errno.ENOSPC, "metadata flush failed")
            sync_file(path)

        monkeypatch.setattr(mcp_cache, "_fsync_file", no_space)
    elif failure == "sync":
        monkeypatch.setattr(mcp_cache, "_sync_dir", fail)
    elif failure == "replace":
        monkeypatch.setattr(publication, "_replace", fail)
    else:
        sync = mcp_cache._sync_dir

        def interfere(path):
            sync(path)
            if path != cache:
                return
            if failure == "changed":
                (staged,) = store.parent.glob("search.sqlite.building-*")
                os.utime(staged, (100, 100))
            else:
                next(p for p in cache.glob("*.zvec") if p.name not in before).unlink()

        monkeypatch.setattr(mcp_cache, "_sync_dir", interfere)

    with pytest.raises((OSError, RuntimeError)):
        build(store)
    assert store.stat().st_ino == old
    assert {p.name: p.read_bytes() for p in cache.iterdir()} == before
    assert not list(store.parent.glob("*.building-*"))


@pytest.mark.parametrize("mode", [0o500, 0o755])
def test_unwritable_or_shared_cache_is_refused(store, mode):
    build(store)
    previous = store.stat().st_ino
    cache = store.parent / "cache"
    cache.chmod(mode)
    try:
        with pytest.raises((PermissionError, publication.PublicationError)):
            build(store)
        assert store.stat().st_ino == previous
    finally:
        cache.chmod(0o700)


def test_symlink_cache_directory_is_refused(store, tmp_path):
    build(store, False)
    target = tmp_path / "other"
    target.mkdir()
    (store.parent / "cache").symlink_to(target)
    with pytest.raises((OSError, RuntimeError)):
        build(store)
    assert not list(target.iterdir())


def test_active_cache_survives_pruning_and_abandoned_temp_is_reclaimed(store):
    import fcntl

    build(store)
    cache = store.parent / "cache"
    (first,) = cache.glob("*.zvec")
    abandoned = cache / ".zurvan-preparing-abcdefgh"
    abandoned.write_bytes(b"partial")
    with first.open("rb") as reader:
        fcntl.flock(reader, fcntl.LOCK_SH)
        build(store)
        build(store)
        assert first.exists()
        assert not abandoned.exists()
    build(store)
    assert not first.exists()
    assert len(list(cache.glob("*.zvec"))) == 2


def test_competing_preparers_are_refused(store):
    from scripts.mcp_cache import StagedCache
    from scripts.embed import MOCK_IDENTITY

    store.parent.mkdir()
    with StagedCache(str(store), MOCK_IDENTITY):
        with pytest.raises(BlockingIOError):
            with StagedCache(str(store), MOCK_IDENTITY):
                pytest.fail("second writer entered")
    assert not list((store.parent / "cache").iterdir())


def test_failure_after_swap_keeps_new_cache(store, monkeypatch):
    build(store)
    old = store.stat().st_ino

    def fail(_path):
        raise OSError("post-rename directory sync")

    monkeypatch.setattr(publication, "_fsync_dir", fail)
    with pytest.raises(OSError, match="post-rename"):
        build(store)
    assert store.stat().st_ino != old
    cache = store.parent / "cache"
    assert store.stat().st_ino in {
        json.loads(p.read_text())["generation"]["ino"] for p in cache.glob("meta-*.json")
    }
    assert len(list(cache.glob("*.zvec"))) == 2


@pytest.mark.parametrize("swapped", [False, True])
def test_abrupt_exit_at_database_rename(store, swapped):
    """Stop without unwinding any Python context managers or SQLite cleanup."""
    import subprocess
    import sys
    from pathlib import Path

    build(store)
    old = store.stat().st_ino
    root = store.parents[1]
    (root / "wiki" / "alpha.md").write_text("a different entry", encoding="utf8")
    code = """
from scripts import sqlite_publish as sp
from scripts.rebuild_search_index import rebuild_search_index
import os, sys
swap = sp._replace
def stop(src, dst):
    if sys.argv[1] == "after":
        swap(src, dst)
    os._exit(75)
sp._replace = stop
rebuild_search_index(db_path=os.environ["ZURVAN_SEARCH_DB"],
                     root=os.environ["ZURVAN_ROOT"], prepare_cache=True)
"""
    child = subprocess.run(
        [sys.executable, "-c", code, "after" if swapped else "before"],
        cwd=root,
        env=dict(
            os.environ,
            ZURVAN_ROOT=str(root),
            ZURVAN_SEARCH_DB=str(store),
            ZURVAN_CONFIG_DIR=str(root / "config"),
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        ),
        timeout=30,
        check=False,
    )
    assert child.returncode == 75
    assert (store.stat().st_ino != old) == swapped
    cache = store.parent / "cache"
    metas = [json.loads(p.read_text()) for p in cache.glob("meta-*.json")]
    assert any(m["generation"]["ino"] == store.stat().st_ino for m in metas)
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        changed = conn.execute(
            "SELECT count(*) FROM chunks WHERE text LIKE '%different entry%'"
        ).fetchone()[0]
        assert bool(changed) == swapped
    build(store)
    assert not list(cache.glob(".zurvan-preparing-*"))
    assert not list(store.parent.glob("*.building-*"))


def test_unrelated_override_refused_before_build(store, tmp_path):
    with pytest.raises(ValueError, match="selected store"):
        builder.rebuild_search_index(
            str(tmp_path / "other" / "db.sqlite"), root=tmp_path, prepare_cache=True
        )
    assert not (tmp_path / "other").exists()
