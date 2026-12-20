# Connect Claude Code to Zurvan

Use the interpreter from [Setup](../SETUP.md) in the Zurvan checkout. The [shared skill](../SETUP.md#install-the-zurvan-skill) supplies instructions independently of the MCP configuration.

```bash
python scripts/install_mcp_config.py --client claude-code --readonly
```

The generator prints a JSON object after its introduction. Merge only the `zurvan` entry under `mcpServers` into the appropriate private configuration. Preserve existing entries. Keep absolute local paths and secrets out of shared project files. Use the generated absolute interpreter, script path and environment. Check the store and model before connecting.

For a [verified Rust build](rust-server.md), generate the entry again with `--engine rust`. Keep the working entry for rollback. Reconnect, check `/mcp` and ask for `zurvan_status` and a known page. Verify the selected store and revisions. Review [MCP security](security.md) before considering write mode.
