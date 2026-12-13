"""Z3a: `zurvan search --plan` against a throwaway store (never the live one)."""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _store(tmp_path):
    root = tmp_path / "store"
    claim = root / "wiki" / "claims" / "claim-0a1b2c3d.md"
    claim.parent.mkdir(parents=True)
    claim.write_text('---\nclaim_id: "clm_0123456789abcdef"\nstatus: "asserted"\n---\n\n# Claim\nA fact.\n',
                     encoding="utf-8")
    env = dict(os.environ, ZURVAN_ROOT=str(root), PYTHONPATH=str(REPO),
               ZURVAN_EMBED_PROVIDER="mock", ZURVAN_EMBED_MODEL="mock_model")
    (root / "idx").mkdir()
    env["ZURVAN_SEARCH_DB"] = str(root / "idx" / "search.sqlite")
    build = ("import os,sys; os.environ['ZURVAN_EMBED_PROVIDER']='mock'; os.environ['ZURVAN_EMBED_MODEL']='mock_model';"
             "from scripts.rebuild_search_index import rebuild_search_index as r; r(sys.argv[1], root=sys.argv[2])")
    subprocess.run([sys.executable, "-c", build, str(root / "idx" / "search.sqlite"), str(root)],
                   env=env, check=True, capture_output=True, cwd=REPO)
    return root, env


def _run(env, root, *args):
    return subprocess.run([sys.executable, str(REPO / "scripts" / "cli.py"), "search", "--plan", *args],
                          env=env, capture_output=True, text=True, cwd=root)


def test_search_plan_json_resolves_a_claim(tmp_path):
    root, env = _store(tmp_path)
    p = _run(env, root, "--json", "clm_0123456789abcdef")
    assert p.returncode == 0, p.stderr
    doc = json.loads(p.stdout)
    assert doc["status"] == "ok" and doc["route"]["query_class"] == "exact_identifier"
    assert doc["policy_id"] == "routed_tiers_v1"
    assert doc["results"][0]["source_path"] == "wiki/claims/claim-0a1b2c3d.md"


def test_search_plan_unknown_key_is_not_found(tmp_path):
    root, env = _store(tmp_path)
    doc = json.loads(_run(env, root, "--json", "clm_ffffffffffffffff").stdout)
    assert doc["status"] == "not_found"


def test_search_plan_unsupported_intent(tmp_path):
    root, env = _store(tmp_path)
    doc = json.loads(_run(env, root, "--json", "--intent", "contradiction", "anything").stdout)
    assert doc["status"] == "unsupported" and doc["results"] == []


def test_search_plan_text_output(tmp_path):
    root, env = _store(tmp_path)
    p = _run(env, root, "clm_0123456789abcdef")
    assert p.returncode == 0 and "status: ok" in p.stdout and "exact_identifier" in p.stdout


def test_search_plan_trace_writes_a_plan_event_without_the_key(tmp_path):
    root, env = _store(tmp_path)
    doc = json.loads(_run(env, root, "--json", "--trace", "clm_0123456789abcdef").stdout)
    trace = json.loads(Path(doc["trace_path"]).read_text(encoding="utf-8"))
    kinds = [e["event_type"] for e in trace["events"]]
    assert "retrieval.plan" in kinds
    assert "clm_0123456789abcdef" not in json.dumps(trace)


def test_search_plan_refuses_save(tmp_path):
    root, env = _store(tmp_path)
    p = _run(env, root, "--save", "clm_0123456789abcdef")
    assert p.returncode == 2 and "--save" in p.stderr
