# Concurrent search on macOS

27 December 2026, Australia/Sydney

## What changed

The [keyword warmup](../../rust/zurvan-mcp/src/keyword.rs) takes a
nonblocking lock on the store directory. A second process can skip
speculative work while the first builds the same cache. The regular query
path still walks the current files and checks permissions. An earlier
burst produced 16 temporary copies of a 216 MiB keyword cache.

The [freshness check](../../rust/zurvan-mcp/src/status/bulk.rs) reads
directory entries and modification times together. It compares local
timestamps with the same precision and retains the five-second limit for
reusing a verdict on the same generation. A link, incomplete record or
unsupported filesystem sends the entire check through the regular walk.
This keeps per-reader stamps independent. The following two options
require explicit selection.

* [Join concurrent scans](../../rust/zurvan-mcp/src/search/scan.rs).
  Each process opens its own store, pins its files and embeds its query.
  An in-progress request can supply the initial selection only for the
  same generation, vector file, query, embedding and limit. Each reader
  hydrates, checks current claims, refills and stamps its own response.
  Short reads, invalid scores, a busy endpoint or a wait over two seconds
  send the caller through normal local scoring. A delayed peer can incur
  the wait before the local work.
* [Prepare common terms](../../rust/zurvan-mcp/src/search/postings/prepared.rs).
  Select at most eight common ASCII terms from the index vocabulary.
  Store the exact SQLite score bits as a palette and row codes.
  The reader checks the generation, executable, file bounds, permissions
  and digest. It re-scores overlaps in SQLite. Unsupported expressions
  and unusable files retain the regular scoring path. Preparation adds
  work, so it remains outside the automatic refresh path.

## Input and controls

An eight-core Apple M2 with 8 GiB RAM ran stdio protocol `2025-11-25`,
two Rayon workers and one Tokio worker per server. All test stores were
generated privately. The scale store contained 16,776 pages, 496,351
rows and 384-dimensional deterministic mock vectors at revision 1.
Its manifest was
`8b1956933a35e8ee411d56dca3adea8aa356559cfb610664811f8e6203c46e95`.
The database used 1,569,869,824 bytes, the vector cache 798,132,536.
These measurements exclude model inference and cannot establish semantic
quality.

For each round we replaced the database with an APFS clone containing
the same bytes on a new inode. Its prepared vector file carried the new
generation key. The postings option also ran the candidate's
`build-cache` command before search on each clone. The table gives
search time separately from preparation. Each reader made three hybrid
calls with limit ten. A barrier synchronized each call. The common query
was `orchard parcel43`. In the distinct group each reader used a different
parcel number. Each complete response digest had to match the previous
reader on that query, including the revision stamp.

The sample is the slowest response per burst. We excluded the initial
generation from the replacement distribution. Each group targeted 20
rounds with a nearest-rank first-call p95 under 1,000 ms. We stopped
after two first calls over one second, one over five seconds or an elapsed
150 seconds. There is no p95 for stopped groups. Controls and candidates
ran successively. System load, storage residency and competing processes
can change the times. Use the [previous study](2026-12-27-reader-and-recovery.md)
for the earlier input and release limits.

## Replacement results in milliseconds

Previous SHA-256 `1b5f022ca777b924913912c3504aebb75c41af68bcf08137b433e10c5b6bdd0b`.

Candidate SHA-256 `61a86e282ea9543ecb7ba14bb370a74d74c8b8d1acd4cd22080ef66b9b6aa3cd`.

| Reader | Clients | Queries | Rounds | First median | First p95 | First worst | Second p95 | Third p95 |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| Previous | 16 | Same | 2 | 1,435.16 | — | 1,492.34 | — | — |
| Previous | 16 | Distinct | 2 | 1,513.97 | — | 1,558.32 | — | — |
| Candidate | 1 | Same | 20 | 471.07 | 500.23 | 513.34 | 77.76 | 57.48 |
| Candidate | 4 | Same | 20 | 473.34 | 517.67 | 584.33 | 233.80 | 240.16 |
| Candidate | 16 | Same | 20 | 520.50 | 549.77 | 620.72 | 243.20 | 243.34 |
| Candidate | 16 | Distinct | 2 | 2,387.07 | — | 2,464.13 | — | — |
| Candidate, prepared | 16 | Distinct | 5 | 959.18 | — | 1,062.35 | — | — |

With 16 simultaneous readers the first-call p95 was 550 ms for identical requests. Distinct requests missed the one-second target with two Rayon workers per client. The candidate requested scan sharing in each group. There
were 61 actual semantic scans across 976 calls in the matching 16-client
run, including warmup. Each distinct request did its own scoring.
The optional eight-term file occupied 7,942,368 bytes. Preparation took
a median of 2,527.67 ms over 5 replacements, excluding the initial
generation. This extra work can outweigh the savings on a single read.

### Scheduling distinct requests

After the other test processes exited, one Rayon worker per client
with prepared terms reduced contention in some rounds. The first eight
round maxima ranged from 818 to 999 ms. The next two took 1,072 and
1,209 ms. The series stopped with a 922 ms median and no p95. Median
preparation took 2,146 ms. A smaller worker count alone does not
meet the target on this input.

A separate scheduling test kept 16 processes and started all requests
at the same barrier. The timer included the client queue. The first
configuration admitted four calls at a time with two Rayon workers each.
The second admitted eight calls with one worker each. Both used the
optional prepared terms. Neither changes the server's scheduling policy.

| Active calls | Rounds | First median | First p95 | First worst | Preparation median |
|---:|---:|---:|---:|---:|---:|
| 4 | 7 | 975.79 | — | 1,068.88 | 2,159.45 |
| 8 | 2 | 1,182.01 | — | 1,364.95 | 2,526.87 |

