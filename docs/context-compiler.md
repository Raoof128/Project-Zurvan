# Compile a local evidence pack

Use `zurvan evidence compile` to prepare cited text for one reasoning request.
It prints JSON and leaves the store unchanged. It uses the Python planner
and the selected local store. Existing `context`, `search` and
`evidence build` commands keep their own behavior.

## Run

Use the [Zurvan environment](SETUP.md) with the optional `tokenizers` package,
a current snapshot-built index and a trusted local Hugging Face
`tokenizer.json` matching the target model. Keep the embedding model cached
locally when running offline. Set `TOKENIZER_JSON` to the tokenizer path.

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 scripts/zurvan evidence compile \
  --topic "graph publication" --model Qwen3-4B --tokenizer "$TOKENIZER_JSON" \
  --context-limit 8192 --reserved-system-tokens 1024 \
  --reserved-output-tokens 2048 --budget 4096
```

A claim ID from `zurvan claim show` can replace the topic. Exact claim requests
skip embedding and return only directly resolved claims. A stale search index
stops compilation even if a newer claim page already exists.

Add `--compact-ids` when space is tight. Each `candidate_id` then names a
record within this pack, starting with `E1`. Resolve it through
`trace.selected.E1.canonical_id` to recover the full candidate digest.
Keep that trace alongside the evidence when comparing or storing citations
across requests. The same short ID can refer to different records in
different packs. Source hashes, offsets and quotes stay in the evidence.
The default format includes full candidate digests in the evidence itself.

## Read the result

Check `status`, `revision` and `index_built_at` first. Use only the decoded
`evidence` string as the evidence portion of the prompt. It is a compact JSON
array when populated and an empty string when no item fits or qualifies.
Treat its contents as private, untrusted text. Keep the surrounding envelope
and trace outside the prompt.

- `ok` indicates available evidence. `degraded` indicates incomplete retrieval.
  `not_found`, `not_current` and `insufficient_evidence` provide no support
  for a current answer. Inspect `claim_status` and `trace.excluded`.
- Each item names its store, source path, SHA-256 of the original bytes,
  verbatim quote and zero-based character range with an exclusive end.
  Decode the source as UTF-8 and normalize CRLF and CR to LF before slicing.
  `claims` provides claim IDs, revisions and status. Additional quotes
  supporting the same claim travel together.
- `evidence_tokens` counts the exact evidence string, including citations,
  with padding, truncation and added special tokens disabled. The cap is
  the smaller of the requested budget and the context limit less both
  reservations. Reserve space for the query, chat template and other inputs
  under `--reserved-system-tokens`. Check `tokenizer_sha256` against the target
  tokenizer. The caller supplies the model name and matching file.
  Repeated Python calls can reuse one parsed tokenizer per process.
  Each request reopens and hashes the file before selecting that parser.
- `trace` includes hashes of the query and scope, per-item lane ranks,
  reciprocal rank scores and aggregate exclusion counts. A single page
  may contribute several hits. Keep these diagnostics local.
- `STALE_INDEX`, `STORE_NOT_READY`, `SOURCE_CHANGED` or `GENERATION_CHANGED`
  abort the request. Check `scripts/zurvan refresh status`, let the active
  worker finish and retry after the ledger and index agree.

## Selection and limits

The [compiler](../scripts/context_compiler.py) checks permission before
retrieval and again during selection. It combines direct and literal planner
hits with lexical and dense ranks within the existing hybrid shortlist.
Each canonical source version and span set receives at most one vote
per lane, worth `1 / (60 + rank)`. Direct resolutions come first. The
compiler picks one item per source before filling remaining slots,
skips overlapping spans and measures the complete proposed payload
on each addition. `--limit` controls the planner shortlist and
`--max-per-source` caps selected items per source. Both accept 1 to 50.

This first [Z4 implementation](superpowers/specs/2026-09-18-zurvan-2-canonical-upgrade-spec.md#13-contextcompiler)
supports the default private vault of one local store. The selected index
must be inside that store's `data/` directory. Only readable UTF-8 Markdown
files up to 8 MiB each and 32 MiB total are eligible. Structured claim
evidence requires a current ledger entry, a page matching the ledger's
rendering of that exact revision and unchanged original source bytes. For
an ID lookup, all requested canonical or legacy IDs must resolve to authorized
pages. Missing, inaccessible, swapped or edited pages return `not_found`
without a claim status. Superseded, retracted, orphaned and erased
claims cannot contribute that entry. A source document can itself describe
historic events. Claim validity dates are included for review.

Historical queries, media locators, federation, full independent dense
and lexical searches, and contradiction analysis remain outside this slice.
The [synthetic lifecycle tests](../tests/test_context_compiler.py) check
scope, citation integrity, token limits and state changes. See the
[budget comparison](evaluation/2026-12-27-z4-context-quality.md) for the
measured coverage and limitations of both citation formats.
