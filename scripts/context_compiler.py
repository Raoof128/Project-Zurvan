"""Opt-in Z4 evidence compilation for a single authorized local store.

The planner discovers pages. It cannot supply final evidence by itself. Every
span must still resolve to readable source bytes, and every structured claim
must resolve through the visible ledger. Only the returned evidence string
belongs in the reasoning prompt. Its JSON records are untrusted data.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import threading
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from scripts import claim_ledger, claim_pages, knowledge_revision as ledger
from scripts import request_context as scope
from scripts.direct_resolver import view_for_store
from scripts.hybrid_search import search_hybrid
from scripts.mcp_security import readable_target
from scripts.query_planner import plan_search
from scripts.query_router import route
from scripts.rebuild_search_index import read_index_meta

if TYPE_CHECKING:
    from tokenizers import Tokenizer

_MAX_SOURCE = 8 * 1024 * 1024
_MAX_INPUT = 32 * 1024 * 1024
_MAX_TOKENIZER = 128 * 1024 * 1024
_MAX_QUOTE = 16_384
_RRF_K = 60
_POLICY = "local_spans_v1_rrf60"
_NORMALIZATION = "utf8_universal_newlines_v1"


class CompileError(Exception):
    """Fixed error codes keep private file contents and paths out of errors."""


@dataclass(frozen=True)
class Target:
    model: str
    tokenizer: Path
    context_limit: int
    budget: int
    reserved_system_tokens: int = 0
    reserved_output_tokens: int = 0

    def available(self) -> int:
        values = (
            self.budget,
            self.context_limit,
            self.reserved_system_tokens,
            self.reserved_output_tokens,
        )
        if (
            not isinstance(self.model, str)
            or not self.model.strip()
            or len(self.model) > 256
            or any(type(v) is not int or v < 0 for v in values)
        ):
            raise CompileError("INVALID_TARGET")
        remainder = self.context_limit - self.reserved_system_tokens - self.reserved_output_tokens
        if min(self.budget, remainder) < 1:
            raise CompileError("INVALID_TARGET")
        return min(self.budget, remainder)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_ENCODER_CACHE: tuple[str, Tokenizer] | None = None
_ENCODER_LOCK = threading.Lock()


def _reset_encoder_after_fork() -> None:
    # A thread that held the parser lock in the parent cannot release it here.
    global _ENCODER_CACHE, _ENCODER_LOCK
    _ENCODER_CACHE = None
    _ENCODER_LOCK = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_encoder_after_fork)


def _encoder_for(revision: str, data: bytes) -> Tokenizer:
    """Keep one parsed vocabulary. Never cache a path, pack or count."""
    global _ENCODER_CACHE
    with _ENCODER_LOCK:
        if _ENCODER_CACHE is not None and _ENCODER_CACHE[0] == revision:
            return _ENCODER_CACHE[1]
        try:
            from tokenizers import Tokenizer
        except ImportError:
            raise CompileError("TOKENIZERS_REQUIRED") from None
        try:
            encoder = Tokenizer.from_str(data.decode("utf-8"))
            # Saved truncation silently makes over-budget inputs appear to fit.
            encoder.no_truncation()
            encoder.no_padding()
        except Exception:
            raise CompileError("INVALID_TOKENIZER") from None
        _ENCODER_CACHE = (revision, encoder)
        return encoder


class _Tokenizer:
    """Load trusted local tokenizer data only. No model code or network calls."""

    def __init__(self, path: Path):
        try:
            with open(path, "rb", opener=_nonblocking) as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_TOKENIZER:
                    raise CompileError("INVALID_TOKENIZER")
                data = source.read(info.st_size + 1)
                if len(data) != info.st_size or _identity(os.fstat(source.fileno())) != _identity(
                    info
                ):
                    raise CompileError("INVALID_TOKENIZER")
            self.revision = _digest(data)
            self._encoder = _encoder_for(self.revision, data)
            if _identity(os.stat(path)) != _identity(info):
                raise CompileError("INVALID_TOKENIZER")
        except (OSError, TypeError, ValueError):
            raise CompileError("INVALID_TOKENIZER") from None

    def count(self, text: str) -> int:
        try:
            count = len(self._encoder.encode(text, add_special_tokens=False).ids)
            if text and not count:
                raise CompileError("TOKENIZATION_FAILED")
            return count
        except Exception:
            raise CompileError("TOKENIZATION_FAILED") from None


def _nonblocking(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NONBLOCK)


def _authorize(ctx: scope.RequestContext, project: str) -> None:
    scope.check_scope(ctx)
    if project not in ctx.allowed_projects:
        raise scope.ScopeError("OUT_OF_SCOPE")
    if (
        ctx.allowed_privacy_classes != scope.DEFAULT_PRIVACY
        or ctx.temporal_scope is not None
        or ctx.provenance_scope is not None
    ):
        raise scope.ScopeError("UNSUPPORTED_SCOPE")


def _identity(st: os.stat_result) -> tuple:
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def _generation(root: Path, db: Path) -> tuple:
    """Reject mixed generations, including a replacement at the same revision."""
    current = ledger.current(root)
    if (
        current.state != ledger.CLEAN
        or not current.manifest_digest
        or ledger.mutations_in(ledger.ACTIVE, root)
    ):
        raise CompileError("STORE_NOT_READY")
    identity = _identity(db.stat())
    meta = read_index_meta(db)
    if (
        meta.get("built_from_revision") != str(current.revision)
        or meta.get("built_from_manifest") != current.manifest_digest
        or meta.get("built_from_atomicity") != current.atomicity
    ):
        raise CompileError("STALE_INDEX")
    if identity != _identity(db.stat()):
        raise CompileError("GENERATION_CHANGED")
    return current, identity, meta.get("built_at")


class _Skip(Exception):
    """A single discovered item could not be admitted."""


@dataclass(frozen=True)
class _Document:
    text: str
    digest: str
    identity: tuple


def _read(root: Path, rel: str) -> _Document:
    """Reapply the read allowlist and refuse aliases, links and special files."""
    if (
        not rel
        or "\x00" in rel
        or "\\" in rel
        or ".." in Path(rel).parts
        or Path(rel).is_absolute()
        or Path(rel).as_posix() != rel
        or not rel.endswith(".md")
    ):
        raise _Skip("outside_scope")
    # Resolve each component relative to an already-open directory so a
    # concurrent symlink substitution cannot turn a citation into an escape.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(root, flags | os.O_DIRECTORY)
        try:
            for part in Path(rel).parts[:-1]:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
                os.close(fd)
                fd = child
            with os.fdopen(os.open(Path(rel).name, flags, dir_fd=fd), "rb") as source:
                st = os.fstat(source.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_SOURCE:
                    raise _Skip("unsupported_source")
                if readable_target(rel, root=root) != str(root / rel):
                    raise _Skip("outside_scope")
                raw = source.read(_MAX_SOURCE + 1)
                if len(raw) != st.st_size or _identity(os.fstat(source.fileno())) != _identity(st):
                    raise CompileError("SOURCE_CHANGED")
        finally:
            os.close(fd)
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        return _Document(text, _digest(raw), _identity(st))
    except (OSError, UnicodeError, ValueError):
        raise _Skip("unreadable") from None


@dataclass
class EvidenceCandidate:
    """A source version and its exact locator(s), shared by all routing lanes."""

    project: str
    source_path: str
    sha256: str
    spans: tuple[tuple[int, str], ...]
    claims: dict = field(default_factory=dict)
    ranks: dict[str, int] = field(default_factory=dict)

    @property
    def candidate_id(self) -> str:
        key = [_NORMALIZATION, self.project, self.source_path, self.sha256, self.spans]
        return _digest(_json(key).encode())

    @property
    def fusion_score(self) -> float:
        return sum(1.0 / (_RRF_K + rank) for rank in self.ranks.values())

    def render(self, *, reference: str | None = None) -> str:
        locators = [
            {"start": start, "end": start + len(text), "quote": text} for start, text in self.spans
        ]
        row = {
            "candidate_id": self.candidate_id if reference is None else reference,
            "project": self.project,
            "source_path": self.source_path,
            "sha256": self.sha256,
            **locators[0],
        }
        if len(locators) > 1:
            row["additional_quotes"] = locators[1:]
        if self.claims:
            row["claims"] = [self.claims[key] for key in sorted(self.claims)]
        return _json(row)


class _Sources:
    """Resolve original evidence once per page and recheck it before release."""

    def __init__(self, root: Path, ctx: scope.RequestContext, project: str):
        self.root = root
        self.ctx = ctx
        self.project = project
        self.documents: dict[str, _Document] = {}
        self.total_bytes = 0
        self.claims: dict | None = None
        self.by_path: dict[str, claim_ledger.ClaimState] = {}
        self.verified: set[str] = set()

    def read(self, path: str) -> _Document:
        if path not in self.documents:
            document = _read(self.root, path)
            self.total_bytes += document.identity[-1]
            if self.total_bytes > _MAX_INPUT:
                raise CompileError("SOURCE_BUDGET_EXCEEDED")
            self.documents[path] = document
        return self.documents[path]

    def recheck(self) -> None:
        for rel, doc in self.documents.items():
            path = self.root / rel
            if _identity(path.stat(follow_symlinks=False)) != doc.identity or readable_target(
                rel, root=self.root
            ) != str(path):
                raise CompileError("SOURCE_CHANGED")

    def claim_state(self, path: str) -> claim_ledger.ClaimState:
        if self.claims is None:
            self.claims = claim_ledger.current(self.root)
            self.by_path = {
                claim_pages.page_path(s, self.root).relative_to(self.root).as_posix(): s
                for s in self.claims.values()
            }
        state = self.by_path.get(path)
        if state is None:
            raise _Skip("not_current")
        if state.scope_project and state.scope_project not in self.ctx.allowed_projects:
            raise _Skip("outside_scope")
        if path not in self.verified:
            # A copied page can have a valid self-digest. Bind its identity,
            # status, mutation and body to the current authorized ledger row.
            page = self.read(path)
            expected = claim_pages.render(
                state,
                claim_ledger.history(state.claim_id, self.root),
                claim_pages._superseded_texts(state.claim_id, self.root, self.claims),
                generated_from_mutation=state.mutation_id,
            )
            if page.text != expected:
                raise _Skip("stale")
            self.verified.add(path)
        return state

    def candidate(self, hit: dict) -> EvidenceCandidate:
        path = hit["source_path"]
        if path.startswith("wiki/claims/"):
            return self._structured(path)
        page = self.read(path)
        quote = hit["text"]
        start = page.text.find(quote)
        if not quote.strip() or start < 0:
            raise _Skip("stale")
        if page.text.find(quote, start + 1) >= 0:
            raise _Skip("ambiguous")
        return EvidenceCandidate(self.project, path, page.digest, ((start, quote),))

    def _structured(self, path: str) -> EvidenceCandidate:
        # Rendered claim pages can contain prior claims, withdrawn values,
        # history and editor changes. Never emit their chunk text directly.
        state = self.claim_state(path)
        if state.status not in claim_ledger.CURRENT_STATUSES:
            raise _Skip("not_current")
        if not state.evidence or not state.text or len(state.text) > _MAX_QUOTE:
            raise _Skip("unsupported_claim")

        # Multi-quote revisions are indivisible. Never spend the budget on
        # a conclusion whose second citation was silently trimmed away.
        source = state.evidence[0]["source"]
        if not source or source.startswith("wiki/claims/"):
            raise _Skip("unsupported_source")
        doc = self.read(source)
        spans = set()
        for evidence in state.evidence:
            if evidence["source"] != source or evidence["reader"] != "utf8":
                raise _Skip("unsupported_source")
            selector = evidence["selector"] or {}
            exact = selector.get("TextQuoteSelector", {}).get("exact")
            pos = selector.get("TextPositionSelector", {})
            start, end = pos.get("start"), pos.get("end")
            if (
                selector.get("state", {}).get("sha256") != doc.digest
                or not exact
                or len(exact) > _MAX_QUOTE
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(doc.text)
                or doc.text[start:end] != exact
            ):
                raise _Skip("stale")
            spans.add((start, exact))
        claim = {
            "claim_id": state.claim_id,
            "rev": state.rev,
            "status": state.status,
            "page": path,
            "text": state.text,
            "confidence": state.confidence,
            "valid_from": state.valid_from,
            "valid_until": state.valid_until,
        }
        return EvidenceCandidate(
            self.project, source, doc.digest, tuple(sorted(spans)), {state.claim_id: claim}
        )


def _claim_result(plan, sources: _Sources) -> tuple:
    # Resolve every requested key before publishing even a lifecycle status.
    # Missing, forged and inaccessible keys share one outward response.
    missing = replace(plan, status="not_found", claim_status=None)
    keys = set(plan.route.keys)
    matched = set()
    pages = {}
    for path in plan.resolution.pages:
        try:
            state = sources.claim_state(path)
        except _Skip:
            return missing, {}
        aliases = keys.intersection((state.claim_id, state.legacy_id))
        if not aliases or matched.intersection(aliases):
            return missing, {}
        matched.update(aliases)
        pages[path] = state.status
    if matched != keys or not pages:
        return missing, {}
    for status in pages.values():
        if status not in claim_ledger.CURRENT_STATUSES:
            return replace(plan, status="not_current", claim_status=status), {}
    hits = [row for row in plan.results if row.get("tier") == "T0" and row["source_path"] in pages]
    return replace(plan, claim_status=next(iter(pages.values()))), {"resolver": hits}


def _discover(ctx, view, query: str, limit: int, sources: _Sources) -> tuple:
    # Retain the hybrid shortlist's original scores, including entries that
    # also landed in T0 or T1 and were deduplicated by the planner.
    shortlist = []
    direct_claim = route(query).key_kind == "claim"

    def hybrid(q, n):
        if direct_claim:
            # No semantic neighbor can stand in for a supplied claim key.
            return []
        rows = search_hybrid(q, n, db_path=str(view.index_path), hide_root=view.root)
        shortlist.extend(rows)
        return rows

    plan = plan_search(ctx, query, view=view, limit=limit, hybrid_fn=hybrid)
    if direct_claim:
        return _claim_result(plan, sources)
    lanes = {"resolver": [], "literal": []}
    if plan.status in {"not_current", "not_found", "unsupported"}:
        return plan, lanes
    for hit in plan.results:
        if hit.get("tier") == "T0":
            lanes["resolver"].append(hit)
        elif hit.get("tier") == "T1":
            lanes["literal"].append(hit)

    # An explicit claim/decision answer must never be replaced by a similar
    # page retrieved from the rest of the store, even on an index miss.
    if plan.route.query_class == "exact_identifier":
        return plan, {"resolver": lanes["resolver"]}
    for name, score in (("lexical", "keyword_score"), ("dense", "semantic_score")):
        lanes[name] = sorted(
            (row for row in shortlist if name == "dense" or row[score] > 0),
            key=lambda row: (-row[score], row["chunk_id"]),
        )
    return plan, lanes


def _normalize(lanes: dict, sources: _Sources, skipped: Counter) -> list[EvidenceCandidate]:
    candidates = {}
    for lane, rows in lanes.items():
        for rank, hit in enumerate(rows, 1):
            try:
                item = sources.candidate(hit)
            except _Skip as exclusion:
                skipped[str(exclusion)] += 1
                continue
            key = item.candidate_id
            if key in candidates:
                skipped["duplicate"] += 1
                candidates[key].claims.update(item.claims)
            else:
                candidates[key] = item
            # One vote per lane, even for ten hits on the same claim page.
            candidates[key].ranks.setdefault(lane, rank)
    return sorted(
        candidates.values(),
        key=lambda item: (
            "resolver" not in item.ranks,
            -item.fusion_score,
            not item.claims,
            item.candidate_id,
        ),
    )


def _select(
    candidates: list[EvidenceCandidate],
    ctx: scope.RequestContext,
    tokenizer: _Tokenizer,
    available: int,
    max_per_source: int,
    skipped: Counter,
    compact_ids: bool,
) -> tuple:
    evidence = ""
    tokens = 0
    selected = {}
    identities = set()
    used = Counter()
    covered = {}
    # Give distinct sources one opportunity before spending tokens on
    # additional quotes from the same page. Skipped large rows cost nothing.
    for more in (False, True):
        for item in candidates:
            identity = item.candidate_id
            if identity in identities or (not more and used[item.source_path]):
                continue
            _authorize(ctx, item.project)
            if used[item.source_path] >= max_per_source:
                skipped["source_limit"] += 1
                continue
            previous = covered.setdefault(item.source_path, [])
            if any(
                start < b and a < start + len(text)
                for start, text in item.spans
                for a, b in previous
            ):
                skipped["overlap"] += 1
                continue
            # A local handle names the next admitted item. A rejected item
            # cannot create holes or change the identity used for fusion.
            ref = f"E{len(selected) + 1}" if compact_ids else identity
            proposed = (evidence[:-1] + "," if evidence else "[") + item.render(reference=ref) + "]"
            count = tokenizer.count(proposed)
            if count > available:
                if more:
                    skipped["budget"] += 1
                continue
            evidence, tokens = proposed, count
            used[item.source_path] += 1
            previous.extend((start, start + len(text)) for start, text in item.spans)
            identities.add(identity)
            selected[ref] = {
                "ranks": item.ranks,
                "rrf": item.fusion_score,
            }
            if compact_ids:
                selected[ref]["canonical_id"] = identity
    return evidence, tokens, selected


def compile_pack(
    ctx: scope.RequestContext,
    query: str,
    target: Target,
    *,
    root: Path | None = None,
    limit: int = 10,
    max_per_source: int = 2,
    compact_ids: bool = False,
) -> dict:
    """Compile a current, store-scoped pack. Unavailable evidence stays explicit."""
    available = target.available()
    if (
        not isinstance(query, str)
        or not query.strip()
        or len(query) > 2048
        or type(limit) is not int
        or not 1 <= limit <= 50
        or type(max_per_source) is not int
        or not 1 <= max_per_source <= 50
        or type(compact_ids) is not bool
    ):
        raise CompileError("INVALID_REQUEST")
    project = scope.home_project(root)
    _authorize(ctx, project)
    handle = scope.open_store(ctx, project, root)
    view = view_for_store(handle)
    db = view.index_path
    # The hybrid reader interpolates a SQLite URI. Refuse URI metacharacters
    # and cross-store overrides instead of falling back to a different index.
    if (
        db.parent != view.root / "data"
        or db.resolve() != db
        or any(char in str(db) for char in "?#%")
    ):
        raise CompileError("UNSUPPORTED_INDEX")
    tokenizer = _Tokenizer(target.tokenizer)
    try:
        generation = _generation(view.root, db)
        sources = _Sources(view.root, ctx, project)
        plan, lanes = _discover(ctx, view, query, limit, sources)
        skipped = Counter()
        candidates = _normalize(lanes, sources, skipped)
        evidence, tokens, selected = _select(
            candidates,
            ctx,
            tokenizer,
            available,
            max_per_source,
            skipped,
            compact_ids,
        )
        sources.recheck()
        if _generation(view.root, db) != generation:
            raise CompileError("GENERATION_CHANGED")
    except (OSError, sqlite3.Error, ledger.LedgerError):
        raise CompileError("STORE_UNAVAILABLE") from None

    status = plan.status
    if status == "ok" and not evidence:
        status = "insufficient_evidence"
    return {
        "status": status,
        "claim_status": plan.claim_status,
        "revision": generation[0].revision,
        "index_built_at": generation[2],
        "model": target.model,
        "tokenizer_sha256": tokenizer.revision,
        "evidence_budget_tokens": available,
        "evidence_tokens": tokens,
        "evidence": evidence,
        "trace": {
            "policy": _POLICY,
            "normalization": _NORMALIZATION,
            "citation_format": "pack_local_v1" if compact_ids else "sha256",
            "query_id": _digest(query.encode()),
            "request_context_hash": ctx.digest(),
            "route": plan.route.query_class,
            "planner_policy": plan.policy_id,
            "selected": selected,
            "excluded": dict(skipped),
        },
    }
