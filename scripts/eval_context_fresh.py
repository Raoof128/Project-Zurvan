"""Measure fresh synthetic Z4 cases under both citation formats, offline.

Run python -m scripts.eval_context_fresh --tokenizer PATH. The JSON includes
all paired outcomes. Exit 0 means a pass, 1 a measured miss and 2 an invalid
measurement. The only store ever created is a new temporary directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from scripts import eval_context_compiler as study

FIXTURE = (
    Path(__file__).resolve().parents[1] / "tests/fixtures/context_quality_textiles.json"
)
FIXTURE_SHA = "89bbda942f711b78adbafc1624d84091c3f86be3f9cdbe3e29cd7ec3cc5379d8"
LEVELS = ("tight", "roomy")


def _fixture() -> dict:
    data = FIXTURE.read_bytes()
    if hashlib.sha256(data).hexdigest() != FIXTURE_SHA:
        raise ValueError("fresh fixture changed")
    return json.loads(data)


def _by_case(spec: dict, rows: list[dict]) -> dict:
    expected = {
        (name, level): (len(wanted), budget)
        for name, _, wanted in spec["cases"]
        for level, budget in zip(
            LEVELS,
            spec["multi_budgets" if name.startswith("multi-") else "ordinary_budgets"],
            strict=True,
        )
    }
    actual = {(row["case"], row["level"]): row for row in rows}
    if len(actual) != len(rows) or actual.keys() != expected.keys():
        raise ValueError("missing, extra or repeated observation")
    for key, (count, budget) in expected.items():
        row = actual[key]
        if (row["targets"], row["budget"]) != (count, budget):
            raise ValueError("wrong target count or budget")
    return actual


def _changes(keys: list, before: dict, after: dict, prior_arm: str) -> dict:
    changes = {"wins": [], "losses": []}
    for key in keys:
        prior = before[key][prior_arm]["complete"]
        now = after[key]["compiler"]["complete"]
        if prior != now:
            changes["wins" if now else "losses"].append(key[0])
    return changes


def _compare(spec: dict, full: dict, compact: dict) -> dict:
    """Reject unequal measurements before comparing the predeclared gates."""
    if full["unchanged_eval_search"] != compact["unchanged_eval_search"]:
        raise ValueError("hybrid ranking changed across formats")
    old = _by_case(spec, full["rows"])
    new = _by_case(spec, compact["rows"])
    if any(row["route"] != new[key]["route"] for key, row in old.items()):
        raise ValueError("routing changed across formats")
    summary = study._summarize(compact["rows"])
    levels = {}
    for level in LEVELS:
        keys = [key for key in old if key[1] == level]
        planner = _changes(keys, new, new, "baseline")
        ids = _changes(keys, old, new, "compiler")
        levels[level] = {
            "vs_compact_planner": planner,
            "vs_full_compiler": ids,
            "pass": summary[level]["pass"] and len(ids["wins"]) >= len(ids["losses"]),
        }
    return levels


def _measure(root: Path, spec: dict, path: Path, report: dict) -> None:
    # Path-sensitive imports must follow isolation. The environment is set
    # before importing either Torch or the store and registry modules.
    import torch
    from tokenizers import Tokenizer

    from scripts import config, context_compiler as cc, knowledge_revision as ledger
    from scripts.request_context import for_home

    if (
        config.PROJECT_ROOT != root
        or config.get_search_db_path() != root / "data/search.sqlite"
    ):
        raise ValueError("store override did not take effect")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.no_padding()
    tokenizer.no_truncation()
    target = cc.Target(
        spec["model"],
        path,
        spec["context_limit"],
        spec["ordinary_budgets"][1],
        spec["reserved_system"],
        spec["reserved_output"],
    )
    for directory in ("data", "wiki/claims", "wiki/sources"):
        (root / directory).mkdir(parents=True)
    for name, text in spec["pages"].items():
        page = root / name
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_bytes(text.encode())
    ledger.bootstrap(root, actor="qa")
    ctx = for_home("fresh-evidence-check", root)
    report["generation"] = study._publish(root)
    db = root / "data/search.sqlite"
    for format_name, compact in (("full", False), ("compact", True)):
        report[format_name] = study._ordinary(
            root, spec, ctx, target, tokenizer, compact
        )
        if (
            hashlib.sha256(db.read_bytes()).hexdigest()
            != report["generation"]["index_sha256"]
        ):
            raise ValueError("index changed across formats")
    report["comparison"] = _compare(spec, report["full"], report["compact"])
    # Lifecycle mutations come last, so no control can alter a scored input.
    report.update(
        study._lifecycle(root, spec["lifecycle"], ctx, target, tokenizer, True)
    )
    report["pass"] = all(
        result["pass"] for result in report["comparison"].values()
    ) and all(control["pass"] for control in report["controls"].values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer", required=True, type=Path)
    args = parser.parse_args()
    report = {"fixture_sha256": FIXTURE_SHA}
    try:
        spec = _fixture()
        if (
            hashlib.sha256(args.tokenizer.read_bytes()).hexdigest()
            != spec["tokenizer_sha256"]
        ):
            raise ValueError("tokenizer mismatch")
        report["tokenizer_sha256"] = spec["tokenizer_sha256"]
        report["code"] = {
            name: hashlib.sha256(
                Path(__file__).with_name(name).read_bytes()
            ).hexdigest()
            for name in (
                "eval_context_fresh.py",
                "eval_context_compiler.py",
                "context_compiler.py",
                "query_planner.py",
            )
        }
        with tempfile.TemporaryDirectory(prefix="z4-textiles-") as directory:
            root = Path(directory).resolve()
            os.environ.update(
                ZURVAN_ROOT=str(root),
                ZURVAN_CONFIG_DIR=str(root / "config"),
                ZURVAN_SEARCH_DB=str(root / "data/search.sqlite"),
                ZURVAN_EMBED_PROVIDER="sentence_transformers",
                ZURVAN_EMBED_MODEL=spec["embedding"],
                HF_HUB_OFFLINE="1",
                HF_HUB_DISABLE_TELEMETRY="1",
                TRANSFORMERS_OFFLINE="1",
                USE_TF="0",
                USE_FLAX="0",
                TOKENIZERS_PARALLELISM="false",
                OPENBLAS_NUM_THREADS="1",
                VECLIB_MAXIMUM_THREADS="1",
                OMP_NUM_THREADS="1",
                MKL_NUM_THREADS="1",
                RAYON_NUM_THREADS="1",
            )
            _measure(root, spec, args.tokenizer, report)
    except Exception as exc:
        report["invalid"] = type(exc).__name__
        print(f"Invalid fresh comparison: {exc}", file=sys.stderr)
        print(json.dumps(report, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
