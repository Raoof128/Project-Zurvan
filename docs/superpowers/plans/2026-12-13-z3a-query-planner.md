# Z3a Query Planner Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python reference query planner (request context, rules-first router, direct resolver, literal-verified exact lane) above the unchanged hybrid engine, measured per stratum on DEV.

**Architecture:** `plan_search(ctx, query, view=…)` routes a query; `semantic` returns `search_hybrid` untouched; other classes get tiers T0 resolver → T1 phrase+literal-verified → T2 hybrid fill. Stores are opened only through the request context. A DEV harness runs baseline and candidate on one coherent snapshot.

**Tech Stack:** Python 3 (`/opt/anaconda3/bin/python`), SQLite FTS5 (`chunks_fts`, porter unicode61), pytest.

**Spec:** `docs/superpowers/specs/2026-12-13-z3a-query-planner-design.md`

## Global Constraints

- `scripts/hybrid_search.py`, `scripts/fusion_policy.py`, federation (`cross_project_search.py`), the Rust server, MCP tool schemas and `scripts/z1b_candidate.py` are NOT modified.
- `semantic`-class results must be byte-identical to `search_hybrid` (same list: ids, order, scores).
- Policy ids: `weighted_sum_v1_kw0.2` (semantic, unchanged) and `routed_tiers_v1` (routed).
- Statuses: `ok`, `not_found`, `ambiguous` (resolver only), `unsupported`, `degraded`. Refusal codes: `OUT_OF_SCOPE`, `UNSUPPORTED_SCOPE`, `ScopeWidening`, `BAD_INTENT`.
- T0 score 1.0, T1 score 0.99, T2 own `hybrid_score`; order is tier order.
- T1: phrase candidates ≤200 (bm25 order), literal-verified, ≤50 kept; literal skipped if no alnum or `len < 3`. Path T1 ≤10, shortest path first. Hash prefix ≥12 hex; ambiguous lists ≤10.
- Every returned path must pass `mcp_security.readable_target(path, root=view.root)`.
- No DEV query text in any committed file, test, log or CLI output; items by index/stratum only. Router rules are frozen and committed before the first candidate run.
- Tests never touch the live `wiki/` or `data/search.sqlite` (`tests/conftest.py` guard): build fixtures under `tmp_path`, mock embeddings pinned as in `tests/test_hybrid_search.py::tmp_index`.
- Change protocol: AGENTS.md + CHANGELOG.md `Raouf:` entries; `pytest`, `public_repo_guard.py`, `git diff --check` before done. No push without Raouf asking.

## Review Focus

1. A key embedded in prose ("what does clm_0123456789abcdef say") must still resolve: rules search the whole query, the literal is the matched span, not the whole query. → Task 2 test `test_key_inside_prose`.
2. Empty, whitespace-only, 10,000-character, or non-Latin (Persian) queries must not raise; empty/whitespace and Persian prose route `semantic` (identity). → Task 2 `test_degenerate_queries_route_semantic`, Task 5 `test_empty_query_is_identity`.
3. A literal containing `"`, `*`, `NEAR(`, `AND` must not raise an FTS syntax error. → Task 4 `test_hostile_literals_do_not_raise`.
4. A resolved page outside the read allow-list (e.g. `wiki/traces/x.md`) or a superseded claim must never be returned as current: dropped (allow-list) or returned with its non-current status. → Task 3 `test_disallowed_path_dropped`, `test_superseded_claim_reports_status`.
5. A routed query whose semantic lane fails must still return T0/T1 with `degraded`, never raise; a semantic query's exception propagates unchanged. → Task 5 `test_routed_degraded_keeps_t0_t1`, `test_semantic_exception_propagates`.

---

### Task 1: Request context and scoped store opening

**Files:**
- Create: `scripts/request_context.py`
- Test: `tests/test_request_context.py`

