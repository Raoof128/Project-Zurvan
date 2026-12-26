#!/usr/bin/env python3
"""Z2 claim ledger: writes (add, supersede, retract, revise) and the bitemporal
views (current, as-of revision, as-of date, valid-at, history). Spec §7.1-7.3.

Visibility. A revision row is part of knowledge only once the knowledge
operation that wrote it committed (or was reconciled): `kr.belief_revisions()`
maps those mutations to the revision at which they became knowledge. Rows of
ACTIVE, ABORTED or ORPHANED mutations are invisible to every read, except that
an operation sees its own rows while it runs. The claims transaction commits
before the knowledge operation does, so "highest rev" alone would show an
aborted write as current.

Every write runs inside a knowledge operation, holds the claims lock until that
operation ends, and plans/completes `data/claims.sqlite` through the ledger.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from scripts import claim_evidence as ce
from scripts import claim_store as cs
from scripts import knowledge_revision as kr

CURRENT_STATUSES = ("asserted", "supported", "contested", "unknown")


@dataclass
class ClaimState:
    claim_id: str
    rev: int
    status: str
    text: str | None
    confidence: str | None
    basis: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    valid_from: str | None = None
    valid_until: str | None = None
    evidence: list = field(default_factory=list)
    legacy_id: str | None = None
    scope_project: str | None = None
    claim_type: str | None = None
    mutation_id: str | None = None
    subject: str | None = None          # IOU-Z2-1: ent:<slug>
    predicate: str | None = None        # IOU-Z2-1: claim_predicates.json
    object: dict | None = None          # IOU-Z2-1: {"entity"|"value"(+"unit")|"date": ...}


@dataclass
class BeliefState:
    revision: int | None
    pre_ledger: bool
    claims: dict


# ----------------------------------------------------------------- validation

def _check_time(name, value):
    if value is None:
        return
    from datetime import datetime
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{name} must be an ISO-8601 date or date-time, got {value!r}") from None


def _check_project(project):
    if project is None:
        return
    from scripts.project_registry import is_safe_slug
    if not is_safe_slug(project):
        raise ValueError(f"project {project!r} is not a valid slug (lowercase letters, digits, - _)")


def _check_vocab(confidence=None, basis=None, method=None):
    if confidence is not None and confidence not in cs.CONFIDENCE:
        raise ValueError(f"confidence must be one of {cs.CONFIDENCE}, got {confidence!r}")
    for b in basis or ():
        if b not in cs.BASIS:
            raise ValueError(f"confidence basis {b!r} is not in {cs.BASIS}")
    if method is not None and method not in cs.METHODS:
        raise ValueError(f"method must be one of {cs.METHODS}, got {method!r}")


def _require_reason(reason):
    if reason is None or not str(reason).strip():
        raise cs.ClaimRefused("REASON_REQUIRED", "supersede, retract and revise need a reason")


# ----------------------------------------------------------------- write session

class _Session:
    """One claims transaction inside the active knowledge operation."""

    def __init__(self, root, migrating=False):
        root = kr.ks.store_root(root)        # None -> ZURVAN_ROOT / repo root, once
        self.root = root
        kr.require_active_operation("a claim write", root)
        try:
            suspect = kr.current(root).state == kr.SUSPECT
        except kr.LedgerError:
            suspect = False
        if suspect:
            # Final review 2026-11-14 (I4): a write between a crash and its
            # reconcile could be ordered before the crashed write once that is
            # accepted, silently reverting it. Reconcile first.
            raise cs.ClaimRefused("CLAIMS_STORE_SUSPECT",
                                  "the store is SUSPECT; run `zurvan knowledge reconcile` first")
        if not migrating:
            cs.require_migrated(root)
        cs.acquire_for_operation(root)
        self.path = cs.db_path(root)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ticket = None
        self.mutation_id = None
        # Never CREATE the store before the write is planned: a file that appears
        # outside a planned write is an unmanaged edit, and the next operation
        # would mint an EXTERNAL_OBSERVED revision for it (found by
        # tests/test_mcp_bridge.py on a fresh store).
        self.conn = cs.connect(root) if self.path.exists() else None

    def plan(self) -> str:
        """Record the intent to write - only after every refusal check has passed,
        so a refused write leaves no planned path and mints no revision."""
        if self.ticket is None:
            self.ticket = kr.plan_write(self.path, self.root)
            self.mutation_id = kr.active_operation().mutation_id
            if self.conn is None:
                self.conn = cs.connect(self.root)
                self.conn.execute("BEGIN IMMEDIATE")
        return self.mutation_id

    def latest(self, claim_id):
        """The claim's latest visible revision row, or None (also on a fresh store)."""
        if self.conn is None:
            return None
        self.conn.row_factory = cs.sqlite3.Row
        try:
            return _latest_row(self.conn, claim_id, _visible_map(self.root))
        finally:
            self.conn.row_factory = None

    def __enter__(self):
        if self.conn is not None:
            self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.conn is None:
            return False
        try:
            if exc_type is None:
                self.conn.execute("COMMIT")
            else:
                self.conn.execute("ROLLBACK")
        finally:
            self.conn.close()
        if exc_type is None and self.ticket is not None:
            kr.complete_write(self.ticket, self.path, self.root)
        return False


