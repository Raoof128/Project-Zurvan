# MCP troubleshooting

1. Confirm which engine, executable, interpreter, root and index the client actually launches. Avoid copying private configuration into an issue.
2. Use the client environment. The Python check `python scripts/doctor_mcp.py` opens the selected search and graph databases read-only. It fails if either required table is inaccessible. For Rust, run the [checks](rust-server.md#verify) on the executable the client uses.
3. Run `python scripts/e2e_mcp_smoke.py` against an initialized test checkout. For Rust, supply the executable with `--server`. The smoke isolates write tests. A pass covers that launch environment. Reconnect the actual client and verify status and a known read there too.

## Common symptoms

- Import errors usually require the absolute interpreter, script path and `PYTHONPATH` in the generated configuration. Use stdio and reserve stdout for protocol messages.
- Write access denied is expected in read-only mode. Check authorization and [security settings](security.md) before changing permissions.
- If the counts look wrong, compare `ZURVAN_ROOT` and `ZURVAN_SEARCH_DB`. The override selects the search database for both reads and freshness. The graph still belongs to the store.
- During Rust startup, `Model: loading` can be temporary. After an index replacement, run a small hybrid search and recheck `zurvan_status`. If an old process still reports a mismatched vector count, reconnect to the verified build.
- After a write timeout, inspect the ledger and destination before retrying. A claim lookup timeout discards the read worker. The next lookup can start a fresh worker.
- For stale results, unexpected counts or database errors, follow [store diagnostics](../TROUBLESHOOTING.md). Preserve source pages and ledgers while investigating.
