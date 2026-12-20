# Publication export formats

Use `zurvan publish export REPORT_ID --format markdown` with a validated report.

- `markdown` renders supported sections and a citation appendix when available.
- `json` includes the report, citation appendix and audit. Inspect all three before sharing.
- `html` renders a printable local report.

The parser accepts `pdf` and `docx`, but the exporter raises an unsupported-format error for both. Select an implemented format explicitly.