def _visible_map(root, include_own=True) -> dict:
    vis = kr.belief_revisions(root)
    op = kr.active_operation()
    if include_own and op is not None and op.mutation_id and op.root == kr.ks.store_root(root):
        vis = dict(vis)
        vis[op.mutation_id] = float("inf")          # own rows: newer than any revision
    return vis


def _latest_row(conn, claim_id, vis):
    rows = conn.execute("SELECT * FROM revisions WHERE claim_id = ? ORDER BY rev",
                        (claim_id,)).fetchall()
    rows = [r for r in rows if r["mutation_id"] in vis]
    return rows[-1] if rows else None


def _anchor(root, source, quote, reader):
    return ce.anchor(source, quote, _reader_for(source, reader), root, cs._now())


def _reader_for(source, reader):
    """IOU-Z2-4: a PDF cited with the default reader is read page by page."""
    if reader == "utf8" and str(source).lower().endswith(".pdf"):
        return ce.PDF_READER
    return reader


def _store_evidence(conn, source, a, reader, location_hint=None):
    reader = _reader_for(source, reader)
    capsule = a.get("capsule")
    return {"source_ref_cid": cs.put_content(conn, "source_ref", source),
            "locator_kind": "media_region" if reader == ce.IMAGE_READER else "text_quote",
            "selector_cid": cs.put_content(conn, "selector",
                                           json.dumps(a["selector"], sort_keys=True)),
            "capsule_cid": cs.put_content(conn, "capsule", capsule) if capsule is not None else None,
            "location_hint_cid": (cs.put_content(conn, "location_hint", location_hint)
                                  if location_hint else None),
            "reader": reader}


def _carry(prev) -> dict:
    """The fields a new revision inherits from the previous one."""
    keys = ("text_cid", "confidence", "confidence_basis", "valid_from", "valid_until",
            "valid_time_basis", "tags_cid", "claim_type", "extraction_key_cid",
            "subject_id", "predicate_id", "object_json")
    return {k: prev[k] for k in keys}


def _next(s, claim_id, *, event, status, actor, method, reason, expected_rev, **changes):
    prev = s.latest(claim_id)
    if prev is None:
        raise cs.ClaimRefused("UNKNOWN_CLAIM", claim_id)
    _refuse_if_erased(prev, claim_id)
    if expected_rev is not None and int(expected_rev) != prev["rev"]:
        raise cs.ClaimRefused("CLAIM_CONFLICT",
                              f"{claim_id} is at rev {prev['rev']}, expected {expected_rev}")
    s.plan()
    row = _carry(prev)
    row.update({k: v for k, v in changes.items() if v is not None})
    if "text" in row:
        row["text_cid"] = cs.put_content(s.conn, "text", row.pop("text"))
    if "tags" in row:
        row["tags_cid"] = cs.put_content(s.conn, "tags", json.dumps(list(row.pop("tags"))))
    if "triple" in row:
        row.update(_spo_columns(s.conn, row.pop("triple")))
    if "anchored" in row:
        src, a, rdr = row.pop("anchored")
        row["evidence"] = [_store_evidence(s.conn, src, a, rdr)]
    row.update(claim_id=claim_id, event=event, status=status, actor=actor, method=method,
               mutation_id=s.mutation_id,
               reason_cid=cs.put_content(s.conn, "reason", reason) if reason else None)
    if row.get("valid_from") and changes.get("valid_from"):
        row["valid_time_basis"] = "stated"
    return cs.append_revision(s.conn, row)


def _refuse_if_erased(row, claim_id):
    """Erasure is terminal (final review 2026-11-14): no event may follow it."""
    if row["status"] == "erased":
        raise cs.ClaimRefused("CLAIM_ERASED", f"{claim_id} was erased; erasure is final")


def _refuse_if_ended(s, row, claim_id, *, allow=()):
    """A correction targets a claim that has not already been ended by one
    (RTBench finding, Raouf 2026-11-15). Superseding a superseded claim forked the
    chain into two current successors; superseding a retracted one overwrote the
    retraction; retracting a retracted one minted an empty revision. `allow` keeps
    the deliberate case: retracting a superseded claim ("replaced, and later found
    never to have been true")."""
    status = row["status"]
    if status not in ("superseded", "retracted") or status in allow:
        return
    detail = f"{claim_id} is {status}, not current"
    if status == "superseded":
        heads = [r[0] for r in s.conn.execute(
            "SELECT from_claim FROM relations WHERE to_claim = ? AND kind = 'supersedes'",
            (claim_id,))]
        if heads:
            detail += f"; it was superseded by {', '.join(heads)} (correct that claim instead)"
    else:
        detail += "; record a new value with `claim add`"
    raise cs.ClaimRefused("CLAIM_NOT_CURRENT", detail)


# ----------------------------------------------------------------- pages

def _refuse_if_edited(claim_id, root):
    from scripts import claim_pages
    if claim_pages.has_unadopted_edit(claim_id, root):
        raise cs.ClaimRefused("CLAIM_CONFLICT",
                              f"{claim_id}: its page has unadopted edits "
                              "(`zurvan claim adopt` or `claim regenerate --force`)")


