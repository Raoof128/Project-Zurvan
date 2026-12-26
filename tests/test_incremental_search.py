"""Task 4 uses real ledger snapshots in independent temporary stores."""

import os
import sqlite3
from contextlib import closing

import pytest

from scripts import build_snapshot, chunk, knowledge_revision as kr
from scripts import rebuild_search_index as builder
from scripts.exact_lane import page_chunks, phrase_literal_hits
from scripts.hybrid_search import search_hybrid


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(tmp_path / "data/search.sqlite"))
    monkeypatch.setenv("ZURVAN_EMBED_PROVIDER", "mock")
    monkeypatch.setenv("ZURVAN_EMBED_MODEL", "mock_model")
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(builder, "PROJECT_ROOT", tmp_path)
    (tmp_path / "wiki/claims").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "data").mkdir()
    for i in range(24):
        (tmp_path / f"wiki/p{i}.md").write_text(
            f"# Section\n\norchard{i}\n\n## Same\n\ncommon text"
        )
    (tmp_path / "docs/spec.md").write_text("originalrecord")
    (tmp_path / "wiki/claims/one.md").write_text(
        "---\nauthority: structured\nstatus: asserted\n---\n# Original\n\nsecretmarker"
    )
    kr.ensure_schema(tmp_path)
    kr.bootstrap(tmp_path, actor="test")
    return tmp_path


def build(store, *, cache=True):
    with build_snapshot.capture_build_inputs(store) as snap:
        return builder.rebuild_search_index(
            str(store / "data/search.sqlite"), snapshot=snap, incremental=True, prepare_cache=cache
        )


def connect(db):
    return closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True))


def compare_full(store):
    db = store / "data/search.sqlite"
    ref = store / "data/reference.sqlite"
    with build_snapshot.capture_build_inputs(store) as snap:
        builder.rebuild_search_index(str(ref), snapshot=snap, path_index=True)
    with connect(db) as a, connect(ref) as b:
        for sql in [
            "SELECT chunk_id,source_path,heading,text,content_hash FROM chunks ORDER BY source_path,rowid",
            "SELECT * FROM embeddings ORDER BY chunk_id",
        ]:
            assert a.execute(sql).fetchall() == b.execute(sql).fetchall()
        assert a.execute("PRAGMA foreign_key_check").fetchall() == []
        assert a.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    for term in (
        "orchard1",
        "changedmarker",
        "secretmarker",
        "common",
        "newpage",
        "originalrecord",
    ):
        assert phrase_literal_hits(db, term) == phrase_literal_hits(ref, term)

        def search(path):
            return search_hybrid(term, limit=200, db_path=str(path), hide_root=store)

        assert search(db) == search(ref)
    assert page_chunks(db, "wiki/p1.md", 50) == page_chunks(ref, "wiki/p1.md", 50)


