"""Release checks for publication, writer exclusion and forward recovery."""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path

import pytest

from scripts import build_snapshot, graph_build, graph_schema, index_health
from scripts import knowledge_revision as ledger
from scripts import rebuild_search_index as search
from scripts import sqlite_publish as publication
from scripts.mcp_parity import Peer

REPO = Path(__file__).resolve().parents[1]
STAGES = ("prepare", "cache_vector", "cache_meta", "cache_dir", "file", "replace", "directory")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(tmp_path / "data/search.sqlite"))
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    monkeypatch.setattr(search, "PROJECT_ROOT", tmp_path)
    (tmp_path / "wiki").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "wiki/a.md").write_text("originalmarker [[b]]")
    (tmp_path / "wiki/b.md").write_text("second")
    ledger.ensure_schema(tmp_path)
    ledger.bootstrap(tmp_path, actor="test")
    with build_snapshot.capture_build_inputs(tmp_path) as snap:
        rebuild(tmp_path, snap, "search")
        rebuild(tmp_path, snap, "graph")
    return tmp_path


def rebuild(root, snap, kind, *, incremental=True):
    path = str(root / f"data/{kind}.sqlite")
    if kind == "graph":
        graph_build.build_graph(path, snapshot=snap)
    else:
        return search.rebuild_search_index(
            path, snapshot=snap, incremental=incremental, prepare_cache=True, path_index=True
        )


# A fresh interpreter avoids inheriting SQLite connections, flocks or open maps.
# os._exit deliberately bypasses the build and cache context managers.
CRASH = """
import os, sys
from pathlib import Path
from scripts import build_snapshot, graph_build, mcp_cache, sqlite_publish
from scripts.rebuild_search_index import rebuild_search_index
root = Path.cwd()
kind, stage, when = sys.argv[1:]
assert root == Path(os.environ["ZURVAN_ROOT"]) and (root / "qa-only").exists()
owner, attr, occurrence = {
    "prepare": (mcp_cache.StagedCache, "prepare", 1),
    "cache_vector": (mcp_cache, "_fsync_file", 1),
    "cache_meta": (mcp_cache, "_fsync_file", 2),
    "cache_dir": (mcp_cache, "_sync_dir", 1),
    "file": (sqlite_publish, "_fsync_file", 1),
    "replace": (sqlite_publish, "_replace", 1),
    "directory": (sqlite_publish, "_fsync_dir", 1),
}[stage]
original = getattr(owner, attr)
calls = 0
def interrupt(*args, **kwargs):
    global calls
    calls += 1
    if calls != occurrence:
        return original(*args, **kwargs)
    if when == "after":
        original(*args, **kwargs)
    os._exit(75)
with build_snapshot.capture_build_inputs(root) as snap:
    setattr(owner, attr, interrupt)
    if kind == "graph":
        graph_build.build_graph(str(root / "data/graph.sqlite"), snapshot=snap)
    else:
        rebuild_search_index(snapshot=snap, incremental=True, prepare_cache=True)
"""


def reader(root: Path):
    env = dict(
        os.environ,
        ZURVAN_MCP_READONLY="1",
        ZURVAN_MCP_ALLOW_RAW_READ="0",
        RAYON_NUM_THREADS="2",
        TOKIO_WORKER_THREADS="2",
    )
    cmd = shlex.quote(str(Path(os.environ["ZURVAN_E2E_SERVER"]).resolve(strict=True)))
    return closing(Peer(cmd, env, "2025-11-25", cwd=root))


def verify_reader(client: Peer, current: bool) -> None:
    marker = "replacementmarker" if current else "originalmarker"
    other = "originalmarker" if current else "replacementmarker"
    revision = 2 if current else 1
    for tool, args in [
        ("search", {"query": marker, "hybrid": True, "limit": 2}),
        ("status", {}),
    ]:
        reply = client.request(
            "tools/call", {"name": "zurvan_" + tool, "arguments": args}, timeout=30
        )["result"]
        text = "\n".join(item.get("text", "") for item in reply["content"])
        assert not reply.get("isError") and f"index rev {revision} " in text
        if tool == "search":
            assert marker in text and other not in text
        else:
            assert "Vector cache: ready (2 rows)" in text