def _successors(root, claim_id) -> list:
    """Claims that superseded `claim_id`; their pages quote its text."""
    conn = _connect_ro(root)
    if conn is None:
        return []
    try:
        return [r[0] for r in conn.execute(
            "SELECT from_claim FROM relations WHERE to_claim = ? AND kind = 'supersedes'",
            (claim_id,))]
    finally:
        conn.close()


def _refresh_successor_pages(root, claim_id):
    """Regenerate the pages that quote `claim_id`, never over a hand edit."""
    from scripts import claim_pages
    now = current(root)
    for cid in _successors(root, claim_id):
        if cid in now and not claim_pages.has_unadopted_edit(cid, root, now):
            claim_pages.write_page(cid, root, force=True, now=now)


def _write_pages(root, *claim_ids):
    from scripts import claim_pages
    now = current(root) if claim_ids else {}
    for cid in claim_ids:
        claim_pages.write_page(cid, root, force=True, now=now)


# ----------------------------------------------------------------- writes

def add(text, source, evidence, *, confidence, basis=(), tags=(), valid_from=None,
        valid_until=None, project=None, actor, method, reader="utf8", claim_type=None,
        extraction_key=None, legacy_id=None, observed_at_legacy=None,
        observed_at_legacy_source=None, location_hint=None, status="asserted",
        extra_evidence=(), root=None, _migrating=False, _unanchored=False,
        _normalised=False, spo=None, region=None) -> str:
    _check_vocab(confidence, basis, method)
    _check_region(evidence, region, extra_evidence)
    triple = _spo(spo)
    _check_time("valid_from", valid_from)
    _check_time("valid_until", valid_until)
    _check_project(project)
    with _Session(root, _migrating) as s:
        claim_id = _add_in(s, text, source, evidence, confidence=confidence, basis=basis,
                       tags=tags, valid_from=valid_from, valid_until=valid_until,
                       project=project, actor=actor, method=method, reader=reader,
                       claim_type=claim_type, extraction_key=extraction_key,
                       legacy_id=legacy_id, observed_at_legacy=observed_at_legacy,
                       observed_at_legacy_source=observed_at_legacy_source,
                       location_hint=location_hint, status=status,
                       extra_evidence=extra_evidence, unanchored=_unanchored,
                       normalised=_normalised, triple=triple, region=region)
    # A new assertion has no supersession links. Editing or superseding a
    # claim still needs the related states in _write_pages for its citations.
    from scripts import claim_pages
    claim_pages.write_page(claim_id, root, force=True, now=current(root, claim_id=claim_id))
    return claim_id


def _check_region(evidence, region, extra_evidence=()):
    """IOU-Z2-4b: a claim cites a quote OR an image region, never both, never neither."""
    if region is not None and (evidence is not None or extra_evidence):
        raise ValueError("cite a quote (evidence) or an image region, not both")


def _spo(spo):
    """Validate a (subject, predicate, object) triple before anything is written."""
    if spo is None:
        return None
    from scripts.claim_spo import normalise
    return normalise(*spo)


def _add_in(s, text, source, evidence, *, confidence, basis, tags, valid_from, valid_until,
            project, actor, method, reader, claim_type, extraction_key, legacy_id,
            observed_at_legacy, observed_at_legacy_source, location_hint, status,
            relations=None, extra_evidence=(), unanchored=False, normalised=False,
            triple=None, region=None) -> str:
    quotes = ([(evidence, location_hint)] if evidence is not None else []) + list(extra_evidence)
    if region is not None:
        reader = ce.IMAGE_READER
        anchored = [(ce.anchor_region(source, region, s.root, cs._now()), location_hint)]
    elif unanchored:
        # Migration only: a legacy quote whose source is gone or changed keeps its
        # provenance (source + quote) without a fingerprint it never had.
        anchored = [({"selector": {"TextQuoteSelector": {"exact": q, "prefix": "", "suffix": ""},
                                   "TextPositionSelector": {"start": None, "end": None},
                                   "state": {"sha256": None, "bytes": None,
                                             "captured_at": cs._now()}},
                      "capsule": None}, loc) for q, loc in quotes]
    elif normalised:
        # Migration only: a legacy quote that matches its source only after
        # whitespace normalisation (spec §7.4 `moved_normalised`).
        anchored = [(ce.anchor_normalised(source, q, reader, s.root, cs._now()), loc)
                    for q, loc in quotes]
    else:
        anchored = [(_anchor(s.root, source, q, reader), loc) for q, loc in quotes]
    s.plan()
    ev_rows = [_store_evidence(s.conn, source, a, reader, loc) for a, loc in anchored]
    claim_id = cs.new_claim_id()
    cs.insert_claim(s.conn, claim_id, s.mutation_id, legacy_id=legacy_id, scope_project=project)
    cs.append_revision(s.conn, {
        "claim_id": claim_id, "event": "assert", "status": status,
        "text_cid": cs.put_content(s.conn, "text", text), "confidence": confidence,
        "confidence_basis": list(basis), "valid_from": valid_from, "valid_until": valid_until,
        "valid_time_basis": "stated" if valid_from else "unknown", "actor": actor,
        "method": method, "mutation_id": s.mutation_id, "tags": list(tags or ()),
        "claim_type": claim_type, "extraction_key": extraction_key,
        "observed_at_legacy": observed_at_legacy,
        "observed_at_legacy_source": observed_at_legacy_source,
        "evidence": ev_rows, "relations": relations or [],
        **(_spo_columns(s.conn, triple) if triple else {})})
    return claim_id