**Interfaces:**
- Produces: `RequestContext` (frozen dataclass: `caller: str`, `capabilities: frozenset`, `allowed_projects: frozenset`, `allowed_vaults: frozenset = {"default"}`, `allowed_privacy_classes: frozenset = {"private"}`, `temporal_scope=None`, `provenance_scope=None`); `RequestContext.narrow(**fields) -> RequestContext`; `RequestContext.digest() -> str` (sha256 hex of canonical sorted JSON); `for_home(caller: str, root=None) -> RequestContext`; `home_project(root=None) -> str` (registry slug whose path resolves to the store root, else `"home"`); `class ScopeError(Exception)` with `.code`; `class ScopeWidening(ScopeError)`; `check_scope(ctx) -> None` (raises `ScopeError("UNSUPPORTED_SCOPE")` when vaults ≠ `{"default"}` or privacy classes ⊄ `{"private"}`); `open_store(ctx, project: str, root=None) -> StoreHandle` (raises `ScopeError("OUT_OF_SCOPE")` before touching the filesystem when `project ∉ ctx.allowed_projects`; otherwise `store_handle.resolve_store(root, project)`).

- [ ] **Step 1: Write the failing tests**

```python
def test_narrow_only_shrinks():
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"a", "b"}))
    assert ctx.narrow(allowed_projects=frozenset({"a"})).allowed_projects == {"a"}
    with pytest.raises(ScopeWidening):
        ctx.narrow(allowed_projects=frozenset({"a", "c"}))

def test_context_is_frozen():
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"a"}))
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.allowed_projects = frozenset({"b"})

def test_digest_is_stable_and_order_free():
    a = RequestContext("t", frozenset({"READ"}), frozenset({"a", "b"}))
    b = RequestContext("t", frozenset({"READ"}), frozenset({"b", "a"}))
    assert a.digest() == b.digest() and len(a.digest()) == 64

def test_unsupported_vault_fails_closed():
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"a"}), allowed_vaults=frozenset({"work"}))
    with pytest.raises(ScopeError) as e:
        check_scope(ctx)
    assert e.value.code == "UNSUPPORTED_SCOPE"

def test_out_of_scope_store_never_resolved(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr("scripts.store_handle.resolve_store", lambda *a, **k: called.append(a))
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"a"}))
    with pytest.raises(ScopeError) as e:
        open_store(ctx, "b", root=tmp_path)
    assert e.value.code == "OUT_OF_SCOPE" and called == []
```

- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_request_context.py -q` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `scripts/request_context.py` per Interfaces. `open_store` must call `resolve_store` via the module attribute (`store_handle.resolve_store`) so the test's monkeypatch sees it.
- [ ] **Step 4: Run** the same command — Expected: 5 passed.
- [ ] **Step 5: Commit** `git add scripts/request_context.py tests/test_request_context.py && git commit -m "z3a: immutable request context; stores open only through it"`

### Task 2: Rules-first router

**Files:**
- Create: `scripts/query_router.py`
- Test: `tests/test_query_router.py`

**Interfaces:**
- Produces: `Route` (frozen dataclass: `query_class: str`, `key_kind: str | None` (`"claim"|"decision"|None`), `keys: tuple[str, ...]`, `literal: str | None`, `rules_fired: tuple[str, ...]`); `route(query: str, decision_exists=lambda slug: False) -> Route`. Classes: `exact_identifier`, `hash`, `path`, `error_string`, `literal`, `code`, `semantic`. Rule names (recorded in `rules_fired`): `claim_id`, `trace_id`, `hash`, `path`, `quoted`, `error_shape`, `code_shape`, `decision_slug`. First fired rule (in the spec §5.2 order) sets the class; ALL matching rules are recorded.

- [ ] **Step 1: Write the failing tests** (synthetic strings only)

```python
@pytest.mark.parametrize("q,cls,lit", [
    ("clm_0123456789abcdef", "exact_identifier", "clm_0123456789abcdef"),
    ("claim-0a1b2c3d", "exact_identifier", "claim-0a1b2c3d"),
    ("trace-20261213T010203Z-abc", "literal", "trace-20261213T010203Z-abc"),
    ("9d8119228fc361b63ce2c5bb0d0d166c2b70d5c457249928d32f2c43d960b7f7", "hash", None),
    ("ab12cd34ef56", "hash", None),
    ("scripts/foo_bar.py", "path", "scripts/foo_bar.py"),
    ("notes.md", "path", "notes.md"),
    ('"connection reset by peer"', "literal", "connection reset by peer"),
    ('"ValueError: bad thing"', "error_string", "ValueError: bad thing"),
    ("SUITE_RENEWAL_REQUIRED", "error_string", "SUITE_RENEWAL_REQUIRED"),
    ("Traceback when building", "error_string", None),
    ("search_hybrid", "code", "search_hybrid"),
    ("EmbeddingSpaceMismatch", "code", "EmbeddingSpaceMismatch"),
    ("--require", "code", "--require"),
    ("how does the ledger mint a revision", "semantic", None),
])
def test_route_classes(q, cls, lit):
    r = route(q)
    assert r.query_class == cls
    if lit is not None:
        assert r.literal == lit

