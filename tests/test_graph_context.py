import sqlite3
import os
from scripts.graph_schema import setup_graph_schema
from scripts.graph_context import expand_graph_context

def test_expand_graph_context(tmp_path):
    db_path = str(tmp_path / "test_graph.sqlite")
    setup_graph_schema(db_path)
    
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO nodes (node_id, title, path, node_type) VALUES ('n1', 'Node 1', 'wiki/n1.md', 'note')")
    cursor.execute("INSERT INTO nodes (node_id, title, path, node_type) VALUES ('n2', 'Node 2', 'wiki/n2.md', 'decision')")
    cursor.execute("INSERT INTO nodes (node_id, title, path, node_type) VALUES ('n3', 'Node 3', 'wiki/n3.md', 'claim')")
    cursor.execute("INSERT INTO edges (edge_id, from_node_id, to_node_id, edge_type) VALUES ('e1', 'n1', 'n2', 'mentions')")
    cursor.execute("INSERT INTO edges (edge_id, from_node_id, to_node_id, edge_type) VALUES ('e2', 'n2', 'n3', 'derived_from')")
    conn.commit()
    conn.close()
    
    # Depth 1 from n1 should find n2
    items_d1 = expand_graph_context(['wiki/n1.md'], depth=1, db_path=db_path)
    assert len(items_d1) == 1
    assert items_d1[0]['path'] == 'wiki/n2.md'
    assert items_d1[0]['depth'] == 1
    
    # Depth 2 from n1 should find n2 and n3
    items_d2 = expand_graph_context(['wiki/n1.md'], depth=2, db_path=db_path)
    assert len(items_d2) == 2
    paths = [i['path'] for i in items_d2]
    assert 'wiki/n2.md' in paths
    assert 'wiki/n3.md' in paths
    
    # Duplicate nodes should not be in the output
    # Depth limit respected
    
def test_missing_db_handled(capsys, tmp_path):
    # Audit 2026-10-22 §2: this reader used plain `sqlite3.connect`, which
    # CREATES the file it cannot find. It must open read-only, never create,
    # and say so on stderr (stdout is the MCP JSON-RPC channel).
    db = tmp_path / "non_existent_db.sqlite"
    items = expand_graph_context(['wiki/n1.md'], depth=1, db_path=str(db))
    assert items == []
    assert not db.exists()
    captured = capsys.readouterr()
    assert "Graph index missing" in captured.err
    assert captured.out == ""


def test_expand_graph_context_opens_read_only(tmp_path, monkeypatch):
    import scripts.graph_context as gc
    db = tmp_path / "graph.sqlite"
    setup_graph_schema(str(db))
    seen = []
    real = sqlite3.connect
    monkeypatch.setattr(gc.sqlite3, "connect",
                        lambda target, *a, **k: seen.append((target, k)) or real(target, *a, **k))
    gc.expand_graph_context(["nothing"], 1, db_path=str(db))
    assert seen, "the reader opened nothing"
    target, kwargs = seen[0]
    assert target.startswith("file:") and "mode=ro" in target and kwargs.get("uri") is True


# ── IOU-4: one canonical expansion order, the one the Rust server defines ────
#
# Design §4.6 (2026-10-19) found `expand_graph_context` nondeterministic: each
# BFS frontier was `list(set_of_str)`, ordered by PYTHONHASHSEED, which is
# random per process. The set of nodes reached never changed, but WHICH frontier
# node got credit for reaching one did — so for a node reachable two ways,
# `relation` read `incoming:` in one process and `outgoing:` in the next, and
# ties in the final sort kept that arbitrary order. The Rust port defined the
# canonical order (rust/zurvan-mcp/src/graph.rs `expand`); Python now follows
# it exactly, so parity no longer needs order-normalised comparison.

def _graph(tmp_path, nodes, edges):
    db = str(tmp_path / "g.sqlite")
    setup_graph_schema(db)
    conn = sqlite3.connect(db)
    conn.executemany("INSERT INTO nodes (node_id, title, path, node_type) VALUES (?,?,?,?)", nodes)
    conn.executemany("INSERT INTO edges (edge_id, from_node_id, to_node_id, edge_type) VALUES (?,?,?,?)",
                     [(f"e{i}", *e) for i, e in enumerate(edges)])
    conn.commit()
    conn.close()
    return db


_CONTESTED = (
    # seeds `b` and `a`; `x` is reachable from BOTH: outgoing from `a`,
    # incoming to `b`. Canonical: frontier in node_id order, so `a` wins.
    [("a", "A", "wiki/a.md", "note"), ("b", "B", "wiki/b.md", "note"),
     ("x", "X", "wiki/x.md", "decision")] +
    [(f"m{i:02d}", f"M{i:02d}", f"wiki/m{i:02d}.md", "claim") for i in range(12)],
    [("x", "b", "derived_from"), ("a", "x", "mentions")] +
    [("ab"[i % 2], f"m{i:02d}", "mentions") for i in range(12)],
)


def test_expansion_is_identical_in_every_process(tmp_path):
    """Run it under ten hash seeds; one answer. Measured before the fix: the
    hub node at depth 2 moved a line between two seeds (design §4.6)."""
    import json
    import subprocess
    import sys
    db = _graph(tmp_path, *_CONTESTED)
    code = ("import json,sys; from scripts.graph_context import expand_graph_context as e; "
            f"print(json.dumps(e(['wiki/b.md','wiki/a.md'], depth=2, db_path={db!r})))")
    outputs = set()
    for seed in range(10):
        env = {**__import__("os").environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": "."}
        out = subprocess.run([sys.executable, "-c", code], env=env,
                             capture_output=True, text=True, check=True).stdout
        outputs.add(out)
    assert len(outputs) == 1, f"{len(outputs)} different expansions across 10 hash seeds"
    x = next(i for i in json.loads(outputs.pop()) if i["path"] == "wiki/x.md")
    assert x["relation"] == "outgoing:mentions" and x["source_id"] == "a", x


def test_equal_titles_are_ordered_by_path_not_by_discovery(tmp_path):
    """Rust breaks a (depth, type, title) tie on `path`. Python left it to the
    order SQLite happened to return edges in."""
    db = _graph(tmp_path,
                [("a", "A", "wiki/a.md", "note"),
                 ("n1", "Same", "wiki/z.md", "claim"), ("n9", "Same", "wiki/b.md", "claim")],
                [("a", "n1", "mentions"), ("a", "n9", "mentions")])

    items = expand_graph_context(["wiki/a.md"], depth=1, db_path=db)

    assert [i["path"] for i in items] == ["wiki/b.md", "wiki/z.md"]


def test_a_node_without_a_title_does_not_crash_the_sort(tmp_path):
    """`sort(key=(depth, rank, title))` raises TypeError comparing None with a
    str. Rust orders a missing title FIRST (Option: None < Some)."""
    db = _graph(tmp_path,
                [("a", "A", "wiki/a.md", "note"),
                 ("n1", "Titled", "wiki/t.md", "claim"), ("n2", None, "wiki/u.md", "claim")],
                [("a", "n1", "mentions"), ("a", "n2", "mentions")])

    items = expand_graph_context(["wiki/a.md"], depth=1, db_path=db)

    assert [i["path"] for i in items] == ["wiki/u.md", "wiki/t.md"]