def _spo_columns(conn, triple) -> dict:
    """The revision columns for a triple. The subject and the object can be personal
    data, so (final review 2026-11-15, C1) they are stored as CONTENT and the columns
    `subject_id` / `object_json` hold their cids: `erase` blanks them like the text.
    The predicate is vocabulary and stays inline."""
    return {"subject_id": cs.put_content(conn, "spo_subject", triple[0]),
            "predicate_id": triple[1],
            "object_json": cs.put_content(conn, "spo_object", triple[2])}


def _spo_values(conn, row) -> tuple:
    """(subject, predicate, object) of a revision row; all None if unset or erased."""
    if not row["predicate_id"]:
        return None, None, None
    subj = cs.get_content(conn, row["subject_id"])
    obj = cs.get_content(conn, row["object_json"])
    if subj is None or obj is None:
        return None, None, None
    return subj, row["predicate_id"], json.loads(obj)


def supersede(old_id, *, text, source, evidence, reason, actor, method, valid_from=None,
              expected_rev=None, confidence="high", basis=(), tags=None, reader="utf8",
              root=None, spo=None, region=None) -> str:
    _require_reason(reason)
    _check_region(evidence, region)
    triple = _spo(spo)
    _check_vocab(confidence, basis, method)
    _check_time("valid_from", valid_from)
    _refuse_if_edited(old_id, root)
    with _Session(root) as s:
        prev = s.latest(old_id)
        if prev is None:
            raise cs.ClaimRefused("UNKNOWN_CLAIM", old_id)
        _refuse_if_erased(prev, old_id)
        _refuse_if_ended(s, prev, old_id)
        if expected_rev is not None and int(expected_rev) != prev["rev"]:
            raise cs.ClaimRefused("CLAIM_CONFLICT",
                                  f"{old_id} is at rev {prev['rev']}, expected {expected_rev}")
        if tags is None:
            tags = json.loads(cs.get_content(s.conn, prev["tags_cid"]) or "[]")
        new_id = _add_in(s, text, source, evidence, confidence=confidence, basis=basis,
                         tags=tags, valid_from=valid_from, valid_until=None, project=None,
                         actor=actor, method=method, reader=reader, claim_type=None,
                         extraction_key=None, legacy_id=None, observed_at_legacy=None,
                         observed_at_legacy_source=None, location_hint=None,
                         status="asserted", triple=triple, region=region)
        s.conn.execute("UPDATE claims SET scope_project = (SELECT scope_project FROM claims"
                       " WHERE claim_id = ?) WHERE claim_id = ?", (old_id, new_id))
        _next(s, old_id, event="supersede", status="superseded", actor=actor, method=method,
              reason=reason, expected_rev=None, valid_until=valid_from,
              relations=[{"from_claim": new_id, "to_claim": old_id, "kind": "supersedes"}])
    _write_pages(root, new_id, old_id)
    return new_id


def retract(claim_id, *, reason, basis, actor, method, expected_rev=None, root=None) -> int:
    _require_reason(reason)
    _check_vocab(None, basis, method)
    _refuse_if_edited(claim_id, root)
    with _Session(root) as s:
        # The basis says why it was WITHDRAWN; confidence_basis says why it was
        # believed, so it stays, and the retraction basis goes in the reason.
        why = f"{reason} (retraction basis: {', '.join(basis)})" if basis else reason
        prev = s.latest(claim_id)
        if prev is not None and prev["status"] != "erased":
            _refuse_if_ended(s, prev, claim_id, allow=("superseded",))
        rev = _next(s, claim_id, event="retract", status="retracted", actor=actor,
                    method=method, reason=why, expected_rev=expected_rev)["rev"]
    _write_pages(root, claim_id)
    _refresh_successor_pages(root, claim_id)
    return rev


def revise(claim_id, *, reason, actor, method, expected_rev=None, text=None, confidence=None,
           basis=None, tags=None, valid_from=None, valid_until=None, source=None,
           evidence=None, reader="utf8", root=None, _adopting=False, spo=None) -> int:
    _require_reason(reason)
    triple = _spo(spo)
    _check_vocab(confidence, basis, method)
    _check_time("valid_from", valid_from)
    _check_time("valid_until", valid_until)
    if not _adopting:
        _refuse_if_edited(claim_id, root)
    with _Session(root) as s:
        changes = {"confidence": confidence, "valid_from": valid_from,
                   "valid_until": valid_until, "text": text, "tags": tags,
                   "confidence_basis": json.dumps(list(basis)) if basis is not None else None}
        if triple:
            changes["triple"] = triple
        if evidence is not None:
            changes["anchored"] = (source, _anchor(s.root, source, evidence, reader), reader)
        status = s.latest(claim_id)
        if status is None:
            raise cs.ClaimRefused("UNKNOWN_CLAIM", claim_id)
        _refuse_if_erased(status, claim_id)
        new_status = status["status"]
        if new_status == "orphaned":
            # Anti-goal (spec §4): an orphaned claim returns only on evidence that
            # re-resolves, never by assertion.
            if evidence is None:
                raise cs.ClaimRefused("RESTORE_REFUSED",
                                      f"{claim_id} is orphaned; attach new evidence "
                                      "(--source/--evidence) or let `claim verify --apply` "
                                      "restore it when its evidence resolves again")
            new_status = "asserted"
        rev = _next(s, claim_id, event="revise", status=new_status, actor=actor,
                    method=method, reason=reason, expected_rev=expected_rev,
                    **changes)["rev"]
    _write_pages(root, claim_id)
    return rev


