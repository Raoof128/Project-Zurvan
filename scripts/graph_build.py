"""Build a graph from the visible pages of a single corpus snapshot."""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from time import perf_counter
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.claim_visibility import page_is_hidden
from scripts.config import PROJECT_ROOT
from scripts.filename_utils import sanitize_filename
from scripts.graph_schema import DB_PATH, setup_graph_schema


@dataclass
class GraphProfile:
    """Per-build aggregate measurements. Never retain a path or page text."""

    input_bytes: int = 0
    seconds: dict[str, float] = field(
        default_factory=lambda: {
            "capture": 0.0,
            "read": 0.0,
            "wiki": 0.0,
            "markdown": 0.0,
            "resolution": 0.0,
            "write": 0.0,
            "validation": 0.0,
            "publication": 0.0,
        }
    )

    def measure_links(self, kind: str, links: Iterator[str]) -> Iterator[str]:
        # Pause the scanner clock while the consumer resolves each link.
        start = perf_counter()
        for link in links:
            self.seconds[kind] += perf_counter() - start
            yield link
            start = perf_counter()
        self.seconds[kind] += perf_counter() - start


class _Targets:
    """One index per build, constructed only after filtering claim visibility."""

    def __init__(self, nodes: Dict[str, Dict]) -> None:
        self.wiki: dict[str, str] = {}
        self.decisions: dict[str, str] = {}
        for node in nodes.values():
            path = node["path"]
            # A title can precede another page's matching slug. The original
            # linear scan picked the first node matching either field.
            self.wiki.setdefault(node["slug"], path)
            self.wiki.setdefault(node["title"], path)
            if path.startswith("wiki/decisions/"):
                self.decisions.setdefault(node["slug"], path)


def generate_node_id(path: str) -> str:
    return hashlib.sha256(path.encode('utf-8')).hexdigest()


def get_file_content(path: str, root=None) -> str:
    # Node identity is kept relative (e.g. "wiki/foo.md") but content is read
    # from an absolute location so building is CWD-independent.
    abs_path = (
        path
        if os.path.isabs(path)
        else os.path.join(str(root) if root is not None else PROJECT_ROOT, path)
    )
    with open(abs_path, 'r', encoding='utf-8') as f:
        return f.read()


def parse_frontmatter(content: str) -> Tuple[Dict[str, str], str]:
    frontmatter = {}
    body = content
    if content.startswith('---'):
        parts = content.split('---', 2)
        if len(parts) >= 3:
            fm_text = parts[1]
            body = parts[2]
            for line in fm_text.splitlines():
                if line.lstrip().startswith('- '):
                    continue  # a list item ("client: acme" tag), never a key
                if ':' in line:
                    k, v = line.split(':', 1)
                    frontmatter[k.strip()] = v.strip().strip('"').strip("'")
    return frontmatter, body


def extract_node_data(path: str, content: str) -> Dict[str, str]:
    fm, _ = parse_frontmatter(content)

    # Determine type
    node_type = fm.get('type')
    if not node_type:
        if 'claims/' in path:
            node_type = 'claim'
        elif 'concepts/' in path:
            node_type = 'concept'
        elif 'decisions/' in path:
            node_type = 'decision'
        elif 'entities/' in path:
            node_type = 'entity'
        elif 'syntheses/' in path:
            node_type = 'synthesis'
        elif 'summaries/' in path:
            node_type = 'summary'
        elif 'sources/' in path:
            node_type = 'source'
        elif path.startswith('docs/'):
            node_type = 'doc'
        else:
            node_type = 'note'

    title = fm.get('title')
    if not title:
        title = os.path.basename(path).replace('.md', '')

    tags = fm.get('tags', '')

    return {
        'node_id': generate_node_id(path),
        'node_type': node_type,
        'title': title,
        'path': path,
        'slug': os.path.basename(path).replace('.md', ''),
        'content_hash': hashlib.sha256(content.encode()).hexdigest(),
        'tags': tags,
        'created_at': fm.get('created_at', datetime.now().isoformat()),
        'updated_at': fm.get('updated_at', datetime.now().isoformat()),
    }