def test_key_inside_prose():
    r = route("what does clm_0123456789abcdef say about tls")
    assert r.query_class == "exact_identifier" and r.keys == ("clm_0123456789abcdef",) and r.key_kind == "claim"

def test_all_rules_recorded():
    r = route('"SUITE_RENEWAL_REQUIRED" in scripts/z1b.py')
    assert {"quoted", "error_shape", "path"} <= set(r.rules_fired)

def test_decision_slug_needs_existing_file():
    assert route("some-decision-slug").query_class == "semantic"
    r = route("some-decision-slug", decision_exists=lambda s: s == "some-decision-slug")
    assert (r.query_class, r.key_kind) == ("exact_identifier", "decision")

def test_degenerate_queries_route_semantic():
    for q in ["", "   ", "x" * 10000, "خانه‌های قدیمی تهران"]:
        assert route(q).query_class in {"semantic", "code"}  # never raises
    assert route("").query_class == "semantic" and route("خانه‌های قدیمی تهران").query_class == "semantic"

def test_short_hex_word_is_not_a_hash():
    assert route("deadbeef").query_class != "hash"   # < 12 hex
    assert route("abcdefabcdef").query_class != "hash"  # no digit
```

- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_query_router.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement** `route` with compiled regexes for the spec §5.2 shapes. The 10,000-char case must stay linear (no nested quantifiers). Known file extensions: `md py rs json jsonl toml yaml yml txt sh sql js ts tsx jsx swift html css csv`.
- [ ] **Step 4: Run** — Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "z3a: rules-first query router"` (both files).

### Task 3: Store view and direct resolver

**Files:**
- Create: `scripts/direct_resolver.py`
- Test: `tests/test_direct_resolver.py`

**Interfaces:**
- Consumes: `Route` (Task 2), `RequestContext`, `check_scope` (Task 1).
- Produces: `StoreView` (frozen dataclass: `root: Path`, `index_path: Path`, `project: str`); `view_for_store(handle: StoreHandle) -> StoreView`; `view_for_snapshot(path: Path, project: str) -> StoreView` (index = `path/"search.sqlite"`); `Resolution` (frozen: `status: str` in `hit|miss|ambiguous|n/a`, `pages: tuple[str, ...]`, `dropped: int`, `claim_status: str | None`); `resolve(ctx, view, r: Route) -> Resolution`; `page_list(view) -> tuple[str, ...]` (store-relative `.md` paths under `wiki/` and `docs/` plus the four root files, sorted; cached per view by the max mtime of `wiki/` and `docs/`).
- Claim map from `wiki/claims/*.md` front matter keys `claim_id`, `legacy_id`, `status`; hash map from `wiki/sources/*.md` front matter `hash`. Read only the front-matter block of each page.

- [ ] **Step 1: Write the failing tests** against a `tmp_path` store: `wiki/claims/claim-0a1b2c3d.md` (`claim_id: "clm_0123456789abcdef"`, `legacy_id: "claim-0a1b2c3d"`, `status: "superseded"`), `wiki/decisions/some-decision-slug.md`, `wiki/sources/s1.md` (`hash: 9d81…b7f7`), `wiki/sources/s2.md` (`hash: 9d8119228fc3ffff…`), `wiki/traces/t.md`.

