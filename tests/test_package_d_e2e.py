"""Opt-in Package D lifecycle with separate, disposable installation and store."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from scripts.mcp_parity import Peer

REPO = Path(__file__).resolve().parents[1]
GUIDE = "wiki/guide.md"
HIDDEN = "wiki/claims/retired.md"


@pytest.fixture
def package_d_store(tmp_path):
    if not os.getenv("ZURVAN_E2E_SERVER"):
        pytest.skip("requires a local Rust MCP build")
    server = Path(os.environ["ZURVAN_E2E_SERVER"]).resolve(strict=True)
    real = os.getenv("ZURVAN_E2E_MINILM") == "1"
    install, root = tmp_path / "install", tmp_path / "store with spaces"
    shutil.copytree(
        REPO / "scripts", install / "scripts", ignore=shutil.ignore_patterns("__pycache__")
    )
    (install / "wiki").mkdir()
    db = root / "data/search.sqlite"
    env = dict(
        os.environ,
        PYTHONPATH=str(install),
        ZURVAN_ROOT=str(root),
        ZURVAN_CONFIG_DIR=str(tmp_path / "config"),
        ZURVAN_CODE_ROOT=str(install),
        ZURVAN_SEARCH_DB=str(db),
        ZURVAN_PYTHON=sys.executable,
        ZURVAN_MCP_READONLY="1",
        ZURVAN_MCP_ALLOW_RAW_READ="0",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        ZURVAN_EMBED_PROVIDER="sentence_transformers" if real else "mock",
        ZURVAN_EMBED_MODEL="all-MiniLM-L6-v2" if real else "mock_model",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        RAYON_NUM_THREADS="2",
    )
    return install, root, env, server


def test_package_d_lifecycle(tmp_path, package_d_store):
    install, root, env, server = package_d_store
    db, graph = root / "data/search.sqlite", root / "data/graph.sqlite"
    cache = root / "data/cache"
    (root / "wiki/claims").mkdir(parents=True)
    (root / HIDDEN).write_text(
        "---\nauthority: structured\nstatus: retracted\n---\n# Retired\n\nHiddenMarker"
    )
    (root / "wiki/alpha.md").write_text("# Alpha\n\nAn orchard.")
    (root / "wiki/beta.md").write_text("# Beta\n\nA landscape.")
    (root / "wiki/index.md").write_text("# Home\n\n[Guide](guide.md)")

    def claims(current):
        for name in ("OldClaimMarker", "NewClaimMarker"):
            status = "asserted" if name == current else "retracted"
            (root / f"wiki/claims/{name}.md").write_text(
                f"---\nauthority: structured\nstatus: {status}\n---\n# Claim\n\n{name}"
            )

    def edit(marker, link):
        (root / GUIDE).write_text(
            f"# Guide\n\n{marker} fruit harvest [[{link}]]\n\n## Notes\n\nApple picking."
        )

    def cli(*args, fail=False):
        # Use a relative override from outside both trees.
        p = subprocess.run(
            [install / "scripts/zurvan", *args],
            cwd=tmp_path,
            env={**env, "ZURVAN_ROOT": root.name},
            capture_output=True,
            text=True,
            timeout=240,
        )
        if fail:
            assert p.returncode and "mode 0700" in p.stderr, p.stderr
        else:
            assert p.returncode == 0, p.stderr
        return p.stdout

    def build():
        return cli("index", "search", "--incremental", "--prepare-cache")

    def publish(mode, revoked):
        profile = json.loads(cli("graph", "rebuild", "--profile").splitlines()[-1])
        assert profile["nodes"] == 5 and profile["edges"] == 2 and profile["seconds"]["total"] > 0
        assert json.loads(build().splitlines()[-1])["refresh"] == mode
        assert (
            not (install / "data/search.sqlite").exists()
            and not (install / "data/graph.sqlite").exists()
        )
        stamps = []
        for file, table in [(db, "index_meta"), (graph, "graph_meta")]:
            assert not file.stat().st_mode & 0o222
            assert all(not Path(str(file) + s).exists() for s in ("-wal", "-shm", "-journal"))
            with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as con:
                assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                assert not con.execute("PRAGMA foreign_key_check").fetchall()
                meta = dict(con.execute(f"SELECT key,value FROM {table}"))
                stamps.append((int(meta["built_from_revision"]), meta["built_from_manifest"]))
                table_name, column = ("chunks", "source_path") if file == db else ("nodes", "path")
                assert not con.execute(
                    f"SELECT 1 FROM {table_name} WHERE {column}=?", (f"wiki/claims/{revoked}.md",)
                ).fetchone()
                if file == db:
                    assert con.execute("SELECT DISTINCT provider FROM embeddings").fetchall() == [
                        (env["ZURVAN_EMBED_PROVIDER"],)
                    ]
                    assert not con.execute(
                        "SELECT 1 FROM chunks WHERE source_path=?", (HIDDEN,)
                    ).fetchone()
                    count = con.execute("SELECT count(*) FROM embeddings").fetchone()[0]
                    assert (
                        con.execute("PRAGMA index_info(chunks_by_source_path)").fetchone()[2]
                        == "source_path"
                    )
                else:
                    assert not con.execute("SELECT 1 FROM nodes WHERE path=?", (HIDDEN,)).fetchone()
        assert stamps[0] == stamps[1]
        assert not list(db.parent.glob("*.building-*"))
        assert not list(cache.glob(".zurvan-preparing-*"))
        return stamps[0], count

    def peer():
        return closing(Peer(shlex.quote(str(server)), env, "2025-11-25", cwd=root))

    def call(client, name, **args):
        response = client.request(
            "tools/call", {"name": "zurvan_" + name, "arguments": args}, timeout=120
        )
        result = response["result"]
        text = "\n".join(c.get("text", "") for c in result["content"])
        assert not result.get("isError") and "HiddenMarker" not in text, text
        return text

    def verify(client, marker, link, count):
        text = call(client, "search", query=marker + " fruit harvest", hybrid=True, limit=5)
        assert marker in text and GUIDE in text and "unavailable" not in text.lower(), text
        assert f"Vector cache: ready ({count} rows)" in call(client, "status")
        visible, revoked = "OldClaimMarker", "NewClaimMarker"
        if link == "beta":
            visible, revoked = revoked, visible
        for hybrid in (False, True):
            assert visible in call(client, "search", query=visible, hybrid=hybrid, limit=20)
            assert revoked not in call(client, "search", query=revoked, hybrid=hybrid, limit=20)
        edges = call(client, "graph_neighbours", path_or_node_id=GUIDE, limit=10)
        assert f"guide --[mentions]--> {link}" in edges.splitlines(), edges
        assert marker in call(
            client, "context", topic=marker + " fruit harvest", graph=True, hybrid=True, limit=5
        )

    def files():
        return {
            p.name: (p.stat().st_ino, p.stat().st_mtime_ns)
            for pat in ("vectors-*.zvec", "meta-*.json")
            for p in cache.glob(pat)
        }

    edit("ApricotMarker", "alpha")
    claims("OldClaimMarker")
    cli("knowledge", "bootstrap")
    first, rows = publish("full", "NewClaimMarker")
    old_files = files()
    assert len(old_files) == 2
    with peer() as active:
        verify(active, "ApricotMarker", "alpha", rows)
        assert files() == old_files
        edit("PeachMarker", "beta")
        old = db.stat().st_ino
        cache.chmod(0o500)
        try:
            cli("index", "search", "--incremental", "--prepare-cache", fail=True)
        finally:
            cache.chmod(0o700)
        assert db.stat().st_ino == old and files() == old_files
        assert "ApricotMarker" in call(
            active, "search", query="ApricotMarker", hybrid=True, limit=5
        )
        claims("NewClaimMarker")
        # The reader still holds the old prepared cache during the retraction.
        for hybrid in (False, True):
            assert "OldClaimMarker" not in call(
                active, "search", query="OldClaimMarker", hybrid=hybrid, limit=20
            )
        second, count = publish("incremental", "OldClaimMarker")
        assert count == rows and second[0] > first[0] and second[1] != first[1]
        assert "Vector cache: not loaded" in call(active, "status")
        staged = files()
        assert len(staged) == 4
        verify(active, "PeachMarker", "beta", count)
        with peer() as fresh:
            verify(fresh, "PeachMarker", "beta", count)
        assert files() == staged
        result = json.loads(cli("search", "--plan", "--json", "./" + GUIDE))
        assert result["status"] == "ok" and result["route"]["query_class"] == "path"
        assert result["results"][0]["source_path"] == GUIDE and result["results"][0]["tier"] == "T0"
    # Simulate loss only on the synthetic store after both readers close.
    (current,) = [name for name in staged.keys() - old_files.keys() if name.endswith(".zvec")]
    vector = cache / current
    expected = vector.read_bytes()
    vector.unlink()
    with peer() as recovered:
        verify(recovered, "PeachMarker", "beta", count)
    assert vector.read_bytes() == expected


def test_postedit_reaches_running_and_new_readers(tmp_path, package_d_store):
    install, root, env, server = package_d_store
    launcher = install / "scripts/zurvan"
    (root / "wiki").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "wiki/log.md").write_text("# Log\n")
    for n in range(12):
        (root / f"wiki/page{n}.md").write_text(f"# Page {n}\n\nOrchard {n}.")

    def cli(*args):
        return subprocess.run(
            [launcher, *args], cwd=tmp_path, env=env, check=True,
            capture_output=True, text=True, timeout=30,
        ).stdout

    def record(summary):
        cli("agent", "postedit", "--summary", summary, "--files", "guide.md", "--checks", "QA")

    def peer():
        return closing(Peer(shlex.quote(str(server)), env, "2025-11-25", cwd=root))

    def call(client, name, **args):
        result = client.request(
            "tools/call", {"name": "zurvan_" + name, "arguments": args}, timeout=120
        )["result"]
        assert not result.get("isError"), result
        return result["content"][0]["text"]

    def wait_for_current(after):
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            assert watcher.poll() is None
            status = json.loads(cli("refresh", "status"))
            last = status.get("last") or {}
            assert last.get("state") != "failed", last
            if status["watching"] and not status["revision_pending"] and status["ledger"] > after:
                return last
            time.sleep(0.5)
        pytest.fail("watcher did not publish both indexes")

    def verify(client, revision):
        text = call(client, "search", query="ApricotLogMarker", hybrid=True, limit=10)
        assert text.startswith(f"[index rev {revision} ") and "wiki/log.md" in text
        assert "ApricotLogMarker" in text and "0 writes since" in text
        edges = call(client, "graph_neighbours", path_or_node_id="wiki/log.md", limit=10)
        assert "log --[mentions]--> page3" in edges.splitlines()
        assert "Vector cache: ready" in call(client, "status")

    cli("knowledge", "bootstrap")
    record("OrchardSeed")
    watcher = subprocess.Popen(
        [sys.executable, "-I", "-B", install / "scripts/auto_refresh.py", "watch"],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
    )
    try:
        first = wait_for_current(0)
        assert first["search"]["refresh"] == "full"
        with peer() as active:
            before = call(active, "search", query="OrchardSeed", hybrid=True, limit=10)
            assert "OrchardSeed" in before and "ApricotLogMarker" not in before
            record("ApricotLogMarker [[page3]]")
            last = wait_for_current(first["revision"])
            assert last["search"]["refresh"] == "incremental" and last["graph"]
            verify(active, last["revision"])
            with peer() as fresh:
                verify(fresh, last["revision"])
        assert not (install / "data/search.sqlite").exists()
    finally:
        watcher.terminate()
        watcher.wait(timeout=120)
