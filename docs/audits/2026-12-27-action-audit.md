# Zurvan action and latency audit

27 December 2026, Australia/Sydney

## Follow-up

The original run below predates [local PDF and DOCX support](../publication/export-formats.md).
Both formats now pass CLI round trips with citations. The [reader and
recovery checks](2026-12-27-reader-and-recovery.md) record the next
refresh, document and concurrency measurements.

## Scope

The [CLI parser](../../scripts/cli.py) exposes 25 families and 122 leaf commands.
The single `refresh` parser has five actions. The MCP contract exposes
[20 tools](../../rust/zurvan-mcp/fixtures/tools_list.json). The [Rust executable](../../rust/zurvan-mcp/src/main.rs)
also supports serving, cache preparation, doctor and self-test.

A fresh generated store exercised 103 distinct CLI paths in 119 calls.
Of these calls, 116 succeeded and three returned the expected refusal.
The mock search index failed the production health check, and the PDF
and DOCX exporters reported missing support. HTML, Markdown and JSON
exports passed. Each member of the ZIP matched its manifest. The run
ended at managed revision 17, with no ledger drift. A successful exit
alone cannot establish answer quality.

The cases included initial build and reuse, a second navigation rebuild
with no write, search, graph, context, recorded trace and replay, snapshot
creation and restore, managed revisions, federation, review and publication.
On the single generated search trace, source recall and hash integrity
were 1.0. Event completeness was 2/3. A search trace lacks the context
assembly event. MCP and tool-call provenance (R3) remains unimplemented.

A separate 35-test run covered 11 more distinct CLI paths and the
other refresh modes. It exercised adoption, erasure, approved structured
backfill, refusal of a mock proposal and private Boundary errors. The
review server, browser, watcher and service manager had test doubles.
RTBench generated 200 DEV cases, passed 12 validity checks and reproduced
the report for an oracle sample of ten cases with 218 questions.
No live service registration, user browser action or disclosure grant
was part of this check.

The [compiler comparison](../evaluation/2026-12-27-z4-context-quality.md)
and [planner harness tests](../../tests/test_eval_planner.py) cover the next
two paths. The six Z1b commands have separate authority and test coverage.
The status and seal preflight succeeded. A declared promotion attempt
returned `CANDIDATE_FAILED`, left five attempts and provided no verdict.
Synthetic [client](../../tests/test_z1b_client.py) and
[broker](../../tests/test_z1b_broker.py) tests exercise invocation, cleanup
and eligibility. No further protected run or reserve acceptance was attempted.

## Write timings

On 4,003 to 4,095 generated authoritative files, ten alternating pairs
per operation used warm Python dispatch after one warmup per arm. The
manifest still stats every file, checks for external changes and records
a single revision for each managed change. Every new manifest matched
the original computation. The faster scan won 67 of 70 pairs.

| Operation | Original median ms | Updated median ms |
|---|---:|---:|
| Remember | 878.63 | 397.63 |
| Add decision | 733.66 | 496.95 |
| Add question | 859.12 | 340.32 |
| Add claim | 830.67 | 376.00 |
| Agent post-edit | 736.95 | 345.30 |
| Ingest new text | 763.12 | 259.27 |
| Ingest duplicate text | 566.21 | 211.75 |

A separate ten-pair study per entry point used the new manifest scanner
in both arms. With 160 to 204 claims across five projects, rendering
and reporting a new assertion materialized only that claim’s visible
history. The CLI median fell from 811.54 to 424.31 ms. The Python
memory writer inside an MCP operation went from 536.81 to 171.55 ms.
These timings exclude transport. The full-state comparison checked
each field, including inherited evidence. The two studies measure
different costs and their savings do not add.

## Other work

- The [launcher](../../scripts/zurvan) reuses the interpreter's first
  dependency check. Argparse builds the selected family on the ordinary
  path and the full tree for general help. All 146 help pages matched
  the original. Across five fresh-process pairs, median CPU time fell
  from 332 to 178 ms for version, 366 to 297 ms for keyword search and
  362 to 298 ms for automatic launcher startup. Elapsed time varied
  under load. Project listing was slower in the final wall-clock sample.
- [Snapshot creation](../release/snapshots.md) hashed each archived
  stream in one pass. On 1,000 generated pages, the median fell from
  5.42 to 3.32 s across six alternating pairs. Compressed size grew
  from 337,997 to 396,028 bytes. All 14 archives including warmups
  matched both source and manifest. This timing predates the final
  checks for linked parent directories.
- [Navigation](../../scripts/rebuild_index.py) skips identical bytes and
  asks Git once with exact NUL-delimited paths. If Git cannot classify
  a page, the index omits its title. [Report review](../../scripts/review_audit.py)
  distinguishes JSON line breaks from Windows paths. Bundle creation
  checks one report and scans each rendered format before replacing
  an existing bundle.
