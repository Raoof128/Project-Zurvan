# Publication export formats

Validate the report and inspect the [citation appendix](citation-appendix.md)
before sharing any [local publication](overview.md).

```bash
zurvan publish validate REPORT_ID
zurvan publish export REPORT_ID --format pdf
zurvan publish export REPORT_ID --format docx
```

The default directory is `~/.zurvan/publications/`. A `ZURVAN_CONFIG_DIR`
override relocates it. Use `--output-dir DIRECTORY` for a different private
directory. Export replaces the file for that report ID and format.

- `markdown` includes supported sections and the citation appendix.
- `json` includes the report, citation appendix and audit.
- `html` renders a printable local report.
- `pdf` needs the optional **PyMuPDF** package with the `pymupdf` import
  and Story support. It paginates locally with embedded fonts. Very long
  words can wrap. The exporter checks extracted text after normalizing
  compatibility characters and whitespace. It refuses a mismatch, for
  example when the available fonts cannot represent a script or emoji.
  In that case use DOCX and check the result with the intended fonts.
- `docx` needs the optional **python-docx** package. It creates editable
  paragraphs and headings with empty author and last-editor fields.

Install optional packages in the Python environment used by Zurvan. Neither
format requires a running office application, a browser or a network service.
Both use literal text for claims, decisions, contradictions, graph context,
limitations, warnings and citations when present. A missing citation source
appears as `MISSING`. Resolve this before sharing.

PDF and DOCX exports run the existing [safety checks](safety.md) on the
visible text and stage private files before replacing a regular destination.
Linked outputs and protected directories are refused. The existing
`--force` option overrides content checks. It cannot enable unsupported text
or bypass destination safeguards. Review content and layout before sharing.
Bundles continue to contain HTML, Markdown, JSON and the bundle manifest.
