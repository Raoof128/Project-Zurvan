# Package D | Faster refresh and first search

15 December 2026, Australia/Sydney. Research complete for initial sequencing. The 19 and 20 December updates record the graph implementation, opt-in cache preparation, exact-path lookup, incremental refresh, recovery tests and [exact hybrid search measurements](#exact-hybrid-search-follow-up-20-december-2026). Production qualification remains open.

**Decision.** Start with the graph parser. Prepare search metadata and vectors together next. Then add the path index needed by Z3b and trial incremental publication. Run this work alongside the [evidence and planner work](../specs/2026-12-13-z3a-query-planner-design.md#9-z3b-next-not-this-documents-scope). Keep Z3a.1 opt-in. The [October roadmap](../specs/2026-10-22-zurvan-audit-and-upgrade-roadmap.md#12-implementation-order-and-stop-conditions) still governs promotion and the later Z4 evidence pack.

## Evidence and scope

The December study used checkout `691fb6c` plus the 15 December log edits. Revision 4511 measured interactive reads. Revision 4513 measured publication and supplied the independent copies below. Both were clean at measurement. The study scanned all 16,745 published graph documents against their recorded hashes and checked 14 additional tracked Markdown files. A 2026 string appeared in the path or body of 16,272 graph documents. This filter does not date a publication. The machine was shared with a draft process. The samples do not establish whether drafting affected latency.

| Case | Observed result | What it means |
|---|---|---|
| Warm Codex, revision 4511 | 30 rounds, 150 successful calls. Hybrid median / p95 98 / 161 ms. Combined status, search and read 227 / 287 ms | Preserve useful interactive latency. Rust stdio is a separate baseline. See [read study](../../../CHANGELOG.md#2026-12-15-australiasydney--codex-read-latency-and-startup-variance). |
| Live publication, revision 4513 | Graph 328 s. Search about 210 s. First hybrid title query 11.027 s, repeats 368, 267 and 269 ms | Rebuilds overlapped. Record time to each current view and time to both, without summing overlapping intervals. |
| Graph replay | Markdown expression consumed 333.65 CPU seconds in a separate two-worker profile. One document accounted for 206.87 s. Wiki resolution used about 325 million comparisons, including 19,364 unresolved references | CPU time and live elapsed time belong to different runs. Long-line parsing is the first target. Unresolved text is not necessarily an erroneous link. |
| Private graph publication | 17.26 s with literal scanning, 6.58 s with candidate narrowing too. Both matched 16,745 nodes, 22,925 edges and the [graph digest](../../../scripts/graph_schema.py#L70) | One run each. Input copying, live capture and ledger coordination excluded. The digest includes duplicate edges and evidence, excludes generated UUIDs and timestamps. |
| Private cache sequence | Initial preparation 27.06 s, same inode after rename 10.54 s, unchanged final path 0.100 s | The vector file survived. A second metadata file appeared. The last number times cache preparation, not a query. The live 11 s delay has no complete stage trace. |
| Private path count | 49 matching rows in 8.718 s by scan and 0.081 ms with a covering index. One-time build 9.06 s and 45.6 MiB extra | Single equality count on one file. Authorization, result hydration and ranking excluded. |
| Search refresh | 496,084 embeddings reused and 19 computed across 496,103 chunks | [The current builder](../../../scripts/rebuild_search_index.py#L307) still rewrites all three tables. Measure I/O, FTS and validation before optimizing inference. |
| Separate validation probe | SQLite 3.50.2, private independent clone, 496,103 chunks. Existing deep health 13.573 s, foreign keys 1.173 s and FTS5 rank 1 6.936 s. All passed | Additional checks were run separately in sequence. Their 21.682 s total includes two proposed checks. A 15 s total needs further evidence. |

Evidence is recorded in [the change entry](../../../CHANGELOG.md#2026-12-15b-australiasydney--refresh-research-and-upgrade-plan). Private receipts are named there. These measurements are diagnostic. No release or production speedup is claimed.

## Publication follow-up

The [15 December follow-up](../../../CHANGELOG.md#2026-12-15c-australiasydney--package-d-publication-follow-up) records two different checks. Keep both outside promotion scoring.

- [x] **Verify published revision 4515.** Search finished in 219.861 s and graph in 359.145 s, with overlapping builds. The first hybrid title lookup took 14.892 s while validation and graph construction were active. The plan note ranked first and linked to the plan and earlier benchmark. Deep health confirmed 496,137 chunks, FTS rows and embeddings, with 496,090 reused and 47 computed. The graph contained 16,747 nodes and 22,934 edges. The corpus changed since 4513, so these observations cannot quantify a regression.
- [x] **Verify pinned SQLite readers on a synthetic row.** Across 20 replacements per group, 1, 4 and 16 readers completed 20, 80 and 320 transitions respectively, with zero failures. See the [fixture and limits](../../TESTING.md#package-d-publication-checks).
- [x] **19 December graph comparison.** One coherent capture at revision 4558 took 4.234 s. From those identical inputs, the reference took 402.995 s to publish, the scanner alone 37.864 s, and the scanner plus first-match maps 12.147 s. A separate profiled run of the combined version took 8.382 s. All four outputs agreed on graph digest, row order, every neighbor list and visible membership. There were 16,779 nodes, 23,000 edges and 37 hidden claims. Keep the maps. With capture included, the two combined observations straddled 15 s. Workloads overlapped on a shared machine. This does not establish p95.
- [x] **Isolated release timing.** The 20-pair linked fixture and the scale publication probe below retain full graph construction. Production qualification is separate.
- [x] **Isolated system checks.** Task 5 covers MCP traffic, competing writers, equal-count replacement and process termination. See the [scale follow-up](#automatic-refresh-and-reader-contention-20-december-2026) for the remaining first-call gap.

## Global Constraints

- Use a coherent, immutable input with a manifest and ledger revision. Build fixtures in a private temporary root. Keep all raw bytes, frozen pilots, sealed materials and shared production databases outside the test harness. Record only aggregate results in tracked files.
- Keep the canonical embedding provider, model and 384 dimensions. Require the complete embedding identity for reuse. Never let a hash fallback through. Check source coverage and current claim visibility independently of counts.
- Preserve [snapshot capture](../../../scripts/build_snapshot.py) and [atomic SQLite publication](../../../scripts/sqlite_publish.py). Only a sibling build path can be writable. Reject WAL and journal sidecars. Publish the validated, durable, read-only inode with one replacement. Keep readers pinned. Preserve model, revision and project scope on every return.
- One concurrent snapshot mutation invalidates that measurement. Record the invalidation and investigate. Never retry until green. If later ledger writes occur after capture, label the served revision and staleness accurately.
- Keep the default fusion, ordering, permissions, instruments, sealed budget and Rust/Python parity contract unchanged. Record matched before/after `eval_search` runs in CHANGELOG.md for any indexing or ranking change. Promotion requires the applicable sealed verdict. No public push.

## Task 1 | Profile and speed up graph construction

- [x] Instrument capture, page reading, Markdown and wiki extraction, resolution, SQLite writes, validation and publication independently. Record bytes and elapsed time without titles, contents or paths.
- [x] In [graph_build.py](../../../scripts/graph_build.py), replace both whole-body link searches and the source-line path with literal, left-to-right delimiter matching. Preserve the current grammar, newline boundaries, alias and heading handling, repeated links and relative normalization. Stop a line as soon as a necessary delimiter is missing. Never truncate a large source. [Python match order](https://docs.python.org/3.12/library/re.html#re.findall) and [literal search](https://docs.python.org/3.12/library/stdtypes.html#str.find) define the reference behavior.
- [x] Build a first-match map for slug and title using the same ordered, visibility-filtered node list. Keep decision supersession lookup restricted to decision slugs. Preserve evidence and duplicate edges. Exercise title versus slug collisions, missing references and a new page resolving a previously missing target.

```python
first_target = {}
for node_id, node in nodes.items():
    for key in (node["slug"], node["title"]):
        first_target.setdefault(key, node_id)
assert content_digest(reference_db) == content_digest(candidate_db)
```

The first probe accidentally dropped the captured `.md` suffix and disagreed on 1,822 pages. The correction passed 50,000 seeded generated comparisons and the corpus check of 26,540 Markdown and 19,475 wiki captures. Keep that regression, multiline inputs, Unicode, very long lines and malformed links in synthetic tests. Compare normalized content, permission results and traversal order as well as the digest. Reject on any mismatch.

**Stop condition.** Ship the simplest full build meeting the graph goal. Only explore differential edge maintenance if a measured gap remains. Track reverse references, ambiguous winners, deletions, renamed targets and newly hidden claims before reusing edges. [HyperRAG-IHM, EMNLP 2026](https://aclanthology.org/2026.emnlp-main.898/) studies incremental additions. It does not prove correct deletion or access revocation here.

## Task 2 | Make the next search ready at publication

- [x] Measure lookup of metadata, opening or building vectors, model loading, queue delay, FTS, vector scoring and page hydration. Measure wall time around the command because [its internal timer](../../../rust/zurvan-mcp/src/main.rs#L33) starts after metadata lookup.
- [x] After final stamp and validation, precompute counts and metadata for the **final path** using the staged inode's verified identity. [Metadata](../../../rust/zurvan-mcp/src/store.rs#L286) includes the path while [vectors](../../../rust/zurvan-mcp/src/vectors.rs#L45) use generation and space. Avoid a scan on rename. Bind caches to the full embedding and layout identity. Preserve stable chunk IDs, embedding order, row mapping, dimension and expected length.
- [x] Persist private, versioned cache files before switching the database. Sync files and directory. Recheck the pinned generation immediately before publication. Use the database replacement as the sole visibility switch. If a deployment cannot guarantee that ordering, require an independently reviewed single-manifest design. Never overwrite a mapped file. [Memory-map safety](https://docs.rs/memmap2/0.9.11/memmap2/struct.MmapOptions.html#safety) and [atomic replacement](https://docs.python.org/3/library/os.html#os.replace) apply.
- [x] Make [status](../../../rust/zurvan-mcp/src/search.rs) check the same generation key as [the loader](../../../rust/zurvan-mcp/src/vectors.rs#L409). Status briefly showed 496,096 cached rows for 496,103 indexed rows. Test equal row counts with different generations too. A stale status is not proof that queries used stale vectors. The 19 December Rust change compares the displayed index metadata to the loaded map by key and expected embedding count. This is a source change. The installed server still needs a release.

```text
stage, validate, stamp and close the database
pin staged identity and derive cache keys for the intended destination
prepare and verify metadata and vectors, then sync
verify identity again and publish through sqlite_publish
read status and search in an existing client and a new client
reject stale keys, partial files, count mismatches or mixed generations
```

A preparation failure retains the previous publication. After a cache loss, allow a bounded rebuild from the exact immutable generation, with one builder and an explicit pending or degraded status. Test late builders, reader cancellation, disk full, read-only cache directory, interrupted cleanup and active old readers. Do not prune staged or leased files. Moving work before publication must also improve the total time to a usable result.

### 19 December implementation and evidence

The opt-in `zurvan index search --prepare-cache` streams vectors during insertion, then uses the validated counts and final stamp to build the header and final-path metadata. Both files are synced and the database and cache identities are checked before replacement. The updated Rust reader holds a shared lock on the mapped file and verifies the embedding fingerprint. See the [handover tests](../../TESTING.md#search-cache-handover).

Two runs of twenty paired trials each used a local debug MCP server on the same 8,000 synthetic chunks, with embeddings reused. The builder time excludes snapshot capture. The existing process received the first hybrid request. The fresh process was started afterward. Values below are median / nearest-rank p95 in milliseconds. This first run preceded the additional revision, build time and manifest checks.

| Observation | Ordinary rebuild | Prepared rebuild |
|---|---:|---:|
| Rebuild | 415.0 / 472.3 | 438.3 / 507.4 |
| First hybrid request in the existing process | 106.6 / 129.2 | 43.1 / 49.4 |
| Rebuild through first successful result | 519.6 / 611.3 | 481.3 / 550.4 |
| Fresh process through successful result | 55.1 / 62.0 | 53.4 / 71.5 |

The final build repeated the comparison with those checks enabled. Both runs shared the host with other workloads. Compare within each run.

| Observation | Ordinary rebuild | Prepared rebuild |
|---|---:|---:|
| Rebuild | 657.4 / 1172.5 | 697.7 / 1070.1 |
| First hybrid request in the existing process | 139.5 / 204.1 | 58.8 / 78.4 |
| Rebuild through first successful result | 809.2 / 1311.9 | 757.3 / 1147.3 |
| Fresh process through successful result | 85.1 / 109.3 | 77.5 / 100.7 |

The extra build work reduced median time to the first result in the existing process in both runs. Fresh-process p95 moved in opposite directions. The separate local MiniLM smoke passed on both process types. Production-scale measurements, cancellation under contention, actual storage exhaustion and release acceptance remain open. The installed binary was unchanged.

## Task 3 | Use a selective path index for Z3b

- [x] Add the index to a disposable build in [rebuild_search_index.py](../../../scripts/rebuild_search_index.py). Compare database size, build cost, query plan and lookup time for hits, misses, duplicate basenames, Unicode and deeply nested paths.
- [x] Replace the generation-wide map in [exact_lane.py](../../../scripts/exact_lane.py#L99) for eligible exact requests. Resolve authorized paths first, then execute a parameterized equality lookup. Preserve current first-chunk order, ambiguous tail behavior and project restrictions. A covering index cannot by itself speed a caller that still enumerates the table.

```sql
CREATE INDEX chunks_by_source_path ON chunks(source_path);
EXPLAIN QUERY PLAN
SELECT rowid FROM chunks WHERE source_path = ? ORDER BY rowid;
```

Check the [SQLite query plan](https://www.sqlite.org/queryplanner.html) and compare returned IDs, ranks, ties and scores to the reference. Pass Rust parity on path, code, error, hash and exact-identifier cases before any planner switch. Keep Z3a.1's DEV result and the failed Z3a record intact.

### 19 December path and lifecycle checks

The optional `--path-index` flag creates the index after all chunks have been inserted in the private build. The planner checks project scope, matches stored names, authorizes candidates before the cap and hydrates exact matches on one read-only connection. Older databases retain the two-generation map. The router now handles leading `./` before stripping punctuation. See the [usage and test commands](../../TESTING.md#package-d-exact-paths-and-end-to-end-checks).

An isolated store on a shared machine held 4,000 authored pages, 8,000 chunks and 384-dimensional mock vectors. The input digest before and after was `96153bbc4bb4f4018acf985f426cbdd6849997de3efca31e9dc70c724bf15c48`. Both SQLite 3.50.2 files were 21,123,072 bytes. The index used 221,184 bytes from existing free pages. This differs from the earlier 45.6 MiB growth on a larger private clone. Creating just the index on 20 separate copies took 3.97 ms median and 10.42 ms p95. Full rebuild medians with reused embeddings were 791 ms ordinary and 651 ms indexed (p95 2,244 and 1,706 ms). The spread exceeds the index creation cost, so these trials establish no build speedup.

SQLite changed from `SCAN chunks` to `SEARCH chunks USING INDEX chunks_by_source_path (source_path=?)` without a sort. The rowid-only query used a covering index. All rows matched. The table shows nearest-rank p95 database lookup time in milliseconds, 20 alternating pairs after clearing the row map and 50 warm pairs per case. The filesystem cache remained warm. Duplicate means a fully authorized name chosen from pages with the same basename.

| Case | First, legacy | First, indexed | Warm, legacy | Warm, indexed |
|---|---:|---:|---:|---:|
| Hit | 8.617 | 0.520 | 0.323 | 0.309 |
| Miss | 9.879 | 0.326 | 0.218 | 0.266 |
| Duplicate | 8.965 | 0.322 | 0.358 | 0.347 |
| Unicode | 9.372 | 0.426 | 0.292 | 0.275 |
| Deep path | 10.325 | 0.405 | 0.355 | 0.364 |

The first 20 paired CLI trials compared the original resolver and map with the selective implementation before the final legacy connection fix. Identical full JSON results took 1,059 → 327 ms median and 1,405 → 471 ms p95 in fresh Python processes. On a full path the new resolver alone took 23.3 ms median with an empty directory cache, 0.30 ms warm. The full in-process planner including hybrid ranking took 22.3 → 20.8 ms median (50 pairs). After the legacy connection fix, a second 20-pair repeat overlapped with the Rust embedding comparison. The full CLI returned identical JSON in every pair. Median times were 3,039 → 764 ms, p95 6,365 → 1,464 ms and maxima 13,067 → 2,590 ms. New resolver p95 on an exact hit was 160 ms with an empty cache and 2.52 ms warm. In-process planner p95 was 31.0 → 28.6 ms over 50 pairs. Compare the two sides of each run separately. The changes primarily benefit the first lookup. Warm misses cost slightly more. These synthetic observations cannot establish release latency.

A separate five-page MiniLM comparison preserved ranks, IDs, ties and scores across the two index formats. Python and Rust hybrid MCP responses agreed on path, code, error, hash and identifier examples. The [end-to-end test](../../../tests/test_package_d_e2e.py) covered both embedding providers, two matching graph/search revisions, failed publication, equal-count replacement, visibility, active and fresh clients, status and byte-for-byte recovery. The Python planner remains opt-in. The Rust planner port, routed parity, sealed evaluation and release acceptance remain open.

## Task 4 | Reduce work for small search updates

- [x] Use [clone_file](../../../scripts/immutable_bytes.py#L126) on an immutable, sidecar-free prior generation or use a [consistent SQLite backup](https://www.sqlite.org/backup.html). Verify an independent inode before enabling writes on the build path. A hardlink cannot be patched. Reject incompatible schemas or identities and use a fresh build.
- [x] Compare authoritative manifests. Separate content and embedding identity from occurrence, path, section, version, scope, authority and visibility. Reuse only equal inputs. Process creates, edits, renames, deletions, hidden claims and changes to permissions. Recompute changed chunks and update FTS, chunks and vectors together. Treat missing lineage or a tokenizer, chunker or model change as grounds for a full rebuild.
- [x] Preserve the exact old indexed values when deleting external-content FTS entries, before replacing content. Handle ties and [rowid stability](https://www.sqlite.org/lang_vacuum.html) explicitly. Compare the entire result set against a full fresh build. Verify live claims cannot reappear through keyword, graph, cached or hybrid reads.
- [x] Retain [deep index health](../../../scripts/index_health.py#L76) and validate references and [external-content FTS agreement](https://www.sqlite.org/fts5.html#the_integrity_check_command) on the isolated candidate. Abort on any diagnostic row from foreign key validation or any failed check. SQLite [integrity_check alone does not check foreign keys](https://www.sqlite.org/pragma.html#pragma_integrity_check).

```sql
-- Only on the unpublished candidate, before its final close and stamp.
PRAGMA foreign_key_check;
INSERT INTO chunks_fts(chunks_fts, rank) VALUES('integrity-check', 1);
```

A synthetic one-row update left the FTS postings stale. Both counts stayed at one. SQLite integrity and the rank-zero FTS check passed. Rank one returned `SQLITE_CORRUPT_VTAB`. Preserve this negative control alongside successful inserts, updates and deletions.

Measure validation, file writes, merge cost, snapshot time and sidecar bytes separately. Compare a full refresh to the staged update and choose a fallback threshold on development data before acceptance. [Enzyme, 2026](https://arxiv.org/abs/2603.27775) motivates choosing refresh strategies by cost. [AURORA, ACL 2026](https://aclanthology.org/2026.findings-acl.495/) addresses distribution shift, a different problem from refresh cost. Defer model changes.

**Retention.** Logical removal does not guarantee physical erasure in old SQLite pages, [FTS segments](https://www.sqlite.org/fts5.html#the_secure_delete_configuration_option), snapshots or mapped caches. Track retention and leases separately and test revocations before serving older generations. Keep deletion guarantees explicit.

### 19 December incremental refresh checks

The [incremental builder](../../../scripts/incremental_search.py) compares a stamped inventory of visible files on the captured tree. Content hashes catch same-size, same-time edits. Mode changes invalidate the file, and timestamp changes keep the existing freshness readers accurate. All visible inputs still need to be read. A moved chunk can reuse an embedding from the removed set only when its text matches and the complete model identity matches. The occurrence gets a new path and ID. Patches delete the whole old page and reinsert chunks in page order. The prepared cache packs vectors densely and records the actual SQLite rowids.

The [differential tests](../../../tests/test_incremental_search.py) compare every logical chunk, per-page order, embedding, exact and hybrid results on a mixed update. They cover obsolete and damaged inventories, an older captured revision, a competing publisher, sidecars, hardlinks, failed walks, changed model identity, broken references and stale external postings. The [combined test](../../../tests/test_package_d_e2e.py) verifies keyword and hybrid suppression in a running Rust client before the rebuild. After separate graph and search publication it verifies graph membership, equal-count cache handover, existing and fresh readers, a denied publication and byte-identical cache recovery. There is no joint graph and search transaction.

The development sweep used 800 pages of four chunks each, one changed chunk per edited page and mock vectors. Each row gives four paired medians in milliseconds excluding shared snapshot capture. Both builds prepared the cache and used the inventory and extra validation. The harness forced each strategy to observe the crossover.

| Edited pages | Full | Incremental |
|---:|---:|---:|
| 0 | 254 | 159 |
| 1 | 232 | 156 |
| 100 | 263 | 218 |
| 200 | 249 | 254 |
| 400 | 251 | 307 |
| 800 | 327 | 520 |

Use a conservative one-eighth threshold with an eight-path minimum for small batches. Count both names of a move. This is a development heuristic. The optimal choice can change with page length, filesystem and model costs.

The final comparison used 800 pages of 16 chunks each, one edited page per pair and 20 pairs alternating the build order. Both used path indexing, prepared cache files and 384-dimensional mock vectors. The reference was the ordinary full builder. All 20 patched builds were faster, and ordered per-page content and vector digests matched every time. The machine was shared with tests. These developer timings exclude startup and the common capture (median 142 ms).

| Median per build | Ordinary full | Incremental |
|---|---:|---:|
| Builder through cache and durable publication | 1,130 ms | 703 ms |
| Deep health | 101 ms | 99 ms |
| Differing 4 KiB database pages | 3,160.5 | 27 |
| Vector file per generation | 20,582,528 bytes | 20,582,528 bytes |

On the incremental path, inventory took 140 ms, APFS cloning 0.33 ms, removal 8.7 ms, candidate checks 302 ms and streaming the complete vector cache 63 ms at the median. These are separate medians. The last databases were 33,222,656 and 33,685,504 bytes, respectively. Differing pages are a logical comparison. Physical writes, isolated FTS merge cost, storage growth over sustained updates, and first-query timing at production scale remain open for Task 5.

## Task 5 | Prove the release and recovery path

- [x] Compare old and fused readers at synthetic scale. Record all three post-publication latencies, client groups, exact MiniLM parity and the [remaining contention gap](#first-search-after-publication-20-december-2026).

- [x] Run the isolated paired measurements, large edits, background reader groups and ordinary rebuild recovery on generated stores.
- [x] Exercise the release executable across publication and process interruption, verify model parity and compare full, incremental and recovery results.
- [ ] Qualify the production workload. The detailed requirements below remain the release checklist.

These are release targets. The isolated results below cover development workloads. Use the same pinned corpus for each pair and retain every failure.

| Measurement | Proposed goal and decision |
|---|---|
| Graph capture through validated publication | p95 under 15 s. Consider incremental maintenance only for a remaining gap, with a separate 3 s small-update goal. |
| First successful hybrid call after publication | p95 under 1 s for an already running client. Measure fresh process and first three calls separately against the [existing 2 s and 3 s goals](../specs/2026-10-19-rust-mcp-server-design.md). |
| Authorized exact path database lookup | p95 under 10 ms. Separately report resolution and full tool latency. |
| One-page search refresh, including readiness | First require a repeatable improvement over a paired full rebuild with all checks retained. Under 15 s remains a stretch goal. The measured validation cost alone exceeded it. |
| Warm Rust hybrid | Retain p95 under 150 ms on the matched single-reader workload. Report Codex and stdio separately. |

- [ ] Freeze the protocol before testing. Record commit, binary, platform, SQLite versions, CPU, memory, storage, manifest, model, generation and cache condition. Alternate baseline and candidate. Use at least 20 paired runs per reported p95 case and 50 warm calls per tool. Report nearest-rank p50, p95, maximum, sample counts, errors, cancellations, throughput, queue times, peak memory, disk growth and bytes written. Describe smaller samples as exploratory.
- [ ] Exercise no change, 1, 100 and 10,000 changed pages, rename-only, deletion-only and mixed updates. Separate cold process, cold storage, warm and post-publication reads. Exercise 1, 4 and 16 clients, background refresh and competing writers. Measure commit-to-searchable and commit-to-both-current from the actual write, including queueing and any catch-up. Report search and graph revisions separately.
- [x] Interrupt each stage before and after sync, cache preparation, database replacement and directory sync. Verify old or complete new data on restart. Refuse inconsistent snapshots and partial sidecars. Preserve journal recovery rules from [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html) and the [2026 WAL guidance](https://www.sqlite.org/wal.html#the_wal_reset_bug). Keep the published store in DELETE mode.
- [x] Reject mixed scope, unexpected rank changes, stale visibility or data loss. Disable the candidate and rebuild from the current authoritative snapshot with the prior implementation. Never republish an older revision as fresh. Recheck index health, generation stamps, graph digest, retrieval and cache readiness.
- [x] Run the full suite, public guard, diff check, boundary scan, declared retrieval comparisons, Rust parity and MCP smoke in isolation. Keep query text and private outputs out of tracked records. Record measured outcomes and open risks before any rollout.

```bash
# In the isolated QA checkout with its own corpus and indexes
PYTHONPATH=. python -m pytest -q
PYTHONPATH=. python scripts/status_index.py --check
PYTHONPATH=. python scripts/public_repo_guard.py
git diff --check
scripts/zurvan knowledge status
scripts/zurvan index health --deep
```

### 19 December isolated release exercise

**Decision** — Keep incremental publication opt-in. The generated workload met the latency targets below. Production-scale performance, cold storage, physical power failure and Codex transport still need separate acceptance. No installed executable or live database was replaced during this exercise.

**Protocol** — The private protocol was recorded before timing (SHA-256 `15c59a08a4d84ec2af067e47a0cb1c63d9d20fcc43cfd8b6f14f791128c35ebf`). Source base `aef62b108399c5a0f09338f90b4cf2a0093bc4b1` plus the local Package D changes. Locked offline release binary SHA-256 `b10334feaf689e2130e4f359e2059b83956be71d5fcf78a0964dd0c3daf33460`. Apple M2, eight cores, 8 GiB RAM, APFS, 13 GiB free at start, macOS 27.3, Python 3.12.2, SQLite 3.50.2 in Python and 3.53.2 in Rust. Two Rayon threads per server. All timing uses 384-dimensional mock embeddings and local Rust stdio. Other tests shared the machine. Private logs retain each manifest, revision, generation identifier, result digest and observation. Timing excludes process startup except where stated.

**Fixture correction** — A preliminary pair and the first large sweep changed from externally observed to managed writes. The change in snapshot atomicity triggered the expected full fallback and the harness stopped on its incremental-mode assertion. We kept both attempts and amended the fixture to use managed writes for both sides of the paired test and external edits throughout the large sweep. No application check was relaxed.

**Paired refresh** — 800 linked pages of four chunks plus one stable target. Each round commits one page, captures once, builds the graph and alternates the search build order. The ordinary full build includes the path index. The candidate uses incremental updates and prepares the Rust cache. Both serve through independent running clients. All 20 pairs matched on logical chunks, vectors, ordered hybrid results and source stamps. The candidate reached the first result earlier in every pair. The combined time is the sum of capture, search build and first call within each pair, excluding the separate graph step. Each cell gives nearest-rank p50 / p95 / max in milliseconds.

| 20 observations per arm | Ordinary full | Incremental with cache |
|---|---:|---:|
| Search builder | 505 / 570 / 995 | 326 / 387 / 454 |
| First hybrid call | 56.1 / 73.3 / 79.6 | 21.3 / 25.2 / 32.1 |
| Second | 3.54 / 5.00 / 6.03 | 3.59 / 4.81 / 5.73 |
| Third | 3.69 / 4.84 / 5.14 | 3.49 / 5.00 / 5.68 |
| New process through first response, warm storage | 45.5 / 58.2 / 88.6 | 44.1 / 47.6 / 49.5 |
| Capture through first result | 774 / 878 / 1,425 | 571 / 696 / 786 |

Common capture was 214 / 280 / 377 ms and graph capture through publication was 552 / 1,120 / 1,123 ms. Across 50 warm calls per operation on the candidate, hybrid search took 4.19 / 6.45 / 6.51 ms, status 0.84 / 1.90 / 3.98 ms, graph neighbours 3.02 / 5.54 / 7.25 ms and Python exact page lookup 0.38 / 0.74 / 1.34 ms. The latter starts with a resolved page. Python harness peak RSS was 53,723,136 bytes, excluding children. Combined logical data grew from 22,494,454 to 28,154,667 bytes including both stores and caches. In six exploratory repeat pairs macOS process I/O counters reported 9.90–10.01 MB written during the full build and 5.65–5.81 MB during incremental publication. These counters exclude reader-side writes and cannot establish device-level write amplification.

**Background publication** — Independent warm clients issued hybrid calls with a 9 ms pause between requests. Each group overlapped one managed write and one search and graph refresh. No errors, cancellations or backward revision transitions occurred. Queue time measures dispatch from commit to builder start. First and last measure observation of the new search revision after commit. Both measures completion of graph publication after search. Each group is exploratory.

| Clients | Requests | Requests/s | Queue ms | First ms | Last ms | Both ms | Search / graph revision |
|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 72 | 50 | 0.23 | 912 | 912 | 1,131 | 3 / 3 |
| 4 | 324 | 194 | 0.20 | 989 | 1,012 | 1,309 | 4 / 4 |
| 16 | 1,387 | 754 | 2.15 | 1,073 | 1,097 | 1,451 | 5 / 5 |

**Large updates** — The second sweep began with 10,002 pages and 40,005 chunks. Independent full and candidate builds agreed on every ordered per-page row and vector after no change, one edit, 100 edits, rename, deletion, mixed changes and 10,000 edits. Rename and deletion computed zero vectors. The 10,000-path case selected a full build and produced 40,006 chunks, including restored paths. One observation per case cannot establish a percentile.

**Recovery** — [Recovery tests](../../../tests/test_package_d_recovery.py) stop a subprocess before and after search cache preparation, vector sync, metadata sync, cache directory sync, database file sync, replacement and directory sync. Graph tests cover the last three stages. All 20 exits left the old or complete new generation readable. A subsequent ordinary build from the current snapshot restored service and removed abandoned work. The writer lock is separate for each database and remains on disk. The kernel releases ownership on process exit. Late older captures and competing builders are refused. Use the [recovery procedure](../../TESTING.md#package-d-release-and-recovery) for local verification.

**Model and reader verification** — The ordinary full, incremental and recovery builds at fixture revision 3 produced identical ordered results for all 12 authored MiniLM queries. Both databases were current after recovery. Deep health verified 16 chunks, 16 full-text rows and 16 384-dimensional embeddings across 13 pages. Rust and Python matched on 186 read-side cases using a separate generated store. The release run passed 146 Rust tests including prepared caches and 22 comparisons with Python model vectors. The independent CLI lifecycle passed offline with MiniLM. These are functional comparisons, with no sealed scoring or production deployment.

**Suite result, 20 December** — The first run was interrupted after 23 fixture failures. A fresh checkout with the private project denylist, a wiki index heading and two sufficiently long, independent synthetic queries passed 4,417 tests with 9 skips and 6 deprecation warnings. Four skips cover a future bounded FTS policy. Two require an unconfigured host. The remaining three cover operator identity, reserve refusal and opt-in VM isolation. No sealed scoring was requested. The 27-case recovery suite, including three reader counts added during the full run, passed independently on the same builder files. Both language smoke tests, plan checks, diff checks, public guard and boundary scan passed. These checks qualify the local implementation only.

## Exact hybrid search follow-up, 20 December 2026

**Decision.** Keep the exact ranker. A single reader spent a median 27.64 ms in the previous scoring stage. On the same input the revised server spent 13.69 ms on cosine and 0.55 ms on selection. Four independent dot products advance in dimension order, preserving scalar rounding for each row. The general path handles other dimensions and leftover rows. Request-local scores survive hidden-hit refills. Each refill still checks page visibility. There is no shared query or answer cache.

**Workload.** Compare the Task 5 release and the revised release built from the same local changes on top of `aef62b1`. Use macOS 27.3, Apple M2, 8 GB, APFS, Rust 1.97.1, bundled SQLite 3.53.2, eight Rayon workers and two Tokio workers. Generate 16,776 Markdown pages with 496,350 deterministic 384-dimensional mock vectors, revision 1, manifest `26e40c223b0ffa3db331559fc11d680e78109b5c15f6041be2885c7b7d61f7ad`. Use one prepared index with the path index enabled. The file count and vector count exercise scale. The content, term distribution and embedding cost are synthetic.

**Protocol.** Use a single outstanding JSON-RPC request over local stdio, protocol 2025-11-25, hybrid top ten, stage timings enabled. Alternate which release goes first for each pair. Exclude one six-query warm-up per process. Take 50 pairs per class, interleaved across classes. Include the result stamp in the comparison. Separately launch 24 pairs of fresh processes with warm storage and the same mixed query. Start the clock before process creation and stop on the first response. Values are nearest-rank median / p95 / maximum in milliseconds.

| Case | Task 5 | Revised |
|---|---:|---:|
| All 300 warm pairs | 34.23 / 138.57 / 272.35 | 17.69 / 83.37 / 128.11 |
| One lexical match | 30.06 / 38.16 / 56.60 | 16.29 / 18.36 / 19.34 |
| About 3,900 matches | 32.12 / 36.30 / 55.41 | 16.07 / 18.15 / 24.89 |
| Two terms, about 15,000 matches | 35.18 / 46.49 / 113.04 | 17.34 / 20.85 / 29.85 |
| About 62,000 matches | 46.61 / 60.19 / 121.22 | 22.37 / 30.25 / 39.83 |
| About 434,000 matches | 136.83 / 210.76 / 272.35 | 80.97 / 110.81 / 128.11 |
| No lexical matches | 29.53 / 36.05 / 41.60 | 16.71 / 22.90 / 52.10 |
| New process, 24 pairs | 184.89 / 189.23 / 190.14 | 113.75 / 123.81 / 126.00 |

All 324 pairs agreed on the complete tool result. There were no errors or cancellations. The candidate won 298 of 300 warm pairs and all 24 process pairs. Warm calls per second of measured request time rose from 18.6 to 34.9. This excludes harness idle time and the other release's calls. A second 24-pair comparison against the intermediate implementation reduced median launch time from 150.60 to 114.31 ms and p95 from 167.39 to 131.80 ms. The maximum rose from 326.34 to 492.41 ms. In the slowest launch, the tool request took 108.69 ms. Process startup and handshake account for the balance.

**What changed and why**

- [SQLite's MIN/MAX rule](https://www.sqlite.org/optoverview.html#the_min_max_optimization) allows each range endpoint to use an independent seek. In 20 alternating SQL pairs on Python SQLite 3.50.2, the combined covering index scan took 16.02 ms at median and the two scalar subqueries took 0.006 ms. The Rust test checks full-scan steps on the bundled engine. The [June](https://www.sqlite.org/releaselog/3_53_2.html) and [October](https://www.sqlite.org/releaselog/3_54_1.html) releases have different planner changes. This comparison holds the dependency version constant.
- [Rayon join](https://docs.rs/rayon/1.12.0/rayon/fn.join.html) overlaps the four FTS partitions with the exact semantic scan on the same generation. Keep the global BM25 extrema and stable chunk-ID tie break. A direct rowid lookup requires a key match and falls back to binary search for sparse indexes. Two dense arrays cost up to 7.57 MiB together per active call at this size, excluding FTS rows, worker scratch space and mapped files. An empty match set skips the keyword array. Check memory pressure under multiple readers.
- Reuse directory entry types on regular files. Follow directory symlinks through the existing cycle check and retain file-before-directory order. Keep the freshness interval, file-identity checks and read gate.
- The [December fixed-quality benchmark](https://arxiv.org/abs/2612.14076) motivates comparing the final ranked output. [KatoANN](https://arxiv.org/abs/2610.27508) explores lower precision on matrix engines, while [Aker](https://arxiv.org/abs/2609.03712) reuses approximate results. Neither establishes exact hybrid parity here. The [freshness-aware caching study](https://arxiv.org/abs/2607.04281) reinforces the need to measure stale answers if reuse crosses requests.

**Next measurements, in order**

1. Separate inventory, candidate validation, cache streaming, deep health, publication and observed visibility on repeated managed changes. The [incremental maintenance study](https://arxiv.org/abs/2603.27775) motivates treating each maintained output separately. Preserve the [external-content FTS check](https://www.sqlite.org/fts5.html#the_integrity_check_command) and index consistency checks. [Quick check](https://www.sqlite.org/pragma.html#pragma_quick_check) skips index-to-table agreement.
2. Profile common terms and page faults with 1, 4 and 16 readers at this scale. Warm FTS p95 was 79.11 ms versus 20.91 ms for semantic scoring. Stages overlap. Compare the same queries and enforce bitwise score tests before changing FTS partition count or candidate selection.
3. Before deployment compare the installed server, client transport and candidate separately on an approved workload. Measure cold storage, model load, post-publication calls, memory, device writes and restart recovery. Keep the regular full rebuild available and incremental publication opt-in. These local timings do not qualify production.

### Scale publication probe

One managed edit on the scale fixture exposed a bootstrap cost. The ordinary build with path index and prepared cache lacked the compatible refresh inventory. The first opt-in refresh selected a full build and tripped the probe's incremental-only assertion **after** publication. The full builder took 458.16 s under heavy concurrent host load and reused 496,349 embeddings. A new process read revision 2. Treat this as a compatibility observation. The starting state and host load differ from the second run.

The next managed edit used an independent APFS clone, changed one page and recomputed one vector. The builder published revision 3, an existing reader observed it and a fresh reader returned the same results. Both indexes carried the captured revision and manifest. Both old terms disappeared from FTS and each replacement had one match. The updated table had 496,350 chunks with maximum rowid 496,380. Both Rust binaries agreed on 12 additional searches across those sparse IDs.

| Observation on the second edit | Seconds |
|---|---:|
| Capture | 1.38 |
| Plan and inventory | 3.13 |
| Remove prior page | 0.016 |
| Candidate checks including FTS | 15.23 |
| Stream complete vector cache | 9.91 |
| Deep index health | 33.49 |
| Search builder total, including the four preceding rows | 62.90 |
| First call after publication on the running reader | 1.20 |
| Commit to visible search result | 65.48 |
| Graph build following the search call, 16,776 nodes and zero edges | 3.57 |
| Commit through both publications | 69.05 |

This is one observation, with no graph links, real model inference or external queue. Both the 15 s update goal and the 1 s first-call goal were missed here. The two validation stages and vector streaming consumed 58.62 s. Prioritize these before changing the embedding model. Test the first opt-in build separately from subsequent edits. Exercise a representative linked graph before estimating graph speed.

The updated builder uses [SQLite mapped reads](https://www.sqlite.org/mmap.html) only for the private candidate's read-only health connection after closing the writer. It requests at most 2,147,418,112 bytes. SQLite can lower the limit or disable mapping. All health queries remain in place. Four successive deep inspections of the same file took 28.74 s (default), 4.81 s (mapped), 1.95 s (mapped) and 4.15 s (default). They returned identical statistics. Cache state varied and the sample is too small for a percentile.

The code change invalidated the previous builder fingerprint. A fresh opt-in full build reused all 496,350 vectors and took 139.37 s. The next one-page update reused 496,349. Its builder took 26.63 s, including 10.29 s for candidate checks, 5.76 s for cache streaming and 4.39 s for deep health. An existing reader's first call took 1167 ms. Search was visible at 29.31 s and both publications completed at 32.53 s. Both readers agreed and the old posting was absent. These are separate observations on different edits under different host load. They do not establish a repeatable end-to-end speedup.

The final scale check found all three replacement terms exactly once, all three original terms absent and identical complete results from both binaries on another 12 sparse-index searches. The validation and cache costs still put the update beyond 15 s. The measured first call also exceeded 1 s. Peak builder-process RSS increased from about 59 MiB to 1.25 GiB across the two incremental runs. File-backed pages can count toward RSS. This measurement cannot distinguish reclaimable pages from private memory. Measure pressure, page faults and eviction under concurrent use before rollout. Keep the mapping hint confined to the builder and use the previous release for rollback if pressure or I/O failures increase.

## Automatic refresh and reader contention, 20 December 2026

The [watcher](../../../scripts/auto_refresh.py) schedules a check after a quiet second, at startup and after missed events. It compares source inventories for edits outside the ledger, runs graph and search against a single capture and retries either side independently. See the [operating guide](../../TESTING.md#automatic-refresh-after-log-edits) and [regression tests](../../../tests/test_auto_refresh.py). The first full refresh after a builder change establishes a new contract. The ordinary full command and default server remain available.

**Reader comparison.** Same platform, scale, six query classes and alternating stdio protocol as the exact hybrid study above. The generated managed revision 2 had 16,776 pages and 496,350 mock vectors, manifest `66ffa36d5caee8757d2dec33b2dc33da5ffb41dc3957487ea6af2eabde171595`. Compare an isolated copy of the installed executable (`13fd16c3`) to the release candidate (`512bcbe5`). Every complete response matched across 300 warm pairs. No errors or cancellations occurred. Throughput uses request time. Separate 24-pair launch results use the Task 5 binary as baseline and warm storage.

| Warm hybrid, ms | Median | Nearest-rank p95 | Maximum | Calls/s |
|---|---:|---:|---:|---:|
| Installed copy | 34.320 | 124.106 | 201.757 | 19.8 |
| Candidate | 20.085 | 79.181 | 158.174 | 33.4 |

**Builder comparison.** Alternate the original writer and the [mapped writer](../../../scripts/rebuild_search_index.py) against the same two captured one-page updates at revisions 5 and 6. Each APFS clone reused 496,349 vectors and computed one. FTS found the changed term. Control took 27.59 and 33.57 seconds. Mapping read pages of the exclusively held clone took 14.81 and 14.73 seconds. [SQLite describes the trade-offs](https://sqlite.org/mmap.html). Retain the rollback journal, external-content FTS cross-check, deep health and durable replacement. These two pairs are exploratory.

**Contention.** Each reader used a separate candidate stdio server, two Rayon threads and one Tokio worker. One common hybrid query per client before a managed edit, three during its refresh, one after publication and one repeat. The preliminary comparison incorrectly included the advancing ledger field in the stable content digest. The corrected check validates the served revision separately and compares the ordered hits. All 63 in-flight results named the previous index with one outstanding write. All 42 subsequent results named the new revision with zero outstanding writes. All 126 calls succeeded. The largest observed child high-water mark was 1,367,621,632 bytes. These are individual observations at revisions 8–10, with no claim about tail percentiles.

| Clients | Slowest in-flight call, ms | Write through worker exit, s | Slowest first call after publication, ms | Through last result, s |
|---:|---:|---:|---:|---:|
| 1 | 50 | 17.42 | 1,683 | 19.10 |
| 4 | 75 | 16.76 | 1,149 | 17.91 |
| 16 | 299 | 17.77 | 4,541 | 22.31 |

**Release decision.** The one-second first-call goal remains open. Keep the candidate separate from the default server. Measure the generation change under load, including page faults, queueing and connection replacement. Cold device reads, device write volume, power interruption and end-to-end Codex transport still need representative evidence. A macOS LaunchAgent on a disposable offline MiniLM store coalesced three rapid writes into revision 5, computed one vector and reused ten. That run took 62.61 seconds under concurrent test load. It includes service and model startup.


**Scheduler and cache follow-up.** During simultaneous model import and graph construction, a thread sample showed graph reads waiting for the interpreter lock. A spawned graph process now shares the captured input until both writers return. The disposable service handled another three-edit burst in 64.73 seconds under background scheduling and a further burst in 18.19 seconds using standard scheduling. These observations involved different concurrent work. The standard per-user job retains a one-second quiet period, two model threads and one graph process.

A separate single-reader trace at synthetic revision 11 attributed 2.858 seconds of a 3.080-second post-publication call to opening the vector cache. At revision 12 an explicit sequential read of 798,130,928 bytes took 0.287 seconds and the call still took 1.218 seconds. This did not establish a repeatable benefit. Avoid an extra full read by default. Investigate page faults and exact norm calculation separately before changing the cache format.

## First search after publication, 20 December 2026

The [Rust reader](../../../rust/zurvan-mcp/src/vectors.rs) now calculates each row's length and first dot product together. A block of 1,024 rows stores its lengths once per open generation. Each request owns its scores. On macOS a first read of a full-size MiniLM matrix uses up to 1.5 MiB of temporary space per active scan worker for positional reads on the leased file. Later queries use the mapping. Short reads fall back to the same mapping. The cache layout, score order, embedding space, access checks and ranking policy are unchanged.

**Scope.** Compare D7 `512bcbe5` to `468ae761` on the same Apple M2 host using protocol 2025-11-25, eight Rayon workers per server, two Tokio workers, 16,776 generated documents and 496,350 mock vectors of 384 dimensions. Private measurement protocol recorded before the timed comparisons. Source base `aef62b1` plus local changes. Synthetic revision 2 manifest `184a348f6642f997400e5d8d681018d1491d1c39fa21fc855d76bda4c619ec81`. The initial warm comparison overlapped generation replacement and produced a digest mismatch at pair 266. Pruning also removed the original clone source after two replacements. Discard both runs. Independent phases used a retained copy outside pruning, captured response text and compared every complete response. The MiniLM fixture initially identified an older index revision. Both readers and the installed server used a single new captured database for the comparison.

**Measurements.** Alternate process order, one request at a time. Use nearest-rank median / p95 / maximum in milliseconds. The 20-generation experiment replaced the entire private database and corresponding vector and metadata cache identities using APFS clones with unchanged content. The second reader can benefit from OS caching. No device cache eviction. The 300 warm pairs covered 50 queries in each of six classes after six excluded warm-ups. The 24 launches used warm storage. Every measured response matched between binaries. The largest child high-water mark in the replacement probe was 1,591,918,592 bytes.

| Case | Pairs | D7 | Fused reader |
|---|---:|---:|---:|
| First after replacement | 20 | 182.91 / 1,367.43 / 1,419.37 | 149.51 / 417.58 / 529.69 |
| Second | 20 | 19.37 / 33.13 / 397.49 | 34.97 / 260.06 / 342.47 |
| Third | 20 | 18.13 / 33.60 / 201.07 | 20.17 / 53.63 / 203.89 |
| Warm | 300 | 20.74 / 89.75 / 154.84 | 21.15 / 85.02 / 268.24 |
| Launch through first result | 24 | 114.31 / 131.54 / 254.97 | 108.26 / 140.73 / 190.23 |

Warm throughput by request time was 30.9 and 29.7 calls/s respectively. The first-call p95 met its isolated goal. Calls two and three took longer at p95, and the maximum warm latency rose. The new reader avoids a second full scan on the first request. The first mapped scan can now be on the next request.

**Actual edits on generated input.** Each group issued one request per reader before a managed change, three during the refresh, one upon completion and one repeat. All 126 calls returned the expected generation and ordered hits. All 63 reads during refresh named the earlier revision with one pending write. Two Rayon workers and one Tokio worker per reader. Individual observations only.

| Readers | Write through worker exit, s | Slowest first call, ms | Slowest second call, ms | Write through first results, s |
|---:|---:|---:|---:|---:|
| 1 | 29.91 | 321 | 179 | 30.23 |
| 4 | 23.21 | 393 | 922 | 23.60 |
| 16 | 44.19 | 1,749 | 1,506 | 45.94 |

**Follow-up.** A repeat on four replacement generations with 16 clients did not close the gap. A full sequential warm-up added 4.10 and 4.40 seconds and still left maximum first calls at 1.22 and 1.07 seconds. A separate prototype reused per-worker buffers. Across four groups its slowest first calls took 1.10–1.18 seconds. In a direct, alternating 20-pair comparison at synthetic revision 5, the combined first three calls had p95 of 491.72 ms with the original fused reader and 515.80 ms with reusable buffers. Neither additional change ships.

**Decision.** Keep the release candidate separate. The 16-client results still exceed one second. This is a single-host development workload. True cold device reads, physical power interruption, device writes and representative Codex transport timing remain unqualified. Preserve the installed server, original ranking and ordinary full rebuild. A fresh synthetic lifecycle covers automatic log refresh through existing and fresh MCP clients with both generated vectors and offline MiniLM.

## Reader follow-up, 27 December 2026

**Decision.** Retain the existing scorer. An eight-row ARM NEON experiment
transposed four columns at a time to preserve scalar accumulation order.
The exact responses matched. Warm p95 and the isolated first query both
regressed. The experimental code stayed outside the release.

The [20 December method](#first-search-after-publication-20-december-2026)
was repeated on a generated store using base `5e2ef9a`, baseline binary
`8da4e16c`, 496,350 mock vectors, 16,776 pages, revision 2 and manifest
`ba36bbaee537b41c5e6174165168a2f3a20ca4b6923310aa6c9415491c435b6e`.
The warm comparison alternated two releases on 300 pairs after six excluded
calls, eight Rayon workers, two Tokio workers. The replacement study used
two Rayon workers, one Tokio worker and a common-term query. Both binaries
saw the same replacement in alternating order. This is a separate workload
from the December 20 result.

| Workload | Baseline | Experiment |
|---|---:|---:|
| Warm median / p95, ms | 20.27 / 82.14 | 22.60 / 84.60 |
| First after replacement, 20 pairs, median / p95, ms | 309.72 / 594.10 | 491.83 / 621.10 |
| Second after replacement, p95, ms | 1,604.75 | 679.72 |
| Third after replacement, p95, ms | 1,006.93 | 934.66 |
| 16 readers per group, four replacements, slowest first call, ms | 3,906.47 | 3,292.88 |

The loaded host had only 8 GiB of RAM. Both groups stayed open and other
work ran concurrently. The 16-reader measurements are exploratory maxima
and do not estimate a percentile. No cold-device or transport qualification
is inferred. The response digest remained identical across replacement
pairs. A warmed filesystem and APFS clones cannot establish power-loss
durability or physical device writes.

Use the [paired reader harness](../../TESTING.md#concurrent-readers-after-an-edit)
for **actual one-page edits** on a fresh generated store. It times the write
through completion of both publishers and rejects mixed generations or
response drift. A two-round check with four clients per group and 256 mock
vectors verified the harness. The [production workload checklist](#task-5--prove-the-release-and-recovery-path)
remains open.

### Reader and builder qualification, 27 December 2026

For large pages the incremental builder now keeps the longest identical
leading sequence in source order. See the [paired publication study](../../../CHANGELOG.md#incremental-publication)
for the timing and integrity checks. Repeated calls in one process can
also [reuse the parsed evidence tokenizer](../../evaluation/2026-12-27-z4-context-quality.md).

The active Rust executable (`33e938ba`) and candidate (`a425d211`) read a
generated 16,776-page, 496,350-chunk index. Revision 2 had manifest
`e5064146faab2cd4534d0f9bd5fcd344ce7ac37a96316155fde832e8d5211a4b`.
The store used 384-dimensional mock vectors. The candidate maps dense
row IDs directly, uses a compact lookup when gaps are small, limits FTS
partitions to available workers and reduces the macOS initial read
buffer. Neither the scorer nor the query defaults changed.

One reader per arm, six warmups, then 50 alternating pairs in each of
six query classes gave 300 identical response pairs. A refresh was
active on the same 8 GiB Mac. Times are milliseconds.

| Warm hybrid query | Active | Candidate |
|---|---:|---:|
| Median | 92.26 | 93.20 |
| p95 | 486.27 | 468.53 |
| Worst | 7333.80 | 7493.68 |
| Rare term p95 | 286.29 | 126.32 |
| Broad query p95 | 820.86 | 2046.03 |

The 150 ms warm target was missed. Query breadth and background work
matter. This generated collection has a different term distribution
from the December 20 run.

For the replacement test, both groups stayed open. Each reader used two
Rayon workers and one Tokio worker. The harness replaced the prepared
database and cache with a new APFS clone of the same generation. It
alternated which group went first, checking the complete response on
each of three hybrid calls. The table gives the slowest reader in each
16-reader group on the first call, in milliseconds.

| Round | Active | Candidate |
|---|---:|---:|
| 1 | 2852 | 4071 |
| 2 | 4850 | 4379 |
| 3 | 4682 | 6128 |
| 4 | 5529 | 4072 |

All 384 completed responses matched. With four misses per arm, the
second-slowest of 20 rounds could no longer meet the one-second limit.
The run stopped to release memory. No percentile is reported for this
partial series. Later exploratory calls overlapped heavy test activity.
These are loaded-host diagnostics. This replacement procedure checks
cache turnover, while the separate managed-edit harness checks correctness
across revisions. Physical power-loss recovery remains open.

#### Managed edits and cache invalidation

A different test used 16 generated pages, 256 rows and deterministic
384-dimensional vectors. Its initial revision was 1, manifest
`86d65cffe4189690cd48dae9bc1c55570bc9fd4b4d7822e74911bfcc2f39dddb`.
The [managed-edit harness](../../../scripts/bench_refresh_readers.py) made
20 changes through revision 21. After each publication it checked three
calls from each of 16 readers per arm. All 1,920 responses agreed between
the active binary and `a425d211`. Each sample is the slowest client in
that group. The table shows p95 in milliseconds over 20 samples.

| Call after publication | Active | Candidate |
|---|---:|---:|
| First | 184.62 | 156.21 |
| Second | 57.72 | 105.77 |
| Third | 40.63 | 48.78 |

This small test exercises invalidation. The two subsequent calls were
slower at p95. It does not qualify the larger workload.

#### Common terms in short disjunctions

A later [reader change](../../../rust/zurvan-mcp/src/search/postings.rs)
retains at most two compressed posting lists per generation. It uses the
original expression to score overlapping rows. An 8,192-row debug
microbenchmark alternated 20 pairs for each query shape, after a first
call. With one common term plus a unique identifier, median keyword
scoring fell from 203.72 to 11.56 ms. With about 90 other matches, the
median fell from 230.22 to 32.85 ms. These measurements exclude semantic
scanning, result assembly, IPC and first use.

A follow-up on the [revision 3 scale input](../../../CHANGELOG.md#incremental-publication)
compared `33e938ba` and `47478d81`. The two readers completed 22 semantic
scans each including warmups before the run was interrupted to relieve
memory pressure. Swap use exceeded 9 GiB and individual semantic scans
took up to 19.41 and 21.22 seconds respectively. The run did not produce
the planned 300 pairs. It cannot support a percentile or a release claim.

An independent, smaller comparison used the 14,024 rows at revision 3
of the [append study](../../../CHANGELOG.md#incremental-publication),
manifest `87d2e9ca09e179e8629a76333d95fc2168a18ca0c604c8c31b1ec6aeba12a8dc`.
Six warmups preceded 50 alternating pairs per class. Both processes used
two Rayon workers and one Tokio worker. All 300 complete response pairs
matched. The same Mac was busy with other tests. Times are milliseconds.

| Query or statistic | Active | With postings |
|---|---:|---:|
| Pooled median | 13.67 | 10.77 |
| Pooled p95 | 93.82 | 82.43 |
| Worst | 168.18 | 677.11 |
| Marker p95 | 64.95 | 62.98 |
| Zone p95 | 50.07 | 76.18 |
| Harvest or zone p95 | 117.88 | 53.20 |
| Orchard or parcel p95 | 114.78 | 108.63 |
| Orchard or marker p95 | 131.06 | 68.27 |
| No matches in FTS p95 | 107.63 | 111.16 |

Several disjunctions improved. Tail latency for a zone term, missing
terms and the worst case increased. This result does not supersede the
failed scale qualification. Retain the current installation.

### Follow-up on 496,351 rows, 27 December 2026

The [follow-up](../../audits/2026-12-27-reader-and-recovery.md) covers
the source walk, seven refresh patterns, fresh launches, current and
replacement generations, and 60 managed edits with the final candidate.
At one and four readers p95 first calls took 520 and 847 ms. At 16 readers
the first two maxima exceeded three seconds. Keep the current installation.

### Concurrent macOS reader follow-up, 27 December 2026

The [verification record](../../audits/2026-12-27-concurrent-search.md#verification)
covers source revision `92c8a42`. The installed executable and default
ranking remain unchanged.

With 16 simultaneous readers the first-call p95 was 550 ms for identical requests. Distinct requests missed the one-second target with two Rayon workers per client. The [concurrent search study](../../audits/2026-12-27-concurrent-search.md)
records the cost of preparing common terms, the storage conditions,
the full response comparisons and the stopped runs. Keep both switches
opt-in. A generated workload cannot establish application latency or
qualify a new default. The protected adapter still needs an operator's
sanitized failure stage.
