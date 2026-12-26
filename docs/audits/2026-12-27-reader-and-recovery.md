# Reader, recovery and evidence checks

27 December 2026, Australia/Sydney

## Input and method

All reader trials used private stores built from generated Markdown. No
production application, vector, query or service was a test fixture.
This Mac has an Apple M2 with eight cores and 8 GiB RAM. The checkout
started at `5e2ef9a` with local changes. Python 3.12.2 built the database
with SQLite 3.50.2. The reader spoke stdio protocol `2025-11-25` with
two Rayon workers and one Tokio worker per process.

The new full build took 276.24 s including capture, deep checks and
cache preparation. It produced 496,351 rows on 16,776 pages, in a
1,569,869,824-byte database with a 798,132,536-byte prepared vector
cache. This tests a 384-dimensional deterministic mock space. It says
nothing about MiniLM inference time or semantic relevance. The input
was revision 1, manifest
`1db5cb5e5a071df80a0a123a2554a8de8fd80b222eafdab5dc0cabd401d552e8`.

Each warm trial excluded six warmups. Six query families covered rare
terms, zones, disjunctions of varying breadth and absent terms. Process
order rotated across all permutations. Replacement trials alternated
which group read a newly cloned database first. Each APFS clone had
identical contents and its own prepared cache identity. Both groups read
the same generation. Storage was warm, and the second group could benefit
from the first. No forced eviction. Separate managed edits checked actual
revision changes. Clones do not measure write latency.

Each sample is the slowest reader in a group. All times below are
milliseconds. Percentiles use nearest rank, with no p95 below 20 samples.
The stopping rule for replacements was two first calls above one second
in a group. At that point the planned 20-round p95 could no longer pass.
Each comparison checked the complete response digest and revision.
These results exclude the desktop client, cold storage and power
failure. A real power cycle was outside the experiment.

## Which scan to keep

The [reader](../../rust/zurvan-mcp/src/vectors.rs) normally scores
warm vectors from the mapping. On macOS, two mapped blocks taking at
least 4 ms each trigger 192 KiB positional reads for the rest of the
request. Every read uses the original leased file. A short read falls
back to the mapping. No query data or scores are retained. This
heuristic measures elapsed time, so scheduling delays can also trigger it.

| Warm trial | Reader SHA-256 prefix | Requests | Median | p95 | Worst |
|---|---|---:|---:|---:|---:|
| Initial | Installed `33e938ba` | 60 | 37.82 | 186.05 | 230.33 |
| Initial | Prior standby `9761c290` | 60 | 36.48 | 56.31 | 116.54 |
| Initial | Adaptive, 16 rows `62da2094` | 60 | 47.53 | 68.30 | 103.20 |
| Isolate changes | Prior standby | 120 | 35.17 | 55.77 | 92.78 |
| Isolate changes | Adaptive, 4 rows `af70e037` | 120 | 34.70 | 52.66 | 89.23 |
| Isolate changes | Adaptive, 16 rows | 120 | 44.09 | 62.58 | 91.23 |
| Initial read size | Installed | 60 | 36.86 | 184.42 | 225.65 |
| Initial read size | Adaptive, 4 rows | 60 | 35.80 | 55.24 | 81.97 |
| Initial read size | One read per initial block `1b5f022c` | 60 | 36.60 | 55.84 | 83.69 |

The three trials sustained 17.08, 24.49 and 18.60 calls per second
across their respective arms, including harness overhead. Host load
varied. Compare arms within a trial. The last trial changed only the
initial read size relative to the four-row adaptive build.

A separate 8,191-row arithmetic probe found identical score bits across
105 comparisons of every row for the 16-row experiment. It included
zeros, ties, mixed magnitudes and a 15-row tail. The large warm run
favoured four rows. The 16-row change was dropped.

## Replacing a prepared index

The smaller read buffer missed the four-reader limit in two independent
trials. The 16-row variant stopped at round 14 with a maximum first call
of 1,078 ms. The adaptive four-row variant stopped at round 12 with a
maximum of 1,273 ms. In its two slow rounds, exact scoring took 851 and
1,057 ms on the slowest reader. Both followed a clone that the other
group had yet to visit.

The next comparison changed the initial read to one 1.5 MiB block per
active worker. It had to complete the one- and four-reader series at
p95 under 1,000 ms. The adaptive 192 KiB fallback stayed in both arms.
The previous variant also ran faster in this series. The observed
difference between arms is smaller than the variation between trials.

