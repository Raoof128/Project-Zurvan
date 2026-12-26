"""Regression tests for both MCP transports, using only synthetic pages."""

import asyncio
import io
import json
import os
import shlex
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import e2e_mcp_smoke as smoke
from scripts import install_mcp_config as installer
from scripts import mcp_parity as parity
from scripts import mcp_resources as resources
from scripts import mcp_tools as tools


def test_slicing_uses_normalised_offsets_and_invalidates_on_replace(tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "PROJECT_ROOT", tmp_path)
    path = tmp_path / "wiki/title.md"
    path.parent.mkdir()
    page = tools.tool_zurvan_read_page
    assert isinstance(page("wiki/title.md"), tools.ToolFailure)
    path.write_bytes(("🦀\r\nب\r" + "é" * 300_000).encode())
    assert page("wiki/title.md", limit=2).endswith("offset=2.\n🦀\n")
    assert page("wiki/title.md", 2, 2).endswith("offset=4.\nب\n")
    path.with_suffix(".new").write_text("abcdef")
    path.with_suffix(".new").replace(path)
    assert page("wiki/title.md", 2, 2).endswith("offset=4.\ncd")
    path.write_text("Error: File too large")
    assert type(page("wiki/title.md")) is str
    assert page("wiki/title.md") == "Error: File too large"


@pytest.mark.parametrize("engine", ["rust", "python"])
def test_generated_paths_round_trip(tmp_path, engine):
    tomllib = pytest.importorskip("tomllib")
    root = str(tmp_path / "A \"title\" O'Brien $x \\日")
    cfg = installer.get_codex_config(root, True, engine)
    argv = shlex.split(installer.render_codex_cli(cfg))
    assert argv[argv.index("--") + 1:] == [cfg["command"], *cfg["args"]]
    assert "PYTHONPATH=" + root in argv
    parsed = tomllib.loads(installer.render_codex_toml(cfg))["mcp_servers"]["zurvan"]
    assert all(parsed[k] == cfg[k] for k in ("env", "command", "args"))


def test_doctor_checks_selected_databases(tmp_path, monkeypatch, capsys):
    from scripts import config, doctor_mcp

    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    override = tmp_path / "selected.sqlite"
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(override))
    assert doctor_mcp.run_checks() == 1
    out = capsys.readouterr().out
    assert str(override) in out and str(tmp_path / "data/graph.sqlite") in out
    assert "healthy" not in out
    assert not override.exists()


def test_overlapping_tool_output_is_local_and_restored(monkeypatch):
    stdout, stderr = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    first, both, release = threading.Event(), threading.Event(), threading.Event()

    @tools._protocol_safe
    def run(i):
        if i == 1:
            first.set()
            assert both.wait(5)
        else:
            both.set()
            assert release.wait(5)
        print(i)

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(run, 1)
        assert first.wait(5)
        b = pool.submit(run, 2)
        a.result(timeout=6)
        print("wire")
        release.set()
        b.result(timeout=6)
    assert sys.stdout is stdout
    assert stdout.getvalue() == "wire\n"
    assert stderr.getvalue() == "1\n2\n"


def test_claim_worker_refuses_writes_even_with_write_environment(tmp_path):
    request = {"tool": "remember", "args": {"title": "blocked"}}
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.mcp_bridge", "--claim-reader"],
        env=dict(os.environ, ZURVAN_ROOT=str(tmp_path), ZURVAN_MCP_READONLY="0"),
        input=json.dumps(request) + "\n", text=True, capture_output=True, timeout=15, check=True,
    )
    assert json.loads(proc.stdout)["ok"] is False
    assert not list(tmp_path.iterdir())


def test_parity_preserves_page_contents_flags_and_structured_data():
    case = parity.tool("test", "read_page", "zurvan_read_page", {"path": "wiki/test.md"})
    text = "Error handling\nModel: red"
    flag = (False, ("text",))
    assert parity.compare(case, text, text, flag, flag) == ("PASS", 0)
    for other, metadata in [
        (text.replace("red", "blue"), flag),
        (text, (True, ("text",))),
        (text, (False, {"result": "wrong"})),
    ]:
        assert parity.compare(case, text, other, flag, metadata)[0] == "FAIL"


