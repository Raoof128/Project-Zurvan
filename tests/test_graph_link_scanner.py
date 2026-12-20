"""Graph link grammar, encounter order and visibility, using only synthetic pages."""

import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import graph_build as gb


def check_captures(text):
    assert list(gb._wiki_links(text)) == re.findall(r"\[\[(.*?)\]\]", text)
    assert list(gb._markdown_links(text)) == re.findall(r"\[.*?\]\((.*?\.md)\)", text)


@pytest.mark.parametrize(
    "text",
    [
        "[[a|b]][[a#c]][[]] [[a\nb]] [[a\rB]]",
        "[[اسم|✨]] [中](../مسیر.md) [](.md) [](a.md)[](b.md)",
        "[[[x]]] [a](bad) [b](ok.md) [broken](x.md#heading)",
        "[a](x\n.md) [x](a\r.md) [x](\u2028.md)\n[[open\n[[closed]]",
        "[x](a.MD) [](weird.md.md) [[x](a.md)]] [z](t.md)",
    ],
)
def test_link_grammar(text):
    check_captures(text)


def test_seeded_captures_match_both_legacy_expressions():
    rng = random.Random(45_513)
    parts = [
        "[",
        "]",
        "[[",
        "]]",
        "](",
        ".md)",
        ".md",
        "(",
        ")",
        "\n",
        "\r",
        "\u2028",
        " ",
        "|",
        "#",
        "اسم",
        "🔗",
        "a",
        ".",
        "md)",
    ]
    for _ in range(25_000):
        check_captures("".join(rng.choices(parts, k=rng.randrange(48))))


def test_unclosed_delimiters_do_not_hide_next_line_or_truncate_long_lines():
    text = "[" * 1_000_000 + "](" * 100_000 + "\n" + "a" * 1_000_000
    text += "[[target]] [label](../target.md)"
    assert list(gb._wiki_links(text)) == ["target"]
    assert list(gb._markdown_links(text)) == ["../target.md"]


def test_first_visible_match_across_slug_and_title_and_decision_scope():
    paths = ["wiki/first.md", "wiki/name.md", "wiki/decisions/name.md"]
    nodes = {
        gb.generate_node_id(p): gb.extract_node_data(p, "---\ntitle: name\n---") for p in paths
    }
    body = "---\nsupersedes: name\n---\n[[name|Alias]][[name#Heading]][[missing]]"
    edges = gb.extract_edges("wiki/input.md", body, nodes)
    assert [(e["to_node_id"], e["evidence"]) for e in edges] == [
        (gb.generate_node_id(paths[0]), "Wikilink: name|Alias"),
        (gb.generate_node_id(paths[0]), "Wikilink: name#Heading"),
        (gb.generate_node_id(paths[2]), "YAML supersedes"),
    ]


def test_rebuild_resolves_new_targets_and_forgets_hidden_claims(tmp_path):
    claims = tmp_path / "wiki" / "claims"
    claims.mkdir(parents=True)
    source = "SoUrCe: [a](./claims/../claims/target.md) [b](claims/target.md)"
    (claims.parent / "ref.md").write_text("[[target]]\n" + source, encoding="utf-8")
    target = claims / "target.md"
    assert gb._collect_graph(tmp_path)[1] == []
    target.write_text("---\nauthority: structured\nstatus: asserted\n---", encoding="utf-8")
    _, edges = gb._collect_graph(tmp_path)
    assert [e["evidence"] for e in edges] == [
        "Wikilink: target",
        "Markdown link",
        "Markdown link",
        source,
        source,
    ]
    target.write_text("---\nauthority: structured\nstatus: retracted\n---", encoding="utf-8")
    nodes, edges = gb._collect_graph(tmp_path)
    assert len(nodes) == 1 and not edges


def test_profile_is_aggregate_only(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    page = wiki / "private-target.md"
    page.write_text("[[private-target]] [é](private-target.md)", encoding="utf-8")
    repo = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.graph_build", "--profile"],
        env=dict(os.environ, ZURVAN_ROOT=str(tmp_path)),
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert "private-target" not in proc.stdout + proc.stderr
    report = json.loads(proc.stdout.splitlines()[-1])
    assert report["input_bytes"] == page.stat().st_size
    assert report["nodes"] == 1 and report["edges"] == 2
    for key in (
        "capture",
        "read",
        "wiki",
        "markdown",
        "resolution",
        "write",
        "validation",
        "publication",
        "total",
    ):
        assert 0 <= report["seconds"][key] <= report["seconds"]["total"]


def test_input_failure_keeps_previous_graph(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    page = wiki / "target.md"
    page.write_text("valid", encoding="utf-8")
    monkeypatch.setattr(gb, "PROJECT_ROOT", tmp_path)
    path = tmp_path / "graph.sqlite"
    gb.build_graph(str(path))
    previous = path.read_bytes()
    page.write_bytes(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        gb.build_graph(str(path))
    assert path.read_bytes() == previous
    assert not list(tmp_path.glob("graph.sqlite.building-*"))


def test_cli_forwards_profile_flag(monkeypatch):
    from scripts import cli

    calls = []
    monkeypatch.setattr(cli, "_run_script", lambda *args: calls.append(args))
    monkeypatch.setattr(sys, "argv", ["zurvan", "graph", "rebuild", "--profile"])
    cli.main()
    assert calls == [("graph_build.py", ["--profile"])]


def test_missing_input_directory_never_replaces_previous_graph(tmp_path, monkeypatch):
    db = tmp_path / "graph.sqlite"
    monkeypatch.setattr(gb, "PROJECT_ROOT", tmp_path)
    gb.build_graph(str(db))
    before = db.read_bytes()
    monkeypatch.setattr(gb, "PROJECT_ROOT", tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        gb.build_graph(str(db))
    assert db.read_bytes() == before


@pytest.mark.parametrize("relative", [True, False])
def test_launcher_keeps_code_and_store_separate(tmp_path, relative):
    """Even a broken launcher may only touch disposable directories here."""
    import shutil

    install = tmp_path / "install"
    store = tmp_path / "data only"
    shutil.copytree(
        Path(__file__).resolve().parents[1] / "scripts",
        install / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (install / "wiki").mkdir()
    (store / "wiki").mkdir(parents=True)
    (store / "wiki" / "page.md").write_text("[[page]]", encoding="utf-8")
    (store / "scripts").mkdir()
    (store / "scripts" / "graph_build.py").write_text(
        "raise AssertionError('executed a file from the store')", encoding="utf-8"
    )
    env = dict(
        os.environ,
        ZURVAN_ROOT=store.name if relative else str(store),
        ZURVAN_CONFIG_DIR=str(tmp_path / "config"),
        ZURVAN_PYTHON=sys.executable,
    )
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [install / "scripts" / "zurvan", "graph", "rebuild", "--profile"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert not (install / "data" / "graph.sqlite").exists()
    assert (store / "data" / "graph.sqlite").is_file()
    report = json.loads(proc.stdout.splitlines()[-1])
    assert (report["nodes"], report["edges"]) == (1, 1)
