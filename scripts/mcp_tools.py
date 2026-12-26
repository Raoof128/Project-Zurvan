import os
import io
import sys
import contextlib
import functools
import threading
from contextvars import ContextVar
from typing import List, Optional

from scripts.mcp_security import ToolFailure, enforce_read_only, is_readable_path
from scripts.context_export import search_memory, export_context
from scripts.graph_query import get_stats, get_neighbours
from scripts.graph_context import expand_graph_context
from scripts.memory import add_decision, add_note, add_claim, add_claim_detailed, add_question


def mcp_operation(func):
    """An MCP tool call is one logical operation, exactly like a CLI invocation.

    Found live in the production ledger on 2026-09-19 at revision 8: four
    mutations for two decisions, every one of them `implicit`, alternating
    `scripts.memory:add_decision` and `scripts.memory:append_to_log`. These
    tools called `memory` directly, so the page and the log append each
    activated their own mutation and a revision was minted BETWEEN them —
    naming a state in which a decision page exists that `wiki/log.md` does not
    mention. That is the half-operation the mutation barrier exists to forbid.

    The boundary belongs HERE and not inside `memory.add_decision`: making a
    library function its own operation would give every caller an independent
    boundary and simply move the split one level down. The hierarchy is

        CLI command / MCP tool / agent operation   <- operation boundary
                        |
                  memory functions
                        |
            safe_write two-phase participant

    and a memory function called with no boundary above it is refused
    (`KnowledgeOperationRequired`, 2026-09-28) rather than recorded as an
    implicit mutation.

    Inside `enforce_read_only`, never outside it: a refused write must not open
    an operation. It plans nothing so no row would be created either way, but
    relying on that would make the ordering load-bearing by accident.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        global LAST_MINTED_REVISION
        from scripts import knowledge_revision as kr
        LAST_MINTED_REVISION = None
        with kr.operation(writer="mcp", caller=f"mcp:{func.__name__}") as op:
            result = func(*args, **kwargs)
        # Set by the operation's commit, which runs as the block exits.
        LAST_MINTED_REVISION = getattr(op, "minted_revision", None)
        return result
    return wrapper


#: The revision the last `@mcp_operation` call committed (None if it minted
#: nothing). The write bridge reports this rather than `current()`, which can
#: already include another session's write.
LAST_MINTED_REVISION = None


# Every tool result lands in an agent's context window, so results are bounded
# in two ways: by ITEM COUNT (pagination, with a cursor so nothing is
# unreachable) and by CHARACTERS (a final budget, so one pathological item
# cannot blow the window either).
#
# Both were missing and the research-archive ingest made that dangerous rather
# than theoretical: on the 12,050-node graph, `graph_neighbours` on the hub node
# returned 300,055 characters (~75k tokens) and `graph_expand` at depth 2
# returned 906,501 (~227k tokens) — a single call that exceeds most context
# windows outright.
DEFAULT_PAGE = 25
MAX_PAGE = 200
RESULT_CHAR_BUDGET = 24000  # ~6k tokens


_output = ContextVar("mcp_output", default=None)
_stream_lock = threading.Lock()
_active_routes = 0


class _OutputRouter:
    """Only tool-local print calls are redirected. The SDK keeps its stream."""

    def __init__(self, original):
        self.original = original

    def __getattr__(self, name):
        target = _output.get()
        return getattr(self.original if target is None else target, name)


@contextlib.contextmanager
def _route_output(stream):
    global _active_routes
    with _stream_lock:
        if not _active_routes:
            sys.stdout = _OutputRouter(sys.stdout)
        _active_routes += 1
    token = _output.set(stream)
    try:
        yield
    finally:
        _output.reset(token)
        with _stream_lock:
            _active_routes -= 1
            if not _active_routes:
                sys.stdout = sys.stdout.original


def _protocol_safe(func):
    """Keep a tool's stdout off the wire.

    Under the stdio transport, stdout IS the JSON-RPC channel: one stray
    print() corrupts the protocol stream. The library code behind these tools
    prints freely and legitimately for CLI use — `memory.py` alone has nine
    prints ("Created <path>", "Failed to securely write...") and
    `graph_context` prints "Graph index missing" — so the fix belongs at this
    boundary rather than in every call site.

    The failure was silent, which is what makes it worth a guard rather than a
    patch: the e2e smoke still reported success while the client logged
    "Failed to parse JSONRPC message from server" and skipped the line. Output
    goes to stderr, where stdio clients treat it as server logging.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with _route_output(sys.stderr):
            return func(*args, **kwargs)
    return wrapper


