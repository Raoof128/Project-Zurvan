import json
from pathlib import Path

from scripts.report_compose import inspect_report
from scripts.evidence_pack import inspect_evidence_pack
from scripts.review_audit import audit_data
from scripts.review_safety import get_safe_evidence_path, get_safe_report_path
from scripts.publication_safety import get_publications_dir, check_publication_safety
from scripts.publication_citations import generate_citation_appendix
from scripts.publication_templates import render_html_report

def prepare_publication(report_id: str, force: bool) -> tuple[dict, list, dict]:
    get_safe_report_path(report_id)
    report = inspect_report(report_id)
    if not report:
        raise ValueError(f"Report {report_id} not found.")
    audit = audit_data(report_id, report)
    if audit["status"] == "fail" and not force:
        raise ValueError(f"Report {report_id} failed audit. Cannot export without --force.")
    pack_id = report.get("source_pack_id")
    if pack_id:
        get_safe_evidence_path(pack_id)
    pack = (inspect_evidence_pack(pack_id) if pack_id else None) or {}
    return report, generate_citation_appendix(report, pack), audit


def export_publication(report_id: str, fmt: str, force: bool = False,
                       output_dir: Path | None = None) -> Path:
    try:
        checked = prepare_publication(report_id, force)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Malformed report or evidence pack") from exc
    return _write_publication(report_id, fmt, force, output_dir or get_publications_dir(create=False), checked)


def _write_publication(report_id: str, fmt: str, force: bool, output_dir: Path,
                       checked: tuple[dict, list, dict]) -> Path:
    report, appendix, audit = checked
    # Generate content based on format
    content_str = ""
    ext = ""
    
    if fmt == "json":
        out_data = {
            "report": report,
            "citation_appendix": appendix,
            "audit": audit
        }
        content_str = json.dumps(out_data, indent=2)
        ext = "json"
    elif fmt == "html":
        content_str = render_html_report(report, appendix)
        ext = "html"
    elif fmt == "markdown":
        # simple markdown export
        md = f"# {report.get('topic', 'Report')}\n\n"
        md += f"**ID:** {report_id}\n\n"
        
        for sec in ["claims", "decisions", "contradictions"]:
            if report.get(sec):
                md += f"## {sec.capitalize()}\n"
                for item in report[sec]:
                    md += f"- {item['excerpt']} [{item['evidence_id']}]\n"
                md += "\n"
                
        if appendix:
            md += "## Citation Appendix\n"
            for cit in appendix:
                md += f"- **[{cit['evidence_id']}]** {cit['project']} / {cit['relative_path']}: {cit['excerpt']}\n"
                
        content_str = md
        ext = "md"
    elif fmt in ("pdf", "docx"):
        from scripts.publication_documents import write_document
        sections = ("claims", "decisions", "contradictions", "graph_context")
        return write_document(report_id, fmt, output_dir, report, appendix, sections, force=force)
    else:
        raise ValueError(f"Unknown format {fmt}")
        
    # Safety Check
    safety_fails = check_publication_safety(content_str, encoded=(fmt == "json"))
    if safety_fails and not force:
        raise ValueError(f"Safety violations detected: {safety_fails}")
        
    # Write to output
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / f"{report_id}.{ext}"
    
    out_file.write_text(content_str, encoding="utf-8")
    return out_file
