# Testing Guide

Zurvan has a robust multi-layered testing strategy enforced by a master quality gate.

## Planned search and evidence packs

Build the Rust server in a disposable checkout and point `CANDIDATE` at the
result. The [comparison](../scripts/mcp_planner_parity.py) generates its own
store and uses the local MiniLM cache offline. Add `--mock` for mechanics.
Use the same Python environment as Zurvan, including `tokenizers`.

```bash
CANDIDATE=rust/zurvan-mcp/target/release/zurvan-mcp
python -m scripts.mcp_planner_parity --binary "$CANDIDATE"
python -m pytest -q tests/test_mcp_planner_parity.py tests/test_context_compiler.py
```

Check both servers on both protocols. The comparison requires the same route,
status, resolver, ordered IDs and tiers as the Python reference. It also tests
a retracted claim against an older index and an incompatible keyword request.
Use `--fixture-only` to create a private temporary DEV fixture with 12 authored
queries for paired `scripts.eval_search` runs. This option retains the generated
store and prints its paths. Ordinary parity runs remove their temporary data.

The [fresh evidence study](evaluation/2026-12-27-z4-fresh-evidence.md)
uses a disjoint generated corpus and labelled targets. Point
`TOKENIZER_JSON` at the local tokenizer named in the study.

```bash
python -m scripts.eval_context_fresh --tokenizer "$TOKENIZER_JSON"
python -m pytest -q tests/test_eval_context_fresh.py tests/test_publication_documents.py
```

Install both [optional renderers](publication/export-formats.md) to
exercise binary export round trips. Check skipped cases in the test summary.

## Concurrent readers after an edit

Set `BASELINE` and `CANDIDATE` to two trusted local release executables. The
[reader comparison](../scripts/bench_refresh_readers.py) creates a fresh
temporary store. It accepts no existing store. Start with a small run.

```bash
python -m scripts.bench_refresh_readers --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --readers 4 --pages 16 --chunks 256 --rounds 2 --mock
```

