# Environment Variables

Zurvan uses environment variables to configure LLM providers, embedding models, and MCP server safety settings.

> **Note:** Never commit your environment variables or API keys to the repository. Use a private environment or secret manager. Load variables explicitly before starting a client.

## Core Configuration

| Variable | Default | Description |
|---|---|---|
| `PYTHONPATH` | `.` | Must be set to the repository root for scripts to resolve local imports. |

The wrapper locates its own code. `ZURVAN_PYTHON` selects the interpreter. `ZURVAN_ROOT` selects the store for ledger-aware operations, while `ZURVAN_SEARCH_DB` can select a separate search file. Check these together before writing. Some legacy scripts, including archive creation and restore, use their checkout directly. Isolate tests with a separate checkout and `ZURVAN_CONFIG_DIR`.

## LLM Providers

Controls which provider Zurvan uses for extracting concepts, claims, and entities from raw sources.

| Variable | Options / Example | Description |
|---|---|---|
| `ZURVAN_LLM_PROVIDER` | `mock`, `openai`, `ollama`, `anthropic` | The provider engine to use. `mock` is the default — no API calls. Use only in isolated fixtures because generated claims can be fictitious. |
| `ZURVAN_LLM_MODEL` | `mock`, `gpt-5.4-mini`, `gpt-5.5`, `qwen2.5:7b`, `claude-sonnet-4-6` | The specific model identifier for the chosen provider. Defaults per provider: mock→`mock`, openai→`gpt-5.4-mini`, ollama→`llama3`, anthropic→`claude-sonnet-4-6`. Note: GPT-5 family and o-series models only accept the default temperature, so Zurvan omits the `temperature` field for them automatically. |
| `OPENAI_API_KEY` | `sk-...` | Required if `ZURVAN_LLM_PROVIDER=openai`. |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | Required if `ZURVAN_LLM_PROVIDER=anthropic`. Uses raw HTTPS — no Anthropic SDK needed. |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | (Optional) Override the default Ollama server URL. |

## Embeddings

Controls the embedding model used for semantic/hybrid search (`zurvan search "topic" --hybrid`).

| Variable | Options / Example | Description |
|---|---|---|
| `ZURVAN_EMBED_PROVIDER` | `mock`, `sentence_transformers` | Defaults to `mock` (deterministic, for tests). Use `sentence_transformers` for real local semantic search — the repo's `.claude/settings.json` sets this for agent sessions. |
| `ZURVAN_EMBED_MODEL` | `all-MiniLM-L6-v2` | The model to load when using `sentence_transformers`. Models are cached in-process after first load. |

**Index/query consistency:** these variables control which provider builds the
index (`zurvan index search`). At *query* time the provider/model stored in the
index always wins — queries are embedded with whatever the index was built
with, so a mock-env session querying a `sentence_transformers` index still
gets meaningful similarity scores. Rebuilds reuse stored embeddings for
unchanged chunks, so re-indexing after edits only embeds what changed.

## MCP process and store

The client starts a server with its own environment. Check the values in that process when the CLI and MCP return different results.

| Variable | Purpose |
|---|---|
| `ZURVAN_ROOT` | Store containing the wiki, graph and ledger. |
| `ZURVAN_SEARCH_DB` | Overrides the search index for queries, counts and freshness. The default is `data/search.sqlite` under the store. |
| `ZURVAN_CODE_ROOT` | Checkout containing the Rust server's Python bridge. The default is the checkout used for the build. |
| `ZURVAN_PYTHON` | Absolute path to the interpreter for Rust claim lookup, history, writes and evaluation. |

## MCP Server Security

These variables strictly control what an external agent (like Claude Code) can do when connected via the Model Context Protocol.

| Variable | Default | Description |
|---|---|---|
| `ZURVAN_MCP_READONLY` | `1` | If `1`, the MCP server blocks all tools that write to the wiki (e.g. adding claims or notes). Set to `0` **only** in trusted local repositories. |
| `ZURVAN_MCP_TRANSPORT` | `stdio` | The transport layer for MCP. Currently, only `stdio` is supported. |
| `ZURVAN_MCP_ALLOW_RAW_READ` | `0` | If `1`, allows the MCP server to read files inside the `raw/` directory. By default, agents are blocked from accessing raw sources. |

## Example shell settings

```bash
# Local-only (no API keys required)
export PYTHONPATH=.
export ZURVAN_LLM_PROVIDER=ollama
export ZURVAN_LLM_MODEL=qwen2.5:7b
export ZURVAN_EMBED_PROVIDER=sentence_transformers
export ZURVAN_EMBED_MODEL=all-MiniLM-L6-v2

# Cloud provider (Anthropic)
# In a separate shell, supply ANTHROPIC_API_KEY privately.
# export ZURVAN_LLM_PROVIDER=anthropic
# ZURVAN_LLM_MODEL defaults to claude-sonnet-4-6 when provider=anthropic
```