def verify(root: Path, kind: str, current: bool) -> None:
    db = root / f"data/{kind}.sqlite"
    publication.assert_published_immutable(db)
    publication.assert_publishable(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        assert not con.execute("PRAGMA foreign_key_check").fetchall()
        if kind == "graph":
            meta = graph_schema.read_graph_meta(str(db))
            assert con.execute("SELECT COUNT(*) FROM edges").fetchone() == (int(not current),)
        else:
            meta = search.read_index_meta(db)
            assert index_health.check_index_health(str(db), deep=True, expect_provider="mock").ok
            for token, expected in (
                ("originalmarker", not current),
                ("replacementmarker", current),
            ):
                rows = con.execute(
                    "SELECT text FROM chunks_fts WHERE chunks_fts MATCH ?", (token,)
                ).fetchall()
                assert len(rows) == int(expected)
                if expected:
                    assert token in rows[0][0]
            caches = [json.loads(p.read_text()) for p in (db.parent / "cache").glob("meta-*.json")]
            assert any(m["generation"]["ino"] == db.stat().st_ino for m in caches)
        assert int(meta["built_from_revision"]) == (2 if current else 1)
    if kind == "search" and os.environ.get("ZURVAN_E2E_SERVER"):
        with reader(root) as client:
            verify_reader(client, current)


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize(
    "kind,stage", [("search", s) for s in STAGES] + [("graph", s) for s in STAGES[-3:]]
)
def test_abrupt_exit_and_forward_recovery(store, kind, stage, when):
    (store / "wiki/a.md").write_text("replacementmarker")
    (store / "qa-only").touch()
    result = subprocess.run(
        [sys.executable, "-c", CRASH, kind, stage, when],
        cwd=store,
        env={**os.environ, "PYTHONPATH": str(REPO)},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 75, result.stderr
    switched = stage == "directory" or (stage == "replace" and when == "after")
    verify(store, kind, switched)
    with build_snapshot.capture_build_inputs(store) as snap:
        assert snap.revision == 2
        # Reconstruct from the current source with the ordinary builder.
        rebuild(store, snap, kind, incremental=False)
        verify(store, kind, True)
        if kind == "graph":
            reference = store / "data/reference.sqlite"
            graph_build.build_graph(str(reference), snapshot=snap)
            assert graph_schema.content_digest(reference) == graph_schema.content_digest(
                store / "data/graph.sqlite"
            )
    assert not list((store / "data").glob("*.building-*"))
    assert not list((store / "data/cache").glob(".zurvan-preparing-*"))


@pytest.mark.parametrize("kind", ["search", "graph"])
def test_shared_pid_cannot_discard_another_build(store, kind):
    db = store / f"data/{kind}.sqlite"
    candidate = Path(publication.build_path_for(db))
    with build_snapshot.capture_build_inputs(store) as snap:
        with publication.writer(db, kind, snap):
            candidate.write_bytes(b"in progress")
            with pytest.raises(RuntimeError, match="already running"):
                rebuild(store, snap, kind, incremental=False)
            assert candidate.read_bytes() == b"in progress"
        rebuild(store, snap, kind, incremental=False)
        assert not candidate.exists()


@pytest.mark.parametrize("kind", ["graph", "search"])
def test_full_rebuild_refuses_late_older_snapshot(store, kind):
    db = store / f"data/{kind}.sqlite"
    with build_snapshot.capture_build_inputs(store) as old:
        (store / "wiki/a.md").write_text("replacementmarker")
        with build_snapshot.capture_build_inputs(store) as fresh:
            rebuild(store, fresh, kind, incremental=False)
        inode = db.stat().st_ino
        with pytest.raises(RuntimeError, match="newer"):
            rebuild(store, old, kind, incremental=False)
        assert db.stat().st_ino == inode
        verify(store, kind, True)


@pytest.mark.skipif(not os.getenv("ZURVAN_E2E_SERVER"), reason="requires a local Rust MCP build")
@pytest.mark.parametrize("count", [1, 4, 16])
def test_readers_at_both_sides_of_publication(store, monkeypatch, count):
    """Keep each Rust process warm while Python replaces an equal-size index."""
    with ExitStack() as stack:
        clients = [stack.enter_context(reader(store)) for _ in range(count)]
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=count))

        def check_all(current):
            futures = [pool.submit(verify_reader, client, current) for client in clients]
            for future in futures:
                future.result(timeout=90)

        check_all(False)
        (store / "wiki/a.md").write_text("replacementmarker")
        with build_snapshot.capture_build_inputs(store) as snap:
            replace = publication._replace

            def observe(src, dst):
                # The new cache already exists. Readers must still see the old
                # generation until the rename, then reopen without a restart.
                check_all(False)
                with pytest.raises(RuntimeError, match="already running"):
                    rebuild(store, snap, "search", incremental=False)
                replace(src, dst)
                check_all(True)

            monkeypatch.setattr(publication, "_replace", observe)
            assert rebuild(store, snap, "search")["refresh"] == "incremental"
            check_all(True)