def _link_captures(text: str, opener: str, closer: str, *, markdown: bool) -> Iterator[str]:
    """Match the original lazy expressions without retrying a failed suffix.

    Only LF stops a regex dot. Cache that boundary across matches on the
    same line, including a long line containing many adjacent links.
    """
    pos = line_end = 0
    while (start := text.find(opener, pos)) != -1:
        if start >= line_end:
            line_end = text.find("\n", start)
            if line_end == -1:
                line_end = len(text)
        capture = start + len(opener)
        if markdown:
            sep = text.find("](", capture, line_end)
            if sep == -1:
                pos = line_end + 1
                continue
            capture = sep + 2
        end = text.find(closer, capture, line_end)
        if end == -1:
            # No later opener on this line can have a closer either.
            pos = line_end + 1
            continue
        pos = end + len(closer)
        # Markdown includes the .md suffix in the captured destination.
        stop = pos - 1 if markdown else end
        yield text[capture:stop]


def _wiki_links(text: str) -> Iterator[str]:
    return _link_captures(text, "[[", "]]", markdown=False)


def _markdown_links(text: str) -> Iterator[str]:
    return _link_captures(text, "[", ".md)", markdown=True)


def extract_edges(
    path: str,
    content: str,
    nodes_dict: Dict[str, Dict],
    *,
    targets: _Targets | None = None,
    profile: GraphProfile | None = None,
) -> List[Dict]:
    if targets is None:
        targets = _Targets(nodes_dict)
    directory = os.path.dirname(path)

    def markdown(text: str) -> Iterator[str]:
        links = _markdown_links(text)
        return profile.measure_links("markdown", links) if profile else links

    edges = []
    fm, body = parse_frontmatter(content)
    from_node_id = generate_node_id(path)

    # Helper to add edge
    def add_edge(to_path: str, edge_type: str, evidence: str = ""):
        to_node_id = generate_node_id(to_path)
        if to_node_id in nodes_dict:
            edges.append(
                {
                    'edge_id': str(uuid.uuid4()),
                    'from_node_id': from_node_id,
                    'to_node_id': to_node_id,
                    'edge_type': edge_type,
                    'evidence': evidence,
                    'source_path': path,
                    'created_at': datetime.now().isoformat(),
                }
            )

    # 1. Wikilinks [[example]], including Obsidian's [[target|alias]] and
    # [[target#heading]] forms — the alias/heading are stripped before matching
    # so an aliased link an Obsidian user writes still resolves to its node.
    wikilinks = _wiki_links(body)
    if profile:
        wikilinks = profile.measure_links("wiki", wikilinks)
    for wl in wikilinks:
        target = wl.split('|', 1)[0].split('#', 1)[0].strip()
        if not target:
            continue
        target_path = targets.wiki.get(target)
        if target_path:
            add_edge(target_path, 'mentions', f'Wikilink: {wl}')

    # 2. Markdown links
    for link in markdown(body):
        add_edge(os.path.normpath(os.path.join(directory, link)), "mentions", "Markdown link")

    # 3. YAML fields
    if 'source' in fm:
        add_edge(f"wiki/sources/{fm['source']}", 'derived_from', 'YAML source')
    if 'source_path' in fm:
        add_edge(fm['source_path'], 'derived_from', 'YAML source_path')
    # Extraction pages (claims, summaries) name their source by `source_file`, the ingested
    # file's basename; ingest names the source page by that basename's sanitised stem.
    # `source_id` is content-identified since audit F1 (`<stem>-<hash12>`), so it only
    # resolves for pages written before F1. Link through whichever resolves, once.
    source_targets = []
    if 'source_file' in fm:
        stem = sanitize_filename(os.path.splitext(os.path.basename(fm['source_file']))[0])
        source_targets.append(f"wiki/sources/{stem}.md")
    if 'source_id' in fm:
        source_targets.append(f"wiki/sources/{fm['source_id']}.md")
    for target in dict.fromkeys(source_targets):
        add_edge(target, 'derived_from', 'YAML source_file/source_id')
    # IOU-Z2-2: a decision names the decisions it replaced, by slug.
    if 'supersedes' in fm:
        for slug in [
            x.strip().strip('"').strip("'") for x in str(fm['supersedes']).strip('"').split(',')
        ]:
            if slug and slug in targets.decisions:
                add_edge(targets.decisions[slug], "supersedes", "YAML supersedes")

    # Source lines also produce derived_from edges, after all mentions.
    for line in body.splitlines():
        if line[:7].lower() == "source:":
            for link in markdown(line):
                add_edge(os.path.normpath(os.path.join(directory, link)), "derived_from", line)

    return edges