def test_smoke_requires_all_tools_and_removes_failed_store(monkeypatch):
    fixture = Path(smoke.ROOT, "rust/zurvan-mcp/fixtures/tools_list.json")
    assert smoke.REQUIRED_TOOLS == {t["name"] for t in json.loads(fixture.read_text())["tools"]}
    with pytest.raises(AssertionError, match="zurvan_status"):
        smoke.check_tool_names(smoke.REQUIRED_TOOLS - {"zurvan_status"})
    check = AsyncMock(side_effect=RuntimeError("synthetic failure"))
    monkeypatch.setattr(smoke, "_check_write_store", check)
    with pytest.raises(RuntimeError):
        asyncio.run(smoke.write_mode_smoke())
    assert not Path(check.call_args.args[0]).exists()


@pytest.mark.parametrize("version", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("engine", ["python", "rust"])
def test_wire_page_contract_and_selected_index(tmp_path, version, engine):
    root = tmp_path / "store"
    page = root / "wiki/title.md"
    page.parent.mkdir(parents=True)
    db = root / "data/search.sqlite"
    db.parent.mkdir()
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE chunks (indexed_at TEXT)")
        conn.execute("INSERT INTO chunks VALUES ('2099-01-01T00:00:00')")
    conn.close()
    cmd = shlex.join([sys.executable, str(smoke.SERVER)])
    if engine == "rust":
        server = smoke.ROOT / "rust/zurvan-mcp/target/release/zurvan-mcp"
        if not server.exists():
            pytest.skip("requires a local Rust MCP build")
        cmd = shlex.quote(str(server))
    env = dict(os.environ, ZURVAN_ROOT=str(root), ZURVAN_SEARCH_DB=str(root / "missing.sqlite"),
               ZURVAN_MCP_READONLY="1", PYTHONPATH=str(smoke.ROOT))
    peer = parity.Peer(cmd, env, version)

    def call(name, **args):
        return peer.request("tools/call", {"name": "zurvan_" + name, "arguments": args}, timeout=45)["result"]

    try:
        assert call("status")["content"][0]["text"].startswith("Search index: missing")
        assert call("read_page", path="wiki/title.md")["isError"] is True
        for body in ("Error handling", "Failed to reproduce", "x" * 24000,
                     "🦀\r\nب\r" + "x" * 24000, "a" * 262143, "a" * 262145):
            page.write_bytes(body.encode())
            expected = page.read_text()
            offset = 0
            while offset < len(expected):
                result = call("read_page", path="wiki/title.md", offset=offset, limit=24000)
                assert not result.get("isError")
                text = result["content"][0]["text"]
                assert result["structuredContent"] == {"result": text}
                end = min(offset + 24000, len(expected))
                header = ""
                if offset or end < len(expected):
                    header = f"[wiki/title.md — characters {offset}-{end}]"
                    if end < len(expected):
                        header += f" More: call again with offset={end}."
                    header += "\n"
                assert text == header + expected[offset:end]
                offset = end
    finally:
        peer.close()


@pytest.mark.parametrize("query", ["z" * 4097, "x\x00z", " ".join(f"clm_{i:016x}" for i in range(33))])
def test_planner_rejects_unbounded_queries_before_open(query, monkeypatch):
    from scripts import mcp_tools, request_context

    def forbidden(*args, **kwargs):
        pytest.fail("invalid request opened a store")

    monkeypatch.setattr(request_context, "open_store", forbidden)
    assert isinstance(mcp_tools.tool_planned_search(query), mcp_tools.ToolFailure)


def test_planner_discards_hits_if_index_changes(tmp_path, monkeypatch):
    import sqlite3
    from scripts import mcp_tools, query_planner, request_context, store_handle

    db = tmp_path / "scratch.sqlite"
    sqlite3.connect(db).close()
    monkeypatch.setattr(request_context, "for_home", lambda caller: request_context.RequestContext(
        caller, frozenset({"READ"}), frozenset({"test"})
    ))
    monkeypatch.setattr(request_context, "open_store", lambda *_: store_handle.StoreHandle(
        "test", tmp_path, db, tmp_path / "unused"
    ))

    def replace_index(*args, **kwargs):
        replacement = tmp_path / "new.sqlite"
        sqlite3.connect(replacement).close()
        replacement.replace(db)

    monkeypatch.setattr(query_planner, "plan_search", replace_index)
    result = mcp_tools.tool_planned_search("orchard")
    assert isinstance(result, mcp_tools.ToolFailure)
    assert "index changed" in result