def _snippet(text: str, limit: int = 200) -> str:
    """Collapse whitespace and truncate to a short, single-line preview."""
    if not text:
        return ""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "…"


def _page_bounds(limit, cursor):
    """Normalise (limit, cursor) into usable ints, clamping hostile values."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = DEFAULT_PAGE
    limit = max(1, min(limit, MAX_PAGE))
    try:
        offset = max(0, int(cursor or 0))
    except (TypeError, ValueError):
        offset = 0
    return limit, offset


def _paginate(items, limit, cursor):
    """Return (page, header) for one slice, naming the cursor for the next."""
    limit, offset = _page_bounds(limit, cursor)
    total = len(items)
    page = items[offset:offset + limit]
    shown_to = offset + len(page)
    header = f"Showing {offset + 1}-{shown_to} of {total}."
    if shown_to < total:
        header += f" More available: call again with cursor={shown_to}."
    return page, header


def _budget(text: str, budget: int = RESULT_CHAR_BUDGET) -> str:
    """Hard character cap, stated plainly so the agent knows to narrow instead."""
    if len(text) <= budget:
        return text
    kept = text[:budget].rsplit("\n", 1)[0]
    dropped = len(text) - len(kept)
    return (
        f"{kept}\n\n[truncated: {dropped:,} more characters. "
        "Narrow the query or use a smaller limit / the next cursor.]"
    )


def _format_search_results(results) -> str:
    """The numbered result list `zurvan_search` shows (unbudgeted)."""
    if not results:
        return "No matches found."
    output = []
    for i, r in enumerate(results, 1):
        score = r.get("hybrid_score", "N/A")
        score_str = f"{score:.2f}" if isinstance(score, float) else str(score)
        heading = r.get("heading")
        snippet = _snippet(r.get("text", ""))
        line = f"{i}. {r['source_path']} (score {score_str})"
        if heading:
            line += f"\n   heading: {heading}"
        if snippet:
            line += f"\n   {snippet}"
        output.append(line)
    return "\n".join(output)


def _search_or_degrade(query: str, hybrid: bool, limit: int):
    """See `context_export.search_or_degrade` (shared with `zurvan_context`)."""
    from scripts.context_export import search_or_degrade
    return search_or_degrade(query, hybrid, limit)


@_protocol_safe
def tool_zurvan_search(query: str, hybrid: bool = True, limit: int = 10) -> str:
    """Searches Zurvan memory."""
    try:
        results, notice = _search_or_degrade(query, hybrid, limit)
        body = _format_search_results(results) if results else "No matches found."
        return _budget(f"{notice}\n{body}" if notice else body)
    except Exception as e:
        return ToolFailure(f"Error searching Zurvan for '{query}': {e}")


class PlannedSearch(str):
    """String-compatible for local callers, with machine-readable MCP fields."""

    def __new__(cls, text: str, **fields):
        result = super().__new__(cls, text)
        result.fields = fields
        return result


@_protocol_safe
def tool_planned_search(query: str, hybrid: bool = True, limit: int = 10) -> str:
    """Opt-in, single-store search. Never label related hits as exact matches."""
    from scripts import knowledge_revision as kr
    from scripts.claim_visibility import page_is_hidden
    from scripts.direct_resolver import view_for_store
    from scripts.mcp_cache import _generation
    from scripts.mcp_security import readable_target
    from scripts.query_planner import plan_search
    from scripts.query_router import route
    from scripts.rebuild_search_index import read_index_meta
    from scripts.request_context import for_home, open_store

    if not hybrid:
        return ToolFailure("Planned search requires hybrid=true.")
    if not 1 <= limit <= 50 or len(query) > 4096 or "\x00" in query or len(route(query).keys) > 32:
        return ToolFailure("Invalid planned search query or limit.")
    try:
        ctx = for_home("mcp")
        handle = open_store(ctx, next(iter(ctx.allowed_projects)))
        view = view_for_store(handle)
        if any(char in str(view.index_path) for char in "?#%"):
            return ToolFailure("The selected index path contains SQLite URI metacharacters.")
        # The Python lanes open separate read-only connections. Discard every
        # hit if publication crosses the operation, even on a same-count swap.
        generation = _generation(view.index_path)
        meta = read_index_meta(view.index_path)
        result = plan_search(ctx, query, view=view, limit=limit, hide_root=view.root)
        if generation != _generation(view.index_path):
            return ToolFailure("The search index changed. Retry the read.")
        route_info = result.route
        resolver = result.resolution.status if result.resolution else "n/a"
        hits = []
        for hit in result.results:
            path = hit["source_path"]
            if not path.endswith(".md") or any(p in ("", ".", "..") for p in path.split("/")):
                continue
            stored = readable_target(path, root=view.root)
            if stored is None or not os.path.isfile(stored):
                continue
            explicit_claim = route_info.key_kind == "claim" and hit.get("tier") == "T0"
            canonical = os.path.relpath(stored, view.root)
            if canonical != path and (explicit_claim or page_is_hidden(view.root, canonical)):
                continue
            if not explicit_claim and page_is_hidden(view.root, path):
                continue
            hits.append(hit)
        try:
            revision = kr.current(view.root).revision
        except kr.LedgerError:
            revision = "?"
        lines = [
            f"[index rev {meta.get('built_from_revision', '?')} · ledger rev {revision}]",
            f"Plan: {result.status} ({route_info.query_class}), resolver {resolver}",
        ]
        if result.claim_status:
            lines.append(f"Claim status: {result.claim_status}")
        lines.append(_format_search_results(hits))
        return PlannedSearch(
            _budget("\n".join(lines)),
            status=result.status,
            route=route_info.query_class,
            rules_fired=list(route_info.rules_fired),
            resolver=resolver,
            policy_id=result.policy_id,
            claim_status=result.claim_status,
            t1_selective=result.t1_selective,
            tiers=[hit.get("tier", "T2") for hit in hits],
            chunk_ids=[hit["chunk_id"] for hit in hits],
        )
    except Exception:
        # Keep local paths, raw query text and database diagnostics off the wire.
        return ToolFailure("Unable to plan search. Check query bounds and zurvan_status.")


ORIENT_PAGES = 3
ORIENT_PAGE_CHARS = 2000


def _top_pages_header() -> str:
    """Orient's `## Top pages` header (audit 2026-10-22 F6, plan Task 7).

    Those pages are read from the LIVE files, not from the index generation the
    hits came from, so the header labels them with their own version: the
    ledger revision at the read, `?` when there is no ledger. The Rust server
    (`status::top_pages_header`) emits the identical text.
    """
    try:
        from scripts import knowledge_revision as kr
        rev = str(kr.current().revision)
    except Exception:
        rev = "?"
    return f"## Top pages (live files, ledger rev {rev})"


@_protocol_safe
def tool_zurvan_orient(topic: str, limit: int = 10) -> str:
    """Status line + hybrid results + the opening of the top pages, in one call.

    Design 2026-10-19 §7A A12: the prescribed workflow was three round trips
    (status, search, read_page). Sections are separated by a blank line; each
    page is the first 2,000 characters of one of the top three DISTINCT result
    paths, in rank order, with read_page's slice header naming the next offset.
    """
    try:
        from scripts.agent_workflow import _index_staleness
        from scripts.config import get_search_db_path
        from scripts.mcp_resources import read_file_slice

        parts = [f"Search index: {_index_staleness(db_path=get_search_db_path())}"]
        results, notice = _search_or_degrade(topic, True, limit)
        if notice:
            parts[0] += f"\n{notice}"
        parts.append(_format_search_results(results))
        paths = []
        for r in results:
            if r["source_path"] not in paths:
                paths.append(r["source_path"])
            if len(paths) == ORIENT_PAGES:
                break
        if paths:
            parts.append(_top_pages_header())
            parts += [read_file_slice(p, 0, ORIENT_PAGE_CHARS) for p in paths]
        return _budget("\n\n".join(parts))
    except Exception as e:
        return ToolFailure(f"Error orienting on '{topic}': {e}")

@_protocol_safe
def tool_zurvan_context(topic: str, hybrid: bool = True, graph: bool = True, limit: int = 10) -> str:
    """Exports a Markdown context bundle."""
    try:
        return _budget(export_context(topic, limit, hybrid, graph, 1, degrade=True))
    except Exception as e:
        return ToolFailure(f"Error building context for '{topic}': {e}")

# A page larger than this is delivered in slices rather than refused.
PAGE_SLICE_CHARS = 24000


@_protocol_safe
def tool_zurvan_read_page(path: str, offset: int = 0, limit: int = PAGE_SLICE_CHARS) -> str:
    """Read a bounded character slice, returning small pages unchanged."""
    from scripts.mcp_resources import read_file_slice

    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = max(1, min(int(limit), PAGE_SLICE_CHARS))
    except (TypeError, ValueError):
        limit = PAGE_SLICE_CHARS

    return read_file_slice(path, offset, limit, whole_if_fits=True)


@_protocol_safe
def tool_zurvan_graph_stats() -> str:
    """Returns graph stats as a human-readable string."""
    try:
        stats = get_stats()
        return f"Graph stats: {stats['nodes']} nodes, {stats['edges']} edges"
    except Exception as e:
        return ToolFailure(f"Error: {str(e)}")

@_protocol_safe
def tool_zurvan_graph_stats_struct() -> dict:
    """Returns graph stats as a structured {nodes, edges} dict for the MCP
    structured-output channel. Raises on failure so the MCP layer surfaces a
    proper tool error rather than an object that violates the output schema."""
    stats = get_stats()
    return {"nodes": int(stats["nodes"]), "edges": int(stats["edges"])}

@_protocol_safe
def tool_zurvan_graph_neighbours(path_or_node_id: str, depth: int = 1,
                                 limit: int = DEFAULT_PAGE, cursor: int = 0) -> str:
    """One page of a node's neighbours, newest-style paging via `cursor`."""
    try:
        neighbours = get_neighbours(path_or_node_id)
        if not neighbours:
            return (
                f"No neighbours found for '{path_or_node_id}'. If the node should exist, "
                "check the path with zurvan_search, or rebuild the graph "
                "(`zurvan graph rebuild`)."
            )
        page, header = _paginate(neighbours, limit, cursor)
        lines = [f"{n['from_title']} --[{n['edge_type']}]--> {n['to_title']}" for n in page]
        return _budget(header + "\n" + "\n".join(lines))
    except Exception as e:
        return ToolFailure(f"Error reading graph neighbours for '{path_or_node_id}': {e}")

