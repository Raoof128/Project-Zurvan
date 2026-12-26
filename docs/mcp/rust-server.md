# The Rust MCP server (`zurvan-mcp`)

The native server and `scripts/mcp_server.py` both advertise 20 tools, six fixed resources, one resource template and four prompts. Check parity against the intended build and store. Design document at `docs/superpowers/specs/2026-10-19-rust-mcp-server-design.md`.
The Python server stays as the reference implementation and the fallback.

## What runs where

| Tools | Engine |
|---|---|
| `zurvan_search`, `zurvan_context`, `zurvan_orient`, `zurvan_read_page`, `zurvan_status`, the three graph tools, all resources and prompts | Rust, native |
| `zurvan_remember`, `zurvan_decision_add`, `zurvan_decision_set_project`, `zurvan_decision_supersede`, `zurvan_claim_add`, `zurvan_claim_supersede`, `zurvan_claim_retract`, `zurvan_question_add`, `zurvan_eval_search`, `zurvan_validate_gold` | Python, one process per call through `scripts/mcp_bridge.py` |
| `zurvan_claim_show`, `zurvan_claim_history` | One read-only Python worker per Rust server, started on first use |

Writes stay in Python on purpose: each one goes through the same
`scripts.mcp_tools` function and the same knowledge-ledger operation boundary as
before, so a write is still exactly one mutation attributed `writer=mcp`. The
eval tools measure the **Python** retriever and their output says so.

The read worker accepts only lookup and history requests. It reads the store
on each call. A broken connection or a timeout discards the worker. The next
read starts another. Queueing and I/O share a 30-second budget for claim reads.
Each write gets 120 seconds and each evaluation gets 1,800 seconds. Termination
allows five more seconds for the process to exit. Replies are capped at 16 MiB.
After a write timeout, check the ledger and the destination before retrying.

## Opt-in planner

