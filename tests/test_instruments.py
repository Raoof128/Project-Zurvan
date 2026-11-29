"""Plan 3 — the instrument leaves git.

`eval/search_gold.jsonl` was TRACKED while Boundary's policy says
INSTRUMENT -> PUBLIC_ARTIFACT is blocked, so Boundary could not be enabled
against this repository without blocking it. The cleartext moves to a local-only
directory; git keeps an integrity manifest that cannot reconstruct the items.
"""
import json

import pytest

from scripts import instruments


def test_cleartext_resolves_to_the_local_store_not_the_repo(tmp_path, monkeypatch):
    local = tmp_path / "instruments"
    local.mkdir()
    (local / "search_gold.jsonl").write_text('{"query":"a","expected_paths":["x.md"]}\n',
                                             encoding="utf-8")
    monkeypatch.setattr(instruments, "INSTRUMENT_DIR", local)
    assert instruments.gold_path() == local / "search_gold.jsonl"


def test_a_missing_instrument_fails_loudly_not_silently(tmp_path, monkeypatch):
    """A silently-empty gold set would report 0/0 and look like a passing eval."""
    monkeypatch.setattr(instruments, "INSTRUMENT_DIR", tmp_path / "nothing")
    monkeypatch.setattr(instruments, "LEGACY_DIR", tmp_path / "also-nothing")
    with pytest.raises(instruments.InstrumentMissing):
        instruments.gold_path()


def test_the_manifest_cannot_reconstruct_the_items(tmp_path, monkeypatch):
    """The tracked side must not be a confirmation oracle.

    Per-item digests of a ~50-byte natural-language query would let anyone
    holding a candidate confirm it. The manifest therefore carries a count and
    one whole-file digest, and reports reference items by INDEX.
    """
    local = tmp_path / "instruments"; local.mkdir()
    src = local / "search_gold.jsonl"
    src.write_text('{"query":"secret probe one"}\n{"query":"secret probe two"}\n',
                   encoding="utf-8")
    monkeypatch.setattr(instruments, "INSTRUMENT_DIR", local)
    m = instruments.build_manifest()
    blob = json.dumps(m)
    assert m["n_items"] == 2
    assert len(m["sha256"]) == 64
    assert "secret probe" not in blob
    assert "items" not in m and "item_ids" not in m


def test_verify_detects_a_changed_instrument(tmp_path, monkeypatch):
    local = tmp_path / "instruments"; local.mkdir()
    src = local / "search_gold.jsonl"
    src.write_text('{"query":"one"}\n', encoding="utf-8")
    monkeypatch.setattr(instruments, "INSTRUMENT_DIR", local)
    manifest = instruments.build_manifest()
    instruments.verify(manifest)
    src.write_text('{"query":"one"}\n{"query":"two"}\n', encoding="utf-8")
    with pytest.raises(instruments.InstrumentMismatch):
        instruments.verify(manifest)


def test_the_live_instrument_is_not_tracked_by_git():
    """The whole point of Plan 3. Runs against the real repository."""
    import subprocess
    from scripts.config import PROJECT_ROOT
    # pinned to the repo, not the cwd: from another directory this was vacuous
    tracked = subprocess.run(["git", "-C", str(PROJECT_ROOT), "ls-files", "--error-unmatch",
                              "eval/search_gold.jsonl"],
                             capture_output=True, text=True)
    assert "did not match" in tracked.stderr, tracked.stderr  # git ran, in a repo
    tracked = tracked.stdout.strip()
    assert not tracked, "the instrument cleartext is still tracked in git"


def test_the_manifest_is_tracked_so_integrity_survives_a_clone():
    import subprocess
    tracked = subprocess.run(["git", "ls-files", "eval/search_gold.manifest.json"],
                             capture_output=True, text=True).stdout.strip()
    assert tracked, "the integrity manifest must be tracked"


def test_no_instrument_item_falls_below_the_registration_floor():
    """Items shorter than MIN_LITERAL_LEN are silently unprotected.

    Measured 2026-09-16: the shortest live item is 24 B against a floor of 8, and
    49 of 50 items sit below the 64-byte D1 threshold — so D2 registration is the
    only protection for almost the whole instrument. This fails the moment a
    shorter item is added, instead of letting it disappear.
    """
    import json
    from scripts.boundary.scan import MIN_LITERAL_LEN
    from scripts.instruments import gold_path
    items = [json.loads(l)["query"] for l in open(gold_path(), encoding="utf-8") if l.strip()]
    too_short = [i for i, q in enumerate(items, 1) if len(q.encode()) < MIN_LITERAL_LEN]
    assert not too_short, f"instrument items below the D2 floor: {too_short}"


