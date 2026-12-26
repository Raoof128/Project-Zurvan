"""The opt-in planner comparison must fail on metadata and visibility drift."""

import json
import os
import subprocess
import sys

import pytest

from scripts import mcp_planner_parity as parity


def test_parity_fails_closed_on_order_missing_null_and_type_drift():
    expected = {
        "route": "path",
        "resolver": "n/a",
        "status": "ok",
        "tiers": ["T0", "T2"],
        "chunk_ids": ["a", "b"],
        "claim_status": None,
        "t1_selective": True,
    }
    paths = ["wiki/a.md", "docs/b.md"]
    text = "Plan: ok (path), resolver n/a\n1. wiki/a.md (score 1.00)\n2. docs/b.md (score 0.60)"
    fields = dict(expected, result=text)
    response = {
        "result": {
            "isError": False,
            "structuredContent": fields,
            "content": [{"type": "text", "text": text}],
        }
    }
    assert not parity.differences(response, expected, paths)
    fields["chunk_ids"] = ["b", "a"]
    fields["tiers"] = ["T2", "T0"]
    fields["t1_selective"] = 1
    del fields["claim_status"]
    fields["result"] = text.replace("Plan: ok", "Plan: not_found") + parity.HIDDEN_MARKER
    assert set(parity.differences(response, expected, paths[::-1])) == {
        "chunk_ids",
        "tiers",
        "t1_selective",
        "claim_status",
        "content",
        "rendered_status",
        "rendered_paths",
        "visibility",
    }
    response["result"]["isError"] = True
    assert parity.differences(response, expected, paths) == ["tool_error"]


def test_incompatible_call_needs_a_specific_tool_error():
    error = {"isError": True, "content": [{"type": "text", "text": "requires hybrid=true"}]}
    assert parity.incompatible_rejected({"result": error})
    assert not parity.incompatible_rejected({"error": {"code": -32602}})
    assert not parity.incompatible_rejected({"result": dict(error, isError=False)})
    assert not parity.incompatible_rejected({"result": dict(error, content=[])})
    assert not parity.incompatible_rejected({"result": dict(error, structuredContent={})})


def test_fixture_refuses_existing_root(tmp_path):
    with pytest.raises(FileExistsError):
        parity.build_fixture(tmp_path, mock=True)
    assert not list(tmp_path.iterdir())


def test_fixture_only_builds_usable_dev_examples(tmp_path):
    root = tmp_path / "generated store"
    fixture = parity.build_fixture(root, mock=True)
    assert fixture["provider"] == "mock"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.eval_search",
            "--json",
            "--hybrid",
            "--gold",
            fixture["gold"],
            "--index",
            fixture["index"],
        ],
        cwd=root,
        env=parity.environment(root, mock=True),
        text=True,
        capture_output=True,
        check=True,
        timeout=60,
    )
    assert json.loads(result.stdout)["queries"] == len(parity.EVAL_CASES)


def test_python_wire_on_both_protocols_ignores_inherited_store(tmp_path):
    # A caller may already have selected a different store. Even a bad
    # override must not redirect any stage of the gate to that location.
    trap = tmp_path / "unused"
    env = dict(
        os.environ,
        ZURVAN_ROOT=str(trap),
        ZURVAN_SEARCH_DB=str(trap / "other.sqlite"),
        ZURVAN_CONFIG_DIR=str(trap / "config"),
        ZURVAN_MCP_READONLY="0",
        ZURVAN_MCP_ALLOW_RAW_READ="1",
        PYTHONPATH=str(parity.REPO),
        PYTHONDONTWRITEBYTECODE="1",
        TMPDIR=str(tmp_path),
    )
    result = subprocess.run(
        [sys.executable, "-m", "scripts.mcp_planner_parity", "--mock", "--server", "python"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for protocol in parity.PROTOCOLS:
        assert f"python {protocol} {len(parity.CASES) + 1} passed, 0 failed" in result.stdout
    assert not trap.exists()
    assert not list(tmp_path.glob("planner-parity-*"))
    assert parity.HIDDEN_MARKER not in result.stdout
    assert parity.CLAIM not in result.stdout