def test_patch_matches_full_after_mixed_changes_and_sparse_rowids(store, monkeypatch):
    first = build(store)
    assert first["refresh"] == "full"
    db = store / "data/search.sqlite"
    old = store / "before.sqlite"
    os.link(db, old)
    original = old.read_bytes()
    (store / "wiki/p1.md").write_text("# Changed\n\nchangedmarker\n\n## Same\n\ncommon text")
    (store / "wiki/p5.md").unlink()
    (store / "wiki/p2.md").rename(store / "wiki/renamed.md")
    (store / "wiki/added.md").write_text("newpage")
    (store / "wiki/claims/one.md").write_text(
        "---\nauthority: structured\nstatus: retracted\n---\n# Original\n\nsecretmarker"
    )
    (store / "docs/spec.md").write_text("modified spec")
    real = chunk.extract_chunks_from_markdown
    seen = []

    def track(path, *args, **kwargs):
        seen.append(path)
        return real(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(chunk, "extract_chunks_from_markdown", track)
        result = build(store)
    assert result["refresh"] == "incremental"
    assert set(seen) == {"wiki/p1.md", "wiki/added.md", "wiki/renamed.md", "docs/spec.md"}
    assert result["computed"] == 3
    assert result["computed"] + result["reused"] == result["chunks"]
    assert db.stat().st_ino != old.stat().st_ino and old.read_bytes() == original
    assert not phrase_literal_hits(db, "secretmarker")
    assert not page_chunks(db, "wiki/p5.md", 1)
    compare_full(store)
    assert build(store)["computed"] == 0
    compare_full(store)


def test_docs_changed_without_ledger_change_and_hidden_claim_restored(store):
    build(store, cache=False)
    revision = kr.current(store).revision
    (store / "docs/spec.md").write_text("changedmarker")
    assert build(store, cache=False)["refresh"] == "incremental"
    assert kr.current(store).revision == revision
    claim = store / "wiki/claims/one.md"
    original = claim.read_text()
    claim.write_text(original.replace("asserted", "retracted"))
    build(store)
    claim.write_text(original)
    assert build(store)["refresh"] == "incremental"
    assert phrase_literal_hits(store / "data/search.sqlite", "secretmarker")
    compare_full(store)


@pytest.mark.parametrize("change", ["contract", "schema", "identity", "lineage", "many"])
def test_incompatible_or_large_changes_choose_fresh_build(store, change):
    build(store)
    db = store / "data/search.sqlite"
    if change == "many":
        for page in (store / "wiki").glob("p*.md"):
            page.write_text("newpage")
    else:
        db.chmod(0o600)
        with closing(sqlite3.connect(db)) as con:
            con.execute(
                {
                    "contract": "UPDATE index_meta SET value='obsolete' WHERE key='refresh_contract'",
                    "lineage": "DELETE FROM index_meta WHERE key='built_from_manifest'",
                    "schema": "DROP INDEX chunks_by_source_path",
                    "identity": "UPDATE index_meta SET value='{}' WHERE key='embedding_identity'",
                }[change]
            )
            con.commit()
        db.chmod(0o444)
    assert build(store)["refresh"] == "full"
    compare_full(store)


def test_unsafe_clone_never_chmods_or_writes_prior(store, monkeypatch):
    from scripts import incremental_search as inc

    build(store)
    db = store / "data/search.sqlite"
    before = db.read_bytes()
    monkeypatch.setattr(inc, "clone_file", os.link)
    with pytest.raises(RuntimeError, match="independent"):
        build(store)
    assert db.read_bytes() == before and db.stat().st_mode & 0o222 == 0
    assert not list(db.parent.glob("*.building-*"))


@pytest.mark.parametrize("damage", ["fts", "foreign", "rowid"])
def test_validation_aborts_corrupt_candidate(store, monkeypatch, damage):
    from scripts import incremental_search as inc

    build(store)
    db = store / "data/search.sqlite"
    previous = db.stat().st_ino
    (store / "wiki/p1.md").write_text("changedmarker")
    check = inc.validate

    def corrupt(con, *args, **kwargs):
        if damage == "fts":
            con.execute(
                "UPDATE chunks SET text='wrong posting' WHERE rowid=(SELECT min(rowid) FROM chunks)"
            )
            assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")
        elif damage == "rowid":
            con.execute(
                "UPDATE embeddings SET rowid=100000 WHERE rowid=(SELECT MIN(rowid) FROM embeddings)"
            )
            assert con.execute("PRAGMA foreign_key_check").fetchone() is None
        else:
            con.commit()
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute(
                "UPDATE embeddings SET chunk_id='orphan' WHERE rowid=(SELECT min(rowid) FROM embeddings)"
            )
        check(con, *args, **kwargs)

    monkeypatch.setattr(inc, "validate", corrupt)
    with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
        build(store)
    assert db.stat().st_ino == previous
    assert not list(db.parent.glob("*.building-*"))
    assert not list((db.parent / "cache").glob(".zurvan-preparing-*"))


def test_permissions_and_same_size_same_time_edits(store):
    build(store)
    spec = store / "docs/spec.md"
    prior = spec.stat()
    spec.write_text("replacedrecord")
    assert spec.stat().st_size == prior.st_size
    os.utime(spec, ns=(prior.st_atime_ns, prior.st_mtime_ns))
    result = build(store)
    assert result["indexed_pages"] == 1 and result["computed"] == 1
    assert phrase_literal_hits(store / "data/search.sqlite", "replacedrecord")
    spec.chmod(0o600 if prior.st_mode & 0o044 else 0o644)
    touched = build(store)
    assert touched["indexed_pages"] == 1 and touched["computed"] == 0
    compare_full(store)


def test_unstamped_refresh_always_rebuilds_and_quotes_db_path(store):
    db = store / "data/legacy?#%.sqlite"
    for _ in range(2):
        result = builder.rebuild_search_index(str(db), root=store, incremental=True)
        assert result["refresh"] == "full" and result["reason"] == "no ledger snapshot"
        assert builder.read_index_meta(db)["refresh_digest"]
    assert not (db.parent / "legacy").exists()


def test_published_sidecar_blocks_refresh(store):
    build(store)
    db = store / "data/search.sqlite"
    original = db.stat().st_ino
    journal = db.with_name(db.name + "-journal")
    journal.write_bytes(b"do not touch")
    with pytest.raises(RuntimeError, match="sidecar"):
        build(store)
    assert db.stat().st_ino == original and journal.read_bytes() == b"do not touch"


def test_older_snapshot_cannot_replace_newer_publication(store):
    build(store)
    db = store / "data/search.sqlite"
    with build_snapshot.capture_build_inputs(store) as stale:
        (store / "wiki/p4.md").write_text("changedmarker")
        build(store)
        current = db.stat().st_ino
        with pytest.raises(RuntimeError, match="newer search revision"):
            builder.rebuild_search_index(str(db), snapshot=stale, incremental=True)
        assert db.stat().st_ino == current
        assert phrase_literal_hits(db, "changedmarker")


def test_competing_publication_aborts_before_replace(store, monkeypatch):
    import shutil

    build(store)
    db = store / "data/search.sqlite"
    other = store / "other.sqlite"
    shutil.copy2(db, other)
    winner = other.stat().st_ino
    stamp = builder._stamp_index

    def switch(*args):
        fields = stamp(*args)
        os.replace(other, db)
        return fields

    monkeypatch.setattr(builder, "_stamp_index", switch)
    with pytest.raises(RuntimeError, match="generation changed"):
        build(store, cache=False)
    assert db.stat().st_ino == winner
    assert not list(db.parent.glob("*.building-*"))


def test_strict_inventory_refuses_symlinks_and_walk_errors(store, monkeypatch):
    from scripts import incremental_search as inc

    link = store / "docs/link.md"
    link.symlink_to(store / "wiki/p1.md")
    with pytest.raises(ValueError, match="regular Markdown"):
        inc._inventory(store)
    link.unlink()

    def denied(path, *, onerror):
        onerror(PermissionError("unreadable subtree"))

    monkeypatch.setattr(os, "walk", denied)
    with pytest.raises(PermissionError, match="unreadable subtree"):
        inc._inventory(store)


@pytest.mark.parametrize("kind", ["symlink", "pipe"])
def test_inventory_rechecks_file_type_after_scan(store, monkeypatch, kind):
    from scripts import incremental_search as inc

    victim = store / "docs/replaced.md"
    victim.write_text("original")
    scan = chunk.scan_markdown_files

    def replace_after_scan(root, *, strict):
        paths = scan(root, strict=strict)
        victim.unlink()
        if kind == "symlink":
            victim.symlink_to(store / "wiki/p1.md")
        else:
            os.mkfifo(victim)
        return paths

    monkeypatch.setattr(chunk, "scan_markdown_files", replace_after_scan)
    with pytest.raises((OSError, ValueError)):
        inc._inventory(store)


def test_inventory_keeps_relative_paths_and_all_content_bytes(store, monkeypatch):
    import hashlib
    from scripts import incremental_search as inc

    path = store / "docs/sub dir/über.md"
    path.parent.mkdir()
    payload = b"a" * (128 * 1024) + b"tail"
    path.write_bytes(payload)
    absolute = inc._inventory(store)
    assert absolute["docs/sub dir/über.md"].endswith(":" + hashlib.sha256(payload).hexdigest())
    monkeypatch.chdir(store.parent)
    relative = inc._inventory(store.relative_to(store.parent))
    assert list(absolute.items()) == list(relative.items())


def test_threshold_keeps_small_batches_but_avoids_broad_updates():
    from scripts.incremental_search import worthwhile

    assert worthwhile(8, 26)
    assert worthwhile(100, 800)
    assert not worthwhile(101, 800)


def test_rename_reuses_vectors_but_replaces_occurrences(store):
    build(store)
    db = store / "data/search.sqlite"
    old = page_chunks(db, "wiki/p1.md", 10)
    (store / "wiki/p1.md").rename(store / "wiki/moved.md")
    result = build(store)
    assert result["refresh"] == "incremental" and result["computed"] == 0
    assert not page_chunks(db, "wiki/p1.md", 10)
    moved = page_chunks(db, "wiki/moved.md", 10)
    assert len(moved) == len(old) == 2 and moved != old
    compare_full(store)


def test_refresh_rejects_mid_build_identity_change(store, monkeypatch):
    from dataclasses import replace

    build(store)
    db = store / "data/search.sqlite"
    inode = db.stat().st_ino
    (store / "wiki/p3.md").write_text("new text")
    embed = builder.get_embedding

    def drift(text):
        result = embed(text)
        if text == "new text":
            result["identity"] = replace(result["identity"], normalize=True)
        return result

    monkeypatch.setattr(builder, "get_embedding", drift)
    with pytest.raises(RuntimeError, match="identity changed"):
        build(store)
    assert db.stat().st_ino == inode


def test_touch_refreshes_freshness_without_new_vectors(store):
    from scripts.agent_workflow import _index_staleness

    build(store)
    doc = store / "docs/spec.md"
    doc.touch()
    result = build(store)
    assert result["indexed_pages"] == 1 and result["computed"] == 0
    assert _index_staleness(store, store / "data/search.sqlite") == "fresh"
    assert build(store)["indexed_pages"] == 0


@pytest.mark.parametrize("damage", ["missing", "count", "atomicity"])
def test_inventory_or_lineage_gap_forces_full_reconstruction(store, damage):
    build(store)
    db = store / "data/search.sqlite"
    db.chmod(0o600)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            {
                "missing": "DELETE FROM refresh_sources WHERE path='wiki/p1.md'",
                "count": "UPDATE refresh_sources SET chunks=0 WHERE path='wiki/p1.md'",
                "atomicity": "DELETE FROM index_meta WHERE key='built_from_atomicity'",
            }[damage]
        )
        conn.commit()
    db.chmod(0o444)
    assert build(store)["refresh"] == "full"
    assert build(store)["refresh"] == "incremental"
    compare_full(store)


