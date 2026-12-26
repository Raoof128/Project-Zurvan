"""The reader study must reject partial results and avoid the working store."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import bench_refresh_readers as bench


def test_nearest_rank_requires_twenty_pairs():
    assert bench.summarize(list(range(19)))["p95_ms"] is None
    assert bench.summarize(list(range(20, 0, -1))) == {
        "samples": 20,
        "median_ms": 10,
        "p95_ms": 19,
        "max_ms": 20,
    }
    with pytest.raises(ValueError):
        bench.summarize([])


@pytest.mark.parametrize(
    "revision,body", [(2, "1. wiki/a.md"), (3, "Semantic search unavailable")]
)
def test_wrong_revision_or_degradation_stops_measurement(revision, body):
    text = f"[index rev {revision} built now · ledger rev 3 · 0 writes since]\n{body}"

    class Reader:
        def request(self, *args, **kwargs):
            return {
                "result": {
                    "isError": False,
                    "content": [{"text": text}],
                    "structuredContent": {"result": text},
                }
            }

    with pytest.raises(RuntimeError):
        bench.search(Reader(), 3)


def test_measurement_ignores_inherited_store(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    binary = repo / "rust/zurvan-mcp/target/release/zurvan-mcp"
    if not binary.is_file():
        pytest.skip("needs a local Rust release binary")
    sentinel = tmp_path / "must-stay-empty"
    sentinel.mkdir()
    env = dict(
        os.environ,
        PYTHONPATH=str(repo),
        ZURVAN_ROOT=str(sentinel),
        ZURVAN_SEARCH_DB=str(sentinel / "search.sqlite"),
        ZURVAN_CONFIG_DIR=str(sentinel),
    )
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.bench_refresh_readers",
            "--baseline",
            str(binary),
            "--candidate",
            str(binary),
            "--mock",
            "--join-scans",
            "--pages",
            "4",
            "--chunks",
            "64",
            "--rounds",
            "2",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stderr
    assert not list(sentinel.iterdir())
    header, first, second, stats = map(json.loads, run.stdout.splitlines())
    assert header["candidate_join_requested"] is True
    assert header["spaces"] == [["mock", "deterministic_hash", 64]]
    assert first["revision"] == header["revision"] + 1
    assert second["revision"] == first["revision"] + 1
    assert len({record["manifest"] for record in (header, first, second)}) == 3
    for name in ("baseline", "candidate"):
        assert len(stats[name]) == 3
        assert all(row["samples"] == 2 and row["p95_ms"] is None for row in stats[name])