| Readers per arm | Initial read | Rounds | First median | First p95 | First worst | Second p95 | Third p95 |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | 192 KiB | 20 | 409.20 | 532.98 | 566.26 | 91.57 | 77.92 |
| 1 | 1.5 MiB | 20 | 293.44 | 519.53 | 540.16 | 88.37 | 65.44 |
| 4 | 192 KiB | 20 | 838.71 | 947.63 | 1,073.66 | 239.26 | 213.20 |
| 4 | 1.5 MiB | 20 | 750.50 | 847.29 | 875.39 | 225.15 | 230.40 |
| 16 | 192 KiB | 2 | 3,563.30 | — | 3,702.88 | — | — |
| 16 | 1.5 MiB | 2 | 3,344.13 | — | 3,578.29 | — | — |

The groups sustained 4.99, 9.94 and 8.23 calls per second respectively
across both arms, including replacement and harness time. At 16 readers
the one-second limit failed in both rounds. A 16-reader group still
scans more than 11 GiB of vector data per query. No scores are shared
between processes. Keep the one-read variant for further qualification
and leave the installed server in place. A deployment decision also
needs independent workloads, cold storage, application timings and
resource accounting under sustained contention.

## Actual changes between calls

The [managed-edit check](../../scripts/bench_refresh_readers.py) ran a
separate fresh store for each group. Each test used 16 pages, 256 mock
rows, 20 successive commits and a refresh through both publications.
Response digests and revision stamps matched on all 2,520 measured calls
comparing `33e938ba` and `1b5f022c`. The preceding four-row adaptive
build passed a separate 2,520 calls. The table compares the installed
executable with the one-read variant. Times from write through publication
include the managed write and refresh invocation, with no watcher delay.

| Readers per arm | Initial manifest prefix | Write to both p50 / p95 | Installed p95 for calls 1 / 2 / 3 | Candidate p95 for calls 1 / 2 / 3 |
|---:|---|---:|---:|---:|
| 1 | `8d6d4d9cf46f` | 210.66 / 224.76 | 2.25 / 0.63 / 0.63 | 1.80 / 0.58 / 0.57 |
| 4 | `4560145ec1bc` | 268.14 / 276.58 | 3.51 / 1.18 / 1.29 | 2.71 / 1.01 / 0.92 |
| 16 | `0b75e87abd73` | 274.05 / 319.80 | 10.04 / 3.73 / 3.84 | 8.95 / 3.30 / 3.23 |

At 256 rows the macOS positional scan is inactive. This checks
invalidation and correct reads across managed changes. It cannot
establish large-index performance.

## Recovery and query handling

The [publisher tests](../../tests/test_sqlite_publish.py) cover uncertain
PID ownership, repeated suffixes, hard links, dangling sidecars, late
replacement, permissions and device flush errors. The publisher refuses
a different candidate at handover. File metadata checks assume the
normal private directory and cooperating writers. They cannot exclude
a malicious owner. After a successful rename followed by a failed
directory sync, the [refresh worker](../../scripts/auto_refresh.py)
checks both indexes and repeats the directory sync on an otherwise
unchanged run. See the [process-exit tests](../../tests/test_package_d_recovery.py)
and [worker tests](../../tests/test_auto_refresh.py).

Two pinned planner versions (`4546470` and `f047758`) answered 160
ordinary synthetic requests each. Both then stopped on an oversized
decision key in a separate edge set. The Python fix handles
`ENAMETOOLONG` as a missing decision and preserves other I/O errors.
All six edge requests then completed and the corrected adapter retained
all 160 ordinary responses. See the [regressions](../../tests/test_query_planner.py).

The earlier protected attempt produced only `CANDIDATE_FAILED`. Both
versions shared this defect, including a version that previously ran to
completion. There is no evidence identifying it as the cause of the
protected failure. Seek the operator's sanitized failure stage before
any new declaration. No further attempt was spent. Retain default
ranking. The [fresh evidence comparison](../evaluation/2026-12-27-z4-fresh-evidence.md)
supports compact citations as an option for tight budgets. It found no
coverage advantage from reordering candidates.

## Bulk changes and recovery