# ── what counts as an instrument ITEM (2026-11-29) ───────────────────────────
#
# `boundary audit` blocked 23 of 669 tracked files. Six of the seven D2
# INSTRUMENT spans in already-public files were not evaluation items at all:
# they were the `notes` ANNOTATION on gold INDEX 7, 20, 29, 37, 39 and 46, which
# are short remarks written in this project's own vocabulary ("...architecture",
# "...quality gate"). `_instrument_literals` registered every JSON string field
# of >= MIN_LITERAL_LEN bytes, so 50 items produced 100 literals, and the
# annotation half matched ordinary prose in README.md, CHANGELOG.md, docs/ and
# scripts/ forever.
#
# This is the false-positive mechanism, not a judgement call: an annotation
# cannot be leaked, because holding it tells you nothing about which documents
# the item expects. Registering it only drowns the real signal — and it did:
# the one genuine collision (gold INDEX 0, whose QUERY is verbatim in the frozen
# `eval/provenance_real_*.jsonl`) sat in a list of 23 blocked files for two
# weeks, indistinguishable from the noise.

def test_an_annotation_is_not_registered_as_an_instrument_literal(tmp_path):
    """The `notes` field is a remark ABOUT an item, never the item."""
    from scripts.boundary.scan import _instrument_literals
    data = json.dumps({"query": "which decision delayed vector search and why",
                       "expected_paths": ["wiki/decisions/x.md"],
                       "notes": "architecture overview"}).encode() + b"\n"

    yielded = list(_instrument_literals(data))

    assert "which decision delayed vector search and why" in yielded
    assert "architecture overview" not in yielded, (
        "an annotation field was registered as a protected literal; it matches "
        "ordinary prose and produces permanent false positives")


def test_the_live_instrument_registers_one_literal_per_item(tmp_path):
    """50 items must yield 50 literals, not 100.

    The count is the whole finding: a registry twice the size of the instrument
    is half noise.
    """
    from scripts.boundary.scan import _instrument_literals
    from scripts.instruments import gold_path
    raw = open(gold_path(), "rb").read()
    n_items = sum(1 for line in raw.decode("utf-8").splitlines() if line.strip())

    literals = list(_instrument_literals(raw))

    # bound to an int FIRST: `assert len(literals) == n` lets pytest's assertion
    # introspection print the list, which puts gold items in the test log — the
    # exact disclosure this module exists to prevent. Found by running it.
    n_literals = len(literals)

    assert n_literals == n_items, (
        f"{n_literals} literals for {n_items} items: a non-item field is "
        "still being registered")


def test_every_field_of_a_protected_instrument_is_classified():
    """Fail-closed on schema drift.

    A new field is registered by default (over-registration is noise; silent
    under-registration would leave the instrument unprotected) — but it must not
    stay unclassified, because nobody would notice the noise until an audit
    blocked an unrelated file. A new field name fails here instead.
    """
    from scripts.boundary.scan import ANNOTATION_FIELDS, ITEM_FIELDS
    from scripts.instruments import gold_path
    seen = set()
    for line in open(gold_path(), encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        seen.update(k for k, v in obj.items() if isinstance(v, str))

    unclassified = sorted(seen - ITEM_FIELDS - ANNOTATION_FIELDS)
    assert not unclassified, (
        f"unclassified string field(s) in the live instrument: {unclassified}; "
        "add each to ITEM_FIELDS or ANNOTATION_FIELDS in scripts/boundary/scan.py")


def test_a_bare_line_instrument_is_still_registered_whole(tmp_path):
    """Not every instrument is JSON. A plain-text item has no field name to
    classify, so it must keep being registered exactly as before."""
    from scripts.boundary.scan import _instrument_literals

    yielded = list(_instrument_literals(b"a plain text gold item\nshort\n"))

    assert "a plain text gold item" in yielded
    assert "short" not in yielded          # still below MIN_LITERAL_LEN