- See [reader and builder qualification](../superpowers/plans/2026-12-15-refresh-and-first-search.md#reader-and-builder-qualification-27-december-2026)
  and the [paired publication results](../../CHANGELOG.md#incremental-publication).
  The loaded 8 GiB host makes these engineering observations unsuitable
  for a production latency guarantee.

## Command coverage

Each path appears once below. The first table groups direct CLI calls
on a disposable store. Several calls also checked variants such as
hybrid search, planned search, trace output, both graph formats and
repeat rebuilds. For `refresh`, the direct calls were `status` and
`once`. The three service actions used test doubles.

| Family | Direct paths | Commands |
|---|---:|---|
| `project` | 20 | `register`, `list`, `current`, `use`, `doctor`, `snapshot`, `search-all`, `context-all`, `federation stats`, `federation doctor`, `decisions-all`, `decisions-similar`, `decisions-conflicts`, `decisions-stale`, `decision-memory rebuild`, `radar scan`, `radar contradictions`, `radar policies`, `radar drift`, `radar report` |
| `evidence` | 5 | `build`, `list`, `inspect`, `export`, `redact` |
| `report` | 5 | `compose`, `list`, `inspect`, `export`, `validate` |
| `review` | 3 | `list`, `audit`, `index` |
| `publish` | 4 | `export`, `bundle`, `citations`, `validate` |
| `trace` | 5 | `list`, `inspect`, `validate`, `replay`, `prune` |
| `remember` | 1 | direct |
| `decision` | 4 | `set-project`, `supersede`, `history`, `add` |
| `boundary` | 5 | `build`, `status`, `scan-diff`, `audit`, `scan` |
| `claim` | 14 | `add`, `supersede`, `retract`, `revise`, `show`, `history`, `list`, `verify`, `conflicts`, `migrate`, `doctor`, `impact`, `stale-derived`, `regenerate` |
| `question` | 2 | `add`, `resolve` |
| `search` | 1 | direct |
| `context` | 1 | direct |
| `audit` | 1 | direct |
| `refresh` | 1 | direct |
| `index` | 3 | `rebuild`, `search`, `health` |
| `eval` | 5 | `search`, `movers`, `reproduce`, `provenance`, `validate-gold` |
| `graph` | 6 | `rebuild`, `stats`, `neighbours`, `expand`, `trace`, `export` |
| `session` | 2 | `start`, `close` |
| `agent` | 3 | `preflight`, `prime`, `postedit` |
| `version` | 1 | direct |
| `doctor` | 1 | direct |
| `snapshot` | 3 | `create`, `list`, `restore` |
| `knowledge` | 7 | `status`, `doctor`, `bootstrap`, `callers`, `reconcile`, `snapshots`, `gc` |

| Other evidence | Paths | Commands |
|---|---:|---|
| Stubs, controlled fixtures and refusals | 11 | `bench rtbench generate`, `bench rtbench report`, `bench rtbench run`, `bench rtbench validity`, `boundary release`, `claim adopt`, `claim erase`, `claim structure`, `review checklist`, `review open`, `review serve` |
| Compiler and planner comparisons | 2 | `eval planner`, `evidence compile` |
| Broker preflight | 2 | `eval z1b seal-check`, `eval z1b status` |
| Failed candidate invocation | 1 | `eval z1b promote` |
| Synthetic cases and eligibility only | 3 | `eval z1b dev`, `eval z1b final-acceptance`, `eval z1b run` |

## MCP inventory

The [protocol harness](../../scripts/mcp_parity.py) compares the Python
and Rust implementations using disposable roots. It checks permissions,
outcomes and ledger effects for writes. The [smoke tests](../../scripts/e2e_mcp_smoke.py)
also exercise resources, prompts and refusal behavior. A contract match
cannot prove end-to-end provenance or a production speed target.

- `zurvan_search`
- `zurvan_orient`
- `zurvan_context`
- `zurvan_read_page`
- `zurvan_graph_stats`
- `zurvan_graph_neighbours`
- `zurvan_graph_expand`
- `zurvan_status`
- `zurvan_eval_search`
- `zurvan_validate_gold`
- `zurvan_remember`
- `zurvan_decision_add`
- `zurvan_decision_set_project`
- `zurvan_decision_supersede`
- `zurvan_claim_add`
- `zurvan_claim_supersede`
- `zurvan_claim_retract`
- `zurvan_claim_show`
- `zurvan_claim_history`
- `zurvan_question_add`

## Follow-up checks

After the generated command run, the [restore tests](../../tests/test_restore_snapshot.py)
checked that a missing or mismatched manifest cannot silently downgrade a
Zurvan archive to an unverified restore via different capitalization.
Restore refuses linked ledger files and directories. The
[navigation tests](../../tests/test_check_gate_index_rebuild.py) cover
hard links and the [manifest tests](../../tests/test_knowledge_manifest.py)
simulate an unreadable subtree. A partial scan cannot advance the ledger.
Across these tests and the snapshot, ledger and writer modules, 80 tests
passed. The timing trials predate those additional refusal checks.

The [full rebuild comparison](../../CHANGELOG.md#full-rebuilds-and-final-append-check)
includes the initial slowdown, two controlled follow-ups and the final
append run. The search, embedding-identity, cache, incremental and index
integrity checks passed all 130 focused cases. A second 119-call run
after the restore changes reproduced 116 successes, three intended
refusals, the verified ZIP and a clean revision 17.