def _abort_walk(error: OSError) -> None:
    # os.walk otherwise treats an unreadable directory as an empty one.
    raise error


def visible_graph_paths(source_root=None) -> list[str]:
    """Use one scope and traversal order for freshness and construction."""
    target_dirs = ['wiki', 'docs']
    target_files = ['AGENTS.md', 'CHANGELOG.md', 'README.md']
    # 'traces' holds derived, self-referential trace replay mirrors — the search
    # chunker excludes them for the same reason, so keep them out of the graph too.
    exclude_dirs = ['raw', 'data', '.git', '__pycache__', 'traces']

    paths_to_process = []

    base = str(source_root) if source_root is not None else PROJECT_ROOT
    for root, dirs, files in os.walk(base, onerror=_abort_walk):
        dirs[:] = [d for d in dirs if d not in exclude_dirs and not d.startswith('.')]
        rel_root = os.path.relpath(root, base)
        if rel_root == ".":
            # Prune before descent without changing the directory encounter order.
            dirs[:] = [d for d in dirs if d in target_dirs]

        for file in files:
            if file.endswith('.md'):
                # Node identity stays relative to the repo root so node_ids
                # remain stable no matter where the process is launched from.
                filepath = (
                    os.path.normpath(os.path.join(rel_root, file)) if rel_root != "." else file
                )
                # Skip if it's in root and not in target_files
                if os.path.dirname(filepath) == "" and file not in target_files:
                    continue
                if page_is_hidden(base, filepath):  # Z2 §7.5a: non-current claim
                    continue
                paths_to_process.append(filepath)
    return paths_to_process


def _collect_graph(
    source_root=None,
    *,
    profile: GraphProfile | None = None,
) -> tuple[dict[str, Dict], list[Dict]]:
    """Collect visible nodes in discovery order, then resolve their edges."""
    nodes_dict = {}
    base = str(source_root) if source_root is not None else PROJECT_ROOT
    paths_to_process = visible_graph_paths(base)

    def read_page(path: str) -> str:
        if not profile:
            return get_file_content(path, root=base)
        start = perf_counter()
        text = get_file_content(path, root=base)
        profile.seconds["read"] += perf_counter() - start
        return text

    # Never stamp a partially read graph as a complete revision. The caller
    # discards the sibling build and preserves the previous graph on failure.
    for path in paths_to_process:
        content = read_page(path)
        if profile:
            profile.input_bytes += len(content.encode("utf-8"))
        node = extract_node_data(path, content)
        nodes_dict[node["node_id"]] = node

    # Pass 2: reuse the same ordered lookup, without holding page bodies in RAM.
    start = perf_counter()
    targets = _Targets(nodes_dict)
    edges_list = []
    read_before_edges = profile.seconds["read"] if profile else 0.0
    for path in paths_to_process:
        content = read_page(path)
        edges_list.extend(
            extract_edges(path, content, nodes_dict, targets=targets, profile=profile)
        )
    if profile:
        times = profile.seconds
        times["resolution"] = (
            perf_counter()
            - start
            - (times["read"] - read_before_edges)
            - times["wiki"]
            - times["markdown"]
        )

    return nodes_dict, edges_list