@_protocol_safe
def tool_zurvan_graph_expand(path_or_node_id: str, depth: int = 2,
                             limit: int = DEFAULT_PAGE, cursor: int = 0) -> str:
    """One page of the expanded graph neighbourhood, ordered nearest-first."""
    try:
        items = expand_graph_context([path_or_node_id], depth)
        if not items:
            return (
                f"No graph neighbours found for '{path_or_node_id}'. Check the path with "
                "zurvan_search, or rebuild the graph (`zurvan graph rebuild`)."
            )
        # Nearest first, so a truncated page is still the most relevant part of
        # the neighbourhood rather than an arbitrary slice.
        items = sorted(items, key=lambda i: i.get("depth", 0))
        page, header = _paginate(items, limit, cursor)
        lines = [f"[{i['depth']}] {i['title']} ({i['node_type']}) - {i['relation']}" for i in page]
        return _budget(header + "\n" + "\n".join(lines))
    except Exception as e:
        return ToolFailure(f"Error expanding graph around '{path_or_node_id}': {e}")

@_protocol_safe
def tool_zurvan_eval_search(hybrid: bool = True, min_top3: float = 0.6,
                            max_queries: int | None = None) -> str:
    """Evaluates search retrieval against gold set.

    Runs in-process (no subprocess / no `python` interpreter assumption) and
    captures stdout so the eval's print() output never corrupts the MCP stdio
    JSON-RPC stream. eval_search calls sys.exit() on a failing threshold, so
    SystemExit is caught and its captured output returned instead."""
    from scripts.eval_search import run_search_evaluation
    buf = io.StringIO()
    try:
        with _route_output(buf):
            run_search_evaluation(hybrid=hybrid, min_top3=min_top3, max_queries=max_queries)
    except SystemExit:
        pass  # threshold/validation failure — message already captured in buf
    except Exception as e:
        return ToolFailure(f"Error: {str(e)}")
    return buf.getvalue().strip() or "No output."

