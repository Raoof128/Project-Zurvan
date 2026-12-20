# Obsidian Workflows

Here is how Obsidian integrates with Zurvan's agent workflows.

## The Session Workflow

1. Start a session from the CLI:
   ```bash
   zurvan session start --topic "Refactor authentication"
   ```
2. Open Obsidian. You will see a new file in `wiki/sessions/`.
3. Use this file as your daily scratchpad. Add wikilinks `[[like this]]` to link to decisions, claims, and open questions.
4. When finished, run the CLI tool to close it:
   ```bash
   zurvan session close --topic "Refactor authentication" --summary "Done" --checks "make test"
   ```

## Creating records

Use the [managed commands](../API.md#writing-memory) for claims and decisions. Opening a page in Obsidian does not create a ledger record. Follow [refresh status](../TESTING.md#automatic-refresh-after-log-edits) after changes and verify both indexes.

## Reviewing agent work

When authorized, an agent can record a handoff with `zurvan agent postedit --summary "Reviewed links" --files README.md --checks "Checked links"`. Open `wiki/log.md` to check the entry and follow its references.
