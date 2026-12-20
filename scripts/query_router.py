"""Z3a §5.2: deterministic, rules-first query router. Pure; no I/O.

Rules run in the spec's order; the first that fires sets the class, and every
rule that fires is recorded so misroutes can be audited. The rule set is part
of the measurement: changing it after the baseline is a new measurement.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_EXT = "md|py|rs|json|jsonl|toml|yaml|yml|txt|sh|sql|js|ts|tsx|jsx|swift|html|css|csv"
_TOP = "wiki|docs|scripts|tests|rust|eval"

_CLAIM = re.compile(r"\b(?:clm_[0-9a-f]{16}|claim-[0-9a-f]{8})\b")
_TRACE = re.compile(r"\btrace-\d{8}T\d{6}Z-[\w.-]+")
_HEX = re.compile(r"\b[0-9a-fA-F]{12,64}\b")
_TOKEN = re.compile(r"[\w./-]+")
_HAS_EXT = re.compile(rf"\.(?:{_EXT})$", re.I)
_TOP_DIR = re.compile(rf"^(?:{_TOP})/")
_QUOTED = re.compile(r'"([^"]{1,500})"|`([^`]{1,500})`')
_ERR_WORD = re.compile(r"\b[A-Z]\w*(?:Error|Exception)\b")
_ERR_CAPS = re.compile(r"\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b")
_ERR_OTHER = re.compile(r"\bTraceback\b|\berror:|\bexit code \d+", re.I)
# Strong code signals route at any query length; a camelCase/PascalCase word alone
# routes only in a short query (Z3a-2: brand names in prose were misrouted).
_CODE_STRONG = [
    re.compile(r"(?<!\S)--[a-z][\w-]*"),
    re.compile(r"\b\w+(?:\.\w+){1,8}\("),
    re.compile(r"\b\w+::\w+"),
    re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"),
]
_CODE_CASE = [
    re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b"),
    re.compile(r"\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*\b"),
]
CASE_ONLY_MAX_WORDS = 5
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")


@dataclass(frozen=True)
class Route:
    query_class: str
    key_kind: str | None
    keys: tuple
    literal: str | None
    rules_fired: tuple


def _is_hash(tok: str) -> bool:
    return any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok)


def _path_token(query: str) -> str | None:
    for tok in _TOKEN.findall(query):
        # Stripping punctuation first turns ./wiki/a.md into /wiki/a.md,
        # which can never equal the stored relative path.
        if tok.startswith("./"):
            tok = re.sub(r"^(?:\./)+", "", tok).rstrip(".")
        else:
            tok = tok.strip(".")
        if not tok:
            continue
        if _HAS_EXT.search(tok) and not tok.startswith("."):
            if "/" not in tok and tok.lower().endswith(".js") and tok[:1].isupper():
                continue  # Node.js, Vue.js: product names, not files (Z3a-2)
            return tok
        if "/" in tok and _TOP_DIR.match(tok):
            return tok
        segs = tok.split("/")
        if (tok.count("/") >= 2 and ("." in tok or "_" in tok)
                and not any(s.isdigit() for s in segs if s)):
            return tok
    return None


def _first(patterns, text):
    hits = [(m.start(), m.group(0)) for p in patterns for m in [p.search(text)] if m]
    return min(hits)[1] if hits else None


def route(query: str, decision_exists=lambda slug: False) -> Route:
    q = query or ""
    fired, found = [], {}

    claims = tuple(dict.fromkeys(_CLAIM.findall(q)))
    if claims:
        fired.append("claim_id")
        found["claim_id"] = claims
    trace = _TRACE.search(q)
    if trace:
        fired.append("trace_id")
        found["trace_id"] = trace.group(0)
    hashes = tuple(dict.fromkeys(t.lower() for t in _HEX.findall(q) if _is_hash(t)))
    if hashes:
        fired.append("hash")
        found["hash"] = hashes
    path = _path_token(q)
    if path:
        fired.append("path")
        found["path"] = path
    quoted = _QUOTED.search(q)
    if quoted:
        fired.append("quoted")
        found["quoted"] = quoted.group(1) or quoted.group(2)
    err_lit = _first([_ERR_WORD, _ERR_CAPS], q)
    if err_lit or _ERR_OTHER.search(q):
        fired.append("error_shape")
        found["error_shape"] = err_lit
    code = _first(_CODE_STRONG, q)
    if not code and len(q.split()) <= CASE_ONLY_MAX_WORDS:
        code = _first(_CODE_CASE, q)
    if code:
        fired.append("code_shape")
        found["code_shape"] = code
    stripped = q.strip()
    if _SLUG.match(stripped) and decision_exists(stripped):
        fired.append("decision_slug")
        found["decision_slug"] = stripped
    fired = tuple(fired)

    if "claim_id" in found:
        return Route("exact_identifier", "claim", found["claim_id"], found["claim_id"][0], fired)
    if "trace_id" in found:
        return Route("literal", None, (), found["trace_id"], fired)
    if "hash" in found:
        return Route("hash", None, found["hash"], found["hash"][0], fired)
    if "path" in found:
        return Route("path", None, (), found["path"], fired)
    if "quoted" in found:
        span = found["quoted"]
        is_err = bool(_ERR_WORD.search(span) or _ERR_CAPS.search(span) or _ERR_OTHER.search(span))
        return Route("error_string" if is_err else "literal", None, (), span, fired)
    if "error_shape" in found and (found["error_shape"] or "code_shape" not in found):
        return Route("error_string", None, (), found["error_shape"], fired)
    if "code_shape" in found:
        return Route("code", None, (), found["code_shape"], fired)
    if "decision_slug" in found:
        return Route("exact_identifier", "decision", (found["decision_slug"],), found["decision_slug"], fired)
    return Route("semantic", None, (), None, fired)
