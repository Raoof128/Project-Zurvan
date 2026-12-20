# MCP troubleshooting

1. Confirm which engine, executable, interpreter, root and index the client actually launches. Avoid copying private configuration into an issue.
2. From the checkout run `python scripts/doctor_mcp.py` for Python or follow the [Rust checks](rust-server.md) for the selected binary. Verify the model cache, environment and dependencies in that interpreter.
3. Run `python scripts/e2e_mcp_smoke.py` against an initialized test checkout. For Rust, supply the executable with `--server`. The smoke isolates write tests. A pass covers that launch environment. Reconnect the actual client and verify status and a known read there too.

## Common symptoms

- Import errors usually require the absolute interpreter, script path and `PYTHONPATH` in the generated configuration. Use stdio and reserve stdout for protocol messages.
- Write access denied is expected in read-only mode. Check authorization and [security settings](security.md) before changing permissions.
- For stale results, unexpected counts or database errors, follow [store diagnostics](../TROUBLESHOOTING.md). Preserve source pages and ledgers while investigating.
