"""Build private release archives with digests of the actual archived bytes."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import tarfile
import tempfile
from pathlib import Path
from typing import BinaryIO

ROOT = Path(os.environ.get("ZURVAN_ROOT") or Path(__file__).resolve().parents[1]).resolve()
SNAPSHOTS_DIR = ROOT / "dist" / "snapshots"
_OMIT = {".git", ".venv", "__pycache__", "dist"}


class _DigestReader:
    def __init__(self, source: BinaryIO):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size: int) -> bytes:
        block = self.source.read(size)
        self.digest.update(block)
        return block


def _add_tree(tar: tarfile.TarFile, path: Path, files: dict[str, str]) -> None:
    if path.name in _OMIT:
        return
    name = path.relative_to(ROOT).as_posix()
    if path.is_symlink():
        raise ValueError(f"Cannot snapshot a symbolic link: {name}")
    if path.is_dir():
        tar.addfile(tar.gettarinfo(str(path), arcname=name))
        for child in sorted(path.iterdir()):
            _add_tree(tar, child, files)
        return
    if not path.is_file():
        raise ValueError(f"Cannot snapshot a special file: {name}")

    # Read and hash the very same open descriptor. A concurrent atomic
    # publication cannot make the manifest describe a later generation.
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        info = tar.gettarinfo(arcname=name, fileobj=source)
        reader = _DigestReader(source)
        tar.addfile(info, reader)
        after = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError(f"Source changed during snapshot: {name}")
        files[name] = reader.digest.hexdigest()


def create_snapshot(include_raw: bool = False) -> str:
    if any(p.is_symlink() for p in (ROOT / "dist", SNAPSHOTS_DIR, ROOT / "data")):
        raise ValueError("Refused linked snapshot or data directory")
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    name = f"zurvan_snapshot_{timestamp}.tar.gz"
    snapshot_path = SNAPSHOTS_DIR / name
    manifest_path = SNAPSHOTS_DIR / f"manifest_{timestamp}.json"
    files: dict[str, str] = {}
    components = [
        "wiki", "docs", "eval", "README.md", "AGENTS.md",
        "CHANGELOG.md", "data/search.sqlite", "data/graph.sqlite",
    ]
    if include_raw:
        components.append("raw")
    print(f"Creating snapshot {name}...")
    with tempfile.TemporaryDirectory(dir=SNAPSHOTS_DIR) as temp:
        archive = Path(temp) / name
        manifest = Path(temp) / manifest_path.name
        # Store hard-linked files as independent regular members. Restore
        # refuses links, and a hard link also needs a complete digest.
        with tarfile.open(archive, "w:gz", compresslevel=1, dereference=True,
                          copybufsize=1024 * 1024) as tar:
            for component in components:
                path = ROOT / component
                if path.exists():
                    _add_tree(tar, path, files)
        manifest.write_text(json.dumps({
            "timestamp": timestamp, "files": files,
            "version": "0.8.0-dev", "snapshot_name": name,
        }, indent=2), encoding="utf-8")
        manifest.chmod(0o600)
        archive.chmod(0o600)
        os.replace(manifest, manifest_path)
        os.replace(archive, snapshot_path)
    print(f"Snapshot created successfully at {snapshot_path.relative_to(ROOT)}")
    print(f"Manifest created at {manifest_path.relative_to(ROOT)}")
    return str(snapshot_path)


def list_snapshots():
    if any(p.is_symlink() for p in (ROOT / "dist", SNAPSHOTS_DIR, ROOT / "data")):
        raise ValueError("Refused linked snapshot or data directory")
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    snapshots = list(SNAPSHOTS_DIR.glob("zurvan_snapshot_*.tar.gz"))
    
    if not snapshots:
        print("No snapshots found.")
        return
        
    print("Available Snapshots:")
    for s in sorted(snapshots, reverse=True):
        size_mb = s.stat().st_size / (1024 * 1024)
        time_str = datetime.datetime.fromtimestamp(s.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        print(f"- {s.name} ({size_mb:.2f} MB, {time_str})")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["create", "list"])
    parser.add_argument("--include-raw", action="store_true")
    args = parser.parse_args()
    
    if args.action == "create":
        create_snapshot(args.include_raw)
    elif args.action == "list":
        list_snapshots()
