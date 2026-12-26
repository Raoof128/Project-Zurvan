"""Check the Z4 measurement without downloading models or opening a store."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from types import SimpleNamespace

import pytest

from scripts import eval_context_compiler as study


def test_authored_cases_are_complete_and_pinned():
    spec = study._fixture()
    labels = [case for case, _, _ in spec["cases"]]
    assert len(set(labels)) == 24
    assert Counter(label.split("-")[0] for label in labels) == {
        "semantic": 4,
        "literal": 4,
        "path": 4,
        "technical": 4,
        "key": 4,
        "multi": 4,
    }
    assert len(spec["lifecycle"]["checks"]) == 12
    for name, question, targets in spec["cases"]:
        assert question and len(targets) == (2 if name.startswith("multi-") else 1)
        for path, anchor in targets:
            assert anchor and anchor in spec["pages"][path]


def test_drift_is_refused_before_launch(tmp_path, monkeypatch):
    changed = tmp_path / "changed.json"
    changed.write_text("{}")
    monkeypatch.setattr(study, "FIXTURE", changed)
    with pytest.raises(ValueError, match="study definition changed"):
        study._fixture()


def test_complete_requires_every_source_and_its_own_literal():
    expected = [["a", "early"], ["b", "late"]]
    assert study._score(expected, [("b", "early"), ("a", "late")])["hits"] == 0
    one = study._score(expected, [("a", "early"), ("b", "Late")])
    assert one == {"hits": 1, "complete": False, "spans": 2}
    assert study._score(expected, [("a", "early text"), ("b", "late text")])["complete"]


def test_losing_one_stratum_cannot_be_offset_by_a_win_elsewhere():
    rows = []
    for level in ("tight", "roomy"):
        for i in range(20):
            rows.append(
                {
                    "case": f"family{i % 2}-{i}",
                    "level": level,
                    "baseline": {"complete": i != 0},
                    "compiler": {"complete": i != 1 if level == "tight" else True},
                }
            )
    report = study._summarize(rows)
    assert not report["tight"]["pass"]
    assert report["tight"]["misses"]["compiler"] == ["family1-1"]
    assert report["roomy"]["pass"]


def test_equal_below_threshold_is_still_a_miss():
    rows = [
        {
            "case": "sample-1",
            "level": level,
            "baseline": {"complete": False},
            "compiler": {"complete": False},
        }
        for level in ("tight", "roomy")
    ]
    assert not study._summarize(rows)["roomy"]["pass"]


class _TestTokenizer:
    @staticmethod
    def encode(text, add_special_tokens):
        assert not add_special_tokens
        return SimpleNamespace(ids=list(text))


@pytest.fixture
def citation():
    raw = "Δ\r\ntext"
    row = {
        "project": "home",
        "source_path": "wiki/a.md",
        "quote": "text",
        "start": 2,
        "end": 6,
        "sha256": hashlib.sha256(raw.encode()).hexdigest(),
    }
    return row, {row["source_path"]: raw}


@pytest.mark.parametrize(
    "field,wrong",
    [
        ("start", 1),
        ("end", 7),
        ("quote", "TEXT"),
        ("sha256", "f" * 64),
        ("source_path", "../elsewhere"),
        ("project", "other"),
        ("claims", [{"claim_id": "unseen"}]),
    ],
)
def test_verifier_refuses_damaged_citations(citation, field, wrong):
    row, pages = citation
    row[field] = wrong
    with pytest.raises(ValueError):
        study._verify(json.dumps([row]), pages, _TestTokenizer(), 1000)


def test_verifier_normalizes_newlines_and_counts_the_entire_payload(citation):
    row, pages = citation
    text = json.dumps([row])
    spans, count = study._verify(text, pages, _TestTokenizer(), len(text))
    assert spans == [("wiki/a.md", "text")] and count == len(text)
    with pytest.raises(ValueError, match="overflow"):
        study._verify(text, pages, _TestTokenizer(), len(text) - 1)
    with pytest.raises(ValueError, match="duplicate"):
        study._verify(json.dumps([row, row]), pages, _TestTokenizer(), 1000)


@pytest.mark.parametrize("compact_ids", [False, True])
def test_lifecycle_fixture_runs_through_all_controls(tmp_path, monkeypatch, compact_ids):
    """Exercise migration and source-state transitions without loading models."""
    tokenizers = pytest.importorskip("tokenizers")
    from scripts import context_compiler as cc, knowledge_revision as ledger
    from scripts.build_snapshot import capture_build_inputs
    from scripts.rebuild_search_index import rebuild_search_index
    from scripts.request_context import for_home

    root = tmp_path / "isolated"
    for directory in ("data", "wiki/claims", "wiki/sources"):
        (root / directory).mkdir(parents=True)
    db = root / "data/search.sqlite"
    monkeypatch.setenv("ZURVAN_ROOT", str(root))
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(db))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    (root / "wiki/filler.md").write_text("A spare page for the generated test store.")
    ledger.ensure_schema(root)
    ledger.bootstrap(root, actor="qa")

    def publish(store):
        with capture_build_inputs(store, wait_s=1) as snap:
            rebuild_search_index(str(db), snapshot=snap, path_index=True)
        return {"revision": snap.revision}

    monkeypatch.setattr(study, "_publish", publish)
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel({"?": 0}, unk_token="?"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    result = study._lifecycle(
        root,
        study._fixture()["lifecycle"],
        for_home("qa", root),
        cc.Target("fixture", path, 1024, 640),
        tokenizer,
        compact_ids,
    )
    assert len(result["controls"]) == 12
    assert all(c["pass"] for c in result["controls"].values()), result["controls"]


def test_compact_mapping_must_cover_all_full_digests(citation):
    row, _ = citation
    row["candidate_id"] = "E1"
    body = json.dumps([row])
    trace = {"selected": {"E1": {"canonical_id": "0" * 64}}}
    with pytest.raises(ValueError, match="citation mapping"):
        study._check_ids(body, True, trace)
    with pytest.raises(ValueError, match="trace coverage"):
        study._check_ids("", True, trace)
    with pytest.raises(ValueError, match="candidate identity"):
        study._check_ids(body, False)
