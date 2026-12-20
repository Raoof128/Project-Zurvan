# Status index

Generated from `docs/status/receipts.json` by `scripts/status_index.py`;
do not edit by hand. A status is a recorded fact with its evidence, not a
rung on a ladder: *implemented* (code is on `main`), *tested here* (a test
in this tree exercises it), *operationally closed* (a recorded closure on
the real deployment), *promoted* (a passed predeclared quality/resource
gate), and *not built* for a thing people might otherwise infer exists.
Newest first within a group.

## Promoted

_none recorded_

## Operationally closed

| Date | Item | Evidence | Note |
|---|---|---|---|
| 2026-12-13 | Z1b sealed evaluation | `CHANGELOG.md#2026-12-13-australiasydney--release-close-out-tested-mcp-server-installed-z1b-closed-on-the-live-broker-store-follow-ups-cleared` | Suite 97d564c6d51b048b: five charged HOLDOUT runs spent the budget, then the installed broker refused the ninth attempt with SUITE_RENEWAL_REQUIRED, uncharged. Seal-check 25/25. |
| 2026-09-29 | Z1a observability | `docs/superpowers/plans/2026-09-29-z1a-observability.md` |  |
| 2026-09-28 | Z0 measurement snapshots | `docs/superpowers/plans/2026-09-28-z0-step7-closure.md` |  |

## Tested here

