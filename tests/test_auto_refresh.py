"""Regression and process coverage for automatic refresh on generated inputs."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from scripts import auto_refresh as worker, knowledge_revision as ledger


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "isolated store"
    for part in ("wiki", "docs", "data"):
        (root / part).mkdir(parents=True)
    (root / "wiki/log.md").write_text("# Log\n\nInitial line\n")
    (root / "docs/help.md").write_text("# Help\n\nFirst guide\n")
    (root / "CHANGELOG.md").write_text("# Changelog\n")
    for n in range(16):
        (root / f"wiki/page{n}.md").write_text(f"# Heading\n\nword{n}")
    monkeypatch.setenv("ZURVAN_ROOT", str(root))
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(root / "data/search.sqlite"))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    monkeypatch.setattr(worker.config, "PROJECT_ROOT", root)
    monkeypatch.setattr(worker.rebuild_search_index, "PROJECT_ROOT", root)
    ledger.ensure_schema(root)
    ledger.bootstrap(root, actor="qa")
    return root


def change(root, message):
    path = root / "wiki/log.md"
    with ledger.operation(writer="qa", root=root):
        token = ledger.plan_write(path, root)
        path.write_text(f"# Log\n\n{message}\n")
        ledger.complete_write(token, path, root)
    return ledger.current(root).revision


def contains(root, word):
    with closing(
        sqlite3.connect((root / "data/search.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as con:
        return con.execute(
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH ?", (word,)
        ).fetchone()[0]


def test_skip_steady_state_and_refresh_unledgered_documents(store):
    first = worker.refresh(store)
    assert first["search"]["refresh"] == "full" and first["graph"]
    second = worker.refresh(store)
    assert second["search"] is None and second["graph"] is None
    (store / "CHANGELOG.md").write_text("new log entry")
    graph = worker.refresh(store)
    assert graph["search"] is None and graph["graph"]
    path = store / "docs/help.md"
    timestamp = path.stat().st_mtime_ns
    path.write_text("# Help\n\nOther guide\n")
    os.utime(path, ns=(timestamp, timestamp))
    updated = worker.refresh(store)
    assert updated["search"]["refresh"] == "incremental" and updated["graph"]
    assert updated["revision"] == first["revision"]
    assert contains(store, "other") == 1 and contains(store, "first") == 0


def test_catchup_after_concurrent_commit(store, monkeypatch):
    original = worker._graph

    def later(path, snap):
        change(store, "latermarker")
        return original(path, snap)

    with monkeypatch.context() as patch:
        # Keep the local fault injection in the same interpreter.
        patch.setattr(worker, "_graph_pool", lambda: ThreadPoolExecutor(max_workers=1))
        patch.setattr(worker, "_graph", later)
        assert worker.refresh(store)["state"] == "catchup"
    assert not contains(store, "latermarker")
    assert worker.refresh(store)["state"] == "current"
    assert contains(store, "latermarker") == 1


def test_partial_failure_retries_graph_without_replacing_search(store, monkeypatch):
    def fail(*_):
        raise OSError("fixture-private-text")

    with monkeypatch.context() as patch:
        # Keep the local fault injection in the same interpreter.
        patch.setattr(worker, "_graph_pool", lambda: ThreadPoolExecutor(max_workers=1))
        patch.setattr(worker, "_graph", fail)
        with pytest.raises(OSError):
            worker.refresh(store)
    receipt = worker.status(store)["last"]
    assert receipt["state"] == "failed" and "fixture-private-text" not in json.dumps(
        receipt
    )
    inode = (store / "data/search.sqlite").stat().st_ino
    retry = worker.refresh(store)
    assert retry["search"] is None and retry["graph"]
    assert (store / "data/search.sqlite").stat().st_ino == inode


def test_wrong_store_and_competing_writer_are_refused(store, monkeypatch):
    with worker._exclusive(store / "data", ".refresh.lock"):
        with pytest.raises(BlockingIOError):
            worker.refresh(store)
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(store.parent / "another.sqlite"))
    with pytest.raises(ValueError):
        worker.refresh(store)
    assert not (store.parent / "another.sqlite").exists()


def test_burst_during_busy_worker_and_retry_are_coalesced(store):
    starts = []
    tick = 0

    class Running:
        def poll(self):
            if len(starts) == 1:
                return None if tick < 5 else 0
            return 1 if len(starts) == 2 else 0

        def wait(self):
            pass

    def start():
        starts.append(tick)
        return Running()

    def events():
        nonlocal tick
        for tick in range(12):
            yield tick in [1, 2, 3, 4]

    worker._loop(store, events(), start, lambda: tick)
    assert starts == [0, 5, 8]


def wait_for(root, condition):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        status = worker.status(root)
        if (
            status["watching"]
            and (status["last"] or {}).get("state") == "current"
            and condition(status["last"])
        ):
            return status["last"]
        time.sleep(0.1)
    pytest.fail(f"no current refresh: {status}")


def test_background_watcher_catches_managed_and_document_edits(store):
    # Bootstrap records an external observation. Seed a managed edit so
    # both sides of this incremental check have the same atomicity.
    change(store, "managedseed")
    proc = subprocess.Popen(
        [sys.executable, "-I", str(Path(worker.__file__).resolve()), "watch"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    try:
        wait_for(store, lambda last: last.get("search"))
        for n in range(3):
            revision = change(store, f"burstitem{n}")
        last = wait_for(store, lambda r: r["revision"] == revision)
        assert last["search"]["refresh"] == "incremental"
        assert contains(store, "burstitem2") and not contains(store, "burstitem0")
        (store / "docs/help.md").write_text("docmarker")
        wait_for(store, lambda r: contains(store, "docmarker"))
        assert worker.status(store)["ledger"] == revision
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    assert not worker.status(store)["watching"]


def test_pending_and_partial_search_retry(store, monkeypatch):
    worker.refresh(store)
    assert not worker.status(store)["revision_pending"]
    change(store, "pending")
    assert worker.status(store)["revision_pending"]
    with monkeypatch.context() as patch:

        def fail(*_):
            raise RuntimeError("fixture failure")

        patch.setattr(worker, "_search", fail)
        with pytest.raises(RuntimeError):
            worker.refresh(store)
    assert worker.status(store)["revision_pending"]
    retry = worker.refresh(store)
    assert retry["search"] and retry["graph"] is None
    assert not worker.status(store)["revision_pending"]


@pytest.mark.parametrize(
    "name", [".refresh.json", "search.sqlite", "graph.sqlite", ".watch.lock"]
)
def test_reject_linked_files(store, name):
    target = store.parent / "unrelated"
    target.write_text("sentinel")
    (store / "data" / name).symlink_to(target)
    with pytest.raises((ValueError, OSError)):
        worker.status(store)
    assert target.read_text() == "sentinel"


def test_uninstall_waits_for_launchd_to_release_label(store, monkeypatch):
    path = store / "job.plist"
    monkeypatch.setattr(worker, "_job", lambda root: ("test.job", path))
    monkeypatch.setattr(worker.sys, "platform", "darwin")
    actions = []
    codes = iter([0, 0, 0, 113, 113, 0])

    def fake_run(argv, **kwargs):
        actions.append(argv[1])
        return subprocess.CompletedProcess(argv, next(codes))

    monkeypatch.setattr(worker.subprocess, "run", fake_run)
    worker._manage(store, False)
    worker._manage(store, True)
    assert actions == ["print", "bootout", "print", "print", "print", "bootstrap"]
    assert path.is_file()


def test_retry_must_sync_visible_generation_before_reporting_success(store, monkeypatch):
    """A successful rename makes the new inode visible even if directory sync failed."""
    import errno

    from scripts import sqlite_publish

    worker.refresh(store)
    # This edit only changes the graph, so no new search sync can mask the fault.
    (store / "CHANGELOG.md").write_text("after rename")
    calls = []
    real_sync = sqlite_publish._fsync_dir

    def fail_twice(directory):
        calls.append(Path(directory))
        if len(calls) <= 2:
            raise OSError(errno.EIO, "unusable directory")
        real_sync(directory)

    monkeypatch.setattr(sqlite_publish, "_fsync_dir", fail_twice)
    with pytest.raises(OSError):
        worker.refresh(store)
    db = store / "data/graph.sqlite"
    inode = db.stat().st_ino
    assert worker.status(store)["revision_pending"]
    with pytest.raises(OSError):
        worker.refresh(store)
    assert worker.status(store)["revision_pending"]
    result = worker.refresh(store)
    assert result["graph"] is result["search"] is None
    assert result["state"] == "current"
    assert not worker.status(store)["revision_pending"]
    assert calls == [store / "data"] * 3
    assert db.stat().st_ino == inode


@pytest.mark.parametrize("name", ["search.sqlite-journal", "graph.sqlite-wal"])
def test_unchanged_refresh_refuses_dangling_sidecars(store, name):
    from scripts import sqlite_publish

    worker.refresh(store)
    sidecar = store / "data" / name
    sidecar.symlink_to(store / "missing")
    with pytest.raises(sqlite_publish.PublicationError, match="sidecar"):
        worker.refresh(store)
    assert sidecar.is_symlink()
    assert worker.status(store)["revision_pending"]
    sidecar.unlink()
    assert worker.refresh(store)["state"] == "current"