# ----------------------------------------------------------------- views

def find_by_extraction_key(key: str, root=None):
    """The current state of the claim an extraction created under `key`, or None."""
    conn = _connect_ro(root)
    if conn is None:
        return None
    try:
        ids = {r[0] for r in conn.execute(
            "SELECT DISTINCT r.claim_id FROM revisions r JOIN content c"
            " ON c.cid = r.extraction_key_cid WHERE c.body = ?", (key,))}
    finally:
        conn.close()
    now = current(root)
    found = [now[i] for i in sorted(ids) if i in now]
    return found[0] if found else None


def _connect_ro(root):
    try:
        conn = cs.connect(root, readonly=True)
    except cs.sqlite3.OperationalError:
        return None
    conn.row_factory = cs.sqlite3.Row
    return conn


def _state(conn, row, rows_by_claim) -> ClaimState:
    claim = conn.execute("SELECT legacy_id, scope_project FROM claims WHERE claim_id = ?",
                         (row["claim_id"],)).fetchone()
    evidence = []
    for r in reversed(rows_by_claim):                 # newest visible rev <= row with evidence
        if r["rev"] > row["rev"]:
            continue
        ev = conn.execute("SELECT * FROM evidence WHERE claim_id = ? AND rev = ?"
                          " ORDER BY evidence_id", (r["claim_id"], r["rev"])).fetchall()
        if ev:
            for e in ev:
                sel = cs.get_content(conn, e["selector_cid"])
                evidence.append({"source": cs.get_content(conn, e["source_ref_cid"]),
                                 "selector": json.loads(sel) if sel else None,
                                 "capsule": cs.get_content(conn, e["capsule_cid"]),
                                 "location_hint": cs.get_content(conn, e["location_hint_cid"]),
                                 "reader": e["reader"], "locator_kind": e["locator_kind"]})
            break
    tags = cs.get_content(conn, row["tags_cid"])
    return ClaimState(claim_id=row["claim_id"], rev=row["rev"], status=row["status"],
                      text=cs.get_content(conn, row["text_cid"]),
                      confidence=row["confidence"],
                      basis=json.loads(row["confidence_basis"] or "[]"),
                      tags=json.loads(tags) if tags else [],
                      valid_from=row["valid_from"], valid_until=row["valid_until"],
                      evidence=evidence, legacy_id=claim["legacy_id"],
                      scope_project=claim["scope_project"], claim_type=row["claim_type"],
                      mutation_id=row["mutation_id"],
                      **dict(zip(("subject", "predicate", "object"), _spo_values(conn, row))))


def _belief(root, vis, upto, *, only_claim=None) -> dict:
    conn = _connect_ro(root)
    if conn is None:
        return {}
    try:
        return _belief_conn(conn, vis, upto, only_claim=only_claim)
    finally:
        conn.close()


def _belief_conn(conn, vis, upto, *, only_claim=None) -> dict:
    # Select the claim, never just its latest row. A newer mutation can be
    # invisible and a visible revision can inherit evidence from older ones.
    if only_claim is None:
        revisions = conn.execute("SELECT * FROM revisions ORDER BY claim_id, rev")
    else:
        revisions = conn.execute(
            "SELECT * FROM revisions WHERE claim_id = ? ORDER BY rev", (only_claim,)
        )
    by_claim = {}
    for r in revisions:
        b = vis.get(r["mutation_id"])
        if b is not None and b <= upto:
            by_claim.setdefault(r["claim_id"], []).append(r)
    out = {}
    for claim_id, rows in by_claim.items():
        # Spec §7.1: a claim's current state is its highest VISIBLE rev. Writes
        # are serialised and refused while SUSPECT, so rev order is commit order.
        best = max(rows, key=lambda r: r["rev"])
        out[claim_id] = _state(conn, best, rows)
    return out


def current(root=None, *, claim_id: str | None = None) -> dict:
    """Visible ledger states, optionally restricted to one exact claim ID."""
    return _belief(root, _visible_map(root), float("inf"), only_claim=claim_id)


def _first_belief(root, vis):
    conn = _connect_ro(root)
    if conn is None:
        return None
    try:
        revs = [vis[m] for (m,) in conn.execute("SELECT DISTINCT mutation_id FROM revisions")
                if m in vis]
    finally:
        conn.close()
    return min(revs) if revs else None


