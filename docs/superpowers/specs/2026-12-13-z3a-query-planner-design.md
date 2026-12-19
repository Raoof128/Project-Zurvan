# Z3a — Query planner, direct resolver and exact lanes (Python reference)

**Date:** 13 December 2026 (Australia/Sydney) · **Status:** DESIGN, survived the 13 Dec gauntlet (§6); Raouf: "gap hunt and go", then "gauntlet it, if it survives go to inline implementation"
(no question round; the calls below are Claude's and are marked as such) · **Stage:** first slice of
canonical Z3 (`2026-09-18-zurvan-2-canonical-upgrade-spec.md` §10, §11.1, §26 Z3), roadmap package C.

## 1. Why

Every query today takes one path: split on `\W+`, OR every word into FTS5, scan every vector, fuse
0.2/0.8 (`scripts/hybrid_search.py:80-92`, Rust `search.rs fts_match`). A claim id, a file path, a
hash, an error string or a code symbol loses its structure on the way in, and nothing can say
"that key does not exist" — every answer is a ranked list. No caller scope exists anywhere in the
query path; isolation holds only because one index covers one store. Z1b closed on 13 Dec 2026, so
there is now a sealed instrument with per-stratum grading (`eval/z1b/spec.json`, 16 strata) and a
free DEV set of 203 items (about 13 per stratum) to measure a planner against.

Evidence gathered for this design (13 Dec 2026): code recon of both engines, a gap hunt of the
store's 2026 record, and current web sources (SQLite FTS5 docs; Authorization-First Retrieval,
TrustNLP 2026; MCP 2025-06-18 / 2025-11-25 / 2026-07-28 changelogs; 2026 routing and code-search
papers). The findings that shape it are cited inline.

## 2. Goals, non-goals, anti-goals

**Goals (Z3a):**
1. An immutable `RequestContext` that every lane receives; the planner may narrow it, never widen.
2. A direct resolver: exact structured keys are answered from their authoritative store, not ranked.
3. A deterministic rules-first router that classifies a query and chooses lanes.
4. Exact lanes on the EXISTING index for routed classes (FTS5 phrase on `chunks_fts`, literal
   `source_path` match). A trigram lane is built only if a pre-declared measurement says it pays (§6).
5. An explicit result status: `ok`, `not_found` (an exact key that resolves to nothing),
   `unsupported` (an intent whose subsystem does not exist), `degraded` (semantic lane unavailable).
6. A `retrieval.plan` trace event and latency recorded by query class.
7. Per-stratum DEV measurement of the planner against today's engine, before/after in CHANGELOG.

**Non-goals (Z3a):** the Rust port and switching MCP `zurvan_search` to the planner (that is Z3b,
under the parity gate); a learned intent router (no training data; 2026 evidence mixed:
arXiv 2604.03455, 2605.27220); HyDE (spec §10.6: LAB only); sentence-splitting claims for S-P-O
(stays with a later Z3 slice); changing the sealed-eval adapter (`z1b_candidate.py`) — it changes
with the next sealed suite, because the current suite's budget is spent; semantic abstention
(needs calibration on the `not_found` stratum; a later slice).

**Anti-goals (a failure even if it "works"):**
- Any change to results for a query the router classes as `semantic`. Those must be byte-identical
  to `search_hybrid` today (same chunk ids, order and scores).
- Any lane, candidate pool or trace that touches a store outside the request's scope.
- A `not_found` for a key that exists, or an `ok` that hides a failed lookup.
- Redefining a gate after seeing numbers.

## 3. Constraints

- Rule 4: a ranking/indexing change needs a before/after `eval_search` documented in CHANGELOG;
  the fusion `policy_id` must change for any query whose ranking can change.
- `search_hybrid` and the fusion policy `weighted_sum_v1_kw0.2` are not modified. RRF lost on
  measurement in 2026-09-13h; it is not reintroduced for the semantic route.
- Published stores are never written in place (`sqlite_publish.py`); a new FTS table, if any,
  arrives only through a full rebuild that publishes a new generation.
- Read-only: searching mints no ledger revision. The resolver reads `data/claims.sqlite`, decision
  pages, the source registry and the trace store; it writes nothing.
- The MCP read allow-list (`wiki/` minus traces, `docs/` minus `docs/evaluation/retrieval/`,
  `eval/`, four root files) bounds every path the resolver may return.
- Instruments: DEV items are referenced by index or stratum only; no query text in any committed
  file, test or log. The 50-item instrument is RETIRED (measure, never gate).
- Never rebuild the live index to experiment: use a throwaway `ZURVAN_ROOT` copy.

