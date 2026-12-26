"""Create local publication bundles from a single audited report generation."""

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from scripts.publication_export import _write_publication, prepare_publication
from scripts.publication_safety import get_publications_dir


def create_bundle(report_id: str, fmt: str = "directory", force: bool = False,
                  output_dir: Path | None = None) -> Path:
    if fmt not in {"zip", "directory"}:
        raise ValueError("Unsupported bundle format")
    checked = prepare_publication(report_id, force)
    output_dir = output_dir or get_publications_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    name = f"bundle_{report_id}"
    destination = output_dir / name
    # A failed check on the last format must leave the previous bundle intact.
    with tempfile.TemporaryDirectory(dir=output_dir) as tmp:
        staged = Path(tmp) / name
        digests = {}
        for kind in ("html", "markdown", "json"):
            path = _write_publication(report_id, kind, force, staged, checked)
            digests[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {"report_id": report_id, "bundle_format": fmt, "files": digests}
        (staged / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if fmt == "zip":
            archive = shutil.make_archive(str(staged), "zip", str(staged))
            destination = output_dir / f"{name}.zip"
            os.replace(archive, destination)
            return destination

        if destination.is_symlink():
            raise ValueError("Refusing linked output directory")
        previous = Path(tmp) / "previous"
        if destination.exists():
            if not destination.is_dir():
                raise ValueError("Bundle destination must be a directory")
            os.replace(destination, previous)
        try:
            os.replace(staged, destination)
        except OSError:
            if previous.exists():
                os.replace(previous, destination)
            raise
    return destination
