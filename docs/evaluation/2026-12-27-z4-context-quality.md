# Z4 evidence coverage under two token budgets

27 December 2026, Australia/Sydney

**Compact citation IDs improved evidence coverage under tight budgets.**
The original compiler returned all required evidence for 15 of 24 questions
and failed the declared gate. With compact IDs it reached 23 of 24, matching
the planner-order baseline and passing the development check. With more
room, both formats covered 24 of 24. Keep compilation and compact IDs opt-in.

## What counted as a hit

The [study definition](../../tests/fixtures/context_quality_v1.json) fixed
the corpus, questions, target paths, verbatim text anchors, budgets and
decision rules before retrieval. The synthetic harbour collection contained
50 pages and 53 chunks. Twenty-seven pages supplied the 28 target spans.
The other 23 were distractors, including near-duplicate filenames, similar
commands, older records and plausible answers for other locations.

Each question ran once per budget level. Each target required both the
specified path and the exact case-sensitive anchor in a quote from that path.
A question passed only when every target was present. Expected answers were
available to the scorer only. The same author wrote the examples and labels.
This development exercise used no sealed items.

The [comparison](../../scripts/eval_context_compiler.py) used the same
snapshot, Python planner, ten-result limit, normalized citations, two-item
source cap and tokenizer on both sides. The baseline tried whole items in
planner order. The [compiler](../../scripts/context_compiler.py) combined
lane ranks, preferred distinct sources and restricted explicit identifiers to
their direct results. The comparison measures these choices together.

The smaller budgets were 256 tokens for single-source questions and 448 for
two-source questions. The larger budgets were 640 and 800 respectively.
The 1,536-token context reserved 384 for system input and 256 for output.
The required minimum at each budget level was 90% complete questions, with
no decrease overall or in any family compared with planner order. All
citation, scope, budget and lifecycle checks also had to pass.

## First comparison with full digests

Each family contains four questions. Entries count complete answers.

| Family | Smaller, planner | Smaller, compiler | Larger, planner | Larger, compiler |
|---|---:|---:|---:|---:|
| Semantic | 3 | 1 | 4 | 4 |
| Quoted and multilingual | 4 | 4 | 4 | 4 |
| File path | 4 | 4 | 4 | 4 |
| Code and error | 1 | 2 | 4 | 4 |
| Hash prefix and decision key | 4 | 4 | 4 | 4 |
| Two sources | 0 | 0 | 4 | 4 |
| **Complete questions** | **16/24** | **15/24** | **24/24** | **24/24** |
| **Individual targets** | **20/28** | **19/28** | **28/28** | **28/28** |

All differences occurred with smaller budgets.

- Both missed `semantic-1`, `technical-1` and `technical-3`. Both included
  only one of the two required targets in each of `multi-1` through `multi-4`.
- The compiler lost `semantic-2` and `semantic-3`, about the ferry delivery
  time and paper chart storage. It gained `technical-2`, about the archive
  column written by a particular command.
- A separate check against the authored bytes verified all 112 compiler
  spans and 116 baseline spans across the 48 paired cases. Every file hash,
  normalized character range and quote matched. Independent tokenization of
  the serialized evidence agreed with the compiler and both arms stayed
  within budget.

All 12 additional controls passed. They covered a two-quote claim, a
16-token cap, a missing ID, an unregistered structured page, a claim from a
different project, a mixed set of IDs, an empty privacy scope, a changed
source, an index awaiting refresh, supersession, the replacement claim and
its retraction. These checks verified another three compiler spans. The
initial claim used 256 tokens and its replacement used 235. The old and
retracted IDs each returned `not_current` with empty evidence.

Only four questions represented each family. The repeated budgets share the
same 24 questions. A complete evidence pack can still contain irrelevant
material. These results establish neither general answer quality nor a
production promotion. Future work should compare selection under tight
budgets on fresh questions before making any change the default.

## Second development comparison with compact IDs

The first run prompted a test of the cost of putting a second 64-character
digest in every record. Before the second measurement we chose one change to
the evidence format. Both arms assigned `E1`, `E2` and subsequent
references in admission order. Both retained full source hashes, exact
character ranges, quotations and project names. The compiler continued
deduplicating by canonical identity. The trace mapped each accepted short
reference to the full digest. The scorer independently reconstructed those
digests and checked every mapping.

This iteration reused the original labels after seeing the first result.
It checks the effect of a format choice on the same examples. It cannot
establish improvement on unseen questions. The thresholds, queries,
budgets, comparator ordering and candidate ranking rules stayed fixed.
The second build also reused a parsed tokenizer within the process.

| Compact IDs | Smaller, planner | Smaller, compiler | Larger, planner | Larger, compiler |
|---|---:|---:|---:|---:|
| Semantic | 3 | 3 | 4 | 4 |
| Quoted and multilingual | 4 | 4 | 4 | 4 |
| File path | 4 | 4 | 4 | 4 |
| Code and error | 4 | 4 | 4 | 4 |
| Hash prefix and decision key | 4 | 4 | 4 | 4 |
| Two sources | 4 | 4 | 4 | 4 |
| **Complete questions** | **23/24** | **23/24** | **24/24** | **24/24** |
| **Individual targets** | **27/28** | **27/28** | **28/28** | **28/28** |