def as_of_revision(R: int, root=None) -> BeliefState:
    vis = kr.belief_revisions(root)
    first = _first_belief(root, vis)
    if first is None or R < first:
        return BeliefState(revision=R, pre_ledger=True, claims={})
    return BeliefState(revision=R, pre_ledger=False, claims=_belief(root, vis, R))


def as_of_date(iso: str, root=None) -> BeliefState:
    R = kr.revision_at(iso, root)
    if R is None:
        return BeliefState(revision=None, pre_ledger=True, claims={})
    return as_of_revision(R, root)


def valid_at(state: dict, iso: str) -> dict:
    """Claims true at `iso` in the world. A claim with unknown valid time is kept:
    absence of a stated interval is not evidence that it was false."""
    out = {}
    for claim_id, s in state.items():
        if s.valid_from is not None and iso < s.valid_from:
            continue
        if s.valid_until is not None and iso >= s.valid_until:
            continue
        out[claim_id] = s
    return out


def history(claim_id, root=None) -> list:
    vis = _visible_map(root)
    conn = _connect_ro(root)
    if conn is None:
        return []
    try:
        out = []
        for r in conn.execute("SELECT * FROM revisions WHERE claim_id = ? ORDER BY rev",
                              (claim_id,)):
            if r["mutation_id"] not in vis:
                continue
            b = vis[r["mutation_id"]]
            out.append({"rev": r["rev"], "event": r["event"], "status": r["status"],
                        "actor": r["actor"], "method": r["method"],
                        "reason": cs.get_content(conn, r["reason_cid"]),
                        "recorded_at": r["recorded_at"],
                        "belief_revision": None if b == float("inf") else b,
                        "mutation_id": r["mutation_id"],
                        **dict(zip(("subject", "predicate", "object"), _spo_values(conn, r)))})
        return out
    finally:
        conn.close()


# ----------------------------------------------------------------- erasure (spec §7.7)

ERASE_REASONS = ("client_request", "personal_data", "legal", "owner_request")
ERASE_BOUND = ("erasure removes the claim from the live store and its derived views; copies "
               "outside the live store are listed, not guaranteed removed; deleted "
               "rollback-journal and freed filesystem blocks are not overwritten.")


ERASED_KEY = "erased:"


def source_has_erased_claim(file_sha: str, root=None) -> bool:
    """True if a claim extracted from the file with this sha256 was erased."""
    conn = _connect_ro(root)
    if conn is None:
        return False
    try:
        return conn.execute("SELECT 1 FROM content WHERE kind = 'extraction_key' AND body = ?",
                            (ERASED_KEY + file_sha,)).fetchone() is not None
    finally:
        conn.close()


def _claim_cids(conn, claim_id) -> list:
    # The extraction key is not blanked here: erase turns it into a tombstone.
    cids = []
    for row in conn.execute("SELECT text_cid, reason_cid, tags_cid, subject_id, object_json"
                            " FROM revisions WHERE claim_id = ?", (claim_id,)):
        cids += [c for c in row if c and c.startswith("cnt_")]   # S-P-O: cids since C1
    for row in conn.execute("SELECT source_ref_cid, selector_cid, capsule_cid,"
                            " location_hint_cid FROM evidence WHERE claim_id = ?", (claim_id,)):
        cids += [c for c in row if c]
    return sorted(set(cids))


def _stub_legacy(legacy_dir, legacy_id, reason_class, now) -> dict | None:
    import os
    import stat as _stat
    from pathlib import Path
    d = Path(legacy_dir)
    target = d / f"{legacy_id}.md"
    if not target.exists():
        return None
    dir_mode = _stat.S_IMODE(d.stat().st_mode)
    os.chmod(d, dir_mode | 0o200)
    try:
        for p in (target, d / "MANIFEST.json"):
            if p.exists():
                os.chmod(p, 0o644)
        target.write_text(f"# Claim\n(erased {now[:10]}: {reason_class})\n", encoding="utf-8")
        os.chmod(target, 0o444)
        manifest_path = d / "MANIFEST.json"
        manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                    if manifest_path.exists() else {"files": {}})
        manifest.setdefault("erased", {})[target.name] = {"at": now, "reason_class": reason_class}
        manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n",
                                 encoding="utf-8")
        os.chmod(manifest_path, 0o444)
    finally:
        os.chmod(d, dir_mode)
    return {"kind": "legacy_copy", "where": str(target), "action": "stubbed"}


def _orphan(claim_id, *, reason, actor, method, root=None) -> int:
    """Internal (migration): mark a claim orphaned with a reason."""
    with _Session(root, migrating=True) as s:
        rev = _next(s, claim_id, event="orphan", status="orphaned", actor=actor,
                    method=method, reason=reason, expected_rev=None)["rev"]
    _write_pages(kr.ks.store_root(root), claim_id)
    return rev


