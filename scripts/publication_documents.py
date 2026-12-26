"""Local publication renderers. All user content enters as literal text."""

from __future__ import annotations

import html
import io
import os
import re
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path

from scripts.publication_safety import check_publication_safety
from scripts.review_safety import validate_id_slug

Blocks = list[tuple[str, str]]
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _text(value: object) -> str:
    if not isinstance(value, str) or _INVALID.search(value):
        raise ValueError(
            "Publication contains invalid text or unsupported control characters"
        )
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _blocks(
    report_id: str, report: dict, appendix: list, sections: tuple[str, ...]
) -> Blocks:
    if (
        not validate_id_slug(report_id)
        or report.get("report_id", report_id) != report_id
    ):
        raise ValueError("Invalid or mismatched publication ID")
    rows = [
        ("title", _text(report.get("topic", "Report"))),
        ("meta", f"Report ID  {report_id}"),
    ]
    for key, label in (("template", "Template"), ("created_at", "Created")):
        if key in report:
            rows.append(("meta", f"{label}  {_text(report[key])}"))
    for key in sections:
        items = report.get(key, [])
        if not isinstance(items, list):
            raise ValueError("Invalid report section")
        if items:
            rows.append(("heading", key.replace("_", " ").title()))
        for item in items:
            if not isinstance(item, dict) or not _text(item.get("evidence_id")).strip():
                raise ValueError("Invalid evidence item")
            rows.append(
                ("body", f"{_text(item.get('excerpt'))} [{item['evidence_id']}]")
            )
    for key in ("limitations", "warnings"):
        values = report.get(key, [])
        if not isinstance(values, list):
            raise ValueError("Invalid report notes")
        if values:
            rows.append(("heading", key.title()))
            rows.extend(("body", _text(value)) for value in values)
    if appendix:
        rows.append(("heading", "Citation Appendix"))
    for entry in appendix:
        ref = _text(entry["evidence_id"])
        location = f"{_text(entry['project'])} / {_text(entry['relative_path'])}"
        rows.append(("reference", f"[{ref}] {location}"))
        if entry["title"]:
            rows.append(("body", _text(entry["title"])))
        rows.append(("body", _text(entry["excerpt"])))
        if entry["content_hash"]:
            rows.append(("meta", f"Hash  {_text(entry['content_hash'])}"))
    return rows


def _docx(rows: Blocks) -> bytes:
    try:
        from docx import Document
        from docx.shared import Pt
    except ImportError as exc:
        raise RuntimeError(
            "DOCX export requires the optional python-docx package"
        ) from exc

    document = Document()
    props = document.core_properties
    props.author = props.last_modified_by = props.comments = ""
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)
    for kind, text in rows:
        if kind in ("title", "heading"):
            document.add_heading(text, level=0 if kind == "title" else 1)
        else:
            paragraph = document.add_paragraph()
            run = paragraph.add_run(text)
            if kind == "reference":
                run.bold = True
                paragraph.paragraph_format.keep_with_next = True
            if kind == "meta":
                run.font.size = Pt(10)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _markup(text: str) -> str:
    # Story does not wrap an unbroken identifier by itself. Insert optional
    # breaks before escaping so no user text can ever become an HTML tag.
    def wrap(match: re.Match) -> str:
        word = match.group()
        return "\u200b".join(word[i : i + 20] for i in range(0, len(word), 20))

    return html.escape(re.sub(r"\S{31,}", wrap, text)).replace("\n", "<br>")


def _pdf(rows: Blocks) -> bytes:
    try:
        import pymupdf as pdf
    except ImportError as exc:
        raise RuntimeError("PDF export requires the optional PyMuPDF package") from exc

    tags = {"title": "h1", "heading": "h2", "meta": "p", "reference": "p", "body": "p"}
    markup = "".join(
        f'<{tags[kind]} class="{kind}">{_markup(text)}</{tags[kind]}>'
        for kind, text in rows
    )
    css = """
        body { font-family: serif; font-size: 12pt; line-height: 1.35; }
        h1 { color: #16344f; font-size: 21pt; }
        h2 { color: #23506f; font-size: 15pt; }
        .meta { color: #465764; font-size: 10pt; }
        .reference { font-weight: bold; }
    """
    buf = io.BytesIO()
    writer = pdf.DocumentWriter(buf)
    page = pdf.paper_rect("letter")
    try:
        story = pdf.Story(html=markup, user_css=css)
        story.write(writer, lambda *_: (page, page + (60, 60, -60, -60), None))
    finally:
        writer.close()
    result = buf.getvalue()

    # A missing fallback font or clipped word can yield a valid but incomplete
    # PDF. Compare normalized extracted text before publishing any bytes.
    def normalized(text: str) -> str:
        return "".join(unicodedata.normalize("NFKC", text).split())

    with pdf.open(stream=result, filetype="pdf") as check:
        actual = "".join(sheet.get_text() for sheet in check)
    if normalized(actual) != normalized("".join(text for _, text in rows)):
        raise ValueError("PDF could not preserve all text with local fonts. Use DOCX.")
    return result


def write_document(
    report_id: str,
    fmt: str,
    output_dir: Path,
    report: dict,
    appendix: list,
    sections: tuple[str, ...],
    *,
    force: bool,
) -> Path:
    """Validate the visible text, render locally, then replace one private file."""
    rows = _blocks(report_id, report, appendix, sections)
    problems = check_publication_safety("\n".join(text for _, text in rows))
    if problems and not force:
        raise ValueError(f"Safety violations detected: {problems}")
    directory = output_dir.absolute()
    if any(part.casefold() in {"raw", ".git"} for part in directory.parts):
        raise ValueError("Refusing protected publication directory")
    # macOS exposes its temporary folders via these exact system aliases.
    # Translate only that first component, preserving all user-controlled
    # ancestors for the checks below.
    if sys.platform == "darwin" and directory.parts[1:2] in (("var",), ("tmp",)):
        alias = Path("/") / directory.parts[1]
        standard = Path("/private") / alias.name
        if alias.is_symlink() and alias.resolve() == standard:
            directory = standard.joinpath(*directory.parts[2:])
    if any(path.is_symlink() for path in (directory, *directory.parents)):
        raise ValueError("Refusing linked publication directory")
    target = directory / f"{report_id}.{fmt}"
    try:
        mode = target.lstat().st_mode
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(mode):
            raise ValueError("Refusing linked or special publication target")
    content = {"pdf": _pdf, "docx": _docx}[fmt](rows)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=directory) as private:
        staged = Path(private) / "document"
        with staged.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(staged, target)
    return target
