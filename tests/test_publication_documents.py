"""Independent synthetic publication round trips. All source paths are disposable."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.publication_export import export_publication

RID = "report-fern"
LABEL = "Café Δ 中文"
QUOTE = 'A <script> & "quoted" <img src="https://invalid.example/a">'
DEPS = {"pdf": "pymupdf", "docx": "docx"}


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    monkeypatch.setenv("ZURVAN_SEARCH_DB", str(tmp_path / "unused.sqlite"))
    monkeypatch.setenv("ZURVAN_CONFIG_DIR", str(cfg))
    rep = cfg / "reports" / RID / "report.json"
    rep.parent.mkdir(parents=True)
    item = {
        "evidence_id": "ev-a19",
        "excerpt": QUOTE,
        "project": "ferns",
        "source_path": "wiki/sources/guide.md",
        "title": "Guide",
    }
    report = {
        "topic": LABEL,
        "report_id": RID,
        "redaction_status": "redacted",
        "template": "digest",
        "created_at": "2026-12-27",
        "source_pack_id": "pack-fern",
        "claims": [item],
        "decisions": [{**item, "excerpt": "A choice"}],
        "contradictions": [{**item, "excerpt": "Disagreement"}],
        "graph_context": [{**item, "excerpt": "A neighbour"}],
        "warnings": ["Check details."],
        "limitations": ["One paper."],
        "citations": [{"evidence_id": "ev-a19"}],
    }
    rep.write_text(json.dumps(report))
    pack = cfg / "evidence-packs/pack-fern"
    pack.mkdir(parents=True)
    (pack / "manifest.json").write_text("{}")
    items = pack / "items.json"
    items.write_text(json.dumps([item]))
    return rep, items


@pytest.mark.parametrize("fmt", DEPS)
def test_cli_document_roundtrip(local, tmp_path, fmt):
    backend = pytest.importorskip(DEPS[fmt])
    if fmt == "docx":
        rep, _ = local
        report = json.loads(rep.read_text())
        report["topic"] += " سلام دنیا 🌿"
        rep.write_text(json.dumps(report))
    repo = Path(__file__).resolve().parents[1]
    directory = tmp_path / "output"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.cli",
            "publish",
            "export",
            RID,
            "--format",
            fmt,
            "--output-dir",
            str(directory),
        ],
        env={**os.environ, "PYTHONPATH": str(repo)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    saved = directory / f"{RID}.{fmt}"
    assert saved.stat().st_mode & 0o077 == 0
    if fmt == "pdf":
        with backend.open(saved) as doc:
            text = "".join(page.get_text() for page in doc)
            assert not doc.metadata["author"]
            assert all(not page.get_links() for page in doc)
            assert all(not page.get_images() for page in doc)
    else:
        doc = backend.Document(saved)
        text = "\n".join(p.text for p in doc.paragraphs)
        assert "سلام دنیا 🌿" in text
        assert (
            not doc.core_properties.author and not doc.core_properties.last_modified_by
        )
        with ZipFile(saved) as archive:
            for name in archive.namelist():
                if name.endswith(".rels"):
                    assert b'TargetMode="External"' not in archive.read(name)
    for value in (
        RID,
        LABEL,
        "Claims",
        "Decisions",
        "Contradictions",
        "Graph Context",
        "Warnings",
        "Limitations",
        "Citation Appendix",
        "ferns / wiki/sources/guide.md",
        "Guide",
        "Hash",
        "A choice",
        "Check details.",
        "One paper.",
        "<script>",
    ):
        assert value in text
    assert text.count("[ev-a19]") == 5


@pytest.mark.parametrize("fmt", DEPS)
def test_missing_optional_dependency_and_safety_precedence(
    local, tmp_path, monkeypatch, fmt
):
    rep, items = local
    monkeypatch.setitem(sys.modules, DEPS[fmt], None)
    directory = tmp_path / "out"
    with pytest.raises(RuntimeError, match="requires the optional"):
        export_publication(RID, fmt, output_dir=directory)
    pack = json.loads(items.read_text())
    pack[0]["source_path"] = "raw/private.md"
    items.write_text(json.dumps(pack))
    with pytest.raises(ValueError, match="Safety violations"):
        export_publication(RID, fmt, output_dir=directory)
    data = json.loads(rep.read_text())
    data["redaction_status"] = "unredacted"
    rep.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="failed audit"):
        export_publication(RID, fmt, output_dir=directory)
    assert not directory.exists()


@pytest.mark.parametrize("damage", [None, {}, ["invalid"], "\x00", "\ud800"])
def test_malformed_document_fails_before_render(local, tmp_path, damage):
    rep, _ = local
    data = json.loads(rep.read_text())
    data["claims"][0]["excerpt"] = damage
    rep.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="invalid text"):
        export_publication(RID, "docx", force=True, output_dir=tmp_path)
    assert not (tmp_path / f"{RID}.docx").exists()


def test_document_refuses_linked_and_protected_outputs(local, tmp_path):
    destination = tmp_path / "real"
    destination.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(destination, target_is_directory=True)
    for path in (linked, linked / "nested", tmp_path / "raw", tmp_path / ".git"):
        with pytest.raises(ValueError, match="Refusing"):
            export_publication(RID, "docx", output_dir=path)
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (destination / f"{RID}.pdf").symlink_to(victim)
    with pytest.raises(ValueError, match="Refusing"):
        export_publication(RID, "pdf", output_dir=destination)
    assert victim.read_bytes() == b"keep"


def test_failed_replace_preserves_previous_and_cleans_stage(
    local, tmp_path, monkeypatch
):
    from scripts import publication_documents as documents

    output = tmp_path / "out"
    output.mkdir()
    prior = output / f"{RID}.pdf"
    prior.write_bytes(b"previous")
    monkeypatch.setattr(documents, "_pdf", lambda rows: b"new")

    def refuse(*_):
        raise OSError("cannot replace")

    monkeypatch.setattr(documents.os, "replace", refuse)
    with pytest.raises(OSError, match="cannot replace"):
        export_publication(RID, "pdf", output_dir=output)
    assert list(output.iterdir()) == [prior]
    assert prior.read_bytes() == b"previous"


def test_pdf_long_word_and_page_breaks_preserve_end(local, tmp_path):
    pdf = pytest.importorskip("pymupdf")
    rep, _ = local
    data = json.loads(rep.read_text())
    data["topic"] = "Archive"
    data["claims"][0]["excerpt"] = (
        "w" * 170 + " Lengthy field notes." * 350 + " ENDNOTE"
    )
    rep.write_text(json.dumps(data))
    with pdf.open(export_publication(RID, "pdf", output_dir=tmp_path)) as doc:
        assert len(doc) > 1
        text = "".join(p.get_text() for p in doc)
        assert "ENDNOTE" in text and "w" * 170 in "".join(text.split())


def test_pdf_refuses_missing_glyphs(local, tmp_path, monkeypatch):
    pdf = pytest.importorskip("pymupdf")
    monkeypatch.setattr(pdf.Page, "get_text", lambda *_: "missing")
    with pytest.raises(ValueError, match="preserve all text"):
        export_publication(RID, "pdf", output_dir=tmp_path)
    assert not (tmp_path / f"{RID}.pdf").exists()


def test_bundle_remains_text_only_without_renderers(local, tmp_path, monkeypatch):
    from scripts.publication_bundle import create_bundle

    for dependency in DEPS.values():
        monkeypatch.setitem(sys.modules, dependency, None)
    with ZipFile(create_bundle(RID, "zip", output_dir=tmp_path)) as archive:
        assert set(archive.namelist()) == {
            f"{RID}.json",
            f"{RID}.md",
            f"{RID}.html",
            "manifest.json",
        }
        assert b"wiki/sources/guide.md" in archive.read(f"{RID}.md")


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin system aliases")
def test_darwin_tmpdir_alias(local):
    import tempfile

    with tempfile.TemporaryDirectory(dir="/var/tmp") as folder:
        pytest.importorskip("docx")
        output = export_publication(RID, "docx", output_dir=Path(folder))
        assert output.parent == Path(folder).resolve()
        assert output.is_file()


def test_default_document_directory_must_not_be_linked(local, tmp_path):
    target = tmp_path / "other"
    target.mkdir()
    (tmp_path / "config/publications").symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="Refusing linked"):
        export_publication(RID, "docx")
    assert not list(target.iterdir())
