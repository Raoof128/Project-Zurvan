"""Fresh study invariants. No models, tokenizer, or knowledge store required."""

from collections import Counter
from copy import deepcopy

import pytest

from scripts import eval_context_fresh as fresh


def test_fresh_questions_sources_and_distractors():
    spec = fresh._fixture()
    pilot = fresh.study._fixture()
    names, queries, targets = zip(*spec["cases"], strict=True)
    assert len(set(names)) == len(set(queries)) == 36
    assert Counter(n.split("-")[0] for n in names) == dict.fromkeys(
        ("semantic", "literal", "path", "technical", "key", "multi"), 6
    )
    assert set(queries).isdisjoint(q for _, q, _ in pilot["cases"])
    assert spec["pages"].keys().isdisjoint(pilot["pages"])
    assert set(spec["pages"].values()).isdisjoint(pilot["pages"].values())
    target_paths = {path for items in targets for path, _ in items}
    assert len(target_paths) == 42
    assert len(spec["pages"].keys() - target_paths) == 36
    for name, _, wanted in spec["cases"]:
        assert len(wanted) == (2 if name.startswith("multi-") else 1)
        for path, anchor in wanted:
            assert anchor and anchor in spec["pages"][path]
    for key in (
        "model",
        "tokenizer_sha256",
        "embedding",
        "ordinary_budgets",
        "multi_budgets",
        "reserved_system",
        "reserved_output",
        "context_limit",
        "limit",
        "max_per_source",
    ):
        assert spec[key] == pilot[key]
    assert spec["lifecycle"]["checks"] == pilot["lifecycle"]["checks"]
    assert spec["lifecycle"]["source"] != pilot["lifecycle"]["source"]


def test_pin_refuses_drift(tmp_path, monkeypatch):
    altered = tmp_path / "copy.json"
    altered.write_bytes(fresh.FIXTURE.read_bytes() + b" ")
    monkeypatch.setattr(fresh, "FIXTURE", altered)
    with pytest.raises(ValueError, match="fixture changed"):
        fresh._fixture()


@pytest.fixture
def matched():
    spec = fresh._fixture()
    rows = [
        {
            "case": name,
            "level": level,
            "budget": budget,
            "targets": len(targets),
            "route": "test",
            "baseline": {"complete": True},
            "compiler": {"complete": True},
        }
        for name, _, targets in spec["cases"]
        for level, budget in zip(
            fresh.LEVELS,
            spec["multi_budgets" if len(targets) == 2 else "ordinary_budgets"],
            strict=True,
        )
    ]
    full = {"rows": rows, "unchanged_eval_search": {"result_digest": "example"}}
    return spec, full, deepcopy(full)


@pytest.mark.parametrize(
    "damage", ["missing", "duplicate", "budget", "target", "route", "ranking"]
)
def test_invalid_pairs_are_not_counted(matched, damage):
    spec, full, compact = matched
    rows = compact["rows"]
    if damage == "missing":
        rows.pop()
    elif damage == "duplicate":
        rows[-1] = rows[0]
    elif damage == "budget":
        rows[0]["budget"] += 1
    elif damage == "target":
        rows[0]["targets"] += 1
    elif damage == "route":
        rows[0]["route"] = "changed"
    else:
        compact["unchanged_eval_search"]["result_digest"] = "other"
    with pytest.raises(ValueError):
        fresh._compare(spec, full, compact)


def test_gate_can_fail_despite_matching_compact_planner(matched):
    spec, full, compact = matched
    for arm in ("baseline", "compiler"):
        compact["rows"][0][arm]["complete"] = False
    result = fresh._compare(spec, full, compact)
    assert not result["tight"]["pass"]
    assert result["tight"]["vs_full_compiler"]["losses"] == ["semantic-1"]
    assert result["roomy"]["pass"]


@pytest.mark.parametrize("misses, expected", [(3, True), (4, False)])
def test_compact_threshold_uses_all_36_questions(matched, misses, expected):
    spec, full, compact = matched
    for case in range(misses):
        for report in (full, compact):
            for arm in ("baseline", "compiler"):
                report["rows"][case * 2][arm]["complete"] = False
    result = fresh._compare(spec, full, compact)
    assert result["tight"]["pass"] is expected
    assert result["roomy"]["pass"]


def test_family_regression_is_not_offset_by_another_family(matched):
    spec, full, compact = matched
    full["rows"][0]["compiler"]["complete"] = False
    compact["rows"][0]["compiler"]["complete"] = False
    compact["rows"][12]["baseline"]["complete"] = False
    result = fresh._compare(spec, full, compact)
    assert not result["tight"]["pass"]
    assert result["tight"]["vs_compact_planner"] == {
        "wins": ["literal-1"],
        "losses": ["semantic-1"],
    }
