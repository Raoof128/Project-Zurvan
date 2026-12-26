"""Startup should build one command family without changing the CLI contract."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import cli


def _children(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    return {
        name: child
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
        for name, child in action.choices.items()
    }


def _help_tree(parser: argparse.ArgumentParser) -> dict[str, str]:
    pages = {parser.prog: parser.format_help()}
    for child in _children(parser).values():
        pages.update(_help_tree(child))
    return pages


def test_targeted_parsers_match_the_inventory_and_skip_other_commands():
    full = cli._build_parser()
    families = _children(full)
    assert list(families) == list(cli._COMMANDS)
    for name, family in families.items():
        targeted = cli._build_parser(name)
        assert targeted.format_usage() == full.format_usage()
        assert list(_children(targeted)) == [name]
        assert _help_tree(_children(targeted)[name]) == _help_tree(family)


@pytest.mark.parametrize("argv", [
    ["version", "--unknown"],
    ["claim", "invalid-action"],
    ["decision", "add", "--project", "subject"],
    ["unrecognised-command"],
])
def test_parse_errors_match_the_full_tree(argv, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["zurvan", *argv])
    with pytest.raises(SystemExit) as expected:
        cli._build_parser().parse_args(argv)
    original = capsys.readouterr()
    with pytest.raises(SystemExit) as actual:
        cli.main()
    assert actual.value.code == expected.value.code == 2
    assert capsys.readouterr() == original


@pytest.mark.parametrize("reason, sink, status, hint", [
    ("   ", "PUBLIC_ARTIFACT", 2, "--reason"),
    ("private-reason", "private-sink", 2, "--sink"),
    ("private-reason", "PUBLIC_ARTIFACT", 1, "boundary status"),
])
def test_boundary_release_refusals_are_private(
    tmp_path, monkeypatch, capsys, reason, sink, status, hint,
):
    boundary = tmp_path / "private-boundary"
    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZURVAN_BOUNDARY_ROOT", str(boundary))
    monkeypatch.setattr(sys, "argv", [
        "zurvan", "boundary", "release", "--match-id", "private-match",
        "--sink", sink, "--reason", reason,
    ])
    with pytest.raises(SystemExit) as refused:
        cli.main()
    assert refused.value.code == status
    out, err = capsys.readouterr()
    assert out == "" and hint in err
    assert "private-" not in err and "Traceback" not in err
    assert str(tmp_path) not in err and not boundary.exists()


def test_boundary_release_does_not_mask_unexpected_errors(tmp_path, monkeypatch):
    from scripts import boundary

    def fail(*args, **kwargs):
        raise ValueError("unexpected defect")

    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZURVAN_BOUNDARY_ROOT", str(tmp_path / "boundary"))
    monkeypatch.setattr(boundary, "release", fail)
    monkeypatch.setattr(sys, "argv", [
        "zurvan", "boundary", "release", "--match-id", "example",
        "--sink", "PUBLIC_ARTIFACT", "--reason", "synthetic test",
    ])
    with pytest.raises(ValueError, match="unexpected defect"):
        cli.main()


def test_help_and_version_avoid_registry_and_unrelated_imports(tmp_path):
    # Run in a fresh interpreter. Other tests import almost all of these
    # modules during collection, hiding startup regressions in this process.
    code = """
import sys
from scripts import cli

for argv in (["version"], ["search", "--help"]):
    sys.argv = ["zurvan", *argv]
    try:
        cli.main()
    except SystemExit as exc:
        assert exc.code == 0
assert not {
    "scripts.memory", "scripts.project_registry", "scripts.context_export",
    "scripts.knowledge_revision", "scripts.embed", "scripts.claim_cli",
    "scripts.rtbench.adapters",
}.intersection(sys.modules)
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=dict(
            os.environ,
            HOME=str(tmp_path),
            PYTHONPATH=str(root),
            ZURVAN_ROOT=str(tmp_path),
            ZURVAN_CONFIG_DIR=str(tmp_path / "config"),
            ZURVAN_SEARCH_DB=str(tmp_path / "search.sqlite"),
        ),
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "Zurvan Version" in result.stdout and "--hybrid" in result.stdout
    assert not (tmp_path / "config").exists()


@pytest.mark.parametrize("command", [
    ["search", "lighthouse", "--save"],
    ["remember", "--title", "title", "--body", "body"],
    ["claim", "list"],
])
def test_store_dispatch_still_runs_in_one_operation(command, monkeypatch, tmp_path):
    from scripts import knowledge_revision as kr

    operations = []

    def capture(args, project_root_override):
        operations.append(kr.active_operation())

    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(kr, "_ambient_attribution", lambda: (None, None))
    monkeypatch.setattr(cli, "_dispatch", capture)
    monkeypatch.setattr(sys, "argv", ["zurvan", *command])
    cli.main()
    assert len(operations) == 1
    assert operations[0].writer == "cli"
    assert kr.active_operation() is None


@pytest.mark.parametrize("missing, override, argv, expected, exit_code", [
    ((), "", ["version"], ["python3"], 0),
    (("python3",), "", ["search", "shore $HOME", "--json"], ["python3", "python"], 0),
    ((), "", ["version", "--unknown"], ["python3"], 2),
    ((), "", ["project", "current"], ["python3"], 1),
    (("python3",), "python3", ["version"], ["python3"], 2),
    (("python3", "python"), "", ["version"], ["python3", "python", "python3"], 2),
])
def test_launcher_retries_only_the_dependency_import(
    tmp_path, missing, override, argv, expected, exit_code,
):
    # Both names point to this test interpreter. -S simulates a fresh Python
    # without site-packages so fallback does not depend on the machine's PATH.
    root = Path(__file__).resolve().parents[1]
    launcher = tmp_path / "launcher"
    launcher.symlink_to(root / "scripts" / "zurvan")
    calls = tmp_path / "calls"
    for name in ("python3", "python"):
        shim = tmp_path / name
        flag = "-S" if name in missing else ""
        shim.write_text(
            "#!/bin/sh\n"
            'echo "${0##*/} $$" >> "$CALLS"\n'
            f'exec "$INTERPRETER" {flag} "$@"\n'
        )
        shim.chmod(0o700)

    # A file in the caller's directory must never serve as the dependency.
    (tmp_path / "yaml.py").write_text('raise AssertionError("imported from cwd")\n')
    store = tmp_path / "local store"
    (store / "wiki").mkdir(parents=True)
    (store / "wiki" / "test.md").write_text("shore $HOME\n")
    result = subprocess.run(
        [launcher, *argv],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "INTERPRETER": sys.executable,
            "CALLS": str(calls),
            "ZURVAN_ROOT": str(store),
            "ZURVAN_CONFIG_DIR": str(store / "config"),
            "ZURVAN_PYTHON": override,
        },
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == exit_code, result.stderr
    launches = [line.split() for line in calls.read_text().splitlines()]
    assert [name for name, pid in launches] == expected
    assert len({pid for name, pid in launches}) == 1
    if argv[0] == "search":
        payload = json.loads(result.stdout)
        assert payload["query"] == argv[1]
        assert payload["results"][0]["source_path"] == "wiki/test.md"
    if missing and exit_code == 2:
        assert "PyYAML" in result.stderr and "Traceback" not in result.stderr
