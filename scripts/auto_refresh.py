"""Reconcile both derived stores after a burst of local Markdown edits."""

from __future__ import annotations

import fcntl
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, contextmanager

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import build_snapshot, chunk, config, graph_build, incremental_search
from scripts import knowledge_revision, rebuild_search_index, sqlite_publish
from scripts.index_health import CANONICAL_MODEL, CANONICAL_PROVIDER

ROOT_FILES = (*chunk.ROOT_INDEX_FILES, "CHANGELOG.md")
AUDIT_SECONDS = 900
QUIET_SECONDS = 1.0


def _matches(con, table, snap):
    if table not in ("index_meta", "graph_meta"):
        raise ValueError("unknown metadata table")
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone():
        return False
    meta = dict(con.execute(f"SELECT key, value FROM {table}"))
    return (
        meta.get("built_from_revision") == str(snap.revision)
        and meta.get("built_from_manifest") == snap.manifest_digest
        and meta.get("built_from_atomicity") == snap.atomicity
    )


def _search_needed(db: Path, snap) -> bool:
    if not db.exists():
        return True
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        if not _matches(con, "index_meta", snap):
            return True
        contract = con.execute(
            "SELECT value FROM index_meta WHERE key='refresh_contract'"
        ).fetchone()
        if contract != (incremental_search._contract(),):
            return True
        prior = dict(con.execute("SELECT path, fingerprint FROM refresh_sources"))
    # Root files and docs can change without advancing the wiki ledger.
    return prior != incremental_search._inventory(snap.path)


def _graph_needed(db: Path, snap) -> bool:
    if not db.exists():
        return True
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        if not _matches(con, "graph_meta", snap):
            return True
        prior = dict(con.execute("SELECT path, content_hash FROM nodes"))
    paths = graph_build.visible_graph_paths(snap.path)
    if prior.keys() != set(paths):
        return True
    for path in paths:
        text = graph_build.get_file_content(path, root=snap.path)
        if hashlib.sha256(text.encode()).hexdigest() != prior[path]:
            return True
    return False