def _journal(count):
    return "".join(f"# Record {i}\n\nparcel{i} harvest\n\n" for i in range(count))


def _page_rows(root):
    with connect(root / "data/search.sqlite") as db:
        return db.execute(
            "SELECT rowid,chunk_id FROM chunks WHERE source_path='wiki/log.md' ORDER BY rowid"
        ).fetchall()


@pytest.mark.parametrize("change", ["append", "truncate", "replace", "touch", "duplicate"])
def test_keep_verified_log_prefix_without_reordering(store, change):
    log = store / "wiki/log.md"
    original = _journal(100)
    log.write_text(original)
    build(store)
    prior = _page_rows(store)
    content = {
        "append": original + "# New\nnewpage",
        "truncate": _journal(80),
        "replace": original.replace("parcel75 ", "changedmarker "),
        "touch": original,
        "duplicate": _journal(65) + _journal(100) + "# New\nnewpage",
    }[change]
    log.write_text(content)
    result = build(store)
    kept = {"replace": 75, "truncate": 80}.get(change, 100)
    assert result["retained_chunks"] == kept
    assert result["computed"] + result["reused"] == result["chunks"]
    assert _page_rows(store)[:kept] == prior[:kept]
    assert len(_page_rows(store)) == (
        80 if change == "truncate" else 100 + (change in {"append", "duplicate"})
    )
    assert build(store)["indexed_pages"] == 0
    compare_full(store)


