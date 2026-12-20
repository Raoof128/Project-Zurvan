# Local deployment

Zurvan clients launch an MCP subprocess and communicate over its stdin and stdout. Run the [Python reference server](API.md#2-mcp-server-scriptsmcp_serverpy) or a [verified Rust binary](mcp/rust-server.md) through the client's generated configuration. A detached process has no shared MCP listener. Keep stdio private. There is no supported network MCP endpoint.

The optional refresh worker runs separately. Choose a foreground watcher or a per-user macOS service for an initialized store. Check [worker setup and removal](TESTING.md#automatic-refresh-after-log-edits) before changing services. Do not run overlapping publishers.

After an upgrade, confirm the client launches the intended executable. Check ledger, search and graph revisions and read a known page. Keep the last working configuration and binary until those checks pass. The [review workbench](review/running-local.md) is a separate local HTTP application. Keep it on loopback.
