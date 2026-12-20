# Connect Codex to Zurvan

From the checkout, use the environment in [Setup](../SETUP.md). Install the [skill](../SETUP.md#install-the-zurvan-skill) separately if you want the operating instructions.

```bash
python scripts/install_mcp_config.py --client codex --readonly
```

The generator prints a CLI command and a TOML table. Choose one. Review the absolute paths and quote paths containing spaces before using the CLI. For manual configuration merge the single `[mcp_servers.zurvan]` entry into `~/.codex/config.toml`. Preserve unrelated entries and back up an existing configuration before replacing it. The generator prints to stdout and leaves your client settings alone.

Keep raw access disabled and use the interpreter with the project dependencies. For an existing store, check the selected root, search path and model. To try a [verified Rust build](rust-server.md), add `--engine rust` to the generator. Retain the previous entry for rollback.

```bash
codex mcp get zurvan
codex mcp list
```

Reconnect and request `zurvan_status`, then a known page with `zurvan_read_page`. Confirm the expected project and index revisions. Keep paths and configuration output private. Review [MCP security](security.md) before enabling writes.