def test_changed_first_section_replaces_the_entire_suffix(store):
    log = store / "wiki/log.md"
    log.write_text(_journal(85))
    build(store)
    log.write_text("# First\nnewpage\n" + _journal(85))
    result = build(store)
    assert result["retained_chunks"] == 0
    assert result["computed"] == 1
    compare_full(store)


def test_builder_migration_is_one_exact_direction_only():
    from scripts import refresh_compatibility as compat

    assert compat.compatible_contract(compat._FROM, compat._TO)
    assert compat.compatible_contract(compat._PREFIX, compat._TO)
    assert compat.compatible_contract(compat._BULK_FTS, compat._TO)
    assert not compat.compatible_contract(compat._TO, compat._BULK_FTS)
    assert not compat.compatible_contract(compat._PREFIX, compat._BULK_FTS)
    assert not compat.compatible_contract(compat._TO, compat._PREFIX)
    assert not compat.compatible_contract(compat._FROM, compat._PREFIX)
    assert not compat.compatible_contract(compat._TO, compat._FROM)
    assert not compat.compatible_contract(compat._FROM, "unreviewed change")
    assert not compat.compatible_contract("unreviewed change", compat._TO)


def test_migration_checks_the_original_schema_and_inventory(store, monkeypatch):
    from scripts import incremental_search as inc
    from scripts import refresh_compatibility as compat

    build(store)
    current = inc._contract()
    monkeypatch.setattr(compat, "_FROM", current)
    monkeypatch.setattr(compat, "_TO", "next")
    monkeypatch.setattr(inc, "_contract", lambda: "next")
    db = store / "data/search.sqlite"
    with connect(db) as con:
        with build_snapshot.capture_build_inputs(store) as snap:
            info = inc.plan(
                str(db),
                snap.path,
                snap.stamp(),
                con,
                builder.read_index_identity(con),
                inc.generation_of(db),
            )
            assert info.patch
    db.chmod(0o600)
    with closing(sqlite3.connect(db)) as con:
        con.execute("UPDATE refresh_sources SET chunks=chunks+1")
        con.commit()
    db.chmod(0o444)
    assert build(store)["refresh"] == "full"