On builds that list the argument, `zurvan_search` accepts [`plan=true`](../API.md#planned-search).
The Rust router, resolver and exact lanes run locally. A generation change
between hybrid hydration and exact lookup causes a bounded retry. Keep
`--path-index` on prepared indexes for frequent path queries. Default search,
orientation and context keep their existing behavior. The
[planner comparison](../TESTING.md#planned-search-and-evidence-packs)
uses disposable data and exercises both protocol versions.

## Build

```bash
cargo build --release --manifest-path rust/zurvan-mcp/Cargo.toml
```

Both engines use `rust/zurvan-mcp/instructions.md`. Python reads it at startup. Rust embeds it at compile time, so rebuild after editing it and reconnect clients to the new executable.

The binary is `rust/zurvan-mcp/target/release/zurvan-mcp` (about 10 MB). It
uses cached model weights for native retrieval. The Python bridge handles claim history and lookup as well as writes and evaluations. Query embeddings use the
`all-MiniLM-L6-v2` weights already in the Hugging Face cache
(`~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/`);
`ZURVAN_MODEL_DIR` points elsewhere.

## Install

Print the config for your client and paste it where the generator says:

```bash
python scripts/install_mcp_config.py --client claude-code --readonly --engine rust
```

```bash
python scripts/install_mcp_config.py --client codex --readonly --engine rust
```

The Rust entry differs from the Python one in two places: `command` is the
binary (with `args = ["serve"]`), and `env` gains `ZURVAN_PYTHON`, the absolute
interpreter used by the bridge. Restart the client afterwards; a server that
is already running keeps its old command.

## Verify

```bash
rust/zurvan-mcp/target/release/zurvan-mcp doctor
```

```bash
rust/zurvan-mcp/target/release/zurvan-mcp self-test
```

```bash
python scripts/e2e_mcp_smoke.py --server rust/zurvan-mcp/target/release/zurvan-mcp
```

`doctor` checks the root, the index and its freshness, `index_health`, the
graph, the ledger, the model, the vector cache, the write bridge and both MCP
lifecycles; every non-OK line is followed by a `fix:` line. `self-test` drives
the binary over stdio and never writes. `python scripts/doctor_mcp.py --engine
rust` runs the same doctor. For Python, run `python scripts/doctor_mcp.py`
with the client environment. The check opens the selected search and graph
databases read-only and fails if either required table is inaccessible.

To compare the two servers on your own store (read-only; writes use throwaway
stores the harness creates and removes):

```bash
python scripts/mcp_parity.py --root "$PWD" --only listing,status,graph,search_hybrid
```

The default output and JSON report show case IDs, verdicts and counts. Keep `--show-diff` local because it can print private page contents. The two evaluation tools identify the Python reference retriever in Rust replies. The parity check expects that prefix and compares the rest of the response.

## Roll back

```bash
python scripts/install_mcp_config.py --client claude-code --readonly --engine python
```

Paste the printed Python entry back and restart the client.

## What an agent sees that is new

- `initialize` carries server **instructions** (the workflow, the paging
  contract, the write rules) — the Python server now sends the same text.
- Search and context can start with a **revision stamp**. Orientation shows it after the freshness line. For example,
  `[index rev 745 built 2026-10-18T08:23Z · ledger rev 758 · 13 writes since · 18 files newer]`.
  It says what the index was built from, not that it is complete. `ZURVAN_MCP_STAMP=0` removes it.
- Successful writes end with `Ledger revision: N`, the revision that call
  minted; a write that minted nothing (a refused claim, a bad slug) has no
  such line.
- Both servers set `isError` on tool failures. A valid page can begin with
  `Error` or `Failed to`. Check the flag before interpreting the text.
- `zurvan_read_page` counts Unicode code points after newline conversion.
  The first call honours `limit`, up to 24,000 characters. A complete first
  page fits without a header. Otherwise the header gives the character range
  and, when more remains, the next `offset`. Restart at zero if the file changes.
  Each process retains up to 128 seek positions keyed by file generation.
- **Progress notifications** when a call carries a `progressToken`: write and
  eval calls tick every 2 s, a first hybrid search reports the vector-cache build
  and the model load.
- `zurvan_status` adds `Serving:`, `Ledger:`, `Model:` and `Vector cache:` lines.
  The freshness line follows `ZURVAN_SEARCH_DB`. During model startup status
  can show `Model: loading`. A ready vector cache means the loaded map matches the displayed
  index generation, embedding space and expected embedding count. A same-size
  replacement needs its own map. Checking status does not build vectors.
- **Reads are allow-listed.** `zurvan_read_page`, every `zurvan://` file
  resource, keyword search and the `source` of `zurvan_claim_add` read only `wiki/` (never `wiki/traces/`), `docs/`, `eval/` and
  `README.md`, `AGENTS.md`, `CLAUDE.md`, `CHANGELOG.md`, judged on the names the
  filesystem stores, minus `docs/evaluation/retrieval/` (retriever reports,
  excluded from the index too). Since 2026-10-20 the Python server applies
  the same allow-list (IOU-5), so the two servers refuse the same paths.
- Both readers stream page slices. A later slice can encounter invalid UTF-8
  even if earlier calls succeeded. Stop on a decoding error and check the
  original file before treating the returned slices as a complete page.

## Operations

- **FTS pool.** Hybrid search seeks both rowid endpoints when opening a
  generation and keeps up to four read-only, memory-mapped connections.
  Each range uses table-wide BM25 statistics. The server normalizes across
  all matches and maps weights to the current generation's vector rows.
  The candidate limits partitions to available workers. A generation may
  retain two compressed, high-frequency term posting lists. On eligible
  short queries it asks SQLite to rescore all rows matching any other
  term, including overlaps. The cache holds no query text or final results.
  A generation change drops the old pool. The [reader study](../superpowers/plans/2026-12-15-refresh-and-first-search.md#reader-and-builder-qualification-27-december-2026)
  records the latency limits.
- **First scan.** Opening a generation now validates the file and loads the row map.
  The first query computes dot products and lengths together in blocks of 1,024.
  Concurrent queries share initialized lengths through a per-block `OnceLock`.
  On macOS the candidate reads one 384-dimensional block at a time from
  the same leased file, up to 1.5 MiB per active worker. Later scans
  normally use the mapping. Two mapped blocks taking at least 4 ms each
  switch the remaining work on that request to 192 KiB positional reads.
  A short read falls back to the mapping. Measure at least three calls
  after replacement. The [latest study](../audits/2026-12-27-reader-and-recovery.md)
  explains the memory and latency limits.
- **Hybrid scoring.** Keyword matching and exact cosine scoring overlap.
  The two score arrays are local to one request and require up to 16 bytes
  per vector in addition to match lists and selection buffers. If a claim is
  hidden, the server reuses these scores to select a deeper set and checks
  visibility again. Scores are never reused between requests.
- **Keyword cache.** `data/cache/keyword-<key>.zkw` (0600) holds the
  lowercased text of every readable file, memory-mapped and shared by all
  servers; it is built at start-up and reused across restarts. Each query
  re-walks `wiki/` and `docs/`, re-applies the read gate, and checks every
  file's identity (device, inode, size, mtime), so an edit is seen at once (the
  changed file is read fresh). After 256 changed files it is rebuilt. Results
  are exactly those of the uncached scan.
- **Prepare during rebuild.** `zurvan index search --prepare-cache` rebuilds and replaces the selected search index. It also prepares the next generation's vector file and metadata before the SQLite swap. Use an absolute index path in the selected store's `data/` directory. The cache directory must be private (0700) and owned by the user. Budget space for the existing cache, the new matrix and any active older generations. Each 384-dimensional row adds 1,608 bytes to the 128-byte header. New readers validate the full embedding identity in bytes 88–119. An older cache without this field on a stamped index may require a one-time rebuild.
- **Failure behavior.** A preparation error stops the switch. A directory sync error after the switch leaves the complete new cache in place. The next prepared rebuild cleans abandoned temporary files. Cleanup skips locked generations. The ordinary rebuild command still works without precomputation, and readers rebuild a missing cache on demand.
- **Diagnostics.** With `ZURVAN_MCP_PROFILE=1`, the updated server writes only stage names and elapsed microseconds for its timing events to stderr. Stages include blocking queue, metadata, model load, query embedding, vector cache access, vector build, FTS pool access, FTS, semantic scan, selection and hydration with visibility checks. The `fts` and `semantic` stages can overlap. The `scoring` stage now measures fused top-k selection. Warm-up can overlap a request. Model load and vector build can occur inside other stages, so use wall time for totals.
- **Index metadata.** `data/cache/meta-<key>.json` (0600) holds the counts
  `zurvan_status` reports for one index build, so a fresh server answers its
  first status in ~75 ms instead of rescanning `chunks` (~6.5 s).
- **Vector cache.** Without preparation, the first hybrid search after a rebuild (or the
  background warm-up at start) writes `data/cache/vectors-<key>.zvec`: the
  index's vectors as one memory-mapped matrix. The October sample used about
  490 MB. At revision 4513 the file held 496,103 vectors in 797,733,752 bytes.
  The key binds the index file's identity, build time and embedding space, so a
  rebuilt index gets a new cache. Cleanup keeps the newest two and leased maps. The directory is 0700
  and the files 0600. `zurvan-mcp build-cache` builds it ahead of time.
  The December [refresh study](../superpowers/plans/2026-12-15-refresh-and-first-search.md)
  found that renaming a prepared database can leave the vector file reusable
  while invalidating the path-specific metadata lookup. The command's timer
  starts after metadata lookup. Measure whole-process elapsed time and check
  the served revision after publication. A loaded vector count alone cannot
  establish readiness for a new generation.
  A server that cannot write `data/cache/` (a sandboxed session) builds a
  private copy in the temp directory instead (`zurvan-mcp-vectors/`, 0700,
  refused if it is a symlink or owned by another account) and never writes
  the store; if neither place is writable, hybrid search falls back to
  keyword results and the notice names both paths and the fix.
- **Hot reload.** `zurvan index search` promotes a new index atomically; the
  server notices on its next call and serves the new generation, waiting for the
  new cache rather than mixing generations: every connection is checked
  against the generation its metadata and vectors came from, and a call that
  a promote lands in starts again on the new one (twice at most; under a
  storm of promotes it answers `the search index was replaced during this
  call; call again`).
- **Environment.** `ZURVAN_ROOT` (or `--root`) picks the store;
  `ZURVAN_SEARCH_DB` the index; `ZURVAN_MCP_READONLY` (writes only when exactly
  `0`); `ZURVAN_MCP_ALLOW_RAW_READ`; `ZURVAN_PYTHON` (write bridge);
  `ZURVAN_CODE_ROOT` (where `scripts/` lives, default: the checkout the binary
  was built from); `ZURVAN_MODEL_DIR`; `ZURVAN_MCP_STAMP`.

### Optional macOS concurrency settings

Use the same local executable for preparation and serving. For an
existing private development store with a prepared search index, these
commands enable both options. Set `READER` to the release binary and
`STORE` to that store's absolute root. Leave `ZURVAN_SEARCH_DB` unset.

```bash
ZURVAN_PREPARE_POSTINGS=1 "$READER" --root "$STORE" build-cache
ZURVAN_MCP_JOIN_SCANS=1 ZURVAN_MCP_READONLY=1 ZURVAN_MCP_ALLOW_RAW_READ=0 \
  "$READER" --root "$STORE" serve
```

- Preparation is optional. It writes `data/cache/common-terms.zfts` by
  atomic replacement. It selects vocabulary from the index alone. The
  postings shortcut requires the same database generation and executable.
  A rebuild or binary replacement invalidates it. Ordinary SQLite queries
  still work when the cache is absent. Keep the overhead out of automatic
  publication unless measurements justify it.
- Joining is optional and independent of preparation. It requires the
  standard database, a private 0700 cache, and a local socket path shorter
  than 104 bytes. A busy reader accepts up to 64 peers from the same user
  and executable path. The private user account is the trust boundary.
  The socket carries a 32-byte request digest and up to 50 row numbers
  with scores. It closes when scoring finishes. The 0600 lock file
  remains empty between requests. The directory contains private data.
- Each client checks visibility and hydrates its own results. A different
  request, protocol failure or two-second timeout uses local scoring.
  Remove the environment flag to disable joining. The normal keyword
  cache and vector preparation commands are unchanged.

See [the concurrent search study](../audits/2026-12-27-concurrent-search.md)
for the measurement limits. The installed server has separate release gates.

For stores with at least 8,192 embeddings, opted-in readers also start
the ordinary freshness check while scoring a newly opened generation.
They leave the secondary keyword cache unopened until a keyword request.
The first such request can therefore take longer. The stamp still checks
its own generation and the usual five-second freshness limit.

## Measured (2026-10-19, live store, index rev 745, 303,080 chunks)

| | Python server | Rust server |
|---|---|---|
| hybrid search p50 / p95 | 11,844 / 27,983 ms (6.8 s warm on a quiet machine) | 70 / 92 ms (2026-10-20; was 129 / 194 ms) |
| keyword search p50 / p95 | several seconds | 80 / 110 ms (2026-10-20; was 618 / 1,224 ms) |
| context p50 / p95 | 10,962 / 27,662 ms | 174 / 283 ms |
| `zurvan_status` p50 / p95 | 2,103 / 12,051 ms | 7.6 / 62 ms warm; 74 ms on a fresh process's first call (2026-10-20; was 6.5 s) |
| physical footprint after 100 searches | — | 137 MB (+ the 465 MiB file-backed vector map, clean) |

Parity on the same store, every group, on both MCP protocol versions: 312 cases,
302 identical, 10 expected divergences (the read allow-list refusing what Python
serves, and the eval tools' one-line prefix), 0 failures. The instrument scores
the same on both servers. Since 2026-10-20 keyword search and the first
`zurvan_status` meet their targets (see Operations), and so does hybrid p95
under 150 ms (92 ms, after the FTS pool). At closure these targets were missed: hybrid p95 under 150 ms,
keyword under 400 ms, and the first `zurvan_status` of a fresh process, which waits for
the start-up metadata scan. Design §10.4 has the full table.