| Date | Item | Evidence | Note |
|---|---|---|---|
| 2026-12-20 | MCP page limits, explicit errors and selected index | `tests/test_mcp_contract.py` | Python and Rust stdio tests cover Unicode reconstruction, file replacement, missing indexes and error flags on both protocol versions. |
| 2026-12-20 | First hybrid query after cache replacement | `tests/test_package_d_e2e.py` | First-call p95 fell from 1367 to 418 ms across 20 generated pairs. Sixteen simultaneous readers still exceeded one second. The staged candidate keeps the default server unchanged. |
| 2026-12-20 | Automatic refresh after log edits | `tests/test_auto_refresh.py` | One snapshot feeds independent graph and search publishers. Twelve tests and a disposable macOS service exercise catch-up, retries and document-only changes. The first call after publication missed the scale target. |
| 2026-12-20 | Package D exact hybrid search at synthetic scale | `docs/superpowers/plans/2026-12-15-refresh-and-first-search.md` | Identical results for 300 warm and 24 fresh-process pairs on prepared mock vectors. Warm local stdio p95 fell from 138.57 to 83.37 ms. Final single-edit search visibility took 29.31 s. Live transport, mapped peak memory under load and cold storage remain open. |
| 2026-12-20 | Package D isolated release and recovery | `tests/test_package_d_recovery.py` | 20 process interruption checks around publication, four writer and snapshot checks, three active reader groups. Local release stdio, synthetic fixture. Production, cold-storage and power-loss acceptance remain open. |
| 2026-12-19 | Package D opt-in incremental search refresh | `tests/test_incremental_search.py` | Synthetic full-build parity, rename reuse, corruption refusals and competing publication. Discrete search and graph refreshes. Live promotion, physical erasure and production timing remain open. |
| 2026-12-19 | Package D exact paths and end-to-end rebuild | `tests/test_package_d_e2e.py` | Disposable ledger and local MiniLM. Graph, opt-in path index, prepared caches, CLI, existing and fresh Rust readers, failed publication and cache recovery passed. Rust planner adoption and live release remain open. |
| 2026-12-19 | Package D opt-in search cache handover | `rust/zurvan-mcp/tests/prepared_cache.rs` | Verified existing and fresh readers on synthetic stores. Prepared generations required zero metadata scans and zero vector builds in the integration test. Production timing and installation remain open. Incremental refresh has separate tests. |
| 2026-12-19 | Package D graph rebuild | `tests/test_graph_link_scanner.py` | Revision 4558, one frozen input. Reference 407.23 s, scanner 42.10 s, combined 16.38 s including the same capture. All content, visibility, ordered rows and neighbor lists matched. Release p95 remains open. |
| 2026-12-19 | Package D vector cache status | `rust/zurvan-mcp/src/server.rs` | Rust source checks the loaded map against the generation and embedding count of the displayed index. Installed binary unchanged. Opt-in cache preparation is recorded separately. |
| 2026-12-19 | Z3a query planner, Python reference, opt-in `search --plan` | `docs/superpowers/specs/2026-12-13-z3a-query-planner-design.md` | Z3a.1 passed its development gate. The 17 December sealed HOLDOUT run failed the required improvement (MRR +0.005, required at least +0.01). Z3a-H passed its development checks and was adopted only in the Python opt-in planner on 19 December. Default search, MCP and Rust routing remain unchanged. |
| 2026-12-15 | Package D one-row SQLite reader check | `docs/TESTING.md#package-d-publication-checks` | 420/420 reader transitions across 60 synthetic replacements. Existing connections retained old postings and fresh connections saw new postings. MCP concurrency, recovery and production performance remain open. |
| 2026-12-15 | Codex and Rust MCP read latency at revision 4511 | `CHANGELOG.md#2026-12-15-australiasydney--codex-read-latency-and-startup-variance` | 150/150 Codex calls succeeded. Status + search + read took 227 ms median and 287 ms p95. Warm Rust hybrid p95 was 119.5 ms. The slowest of five fresh launches took 3.15 s, including 3.03 s in search. |
| 2026-12-13 | Tested Rust MCP build installed | `CHANGELOG.md#2026-12-13-australiasydney--release-close-out-tested-mcp-server-installed-z1b-closed-on-the-live-broker-store-follow-ups-cleared` | Built from main with the QA-tested rust/ tree. doctor, self-test and the end-to-end smoke passed on the installed binary. |
| 2026-12-06 | Full local QA of the November upgrade | `CHANGELOG.md#2026-12-06-australiasydney--qa-fixtures-isolate-graph-reads-and-preserve-teardown-notices` | Gates 0–25 exited 0 on the local working tree. Pytest passed 4,121 with 9 skipped. The wiki audit reported 2,247 findings. |
| 2026-12-06 | Installed Z1b broker seal | `CHANGELOG.md#2026-12-06-australiasydney--qa-fixtures-isolate-graph-reads-and-preserve-teardown-notices` | All 25 seal checks passed. The live budget-exhaustion refusal remains open. |
| 2026-11-04 | F1 extraction claim overwrite: content-identified pages, explicit cross-owner conflict | `tests/test_extract_identity.py` | Audit 2026-10-22 §3. |
| 2026-11-04 | F2 empty evidence admitted: one admission layer on every path | `tests/test_evidence_admission.py` | Audit 2026-10-22 §3. |
| 2026-11-04 | F3 federated hybrid searched the home index: explicit store handle | `tests/test_store_handle.py` | Audit 2026-10-22 §3; federation test in tests/test_cross_project_search.py. |
| 2026-11-04 | F4 mock vectors on model failure: typed EmbeddingUnavailable / EmbeddingSpaceMismatch, identity stamped in the index | `tests/test_embedding_identity.py` | Audit 2026-10-22 §3. |
| 2026-11-04 | F5 trace fusion weights 0.6/0.4 vs scorer 0.2/0.8: one policy object | `tests/test_fusion_policy.py` | Audit 2026-10-22 §3; historical traces annotated in docs/evaluation/provenance.md. |
| 2026-11-04 | F6 response not bound to served generation (Rust): SearchResult.served, stamp_for, pinned graph open | `rust/zurvan-mcp/src/search.rs` | Audit 2026-10-22 §3; deterministic barrier tests in search.rs and context.rs. |
| 2026-11-04 | graph_context secondary reader opens read-only, never creates the store | `tests/test_graph_context.py` | Audit 2026-10-22 §2. |
| 2026-10-20 | Rust/Python live parity gate: 314 cases per protocol, 312 PASS / 2 EXPECTED_DIVERGENCE / 0 FAIL | `scripts/mcp_parity.py` | Protocols 2025-11-25 and 2026-07-28; on the live store at that date. |
| 2026-10-20 | Hybrid retrieval p50 70 ms / p95 92 ms; keyword p50 80 / p95 110 ms; first status 74 ms | `CHANGELOG.md#2026-10-20c` | Reported stdio workload at ~303k chunks; not a universal guarantee. |
| 2026-10-20 | Retired 50-item relevance instrument: top-1 0.72 / top-3 0.74 / MRR 0.7372 | `CHANGELOG.md#2026-10-20c` | Historical retrieval figure; cannot authorise promotion. |
| 2026-09-17 | Boundary v1: recall 10/10, operational false positives 0/200 | `AGENTS.md` | Finite measurement on its stated dataset; the easier new-version case. |
| 2026-06-14 | Frozen provenance golds: 2C 86% / 1B 79% recall | `eval/provenance_real_gold.jsonl` | Frozen; scores committed traces. |

## Implemented

| Date | Item | Evidence | Note |
|---|---|---|---|
| 2026-10-20 | Rust MCP server (15 tools / 7 resources / 4 prompts), harness cut-over | `CHANGELOG.md#2026-10-20d` | Reads native; writes and eval bridge to Python. |
| 2026-10-20 | Z1b sealed evaluation (Rev 3 code merged to main) | `CHANGELOG.md#2026-10-20e` | NOT CLOSED: fresh suite, seal, gates 4/5/9 and verdict outstanding. |

## Not built

| Date | Item | Evidence | Note |
|---|---|---|---|
| 2026-12-15 | Package D production release and first-search readiness | `docs/superpowers/plans/2026-12-15-refresh-and-first-search.md` | Individual opt-in changes have separate development receipts. Production capture, cache handover and incremental search still require matched release measurements. |
| 2026-11-04 | R3 MCP/tool-call provenance events | `AGENTS.md` | Never claim complete provenance (standing invariant). |