def erase(claim_id, *, reason_class, actor, root=None, legacy_dir=None,
          method="human") -> dict:
    """Blank every body the claim references, append an `erase` revision, rewrite
    its page (and pages that quote it) as stubs, VACUUM, and REPORT the copies
    this cannot reach. The hash chain stays valid: it never covered bodies."""
    import glob as _glob
    from pathlib import Path
    if reason_class not in ERASE_REASONS:
        raise ValueError(f"reason_class must be one of {ERASE_REASONS}")
    base = kr.ks.store_root(root)
    now = cs._now()
    with _Session(base) as s:
        prev = s.latest(claim_id)
        if prev is None:
            raise cs.ClaimRefused("UNKNOWN_CLAIM", claim_id)
        s.plan()
        text_before = cs.get_content(s.conn, prev["text_cid"]) or ""
        legacy_id = s.conn.execute("SELECT legacy_id FROM claims WHERE claim_id = ?",
                                   (claim_id,)).fetchone()[0]
        related = sorted({r for pair in s.conn.execute(
            "SELECT from_claim, to_claim FROM relations WHERE from_claim = ? OR to_claim = ?",
            (claim_id, claim_id)) for r in pair} - {claim_id})
        cids = _claim_cids(s.conn, claim_id)
        s.conn.execute(f"UPDATE content SET body = NULL, erased_at = ?, erase_reason_class = ?"
                       f" WHERE cid IN ({','.join('?' * len(cids))})", [now, reason_class, *cids])
        # An extraction key `<sha256 of the file>:<model claim id>` becomes the
        # tombstone `erased:<sha256 of the file>`: the model's id may be
        # descriptive, and the tombstone lets extraction refuse that exact file.
        for (kcid,) in s.conn.execute(
                "SELECT DISTINCT extraction_key_cid FROM revisions WHERE claim_id = ?"
                " AND extraction_key_cid IS NOT NULL", (claim_id,)).fetchall():
            key = cs.get_content(s.conn, kcid) or ""
            s.conn.execute("UPDATE content SET body = ?, erased_at = ?, erase_reason_class = ?"
                           " WHERE cid = ?",
                           (ERASED_KEY + key.split(":", 1)[0], now, reason_class, kcid))
        rev = _next(s, claim_id, event="erase", status="erased", actor=actor, method=method,
                    reason=f"erased: {reason_class}", expected_rev=None)["rev"]
    conn = cs.connect(base)
    try:
        conn.execute("VACUUM")
    finally:
        conn.close()
    from scripts import claim_pages
    now_state = current(base)
    related = [r for r in related if r in now_state]
    overwritten = [str(claim_pages.page_path(now_state[r], base)) for r in related
                   if claim_pages.has_unadopted_edit(r, base, now_state)]
    _write_pages(base, claim_id, *related)

    residue = [{"kind": "hand_edit_overwritten", "where": w,
                "action": "this page quoted the erased claim and had a hand edit, which "
                          "the rewrite replaced; recover anything else it held from backups"}
               for w in overwritten]
    search = base / "data" / "search.sqlite"
    if search.exists():
        residue.append({"kind": "search_index", "where": str(search),
                        "action": "rebuild with `zurvan index search` to drop the old page"})
    for snap in sorted((base / "data" / "snapshots").glob("*")) if (base / "data" / "snapshots").is_dir() else []:
        if (snap / "claims.sqlite").exists() or any(snap.rglob("wiki/claims/*.md")):
            residue.append({"kind": "snapshot", "where": str(snap),
                            "action": "held until its lease expires; `zurvan knowledge gc`"})
    private = cs.private_dir(base)
    if legacy_id:
        dirs = [legacy_dir] if legacy_dir else sorted(
            _glob.glob(str(private / "claims-legacy-*")))
        for d in dirs:
            stub = _stub_legacy(d, legacy_id, reason_class, now)
            if stub:
                residue.append(stub)
    # Lines and reports that NAME the claim and its source (not its text).
    names = [n for n in (claim_id, legacy_id,
                         legacy_id[len("claim-"):] if legacy_id and legacy_id.startswith("claim-")
                         else None) if n]
    log = base / "wiki" / "log.md"
    if names and log.is_file():
        try:
            log_text = log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            log_text = ""
        if any(f"Claim {n} " in log_text or f"Claim {n}\n" in log_text for n in names):
            residue.append({"kind": "log_line", "where": str(log),
                            "action": "a `Claim Added` line names the claim and its source; "
                                      "edit by hand if required"})
    for rep in sorted(private.glob("migration-report-*.json")) if private.is_dir() else []:
        try:
            body = rep.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(f'"{n}' in body for n in names):          # also "<legacy_id>.md"
            residue.append({"kind": "migration_report", "where": str(rep),
                            "action": "names the claim and its source; edit by hand if required"})
    if text_before:
        for f in sorted((base / "data" / "extractions").glob("*.json")) if (base / "data" / "extractions").is_dir() else []:
            try:
                if text_before in f.read_text(encoding="utf-8", errors="replace"):
                    residue.append({"kind": "extraction_json", "where": str(f),
                                    "action": "raw model output; delete by hand if required"})
            except OSError:
                pass
    try:   # IOU-Z2-3: snapshots built from the claim may quote it
        from scripts.claim_impact import impact
        for art in impact(claim_id, root):
            residue.append({"kind": "derived_artifact", "where": art["path"],
                            "action": f"a {art['kind'].replace('_', ' ')} built from this claim; "
                                      "it is a snapshot and is not rewritten: edit or delete by hand"})
    except Exception:  # noqa: BLE001 - the residue report is best effort
        pass
    residue.append({"kind": "ledger_metadata", "where": str(cs.db_path(base)),
                    "action": "kept by design: claim id, legacy id, project slug, actors, "
                              "timestamps and revision events (the hash chain needs them)"})
    residue.append({"kind": "time_machine", "where": "backups",
                    "action": "out of Zurvan's reach"})
    return {"rev": rev, "residue": residue, "bound": ERASE_BOUND}


