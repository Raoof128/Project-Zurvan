# Identifying an installation

Run `zurvan version` to see the CLI version label, Python version, checkout root and a feature summary. Keep the local path private. The label can span multiple commits. Use `git rev-parse HEAD` in the checkout for the exact revision and verify the selected MCP executable separately.

Run `zurvan doctor` for an installation check, then `zurvan knowledge status` and `zurvan refresh status` for store and publication state. Confirm the current ledger and both index revisions before relying on results.