Both groups stopped early. Avoid a client concurrency limit for this
workload. Prepared terms reduced the observed distinct-query times
in the two-worker test, but unprepared distinct calls were slower than
the control. Each independent query still reads a full vector matrix.
Across sixteen clients that is over 11 GiB of vector input per burst.
The one-second target for arbitrary concurrent requests remains open
on this machine. Replacing exact scoring would need an independent
quality decision and measurements.


## Earlier trials and tradeoffs

The first prototype ran 29 semantic scans for 13 bursts. The next
[transport](../../rust/zurvan-mcp/src/search/scan.rs) uses bounded
nonblocking I/O and accepts fragmented tags. All four follow-up bursts
and the initial and repeat calls together ran 13 scans. The slowest
first response in those four rounds was 885 ms. Two distinct rounds
without prepared terms both exceeded one second. Two with the first
preparation prototype also exceeded it.

On build `3208f28a`, batching timestamps brought the 16-client matching
first p95 to 718.41 ms. One round took 1,839.99 ms. The leader spent
1,528 ms in FTS while its semantic scan took 946 ms. The distinct
prepared p95 was 1,032.80 ms. The next four- and one-client trials
stopped at rounds 16 and 2. Swap usage reached 9.75 GB. Across 60
warm pairs, previous and candidate p95 were 291.36 and 273.74 ms.
Other processes and load varied between these series. We did not
rerun the same build for a passing sample.

The final variant overlaps a generation's ordinary freshness walk
with scoring. With joining enabled on stores of at least 8,192 embeddings,
it also defers the secondary keyword cache until needed. That can add
latency to the first keyword-only request. The launch series used
hybrid requests only. Every matched pair compared complete responses.
The following table uses milliseconds. There were 60 warm pairs over
six query families after six unmeasured warmups, then 20 alternating
launch pairs. A matching prepared file was present for the candidate.
The previous reader does not support it. Preparation time is excluded
from both the warm and launch tables.

| Reader | Warm median | Warm p95 | Launch to first median | Launch to first p95 | Launch through three p95 |
|---|---:|---:|---:|---:|---:|
| Previous | 40.52 | 68.10 | 306.29 | 321.75 | 484.16 |
| Candidate | 39.97 | 58.52 | 105.18 | 112.05 | 269.09 |

{(p/'launch-detail').read_text().strip()}

## Managed edits and recovery

The [paired harness](../../scripts/bench_refresh_readers.py) requested
joining only on the candidate. Each group had its own 16-page generated
store with 256 mock rows. Each of 20 edits had to advance the ledger
and reach both indexes before three calls per reader on both builds.
All 2,520 measured responses matched. Times are milliseconds.

| Readers per build | Initial manifest prefix | Write through publication p95 | Previous first p95 | Candidate first p95 |
|---:|---|---:|---:|---:|
| 1 | `6607ff6af575` | 317.32 | 1.96 | 2.37 |
| 4 | `0c131bf3a915` | 276.38 | 2.54 | 3.71 |
| 16 | `23b645760264` | 330.05 | 7.30 | 8.10 |

Four readers per build also followed two edits to four generated pages
with 16 local MiniLM embeddings, starting at manifest
`1d058b6dad5118a7f6aa26def062d845121346e986506dfd7bcc8283a0cbc317`.
All 48 measured replies matched. These checks ran alongside the full
test suite. The two one-shot writes through
publication took 78.05 and 51.97 seconds, including worker
startup. A separate earlier check on build `3208f28a` at initial manifest
`47abb6256bc8bdb6f40d9511d477dfc87eff555360b8f26d03057111391732f2`
took 21.75 and 18.36 seconds before the full test suite started.
Two observations cannot establish p95 or isolate the effect of load.

In the separate failure probe, we stopped a disposable leader while its
socket was open, sent the same query from a second process and terminated
only the stopped child. The follower completed its local scan in
151.19 ms. The next request reclaimed the stale endpoint. Both responses
matched the control digest. The empty private lock remained. This
exercises process interruption. It does not cover physical power failure.

## Resolver checks

The [direct resolver](../../scripts/direct_resolver.py) first reads 4 KiB.
A complete closing delimiter lets it skip the remaining body. Long and
unusual headers retain the 64 KiB limit. On 32 generated large pages with
short headers, five alternating pairs reduced the median from 6.567 to
2.004 ms. The initial Python reads delivered 131,072 bytes instead of
2,097,152. This measures parser input, not physical disk traffic.
All 103 synthetic header cases and the missing, symlink and FIFO cases
matched. See the [resolver tests](../../tests/test_direct_resolver.py).

A disposable copy of the previous adapter at `f047758` passed 160 ordinary
synthetic requests and failed on the third edge request, an oversized
decision key. The corrected and optimized development copies completed
all 166 requests, clean EOF and zero exit with identical response digests.
The 160 ordinary responses also matched the older adapter. Both older
planner versions shared the edge defect, including one that previously
completed a protected run. The protected failure remains unclassified.
The [public response](../../scripts/eval_seal/output.py) exposes no
failure stage. The next useful evidence is an operator's sanitized stage,
step, elapsed seconds, exit code and exception class. No protected test
was repeated. Keep the current default scorer.

## Verification

The isolated Python suite finished with 4,632 passed, 10 skipped,
six warnings and zero failures. Five skips concerned an experimental
bounded FTS policy or a live index. Five involved configuration, VM or
operator-dependent checks. All 182 Rust tests, including opt-in cases,
passed. Clippy passed with warnings treated as errors. Both
`2025-11-25` and `2026-07-28` protocol comparisons produced 174 passes,
two expected differences and zero failures. All 256 planned-search checks
passed across both servers, protocols and providers. The active server
and public repository were not updated by these tests.
