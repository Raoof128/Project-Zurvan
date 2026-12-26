# Integration & API Guide

Zurvan offers two primary methods for external integration: the Command Line Interface (CLI) and the Model Context Protocol (MCP) server.

## 1. CLI Interface (`scripts/cli.py`)

The CLI is designed for bash scripts or direct human/agent interaction on the local machine. 
*Note: Make sure to set `export PYTHONPATH=.` before running scripts.*

### Global `zurvan` command (optional)

`scripts/zurvan` is a self-locating wrapper — symlink it onto your PATH once and
call `zurvan` from any directory or project:

```bash
ln -s "$(pwd)/scripts/zurvan" /opt/homebrew/bin/zurvan   # or any PATH dir
zurvan search "topic" --hybrid --json                     # works from anywhere
```

### Search & Retrieval
```bash
# Keyword Search
python scripts/cli.py search "architecture"

# Hybrid Search (Keyword + Semantic)
python scripts/cli.py search "architecture" --hybrid

# Opt-in retrieval trace (writes data/traces/ + wiki/traces/)
python scripts/cli.py search "architecture" --hybrid --trace

# Save search results as a synthesis page (wiki/syntheses/)
python scripts/cli.py search "architecture" --hybrid --save

# Context Bundle Export
python scripts/cli.py context --topic "vector search" --limit 10

# Graph-Assisted Context Bundle
python scripts/cli.py context --topic "vector search" --hybrid --graph

# Opt-in context trace, including graph provenance when --graph is enabled
python scripts/cli.py context --topic "vector search" --hybrid --graph --trace

# Save context as a synthesis page
python scripts/cli.py context --topic "vector search" --save

# Render context as a Markdown table (stdout only)
python scripts/cli.py context --topic "vector search" --format table

# Render context as a Marp slide deck (stdout only)
python scripts/cli.py context --topic "vector search" --format marp

# Machine-parseable JSON output (agent-friendly: compact snippets, repo-relative paths)
python scripts/cli.py search "architecture" --hybrid --json
python scripts/cli.py context --topic "vector search" --hybrid --format json

# Cap chunks per source before context budgeting (default 2; 0 disables)
python scripts/cli.py context --topic "vector search" --hybrid --max-per-source 3
```

### Freshness