A separate store started with 10,010 one-chunk pages, each linked to a
hub. Each operation used a single eager ledger transaction. The actual
[refresh worker](../../scripts/auto_refresh.py) ran search and graph
serially in the harness. Production can overlap them. The mock vectors
had 384 dimensions. One exploratory observation per case on a busy
host, in seconds. The timer started at the first file change. Search
visibility includes a fresh read-only FTS query after publication.
The last column starts after the managed operation returned.

| Change | Reused / computed | Write to search | Write to both | Commit to both |
|---|---:|---:|---:|---:|
| One edit | 10,009 / 1 | 3.64 | 5.94 | 5.86 |
| 100 edits | 9,910 / 100 | 3.81 | 6.37 | 6.27 |
| 10,000 edits | 10 / 10,000 | 9.21 | 12.02 | 10.12 |
| Rename | 10,010 / 0 | 4.45 | 8.26 | 8.14 |
| Delete | 10,009 / 0 | 4.83 | 8.96 | 8.84 |
| Edit, add, rename and delete | 10,007 / 2 | 5.29 | 9.93 | 9.81 |

The unchanged run took 3.76 s and replaced neither database. All
revisions, manifests and graph edges agreed. Checks covered 20,117
present and 10,104 absent FTS markers, vector bytes, row mapping, file
modes, sidecars and database health. The final 10,009-page store matched
fresh full builds on normalized search and graph digests. The final
manifest at revision 8 was
`744245cf351dec3598bad454e48af71463bd0addd60c4ff67c9cd601089835d0`.
The [search inventory](../../scripts/incremental_search.py) took
2.31 of 2.66 s in the single-edit search build. These measurements
include neither a real embedding model nor a watcher queue.

## Document export

Both advertised binary formats now use the report audit, a scan of the
visible text and local rendering. The [CLI tests](../../tests/test_publication_documents.py)
reopen PDF and DOCX, compare the source details and references, and
exercise unsafe text, unavailable backends, links and failed replacements.
Unsupported PDF text fails before the old document is replaced. Word
files retain editable headings and paragraphs. Bundle membership remains
unchanged. See [formats and requirements](../publication/export-formats.md).

## Source scan follow-up

The strict Markdown walk now checks each input type with one `lstat`.
On absolute roots it strips a directory prefix and keeps traversal order.
The inventory rechecks the opened file, refuses to follow a final link
and reads through EOF. A late pipe cannot block it. The [regression tests](../../tests/test_incremental_search.py)
also check relative paths, a multi-block file and the exact forward
compatibility rule.

Five alternating warm pairs on the final mixed store above reduced the
median inventory from 1,844.06 to 1,017.47 ms (44.8%). All five were
faster. All twelve invocations, including both warmups, returned the
same 1,131,020 ordered bytes of paths and fingerprints, SHA-256
`9270a2cf8f0270e5a5c9ad63dad15154485de7e85ec125637f69b82b7ee20fcd`.
The earlier bulk timings predate this change. The improvement applies
only to the inventory stage.

## Launching a fresh process

On the final scale clone, 20 alternating fresh launches per executable
used warm storage while other QA ran. Every launch made three broad
hybrid queries. All 120 responses matched. Milliseconds from process
creation include the protocol handshake.

| Time from launch | Installed median / p95 / worst | One-read median / p95 / worst |
|---|---:|---:|
| Initialization | 13.64 / 22.34 / 1,142.63 | 14.38 / 22.64 / 84.87 |
| First result | 555.78 / 763.25 / 5,273.70 | 606.60 / 1,109.61 / 1,629.60 |
| Three results | 1,181.53 / 1,577.83 / 8,877.45 | 854.59 / 1,491.99 / 2,031.66 |

The first result was slower at median and p95. The next two brought
the median for all three down 28%. The worst installed launch included
a 1.14 s handshake. No individual launch was excluded.

## Reproducing the checks

Use disposable checkouts and a synthetic corpus. Set `BASELINE` and
`CANDIDATE` to trusted executable paths. The [testing guide](../TESTING.md)
describes local model and server setup. The small managed-edit check
generates a private workspace. It does not reproduce the large APFS
replacement trial.

```bash
for n in 1 4 16
do
  python -m scripts.bench_refresh_readers --mock --pages 16 --chunks 256 \
    --rounds 20 --readers "$n" --baseline "$BASELINE" --candidate "$CANDIDATE"
done
python -m pytest -q tests/test_sqlite_publish.py tests/test_auto_refresh.py \
  tests/test_incremental_search.py tests/test_package_d_recovery.py \
  tests/test_publication_documents.py
```