Only `semantic-1`, about the instrument measuring precipitation at the
eastern pier, missed in both arms at the smaller budget. Both arms now
included both required targets for each two-source question. Equal coverage
also means this comparison shows no additional coverage gain from changing
the ordering once both arms use compact IDs.

The scorer verified all 186 ordinary compiler spans and all 198 baseline
spans. Every mapping and token count passed. All 12 controls passed,
including three more verified compiler spans. The two-quote claim used 204
tokens and its replacement used 182. Claim identifiers are freshly generated
on each run, so small token-count differences can occur on replay.

## Reproduce the comparison

Use a disposable checkout with the [local dependencies](../SETUP.md),
cached `sentence-transformers/all-MiniLM-L6-v2` weights and the local
`mlx-community/Qwen3-4B-4bit` tokenizer from snapshot
`4dcb3d101c2a062e5c1d4bb173588c54ea6c4d25`. Set `TOKENIZER_JSON` to
that snapshot's `tokenizer.json`. The script builds and removes a fresh
temporary store. It takes no store or question file argument.

```bash
python -m pytest -q tests/test_eval_context_compiler.py tests/test_context_compiler.py
USE_TF=0 USE_FLAX=0 python -m scripts.eval_context_compiler --tokenizer "$TOKENIZER_JSON"
USE_TF=0 USE_FLAX=0 python -m scripts.eval_context_compiler --tokenizer "$TOKENIZER_JSON" --compact-ids
```

The JSON report includes all 48 pairs, each miss, the control outcomes and
the generation stamps. Exit 1 means a measured miss, 2 means an invalid
run and 0 means all criteria passed. The full-ID run exited 1 and the
compact-ID run exited 0. An earlier attempt ended without a score. The
unregistered fixture lacked an `authority: structured` field and triggered
`MIGRATION_REQUIRED`.
The corrected setup labels that page as structured while keeping it outside
the ledger. That correction left the question set, expectations, criteria
and compiler unchanged. The [scorer tests](../../tests/test_eval_context_compiler.py)
also exercise the entire control sequence with a lightweight tokenizer.

| Measured input | Identity |
|---|---|
| Fixture SHA-256 | `ddad0acdc877fad47b2f4936eb8a0dd7c394ec117302e80c304761110b3df7b5` |
| Compiler SHA-256 during the original comparison | `cee33a458810ad6daa6cd13dfdf375f8f8e067de7719b39b0b32ee136c9acdd0` |
| Compiler SHA-256 during the second comparison | `aae2bc914afa7864047a087b04e508676be6caeba9c230f4f714c438f9b6ebac` |
| Tokenizer SHA-256 | `aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4` |
| First synthetic ledger revision 1 manifest | `1c0ce4654cdfe1820d7754669c07e23176ac6e81a22c5ff0e5b4d59bf3227198` |
| Second synthetic ledger revision 1 manifest | `3d7d36adafabeb4ce67d36e4d0e567f23549d1103bb10fe1021f3355af0145f5` |
| First search index SHA-256 | `0ce4d9b1228b616f51fab7f52c2b760c548eff2ccf67287b9104626f61f5adf3` |
| Second search index SHA-256 | `6df31c26ed0dbc51db20fb77b5faad4a65ba3f4e0a8e65c8c674744f41419d37` |
| Embeddings | SentenceTransformers 5.2.0, all-MiniLM-L6-v2, 384 dimensions, mean pooling, normalized |
| Runtime | Python 3.12.2, PyTorch 2.8.0, tokenizers 0.20.3, sqlite-vec 0.1.6 |

The [hybrid evaluation](../../scripts/eval_search.py) returned identical
ranked paths before and after each comparison and across both index builds.
Top-1 was 0.625, top-3 was 1.0 and MRR was 0.80556. The result digest was
`67323cb5541b64a80d00b250d8962276fee42b479a2061b94542fde4f02227d4`.
These metrics count the first matching path. The stricter tables above
require every target and its cited text. Build timestamps and generated
claim identifiers can change on replay.

## Separate tokenizer timing

The original comparison used a fresh parser for each request. The subsequent
cache keeps one initialized parser per process and reopens and hashes the
tokenizer file for each request. It changes no ranking or budget rule.

On this host, a separate single-thread check alternated fresh parsing with
reuse, after one warm-up per implementation. The timed interval ran from
opening the tokenizer through counting the same short JSON string. The
check compared digest and token count for each pair.

| Vocabulary | Pairs matched | Median with fresh parse | Median with reuse |
|---|---:|---:|---:|
| Synthetic WordLevel, 16,384 entries, 404,048 bytes | 24/24 | 28.86 ms | 1.17 ms |
| Qwen3-4B, 11,422,654 bytes | 5/5 | 1,011.01 ms | 12.30 ms |

These small observations reflect host contention and warm file access.
They exclude retrieval, model startup and first parse in a new process.
The cache helps repeated calls in one process. Each new CLI process still
loads its own tokenizer.
