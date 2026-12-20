# Local publication workflow

Use the actual report ID from `zurvan report compose --pack PACK_ID`. Review the report, evidence and warnings locally first. Stop if any validation fails.

```bash
zurvan publish validate REPORT_ID
zurvan publish export REPORT_ID --format markdown
zurvan publish bundle REPORT_ID --format zip
```

The default output directory is `~/.zurvan/publications/`. Check any `ZURVAN_CONFIG_DIR` override. Inspect [the exported files](export-formats.md) and the extracted bundle, including its [citations](citation-appendix.md). Automatic checks have [limits](safety.md). Export creates local files. Sharing requires separate authorization.
