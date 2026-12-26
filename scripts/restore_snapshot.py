"""Restore snapshot documents. Index publication always belongs to the builders."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import stat
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("ZURVAN_ROOT") or Path(__file__).resolve().parents[1]).resolve()
SNAPSHOTS_DIR = ROOT / "dist" / "snapshots"
BACKUP_DIR = ROOT / "dist" / "backups"


def _document(root: Path, name: str) -> Path | None:
    relative = Path(name)
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"Unsafe path in tar archive: {name}")
    first = relative.parts[0]
    folded = tuple(component.casefold() for component in relative.parts)
    if folded[0] == "raw":
        raise ValueError(f"Attempted to restore into protected raw/ directory: {name}")
    # Derived SQLite files carry generation stamps, writer locks and read-only
    # readers. Restoring an old inode would also roll back the index revision.
    # Claim projections are generated exclusively from the active claim ledger.
    if folded[0] == "data" or folded[:2] == ("wiki", "claims"):
        return None
    if folded[0] == "eval" and folded[-1].startswith("provenance_real_"):
        return None
    if first not in {"wiki", "docs", "eval"} and name not in {
        "README.md", "CHANGELOG.md", "AGENTS.md"
    }:
        raise ValueError(f"Unexpected snapshot component: {name}")
    target = root
    for part in relative.parts:
        target /= part
        if target.is_symlink():
            raise ValueError(f"Unsafe path in restore destination: {name}")
    return target


def _same_file(left: Path, right: Path) -> bool:
    try:
        old = left.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(old.st_mode):
        raise ValueError("A snapshot file would replace a non-regular object")
    if old.st_size != right.stat().st_size:
        return False
    with left.open("rb") as current, right.open("rb") as proposed:
        while block := proposed.read(1024 * 1024):
            if current.read(len(block)) != block:
                return False
        return current.read(1) == b""


def safe_extract(
    tar: tarfile.TarFile, path: str = ".", *, expected: dict[str, str] | None = None
) -> int:
    """Stage all eligible documents before the first managed write."""
    from scripts import knowledge_revision as ledger

    root = Path(path).resolve()
    pending: dict[Path, Path] = {}
    checked: set[str] = set()
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=root) as workspace:
        # Read the archive once. Verify skipped database members as well when
        # a manifest is present, without writing them into the staged tree.
        for member in tar:
            target = _document(root, member.name)
            if member.isdir():
                continue
            if not member.isfile() or member.name in checked or target in pending:
                raise ValueError(f"Invalid or duplicate snapshot member: {member.name}")
            checked.add(member.name)
            if target is None and expected is None:
                continue
            incoming = tar.extractfile(member)
            if incoming is None:
                raise ValueError("Missing snapshot member data")
            staged = Path(workspace) / str(len(pending))
            digest = hashlib.sha256()
            with incoming, staged.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                while block := incoming.read(1024 * 1024):
                    if expected is not None:
                        digest.update(block)
                    if target is not None:
                        output.write(block)
            if expected is not None and expected.get(member.name) != digest.hexdigest():
                raise ValueError("Snapshot content disagrees with its manifest")
            if target is None:
                staged.unlink()
                continue
            if staged.stat().st_size != member.size:
                raise ValueError("Incomplete snapshot member")
            pending[target] = staged
        if expected is not None and checked != set(expected):
            raise ValueError("Snapshot is missing manifest members")

        # Check the local SQLite destination immediately before the ledger
        # opens it. A normal data directory can itself contain linked files.
        registry = ledger.db_path(root)
        if registry.parent.is_symlink():
            raise ValueError("Refusing a linked ledger directory")
        if any(
            registry.with_name(registry.name + suffix).is_symlink()
            for suffix in ("", "-wal", "-shm", "-journal")
        ):
            raise ValueError("Refusing a linked ledger file")
        changed = 0
        with ledger.operation(writer="cli", root=root):
            for target, staged in pending.items():
                if _same_file(target, staged):
                    continue
                ticket = ledger.plan_write(target, root=root)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, target)
                ledger.complete_write(ticket, target, root=root)
                changed += 1
        return changed


def restore_snapshot(snapshot_name: str, force: bool = False) -> None:
    if any(p.is_symlink() for p in (ROOT / "dist", SNAPSHOTS_DIR, BACKUP_DIR)):
        raise ValueError("Snapshot and backup directories must be local directories")
    archive = SNAPSHOTS_DIR / snapshot_name
    if (not snapshot_name or Path(snapshot_name).name != snapshot_name
            or archive.is_symlink() or not archive.is_file()):
        print("Snapshot not found or invalid snapshot name.")
        sys.exit(1)
    if not force:
        print("Refusing to restore and overwrite current data. Run with --force to confirm.")
        sys.exit(1)

    BACKUP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = BACKUP_DIR / f"safety_backup_{timestamp}.tar.gz"
    try:
        expected = None
        # Case-insensitive filesystems can resolve variant spellings of the
        # same archive. Still require the manifest's exact recorded name.
        folded = snapshot_name.casefold()
        if folded.startswith("zurvan_snapshot_") and folded.endswith(".tar.gz"):
            suffix = snapshot_name[len("zurvan_snapshot_"):-len(".tar.gz")]
            manifest = SNAPSHOTS_DIR / f"manifest_{suffix}.json"
            if manifest.is_symlink() or not manifest.is_file():
                raise ValueError("Missing or linked snapshot manifest")
            sidecar = json.loads(manifest.read_bytes())
            if not isinstance(sidecar, dict) or sidecar.get("snapshot_name") != snapshot_name:
                raise ValueError("Snapshot name does not match the manifest")
            expected = sidecar.get("files")
            if not isinstance(expected, dict):
                raise ValueError("Invalid snapshot manifest")
        with backup_path.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            with tarfile.open(fileobj=output, mode="w:gz", compresslevel=1) as backup:
                for name in ("wiki", "docs", "eval", "data", "README.md", "AGENTS.md", "CHANGELOG.md"):
                    if (ROOT / name).exists():
                        backup.add(ROOT / name, arcname=name)
            output.flush()
            os.fsync(output.fileno())
        print(f"Safety backup created at {backup_path.relative_to(ROOT)}")
        with tarfile.open(archive, "r:gz") as tar:
            changed = safe_extract(tar, str(ROOT), expected=expected)
        print(f"Successfully restored {changed} changed documents.")
        print("Kept the active ledger, claim projections, frozen evaluations and indexes. "
              "Check refresh status before searching.")
    except (OSError, ValueError, RuntimeError, tarfile.TarError, EOFError) as exc:
        print(f"Restore failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    import argparse

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot_name", help="Name of the snapshot in dist/snapshots/")
    parser.add_argument("--force", action="store_true", help="Force overwrite of current data")
    args = parser.parse_args()
    restore_snapshot(args.snapshot_name, args.force)
