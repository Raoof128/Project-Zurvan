import os
import tarfile
import pytest
from unittest.mock import patch
from scripts.restore_snapshot import restore_snapshot, safe_extract

def test_restore_refuses_without_force(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("scripts.restore_snapshot.ROOT", tmp_path)
    monkeypatch.setattr("scripts.restore_snapshot.SNAPSHOTS_DIR", tmp_path / "dist" / "snapshots")
    
    (tmp_path / "dist" / "snapshots").mkdir(parents=True)
    snap = tmp_path / "dist" / "snapshots" / "test.tar.gz"
    with tarfile.open(snap, "w:gz") as tar:
        pass
        
    with pytest.raises(SystemExit):
        restore_snapshot("test.tar.gz", force=False)
        
    captured = capsys.readouterr()
    assert "Refusing to restore" in captured.out

def test_restore_creates_backup_and_restores(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.restore_snapshot.ROOT", tmp_path)
    monkeypatch.setattr("scripts.restore_snapshot.SNAPSHOTS_DIR", tmp_path / "dist" / "snapshots")
    monkeypatch.setattr("scripts.restore_snapshot.BACKUP_DIR", tmp_path / "dist" / "backups")
    
    (tmp_path / "dist" / "snapshots").mkdir(parents=True)
    snap = tmp_path / "dist" / "snapshots" / "test.tar.gz"
    
    # Create fake content to restore
    (tmp_path / "fake").mkdir()
    with open(tmp_path / "fake" / "content.md", "w") as f:
        f.write("content")
        
    with tarfile.open(snap, "w:gz") as tar:
        tar.add(tmp_path / "fake" / "content.md", arcname="wiki/content.md")
        
    restore_snapshot("test.tar.gz", force=True)
    
    # check backup created
    backups = list((tmp_path / "dist" / "backups").glob("*.tar.gz"))
    assert len(backups) == 1
    
    # check restored file
    assert (tmp_path / "wiki" / "content.md").exists()

def test_safe_extract_blocks_traversal(tmp_path):
    class FakeMember:
        def __init__(self, name):
            self.name = name
            
    tar = type("FakeTar", (), {"__iter__": lambda self: iter([FakeMember("../evil.txt")])})()
    
    with pytest.raises(Exception, match="Unsafe path"):
        safe_extract(tar, path=str(tmp_path))

def test_safe_extract_blocks_raw(tmp_path):
    class FakeMember:
        def __init__(self, name):
            self.name = name
            
    tar = type("FakeTar", (), {"__iter__": lambda self: iter([FakeMember("raw/secret.txt")])})()
    
    with pytest.raises(Exception, match="protected raw/ directory"):
        safe_extract(tar, path=str(tmp_path))


def test_restore_keeps_indexes_and_frozen_inputs_and_checks_all_members(tmp_path):
    from io import BytesIO

    from scripts import knowledge_revision as ledger

    def snapshot(names):
        data = BytesIO()
        with tarfile.open(fileobj=data, mode="w") as tar:
            for name in names:
                info = tarfile.TarInfo(name)
                info.size = 3
                tar.addfile(info, BytesIO(b"new"))
        data.seek(0)
        return tarfile.open(fileobj=data, mode="r")

    (tmp_path / "wiki").mkdir()
    page = tmp_path / "wiki/note.md"
    page.write_bytes(b"old")
    ledger.ensure_schema(tmp_path)
    ledger.bootstrap(tmp_path, actor="qa")
    with snapshot(["wiki/note.md", "../wrong"]) as archive, pytest.raises(ValueError):
        safe_extract(archive, str(tmp_path))
    assert page.read_bytes() == b"old"
    protected = ["data/search.sqlite", "data/graph.sqlite", "eval/provenance_real_fixture.jsonl"]
    for name in protected:
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"old")
        target.chmod(0o444)
    revision = ledger.current(tmp_path).revision
    for count in (1, 0):
        with snapshot(["wiki/note.md", *protected]) as archive:
            assert safe_extract(archive, str(tmp_path)) == count
        assert page.read_bytes() == b"new"
        assert page.stat().st_mode & 0o077 == 0
        assert ledger.current(tmp_path).revision == revision + 1
        assert all((tmp_path / name).read_bytes() == b"old" for name in protected)


def test_restore_filters_case_aliases_and_linked_parents(tmp_path):
    from scripts.restore_snapshot import _document

    assert _document(tmp_path, "wiki/CLAIMS/current.md") is None
    assert _document(tmp_path, "eval/Provenance_Real_1.jsonl") is None
    with pytest.raises(ValueError):
        _document(tmp_path, "RAW/untouched.md")
    (tmp_path / "docs").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        _document(tmp_path, "docs/index.md")


def test_own_archive_requires_matching_manifest_before_changes(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from scripts import snapshot, restore_snapshot as restore

    directory = tmp_path / "dist/snapshots"
    for module in (snapshot, restore):
        monkeypatch.setattr(module, "ROOT", tmp_path)
        monkeypatch.setattr(module, "SNAPSHOTS_DIR", directory)
    monkeypatch.setattr(restore, "BACKUP_DIR", tmp_path / "dist/backups")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    page = wiki / "index.md"
    page.write_text("first")
    archive = Path(snapshot.create_snapshot())
    page.write_text("second")
    manifest = next(directory.glob("manifest_*.json"))
    original = manifest.read_bytes()
    damaged = json.loads(original)
    damaged["files"]["wiki/index.md"] = "0" * 64
    manifest.write_text(json.dumps(damaged))
    with pytest.raises(SystemExit):
        restore.restore_snapshot(archive.name, force=True)
    assert page.read_text() == "second"
    # Exercise the alias even on a case-sensitive filesystem.
    alias = archive.with_name(archive.name.upper())
    if not alias.exists():
        alias.hardlink_to(archive)
    with pytest.raises(SystemExit):
        restore.restore_snapshot(alias.name, force=True)
    assert page.read_text() == "second"
    manifest.write_bytes(original)
    restore.restore_snapshot(archive.name, force=True)
    assert page.read_text() == "first"


def test_restore_refuses_linked_data_before_ledger_open(tmp_path):
    other = tmp_path / "outside"
    other.mkdir()
    (tmp_path / "data").symlink_to(other)
    with pytest.raises(ValueError, match="ledger directory"):
        safe_extract([], str(tmp_path))
    assert not list(other.iterdir())


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_restore_refuses_linked_ledger_files(tmp_path, suffix):
    from scripts import knowledge_revision as ledger

    outside = tmp_path / "outside"
    outside.write_bytes(b"unchanged")
    registry = ledger.db_path(tmp_path)
    registry.parent.mkdir()
    registry.with_name(registry.name + suffix).symlink_to(outside)
    with pytest.raises(ValueError, match="linked ledger file"):
        safe_extract([], str(tmp_path))
    assert outside.read_bytes() == b"unchanged"
