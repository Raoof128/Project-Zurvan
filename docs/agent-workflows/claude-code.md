# Claude Code Workflow

Install the [shared skill](../SETUP.md#install-the-zurvan-skill) and check [MCP setup](../mcp/claude-code.md). Use `/zurvan` to request a status check. Confirm the selected store and authorization before writing.

## 1. Start a Session
Tell Claude Code to start a session before you ask it to code:
```bash
claude "Start a Zurvan session for 'Refactoring the Auth module'"
```
Session management uses the CLI from the Zurvan checkout.
```bash
python scripts/cli.py session start --topic "Refactoring the Auth module"
```

## 2. Preflight Context
Use `zurvan_context` through MCP or run a CLI preflight.
```bash
python scripts/cli.py agent preflight --topic "Authentication"
```
This gives Claude the decisions, logs, and open questions related to Auth.

## 3. Post-Edit Memory
When Claude is done, ask it to record what it did:
```bash
python scripts/cli.py agent postedit --summary "Updated OAuth flows" --files src/auth.py --checks "pytest"
```

## 4. Close Session
Close the session when the task is complete:
```bash
python scripts/cli.py session close --topic "Refactoring the Auth module" --summary "Finished." --checks "pytest"
```
