"""`zurvan boundary audit` — every tracked file, one frozen view (2026-11-29).

The audit lived inline in cli.py and had three defects, none visible from a
passing run:
  * a ScanSession per file — the store opened, validated and its literal
    registry loaded 669 times, and a rebuild mid-audit would judge early and
    late files against DIFFERENT registries. `batch_scan` exists for exactly
    this ("many candidates against ONE frozen view") and was not used;
  * `git ls-files` split on whitespace, so a tracked path containing a space
    was never scanned — it failed to open and was skipped;
  * an unreadable tracked file was skipped without a word.
All fixtures are synthetic.
"""
import subprocess

import pytest

ITEM = "the synthetic gold probe that must never be published"


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return r


@pytest.fixture
def broot(tmp_path):
    import scripts.boundary as b
    from scripts.boundary import store
    root = tmp_path / "b"
    store.init(root, k=8, w=9)
    (root / "instruments").mkdir(exist_ok=True)
    (root / "instruments" / "g.jsonl").write_text(f'{{"query": "{ITEM}"}}\n', encoding="utf-8")
    b.build(root)
    return root


def _track(repo, name, text):
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", name], check=True)


def test_the_audit_opens_one_scan_session_for_every_file(repo, broot, monkeypatch):
    from scripts.boundary import gitscan, session
    for i in range(5):
        _track(repo, f"f{i}.md", "nothing protected here")
    opened = []
    real_enter = session.ScanSession.__enter__
    monkeypatch.setattr(session.ScanSession, "__enter__",
                        lambda self: (opened.append(1), real_enter(self))[1])

    result = gitscan.audit_tracked(broot, repo)

    assert result.n_tracked == 5
    assert len(opened) == 1, f"{len(opened)} scan sessions for one audit"


def test_a_tracked_path_with_a_space_is_scanned(repo, broot):
    from scripts.boundary import gitscan
    _track(repo, "notes/a b.md", f"we should note that {ITEM} is unresolved")

    result = gitscan.audit_tracked(broot, repo)

    assert result.blocked == ["notes/a b.md"]


def test_an_unreadable_tracked_file_is_reported_not_skipped(repo, broot):
    from scripts.boundary import gitscan
    _track(repo, "gone.md", "text")
    (repo / "gone.md").unlink()                    # tracked, deleted in the worktree

    result = gitscan.audit_tracked(broot, repo)

    assert result.unreadable == ["gone.md"]
    assert result.blocked == []


def test_a_clean_tree_audits_clean(repo, broot):
    from scripts.boundary import gitscan
    _track(repo, "ok.md", "ordinary prose about ledgers")

    result = gitscan.audit_tracked(broot, repo)

    assert (result.blocked, result.unreadable, result.n_tracked) == ([], [], 1)
