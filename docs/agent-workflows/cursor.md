# Cursor Workflow

When using Cursor's Composer or Chat:

## Getting Context
In the chat, you can say:
> Ask Zurvan for context about UI layout using `zurvan_context`.

Verify the [MCP connection](../mcp/cursor.md) or run `zurvan agent preflight --topic "UI layout"` in the terminal.

## Recording Work
After Cursor has generated and applied code across multiple files, you should record the session manually in the terminal:
```bash
python scripts/cli.py agent postedit --summary "Built the new UI layout" --files src/App.tsx src/Layout.tsx --checks "npm run lint"
```
