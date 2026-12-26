## Z3b source ranking on the synthetic harbour collection

On 27 December 2026, the planner returned an expected page in first place
for 16 of 24 questions. Hybrid search did so for 15. Both returned every
required page in the first three results.

| Retrieval measure | Hybrid `0f06ec5` | Planner `f047758` |
|---|---:|---:|
| Questions with a first-place hit | 15/24 | 16/24 |
| Questions with all sources by rank 3 | 24/24 | 24/24 |
| Questions with all sources by rank 10 | 24/24 | 24/24 |
| Expected pages found at ranks 1 / 3 / 10, out of 28 | 15 / 28 / 28 | 16 / 28 / 28 |
| Mean reciprocal rank of first expected source | 0.80556 | 0.82639 |

For the four questions requiring two pages each, both methods missed
all targets at rank 1 and returned both pages at ranks 2 and 3.
Three targets moved from second to first (`literal-1`, `path-2`, `key-1`).
Two moved from first to second (`technical-2`, `technical-3`).
The other 19 questions retained their expected-source ranks.

The two Python adapters answered the same 24 pinned Z4 questions, once each,
on a frozen copy of the 50-page, 53-chunk MiniLM store. Each call used
its own ranking computation with a shared offline model. The comparison
used exact source paths at the original chunk positions in the first ten
results. It scored 28 question–source pairs across 27 distinct expected
pages. A second calculation verified all 48 result lists.

This synthetic development comparison measures page retrieval only. It
does not evaluate quote selection, answer quality, production latency or
the sealed promotion criterion. Host contention made the timings unsuitable
for a speed comparison. The charged HOLDOUT failure remains unresolved.

| Frozen input or result | Identity |
|---|---|
| Fixture `tests/fixtures/context_quality_v1.json` | `ddad0acdc877fad47b2f4936eb8a0dd7c394ec117302e80c304761110b3df7b5` |
| Synthetic revision 1 manifest | `3d7d36adafabeb4ce67d36e4d0e567f23549d1103bb10fe1021f3355af0145f5` |
| Index SHA-256, unchanged across the comparison | `6df31c26ed0dbc51db20fb77b5faad4a65ba3f4e0a8e65c8c674744f41419d37` |
| Ranked paths and summary digest, hybrid | `67323cb5541b64a80d00b250d8962276fee42b479a2061b94542fde4f02227d4` |
| Ranked paths and summary digest, planner | `6d4489771e94d1ba0d316d92ec8f91113c8cb25ec36c9063f948221601490b64` |
