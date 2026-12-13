"""Z3a §5.6: the DEV planner harness. The real DEV file is never opened here:
`client_dev` is replaced by a fake that scores three synthetic items."""
import json

import pytest

from scripts import eval_planner

ITEMS = [
    {"id": "i0", "stratum": "semantic", "query": "how does the ledger work"},
    {"id": "i1", "stratum": "exact_identifier", "query": "clm_ffffffffffffffff"},
    {"id": "i2", "stratum": "code", "query": "where is search_hybrid"},
]


def _chunk(cid, path):
    return {"chunk_id": cid, "source_path": path, "heading": "", "text": "t", "hybrid_score": 0.5}


@pytest.fixture
def fake_dev(monkeypatch, tmp_path):
    snap = tmp_path / "snap"
    (snap / "wiki" / "notes").mkdir(parents=True)
    (snap / "wiki" / "notes" / "a.md").write_text("# A\n", encoding="utf-8")
    (snap / "manifest.json").write_text('{"revision": 7}', encoding="utf-8")

    def client_dev(dev_path, corpus_dir, *, search=None, spec_path=None):
        rows = []
        for it in ITEMS:
            got = search(it["query"])
            rank = 1 if got else None
            rows.append({"id": it["id"], "stratum": it["stratum"], "rank": rank,
                         "set_fraction": None, "abstained": not got, "target_missing": False})
        return {"recall_at_10": sum(1 for r in rows if r["rank"]) / len(rows), "rows": rows,
                "per_stratum": {r["stratum"]: {"n": 1} for r in rows}}

    monkeypatch.setattr("scripts.z1b_client.client_dev", client_dev)
    return snap


def test_run_dev_report_shape_and_privacy(fake_dev, monkeypatch):
    calls = []

    def hyb(q, n):
        calls.append(q)
        return [_chunk("c1", "wiki/notes/a.md")]

    monkeypatch.setattr(eval_planner, "_plan", lambda ctx, q, view, hybrid_fn: eval_planner.plan_search(
        ctx, q, view=view, hybrid_fn=hybrid_fn))
    out = eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=hyb, project="p")
    for key in ("baseline", "candidate", "routing", "misroutes", "not_found", "latency_ms",
                "identity_violations", "snapshot", "movers"):
        assert key in out
    assert "rows" not in out["baseline"] and "rows" not in out["candidate"]
    assert out["routing"]["semantic"] == {"semantic": 1}
    assert out["routing"]["exact_identifier"] == {"exact_identifier": 1}
    assert out["identity_violations"] == [] and out["misroutes"] == []
    assert sorted(calls) == sorted(it["query"] for it in ITEMS)  # T2 reused: one hybrid call per query
    blob = json.dumps(out)
    for it in ITEMS:
        assert it["query"] not in blob
    assert out["not_found"]["exact_key_items"] == 1


def test_candidate_maps_not_found_to_abstention(fake_dev):
    out = eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=lambda q, n: [_chunk("c1", "wiki/notes/a.md")],
                               project="p")
    assert out["candidate_abstained_indexes"] == [1]


def test_latency_grouped_by_class(fake_dev):
    out = eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=lambda q, n: [], project="p")
    assert set(out["latency_ms"]) == {"semantic", "exact_identifier", "code"}
    for v in out["latency_ms"].values():
        assert set(v) == {"planner_own", "t2"} and set(v["planner_own"]) == {"p50", "p95", "n"}


def test_out_file_is_0600_even_if_it_existed(fake_dev, tmp_path):
    import os
    out = tmp_path / "r.json"
    out.write_text("{}", encoding="utf-8")
    os.chmod(out, 0o644)
    eval_planner.main(fake_dev, dev="dev.jsonl", out=str(out), project="p")
    assert (os.stat(out).st_mode & 0o777) == 0o600