Inspect `zurvan knowledge status` and `zurvan refresh status`. See [refresh](TESTING.md#automatic-refresh-after-log-edits) for publication and retries. For opt-in Python planning use `zurvan search "docs/API.md" --plan --json`. MCP accepts named tool arguments, with the schema advertised by each server.

### Planned search

Use `zurvan_search` with the following arguments when the connected server advertises `plan` in `tools/list`.

```json
{"query": "docs/API.md", "hybrid": true, "limit": 10, "plan": true}
```

Both servers default to `plan=false`. The opt-in planner accepts up to 4,096 characters without NUL, 32 distinct resolver keys and a limit of 1 to 50. It uses the configured store and selected index. It rejects `hybrid=false`. An older server may ignore unknown arguments. Require the structured fields before treating a result as planned.

Check `isError` first. Then read `structuredContent.status`, `route`, `resolver` and `claim_status`. A missing authoritative key gives `not_found`. A historical claim gives `not_current`. Related matches can accompany either status. A `degraded` result may omit a lane or a page. Check the revision stamp and use `zurvan_claim_show` for authoritative claim state.

`chunk_ids` and `tiers` give the ordered shortlist. T0 resolves keys and paths, T1 verifies literals and hash prefixes, and T2 uses hybrid ranking. A literal matching more than half the result limit goes below the hybrid list. `t1_selective`, `policy_id` and `rules_fired` explain routing. The text preview in `result` is length limited. Open the cited page to verify the evidence. The [local evidence compiler](context-compiler.md) provides a separate CLI for token-budgeted quotes.

### Writing Memory

Use only authorized writes. Replace the project, source and evidence with verified values from the target store. A leading `--project` selects the workspace, while the decision flag below declares its subject.

```bash
# Add a decision
python scripts/cli.py decision add --title "Use SQLite" --reason "Simple and local" --status accepted --tags architecture --project zurvan

# Add a claim
python scripts/cli.py claim add --text "The registry tracks knowledge revisions." --source "docs/ARCHITECTURE.md" --evidence "Tracks ingestion and knowledge revisions." --confidence high
```

### Evidence, Reports & Publication

Replace uppercase identifiers with the actual values from the preceding build or listing.
```bash
# Build an evidence pack (stored in ~/.zurvan/evidence-packs/)
python scripts/cli.py evidence build --topic "search architecture" --hybrid --graph

# List and inspect packs
python scripts/cli.py evidence list
python scripts/cli.py evidence inspect PACK_ID

# Export a pack
python scripts/cli.py evidence export PACK_ID --format markdown

# Compose a report from a pack
python scripts/cli.py report compose --pack PACK_ID --template evidence_digest

# Validate and export a report
python scripts/cli.py report validate REPORT_ID
python scripts/cli.py report export REPORT_ID --format markdown

# Publish a report bundle
python scripts/cli.py publish export REPORT_ID
python scripts/cli.py publish bundle REPORT_ID
```

### Review Workbench
```bash
# Launch local review UI (http://127.0.0.1:8765)
python scripts/cli.py review serve

# Audit citations and detect unsafe content
python scripts/cli.py review audit

# Rebuild review index
python scripts/cli.py review index rebuild
```

### Audit Traces
```bash
# List locally saved trace records
python scripts/cli.py trace list

# Inspect a trace JSON document
python scripts/cli.py trace inspect TRACE_ID

# Validate trace schema, required fields, and payload hashes
python scripts/cli.py trace validate TRACE_ID

# Render a deterministic Markdown replay without executing tools
python scripts/cli.py trace replay TRACE_ID
```

### Evaluation

The retired search instrument is local-only. The default lookup uses the configured instruments directory. A public clone lacks the cleartext items. See [evaluation notes](../eval/README.md) for restrictions.
```bash
# Validate retrieval gold paths
python scripts/cli.py eval validate-gold

# Evaluate retrieval quality
python scripts/cli.py eval search --hybrid --min-top3 0.6

# Evaluate trace provenance invariants and graded metrics
python scripts/cli.py eval provenance \
  --gold eval/provenance_gold.jsonl \
  --min-source-recall 1.0 \
  --min-provenance-completeness 1.0

# Both evals accept --json for a single machine-parseable metrics object
python scripts/cli.py eval search --hybrid --min-top3 0.6 --json
python scripts/cli.py eval provenance --json
```

### Agent Session Helpers
```bash
# Compact (~300 token) orientation card — wired as a Claude Code SessionStart
# hook in .claude/settings.json (rules digest, index/graph health, recent log)
python scripts/cli.py agent prime

# Deep, per-topic context bundle for starting focused work
python scripts/cli.py agent preflight --topic "retrieval tracing" --hybrid --graph
```

## 2. MCP Server (`scripts/mcp_server.py`)

The Python reference server and the [Rust server](mcp/rust-server.md) expose the same tools over stdio. Clients launch one server process per connection.

### Transport & Security
- **Transport**: Supports `stdio` only.
- **Security**: Starts in strictly **read-only** mode by default (`ZURVAN_MCP_READONLY=1`). To enable write tools, you must explicitly set `ZURVAN_MCP_READONLY=0` in your environment. Absolute paths, `../` traversal, and raw reads are blocked in the default configuration.

### Exposed MCP Tools

Both servers advertise 20 tools. Write tools can appear in listings while writes remain disabled.
- **Read**: `zurvan_status`, `zurvan_orient`, `zurvan_claim_show`, `zurvan_claim_history`, `zurvan_search`, `zurvan_context`, `zurvan_read_page`, `zurvan_graph_stats`, `zurvan_graph_neighbours`, `zurvan_graph_expand`, `zurvan_eval_search`, `zurvan_validate_gold`.
- **Write** (if enabled): `zurvan_remember`, `zurvan_decision_add`, `zurvan_decision_set_project`, `zurvan_decision_supersede`, `zurvan_claim_add`, `zurvan_claim_supersede`, `zurvan_claim_retract`, `zurvan_question_add`.

### Reading tool results

Check `isError` before interpreting the text. A valid page may begin with “Error”. Successful text tools also provide `structuredContent.result`. For `zurvan_graph_stats`, read `structuredContent.nodes` and `structuredContent.edges`.

For example, pass these arguments to `zurvan_read_page`.

```json
{"path": "wiki/index.md", "offset": 0, "limit": 2000}
```

The limit applies to page content from the first call and ranges from 1 to 24,000 Unicode characters. A complete first page has no header. For a partial page, follow the next `offset` in the header until no continuation remains. The server normalizes line endings before counting. Start over if the file changes. Graph tools use `cursor` instead.

The Rust server appends `Ledger revision: N` when a write creates a revision. A timeout can occur after a write has reached the ledger. Read back the destination and check the ledger before deciding whether to retry.

### Exposed MCP Resources
- `zurvan://wiki/index`
- `zurvan://wiki/log`
- `zurvan://wiki/overview`
- `zurvan://wiki/open-questions`
- `zurvan://graph/stats`
- `zurvan://eval/baseline`
- Resource template for nested paths, `zurvan://file/{+path}`

### Exposed MCP Prompts
- `zurvan_project_brief`
- `zurvan_pre_edit_context`
- `zurvan_post_edit_memory`
- `zurvan_research_audit`
