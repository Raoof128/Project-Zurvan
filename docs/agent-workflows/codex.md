# Codex workflow

[Install the shared skill](../SETUP.md#install-the-zurvan-skill) and [connect MCP](../mcp/codex.md). Ask `$zurvan` to verify the active store and retrieve relevant decisions. Use `zurvan_status` and `zurvan_context` for reads. Run session and post-edit commands from the configured checkout only for authorized changes.

1. Agent receives task: "Fix the bug in the graph parser"
2. Agent runs: `python scripts/cli.py session start --topic "Bugfix graph parser"`
3. Agent runs: `python scripts/cli.py agent preflight --topic "graph parser"`
4. Agent reads the output, edits the code.
5. Agent runs tests.
6. Agent runs: `python scripts/cli.py agent postedit --summary "Fixed edge regex" --files scripts/graph_build.py --checks "pytest"`
7. Agent runs: `python scripts/cli.py session close --topic "Bugfix graph parser" --summary "Success" --checks "pytest"`

Check `zurvan knowledge status` and `zurvan refresh status` after writing. Confirm the saved handoff and search and graph revisions before reporting completion.
