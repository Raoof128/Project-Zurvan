import os
import tarfile
from unittest.mock import patch
from scripts.snapshot import create_snapshot, list_snapshots

def test_snapshot_create(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.snapshot.ROOT", tmp_path)
    monkeypatch.setattr("scripts.snapshot.SNAPSHOTS_DIR", tmp_path / "dist" / "snapshots")
    
    (tmp_path / "wiki").mkdir()
    with open(tmp_path / "wiki" / "index.md", "w") as f: f.write("wiki index")
    
    (tmp_path / "raw").mkdir()
    with open(tmp_path / "raw" / "secret.txt", "w") as f: f.write("secret")
    
    (tmp_path / "dist").mkdir()
    
    with open(tmp_path / "README.md", "w") as f: f.write("readme")
    
    snapshot_path_str = create_snapshot(include_raw=False)
    assert os.path.exists(snapshot_path_str)
    
    with tarfile.open(snapshot_path_str, "r:gz") as tar:
        names = tar.getnames()
        assert any(n.startswith("wiki/") or n == "wiki" for n in names)
        assert any(n == "README.md" for n in names)
        assert not any("raw" in n for n in names)
        assert not any(".git" in n for n in names)


def test_snapshot_digests_match_archived_stream_and_ignore_excluded_files(tmp_path, monkeypatch):
    import hashlib
    import json
    from pathlib import Path

    monkeypatch.setattr("scripts.snapshot.ROOT", tmp_path)
    out = tmp_path / "dist/snapshots"
    monkeypatch.setattr("scripts.snapshot.SNAPSHOTS_DIR", out)
    wiki = tmp_path / "wiki"
    (wiki / "dist").mkdir(parents=True)
    (wiki / "a.md").write_bytes(b"q" * 1500000)
    os.link(wiki / "a.md", wiki / "b.md")
    (wiki / "dist/unused").write_bytes(b"not included")
    snap = Path(create_snapshot())
    with tarfile.open(snap) as archive:
        digests = {
            m.name: hashlib.sha256(archive.extractfile(m).read()).hexdigest()
            for m in archive if m.isfile()
        }
    assert set(digests) == {"wiki/a.md", "wiki/b.md"}
    assert json.loads(next(out.glob("manifest*.json")).read_text())["files"] == digests
    assert snap.stat().st_mode & 0o077 == 0
    assert create_snapshot() != str(snap)


def test_refuses_symlinked_data_ancestor(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr("scripts.snapshot.ROOT", tmp_path)
    monkeypatch.setattr("scripts.snapshot.SNAPSHOTS_DIR", tmp_path / "dist/snapshots")
    (tmp_path / "data").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        create_snapshot()