# ----------------------------------------------------------------- verify (spec §7.4)

VERIFY_DISCLAIMER = "evidence integrity measures anchoring, not truth"
_ANCHORED = ("intact", "moved", "moved_normalised")


def _outcome_class(outcomes) -> str:
    if any(o in _ANCHORED for o in outcomes):
        return "anchored"
    if outcomes and all(o in ("gone", "changed") for o in outcomes):
        return "broken"
    return "ambiguous"


def _status_before_orphan(claim_id, root) -> str:
    for h in reversed(history(claim_id, root)):
        if h["status"] not in ("orphaned",):
            return h["status"]
    return "asserted"


def verify(claim_ids=None, *, apply: bool = False, root=None) -> dict:
    """Re-resolve every claim's evidence. Read-only unless `apply`: then an
    `orphan` revision when ALL evidence is gone/changed, a `restore` when an
    orphaned claim's evidence is anchored again - each only when the outcome
    class changed, never for `ambiguous`. Manual only; nothing schedules it."""
    base = kr.ks.store_root(root)
    now = current(base)
    targets = sorted(claim_ids) if claim_ids else sorted(now)
    counts = {o: 0 for o in ce.OUTCOMES}
    per_claim, written, skipped, details = {}, [], [], {}
    unmounted = []
    reads = {}                               # one read per (source, reader) this run
    for cid in targets:
        state = now.get(cid)
        if state is None or state.status == "erased":
            continue
        outcomes = []
        for ev in state.evidence:
            if not ev.get("selector") or not ev.get("source"):
                continue
            outcome, detail = ce.resolve(ev["selector"], ev["source"], ev.get("reader", "utf8"),
                                         base, cache=reads)
            outcomes.append(outcome)
            details.setdefault(cid, []).append(
                {"outcome": outcome, "source": ev["source"], "detail": detail})
            counts[outcome] += 1
        if not outcomes:
            continue
        per_claim[cid] = outcomes
        if not apply:
            continue
        cls = _outcome_class(outcomes)
        if cls == "broken" and any((d["detail"] or "").startswith(ce.UNMOUNTED)
                                   for d in details[cid]):
            unmounted.append(cid)            # unavailable, not lost: never orphan
            continue
        if cls in ("broken", "anchored"):
            from scripts import claim_pages
            if claim_pages.has_unadopted_edit(cid, base, now):
                skipped.append(cid)          # never regenerate over a hand edit
                continue
        if cls == "broken" and state.status in CURRENT_STATUSES:
            with _Session(base) as s:
                why = "; ".join(f"{d['outcome']} ({d['source']}: {d['detail']})"
                                if d["detail"] else d["outcome"] for d in details[cid])
                r = _next(s, cid, event="orphan", status="orphaned", actor="verifier",
                          method="verifier", reason="evidence " + why,
                          expected_rev=None)["rev"]
            _write_pages(base, cid)
            written.append((cid, r, "orphan"))
        elif cls == "anchored" and state.status == "orphaned":
            restored = _status_before_orphan(cid, base)
            with _Session(base) as s:
                r = _next(s, cid, event="restore", status=restored, actor="verifier",
                          method="verifier", reason="evidence " + ", ".join(outcomes),
                          expected_rev=None)["rev"]
            _write_pages(base, cid)
            written.append((cid, r, "restore"))
    total = sum(counts.values())
    anchored = sum(counts[o] for o in _ANCHORED)
    return {"counts": counts, "integrity_rate": (anchored / total) if total else None,
            "claims": per_claim, "details": details, "written": written,
            "skipped_edited": skipped, "skipped_unmounted": unmounted,
            "disclaimer": VERIFY_DISCLAIMER}


# ----------------------------------------------------------------- snapshots (spec §7.6)

def snapshot_belief(snapshot_dir) -> dict:
    """The current claim view of a frozen snapshot, computed from its
    `claims.sqlite` copy and `claims-mutations.json` sidecar only."""
    from pathlib import Path
    d = Path(snapshot_dir)
    side = json.loads((d / "claims-mutations.json").read_text(encoding="utf-8"))
    vis = {}
    for mid, row in side.items():
        if row["state"] == "COMMITTED" and row.get("committed_revision") is not None:
            vis[mid] = int(row["committed_revision"])
        elif row["state"] == "RESOLVED" and row.get("resolution_revision") is not None:
            vis[mid] = int(row["resolution_revision"])
    conn = cs.sqlite3.connect(f"file:{d / 'claims.sqlite'}?mode=ro", uri=True)
    conn.row_factory = cs.sqlite3.Row
    try:
        return _belief_conn(conn, vis, float("inf"))
    finally:
        conn.close()