def test_bulk_fts_matches_per_row_scores_and_commits(store, monkeypatch):
    """Use the old row-at-a-time insertion as an independent FTS reference."""
    (store / "wiki/p3.md").write_text(
        "# Orchard\n\nFresh apple apples.\n\n"
        "## Cold store\n\nCafé, apple, apples and چهار.\n\n"
        "## Cold store\n\nCafé, apple, apples and چهار."
    )
    monkeypatch.setattr(builder, "COMMIT_EVERY", 3)
    assert build(store)["refresh"] == "full"
    db = store / "data/search.sqlite"
    with connect(db) as built, closing(sqlite3.connect(":memory:")) as baseline:
        builder._create_schema(baseline.cursor())
        for row in built.execute(
            "SELECT rowid,chunk_id,heading,text FROM chunks ORDER BY rowid"
        ):
            baseline.execute(
                "INSERT INTO chunks(rowid,chunk_id,heading,text) VALUES (?,?,?,?)", row
            )
            baseline.execute(
                "INSERT INTO chunks_fts(rowid,chunk_id,heading,text) VALUES (?,?,?,?)", row
            )
            if row[0] % 3 == 0:
                baseline.commit()
        baseline.commit()
        for expr in ('"cold store"', "apples", "cafe OR چهار", "common OR section"):
            sql = (
                "SELECT rowid,bm25(chunks_fts) FROM chunks_fts "
                "WHERE chunks_fts MATCH ? ORDER BY rowid"
            )
            expected = baseline.execute(sql, (expr,)).fetchall()
            assert expected and built.execute(sql, (expr,)).fetchall() == expected

    # Removing results that came from the bulk path must still work through
    # the external-content FTS5 deletion protocol on the next publication.
    (store / "wiki/p3.md").write_text("# Replacement\n\nnew harvest")
    assert build(store)["refresh"] == "incremental"
    with connect(db) as built:
        assert built.execute(
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'apples'"
        ).fetchone() == (0,)
    compare_full(store)


def test_reused_vectors_share_one_read_transaction(store):
    build(store)
    db = store / "data/search.sqlite"
    with closing(builder._PriorIndex(str(db))) as prior:
        assert prior.connection.in_transaction
        ids = prior.connection.execute("SELECT chunk_id FROM embeddings LIMIT 2").fetchall()
        assert len(ids) == 2
        for (chunk_id,) in ids:
            assert prior.get(chunk_id) is not None
            assert prior.connection.in_transaction