@_protocol_safe
def tool_zurvan_validate_gold() -> str:
    """Validates gold dataset (in-process, stdout captured)."""
    from scripts.eval_search import validate_gold_dataset, DEFAULT_GOLD
    buf = io.StringIO()
    try:
        with _route_output(buf):
            validate_gold_dataset(DEFAULT_GOLD)
    except SystemExit:
        pass
    except Exception as e:
        return ToolFailure(f"Error: {str(e)}")
    return buf.getvalue().strip() or "No output."

@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_remember(type: str, title: str, body: str, tags: List[str]) -> str:
    """Remembers a project note. The `type` label is preserved as the first tag
    so it is not silently discarded (use zurvan_decision_add / zurvan_claim_add /
    zurvan_question_add for those structured node kinds)."""
    tags = list(tags or [])
    if type and type not in tags:
        tags = [type] + tags
    if add_note(title, body, tags):
        return f"Note added successfully ({type}): {title}"
    return ToolFailure("Failed to add note.")

@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_decision_add(title: str, reason: str, status: str, tags: List[str],
                             project: str | None = None) -> str:
    """Manages decisions.

    `project` names the decision's SUBJECT and lands in the `project:` field that
    `public_repo_guard` gates publication on. Left unset it is resolved from the
    working directory, never from whichever workspace is globally selected.
    """
    from scripts.memory import InvalidProjectError, resolve_project, write_decision
    try:
        path = write_decision(title, reason, status, tags, project=project)
    except InvalidProjectError as exc:
        return ToolFailure(f"Error: {exc}")
    if path is None:
        return ToolFailure("Failed to add decision.")
    subject = resolve_project(project)
    message = f"Decision added successfully (project: {subject}): {title}"
    if subject == "unknown":
        # Said in the result, where an MCP caller sees it (stderr does not reach
        # one). Silence here is what sent agents to `sed -i` on 2026-10-01.
        message += ("\nWarning: project stamped \"unknown\" (none was named and the "
                    "server's working directory is in no registered project). Fix it "
                    "inside the ledger: zurvan_decision_set_project(pages=["
                    f"{path!r}], project=\"<slug>\"), and pass project= next time. "
                    "Never edit wiki/decisions directly.")
    return message


