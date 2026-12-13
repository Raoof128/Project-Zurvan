# Ingest fidelity: titles from content, figure transcription, citation coverage

**Date:** 1 November 2026 (Australia/Sydney) · **Status:** DRAFT, committed as a draft on 13 Dec 2026 at the owner's instruction; not approved for build ·
**Trigger:** the 1 Nov 2026 Simurgh gap hunt (Project-Simurgh
`docs/research/GAP_HUNT_ZURVAN_2026-11-01.md` §4) found five defects in the store that cost
reader time and blocked claims. Each gets a mechanism here. Nothing is implemented.

## The five defects, with evidence

| # | Defect | Evidence (1 Nov 2026) |
| --- | --- | --- |
| 1 | **Title comes from the filename, not the document.** Three pages are mislabelled: the UK-AISI "-2" page is the Fable 5 / Mythos 5 system card (Zurvan's only copy); the unintended-actions "-2" page is the Mythos Preview card; "Early access … Call for research proposals" is the Dec 2023 Preparedness Framework. | Decision `three-1-nov-2026-ingests-are-mislabelled-the-uk-ai.md` |
| 2 | **Figures are not transcribed and nothing warns at query time.** The Gemini 4 Argon report (86 figures) carries no prompt-injection number in its text; eleven Claude cards carry 27–111 figures each with the agentic-audit metrics inside them. | Cluster reports B1, B2, F memory notes |
| 3 | **Text-layer artefacts break byte-exact claims.** U+200B between words (OpenAI Part II PDF, Opus 4.7 card, RSP 3.0), corrupted apostrophes (Feb 2026 threat-intel PDF), ligatures (Sabotage Risk Report, 275 glyphs), PDFs flattened onto a few long lines. | Cluster reports C, D, E; decision of 2026-10-26 on the ligature repair |
| 4 | **Nothing measures whether ingested pages are ever used.** 3,073 lab pages from 13 Sep 2026 are cited by 8 decisions, claims or digests; today's 230 by 2 before the hunt. | Hunt §0 finding 5 |
| 5 | **Duplicates are only discoverable by reading.** Five document pairs (web vs PDF, original vs revised) and five single-case pages that are sections of one PDF. | Cluster reports A, B1, B2, F, E |

## Mechanisms

### M1 Content-derived title with filename as alias (defect 1)

- At ingest, derive `title_from_content` from the first heading or the first non-empty line of
  the extracted text (PDF: first 400 characters; HTML: `<title>` or first `<h1>`). Keep the
  filename title as `title_alias`. If the two differ beyond a normalised-token Jaccard of 0.3,
  stamp `title_conflict: true` in frontmatter and append a line to `wiki/log.md`.
- `zurvan ingest audit-titles` lists every page with `title_conflict` and proposes the content
  title; `zurvan ingest retitle <page> --title "..."` applies it **through the ledger** (one
  operation, `writer=cli`), rewriting the frontmatter and the registry row, never by hand.
- First run retitles the three known pages.

### M2 Figure census and transcription hook (defect 2)

- The ingest already records `figures: N` and `figures_transcribed: false`. Add
  `figure_only_risk: high` when `N ≥ 20` or when the text contains more than ten occurrences of
  `Figure`/`Fig.` with no numeric sentence within 200 characters.
- `zurvan_search` and `zurvan_orient` append one line to a result from such a page:
  `[figures: 86, not transcribed — numeric results may live only in figures]`. This is a reader
  warning, not extraction.
- Optional transcription: `zurvan ingest figures <page> --provider <vision provider>` renders
  each figure, asks the provider for a caption and a value table, and writes a **companion note**
  `wiki/notes/figures-<page>.md` (private, gitignored) with `source_figure: <n>` per entry. Claims
  may anchor to the companion note, never to the source page for a figure value. Rule 2 applies:
  no transcription under the `mock` provider.

### M3 Text-layer normalisation at ingest, with the raw kept (defect 3)

- Add a normalisation pass for PDF text: strip U+200B/U+200C/U+FEFF, map `ﬁ ﬂ ﬀ ﬃ ﬄ` to their
  letters, map the `ˇ ˝ ˛` apostrophe/quote corruptions when the file is detected as that encoding
  (heuristic: ratio of `ˇ` to letters), and re-wrap lines longer than 4,000 characters at sentence
  boundaries. Record `normalisation: [zero-width, ligatures, quotes, wrap]` in frontmatter.
- The raw extraction is kept beside the page as `wiki/sources/.raw/<page>.txt` (gitignored) so a
  claim's verbatim check can be run against either, and the frontmatter says which bytes the page
  holds.
- Re-ingest of an existing page under the new pass is a ledger operation that rebuilds the six
  Sabotage Risk Report claims in the same revision (the 2026-10-26 decision's requirement).

### M4 Citation coverage in `zurvan_status` and a cold-page report (defect 4)

- `zurvan_status` gains two lines: `Cited sources: X of Y pages referenced by ≥1 decision, claim or
  digest` and `Cold batches: <ingest date>: N pages, 0 cited`.
- `zurvan knowledge cold --since <date>` lists pages by ingest date with zero inbound references
  and the top five hybrid-search hits that *do* cite them, so a hunt can start from the coldest
  batch. The recall digest at session start names the coldest batch in one line.

### M5 Duplicate and section-of pairing (defect 5)

- At ingest, compute a shingle similarity against the last 500 pages; above 0.8, stamp
  `near_duplicate_of: <page>` and `delta: <n sentences>`; between 0.3 and 0.8 with one page much
  shorter, stamp `section_of: <page>`.
- `zurvan_search` collapses near-duplicates to the longest copy and shows `(+1 duplicate)`.
- The seven pairs found on 1 Nov are the first fixture set for the test.

## Order and gates

M1 and M4 first (small, no model, both unblock the next hunt). M3 next (changes page bytes, so it
ships with the claim-rebuild path and an eval re-run per rule 4). M5 then M2 last (M2 needs a
provider and spend). Each lands under the repo change protocol: AGENTS.md + CHANGELOG.md entries,
`pytest -q` green, `public_repo_guard.py` clean, retrieval eval before/after for M3 and M5.

## Non-claims

M2 does not make figure values citable from the source page. M3 cannot repair a PDF whose text
layer is absent. M4 counts references, not reading. M5 is a similarity heuristic and will miss a
revised edition that changed every page's numbering.