Omit `--mock` for cached MiniLM. The study holds two groups of 1, 4 or 16
servers open and alternates which group reads first. Budget memory for both.
Each round makes a managed one-page edit, waits for both indexes, then times
three calls per reader. A wrong revision, empty answer, degraded search or
response mismatch stops the run. The JSON lines include the binaries, input
manifests, elapsed time through refresh completion, response digests and
group maxima. The summary reports p95 only with at least 20 rounds. Write
time includes starting the one-shot worker. The second group benefits from
prior reads. This measures local stdio. Keep device, transport and production
qualification separate under the [release checklist](superpowers/plans/2026-12-15-refresh-and-first-search.md#task-5--prove-the-release-and-recovery-path).

Add `--join-scans` to request in-flight sharing on the candidate alone.
The header records the request. A long socket path or unsupported host
can still lead to ordinary local scans. Choose a short private temporary
directory on macOS. Confirm joins using `ZURVAN_MCP_PROFILE=1` on the
server in a separate run and compare semantic scan counts with the
number of requests. The [scale study](audits/2026-12-27-concurrent-search.md)
also measures distinct callers, preparation and launch.

## Automatic refresh after log edits

Use a private, initialized store and an interpreter with the project requirements and the offline MiniLM weights. Check the selected store with `scripts/zurvan knowledge status` first. The watcher is optional. Run only one watcher per store.

```bash
scripts/zurvan refresh once
scripts/zurvan refresh watch
# Or register the current interpreter and store for this macOS user
scripts/zurvan refresh install
scripts/zurvan refresh status
scripts/zurvan refresh uninstall
```

The foreground watcher and the per-user LaunchAgent do the same work. The agent pins the canonical embedding provider and model and disables network model downloads. Reinstall after moving the checkout or interpreter. Uninstall stops the job and removes its plist. The indexes remain usable. A manual full rebuild is still available.

The worker waits for a quiet second after Markdown edits under wiki or docs. It checks root documents, claims and the ledger on each heartbeat. A 15-minute audit catches missed events. The [watchfiles settings](https://watchfiles.helpmanual.io/api/watch/) bound each notification batch and provide idle heartbeats. A second edit during publication queues another pass. A single snapshot feeds two independent, atomic publications. When both are needed, a spawned process builds the graph while the main worker loads the model and updates search. Readers can briefly see different revisions. A failed side can retry independently with backoff up to five minutes. The first run after a builder change may need a full rebuild.

`watching` reports the process lock. `last` is a local receipt. `revision_pending` compares the receipt with the ledger, so a just-edited guide may still be waiting for its notification. Check both stamps with `scripts/zurvan knowledge status`, then use `scripts/zurvan index health --deep` for vector integrity. If a worker fails, read the error class, stop the watcher and run `refresh once` in the foreground for diagnosis. Keep local output private. A catch-up exit (3) means another write arrived. The watcher retries it automatically.

Exercise the watcher with `python -m pytest -q tests/test_auto_refresh.py` in a disposable checkout with its own store. The process tests cover log bursts, concurrent edits, partial publication, unledgered documents and unsafe paths.

## Package D graph rebuild

Run `python -m pytest -q tests/test_graph_link_scanner.py tests/test_graph_publication.py` for synthetic link, visibility, launcher isolation and atomic publication checks. The launcher regression uses a copy of the program and a different, disposable data directory. Keep both disposable so a broken override cannot select the real installation.

`zurvan graph rebuild --profile` **replaces the selected graph**. On success its last line is JSON. Input bytes count normalized UTF-8 once per visible page. Read time includes both passes. Resolution includes target lookup construction, source-line processing and edge assembly, excluding timed link scans and reads. Total includes snapshot capture, directory traversal, node construction, writes, validation and durable publication. Snapshot cleanup and process startup are outside that timer.

For comparisons, capture once and run each builder with the same immutable snapshot and distinct private output paths. Check revision and manifest stamps, visible page membership, integrity, foreign keys, content digest, ordered rows and neighbor order. Include capture time once per result. Use the matched release protocol in the [refresh plan](superpowers/plans/2026-12-15-refresh-and-first-search.md#task-5--prove-the-release-and-recovery-path) before reporting a percentile.

## Search cache handover

The opt-in rebuild streams the same bytes as the Rust loader in SQLite embedding-insert order. The final files must match the validated index before replacement. The test below uses a disposable store and a Python interpreter with the indexer's dependencies.

```bash
python -m pytest -q tests/test_search_cache_publication.py tests/test_sqlite_publish.py
ZURVAN_PYTHON="$(command -v python)" cargo test --locked --offline \
  --manifest-path rust/zurvan-mcp/Cargo.toml --test prepared_cache -- --ignored
```

The Rust integration tests launch the Python CLI and check active and fresh readers, including an equal-count replacement. They assert zero metadata scans and zero vector builds for prepared generations, compare against independently computed metadata, and exercise lost files and pruning with active maps. Removing a revision, manifest, build time or identity from cached metadata must trigger a single scan of the pinned database. Damaging the vector identity must trigger a vector rebuild. The Python tests compare every byte of the vector and row tables, fail before and after the SQLite switch and stop a subprocess abruptly on either side of the rename.

The 19 December performance check used 4,000 synthetic Markdown pages with two chunks per page and 384-dimensional mock embeddings. Seed the index, warm an MCP process, then alternate ordinary/prepared and prepared/ordinary pairs ten times each. Time the builder, first successful hybrid request, and their combined duration separately. Measure a fresh process after that first request. Use the 19th sorted observation for each 20-sample p95. This is a small synthetic test, with no live capture or embedding inference. The separate MiniLM check used 12 synthetic pages and queries to verify retrieval equivalence.

## Incremental search refresh

Run `python -m pytest -q tests/test_incremental_search.py` to compare a patched store with a separate, clean rebuild. The tests use disposable ledger snapshots. They cover moved and hidden pages, source permissions, unchanged timestamps, model drift, sparse rowids, stale FTS postings, foreign keys and competing publication.

`scripts/zurvan index search --incremental --prepare-cache` **replaces the selected search database**. The first call builds a baseline with a path index and source inventory. Repeat the command after edits. Read the last JSON line for `refresh`, `reason`, indexed and removed page counts, and reused and computed vectors. Removed pages include the old versions of edited pages. The optional cache flag prepares Rust files before publication. The graph has its own refresh command.

The builder checks the closed candidate through a read-only SQLite connection with a bounded mapping hint. Normal health commands retain their original settings. Check mapping isolation and refusal of malformed vectors with `python -m pytest -q tests/test_search_cache_publication.py`. A builder fingerprint change requires a fresh full baseline before the next small patch.

Each call scans visible Markdown, including eligible docs and root files outside the wiki ledger. An incremental build requires a ledger snapshot, a compatible inventory and a read-only, self-contained prior generation. A missing baseline or incompatible format causes a full build. The builder also selects a full build when the number of distinct changed paths exceeds the larger of eight and one eighth of the larger inventory. Both names count for a move. A writable prior, SQLite sidecar, older captured revision or failed validation stops the operation. Investigate that diagnostic before retrying. To return to ordinary full builds, omit `--incremental` and specify `--path-index` if desired. A later incremental run will need to seed again.

A page removed from the new search results may still exist in prior snapshots, caches, SQLite free space or FTS segments. This feature provides logical removal only. See the [development measurements](superpowers/plans/2026-12-15-refresh-and-first-search.md#task-4--reduce-work-for-small-search-updates).

## Package D release and recovery

Use a disposable checkout with its own data and configuration. Build the release binary there so the installed server stays untouched. The tests create temporary stores. Set the executable path to enable live reader checks.

```bash
cargo build --locked --offline --release --manifest-path rust/zurvan-mcp/Cargo.toml
export ZURVAN_E2E_SERVER="$PWD/rust/zurvan-mcp/target/release/zurvan-mcp"
PYTHONPATH=. python -m pytest -q tests/test_package_d_recovery.py tests/test_package_d_e2e.py
ZURVAN_E2E_MINILM=1 PYTHONPATH=. python -m pytest -q tests/test_package_d_e2e.py
```

The MiniLM run needs cached model files. The [recovery tests](../tests/test_package_d_recovery.py) stop a child process at 20 publication boundaries, inspect the surviving generation and check a fresh rebuild. They also keep 1, 4 and 16 readers open through a same-count replacement and attempt a competing write. Process interruption leaves the filesystem powered. See the [release measurements](superpowers/plans/2026-12-15-refresh-and-first-search.md#19-december-isolated-release-exercise) for the remaining qualification work.

### Recovering a selected store

1. Confirm the selected root and ledger with `scripts/zurvan knowledge status`. Investigate a suspect ledger, live builder or SQLite journal before retrying. Never remove a lock file to force a refresh. The idle `.search.sqlite.writer.lock` and `.graph.sqlite.writer.lock` files are expected. The operating system releases ownership when the process exits.
2. Check the published search and graph revisions after an interruption. A failure during directory sync can occur after the new generation becomes visible. Search and graph publish separately.
3. When a rebuild is needed, use the latest authoritative snapshot. `scripts/zurvan index search --path-index --prepare-cache` performs an ordinary full build with a new cache. Omit `--prepare-cache` to use lazy cache creation if the cache publisher is under investigation. Run `scripts/zurvan graph rebuild` to reconstruct the graph. These commands replace the selected databases. Never relabel an older generation as current.
4. Run `scripts/zurvan index health --deep`, compare both revision and manifest stamps against the ledger, and check graph membership, retractions and an expected hybrid result through existing and fresh readers. Check cache readiness after the first hybrid call. A subsequent opt-in incremental build seeds its inventory again.

## Package D exact paths and end-to-end checks

The log-to-reader test starts the watcher on a disposable store, records a managed entry with `agent postedit` and waits for the new revision. Both the active reader and a fresh process must find the text, resolve the new graph edge and report the loaded vector cache. The test uses the selected release executable and keeps installation and data directories separate.

`zurvan index search --path-index` builds a new search database for the selected store and atomically replaces the prior file. Include `--prepare-cache` to prepare Rust metadata and vectors too. Repeat the flags on subsequent rebuilds to keep these options. `zurvan search --plan --json ./wiki/guide.md` uses the path index when present. Existing databases still support the planner through a cached row map.

Run these from the repository root. The integration test requires the local Rust executable and Python index dependencies. The second invocation additionally requires a cached MiniLM model. Downloads are disabled. All writes go to temporary directories.

```bash
cargo build --locked --offline --manifest-path rust/zurvan-mcp/Cargo.toml
python -m pytest -q tests/test_path_index.py tests/test_exact_lane.py tests/test_query_router.py tests/test_mcp_smoke_assertions.py
export ZURVAN_E2E_SERVER="$PWD/rust/zurvan-mcp/target/debug/zurvan-mcp"
python -m pytest -q tests/test_package_d_e2e.py
ZURVAN_E2E_MINILM=1 python -m pytest -q tests/test_package_d_e2e.py
```

The test copies the launcher and Python code to a separate installation. It bootstraps a ledger, builds a graph with both link syntaxes and a full search baseline with incremental refresh and cache preparation enabled, and checks the revision and manifest of each. It verifies integrity, permissions, absence of sidecars and exclusion of a retracted claim. It keeps a Rust stdio client open across a rejected publication and an equal-count incremental replacement. It retracts one claim and restores another, checks visibility before and after replacement and verifies graph membership after rebuild. The test checks search, context, graph neighbours and status, compares a fresh client, exercises relative paths through the planner CLI, then removes the disposable vector file and requires identical recovery bytes.

For timing, measure page resolution, SQLite hydration and the whole CLI separately. Use identical sources, two independent database paths and alternating order. Compare complete results including IDs, tiers and scores. Clear only the legacy map for first-lookup comparisons and separately time repeated reads. Inspect `EXPLAIN QUERY PLAN` for an equality search on `chunks_by_source_path`. The rowid-only projection is covering. Hydrating text also accesses the chunk table. See the [measurements and limits](superpowers/plans/2026-12-15-refresh-and-first-search.md#task-3--use-a-selective-path-index-for-z3b).

## Package D publication checks

The [refresh plan](superpowers/plans/2026-12-15-refresh-and-first-search.md#publication-follow-up) records the observed times and the proposed release checks. To reproduce the limited reader test, use a disposable root and SQLite 3.50.2.

1. Create one synthetic row with an external-content FTS5 table. Index a unique term for the initial generation. Publish with the existing SQLite publisher.
2. Run 20 replacements each with 1, 4 and 16 reader threads. Before each replacement, every reader opens the current file read-only and checks the row and its matching posting. Hold those connections open at a barrier.
3. Stage a distinct copy. Check the inode before making the copy writable. Delete the old posting with its old values, change the row, insert the new posting and run the rank-one FTS integrity check within the same transaction. Close the writer before publication.
4. Publish and release the readers. The held connections must still see the previous row and term. Fresh connections must see the new row and term. Reject any unexpected adjacent-generation term. Count one transition only when both views pass.

The [recorded run](../CHANGELOG.md#2026-12-15c-australiasydney--package-d-publication-follow-up) passed 420 transitions across 60 replacements. It used one publisher and controlled scheduling. MCP latency, multi-process cache behavior, competing writers and interrupted publication require separate checks.

## Running the Quality Gate

Use a disposable checkout with its own data, wiki, configuration, dependencies and evaluation fixtures. Check that environment overrides do not point back to a working store. The gate writes indexes. Never run it alongside another rebuild or watcher. A new public clone lacks the retired private instrument and cannot reproduce all historical gates. Record missing inputs as unverified. For ordinary installation checks use [Setup](SETUP.md).

For a provisioned isolated checkout, run
```bash
export PYTHONPATH=.
export ZURVAN_LLM_PROVIDER=mock
export ZURVAN_EMBED_PROVIDER=sentence_transformers
export ZURVAN_EMBED_MODEL=all-MiniLM-L6-v2
bash scripts/check.sh
```

### What `check.sh` Does

The list below describes the original 22 stages. `scripts/check.sh` now runs gates 0 to 25 and is the authoritative list.
1. **Public Repo Guard**: Ensures no absolute paths, tokens, or private files are tracked.
2. **Pytest suite.** On 6 December 2026, pytest collected 4,129 items and reported one skip during collection. The full run finished with 4,121 passed, 9 skipped, 0 failures and 0 errors. [QA record](../CHANGELOG.md#2026-12-06-australiasydney--qa-fixtures-isolate-graph-reads-and-preserve-teardown-notices)
3. **Reliability Gauntlet**: Processes sample raw files (PDF, MD, TXT) to verify the ingest/extract pipeline doesn't crash on messy data.
4. **Wiki Audit**: Runs `scripts/audit_wiki.py` to ensure all generated Markdown files have correct YAML frontmatter, valid links, and citations.
5. **Index Rebuild**: Rebuilds the search and graph databases.
6. **Retrieval Evaluation**: Runs `zurvan eval search` against `eval/search_gold.jsonl`. That instrument is `RETIRED` in `eval/datasets.json` (it was public in this repository's history), is kept only on the owner's machine and is not in this repository. It can measure but no longer gates a promotion, and its scores are not held-out results.
7. **Provenance Evaluation**: Runs `zurvan eval provenance` against `eval/provenance_gold.jsonl` to gate trace hash integrity, raw-leak absence, source recall, provenance completeness, and graph-context presence.
7. **Graph Context Expansion**: Tests `zurvan context --topic "graph" --graph` logic.
8. **MCP Doctor**: Validates system health before MCP connections.
9. **MCP server tests** cover security, tools, resources, startup, diagnostics and configuration generation.
10. **MCP smoke test** starts the Python server over stdio, checks all 20 tool definitions and exercises selected reads, refusals and isolated writes. Use the [server tests](#testing-the-mcp-server) to check Rust too.
11. **Agent Workflow Smoke Test**: Exercises `session start/close` and `agent preflight/postedit`.
12. **Version Check**: Verifies `zurvan version` output.
13. **Doctor Check**: Verifies `zurvan doctor` output.
14. **Snapshot**: Creates a snapshot and verifies the manifest.
15. **Workspace Registry**: Registers a test project and verifies listing/current.
16. **Federation**: Tests cross-project `search-all` and `context-all`.
17. **Decision Memory**: Exercises `decisions-all` and `decisions-stale`.
18. **Policy Radar**: Exercises `radar policies`, `contradictions`, `drift`.
19. **Evidence Pack Builder**: Builds, inspects, and exports a pack.
20. **Report Composer**: Composes, validates, and exports a report.
21. **Review Workbench**: Boots the review server and verifies it starts cleanly.
22. **Review Audit & Index**: Exercises `review audit` and `review index rebuild`.

## Writing Tests
- All unit tests should be placed in the `tests/` directory.
- Use `pytest` fixtures where appropriate.
- When writing tests that modify memory, use isolated temporary directories or the provided mock fixtures to prevent contaminating the actual `wiki/` directory.

## Testing the MCP Server
Run these checks in a disposable checkout with a seeded test store and its
matching evaluation fixtures. The smoke test starts a separate temporary store
for writes and checks all 20 tool definitions and the file resource template.
Build the release binary first to exercise both protocol implementations.

```bash
cargo build --release --locked --manifest-path rust/zurvan-mcp/Cargo.toml
python -m pytest -q tests/test_mcp*.py tests/test_doctor_mcp.py tests/test_install_mcp_config.py
python scripts/e2e_mcp_smoke.py
python scripts/e2e_mcp_smoke.py --server rust/zurvan-mcp/target/release/zurvan-mcp
```

## Source ranking and tight evidence budgets

The [ranking study](evaluation/2026-12-27-z3b-source-ranking.md) scores
expected pages. The [evidence study](evaluation/2026-12-27-z4-context-quality.md)
also requires the exact supporting text and verifies every citation.
Use a disposable checkout with cached MiniLM and set `TOKENIZER_JSON`
to the pinned local tokenizer described in the study.

```bash
python -m scripts.eval_context_compiler --tokenizer "$TOKENIZER_JSON"
python -m scripts.eval_context_compiler --tokenizer "$TOKENIZER_JSON" --compact-ids
```

Exit 0 means all declared criteria passed, 1 records a measured miss
and 2 indicates invalid setup or execution. Keep both results. These
development questions are separate from the sealed ranking evaluation.
