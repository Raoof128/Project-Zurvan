# Zurvan

> **Local-first LLM knowledge engine** — ingest any document, extract structured knowledge, and query it via hybrid search, graph expansion, or MCP agent memory.

[![Python](https://img.shields.io/badge/python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-verification-blue)](docs/TESTING.md)
[![Obsidian](https://img.shields.io/badge/Obsidian-compatible-7c3aed?logo=obsidian&logoColor=white)](docs/obsidian/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-stdio%20server-orange)](docs/mcp/)

*Inspired by [Andrej Karpathy's gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).*

---

## Current status (December 2026)

The [15 December refresh plan](docs/superpowers/plans/2026-12-15-refresh-and-first-search.md) brings graph parsing and first-search readiness forward alongside Z3b. Its timings come from live observations and isolated prototypes. See the [status index](docs/status/index.md) for implementation and promotion evidence.

This README describes the feature set up to Phase 18. Later work is recorded in [CHANGELOG.md](CHANGELOG.md) and summarised for contributors in [CLAUDE.md](CLAUDE.md). The main additions since then:

- **Boundary**, an egress gate that runs first in the quality gate.
- **A knowledge ledger and a claim ledger** (`zurvan claim ...`, `zurvan decision supersede OLD --by NEW --reason "Revised scope"`): revisions, evidence selectors and supersession links.
- **[Automatic refresh after log edits](docs/TESTING.md#automatic-refresh-after-log-edits)** with `zurvan refresh watch`. Run `zurvan refresh once` for one reconciliation or `zurvan refresh status` to inspect the last result.
- **Opt-in [incremental search refresh](docs/TESTING.md#incremental-search-refresh)** with `zurvan index search --incremental --prepare-cache`. The first build seeds the inventory. Subsequent small edits update a private database copy before publication.
- **Two local MCP servers.** The [Rust server](docs/mcp/rust-server.md) and Python reference expose the same 20 tools. Both support bounded page reads and report tool failures through `isError`.
- **Evaluation and routing.** The December 17 sealed test did not meet the declared improvement threshold. Use `zurvan search "identifier" --plan` or, on servers advertising it, [MCP planned search](docs/API.md#planned-search) for exact identifiers, paths and hash prefixes. Both are opt-in. Default retrieval is unchanged.
- **[Cited evidence packs](docs/context-compiler.md)** with `zurvan evidence compile`. Set the target tokenizer and token budget to collect source spans and current claim evidence for a reasoning request.
- **Agent instructions.** [Install the shared Zurvan skill](docs/SETUP.md#install-the-zurvan-skill) for Codex and Claude Code. Server configuration is separate.

Known limits:

- The 50-item retrieval instrument was readable in this repository's history between 30 May and 13 September 2026 and is marked `RETIRED` in `eval/datasets.json`. Scores on it are not held-out results.
- The knowledge base is not in this repository. `wiki/` holds placeholders only.
- Most of the code was written with AI coding assistants working under the rules in [AGENTS.md](AGENTS.md) and [CLAUDE.md](CLAUDE.md). `CHANGELOG.md`, `docs/agents-history.md` and `docs/superpowers/` are their working logs and plans, kept as the project record.

`zurvan` in the examples below is [`scripts/zurvan`](scripts/zurvan): run it by path or put it on your `PATH`.

---

## What it does

Zurvan turns raw documents (Markdown, PDF, plain text, images) into a **linked, searchable, git-friendly wiki** — then exposes that wiki to AI agents via a local MCP server.

| Capability | Detail |
|---|---|
| **Ingestion** | MD · PDF · TXT · images (pending-visual stub) |
| **Extraction** | Claims · concepts · entities · decisions — via any LLM provider |
| **Search** | SQLite FTS5 + semantic embeddings (hybrid) |
| **Graph** | Local knowledge graph; wikilink-aware; graph-neighbour expansion |
| **Agent memory** | MCP stdio server — read-only by default, opt-in write mode |
| **Audit traces** | Local JSON + Markdown traces for replayable agent provenance |
| **Living wiki** | Concept/entity pages compound additively across sources |
| **Multi-project** | Federate search and decisions across independent vaults |
| **Evidence → Reports** | Pack → compose → review → publish, fully local, redacted |
| **Obsidian** | Open the repo root as a vault — colour-coded graph, 7 node types |

---

## Quick Start

Follow [Setup](docs/SETUP.md) to install the wrapper and model, ingest a sample document and publish the first search and graph indexes. The examples below assume that environment and a current store.

### 1. Add a source

For a new, approved file, run `python -m scripts.ingest raw/notes/design.md` from the checkout. Inspect the generated source page. If extraction is needed, review the provider and data permissions first. The default mock extractor generates test data. Use it only in an isolated fixture. For real sources, configure an approved provider first. Use the actual generated path, for example `python -m scripts.extract --source wiki/sources/design.md`.

### 2. Refresh after writes

Check `zurvan refresh status`. Let an active worker finish or use `zurvan refresh once` when no publisher is running. Verify both revisions with `zurvan knowledge status`.

### 3. Search and retrieve context

```bash
# Hybrid keyword + semantic search
zurvan search "local-first architecture" --hybrid

# Save results as a wiki synthesis page
zurvan search "local-first architecture" --hybrid --save

# Opt-in retrieval trace
zurvan search "local-first architecture" --hybrid --trace

# Graph-assisted context bundle for an agent
zurvan context --topic "project roadmap" --hybrid --graph --limit 10

# Opt-in context trace with graph provenance
zurvan context --topic "project roadmap" --hybrid --graph --trace

# Render as Markdown table or Marp slides (stdout only)
zurvan context --topic "project roadmap" --format table
zurvan context --topic "project roadmap" --format marp
```

### 4. Inspect audit traces

```bash
zurvan trace list
zurvan trace inspect trace-20260614T010203Z-abcdef12
zurvan trace validate trace-20260614T010203Z-abcdef12
zurvan trace replay trace-20260614T010203Z-abcdef12
```

---

## LLM Providers

| Provider | Env var | Notes |
|---|---|---|
| `mock` *(default)* | — | Deterministic; safe for dev/test |
| `ollama` | `OLLAMA_BASE_URL` | Local model server |
| `openai` | `OPENAI_API_KEY` | GPT-4o / GPT-5 |
| `anthropic` | `ANTHROPIC_API_KEY` | Claude via raw `urllib` — no SDK dependency |

```bash
export ZURVAN_LLM_PROVIDER=anthropic
# Supply ANTHROPIC_API_KEY through your private environment.
```

See [Environment Variables](docs/ENVIRONMENT.md) for all options.

---

## MCP Server — Agent Memory Integration

Zurvan acts as a local [Model Context Protocol](https://modelcontextprotocol.io/) server over `stdio`, giving agents like Claude Code and Cursor structured long-term memory.

```bash
# Verify system readiness
python scripts/doctor_mcp.py

# Generate client configuration (read-only by default)
python scripts/install_mcp_config.py --client claude-code --readonly
```

Start with `zurvan_status`, search for a specific phrase with `zurvan_search` and open a result with `zurvan_read_page`. Use the next `offset` in the response to continue. The [MCP API](docs/API.md#exposed-mcp-tools) lists the tools, resources and prompts.

> Write mode is disabled by default. Generate write-enabled settings only for an authorized workflow.
> See [MCP Security](docs/mcp/security.md) for the full security model.

Client setup guides: [Codex](docs/mcp/codex.md) · [Claude Code](docs/mcp/claude-code.md) · [Cursor](docs/mcp/cursor.md) · [Codex-style Agents](docs/mcp/codex-style-agents.md)

---

## Obsidian Integration

Open the repo root as an Obsidian vault for a colour-coded graph view and seamless Markdown editing.

1. Open Obsidian → **Open folder as vault** → select this repository's folder
2. The vault excludes `data/`, `scripts/`, `tests/`, and `raw/` automatically

**Graph colour groups** (pre-configured in `.obsidian/graph.json`):

| Colour | Node type |
|---|---|
| 🟠 Orange | Decisions |
| 🔵 Blue | Claims |
| 🟣 Purple | Concepts |
| 🟢 Green | Sessions |
| 🔴 Red | Contradictions |
| 🟡 Gold | Entities |
| 🩵 Teal | Syntheses |

See [Obsidian Setup Guides](docs/obsidian/) for plugin recommendations and graph-view tips.

---

## Agent Workflow Orchestration

Structure AI agent sessions so context is safely preserved before and after edits.

```bash
# Start a session
zurvan session start --topic "Database refactor"

# Load dense pre-edit context
zurvan agent preflight --topic "database"

# Record changes made
zurvan agent postedit --summary "Updated schema" --files db.py --checks "pytest"

# Close session
zurvan session close --topic "Database refactor" --summary "Done" --checks "pytest"
```

See [Agent Workflow Guides](docs/agent-workflows/) for Claude Code, Codex, and Cursor specifics.

---

## Multi-Project Workspace

A single Zurvan installation can manage multiple independent vaults. Project paths are stored in `~/.zurvan/projects.json` — never committed.

```bash
# Register vaults
zurvan project register --name my-project --path /path/to/project
zurvan project list
zurvan project use my-project

# Cross-vault search and context
zurvan project search-all "MCP security"
zurvan project context-all --topic "agent memory"

# Cross-vault decision memory
zurvan project decisions-all
zurvan project decisions-similar "read-only MCP"
zurvan project decisions-conflicts
zurvan project decisions-stale --days 90

# Policy radar — detect contradictions across vaults
zurvan project radar scan
zurvan project radar contradictions
zurvan project radar drift

# Federation health
zurvan project federation doctor
```

See [Federation Guides](docs/federation/overview.md) for the privacy model.

---

## Evidence, Reports & Publication

Build citation-backed, redacted evidence packs and compose structured reports — entirely offline.

```bash
# Evidence
zurvan evidence build --topic "Search architecture"
# Substitute the IDs returned at each step.
zurvan evidence export PACK_ID --format markdown

# Reports
zurvan report compose --pack PACK_ID
zurvan report validate REPORT_ID

# Review workbench (localhost only)
zurvan review serve

# Publish
zurvan publish validate REPORT_ID
zurvan publish export REPORT_ID --format markdown
zurvan publish bundle REPORT_ID
```

The default output location is `~/.zurvan/`. Review configured paths, citations and sensitive material before sharing.

---

## Snapshots

Read the [archive limitations](docs/release/snapshots.md) and [restore procedure](docs/release/restore.md) before use. Protect ledgers separately.

```bash
zurvan doctor                                        # System health check
zurvan version                                       # Version info
zurvan snapshot create                               # Partial archive, excludes raw/ by default
zurvan snapshot list
```

See [Release Packaging Guides](docs/release/) for portability and migration details.

---

## Architecture

```
raw/          ← Immutable source documents (never edited)
wiki/         ← Generated Markdown vault (human-readable, Obsidian-compatible)
  sources/    ← One stub per ingested file
  claims/     ← Single-fact files with citations
  concepts/   ← Key definitions (additively compounded across sources)
  entities/   ← Named entities (also compounded)
  decisions/  ← Project decisions and rationales
  syntheses/  ← Query-derived pages written via --save
  traces/     ← Markdown trace mirrors
  log.md      ← Grep-parseable audit log
data/         ← Private ledgers and derived indexes
  registry.sqlite   ← Ingestion records and knowledge revisions
  claims.sqlite     ← Claim ledger and history
  search.sqlite     ← FTS5 + embeddings
  graph.sqlite      ← Knowledge graph (wikilinks + frontmatter)
  traces/           ← Local trace JSON records
scripts/      ← Core pipeline logic
```

Full design details: [Architecture Overview](docs/ARCHITECTURE.md) · [Workflows & Script Plans](docs/workflows_and_plans.md)

---

## Quality Gate

Use a disposable checkout with isolated data and the required evaluation inputs. The gate rebuilds indexes. Keep it away from live stores and concurrent builds.

```bash
bash scripts/check.sh
```

Runs gates 0 to 25: the Boundary egress gate, the public-repo guard, the test suite, the extraction gauntlet, the wiki audit, the retrieval evaluation, graph tests, the MCP smoke test, the evidence, report and publication pipeline, and the review workbench. `scripts/check.sh` is the authoritative list.

See the [testing guide](docs/TESTING.md) and [dated run results](CHANGELOG.md) for coverage, skips and evaluation limits.

---

## Feature History

| Phase | Feature |
|---|---|
| 1 | Local Knowledge Vault |
| 2 | Structured Document Extraction |
| 3 | Agent-Facing CLI Memory Interface |
| 4 | Local Hybrid Search (FTS5 + Embeddings) |
| 5 | Knowledge Graph |
| 6 | Local MCP Server |
| 7 | Agent Workflow Orchestration + Obsidian Integration |
| 8 | Release Packaging + Snapshots |
| 9 | Multi-Project Workspace |
| 10 | Cross-Project Federation |
| 11 | Cross-Project Decision Memory |
| 12 | Cross-Project Policy Radar |
| 13 | Evidence Pack Builder |
| 14 | Report Composer |
| 15 | Local Report Review Workbench |
| 16 | Review Workbench Hardening + UX Polish |
| 17 | Export & Publication Pack |
| **18 ✅** | **Living Wiki + Provider Expansion** (Anthropic, additive merge, `--save`, `--format table/marp`, image skeleton) |

---

## Documentation

| Guide | Description |
|---|---|
| [Setup](docs/SETUP.md) | Installation and initialisation |
| [Architecture](docs/ARCHITECTURE.md) | Design principles, data flow, directory structure |
| [Environment Variables](docs/ENVIRONMENT.md) | LLM providers, embeddings, security config |
| [API & CLI Reference](docs/API.md) | Full CLI command reference |
| [Testing Guide](docs/TESTING.md) | Quality gates and evaluation harness |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Common errors and fixes |
| [Deployment](docs/DEPLOYMENT.md) | Deployment notes and limitations |
| [Workflows & Scripts](docs/workflows_and_plans.md) | Detailed pipeline logic |
| [Extraction Test Matrix](docs/extraction_test_matrix.md) | Formats handled by the gauntlet |
| [RTBench](docs/evaluation/rtbench.md) | Record-time benchmark: what a memory system believed at an earlier point |
| [Agent Rules](AGENTS.md) | Strict invariants for AI agent interaction |
| [MCP Integration](docs/mcp/) | Claude Code, Cursor, Codex-style agent setup |
| [Obsidian Setup](docs/obsidian/) | Vault config, plugins, graph view |
| [Federation](docs/federation/) | Multi-vault search and privacy model |
| [Agent Workflows](docs/agent-workflows/) | Per-tool session workflow guides |

---

## Contributing

See [AGENTS.md](AGENTS.md) for the invariants all contributors (human and AI) must follow — particularly around `raw/` immutability, citation integrity, and public repo safety.

Follow the [testing guide](docs/TESTING.md) before submitting changes. Record any unavailable gates.
