"""Replay the pinned, synthetic Z4 comparison. No external store or query input.

Run python -m scripts.eval_context_compiler --tokenizer PATH with local MiniLM
weights. Exit 0 means all declared criteria passed, 1 means a measured miss,
and 2 indicates an invalid run. Only the JSON report goes to stdout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/context_quality_v1.json"
FIXTURE_SHA = "ddad0acdc877fad47b2f4936eb8a0dd7c394ec117302e80c304761110b3df7b5"


def _require(condition: bool, error: str) -> None:
    if not condition:
        raise ValueError(error)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fixture() -> dict:
    data = FIXTURE.read_bytes()
    _require(_sha(data) == FIXTURE_SHA, "study definition changed")
    return json.loads(data)


def _publish(root: Path) -> dict:
    from scripts.build_snapshot import capture_build_inputs
    from scripts.rebuild_search_index import rebuild_search_index, read_index_meta

    db = root / "data/search.sqlite"
    with capture_build_inputs(root, wait_s=3) as snap, redirect_stdout(sys.stderr):
        rebuild_search_index(str(db), snapshot=snap, path_index=True)
    meta = read_index_meta(db)
    identity = json.loads(meta["embedding_identity"])
    _require(
        (identity["provider"], identity["model"], identity["dimension"])
        == ("sentence_transformers", "all-MiniLM-L6-v2", 384),
        "wrong embedding space",
    )
    return {
        "revision": snap.revision,
        "manifest": snap.manifest_digest,
        "index_sha256": _sha(db.read_bytes()),
        "embedding": identity,
    }


def _baseline(root, ctx, topic, target, tokenizer, limit, cap, compact_ids=False):
    """The same normalized citations in unmodified Z3 order, without RRF."""
    from scripts import context_compiler as cc
    from scripts.direct_resolver import view_for_store
    from scripts.query_planner import plan_search
    from scripts.request_context import open_store

    view = view_for_store(open_store(ctx, "home", root))
    plan = plan_search(ctx, topic, view=view, hide_root=root, limit=limit)
    _require(plan.status == "ok", "baseline planner did not complete")
    resolver = cc._Sources(root, ctx, "home")
    counts = Counter()
    kept = {}
    evidence = ""
    for row in plan.results:
        # Ordinary pages only. The fixture has no overlapping spans.
        item = resolver.candidate(row)
        if item.candidate_id in kept or counts[item.source_path] >= cap:
            continue
        ref = f"E{len(kept) + 1}" if compact_ids else None
        rendered = item.render(reference=ref)
        proposed = "[" + ",".join([*kept.values(), rendered]) + "]"
        if len(tokenizer.encode(proposed, add_special_tokens=False).ids) <= target.available():
            evidence = proposed
            kept[item.candidate_id] = rendered
            counts[item.source_path] += 1
    resolver.recheck()
    return evidence


def _verify(text, pages, tokenizer, budget, claim_id=None, claim_text=None):
    """Independent check against the authored input, never the indexed copy."""
    length = len(tokenizer.encode(text, add_special_tokens=False).ids)
    _require(length <= budget, "overflow")
    rows = json.loads(text) if text else []
    spans = []
    seen = set()
    for row in rows:
        path = row["source_path"]
        _require(path in pages and row["project"] == "home", "scope")
        raw = pages[path].encode()
        _require(_sha(raw) == row["sha256"], "hash")
        source = pages[path].replace("\r\n", "\n").replace("\r", "\n")
        claims = row.get("claims", [])
        _require([c["claim_id"] for c in claims] == ([claim_id] if claim_id else []), "claim")
        for claim in claims:
            _require(
                claim["rev"] == 1
                and claim["status"] == "asserted"
                and claim["text"] == claim_text
                and claim["page"] == f"wiki/claims/{claim_id}.md",
                "claim state",
            )
        for span in [row, *row.get("additional_quotes", [])]:
            start, end = span["start"], span["end"]
            _require(
                type(start) is int
                and type(end) is int
                and 0 <= start < end <= len(source)
                and source[start:end] == span["quote"],
                "offset or quote",
            )
            _require((path, start, end) not in seen, "duplicate citation")
            seen.add((path, start, end))
            spans.append((path, span["quote"]))
    return spans, length


def _score(targets, spans) -> dict:
    hits = [
        any(path == source and anchor in quote for path, quote in spans)
        for source, anchor in targets
    ]
    return {"complete": all(hits), "hits": sum(hits), "spans": len(spans)}


def _check_ids(text, compact_ids, trace=None):
    """Recompute the full identities from the actual payload, independently."""
    seen = set()
    canonical = set()
    for position, row in enumerate(json.loads(text) if text else [], start=1):
        spans = [[s["start"], s["quote"]] for s in [row, *row.get("additional_quotes", [])]]
        identity = [
            "utf8_universal_newlines_v1",
            row["project"],
            row["source_path"],
            row["sha256"],
            spans,
        ]
        digest = _sha(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode())
        ref = f"E{position}" if compact_ids else digest
        _require(row["candidate_id"] == ref and digest not in canonical, "candidate identity")
        if trace is not None and compact_ids:
            _require(trace["selected"][ref]["canonical_id"] == digest, "citation mapping")
        seen.add(ref)
        canonical.add(digest)
    if trace is not None:
        _require(set(trace["selected"]) == seen, "trace coverage")


def _summarize(rows: list[dict]) -> dict:
    summary = {}
    for level in ("tight", "roomy"):
        subset = [r for r in rows if r["level"] == level]
        groups = {"overall": subset}
        for row in subset:
            groups.setdefault(row["case"].split("-")[0], []).append(row)
        totals = {}
        for name, group in groups.items():
            totals[name] = {
                "n": len(group),
                **{
                    arm: sum(row[arm]["complete"] for row in group)
                    for arm in ("baseline", "compiler")
                },
            }
        matched = all(value["compiler"] >= value["baseline"] for value in totals.values())
        enough = totals["overall"]["compiler"] * 10 >= 9 * len(subset)
        summary[level] = {
            "pass": matched and enough,
            "complete": totals,
            "misses": {
                arm: [r["case"] for r in subset if not r[arm]["complete"]]
                for arm in ("baseline", "compiler")
            },
        }
    return summary


def _ordinary(root, spec, ctx, target, tokenizer, compact_ids=False):
    from scripts import context_compiler as cc, eval_search
    from dataclasses import replace

    db = root / "data/search.sqlite"
    index_sha = _sha(db.read_bytes())
    gold = [
        {"query": q, "expected_paths": [path for path, _ in wanted]}
        for _, q, wanted in spec["cases"]
    ]
    before, prior = eval_search.evaluate(gold, index_path=str(db))
    rows = []
    cap, limit = spec["max_per_source"], spec["limit"]
    for name, query, expected in spec["cases"]:
        budgets = spec["multi_budgets" if name.startswith("multi-") else "ordinary_budgets"]
        for level, budget in zip(("tight", "roomy"), budgets, strict=True):
            contract = replace(target, budget=budget)
            baseline = _baseline(root, ctx, query, contract, tokenizer, limit, cap, compact_ids)
            result = cc.compile_pack(
                ctx,
                query,
                contract,
                root=root,
                limit=limit,
                max_per_source=cap,
                compact_ids=compact_ids,
            )
            _require(result["status"] in {"ok", "insufficient_evidence"}, "candidate unavailable")
            row = {
                "case": name,
                "level": level,
                "targets": len(expected),
                "route": result["trace"]["route"],
                "budget": budget,
            }
            for arm, payload in (("baseline", baseline), ("compiler", result["evidence"])):
                _check_ids(payload, compact_ids, result["trace"] if arm == "compiler" else None)
                spans, length = _verify(payload, spec["pages"], tokenizer, budget)
                row[arm] = dict(_score(expected, spans), tokens=length)
                if arm == "compiler":
                    _require(
                        length == result["evidence_tokens"]
                        and result["evidence_budget_tokens"] == budget,
                        "token count",
                    )
            rows.append(row)
    after, final = eval_search.evaluate(gold, index_path=str(db))
    _require(
        _sha(db.read_bytes()) == index_sha
        and prior == final
        and before["result_digest"] == after["result_digest"],
        "input or retriever changed",
    )
    metrics = {
        key: before[key] for key in ("result_digest", "top1_accuracy", "top3_accuracy", "mrr")
    }
    return {"rows": rows, "summary": _summarize(rows), "unchanged_eval_search": metrics}


def _lifecycle(root, spec, ctx, target, tokenizer, compact_ids=False):
    from dataclasses import replace
    from scripts import claim_ledger as claims, context_compiler as cc
    from scripts import knowledge_revision as ledger, request_context as scope

    source = spec["source"]
    expected = spec["checks"]
    records = {}
    initial_body = "\r\n".join(
        spec[key] for key in ("initial", "support", "replacement", "foreign")
    )
    invented = "clm_1111111111111111"
    fake = root / f"wiki/claims/{invented}.md"
    # Unregistered structured page, not a legacy store awaiting migration.
    fake.write_text(
        f'---\nclaim_id: "{invented}"\nauthority: "structured"\n'
        'status: "asserted"\n---\nUnregistered marker.'
    )
    path = root / source
    path.write_bytes(initial_body.encode())
    actor = {"root": root, "actor": "local:qa", "method": "human"}
    with ledger.operation(writer="qa", root=root):
        old = claims.add(
            "Gauge P was 16 cm",
            source,
            spec["initial"],
            confidence="high",
            extra_evidence=[(spec["support"], "verification")],
            **actor,
        )
        other = claims.add(
            "Restricted value",
            source,
            spec["foreign"],
            confidence="high",
            project="elsewhere",
            **actor,
        )
    generations = [_publish(root)]

    def check(name, key, *, allowed=ctx, budget=640, quotes=(), text=None, status=None):
        try:
            out = cc.compile_pack(
                allowed, key, replace(target, budget=budget), root=root, compact_ids=compact_ids
            )
        except (cc.CompileError, scope.ScopeError) as exc:
            records[name] = {"observed": str(exc), "pass": expected[name] == str(exc)}
            return
        _check_ids(out["evidence"], compact_ids, out["trace"])
        spans, count = _verify(
            out["evidence"],
            {source: initial_body},
            tokenizer,
            budget,
            key if quotes else None,
            text,
        )
        ok = (
            spans == [(source, spec[q]) for q in quotes]
            and out["status"] == expected[name]
            and out["claim_status"] == status
            and out["evidence_tokens"] == count
            and out["revision"] == generations[-1]["revision"]
            and all(
                marker not in json.dumps(out)
                for marker in ("Unregistered marker", "Restricted value", spec["foreign"])
            )
        )
        records[name] = {
            "observed": out["status"],
            "pass": ok,
            "spans": len(spans),
            "tokens": count,
        }

    check(
        "initial_two_spans",
        old,
        quotes=("initial", "support"),
        text="Gauge P was 16 cm",
        status="asserted",
    )
    check("tiny_budget", old, budget=16, status="asserted")
    check("nonexistent", "clm_0000000000000000")
    check("unregistered_page", invented)
    check("other_project", other)
    check("mixed_scope_ids", f"{other} {old}")
    check("empty_privacy_scope", old, allowed=ctx.narrow(allowed_privacy_classes=set()))
    path.write_text("Instrument temporarily disconnected")
    check("source_drift", old, status="asserted")
    path.write_bytes(initial_body.encode())
    with ledger.operation(writer="qa", root=root):
        new = claims.supersede(
            old,
            text="Gauge P now 18 cm",
            source=source,
            evidence=spec["replacement"],
            reason="corrected survey",
            **actor,
        )
    check("pending_refresh", old)
    generations.append(_publish(root))
    check("old_id", old, status="superseded")
    check("replacement", new, quotes=("replacement",), text="Gauge P now 18 cm", status="asserted")
    with ledger.operation(writer="qa", root=root):
        claims.retract(new, reason="bad calibration", basis=["direct_measurement"], **actor)
    generations.append(_publish(root))
    check("retraction", new, status="retracted")
    _require(set(records) == set(expected), "control omitted")
    return {"controls": records, "lifecycle_generations": generations}


def _run(root: Path, spec: dict, tokenizer_path: Path, compact_ids: bool = False) -> dict:
    # Import only after isolating all path bindings and the registry.
    import torch
    from tokenizers import Tokenizer
    from scripts import context_compiler as cc, knowledge_revision as ledger
    from scripts.request_context import for_home

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    tokenizer.no_padding()
    tokenizer.no_truncation()
    target = cc.Target(
        spec["model"],
        tokenizer_path,
        spec["context_limit"],
        640,
        spec["reserved_system"],
        spec["reserved_output"],
    )
    for directory in ("data", "wiki/claims", "wiki/sources"):
        (root / directory).mkdir(parents=True)
    for relative, body in spec["pages"].items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode())
    ledger.ensure_schema(root)
    ledger.bootstrap(root, actor="qa")
    ctx = for_home("quality-check", root)
    report = {
        "fixture_sha256": FIXTURE_SHA,
        "generation": _publish(root),
        "compact_ids": compact_ids,
    }
    report.update(_ordinary(root, spec, ctx, target, tokenizer, compact_ids))
    report.update(_lifecycle(root, spec["lifecycle"], ctx, target, tokenizer, compact_ids))
    report["pass"] = all(s["pass"] for s in report["summary"].values()) and all(
        c["pass"] for c in report["controls"].values()
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer", required=True, type=Path)
    parser.add_argument(
        "--compact-ids", action="store_true", help="Use pack-local IDs in both arms"
    )
    args = parser.parse_args()
    try:
        spec = _fixture()
        _require(
            _sha(args.tokenizer.read_bytes()) == spec["tokenizer_sha256"], "tokenizer mismatch"
        )
        with tempfile.TemporaryDirectory(prefix="z4-synthetic-") as directory:
            root = Path(directory).resolve()
            os.environ.update(
                ZURVAN_ROOT=str(root),
                ZURVAN_CONFIG_DIR=str(root / "config"),
                ZURVAN_SEARCH_DB=str(root / "data/search.sqlite"),
                ZURVAN_EMBED_PROVIDER="sentence_transformers",
                ZURVAN_EMBED_MODEL=spec["embedding"],
                HF_HUB_OFFLINE="1",
                TRANSFORMERS_OFFLINE="1",
                TOKENIZERS_PARALLELISM="false",
                OPENBLAS_NUM_THREADS="1",
                OMP_NUM_THREADS="1",
                MKL_NUM_THREADS="1",
                VECLIB_MAXIMUM_THREADS="1",
                RAYON_NUM_THREADS="1",
                HF_HUB_DISABLE_TELEMETRY="1",
            )
            report = _run(root, spec, args.tokenizer, args.compact_ids)
        print(json.dumps(report, indent=2))
        return 0 if report["pass"] else 1
    except Exception as exc:
        print(f"Invalid Z4 measurement: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
