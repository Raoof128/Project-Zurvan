"""Paired, opt-in Package D stdio measurements on newly generated data only.

The two groups stay open across the same edits. Alternate the first group
because the second can benefit from filesystem caching. Report the slowest
reader in each group for each of the first three calls after publication.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import queue
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path

from scripts import knowledge_revision as ledger
from scripts.mcp_parity import Peer
from scripts.mcp_planner_parity import environment

PROTOCOL = "2025-11-25"


def binary_digest(path: Path) -> str:
    # Python 3.10 has no hashlib.file_digest. Stream large release binaries.
    digest = hashlib.sha256()
    with path.open("rb") as binary:
        for block in iter(lambda: binary.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def summarize(samples: list[float]) -> dict:
    ordered = sorted(samples)
    if not ordered:
        raise ValueError("at least one observation required")
    n = len(ordered)
    return {
        "samples": n,
        "median_ms": ordered[math.ceil(n / 2) - 1],
        "p95_ms": ordered[math.ceil(n * 0.95) - 1] if n >= 20 else None,
        "max_ms": ordered[-1],
    }


def refresh(root: Path, env: dict, revision: int) -> None:
    subprocess.run(
        [sys.executable, "-m", "scripts.auto_refresh", "once"],
        cwd=root,
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=1800,
    )
    status = json.loads((root / "data/.refresh.json").read_bytes())
    if status.get("state") != "current" or status.get("revision") != revision:
        raise RuntimeError(
            "worker did not publish both indexes at the requested revision"
        )


def search(peer: Peer, revision: int) -> tuple[float, str]:
    started = time.perf_counter_ns()
    response = peer.request(
        "tools/call",
        {
            "name": "zurvan_search",
            "arguments": {"query": "orchard parcel43", "hybrid": True, "limit": 10},
        },
        timeout=120,
    )
    elapsed = round((time.perf_counter_ns() - started) / 1e6, 3)
    result = response.get("result", {})
    text = result.get("structuredContent", {}).get("result", "")
    stamp, _, body = text.partition("\n")
    if (
        result.get("isError") is not False
        or not stamp.startswith(f"[index rev {revision} ")
        or f"ledger rev {revision} · 0 writes since" not in stamp
        or "INVALID" in stamp
        or not body.startswith("1. wiki/")
        or result.get("content", [{}])[0].get("text") != text
    ):
        raise RuntimeError("search failed, degraded or served an unexpected generation")
    return elapsed, hashlib.sha256(
        json.dumps(result, sort_keys=True).encode()
    ).hexdigest()


def measure(args: argparse.Namespace) -> None:
    binaries = {
        key: getattr(args, key).resolve(strict=True)
        for key in ("baseline", "candidate")
    }
    records = []
    with (
        tempfile.TemporaryDirectory(prefix="zurvan-readers-") as tmp,
        ExitStack() as stack,
    ):
        # No input directory or registry is accepted, even via inherited environment.
        root = Path(tmp).resolve() / "generated"
        for subdir in ("home", "wiki", "data"):
            (root / subdir).mkdir(parents=True)
        for i in range(args.pages):
            lines = [
                f"# Entry {n}\n\nmarker{n} zone{n % 127} orchard parcel{n % 19001}"
                for n in range(i, args.chunks, args.pages)
            ]
            (root / f"wiki/p{i}.md").write_text("\n\n".join(lines), encoding="utf-8")
        env = environment(root, mock=args.mock)
        env["TOKIO_WORKER_THREADS"] = "1"
        ledger.ensure_schema(root)
        ledger.bootstrap(root, actor="qa")
        initial = ledger.current(root)
        refresh(root, env, initial.revision)
        with closing(
            sqlite3.connect(
                (root / "data/search.sqlite").as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            spaces = db.execute(
                "SELECT provider, model, COUNT(*) FROM embeddings GROUP BY provider, model"
            ).fetchall()
        if (
            len(spaces) != 1
            or spaces[0][0] != env["ZURVAN_EMBED_PROVIDER"]
            or spaces[0][2] != args.chunks
        ):
            raise RuntimeError("unexpected embedding space or row count")
        print(
            json.dumps(
                {
                    "manifest": initial.manifest_digest,
                    "revision": initial.revision,
                    "spaces": spaces,
                    "pages": args.pages,
                    "readers_per_group": args.readers,
                    "candidate_join_requested": args.join_scans,
                    "protocol": PROTOCOL,
                    "rounds": args.rounds,
                    "platform": platform.platform(),
                    "sqlite_builder": sqlite3.sqlite_version,
                    "binaries": {
                        key: binary_digest(path) for key, path in binaries.items()
                    },
                }
            ),
            flush=True,
        )
        candidate_env = env.copy()
        if args.join_scans:
            candidate_env["ZURVAN_MCP_JOIN_SCANS"] = "1"
        clients = {
            name: [
                stack.enter_context(
                    closing(
                        Peer(
                            shlex.quote(str(path)),
                            candidate_env if name == "candidate" else env,
                            PROTOCOL,
                            cwd=root,
                        )
                    )
                )
                for _ in range(args.readers)
            ]
            for name, path in binaries.items()
        }
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=args.readers))

        def group(name: str, revision: int, hashes: set[str]) -> float:
            responses = list(
                pool.map(lambda peer: search(peer, revision), clients[name])
            )
            hashes.update(digest for _, digest in responses)
            if len(hashes) != 1:
                raise RuntimeError(
                    "response mismatch between readers, binaries or repeated calls"
                )
            return max(ms for ms, _ in responses)

        warmup = set()
        for name in binaries:
            group(name, initial.revision, warmup)
        for i in range(args.rounds):
            page = root / f"wiki/p{i % args.pages}.md"
            started = time.perf_counter_ns()
            with ledger.operation(writer="qa", root=root):
                token = ledger.plan_write(page, root)
                page.write_text(
                    page.read_text(encoding="utf-8") + f" edition{i}", encoding="utf-8"
                )
                ledger.complete_write(token, page, root)
            rev = ledger.current(root)
            if rev.revision != initial.revision + i + 1 or rev.state != ledger.CLEAN:
                raise RuntimeError("unexpected corpus mutation")
            refresh(root, env, rev.revision)
            row = {
                "revision": rev.revision,
                "manifest": rev.manifest_digest,
                "write_to_both_ms": round((time.perf_counter_ns() - started) / 1e6, 3),
            }
            hashes = set()
            for name in list(binaries)[:: (-1) ** i]:
                row[name] = [group(name, rev.revision, hashes) for _ in range(3)]
            row["response_digest"] = hashes.pop()
            print(json.dumps(row), flush=True)
            records.append(row)
    print(
        json.dumps(
            {
                name: [summarize([r[name][i] for r in records]) for i in range(3)]
                for name in binaries
            }
        )
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate"):
        p.add_argument(f"--{name}", type=Path, required=True)
    p.add_argument("--pages", type=int, default=16)
    p.add_argument("--chunks", type=int, default=256)
    p.add_argument("--readers", type=int, choices=(1, 4, 16), default=1)
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument(
        "--join-scans",
        action="store_true",
        help="Request shared in-flight macOS scans on the candidate only.",
    )
    p.add_argument(
        "--mock",
        action="store_true",
        help="Use deterministic vectors for mechanics only.",
    )
    a = p.parse_args()
    if not 1 <= a.pages <= min(20000, a.chunks) or not 1 <= a.chunks <= min(
        600000, a.pages * 100
    ):
        p.error("expected 1–20000 pages, 1–100 chunks per page, 600000 chunks maximum")
    if not 1 <= a.rounds <= 100:
        p.error("expected 1–100 rounds")
    try:
        measure(a)
    except (
        OSError,
        ValueError,
        RuntimeError,
        sqlite3.Error,
        subprocess.SubprocessError,
        ledger.LedgerError,
        queue.Empty,
        EOFError,
    ) as error:
        print(
            f"Reader comparison stopped ({type(error).__name__}): {error}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
