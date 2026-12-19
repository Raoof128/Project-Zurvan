"""Z3a §5.6: the DEV planner harness. The real DEV file is never opened here:
`client_dev` is replaced by a fake that scores three synthetic items."""
import json
import os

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

    monkeypatch.setattr(eval_planner, "_plan", lambda ctx, q, view, hybrid_fn, **kw: eval_planner.plan_search(
        ctx, q, view=view, hybrid_fn=hybrid_fn, **kw))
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


def _build_index(snap):
    from scripts.rebuild_search_index import rebuild_search_index
    saved = {k: os.environ.get(k) for k in ("ZURVAN_EMBED_PROVIDER", "ZURVAN_EMBED_MODEL")}
    os.environ["ZURVAN_EMBED_PROVIDER"], os.environ["ZURVAN_EMBED_MODEL"] = "mock", "mock_model"
    try:
        rebuild_search_index(str(snap / "search.sqlite"), root=snap)
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


# ---- Z3a-H (spec §5.7.3): the same harness with T1 = phrase + hash prefix ---------------------------

def test_hash_prefix_is_passed_to_the_planner_and_recorded(fake_dev, monkeypatch):
    seen = []
    real = eval_planner.plan_search

    def spy(ctx, q, **kw):
        seen.append(kw.get("hash_prefix", False))
        return real(ctx, q, **kw)

    monkeypatch.setattr(eval_planner, "plan_search", spy)
    on = eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=lambda q, n: [], project="p", hash_prefix=True)
    assert on["hash_prefix"] is True and seen and all(seen)
    seen.clear()
    off = eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=lambda q, n: [], project="p")
    assert off["hash_prefix"] is False and seen and not any(seen)


def test_the_phrase_variant_passes_hash_prefix_false_explicitly(fake_dev, monkeypatch):
    # With the lane on by default in the planner, the phrase-only variant must say so, or it measures
    # phrase + prefix twice.
    seen = []
    real = eval_planner.plan_search

    def spy(ctx, q, **kw):
        seen.append(kw.get("hash_prefix"))
        return real(ctx, q, **kw)

    monkeypatch.setattr(eval_planner, "plan_search", spy)
    eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=lambda q, n: [], project="p")
    assert seen and all(v is False for v in seen)


def test_a_shared_hybrid_cache_embeds_each_query_once_across_two_runs(fake_dev):
    calls, cache = [], {}

    def hyb(q, n):
        calls.append(q)
        return []

    eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=hyb, project="p", hybrid_cache=cache)
    eval_planner.run_dev("dev.jsonl", fake_dev, hybrid_fn=hyb, project="p", hybrid_cache=cache,
                         hash_prefix=True)
    assert sorted(calls) == sorted(it["query"] for it in ITEMS)


def test_main_hash_prefix_runs_phrase_then_prefix_on_one_cache(fake_dev, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("scripts.hybrid_search.search_hybrid",
                        lambda q, limit=10, db_path=None, **kw: calls.append(q) or [])
    out = tmp_path / "h.json"
    _build_index(fake_dev)
    rep = eval_planner.main(fake_dev, dev="dev.jsonl", out=out, project="p", hash_prefix=True)
    assert set(rep) == {"phrase", "hash_prefix"}
    assert rep["phrase"]["hash_prefix"] is False and rep["hash_prefix"]["hash_prefix"] is True
    assert sorted(calls) == sorted(it["query"] for it in ITEMS)
    assert (out.stat().st_mode & 0o777) == 0o600


def test_main_hash_prefix_records_the_index_digest_before_and_after(fake_dev, monkeypatch, tmp_path):
    # §5.7.3: growth must be exactly 0 bytes; the report carries the index SHA-256 around the run.
    monkeypatch.setattr("scripts.hybrid_search.search_hybrid", lambda q, limit=10, db_path=None, **kw: [])
    _build_index(fake_dev)
    rep = eval_planner.main(fake_dev, dev="dev.jsonl", out=tmp_path / "h.json", project="p", hash_prefix=True)
    d = rep["hash_prefix"]["index_sha256"]
    assert len(d["before"]) == 64 and d["before"] == d["after"]


def test_main_hash_prefix_refuses_a_snapshot_without_an_index(fake_dev, tmp_path):
    # The 0-byte growth gate cannot be checked without the index, so the run does not start.
    with pytest.raises(FileNotFoundError):
        eval_planner.main(fake_dev, dev="dev.jsonl", out=tmp_path / "h.json", project="p", hash_prefix=True)


def test_cli_hash_prefix_flag_reaches_main(monkeypatch, capsys):
    import sys
    from scripts import cli
    seen = {}

    def fake_main(snapshot, dev=None, out=None, project=None, hash_prefix=False):
        seen.update(snapshot=snapshot, hash_prefix=hash_prefix)
        rep = {k: {} for k in ("baseline", "candidate", "routing", "misroutes", "identity_violations",
                               "not_found", "latency_ms", "snapshot")}
        rep["index_sha256"] = {"before": "a" * 64, "after": "a" * 64}
        return {"phrase": dict(rep), "hash_prefix": dict(rep)} if hash_prefix else rep

    monkeypatch.setattr(eval_planner, "main", fake_main)
    monkeypatch.setattr(sys, "argv", ["zurvan", "eval", "planner", "--snapshot", "/s", "--hash-prefix"])
    cli._main()
    assert seen == {"snapshot": "/s", "hash_prefix": True}
    shown = json.loads(capsys.readouterr().out)
    assert set(shown) == {"phrase", "hash_prefix"}
    assert shown["hash_prefix"]["index_sha256"]["before"] == "a" * 64