def _write_graph(build_path, nodes_dict, edges_list, stamp=None) -> None:
    from datetime import timezone
    from scripts.graph_schema import GRAPH_SCHEMA_VERSION

    setup_graph_schema(build_path)
    conn = sqlite3.connect(build_path)
    try:
        cursor = conn.cursor()
        for n in nodes_dict.values():
            cursor.execute(
                """
                INSERT INTO nodes (node_id, node_type, title, path, slug, content_hash, tags, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    n['node_id'],
                    n['node_type'],
                    n['title'],
                    n['path'],
                    n['slug'],
                    n['content_hash'],
                    n['tags'],
                    n['created_at'],
                    n['updated_at'],
                ),
            )
        for e in edges_list:
            cursor.execute(
                """
                INSERT INTO edges (edge_id, from_node_id, to_node_id, edge_type, evidence, source_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    e['edge_id'],
                    e['from_node_id'],
                    e['to_node_id'],
                    e['edge_type'],
                    e['evidence'],
                    e['source_path'],
                    e['created_at'],
                ),
            )
        cursor.executemany(
            "INSERT INTO graph_meta (key, value) VALUES (?, ?)",
            [
                ("schema_version", str(GRAPH_SCHEMA_VERSION)),
                ("graph_generation_id", uuid.uuid4().hex),
                ("built_at", datetime.now(timezone.utc).isoformat()),
                ("node_count", str(len(nodes_dict))),
                ("edge_count", str(len(edges_list))),
            ]
            + sorted((stamp or {}).items()),
        )
        conn.commit()
    finally:
        conn.close()


def build_graph(
    db_path: str = DB_PATH,
    snapshot=None,
    *,
    profile: GraphProfile | None = None,
) -> None:
    """Build the graph beside the canonical file and publish it atomically.

    Until 2026-09-28 this DELETEd and re-INSERTed into the canonical file, so
    a reader mid-build saw a partial graph and a hardlink to it was illegal.
    """
    from scripts import sqlite_publish as sp

    started = perf_counter()
    if profile and "total" in profile.seconds:
        raise ValueError("Use a new GraphProfile for each build")
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    with sp.writer(db_path, "graph", snapshot):
        _build_locked(db_path, snapshot, profile, started)


def _build_locked(db_path, snapshot, profile, started):
    from scripts import sqlite_publish as sp

    live = sp.sweep_abandoned_builds(db_path)
    if live:
        raise RuntimeError(
            f"another graph build is already running (pid {sorted(live)}) for "
            f"{os.path.basename(db_path)}. Wait for it, or kill it and remove "
            "its .building-<pid> file."
        )
    build_path = sp.build_path_for(db_path)
    sp.discard_build(build_path)
    try:
        # Other builders detect us by this file. Claim it before collection
        # so a second builder cannot pass the sweep while we read the corpus.
        open(build_path, "xb").close()
        root = snapshot.path if snapshot is not None else None
        if profile:
            nodes_dict, edges_list = _collect_graph(root, profile=profile)
        else:
            nodes_dict, edges_list = _collect_graph(root)
        write_start = perf_counter()
        _write_graph(
            build_path,
            nodes_dict,
            edges_list,
            stamp=snapshot.stamp() if snapshot is not None else None,
        )
        if profile:
            profile.seconds["write"] = perf_counter() - write_start
            sp.publish(build_path, db_path, integrity=True, timings=profile.seconds)
            profile.seconds["total"] = profile.seconds["capture"] + (perf_counter() - started)
        else:
            sp.publish(build_path, db_path, integrity=True)
    finally:
        sp.discard_build(build_path)  # absent after a successful replace

    print("Graph built successfully.")
    print(f"Nodes: {len(nodes_dict)}")
    print(f"Edges: {len(edges_list)}")

    if profile:
        print(
            json.dumps(
                {
                    "input_bytes": profile.input_bytes,
                    "nodes": len(nodes_dict),
                    "edges": len(edges_list),
                    "seconds": profile.seconds,
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    from scripts.build_snapshot import inputs_for_rebuild

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", action="store_true", help="Print aggregate stage timings")
    metrics = GraphProfile() if parser.parse_args().profile else None
    start = perf_counter()
    with inputs_for_rebuild(purpose="rebuild_graph") as bs:
        if metrics:
            metrics.seconds["capture"] = perf_counter() - start
        build_graph(snapshot=bs, profile=metrics)