```python
def test_claim_id_and_legacy_id_resolve(store): ...  # both -> ("wiki/claims/claim-0a1b2c3d.md",), status "hit"
def test_superseded_claim_reports_status(store):
    res = resolve(ctx, view, route("clm_0123456789abcdef"))
    assert res.status == "hit" and res.claim_status == "superseded"
def test_unknown_claim_is_miss(store): ...           # clm_ffffffffffffffff -> "miss", pages == ()
def test_decision_slug_resolves(store): ...
def test_full_hash_resolves(store): ...                # -> ("wiki/sources/s1.md",)
def test_prefix_ambiguous(store):
    res = resolve(ctx, view, route("9d8119228fc3"))
    assert res.status == "ambiguous" and set(res.pages) == {"wiki/sources/s1.md", "wiki/sources/s2.md"}
def test_disallowed_path_dropped(store, monkeypatch):
    # force the claim map to point at wiki/traces/t.md; the allow-list drops it
    ... assert res.pages == () and res.dropped == 1
def test_unsupported_scope_refused(store): ...         # vault "work" -> ScopeError UNSUPPORTED_SCOPE
def test_non_key_route_is_na(store): ...               # semantic route -> status "n/a"
def test_page_list_sees_new_file(store): ...           # add a page, bump mtime -> appears
```

- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_direct_resolver.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** `resolve` calls `check_scope(ctx)` first and requires `view.project in ctx.allowed_projects` (else `ScopeError("OUT_OF_SCOPE")`). Hash prefix match is a linear scan of the hash map (≈14k keys; fine).
- [ ] **Step 4: Run** — Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "z3a: direct resolver over a store view (claims, decisions, source hashes)"`.

### Task 4: Exact lane (T1)

**Files:**
- Create: `scripts/exact_lane.py`
- Test: `tests/test_exact_lane.py`

**Interfaces:**
- Consumes: `StoreView`, `page_list` (Task 3).
- Produces: `phrase_literal_hits(index_path, literal: str, cap: int = 50, candidates: int = 200) -> list[dict]` (chunk dicts `chunk_id, source_path, heading, text`; `[]` when the literal has no alnum or `len(literal.strip()) < 3`); `path_hits(view, literal: str) -> tuple[tuple[str, ...], tuple[str, ...]]` returning `(t0_pages, t1_pages)` per spec §5.4; `page_chunks(index_path, page: str, limit: int) -> list[dict]` (rowid order).
- Opens the index read-only (`file:…?mode=ro`, `uri=True`).

- [ ] **Step 1: Write the failing tests** on a mock-embedding index built under `tmp_path` (copy the `tmp_index` pattern from `tests/test_hybrid_search.py`), corpus containing chunks with `search_hybrid(`, `search hybrid` (prose), `--require flag`, `require` alone, `SUITE_RENEWAL_REQUIRED`.

```python
def test_literal_verification_filters_phrase_noise(idx):
    hits = phrase_literal_hits(idx, "search_hybrid")
    assert hits and all("search_hybrid" in (h["text"] + (h["heading"] or "")).lower() for h in hits)
def test_flag_literal_needs_punctuation(idx):
    assert all("--require" in h["text"].lower() for h in phrase_literal_hits(idx, "--require"))
def test_short_or_symbol_only_literal_skips(idx):
    assert phrase_literal_hits(idx, "ab") == [] and phrase_literal_hits(idx, "::") == []
@pytest.mark.parametrize("lit", ['say "hi"', "clm_*", "NEAR(a b)", "AND", '"""'])
def test_hostile_literals_do_not_raise(idx, lit):
    phrase_literal_hits(idx, lit)
def test_cap_respected(idx): ...                      # cap=1 -> len <= 1
def test_path_exact_and_tail(view):
    assert path_hits(view, "wiki/decisions/x.md")[0] == ("wiki/decisions/x.md",)
    assert path_hits(view, "decisions/x.md")[0] == ("wiki/decisions/x.md",)
def test_path_basename_is_t1_shortest_first(view): ...
def test_page_chunks_in_rowid_order(idx): ...
```

- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_exact_lane.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** Phrase = `'"' + literal.replace('"', '""') + '"'`; `SELECT c.chunk_id, c.source_path, c.heading, c.text FROM chunks_fts f JOIN chunks c ON c.rowid = f.rowid WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT ?` (check the actual rowid/chunk_id join used by `hybrid_search.py` and match it); catch `sqlite3.OperationalError` → `[]`. Verification is case-insensitive `literal.lower() in (text or "").lower() or in (heading or "").lower()`.
- [ ] **Step 4: Run** — Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "z3a: literal-verified exact lane and page-list path resolution"`.

### Task 5: Planner, statuses and the plan trace event

**Files:**
- Create: `scripts/query_planner.py`
- Modify: `scripts/trace_schema.py:20-33` (add `"retrieval.plan"` to `ALLOWED_EVENT_TYPES`)
- Test: `tests/test_query_planner.py`

**Interfaces:**
- Consumes: Tasks 1–4; `hybrid_search.search_hybrid`, `EmbeddingUnavailable`, `EmbeddingSpaceMismatch`.
- Produces: `PlanResult` (frozen: `status: str`, `results: list[dict]` (chunk dicts + `hybrid_score` + `tier: "T0"|"T1"|"T2"`), `route: Route`, `resolution: Resolution | None`, `policy_id: str`, `timings: dict` (ms: `route`, `resolve`, `t1`, `t2`, `planner_own` = route+resolve+t1), `reason: str | None`); `plan_search(ctx, query: str, *, view: StoreView, limit: int = 10, intent: str | None = None, hybrid_fn=None, hide_root=None) -> PlanResult` where `hybrid_fn(query, limit) -> list[dict]` defaults to `search_hybrid(query, limit=limit, db_path=str(view.index_path), hide_root=hide_root)`; `plan_event(result: PlanResult, ctx) -> dict` (the `retrieval.plan` payload: `query_class`, `rules_fired`, `lanes`, `resolver`, `status`, `scope_digest`, `policy_id`, `timings`; no query text).
- Intents per spec §5.4 step 1: `None|exact_lookup|semantic_lookup|code_lookup` route; the seven listed return `unsupported` with `reason` naming the subsystem; anything else raises `ValueError("BAD_INTENT")`.

- [ ] **Step 1: Write the failing tests** (use a fake `hybrid_fn` returning fixed chunk dicts, plus the Task 4 fixture index for T1).

```python
def test_semantic_is_identity(view):
    sentinel = [{"chunk_id": "c1", "source_path": "wiki/a.md", "heading": "", "text": "t", "hybrid_score": 0.5}]
    r = plan_search(ctx, "how does the ledger work", view=view, hybrid_fn=lambda q, n: sentinel)
    assert r.results is sentinel and r.policy_id == "weighted_sum_v1_kw0.2" and r.status == "ok"
def test_empty_query_is_identity(view): ...            # "" -> results is the hybrid_fn list
def test_semantic_exception_propagates(view):
    def boom(q, n): raise EmbeddingUnavailable("x")
    with pytest.raises(EmbeddingUnavailable):
        plan_search(ctx, "plain words here", view=view, hybrid_fn=boom)
def test_routed_tiers_order_and_dedupe(view): ...       # T0 chunks first (score 1.0), then T1 (0.99), then T2; a chunk in T0 and T2 appears once
def test_routed_policy_id(view): ...                    # "routed_tiers_v1"
def test_unknown_claim_is_not_found_with_fill(view):
    r = plan_search(ctx, "clm_ffffffffffffffff", view=view, hybrid_fn=lambda q, n: [chunk("c9")])
    assert r.status == "not_found" and [c["tier"] for c in r.results] == ["T2"]
def test_routed_degraded_keeps_t0_t1(view):
    def boom(q, n): raise EmbeddingUnavailable("x")
    r = plan_search(ctx, "clm_0123456789abcdef", view=view, hybrid_fn=boom)
    assert r.status == "degraded" and r.results and all(c["tier"] != "T2" for c in r.results)
def test_future_intent_unsupported(view):
    r = plan_search(ctx, "anything", view=view, intent="contradiction", hybrid_fn=lambda q, n: [])
    assert r.status == "unsupported" and "contradiction" in r.reason and r.results == []
def test_bad_intent(view): ...                          # intent="zzz" -> ValueError("BAD_INTENT")
def test_limit_respected(view): ...
def test_plan_event_has_no_query_text(view):
    r = plan_search(ctx, "clm_0123456789abcdef", view=view, hybrid_fn=lambda q, n: [])
    ev = plan_event(r, ctx)
    assert "clm_0123456789abcdef" not in json.dumps(ev) and ev["scope_digest"] == ctx.digest()
def test_plan_event_type_is_allowed():
    from scripts.trace_schema import ALLOWED_EVENT_TYPES
    assert "retrieval.plan" in ALLOWED_EVENT_TYPES
```

- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_query_planner.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** Routed flow: resolve (claim/decision/hash) → T0 = `page_chunks` of resolved pages (for `path`, `path_hits` T0 pages); T1 = `phrase_literal_hits(route.literal)` plus `page_chunks` of path T1 pages; T2 = `hybrid_fn(query, limit)`; merge by tier, dedupe on `chunk_id`, truncate to `limit`. Decision-slug existence for routing: `(view.root / "wiki/decisions" / f"{slug}.md").is_file()`.
- [ ] **Step 4: Run** the planner tests and `PYTHONPATH=. python -m pytest tests/test_trace_schema*.py tests/test_trace_privacy.py -q` — Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "z3a: query planner with tiers, statuses and a retrieval.plan trace event"`.

### Task 6: Two-store scope sentinel (gate G4)

**Files:**
- Test: `tests/test_z3a_scope_sentinel.py`

**Interfaces:**
- Consumes: Tasks 1, 3, 5.

- [ ] **Step 1: Write the test.** Build two `tmp_path` stores A and B (mock index each); B contains a page and chunk with the sentinel `zsentinelb9q7` and a claim page `clm_00000000000000bb`. ctx allows only A. Wrap `sqlite3.connect` and `builtins.open` with spies recording paths.

```python
def test_out_of_scope_store_is_never_opened(stores, spy):
    ctx = RequestContext("t", frozenset({"READ"}), frozenset({"A"}))
    with pytest.raises(ScopeError):
        plan_search(ctx, "zsentinelb9q7", view=view_b, hybrid_fn=lambda q, n: [])
    assert not any(str(stores.b) in p for p in spy.paths)
def test_in_scope_results_and_event_carry_no_sentinel(stores):
    r = plan_search(ctx, "clm_00000000000000bb zsentinelb9q7", view=view_a, hybrid_fn=lambda q, n: [])
    blob = json.dumps({"r": r.results, "e": plan_event(r, ctx)})
    assert "zsentinelb9q7" not in blob and "clm_00000000000000bb" not in blob and r.status == "not_found"
```

- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_z3a_scope_sentinel.py -q` — Expected: PASS if Tasks 1–5 enforce scope; if it fails, fix the planner (not the test) so `plan_search` calls `check_scope` and rejects `view.project ∉ ctx.allowed_projects` before any I/O.
- [ ] **Step 3: Commit** `git commit -m "z3a: two-store scope sentinel (G4)"`.

### Task 7: CLI and the DEV measurement harness

**Files:**
- Create: `scripts/eval_planner.py`
- Modify: `scripts/cli.py:411-421` (`search --plan`, `--intent`), `scripts/cli.py:1077-1090` (dispatch), and the `eval` subparsers (`eval planner --snapshot PATH [--dev PATH] [--out PATH]`)
- Test: `tests/test_eval_planner.py`, `tests/test_cli_search_plan.py`

**Interfaces:**
- Consumes: `plan_search`, `view_for_snapshot`, `for_home`, `z1b_client.client_dev(dev_path, corpus_dir, search=fn)`, `z1b_candidate.chunk_to_page`.
- Produces: `run_dev(dev_path, snapshot_dir, *, hybrid_fn=None) -> dict` with keys `baseline` and `candidate` (each the `client_dev` aggregate minus its `rows`), `routing` (counts `{stratum: {query_class: n}}`), `misroutes` (list of DEV indexes whose stratum is `semantic` but routed elsewhere), `not_found` (`{"items": n, "exact_key_items": k, "correct": c}` from `PlanResult.status`), `latency_ms` (`{query_class: {"planner_own": {"p50","p95"}, "t2": {"p50","p95"}}}`), `identity_violations` (indexes routed `semantic` whose candidate pages differ from baseline), `snapshot` (the snapshot's manifest identity). `hybrid_fn` caches per query so T2 reuses the baseline call. Output JSON contains no query text.
- `search --plan` prints `status`, `query_class`, `policy_id` then results (same row format as `search`); `--json` emits `{"status", "route", "policy_id", "results"}`.

- [ ] **Step 1: Write the failing tests.** `test_eval_planner.py` uses a synthetic DEV-shaped file is NOT possible (`client_dev` refuses unregistered files), so monkeypatch `scripts.z1b_client.client_dev` with a fake that calls `search(q)` on three synthetic items and returns a minimal aggregate; assert: output keys present; `routing` counts; `identity_violations == []` when hybrid is deterministic; no synthetic query string appears in `json.dumps(out)`; the hybrid cache means the fake `hybrid_fn` is called once per query across baseline+candidate. `test_cli_search_plan.py`: `search --plan --json "clm_0123456789abcdef"` against a `ZURVAN_ROOT` tmp store prints parseable JSON with `status` and `route.query_class == "exact_identifier"`.
- [ ] **Step 2: Run** `PYTHONPATH=. python -m pytest tests/test_eval_planner.py tests/test_cli_search_plan.py -q` — Expected: FAIL.
- [ ] **Step 3: Implement.** The DEV adapter for the candidate: `status == "not_found"` → `[]`; else results → `{"page": chunk_to_page(c["source_path"], ""), "heading": c["heading"], "score": c["hybrid_score"]}` skipping `None` pages. Baseline adapter = same mapping over the cached hybrid list. Latency from `PlanResult.timings`.
- [ ] **Step 4: Run** — Expected: pass. Also `PYTHONPATH=. python -m pytest tests/test_cli*.py -q` stays green.
- [ ] **Step 5: Commit** `git commit -m "z3a: search --plan and the DEV planner harness"`.

### Task 8: Freeze, measure, record

**Files:**
- Modify: `CHANGELOG.md`, `AGENTS.md` (+ rotation into `docs/agents-history.md`), `docs/status/receipts.json` (+ regenerate `docs/status/index.md`)
- Private output: `~/.zurvan/reports/z3a-dev-2026-12-13.json` (0600)

- [ ] **Step 1: Freeze.** Full suite: `PYTHONPATH=. python -m pytest -q` — Expected: 0 failed. Commit any fix. Record `git rev-parse HEAD` as the frozen planner commit; the router rules are now frozen.
- [ ] **Step 2: Capture.** `measurement_snapshot.capture(label="z3a-dev", purpose="z3a DEV measurement", required=("wiki","search"))`; check the manifest's search status is CURRENT and the ledger is CLEAN.
- [ ] **Step 3: Run.** `nice scripts/zurvan eval planner --snapshot <dir> --out ~/.zurvan/reports/z3a-dev-2026-12-13.json` in the background (≈65 min); host load noted before and after.
- [ ] **Step 4: Judge** against spec §5.6 G1–G5 exactly as declared; record each gate PASS/FAIL with its numbers. A failure is reported as failed; at most one declared revision (Z3a-2) per spec.
- [ ] **Step 5: Retired instrument record:** `PYTHONPATH=. python scripts/eval_search.py --hybrid --min-top3 0.6` before/after is unchanged by construction (it calls `search_hybrid`); state that in CHANGELOG rather than re-running it as if it measured the planner.
- [ ] **Step 6: Write** the CHANGELOG + AGENTS entries (scope, gate table, files, verification, follow-ups incl. Z3a-T trigram and Z3b), a status receipt (`tested_here`), `zurvan decision add --project zurvan` for the gate verdict; release the snapshot; run `public_repo_guard.py`, `boundary scan-diff`, `git diff --check`; commit.
