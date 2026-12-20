# Architecture Overview

Zurvan is built on a **local-first, markdown-centric** philosophy. It is designed to act as a structured, git-friendly knowledge vault that agents (or humans) can query, interact with, and expand over time.

## Core Principles
1. **Immutable Raw Sources**: Files placed in `raw/` are untrusted but immutable. They act as the single source of truth for citations.
2. **Markdown as the Database**: The `wiki/` directory contains generated Markdown. This makes the vault human-readable, easily diffable in Git, and directly compatible with Obsidian.
3. **Local SQLite Indices**: Search, graph relationships, and source registries are tracked in local SQLite files in `data/`. Search and graph are derived. Preserve the registry and claim ledgers with the source files. Deleting them loses history.
4. **No Internal LLM Loops**: Zurvan is a storage engine, not an agent. It provides APIs and CLI hooks for agents to call it.

## Directory Structure
- `raw/`: The input folder. Agents are strictly forbidden from writing here. Contains sources (PDF, MD, TXT, images).
- `wiki/`: The generated vault.
  - `wiki/sources/`: Markdown representations of raw files. Image files get `pending-visual` stubs.
  - `wiki/claims/`: Single-fact markdown files extracted from sources.
  - `wiki/concepts/`: Key definitions and concepts. Pages compound across sources via additive merge.
  - `wiki/entities/`: Named entities extracted from sources. Also compounded additively.
  - `wiki/decisions/`: Project decisions and rationales.
  - `wiki/syntheses/`: Query-derived synthesis pages written via `--save` (e.g. `zurvan context --topic "architecture" --save`).
  - `wiki/index.md` & `wiki/log.md`: Aggregated indices. `log.md` uses grep-parseable `## [YYYY-MM-DD] kind | ...` format.
- `data/`: Durable ledgers and replaceable indexes.
  - `registry.sqlite`: Tracks ingestion and knowledge revisions.
  - `claims.sqlite`: Claim identity, changes and history.
  - `search.sqlite`: FTS5 text search and semantic embedding index.
  - `graph.sqlite`: Local knowledge graph mapping edges (wikilinks, frontmatter).
  - `image_manifest.json`: Catalogue of all image files detected during ingestion (pending-visual status).
- `scripts/` contains the CLI, [Python MCP server](API.md#exposed-mcp-tools) and ledger operations.
- `rust/zurvan-mcp/` contains the [native MCP server](mcp/rust-server.md#what-runs-where). It serves search, graph and page reads directly. Claim lookups reuse a read-only Python process. Each mutation enters the Python ledger through a separate process.
- `eval/`: Retrieval evaluation harness.

## Publication and freshness

Managed edits advance the ledger. A refresh captures one input and publishes separate search and graph databases by atomic replacement. Readers can briefly see different revisions. Verify both against the current ledger. An incremental build updates a private copy and can fall back to a full build. Rust cache preparation and reader readiness are separate steps. See [refresh tests](TESTING.md#automatic-refresh-after-log-edits).

## Data Flow
### 1. Ingestion (`scripts/ingest.py`)
- **Text sources** (TXT, MD, PDF): parses text → creates `wiki/sources/<filename>.md` → records hash in `registry.sqlite` → appends `## [date] ingest | …` entry to `wiki/log.md`.
- **Image files** (PNG, JPG, GIF, WebP): creates a `pending-visual` stub in `wiki/sources/` → appends entry to `data/image_manifest.json` → logs `image-skip` event.
- **Embedded image refs** in Markdown/PDF: detected and logged as `image-skip` events without downloading or OCR.

### 2. Extraction (`scripts/extract.py`)
Reads `wiki/sources/` → queries LLM → validates schema → routes concept/entity pages through `scripts/wiki_merge.py:merge_extraction()` for **additive, idempotent compounding** across multiple sources. Image source files are skipped automatically.

### 3. Compounding Wiki (`scripts/wiki_merge.py`)
Canonical writer for concept and entity pages. Each new source adds a `## Evidence from <source_id>` section rather than overwriting. Migrates legacy `source_id:` frontmatter to the multi-source `sources:` list. All log writes go through the shared `append_log_event()` formatter.

### 4. Graph & Search Rebuild
Search chunks eligible wiki pages, documentation and selected root files for keyword and vector retrieval. The graph resolves links and frontmatter relationships. Claim visibility and the captured revision affect what readers see.

### 5. Agent Context Retrieval
Agents can use keyword or hybrid search and request graph expansion for context. The CLI also supports these output options.
- `--save` flag files the synthesis as `wiki/syntheses/YYYY-MM-DD-<slug>.md`.
- `--format table` renders results as a Markdown table; `--format marp` as a Marp slide deck. Both are stdout only; `--save` always writes canonical Markdown regardless of `--format`.