## 4. Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Whole canonical Z3 at once: request context, resolver, rules + learned router, trigram table, multi-route fusion, Python and Rust together | Largest value on paper; trigram cost unmeasured (the index is already 1.95 GB), a learned router with no training data, and a Rust/Python parity change in the same step — three unmeasured changes in one measurement |
| B | **Chosen (Claude's call):** Python reference planner ABOVE the unchanged hybrid engine; resolver + rules router + exact lanes on the existing index; trigram as a separately declared experiment; Rust port and MCP switch as Z3b | One change per measurement; semantic queries provably unchanged; ships value for exact/path/hash/error/code at once; agents (who use the Rust MCP server) benefit only after Z3b |
| C | Resolver only (gap hunt's "cheapest first slice") | Deterministic and tiny, but leaves error strings, code symbols and partial paths on the word-bag path, which is where the structure loss is |

B was chosen because it is the smallest slice that tests the whole planner idea end to end while
keeping the semantic route identical, and because its measurement is clean: only routed queries
can move.

## 5. Design

### 5.1 `RequestContext` (`scripts/request_context.py`)

Frozen dataclass: `caller` (str), `capabilities` (frozenset, default `{"READ"}`),
`allowed_projects` (frozenset of registry slugs), `allowed_vaults` (default `{"default"}`),
`allowed_privacy_classes` (default `{"private"}`), `temporal_scope` (None), `provenance_scope`
(None). `narrow(**fields)` returns a new context whose sets are subsets; any widening raises
`ScopeWidening`. `digest()` is the sha256 of a canonical JSON form (for traces).

Enforcement in Z3a is at store granularity, because one index covers one store:
- `for_home(caller)` builds the default context: the home project only.
- Every lane is a function `(ctx, query) -> candidates` and opens a store only through
  `scope.open_store(ctx, project)`, which refuses (`OUT_OF_SCOPE`) a project not in
  `allowed_projects` before any file is opened.
- A vault or privacy class other than the defaults is refused (`UNSUPPORTED_SCOPE`): the registry
  carries no such metadata yet, so the only honest answer is to fail closed (decision recorded in
  the registry later, not invented here).
- Federation (`project search-all`) builds its context from the registry and passes it through;
  it is not otherwise changed in Z3a.

### 5.2 Rules-first router (`scripts/query_router.py`)

`route(query) -> Route(query_class, keys, literal, rules_fired)`. Pure, deterministic, no I/O. Rules
run in this order; the first that fires sets the class:

| # | Rule | Class | Example shape (synthetic) |
|---|---|---|---|
| 1 | `clm_` + 16 hex, or legacy `claim-` + 8 hex | `exact_identifier` (claim) | `clm_0123456789abcdef` |
| 2 | trace id `trace-YYYYMMDDTHHMMSSZ-…` | `literal` (no resolver in Z3a: traces are outside the read allow-list and the graded corpus) | |
| 3 | 64 hex, or a run of ≥12 hex with at least one letter a-f and one digit | `hash` | |
| 4 | a token containing `/` or ending in a known file extension | `path` | `scripts/foo.py` |
| 5 | a double-quoted or backticked span | `error_string` if it looks like an error (rule 6), else `literal` | |
| 6 | error shape: `Error`/`Exception`/`Traceback`/`error:`/`failed`, an `ALL_CAPS_WITH_UNDERSCORES` code of ≥2 parts, or `exit code N` | `error_string` | `SUITE_RENEWAL_REQUIRED` |
| 7 | code shape: `snake_case` with `_`, `camelCase`/`PascalCase` with an inner capital, `a.b(` / `a::b`, or a `--flag` | `code` | `search_hybrid` |
| 8 | a single token that equals an existing decision slug (file present) | `exact_identifier` (decision) | |
| 9 | otherwise | `semantic` | |

The router records every rule that fired (not only the first) so misroutes can be audited.
Rule order and patterns are Claude's call and are what the measurement tests; changing a rule
after the baseline is a new measurement.

### 5.3 Direct resolver (`scripts/direct_resolver.py`)

`resolve(ctx, view, route) -> Resolution(status, hits)` for `exact_identifier` and `hash`.
**One data source (Claude's call, builder check Q1/Q2):** the resolver reads only the page files of
a `StoreView` — the live store root, or a measurement snapshot's frozen `wiki/` — so a measurement
resolves against the same bytes the frozen index was built from, and production and measurement
share one code path. Claim pages are generated from the claim ledger, so their front matter is the
ledger's rendering.
- claim id → the `wiki/claims/*.md` page whose front matter `claim_id` or `legacy_id` matches; its
  `status` is reported, so a superseded or retracted claim is never presented as current.
- decision slug → `wiki/decisions/<slug>.md` if present.
- hash → the `wiki/sources/*.md` page whose front matter `hash:` equals the full sha256, or starts
  with a prefix of ≥12 hex; two or more matches → `ambiguous`, listing up to 10.
- The claim-id and hash maps are built lazily once per process per view, from front matter only
  (the first block of each page), and rebuilt when the directory's mtime changes.
- Every returned path must pass the MCP read allow-list; one that does not is dropped and counted.
- A well-formed key that matches nothing → `not_found`. Malformed keys never reach the resolver.
- The hit's chunks come from the index (`chunks` rows with that `source_path`, in rowid order).
- Out-of-scope: the resolver reads only the stores `ctx` allows.

### 5.4 Planner (`scripts/query_planner.py`)

`plan_search(ctx, query, *, limit, hybrid=True, intent=None) -> PlanResult(status, results,
route, timings, policy_id)`:

1. `intent` (optional, CLI `search --plan --intent`; nothing in DEV passes it): `None` or
   `exact_lookup`/`semantic_lookup`/`code_lookup` route normally. `temporal_state`,
   `contradiction`, `provenance`, `decision_rationale`, `cross_project`, `global_synthesis` and
   `multi_hop_investigation` return `unsupported` with the missing subsystem named — Z3a builds no
   lane for them, so routing them normally would pretend (Claude's call, builder check Q6). Any
   other value is a `BAD_INTENT` refusal.
2. `route = route(query)`.
3. `semantic` → return `search_hybrid(...)` unchanged, `policy_id = weighted_sum_v1_kw0.2`.
4. Otherwise build tiers, de-duplicated by `chunk_id` in tier order, canonical tie order inside a
   tier (`score DESC, chunk_id ASC`):
   - T0 resolver hits (chunks of the resolved page, page order);
   - T1 exact lane: an FTS5 phrase query on `chunks_fts` for the literal/symbol/error span (one
     quoted phrase, `"` doubled; bm25 order, at most 200 candidates), then **literal verification**:
     keep only chunks whose raw `text` or `heading` contains the literal itself, case-insensitively,
     punctuation included; at most 50 kept. A literal with no letter or digit, or shorter than 3
     characters, skips T1. For `path`: an exact store-relative page path is a T0 hit; a path that
     is the tail of exactly one indexed page path is a T0 hit; several tails or a basename
     substring give T1 pages (at most 10, shortest path first). Paths come from the view's page
     list, never from a `LIKE` scan of `chunks`;
   - T2 the unchanged hybrid result for the original query, as fill.
   `policy_id = routed_tiers_v1`. Scores: T0 chunks carry 1.0, T1 chunks 0.99, T2 their own
   hybrid score; order is tier order regardless of score. `status = not_found` only when the
   class is an exact key and the resolver says so; T1/T2 still return what they find, flagged
   non-authoritative.
5. Semantic-lane failure: for a `semantic`-class query the exception propagates unchanged (G1
   identity). For a routed query, T2 is dropped and `status = degraded`; T0/T1 need no embeddings.
   No keyword-only fallback is added (`hybrid_search.py` stays unchanged).

### 5.5 Trace and latency

New event `retrieval.plan` (allowed in `trace_schema.py`): `query_class`, `rules_fired`, `lanes`,
`resolver` (`hit`/`miss`/`ambiguous`/`n/a`), `status`, `scope_digest`, `policy_id`, per-lane
timings. Summary mode records no query text (as today). Out-of-scope stores never appear because
they are never opened. Latency is recorded per lane and aggregated by `query_class` in the eval
report.

### 5.6 Measurement (pre-declared, before any candidate number is seen)

Instrument: DEV (`~/.zurvan/instruments/z1-dev.jsonl`, 203 items, 16 strata) through
`client_dev(..., search=...)`, which already grades per stratum with the sealed grader. Baseline =
today's `search_hybrid`; candidate = `plan_search` with the home context. Both run against ONE
coherent measurement snapshot (`measurement_snapshot.py --require wiki,search`): the snapshot's
`search.sqlite` and its frozen `wiki/` are the index, the `StoreView` and the graded corpus.
Candidate T2 reuses the baseline's hybrid result for the same query (identical by G1), so each
item is embedded and scanned once.

The DEV adapter maps `PlanResult` to grader rows: `status = not_found` → no rows (an abstention);
otherwise the tier-ordered chunks → pages. `not_found` correctness is also computed directly from
`PlanResult.status` in `eval_planner.py`.

**Authoring discipline (Claude's call, builder check Q3):** router rules are written from this
document's rule shapes, the stratum names and synthetic examples only — no DEV query text is read
while writing them. The rules are frozen and committed before the first candidate run. If a gate
fails, at most ONE revision is allowed, declared in CHANGELOG as a new measurement (Z3a-2) before it
runs, and both results are reported. Note the −0.05 per-stratum margin is smaller than one item
(about 1/13 = 0.077), so G2 in practice means no critical stratum may lose an item.

Gate for Z3a (development, not promotion):
- **G1** every DEV item routed `semantic` returns results identical to the baseline (ids, order).
- **G2** critical strata `exact_identifier`, `path`, `hash`, `error_string`, `code`: Recall@10 of
  each ≥ baseline − 0.05 (the committed closure-baseline margin), and their combined Recall@10 ≥
  baseline.
- **G3** overall Recall@10 ≥ baseline − 0.02 and MRR ≥ baseline − 0.02.
- **G4** two-store sentinel test: a store outside `allowed_projects` is never opened; its sentinel
  chunk is in no candidate pool, result or trace.
- **G5** latency p50/p95 by `query_class` recorded for the planner's own work (routing, resolver,
  T1) separately from T2. The planner's own work stays under 500 ms p95 warm for every routed class
  (a ceiling, not a target). T2 is today's hybrid call, unchanged, and is reported, not gated.
- Also reported, not gating: misroutes (a `semantic`-stratum item routed elsewhere, by index),
  `not_found` correctness on the `not_found` stratum for exact-key items, the retired 50-item
  instrument before/after (regression record only).

A failed gate is reported as failed and the router/lane change is not merged as default. Promotion
(non-inferiority on a sealed HOLDOUT) is out of Z3a: it needs a newly sealed suite.

### 5.7 Trigram experiment (Z3a-T, separate measurement)

Only after §5.6 passes. On a throwaway copy of the store, add `chunks_tri` (FTS5 external-content on
`chunks`, columns `heading`, `text`, `source_path`, `tokenize='trigram'`, `case_sensitive 0`,
`remove_diacritics 0` so LIKE/GLOB stay accelerated — sqlite.org/fts5.html). Measure index growth,
rebuild time, and DEV critical strata with T1 = phrase + trigram vs phrase only. Decision rule,
declared now: adopt trigram only if combined critical-strata Recall@10 improves by ≥0.03 with no
critical stratum worse, index growth ≤1.0 GB, and routed p95 stays within G5. Otherwise record it as
measured and not adopted. Queries shorter than 3 characters never go to trigram (it matches nothing
below 3 characters); they stay on the phrase lane or the resolver.

### 5.7.1 Z3a-T measurement (declared 17 Dec 2026, before the run)

- **Unblocked:** §5.7 runs "only after §5.6 passes". Z3a failed §5.6, but Z3a.1 passed gates
  G1–G5 exactly as §5.6 (§11, 13 Dec), so the experiment runs on the Z3a.1 planner. Its sealed
  HOLDOUT promotion (§12.1) failed only the improvement route, which §5.7 does not use.
- **Lane (code on branch `z3a-t-trigram`):** `exact_lane.build_trigram_table` adds `chunks_tri`
  exactly as §5.7 (`trigram case_sensitive 0 remove_diacritics 0`, external content on `chunks`)
  to a writable throwaway copy of a snapshot's `search.sqlite`; the live index is never touched.
  `trigram_literal_hits` takes the top 200 trigram candidates by bm25 and keeps a chunk only when
  its text, heading or path contains the literal, case-insensitively, up to 50 (the phrase lane's
  limits). With `plan_search(..., trigram=True)`, T1 is the phrase hits followed by trigram hits
  not already in T1; the selectivity rule of §11 then applies to that T1 unchanged. Off by
  default, and the lane is empty on any index without `chunks_tri`.
- **Procedure (one run, no Z3a-T-2):** capture a snapshot with `required=("wiki","search")`, clone
  it to a scratch directory, build `chunks_tri` in the clone's `search.sqlite` (record rows,
  bytes before and after, seconds), then `zurvan eval planner --snapshot <clone> --trigram`:
  the DEV set (`36c69543…`) scored three ways on that one index and one hybrid cache: hybrid
  baseline, planner with T1 = phrase (Z3a.1), planner with T1 = phrase + trigram.
- **Decision rule (§5.7, unchanged):** adopt trigram only if the combined Recall@10 of the
  critical strata (`exact_identifier`, `path`, `hash`, `error_string`, `code`, items pooled)
  improves by at least 0.03 over phrase-only, no critical stratum is worse, index growth
  (bytes after minus before) is at most 1.0 GB, and every routed class's planner-own p95 stays
  under 500 ms (G5). Otherwise it is recorded as measured and not adopted. Adopting means only
  that a later, separately declared change may build `chunks_tri` in the real index; nothing
  here changes the live index or default search.

### 5.7.2 Z3a-T result (17 Dec 2026): measured, **not adopted** (index growth over the limit)

One run, as declared. Snapshot `z3a-t-dev-20261217T112918183078Z-83196`, cloned; `chunks_tri`
built in the clone only. Report (private): `~/.zurvan/reports/z3a-t-dev-2026-12-17.json`.

- **Build:** 496,244 rows in 95.6 s; `search.sqlite` 1,951,522,816 → 3,648,262,144 bytes,
  **growth 1,696,739,328 bytes (1.70 GB, 1.58 GiB) against a limit of 1.0 GB: FAIL.**
- **Recall (DEV, 203 items, 190 scored):**

  | | Hybrid | Planner, T1 = phrase | Planner, T1 = phrase + trigram |
  |---|---|---|---|
  | Critical strata R@10 (64 items pooled) | 0.797 | 0.797 | **0.937** (+0.141; needed +0.03): pass |
  | `hash` R@10 (13) | 0.231 | 0.231 | **0.923** |
  | `exact_identifier` / `path` / `error_string` / `code` R@10 | 1.000 / 0.846 / 0.923 / 1.000 | same | same |
  | Overall R@1 / R@10 / MRR | 0.642 / 0.822 / 0.729 | 0.647 / 0.822 / 0.733 | 0.695 / 0.870 / 0.780 |

  No stratum is worse than hybrid or than phrase-only: pass. The whole gain is in `hash`: nine
  items (indexes 26 to 34) that neither hybrid nor the phrase lane returned in the top 10 now rank
  first. The only other mover, `path` index 18 (rank 3 to 1), moves in the phrase-only variant
  too. Misroutes 0, identity violations 0, false not-found 0.
- **Latency (planner-own p95, trigram variant):** code 156 ms, path 142, error 118, hash 55,
  literal 236 (n = 2); all under 500 ms: pass. The phrase-only variant's highest was 61 ms, so
  the lane costs up to about 100 to 200 ms. The run took 70 min rather than about 50; the hybrid
  tier (T2, not part of the gate) ran at about 10.5 s p50 on the cold 3.6 GB copy.
- **Verdict:** three of the four conditions pass and growth fails, so trigram is **not
  adopted** (§5.7.1). The lane code stays on branch `z3a-t-trigram`, unmerged, as the record;
  nothing reaches `main`'s code, the live index or default search.
- **What it shows for later (not a decision):** the gain needs substring matching only for
  hashes, so a narrower lane, for example hex tokens or prefix matches on the `hash` route alone,
  might keep most of it at a fraction of the size. That would be a new change with its own
  declaration and size measurement, never a rerun of this one with the limit moved.

### 5.7.3 Z3a-H hash prefix lane (declared 18 Dec 2026, before the run)

- **Why:** §5.7.2 showed all of the trigram gain came from `hash` (R@10 0.231 → 0.923), at a cost
  of 1.70 GB. A read of the 13 DEV `hash` items on the live index (no planner run, no score)
  found the cause. The nine items the trigram lane fixed (indexes 26–34) carry a 16-, 24- or 32-hex
  key that never appears as a whole token in the word index (phrase query: 0 chunks) but begins a
  longer hex token in exactly one chunk (prefix query: 1 chunk each). Indexes 35–38 carry no hex
  key and route `semantic`; this lane cannot reach them.
- **Honesty about the design:** the lane was designed from that DEV read, so a DEV pass checks the
  mechanics and the gates below. It is not independent evidence of a gain. Only a sealed HOLDOUT
  run (Z1b) is that, and spending one is a separate decision.
- **Lane (code on branch `z3a-h-hash-prefix`):** `exact_lane.hash_prefix_hits(index_path, key)`
  runs the FTS5 prefix query `"<key>"*` on the EXISTING `chunks_fts`. It is used only for routed
  `hash` queries, once for each key, and only for a key of 12–64 characters, all `[0-9a-f]`; any
  other key gives no hits and never reaches FTS5. It takes the top 200 candidates by bm25 and
  keeps a chunk only when its text or heading contains the key, case-insensitively, up to 50
  (the phrase lane's limits). With `plan_search(..., hash_prefix=True)`, T1 is the phrase hits
  followed by prefix hits not already in T1, and the §11 selectivity rule applies to that T1
  unchanged. It is off by default and adds no table, column or file.
- **Procedure (one run, no Z3a-H-2):** capture a snapshot with `required=("wiki","search")` and
  record the SHA-256 of its `search.sqlite`. Then run `zurvan eval planner --snapshot <snap>
  --hash-prefix`, which scores the DEV set (`36c69543…`) two ways on that one index and one hybrid
  cache: planner with T1 = phrase (Z3a.1), and planner with T1 = phrase + hash prefix, each
  against the hybrid baseline. Finally record the SHA-256 again.
- **Decision rule (the §5.7 rule, with the growth limit made exact):** adopt only if all of these
  hold:
  - The pooled Recall@10 of the critical strata (`exact_identifier`, `path`, `hash`,
    `error_string`, `code`) improves by at least 0.03 over phrase-only.
  - No critical stratum is worse.
  - Index growth is **0 bytes** (the two SHA-256 values are equal).
  - Every routed class's planner-own p95 stays under 500 ms (G5).
  - Misroutes, identity violations and false not-found stay at 0.

  Otherwise it is recorded as measured and not adopted. Adopting means turning `hash_prefix` on
  in the opt-in planner (`zurvan search --plan`), with the result logged in CHANGELOG.md. Default
  search, the MCP tools and the Rust server do not change.

### 5.7.4 Z3a-H result (18–19 Dec 2026): every §5.7.3 gate passed, **adopted** in the opt-in planner

- **Run:** snapshot `z3a-h-dev-20261218T014857011756Z-43730` (revision 4545, manifest `4ec5daeb…`),
  `zurvan eval planner --hash-prefix`, DEV `36c69543…`, 190 scored items, one hybrid cache. The run
  took about a day of wall time on a heavily loaded host (load average near 40 at the end). Report:
  `~/.zurvan/reports/z3a-h-dev-2026-12-18.json` (private, 0600).

| Gate (§5.7.3) | Phrase only (Z3a.1) | Phrase + hash prefix | Verdict |
|---|---|---|---|
| Critical-strata R@10, 64 pooled | 0.797 | **0.937** (+0.141, needed +0.03) | pass |
| Any critical stratum worse | — | none (`hash` 0.231 → 0.923; the other four identical) | pass |
| Index growth | — | **0 bytes**: SHA-256 `e20b861d…` before and after | pass |
| Planner-own p95, slowest routed class | 94 ms | 148 ms (`error_string`; `hash` 18 ms) | pass |
| Misroutes / identity violations / false not-found | 0 / 0 / 0 | 0 / 0 / 0 | pass |

- **Where the gain is:** nine `hash` items (indexes 26–34) go from absent to rank 1, the same nine the
  trigram lane moved (§5.7.2), at 0 bytes instead of 1.70 GB. `hash` R@1 goes from 0.154 to 0.846.
  Indexes 35–38 still route `semantic` and are not reachable by this lane, as declared. Path index 18
  (rank 3 → 1) moves in the phrase-only variant too, so it is not this lane's.
- **Overall (not gated):** R@1 / R@3 / R@10 / MRR go from 0.647 / 0.742 / 0.822 / 0.733 (phrase only) to
  0.695 / 0.789 / 0.870 / 0.780. The hybrid baseline on this snapshot is 0.642 / 0.742 / 0.822 / 0.729.
- **Latency caveat:** the p95 values were measured under heavy host load, so they are upper bounds.
  The 500 ms limit holds with more than 3× headroom.
- **What adoption changed:** `plan_search(..., hash_prefix=True)` is now the default, so
  `zurvan search --plan` uses the lane for routed `hash` queries (`hash_prefix=False` turns it off).
  `eval planner` passes `hash_prefix` explicitly in both variants. Default search, the MCP tools and
  the Rust server are unchanged.
- **Not shown:** this is a DEV result on items the lane was designed from (§5.7.3). Whether it gains on
  unseen queries is for a sealed HOLDOUT run (suite `cb5a63c7`, 6 runs left), which is a separate
  decision and has not been spent.

## 6. Gauntlet findings (dry run, 13 Dec 2026, live store read-only)

| Probe | Result | Effect on the design |
|---|---|---|
| Phrase query on `chunks_fts` for an identifier, a script path, an error code, a claim id and a class name | 1–77 hits each in 10–20 ms; every literal-substring hit was among them | T1 on the existing index is viable; no trigram needed for whole tokens |
| The same literals as a substring scan over `chunks.text` | 10–17 s each (full scan) | Literal verification runs only on ≤200 phrase candidates, never as a scan |
| `LIKE` over `chunks.source_path` | 10 s, 0 hits (code files are not indexed; pages are) | Path resolution uses the view's page list (§5.4) |
| Phrase quoting of hostile input (`::`, `--require`, `AND`, `NEAR(a b)`, `*`, empty, Persian) | No errors; punctuation is dropped by the word tokenizer (`--require` matched 30,577 chunks) | Literal verification is required; alnum-free and <3-char literals skip T1 |
| `search_hybrid`, Python, live index | 43 s cold, 19 s warm per query on this machine | G5 gates only the planner's own lanes; DEV costs about 203 × 19 s ≈ 65 min, run once, with T2 reused for the candidate |
| Coherent `measurement_snapshot.capture(required=("wiki","search"))` | 22 s; contains `wiki/`, `docs/`, root files and `search.sqlite`; all 16,714 indexed paths are in the graded corpus (16,781 pages) | The snapshot is the index, the `StoreView` and the corpus for §5.6 |

## 7. Delivery and files

New: `scripts/request_context.py`, `scripts/query_router.py`, `scripts/direct_resolver.py`,
`scripts/query_planner.py`, `scripts/eval_planner.py` (DEV baseline vs candidate, per-stratum and
per-class latency, no query text in output); tests for each, plus the sentinel scope test and a
"semantic route is byte-identical" property test.
Changed: `scripts/trace_schema.py` (new event), `scripts/cli.py` (`search --plan`, `eval planner`),
`scripts/context_export.py` (optional planner path for the CLI only; default unchanged).
Unchanged: `hybrid_search.py`, `fusion_policy.py`, the Rust server, MCP tool schemas, the sealed
adapter.

## 8. Left to the builder

Exact regexes within the rule shapes of §5.2; the per-lane result cap (default 50 per tier);
how chunks of a resolved page are chosen (all chunks of the page, in order, capped by `limit`);
CLI output format for `search --plan`.

## 9. Z3b (next, not this document's scope)

Port router, resolver and planner to Rust; extend `mcp_parity.py` with exact/path/hash/error/code
cases; switch `zurvan_search` to the planner behind the parity gate; extend the MCP result with
`status` and route (structured content per MCP 2025-06-18). Then a newly sealed suite for promotion.

## 10. Measurement declarations

- **Z3a-1** (declared by §5.6 before it ran): frozen planner commit `2befb55`, DEV through
  `eval planner` on snapshot `z3a-dev-20261213T062730120897Z-97156` (ledger revision 4472).
- **Z3a-2** (declared 13 Dec 2026, before it runs, after the Z3a-1 run had started): the final
  whole-branch review found a critical defect (non-current claims could return through the
  routed lanes) and router misroutes of ordinary prose. The fix pass `75c24d8` changes routing
  (the `failed` signal, camel/Pascal-only code in long queries, product names like `Node.js`,
  slash prose and dates) and routed ranking (T0 page interleaving, T1 hiding non-current claim
  pages, partial-hash misses no longer `not_found`). Z3a-2 measures that code with the SAME
  gates G1–G5, the same DEV file and the same snapshot. Both results are reported; Z3a-2 is the
  one that describes the code that ships. This uses the one revision §5.6 allows; there is no
  Z3a-3.

## 11. Z3a.1, selective T1 (a separate change, declared 13 Dec 2026 before it runs)

Z3a's verdict is final and stays **FAILED** (Z3a-1 G2/G3, Z3a-2 G2/G5). Nothing below re-gates it.
Z3a.1 is a new change with its own measurement, judged prospectively.

- **Cause (diagnosed on the live store, derived numbers only):** both Z3a-2 G2 losses are
  error-string items routed with a literal whose phrase lane hit its 50-chunk cap across 25 and
  34 pages. T1 filled all ten slots, the target was in none of them, and the hybrid list held it
  at rank 1.
- **Change (one):** T1 goes above T2 only when it is selective, `len(T1) <= limit // 2`.
  Otherwise T2 keeps the top and T1 fills below it. T0 is unchanged and stays first. The routed
  policy id becomes `routed_tiers_v2`; the plan event records `t1_selective`. The threshold is
  fixed here, before the run, and is not tuned on its result.
- **Measurement Z3a.1-1:** `zurvan eval planner` on a fresh snapshot captured with
  `required=("wiki","search")`, the same DEV file (`dev_sha256 36c69543…`), the baseline recomputed
  on that snapshot in the same run, gates **G1–G5 exactly as §5.6** (G5 warm, harness timing
  unchanged). One run; there is no Z3a.1-2.
- **What a result means:** a PASS makes Z3a.1 eligible for a sealed HOLDOUT promotion once the
  Z1b suite is renewed. It does not make the planner the default. A FAIL is reported as failed.
  Either way default search, the MCP tools and the Rust server are unchanged.

## 12. Z3a.1 sealed HOLDOUT promotion (declared 15 Dec 2026, before either run)

- **Suite:** `cb5a63c776c3ac3a` (sequence 9, HOLDOUT 160 / RESERVE 80, budget 8), sealed 17 Dec 2026.
  First declared on `e5a4f5b756bff36e`, whose baseline run failed `SANDBOX_VIOLATION` (macOS 27.3
  `secd`, allowed at `85cfb24`) and burned it to 80 / 0 before any candidate run. Only the suite id
  changed; the wiring, declarations, runs and prediction below are as first declared.
- **Candidate wiring (the only change):** on branch `z3a1-promotion`, `scripts/z1b_candidate.py`
  answers through `plan_search` instead of calling `search_hybrid` directly. The view is the
  read-only corpus mount (`ZURVAN_CORPUS`, its `search.sqlite`), the project is fixed to `zurvan`
  (what `home_project()` returned for the DEV run; the guest has no registry), and the page caches
  are built before the first request, as `eval_planner` built them before timing. The mapping is
  `eval_planner`'s: the plan's results in order, and an empty answer when the status is
  `not_found` (the grader decides abstention from the scores, so this is an abstention). No
  fallback to hybrid is added: the candidate is the planner that passed DEV. The branch is never
  merged to main as-is, and default search, the MCP tools and the Rust server are unchanged.
- **Declarations:** `eval/z1b/declarations/closure-baseline.json` (role baseline) and
  `eval/z1b/declarations/z3a1-candidate.json` (role candidate), identical except `role`: primary
  Recall@10; critical strata `exact_identifier`, `path`, `hash`, `error_string` with margin 0.05;
  overall margin 0.02; improvement target MRR +0.01; budgets p95 30 s, RSS 4096 MB. Nothing is
  tuned for this candidate.
- **Runs (2 of 8, charged):** (1) baseline: `zurvan eval z1b run --commit 0f06ec5… --suite holdout
  --declare eval/z1b/declarations/closure-baseline.json` from a clean detached worktree at `main`.
  (2) candidate: `zurvan eval z1b promote --commit <branch head> --declaration
  eval/z1b/declarations/z3a1-candidate.json` from a clean detached worktree at that commit. One
  run each. An uncharged refusal may be retried after its cause is fixed; a charged failure is
  reported as failed and is not re-run without a new declaration.
- **Verdict rule (broker §9.5, unchanged):** PASS needs both non-inferiority rules (paired
  bootstrap lower bounds), the resource budget, and a promotion route. With
  `resource_improvement` null, the only route is quality: the MRR difference's lower bound must
  be above 0 and at least 0.01.
- **Prediction, written before any HOLDOUT number is seen:** non-inferiority likely holds (DEV
  had no critical-stratum loss), but the verdict is likely **FAIL on `improvement`**. On DEV the
  candidate moved one item (MRR +0.004); a lower bound above 0.01 needs consistent gains on many
  HOLDOUT items. A FAIL is reported as failed and leaves the planner opt-in.

### 12.1 Result (17 Dec 2026): Z3a.1 promotion FAIL, as predicted

- **Baseline** (`0f06ec5`, current hybrid search, charged 8 → 7): R@1 0.690, R@3 0.828, R@10 0.913,
  MRR 0.814; target missing 0; abstain 0/10; p95 latency bucket 5 s, RSS bucket 1024 MB.
- **Candidate** (`4546470`, the planner, charged 7 → 6): R@1 0.697, R@3 0.830, R@10 0.913, MRR 0.819;
  target missing 0; abstain 0/10; same latency and RSS buckets.
- **Broker verdict: FAIL.** `non_inferiority_critical` true, `non_inferiority_overall` true,
  `resource_budget` true, `improvement` false (the MRR gain of +0.005 does not clear a lower bound
  ≥ 0.01), `resource_improved` false. Nothing was recorded as a promotion.
- **What it means:** on a sealed set the planner never seen in development is no worse than
  hybrid search on any critical stratum, and slightly better at the top of the list, but not by
  the declared margin. It stays opt-in (`zurvan search --plan`); the default does not change. Its
  `not_found` route did not abstain on any of the 10 abstention items (0/10, the same as
  baseline). The branch `z3a1-promotion` is kept unmerged as the record of the candidate.
- **Procedure notes:** the first declaration's suite `e5a4f5b756bff36e` was burned by a charged
  `SANDBOX_VIOLATION` (macOS 27.3 `secd`) before any candidate run; the suite was renewed
  (`cb5a63c776c3ac3a`). The first `promote` was refused `NOT_PROMOTION_ELIGIBLE`, uncharged, because
  `eval/datasets.json` never registered a suite after `bedc01c1` (fixed at `fcf9ed7` with a test);
  the candidate was rebased onto that fix, content unchanged.
