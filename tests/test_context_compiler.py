"""Z4 vertical slice. Every reader and builder uses a synthetic private store."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import claim_ledger as claims
from scripts import context_compiler as compiler
from scripts import knowledge_revision as ledger
from scripts import request_context as scope
from scripts.build_snapshot import capture_build_inputs
from scripts.direct_resolver import StoreView
from scripts.rebuild_search_index import rebuild_search_index

SOURCE = "wiki/sources/measurements.md"
FIRST = "The north antenna height is twelve metres."
SECOND = "The north antenna height is fourteen metres."
BODY = f"# Measurements\r\n\r\nΔ\r\n{FIRST}\r\n{SECOND}\r\n"
ACTOR = {"actor": "local:test", "method": "human"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "private store"
    for part in ("wiki/sources", "wiki/claims", "data", "docs"):
        (root / part).mkdir(parents=True)
    monkeypatch.setenv("ZURVAN_ROOT", str(root))
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(root / "data/search.sqlite"))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    (root / SOURCE).write_bytes(BODY.encode())
    (root / "docs/height.md").write_text("# North\nAntenna height survey notes.")
    ledger.ensure_schema(root)
    ledger.bootstrap(root, actor="qa")
    return root


@pytest.fixture
def target(tmp_path):
    tokenizers = pytest.importorskip("tokenizers")
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.enable_truncation(2)
    tokenizer.enable_padding(length=2)
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    return compiler.Target("example", path, 4096, 4096, 100, 200)


def _build(root):
    with capture_build_inputs(root, wait_s=1) as snapshot:
        rebuild_search_index(str(root / "data/search.sqlite"), snapshot=snapshot, path_index=True)


def _add(root, source=SOURCE, quote=FIRST, **kwargs):
    with ledger.operation(writer="test", root=root):
        return claims.add(
            "Antenna height: 12 m", source, quote, confidence="high", root=root, **ACTOR, **kwargs
        )


def _pack(root, topic, target, **kwargs):
    return compiler.compile_pack(scope.for_home("test", root), topic, target, root=root, **kwargs)


def test_claim_lifecycle_is_bound_to_generation_and_source(store, target):
    old = _add(store)
    _build(store)
    first = _pack(store, old, target)
    assert first["status"] == "ok"
    (row,) = json.loads(first["evidence"])
    assert row["quote"] == FIRST
    assert row["source_path"] == SOURCE
    assert row["sha256"] == hashlib.sha256(BODY.encode()).hexdigest()
    assert BODY.replace("\r\n", "\n")[row["start"] : row["end"]] == FIRST
    assert row["claims"][0]["claim_id"] == old
    assert row["claims"][0]["rev"] == 1
    assert old not in json.dumps(first["trace"])
    with ledger.operation(writer="test", root=store):
        new = claims.supersede(
            old,
            text="Antenna height: 14 m",
            source=SOURCE,
            evidence=SECOND,
            reason="new reading",
            root=store,
            expected_rev=1,
            **ACTOR,
        )
    with pytest.raises(compiler.CompileError, match="STALE_INDEX"):
        _pack(store, old, target)
    _build(store)
    obsolete = _pack(store, old, target)
    assert obsolete["status"] == "not_current"
    assert not obsolete["evidence"] and FIRST not in json.dumps(obsolete)
    updated = _pack(store, new, target)
    assert updated["revision"] > first["revision"]
    assert FIRST not in json.dumps(updated)
    assert json.loads(updated["evidence"])[0]["quote"] == SECOND
    with ledger.operation(writer="test", root=store):
        claims.retract(
            new,
            reason="meter failed",
            basis=["direct_measurement"],
            expected_rev=1,
            root=store,
            **ACTOR,
        )
    _build(store)
    final = _pack(store, new, target)
    assert final["status"] == "not_current" and not final["evidence"]
    assert final["revision"] > updated["revision"]
    assert "retracted" in json.dumps(final)
    assert _pack(store, "clm_0000000000000000", target)["status"] == "not_found"


def test_token_limit_includes_citations_and_never_splits_claim(store, target):
    import tokenizers

    key = _add(store)
    _build(store)
    full = _pack(store, key, target)
    tokenizer = tokenizers.Tokenizer.from_file(str(target.tokenizer))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    count = len(tokenizer.encode(full["evidence"], add_special_tokens=False).ids)
    assert count == full["evidence_tokens"] > 2
    assert full["evidence_budget_tokens"] == 3796
    fits = replace(target, budget=count)
    assert _pack(store, key, fits)["evidence"] == full["evidence"]
    smaller = replace(target, context_limit=count + 299)
    rejected = _pack(store, key, smaller)
    assert rejected["evidence_tokens"] == 0 and not rejected["evidence"]
    assert rejected["trace"]["excluded"]["budget"] == 1
    assert rejected["status"] == "insufficient_evidence"


@pytest.mark.parametrize(
    "field,value",
    [
        ("budget", -5),
        ("reserved_output_tokens", -2),
        ("reserved_system_tokens", -1),
        ("context_limit", 300),
        ("budget", True),
        ("model", "  "),
    ],
)
def test_invalid_contract_rejected_before_opening_store(target, field, value):
    ctx = scope.RequestContext("test", frozenset(), frozenset())
    with pytest.raises(compiler.CompileError, match="INVALID_TARGET"):
        compiler.compile_pack(ctx, "question", replace(target, **{field: value}))


@pytest.mark.parametrize(
    "narrowing",
    [
        {"allowed_projects": set()},
        {"allowed_privacy_classes": set()},
        {"capabilities": set()},
        {"allowed_vaults": set()},
        {"temporal_scope": "yesterday"},
        {"provenance_scope": "limited"},
    ],
)
def test_scope_refused_before_opening_index(store, target, narrowing):
    ctx = scope.for_home("test", store).narrow(**narrowing)
    with pytest.raises(scope.ScopeError):
        compiler.compile_pack(ctx, FIRST, target, root=store)


def test_evidence_rechecked_against_current_source(store, target):
    key = _add(store)
    _build(store)
    (store / SOURCE).write_text("A different reading.")
    result = _pack(store, key, target)
    assert result["status"] == "insufficient_evidence"
    assert FIRST not in json.dumps(result)
    assert result["trace"]["excluded"]["stale"] >= 1


def test_forbidden_source_and_symlink_do_not_leak(store, target):
    forbidden = store / "private.md"
    forbidden.write_text("DENIED source contains a hidden number.")
    key = _add(store, "private.md", "DENIED source")
    _build(store)
    out = _pack(store, key, target)
    assert "DENIED" not in json.dumps(out) and not out["evidence"]
    path = store / "docs/height.md"
    path.unlink()
    path.symlink_to(forbidden)
    result = _pack(store, "docs/height.md", target)
    assert "DENIED" not in json.dumps(result)
    assert "survey notes" not in json.dumps(result)


def test_duplicate_span_coalesces_claim_links(store, target):
    keys = [_add(store), _add(store)]
    _build(store)
    result = _pack(store, " ".join(keys), target)
    (single,) = json.loads(result["evidence"])
    assert [c["claim_id"] for c in single["claims"]] == sorted(keys)
    assert result["trace"]["excluded"]["duplicate"] >= 1


def test_pinned_index_replacement_refused(store, target, monkeypatch):
    _build(store)
    search = compiler.plan_search

    def replace_index(*args, **kwargs):
        result = search(*args, **kwargs)
        _build(store)
        return result

    monkeypatch.setattr(compiler, "plan_search", replace_index)
    with pytest.raises(compiler.CompileError, match="GENERATION_CHANGED"):
        _pack(store, "antenna", target)


def test_retrieved_document_fuses_and_keeps_only_authorized_spans(store, target):
    _build(store)
    result = _pack(store, "height", target, max_per_source=1)
    items = json.loads(result["evidence"])
    assert len(items) == 2 and len({i["source_path"] for i in items}) == 2
    assert all(i["candidate_id"] in result["trace"]["selected"] for i in items)
    assert all("dense" in v["ranks"] for v in result["trace"]["selected"].values())
    assert any("lexical" in v["ranks"] for v in result["trace"]["selected"].values())
    assert "height" not in json.dumps(result["trace"])
    assert _pack(store, "height", target)["evidence"] == result["evidence"]


@pytest.mark.parametrize("compact", [False, True])
def test_cli_reads_only_the_selected_store(store, target, compact):
    key = _add(store)
    _build(store)
    initial = ledger.current(store)
    command = [
        sys.executable,
        "-m",
        "scripts.cli",
        "evidence",
        "compile",
        "--topic",
        key,
        "--model",
        target.model,
        "--tokenizer",
        str(target.tokenizer),
        "--context-limit",
        "2048",
        "--budget",
        "1024",
    ]
    if compact:
        command.append("--compact-ids")
    code = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(code))
    result = subprocess.run(command, cwd=store, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    pack = json.loads(result.stdout)
    item = json.loads(pack["evidence"])[0]
    assert item["quote"] == FIRST
    assert (item["candidate_id"] == "E1") == compact
    assert item["candidate_id"] in pack["trace"]["selected"]
    assert ledger.current(store) == initial
    bad = subprocess.run(
        command + ["--budget", "-5"], cwd=store, env=env, capture_output=True, text=True, timeout=30
    )
    assert bad.returncode == 2 and not bad.stdout and "INVALID_TARGET" in bad.stderr


def test_all_citations_travel_together_and_no_neighbour_substitutes(store, target, monkeypatch):
    key = _add(store, extra_evidence=[(SECOND, "follow-up")])
    _build(store)

    def forbidden(*args, **kwargs):
        pytest.fail("explicit claim keys must not need semantic retrieval")

    monkeypatch.setattr(compiler, "search_hybrid", forbidden)
    result = _pack(store, key, target)
    (item,) = json.loads(result["evidence"])
    assert item["quote"] == FIRST
    assert item["additional_quotes"][0]["quote"] == SECOND
    small = replace(target, budget=result["evidence_tokens"] - 1)
    assert not _pack(store, key, small)["evidence"]


def test_other_project_claim_and_edited_projection_are_excluded(store, target):
    foreign = _add(store, project="foreign")
    local = _add(store)
    _build(store)
    excluded = _pack(store, foreign, target)
    assert not excluded["evidence"]
    assert excluded["status"] == "not_found" and excluded["claim_status"] is None
    page = store / "wiki/claims" / f"{local}.md"
    page.write_text(page.read_text() + "\nUnauthorized amendment.\n")
    output = _pack(store, local, target)
    assert not output["evidence"] and "Unauthorized" not in json.dumps(output)
    assert output["status"] == "not_found" and output["claim_status"] is None


def test_intact_but_swapped_claim_pages_are_not_evidence(store, target):
    first = _add(store)
    second = _add(store, quote=SECOND)
    _build(store)
    a, b = [store / f"wiki/claims/{key}.md" for key in (first, second)]
    before = a.read_bytes()
    a.write_bytes(b.read_bytes())
    b.write_bytes(before)
    for key in (first, second):
        result = _pack(store, key, target)
        assert not result["evidence"]
        assert result["status"] == "not_found" and result["claim_status"] is None


def test_previous_valid_projection_does_not_revive_a_retracted_claim(store, target):
    key = _add(store)
    page = store / f"wiki/claims/{key}.md"
    before = page.read_bytes()
    with ledger.operation(writer="test", root=store):
        claims.retract(
            key,
            reason="meter failed",
            basis=["direct_measurement"],
            expected_rev=1,
            root=store,
            **ACTOR,
        )
    _build(store)
    page.write_bytes(before)
    result = _pack(store, key, target)
    assert not result["evidence"]
    assert result["status"] == "not_found" and result["claim_status"] is None


def test_invalid_tokenizer_fails_closed(store, target):
    target.tokenizer.write_text("not a tokenizer")
    with pytest.raises(compiler.CompileError, match="INVALID_TOKENIZER"):
        _pack(store, FIRST, target)


@pytest.mark.parametrize(
    "overrides",
    [
        {"limit": 0},
        {"limit": 51},
        {"max_per_source": -1},
        {"max_per_source": 51},
    ],
)
def test_reject_unbounded_candidates(store, target, overrides):
    with pytest.raises(compiler.CompileError, match="INVALID_REQUEST"):
        _pack(store, "readings", target, **overrides)


def test_other_store_index_rejected(store, target, monkeypatch):
    _build(store)
    other = store.parent / "different index.sqlite"
    other.write_bytes((store / "data/search.sqlite").read_bytes())
    monkeypatch.setattr(compiler, "view_for_store", lambda _: StoreView(store, other, "home"))
    with pytest.raises(compiler.CompileError, match="UNSUPPORTED_INDEX"):
        _pack(store, FIRST, target)


def test_source_swap_during_tokenization_refused(store, target, monkeypatch):
    key = _add(store)
    _build(store)
    count = compiler._Tokenizer.count

    def mutate(self, text):
        (store / SOURCE).write_text("replaced")
        return count(self, text)

    monkeypatch.setattr(compiler._Tokenizer, "count", mutate)
    with pytest.raises(compiler.CompileError, match="SOURCE_CHANGED"):
        _pack(store, key, target)


def test_tokenizer_reuses_only_the_last_parsed_content(target, tmp_path):
    original = compiler._Tokenizer(target.tokenizer)
    # The same bytes at another path have identical tokenization semantics.
    second_path = tmp_path / "second.json"
    original_bytes = target.tokenizer.read_bytes()
    second_path.write_bytes(original_bytes)
    copy = compiler._Tokenizer(second_path)
    assert copy._encoder is original._encoder
    assert copy.count("one two three") == 3
    altered = json.loads(original_bytes)
    altered["pre_tokenizer"] = None
    second_path.write_text(json.dumps(altered))
    changed = compiler._Tokenizer(second_path)
    assert changed.count("one two three") == 1
    assert changed._encoder is not original._encoder and changed.revision != original.revision
    # The evicted instance can finish its request, but the cache holds no second entry.
    assert original.count("one two three") == 3
    assert compiler._Tokenizer(target.tokenizer)._encoder is not original._encoder


def test_cached_tokenizer_never_bypasses_file_validation(target, tmp_path):
    path = target.tokenizer
    compiler._Tokenizer(path)
    prior = path.stat()
    broken = b"!" * prior.st_size
    replacement = tmp_path / "replacement"
    replacement.write_bytes(broken)
    os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
    replacement.replace(path)
    with pytest.raises(compiler.CompileError, match="INVALID_TOKENIZER"):
        compiler._Tokenizer(path)
    path.unlink()
    with pytest.raises(compiler.CompileError, match="INVALID_TOKENIZER"):
        compiler._Tokenizer(path)


def test_in_place_edit_same_inode_size_and_mtime_is_not_a_cache_hit(target):
    path = target.tokenizer
    compiler._Tokenizer(path)
    prior = path.stat()
    path.write_bytes(b"!" * prior.st_size)
    os.utime(path, ns=(prior.st_atime_ns, prior.st_mtime_ns))
    assert prior.st_ino == path.stat().st_ino
    with pytest.raises(compiler.CompileError, match="INVALID_TOKENIZER"):
        compiler._Tokenizer(path)


def test_simultaneous_tokenizer_loads_share_an_initialized_reader(target, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(compiler, "_ENCODER_CACHE", None)
    with ThreadPoolExecutor(max_workers=2) as pool:
        readers = list(pool.map(compiler._Tokenizer, [target.tokenizer] * 4))
        counts = list(pool.map(lambda t: t.count("word " * 8), readers))
    assert all(reader._encoder is readers[0]._encoder for reader in readers)
    assert counts == [8] * 4


def test_replacement_during_encoder_lookup_is_rejected(target, monkeypatch):
    first = compiler._Tokenizer(target.tokenizer)
    lookup = compiler._encoder_for

    def swap(revision, data):
        alternative = target.tokenizer.with_suffix(".other")
        alternative.write_bytes(b"invalid")
        alternative.replace(target.tokenizer)
        return lookup(revision, data)

    monkeypatch.setattr(compiler, "_encoder_for", swap)
    with pytest.raises(compiler.CompileError, match="INVALID_TOKENIZER"):
        compiler._Tokenizer(target.tokenizer)
    assert first.count("one two three") == 3


def test_process_reset_discards_parser_and_inherited_lock(target):
    prior = compiler._Tokenizer(target.tokenizer)
    with compiler._ENCODER_LOCK:
        compiler._reset_encoder_after_fork()
        assert compiler._ENCODER_CACHE is None and not compiler._ENCODER_LOCK.locked()
    fresh = compiler._Tokenizer(target.tokenizer)
    assert fresh._encoder is not prior._encoder
    assert fresh.revision == prior.revision


def test_compact_refs_preserve_identity_and_every_citation_field(store, target):
    _build(store)
    full = _pack(store, "height", target)
    local = _pack(store, "height", target, compact_ids=True)
    large_rows = json.loads(full["evidence"])
    rows = json.loads(local["evidence"])
    assert len(rows) == len(large_rows) == 2
    assert local["trace"]["citation_format"] == "pack_local_v1"
    for ordinal, (item, expected) in enumerate(zip(rows, large_rows, strict=True), start=1):
        ref = item["candidate_id"]
        assert ref == f"E{ordinal}"
        info = local["trace"]["selected"][ref]
        canonical = info["canonical_id"]
        assert len(canonical) == 64
        assert dict(item, candidate_id=canonical) == expected
        assert info["ranks"] == full["trace"]["selected"][canonical]["ranks"]


def test_compact_refs_group_duplicate_claims_and_preserve_extra_quotes(store, target):
    ids = [_add(store, extra_evidence=[(SECOND, "follow-up")]) for _ in range(2)]
    _build(store)
    local = _pack(store, " ".join(ids), target, compact_ids=True)
    (item,) = json.loads(local["evidence"])
    assert item["candidate_id"] == "E1" and list(local["trace"]["selected"]) == ["E1"]
    assert item["quote"] == FIRST and item["additional_quotes"][0]["quote"] == SECOND
    assert sorted(x["claim_id"] for x in item["claims"]) == sorted(ids)


def test_skipped_candidate_does_not_consume_a_local_reference(store, target):
    tokenizer = compiler._Tokenizer(target.tokenizer)
    short = compiler.EvidenceCandidate("home", SOURCE, "a" * 64, ((0, FIRST),))
    too_long = replace(short, spans=((0, FIRST * 150),))
    required = tokenizer.count("[" + short.render(reference="E1") + "]")
    evidence, used, selected = compiler._select(
        [too_long, short],
        scope.for_home("test", store),
        tokenizer,
        required,
        2,
        Counter(),
        True,
    )
    assert used == required
    assert json.loads(evidence)[0]["candidate_id"] == "E1"
    assert selected["E1"]["canonical_id"] == short.candidate_id


def test_compact_ids_require_explicit_boolean(store, target):
    with pytest.raises(compiler.CompileError, match="INVALID_REQUEST"):
        _pack(store, "height", target, compact_ids="true")
