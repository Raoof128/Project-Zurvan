"""Z3a §5.2: the rules-first router. Synthetic strings only."""
import time

import pytest

from scripts.query_router import route


@pytest.mark.parametrize("q,cls,lit", [
    ("clm_0123456789abcdef", "exact_identifier", "clm_0123456789abcdef"),
    ("claim-0a1b2c3d", "exact_identifier", "claim-0a1b2c3d"),
    ("trace-20261213T010203Z-abc", "literal", "trace-20261213T010203Z-abc"),
    ("9d8119228fc361b63ce2c5bb0d0d166c2b70d5c457249928d32f2c43d960b7f7", "hash", None),
    ("ab12cd34ef56", "hash", None),
    ("scripts/foo_bar.py", "path", "scripts/foo_bar.py"),
    ("notes.md", "path", "notes.md"),
    ("./docs/guide.md", "path", "docs/guide.md"),
    ("././wiki/guide.md.", "path", "wiki/guide.md"),
    ("../docs/guide.md", "path", "/docs/guide.md"),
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
    assert r.query_class == "exact_identifier"
    assert r.keys == ("clm_0123456789abcdef",) and r.key_kind == "claim"


def test_hash_keys_are_lowercased():
    r = route("AB12CD34EF56")
    assert r.query_class == "hash" and r.keys == ("ab12cd34ef56",)


def test_all_rules_recorded():
    r = route('"SUITE_RENEWAL_REQUIRED" in scripts/z1b.py')
    assert {"quoted", "error_shape", "path"} <= set(r.rules_fired)


def test_decision_slug_needs_existing_file():
    assert route("some-decision-slug").query_class == "semantic"
    r = route("some-decision-slug", decision_exists=lambda s: s == "some-decision-slug")
    assert (r.query_class, r.key_kind, r.keys) == ("exact_identifier", "decision", ("some-decision-slug",))


def test_degenerate_queries_route_semantic():
    assert route("").query_class == "semantic"
    assert route("   ").query_class == "semantic"
    assert route("خانه‌های قدیمی تهران").query_class == "semantic"
    t = time.perf_counter()
    route("x" * 10000)
    route("a_" * 5000)
    assert time.perf_counter() - t < 1.0


def test_short_hex_word_is_not_a_hash():
    assert route("deadbeef").query_class != "hash"
    assert route("abcdefabcdef").query_class != "hash"


def test_plain_prose_with_capitalised_words_is_semantic():
    assert route("What did Raouf decide about Boundary in September").query_class == "semantic"
    assert route("Is the MCP server faster than Python").query_class == "semantic"


def test_semantic_route_has_no_keys_or_literal():
    r = route("how are claims superseded")
    assert r.keys == () and r.literal is None and r.key_kind is None


# ---- Z3a-2 rule revision (declared after the Z3a-1 run, from the final review) -------------------

@pytest.mark.parametrize("q", [
    "what failed in the Q3 rollout",
    "how do I set up GitHub Actions deploy keys for the staging server",
    "what is Node.js",
    "meeting on 12/13/2026",
    "client/server/database design",
    "۱۴۰۳/۰۹/۲۲",
    "data/science careers",
])
def test_prose_is_not_misrouted(q):
    assert route(q).query_class == "semantic"


def test_failed_does_not_shadow_a_code_literal():
    r = route("search_hybrid failed with a timeout")
    assert r.query_class == "code" and r.literal == "search_hybrid"


@pytest.mark.parametrize("q,cls", [
    ("wiki/decisions/x.md", "path"), ("scripts/foo_bar.py", "path"), ("docs/a/b", "path"),
    ("notes.md", "path"), ("app.js", "path"), ("EmbeddingSpaceMismatch", "code"),
    ("where is EmbeddingSpaceMismatch raised", "code"), ("Traceback in eval_planner", "code"),
])
def test_real_shapes_still_route(q, cls):
    assert route(q).query_class == cls
