# Connect Cursor to Zurvan

Run this from the configured Python environment in the checkout.

```bash
python scripts/install_mcp_config.py --client cursor --readonly
```

Merge the printed JSON server entry into your private MCP configuration. Keep the generated absolute command, arguments and environment together. Leave raw access disabled. If you use [Rust](rust-server.md), build and verify it before generating the entry with `--engine rust`.

Reconnect and request `zurvan_status`. Search for a known phrase and check the matching page. Review [troubleshooting](troubleshooting.md) if the client sees another store or stale results.
