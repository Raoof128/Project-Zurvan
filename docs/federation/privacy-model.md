# Federation privacy

Federated search runs locally against selected stores. Use `--projects` to restrict scope. Context combines source text from those projects, so keep it within the authorized audience.

Source paths are normally relative. Results can still contain project names, snippets, index paths, warnings and private information. Verbose diagnostics can expose additional paths. Check the actual output before sharing any subset. Never commit the local project registry or raw terminal captures.

The registry defaults to `~/.zurvan/projects.json` and can move with `ZURVAN_CONFIG_DIR`. See the [workspace guide](../workspaces/overview.md) before changing targets.
