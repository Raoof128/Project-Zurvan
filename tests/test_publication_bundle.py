import pytest
import os
import json
from scripts.publication_bundle import create_bundle

def test_create_bundle(tmp_path, monkeypatch):
    config_dir = tmp_path / "config"
    monkeypatch.setattr(os, "environ", {"ZURVAN_CONFIG_DIR": str(config_dir)})
    
    rep_dir = config_dir / "reports" / "report-bundle"
    rep_dir.mkdir(parents=True)
    (rep_dir / "report.json").write_text(json.dumps({
        "report_id": "report-bundle",
        "redaction_status": "redacted",
        "topic": "test",
        "template": "digest",
        "created_at": "2026-05-31",
        "source_pack_id": "pack-1",
        "citations": [],
        "claims": [],
        "warnings": []
    }))
    
    b_dir = create_bundle("report-bundle")
    assert b_dir.is_dir()
    
    assert (b_dir / "report-bundle.html").exists()
    assert (b_dir / "report-bundle.md").exists()
    assert (b_dir / "report-bundle.json").exists()
    
    man = json.loads((b_dir / "manifest.json").read_text())
    assert "report-bundle.html" in man["files"]
    
    # Test zip
    b_zip = create_bundle("report-bundle", fmt="zip")
    assert b_zip.is_file()
    assert b_zip.suffix == ".zip"


def test_bundle_checks_once_preserves_prior_output_and_accepts_yaml(tmp_path, monkeypatch):
    from unittest.mock import patch
    from scripts.publication_export import inspect_report

    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(tmp_path))
    src = tmp_path / "reports/report-orchard/report.json"
    src.parent.mkdir(parents=True)
    data = {
        "report_id": "report-orchard", "redaction_status": "redacted",
        "topic": "tags:\norchard", "citations": [], "template": "digest",
        "claims": [], "warnings": [], "created_at": "2026-12-27",
    }
    src.write_text(json.dumps(data))
    with patch("scripts.publication_export.inspect_report", wraps=inspect_report) as read:
        out = create_bundle("report-orchard")
        assert read.call_count == 1
    manifest = (out / "manifest.json").read_bytes()
    assert create_bundle("report-orchard", "zip").is_file()
    assert (out / "manifest.json").read_bytes() == manifest
    data["topic"] = r"C:\private\note.md"
    src.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="audit"):
        create_bundle("report-orchard")
    assert (out / "manifest.json").read_bytes() == manifest