@contextmanager
def _exclusive(data: Path, name: str):
    # Keep the lock inode across restarts. A crash releases flock automatically.
    fd = os.open(
        data / name, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
    )
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
        ):
            raise RuntimeError("unsafe refresh lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _record(data: Path, **fields):
    with tempfile.NamedTemporaryFile(mode="w", dir=data, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(dict(time=time.time(), **fields), out)
            out.flush()
            os.replace(tmp, data / ".refresh.json")
        finally:
            tmp.unlink(missing_ok=True)


def _search(path, snap):
    start = time.monotonic()
    result = rebuild_search_index.rebuild_search_index(
        str(path), snapshot=snap, incremental=True, prepare_cache=True
    )
    return dict(result, seconds=round(time.monotonic() - start, 3))


def _graph(path, snap):
    start = time.monotonic()
    graph_build.build_graph(str(path), snapshot=snap)
    return dict(seconds=round(time.monotonic() - start, 3))


def _store_data(root: Path) -> Path:
    data = root / "data"
    if root != config.PROJECT_ROOT or data.is_symlink() or not data.is_dir():
        raise ValueError("expected a local store")
    for name in ("search.sqlite", "graph.sqlite", ".refresh.json"):
        path = data / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("unsafe derived file")
    return data


def _graph_pool():
    # Spawn instead of forking SQLite or native model threads. Graph I/O
    # otherwise repeatedly waits for the GIL during model imports.
    return ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn")
    )


def refresh(root: Path):
    """Both publications use one lease. Retry only missing work after a partial failure."""
    data = _store_data(root)
    search = data / "search.sqlite"
    graph = data / "graph.sqlite"
    if config.get_search_db_path().absolute() != search:
        raise ValueError("refresh requires the selected store's own search index")
    start = time.monotonic()
    with _exclusive(data, ".refresh.lock"):
        try:
            _record(data, state="checking")
            with build_snapshot.capture_build_inputs(root, wait_s=30) as snap:
                for db in (search, graph):
                    sqlite_publish.assert_no_sidecars(db)
                need_search = _search_needed(search, snap)
                need_graph = _graph_needed(graph, snap)
                result = dict(revision=snap.revision, search=None, graph=None)
                if need_search or need_graph:
                    _record(data, state="building", revision=snap.revision)
                    if need_search and need_graph:
                        # Keep the lease until both writers finish, even when
                        # the search builder raises during model loading.
                        with _graph_pool() as pool:
                            future = pool.submit(_graph, graph, snap)
                            result["search"] = _search(search, snap)
                            result["graph"] = future.result()
                    elif need_graph:
                        result["graph"] = _graph(graph, snap)
                    else:
                        result["search"] = _search(search, snap)
                for db, table in ((search, "index_meta"), (graph, "graph_meta")):
                    sqlite_publish.assert_no_sidecars(db)
                    sqlite_publish.assert_published_immutable(db)
                    with closing(
                        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
                    ) as con:
                        if not _matches(con, table, snap):
                            raise RuntimeError("publication changed during refresh")
                if not need_search and not need_graph:
                    # A previous worker may have died between rename and
                    # directory sync. Both indexes share this one directory.
                    # If either was replaced above, publish already synced it.
                    sqlite_publish._fsync_dir(str(data))
                current = knowledge_revision.current(root)
                caught_up = (
                    current.state == knowledge_revision.CLEAN
                    and current.revision == snap.revision
                    and current.manifest_digest == snap.manifest_digest
                )
            result.update(
                state="current" if caught_up else "catchup",
                seconds=round(time.monotonic() - start, 3),
            )
            _record(data, **result)
            return result
        except Exception as exc:
            _record(data, state="failed", error=type(exc).__name__)
            raise


def _signature(path):
    try:
        s = path.lstat()
        return s.st_ino, s.st_mtime_ns, s.st_size, s.st_ctime_ns
    except FileNotFoundError:
        return None


def _pulse(root):
    # Watch root documents individually. Recursing over data/ would let
    # publication, snapshot cleanup and diagnostic output trigger new jobs.
    return tuple(_signature(root / name) for name in ROOT_FILES) + (
        _signature(root / "data" / "claims.sqlite"),
        knowledge_revision.current(root).revision,
    )


def _relevant(change, path):
    p = Path(path)
    return p.suffix == ".md" and "traces" not in p.parts and "raw" not in p.parts


def _worker():
    # A fresh interpreter releases model memory after a burst and always
    # uses the same builder implementation as its on-disk fingerprint.
    return subprocess.Popen(
        [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "once"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _loop(root, events, start_worker=_worker, clock=time.monotonic):
    last = _pulse(root)
    due = clock()
    audit = due + AUDIT_SECONDS
    retry_at = 0
    delay = 2
    child = None
    try:
        for changes in events:
            now = clock()
            token = _pulse(root)
            if changes or token != last:
                due = now + QUIET_SECONDS
                last = token
            if now >= audit:
                audit = now + AUDIT_SECONDS
                if due is None:
                    due = now
            if child is not None:
                code = child.poll()
                if code is None:
                    continue
                child = None
                if code:
                    due = now
                    retry_at = now + (QUIET_SECONDS if code == 3 else delay)
                    if code != 3:
                        delay = min(300, delay * 2)
                else:
                    delay = 2
            if due is not None and now >= max(due, retry_at):
                child = start_worker()
                due = None
    finally:
        if child is not None:
            child.wait()


def watch(root):
    from watchfiles import watch as changes

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    with _exclusive(_store_data(root), ".watch.lock"):
        paths = [root / name for name in ("wiki", "docs") if (root / name).is_dir()]
        if not paths or any(p.is_symlink() for p in paths):
            raise ValueError("expected local source directories")
        events = changes(
            *paths,
            watch_filter=_relevant,
            debounce=600,
            step=100,
            rust_timeout=1000,
            yield_on_timeout=True,
            stop_event=stop,
        )
        _loop(root, events)


def _job(root):
    # Keep separate workspaces independent without exposing a project name.
    suffix = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
    label = f"local.zurvan.refresh.{suffix}"
    return label, Path.home() / "Library" / "LaunchAgents" / (label + ".plist")


def _manage(root, install):
    import plistlib

    if sys.platform != "darwin":
        raise RuntimeError("Use refresh watch under your local service manager")
    label, path = _job(root)
    domain = f"gui/{os.getuid()}"
    ctl = "/bin/launchctl"
    target = f"{domain}/{label}"

    def loaded() -> bool:
        result = subprocess.run([ctl, "print", target], capture_output=True, timeout=10)
        return result.returncode == 0

    if path.parent.is_symlink():
        raise ValueError("refusing a linked service directory")
    if path.is_symlink():
        raise ValueError("refusing a linked service file")
    if path.exists():
        prior = plistlib.loads(path.read_bytes())
        if prior.get("Label") != label or prior.get("EnvironmentVariables", {}).get(
            "ZURVAN_ROOT"
        ) != str(root):
            raise ValueError("service file belongs to a different store")
    if not install:
        if loaded():
            subprocess.run([ctl, "bootout", target], check=True, timeout=60)
            # launchctl returns before the old job has left the GUI domain.
            # Leave the plist intact if shutdown cannot be confirmed.
            deadline = time.monotonic() + 95
            while loaded():
                if time.monotonic() >= deadline:
                    raise TimeoutError("refresh service is still stopping")
                time.sleep(0.1)
        path.unlink(missing_ok=True)
        return
    if loaded():
        raise RuntimeError("service already loaded, uninstall before replacing")
    _store_data(root)
    if not knowledge_revision.current(root).manifest_digest:
        raise ValueError("missing ledger baseline")
    import watchfiles  # noqa: F401  Fail before publishing an unusable service.

    spec = {
        "Label": label,
        "ProgramArguments": [
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).resolve()),
            "watch",
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Standard",
        "ThrottleInterval": 20,
        "ExitTimeOut": 90,
        "Umask": 0o077,
        "EnvironmentVariables": {
            "ZURVAN_ROOT": str(root),
            "ZURVAN_EMBED_PROVIDER": CANONICAL_PROVIDER,
            "ZURVAN_EMBED_MODEL": CANONICAL_MODEL,
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "OMP_NUM_THREADS": "2",
            "OPENBLAS_NUM_THREADS": "1",
            "TOKENIZERS_PARALLELISM": "false",
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        try:
            plistlib.dump(spec, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    try:
        subprocess.run([ctl, "bootstrap", domain, str(path)], check=True, timeout=30)
    except subprocess.CalledProcessError:
        path.unlink(missing_ok=True)
        raise


def status(root):
    data = _store_data(root)
    try:
        with _exclusive(data, ".watch.lock"):
            watching = False
    except BlockingIOError:
        watching = True
    path = data / ".refresh.json"
    last = json.loads(path.read_bytes()) if path.exists() else None
    current = knowledge_revision.current(root)
    pending = (
        current.state != knowledge_revision.CLEAN
        or not last
        or last.get("state") != "current"
        or last.get("revision") != current.revision
    )
    return {
        "watching": watching,
        "ledger": current.revision,
        "ledger_state": current.state,
        "revision_pending": pending,
        "last": last,
    }


def main(action):
    os.umask(0o077)
    root = config.PROJECT_ROOT
    os.environ.setdefault("ZURVAN_EMBED_PROVIDER", CANONICAL_PROVIDER)
    os.environ.setdefault("ZURVAN_EMBED_MODEL", CANONICAL_MODEL)
    if action == "once":
        result = refresh(root)
        print(json.dumps(result))
        return 0 if result["state"] == "current" else 3
    if action == "status":
        print(json.dumps(status(root)))
    elif action == "watch":
        watch(root)
    elif action in ("install", "uninstall"):
        _manage(root, action == "install")
    else:
        raise ValueError("unknown refresh action")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except Exception as error:
        print(f"Refresh failed ({type(error).__name__}): {error}", file=sys.stderr)
        sys.exit(1)
