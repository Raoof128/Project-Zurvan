"""`zurvan question resolve` — an answered question stops counting as open.

Questions were append-only with `add` as the only verb, so "answered" could
not be represented: the session-start card's "Open questions: 106" could only
grow, and on 2026-11-29 at least seven of the questions it counted had been
answered in the logs months earlier (the dead `--project` flag, retiring the
instrument, the datasets.json test-order question, the flaky Rust test...).
Resolving APPENDS an `- **Answered**:` line to the question's own block:
nothing is deleted, the question stays readable and searchable, and only the
open count and the recall digest stop treating it as open.
"""
import pytest

from scripts import question_routing as qr

PRIVATE = "wiki/open-questions.private.md"


@pytest.fixture
def store(tmp_path, monkeypatch):
    import scripts.memory as memory
    import scripts.safe_write as sw
    from scripts import knowledge_revision as kr
    monkeypatch.setattr(memory, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(qr, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(sw, "get_project_root", lambda: tmp_path.resolve())
    monkeypatch.setenv("ZURVAN_ROOT", str(tmp_path))
    (tmp_path / "wiki").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / PRIVATE).write_text(
        "# Open questions\n"
        "\n## Q: first question?\n- **ID**: aaaa1111\n- **Reason**: r1\n- **Tags**: x\n"
        "\n## Q: second question?\n- **ID**: bbbb2222\n- **Reason**: r2\n- **Tags**: y\n",
        encoding="utf-8")
    return tmp_path, memory, lambda: kr.operation(writer="test", root=tmp_path)


def test_resolving_appends_the_answer_to_that_question_only(store):
    root, memory, op = store
    with op():
        assert memory.resolve_question("aaaa1111", "settled in 2026-09-19") is True

    text = (root / PRIVATE).read_text(encoding="utf-8")
    first, second = text.split("## Q: second question?")
    assert "- **Answered**:" in first and "settled in 2026-09-19" in first
    assert "Answered" not in second
    assert "## Q: first question?" in text, "the question itself is never removed"


def test_an_answered_question_is_not_counted_as_open(store):
    root, memory, op = store
    assert qr.count_questions() == 2
    with op():
        memory.resolve_question("bbbb2222", "done")
    assert qr.count_questions() == 1


@pytest.mark.parametrize("qid, answer, code", [
    ("zzzz9999", "an answer", "QUESTION_UNKNOWN"),
    ("aaaa1111", "   ", "ANSWER_REQUIRED"),
])
def test_a_bad_resolve_is_refused_and_writes_nothing(store, qid, answer, code):
    root, memory, op = store
    before = (root / PRIVATE).read_bytes()
    with op():
        with pytest.raises(memory.QuestionError) as excinfo:
            memory.resolve_question(qid, answer)
    assert excinfo.value.code == code
    assert (root / PRIVATE).read_bytes() == before


def test_a_question_cannot_be_answered_twice(store):
    root, memory, op = store
    with op():
        memory.resolve_question("aaaa1111", "first answer")
    before = (root / PRIVATE).read_bytes()
    with op():
        with pytest.raises(memory.QuestionError) as excinfo:
            memory.resolve_question("aaaa1111", "second answer")
    assert excinfo.value.code == "QUESTION_ALREADY_ANSWERED"
    assert (root / PRIVATE).read_bytes() == before


def test_resolving_outside_an_operation_is_refused(store):
    """Same barrier as every other memory write (2026-09-28)."""
    from scripts.knowledge_revision import KnowledgeOperationRequired
    root, memory, _ = store
    with pytest.raises(KnowledgeOperationRequired):
        memory.resolve_question("aaaa1111", "x")


def test_the_recall_digest_skips_an_answered_question(store):
    from scripts.agent_workflow import project_digest
    root, memory, op = store
    assert "first question" in project_digest("x", root=root), \
        "precondition: the digest must show the question while it is open"
    with op():
        memory.resolve_question("aaaa1111", "done")

    digest = project_digest("x", root=root)

    assert "first question" not in digest