@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_decision_set_project(pages: List[str], project: str) -> str:
    """Set the `project:` subject of existing decision pages inside the ledger."""
    from scripts.memory import InvalidProjectError, set_decision_project
    try:
        changed = set_decision_project(pages, project)
    except (InvalidProjectError, ValueError) as exc:
        return ToolFailure(f"Error: {exc} Nothing was written.")
    return "\n".join([f"Set project to {project} on {len(changed)} page(s):"]
                     + [f"- {p}: was {old}" for p, old in changed])

@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_decision_supersede(old: str, new: str, reason: str) -> str:
    """Link a decision as superseded by a newer one inside the ledger (IOU-Z2-2)."""
    from scripts.memory import DecisionRefused, supersede_decision
    try:
        old_p, new_p = supersede_decision(old, new, reason)
    except DecisionRefused as exc:
        return ToolFailure(f"Error: {exc.code}: {exc.detail}")
    from pathlib import Path as _P
    return f"Superseded {_P(old_p).stem} by {_P(new_p).stem}."

CLAIM_SOURCE_ERROR = "Error: Source path fails safety checks (e.g. no absolute paths, no ../, no raw/ without flag)."


@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_claim_add(text: str, source: str, evidence: str, confidence: str, tags: List[str]) -> str:
    """Manages claims."""
    # The claim reads `source` to verify the evidence, so the source is held
    # to the read allow-list: `is_safe_path` alone let a claim copy
    # `.git/config` or a `sources/` document into a readable claim page.
    allow_raw = os.environ.get("ZURVAN_MCP_ALLOW_RAW_READ", "0") == "1"
    if not is_readable_path(source, allow_raw=allow_raw):
        return ToolFailure(CLAIM_SOURCE_ERROR)
    
    ok, refusal = add_claim_detailed(text, source, evidence, confidence, tags)
    if ok:
        return f"Claim added successfully: {text}"
    # Keep the specific refusal reason in the typed failure.
    msg = f"Error: failed to add claim: {refusal}"
    if refusal and refusal.startswith("EVIDENCE_REJECTED"):
        msg += ". Ensure evidence is non-empty and exists verbatim in the source file."
    return ToolFailure(msg)

