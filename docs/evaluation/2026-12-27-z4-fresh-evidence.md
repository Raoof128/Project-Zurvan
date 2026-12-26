# Z4 evidence coverage on fresh textile workshop questions

27 December 2026, Australia/Sydney

**With compact references, both the planner and the compiler supplied all
42 evidence targets across 36 new questions at the smaller budgets.**
With full candidate digests each supplied 41 of 42 and completed 35 of 36
questions. At the larger budgets every method supplied every target.
Changing the order of candidates produced no gain in complete questions on
this collection. Keep both the compiler and compact references opt-in.

## What changed the result

The only missed question, `multi-5`, asked for the locker numbers of the
pattern cutter and cloth press. The two pages gave locker 42 and locker 71.
A third page described the keys for both tools. Under the 448-token cap,
both full-ID runs fit two citations in 313 tokens and included one required
answer. Both compact runs fit four citations in 405 tokens and included
both answers. All four runs covered both answers at 800 tokens.

| Budget | Citation format | Complete in planner order | Complete in compiler order | Targets in each | Verified spans, planner / compiler |
|---|---|---:|---:|---:|---:|
| Smaller | Full digest | 35/36 | 35/36 | 41/42 | 42 / 42 |
| Smaller | Compact | 36/36 | 36/36 | 42/42 | 83 / 80 |
| Larger | Full digest | 36/36 | 36/36 | 42/42 | 138 / 130 |
| Larger | Compact | 36/36 | 36/36 | 42/42 | 211 / 197 |

Every arm completed six of six semantic, quoted or multilingual, file-path,
code or error, and hash or decision-key questions. The two-source family
scored five of six with full IDs at the smaller budget and six of six
elsewhere. No family lost coverage. Compact IDs let both arms admit
additional citations beyond the labelled targets. In the smaller compiler packs,
8,602 tokens carried 80 spans with compact IDs and 6,918 tokens carried 42
spans with full IDs. More complete evidence does not guarantee a better
answer or less total token use.

## Protocol and integrity checks

The [fixture](../../tests/fixtures/context_quality_textiles.json) fixed the
questions, source text, labels, comparison and gates before retrieval. It
contained 42 target pages and 36 distractors, one indexed chunk per page.
No question, page path or page body overlapped the
[harbour pilot](2026-12-27-z4-context-quality.md). The first disjointness
test found two reused filenames. Before any scoring, we renamed
`docs/preview.md` and `wiki/winter.md` to `docs/stripes.md` and
`wiki/snowflake.md`, updated the one affected target path and pinned the
revised fixture. No question, page text or threshold changed.

The [fresh runner](../../scripts/eval_context_fresh.py) used the
[existing scorer](../../scripts/eval_context_compiler.py) and a single
generated index for both formats. The baseline took whole citations in
planner order. The [compiler](../../scripts/context_compiler.py) combined
lane ranks and preferred distinct sources. Both arms considered up to ten
results, with at most two items per source. Both used the Qwen3-4B tokenizer
and a 1,536-token context with 384 tokens reserved for system input and 256
for output. The single-source caps were 256 and 640 tokens. The two-source
caps were 448 and 800.

A hit required a case-sensitive anchor in a quote from its specified
source. Every target had to be present for the question to pass. At each
budget the compact compiler had to complete at least 90% of questions
(33/36), match or exceed compact planner coverage overall and in each
family, and match or exceed full-ID compiler coverage overall. This gate
passed at both budgets on the first scored run.

The scorer verified 923 ordinary spans against the original bytes and
normalized offsets. It reconstructed citation identities, checked short
references against the trace and independently tokenized each evidence
string. All checks passed. Twelve additional compact-ID controls used a
fresh loom gauge source and the existing lifecycle sequence. These verified
three more spans, an insufficient budget, unknown and unregistered IDs,
project and privacy exclusions, a changed source, a stale index,
supersession, the replacement and its retraction. Neither the superseded
nor retracted claim supplied current evidence.

All four hybrid ranking checks agreed before and after each format.
Top-1 was 30/36, top-3 was 34/36 and mean reciprocal rank was 0.88981.
These metrics use the first matching path. A pack can contain multiple
sources. The 36 questions repeat across formats and budgets and share one
fictional domain. The author wrote both the questions and labels.
This is a synthetic qualification with a one-question gain. It establishes
neither a production advantage nor performance on a sealed evaluation.

## Replay after a planner update

The first measurement ran from a frozen copy while work continued on the
main checkout. A follow-up used the updated lookup for overlong decision
names and revised SQLite publication checks. It used the same runner,
fixture and settings in a second disposable store. Every one of the 144
scored rows matched, including coverage, routes and token counts. All
12 control verdicts and the ranking digest also matched. The initial
two-quote control used 219 tokens in the first run and 227 on replay
with a newly generated claim ID. The replay adds no independent questions.

## Reproduction

Use the [local setup](../SETUP.md) with cached MiniLM weights and point
`TOKENIZER_JSON` to the local `mlx-community/Qwen3-4B-4bit` tokenizer from
snapshot `4dcb3d101c2a062e5c1d4bb173588c54ea6c4d25`. Run in an isolated
checkout. The runner builds and removes its own temporary store. It emits
all observations in JSON. Exit codes are 0 for a pass, 1 for a measured
miss and 2 for an invalid run.

```bash
python -m pytest -q tests/test_eval_context_fresh.py
python -m scripts.eval_context_fresh --tokenizer "$TOKENIZER_JSON"
```

The study used Python 3.12.2 and locally cached
`sentence-transformers/all-MiniLM-L6-v2` with 384 dimensions, mean pooling
and normalization. File timestamps and generated claim IDs vary on replay.

| Measured input or result | SHA-256 |
|---|---|
| Final fixture | `89bbda942f711b78adbafc1624d84091c3f86be3f9cdbe3e29cd7ec3cc5379d8` |
| Runner | `29366f903801b719e6a34e573e8dbebbb5c80a845349391aec32a32bb077edf6` |
| Compiler | `aae2bc914afa7864047a087b04e508676be6caeba9c230f4f714c438f9b6ebac` |
| Tokenizer | `aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4` |
| First planner | `878bf101435dc4f49f0df7ca967c57d7b44802bc5aae5ef40fca66ff507866bc` |
| Replay planner | `4aabe3d421f880d77d518e849e458b67ce4df70779546c281a8ca306daf7a421` |
| First revision 1 manifest | `8344148af8c8b01048216e4249544512f337aeea84010936700165bd12dd4d62` |
| First revision 1 index | `be2aa4c3460b8e873cc3f950a7967abbae574f1710ee17eb8ad9f40bde37664c` |
| Replay revision 1 manifest | `bb0507de7c2b87c77900ef7ea8e6fbd80d1b09f366bec25ff847ba65f8085ade` |
| Replay revision 1 index | `81dc2d0f4d6ca73d3c6338b78302fa056dd6fd91790bf2a77ac0fb07e45836f9` |
| Hybrid result digest | `fb038a5e47fceadd9b2d6177a565d6fe14b5476231550a2bc54d3dc6dfe14156` |
| First local JSON report | `55f52612d2f599d87b31cad04f45db9fb6f9d5cb5db8c3a2d9727ce6e32a0a58` |
| Replay local JSON report | `980586b471df3cae0aff6e8c5a84a76bd16568d3f7e4893cfb437f0e75bb1291` |