def _mcp_actor() -> str:
    from scripts import knowledge_revision as kr
    op = kr.active_operation()
    return op.caller if op is not None and op.caller else "mcp:unknown"


def _claim_refusal(exc) -> str:
    return ToolFailure(f"Error: {exc.code}: {exc.detail}".rstrip(": "))


@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_claim_supersede(old_claim_id: str, text: str, source: str, evidence: str,
                                reason: str, valid_from: str | None = None,
                                expected_rev: int | None = None) -> str:
    """Replace a claim with a newer one (Z2). The old claim stays in history."""
    allow_raw = os.environ.get("ZURVAN_MCP_ALLOW_RAW_READ", "0") == "1"
    if not is_readable_path(source, allow_raw=allow_raw):
        return ToolFailure(CLAIM_SOURCE_ERROR)
    from scripts import claim_ledger
    from scripts.claim_store import ClaimRefused
    try:
        new = claim_ledger.supersede(old_claim_id, text=text, source=source, evidence=evidence,
                                     reason=reason, actor=_mcp_actor(), method="agent",
                                     valid_from=valid_from, expected_rev=expected_rev)
    except ClaimRefused as exc:
        return _claim_refusal(exc)
    except ValueError as exc:
        return ToolFailure(f"Error: INVALID: {exc}")
    return f"Claim superseded: {old_claim_id} -> {new}"


@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_claim_retract(claim_id: str, reason: str, basis: List[str],
                              expected_rev: int | None = None) -> str:
    """Withdraw a claim (Z2). It stays in history; it leaves search and context."""
    from scripts import claim_ledger
    from scripts.claim_store import ClaimRefused
    try:
        rev = claim_ledger.retract(claim_id, reason=reason, basis=list(basis or []),
                                   actor=_mcp_actor(), method="agent", expected_rev=expected_rev)
    except ClaimRefused as exc:
        return _claim_refusal(exc)
    except ValueError as exc:
        return ToolFailure(f"Error: INVALID: {exc}")
    return f"Claim retracted: {claim_id} (rev {rev})"


@_protocol_safe
def tool_zurvan_claim_show(claim_id: str, as_of_revision: int | None = None,
                           as_of_date: str | None = None, valid_at: str | None = None) -> str:
    """One claim as JSON, now or as Zurvan believed it at a revision/date (Z2)."""
    import json as _json
    from dataclasses import asdict
    from scripts import claim_ledger
    if as_of_revision is not None:
        state = claim_ledger.as_of_revision(int(as_of_revision)).claims
    elif as_of_date:
        state = claim_ledger.as_of_date(as_of_date).claims
    else:
        state = claim_ledger.current()
    if valid_at:
        state = claim_ledger.valid_at(state, valid_at)
    s = state.get(claim_id)
    if s is None:
        return ToolFailure(f"Error: UNKNOWN_CLAIM: {claim_id}")
    doc = asdict(s)
    # Security review 2026-11-14: the capsule and the selector's prefix/suffix
    # carry text AROUND the quote, and the fingerprint confirms a guessed file.
    # Through MCP they are returned only for a source on the read allow-list;
    # the quote itself (`exact`) is already on the claim page.
    allow_raw = os.environ.get("ZURVAN_MCP_ALLOW_RAW_READ", "0") == "1"
    for ev in doc.get("evidence") or []:
        if is_readable_path(ev.get("source") or "", allow_raw=allow_raw):
            continue
        ev["capsule"] = None
        sel = ev.get("selector") or {}
        quote = sel.get("TextQuoteSelector") or {}
        quote["prefix"] = quote["suffix"] = None
        if isinstance(sel.get("state"), dict):
            sel["state"]["sha256"] = None
            if "region_sha256" in sel["state"]:          # IOU-Z2-4b image region
                sel["state"]["region_sha256"] = None
        ev["redacted"] = "source outside the MCP read allow-list"
    return _json.dumps(doc, sort_keys=True, default=str)


@_protocol_safe
def tool_zurvan_claim_history(claim_id: str) -> str:
    """Every visible revision of a claim as JSON (Z2)."""
    import json as _json
    from scripts import claim_ledger
    hist = claim_ledger.history(claim_id)
    if not hist:
        return ToolFailure(f"Error: UNKNOWN_CLAIM: {claim_id}")
    return _json.dumps(hist, sort_keys=True, default=str)


@_protocol_safe
@enforce_read_only
@mcp_operation
def tool_zurvan_question_add(question: str, reason: str, tags: List[str]) -> str:
    """Manages open questions."""
    if add_question(question, reason, tags):
        return f"Question added successfully: {question}"
    return ToolFailure("Failed to add question.")


@_protocol_safe
def tool_zurvan_status() -> str:
    """One cheap orientation call: corpus size, index freshness, graph size.

    The skill tells agents to check index staleness before trusting search
    results, but that check only existed on the CLI (`zurvan agent prime`), so
    an MCP-only agent had no way to know it was querying a stale index. This
    surfaces it in the protocol the agent is actually speaking.
    """
    import sqlite3

    from scripts.config import PROJECT_ROOT, get_search_db_path

    lines = []
    try:
        from scripts.agent_workflow import _index_staleness
        lines.append(f"Search index: {_index_staleness(db_path=get_search_db_path())}")
    except Exception as e:
        lines.append(f"Search index: staleness unknown ({e})")

    db = str(get_search_db_path())
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
            files = conn.execute("SELECT count(DISTINCT source_path) FROM chunks").fetchone()[0]
            row = conn.execute("SELECT provider, model FROM embeddings LIMIT 1").fetchone()
        finally:
            conn.close()
        lines.append(f"Indexed: {chunks:,} chunks across {files:,} files")
        if row:
            lines.append(f"Embeddings: {row[0]}/{row[1]}")
            if row[0] == "mock":
                lines.append(
                    "WARNING: the index holds MOCK embeddings — semantic search is "
                    "meaningless until it is rebuilt with a real provider."
                )
    except sqlite3.Error:
        lines.append(f"Indexed: no search index at {db} — run `zurvan index search`.")

    try:
        stats = get_stats()
        lines.append(f"Graph: {stats['nodes']:,} nodes / {stats['edges']:,} edges")
    except Exception as e:
        lines.append(f"Graph: unavailable ({e})")

    sources = PROJECT_ROOT / "wiki" / "sources"
    if sources.exists():
        lines.append(f"Source pages: {sum(1 for f in os.listdir(sources) if f.endswith('.md')):,}")

    readonly = os.environ.get("ZURVAN_MCP_READONLY", "1").strip() != "0"
    lines.append(f"Write tools: {'BLOCKED (read-only mode)' if readonly else 'enabled'}")
    return "\n".join(lines)
