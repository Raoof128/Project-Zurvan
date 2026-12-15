"""Z1b post-run sweep: the darwin per-user folders are BASELINE-DIFFED, every other root stays STRICT.

macOS creates /private/var/folders/<xx>/<hash>/{0,C,T,X} (and caches inside) owned by the candidate user, for
good, the first time any process runs as that user (the seal-check probe does). The old sweep treated every
such entry as a leftover, so every production run was a SANDBOX_VIOLATION regardless of what the candidate did.

The fix: snapshot the darwin roots before launch and report only what is new or changed after the run. The
strict roots (/tmp, /private/tmp, /private/var/tmp, /Users/Shared, the candidate home) are unchanged.
Nothing outside tmp_path is touched; the "candidate" is the current uid.
"""
import os
import types

import pytest

from scripts.eval_seal import broker as B
from scripts.eval_seal import sweep
from scripts.eval_seal.paths import SealPaths

from test_z1b_broker import _t10_build, _t10_ctx, _t10_refused, _t10_run, _t10_burned


def _sb_paths(tmp_path):
    p = SealPaths.for_root(tmp_path / "root")
    for d in (p.scratch_dir, p.candidate_home):
        d.mkdir(parents=True, exist_ok=True)
    return p


def _sb_folders(tmp_path):
    """<base>/<xx>/<hash>/{0,C,T,X} with a cache entry, as macOS lays it out; returns (base, user_root)."""
    base = tmp_path / "folders"
    root = base / "zz" / "hash0123"
    for sub in ("0", "C", "T", "X"):
        (root / sub).mkdir(parents=True)
    (root / "0" / "com.apple.LaunchServices.dv").mkdir()
    (root / "0" / "com.apple.LaunchServices.dv" / "cache.db").write_text("cache")
    (root / "C" / "entry").write_text("c")
    return base, root


def _sb_bump(path, size_delta=1):
    """Change a file's size and mtime for certain, whatever the filesystem timestamp granularity."""
    with open(str(path), "a") as fh:
        fh.write("x" * size_delta)
    st = os.lstat(str(path))
    os.utime(str(path), ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))


# ================================================================ the module-level diff

def test_sb_preexisting_darwin_entries_with_nothing_changed_are_not_leftovers(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    assert str(root / "0" / "com.apple.LaunchServices.dv" / "cache.db") in snap   # the baseline did see them
    assert sweep.darwin_changes(uid, snap, str(base)) == []


def test_sb_a_file_created_under_the_darwin_root_during_the_run_is_a_leftover(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    (root / "T" / "dropped-by-candidate").write_text("x")
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(root / "T" / "dropped-by-candidate")]


def test_sb_a_preexisting_file_modified_during_the_run_is_a_leftover(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    target = root / "0" / "com.apple.LaunchServices.dv" / "cache.db"
    snap = sweep.snapshot_darwin(uid, str(base))
    _sb_bump(target)
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(target)]


def test_sb_a_same_size_rewrite_is_caught_by_mtime_and_a_chmod_by_mode(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    a, b = root / "C" / "entry", root / "X" / "other"
    b.write_text("o")
    snap = sweep.snapshot_darwin(uid, str(base))
    st = os.lstat(str(a))
    os.utime(str(a), ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))   # same size, newer mtime
    os.chmod(str(b), 0o600 if (os.lstat(str(b)).st_mode & 0o777) != 0o600 else 0o640)
    assert sweep.darwin_changes(uid, snap, str(base)) == sorted([str(a), str(b)])


def test_sb_a_same_size_rewrite_with_the_mtime_restored_is_still_caught_by_ctime(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    target = root / "C" / "entry"
    target.write_text("aaaa")
    snap = sweep.snapshot_darwin(uid, str(base))
    st = os.lstat(str(target))
    target.write_text("bbbb")                                          # same size
    os.utime(str(target), ns=(st.st_atime_ns, st.st_mtime_ns))         # mtime put back by the candidate
    assert os.lstat(str(target)).st_mtime_ns == st.st_mtime_ns and os.lstat(str(target)).st_size == st.st_size
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(target)]


def test_sb_a_path_that_disappeared_is_not_a_violation(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    os.unlink(str(root / "C" / "entry"))
    (root / "T").rmdir()
    assert sweep.darwin_changes(uid, snap, str(base)) == []


def test_sb_a_directory_losing_a_child_is_not_a_violation(tmp_path):
    # a directory's own mtime moves when a child is deleted; that must not read as a change to the directory
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    d = root / "0" / "com.apple.LaunchServices.dv"
    os.unlink(str(d / "cache.db"))
    os.utime(str(d), ns=(1, 2 * 10 ** 9))
    assert sweep.darwin_changes(uid, snap, str(base)) == []


def test_sb_a_darwin_root_that_appears_after_the_baseline_contributes_everything(tmp_path):
    base = tmp_path / "folders"
    base.mkdir()
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    assert snap == {}
    root = base / "qq" / "newhash"
    (root / "T").mkdir(parents=True)
    (root / "T" / "f").write_text("x")
    assert sweep.darwin_changes(uid, snap, str(base)) == sorted([str(root), str(root / "T"), str(root / "T" / "f")])


def test_sb_the_diff_never_follows_symlinks_and_reports_a_new_link_itself(tmp_path):
    base, root = _sb_folders(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "inner.txt").write_text("x")
    uid = os.getuid()
    os.symlink(str(outside), str(root / "T" / "oldlink"))
    snap = sweep.snapshot_darwin(uid, str(base))
    assert not any(str(outside) in k and "inner" in k for k in snap)
    (outside / "inner.txt").write_text("changed behind the link")   # not under the root: invisible
    os.symlink(str(outside), str(root / "T" / "newlink"))
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(root / "T" / "newlink")]


def test_sb_entries_owned_by_another_uid_are_neither_snapshotted_nor_reported(tmp_path):
    base, root = _sb_folders(tmp_path)
    assert sweep.snapshot_darwin(os.getuid() + 1, str(base)) == {}
    snap = sweep.snapshot_darwin(os.getuid() + 1, str(base))
    (root / "T" / "new").write_text("x")
    assert sweep.darwin_changes(os.getuid() + 1, snap, str(base)) == []


@pytest.mark.parametrize("bad", [True, -1, "5", None, 0])
def test_sb_bad_uids_are_refused(tmp_path, bad):
    from scripts.eval_seal.codes import SealRefusal
    with pytest.raises(SealRefusal) as ei:
        sweep.snapshot_darwin(bad, str(tmp_path))
    assert ei.value.code == "BAD_ARGS"
    with pytest.raises(SealRefusal) as ei:
        sweep.darwin_changes(bad, {}, str(tmp_path))
    assert ei.value.code == "BAD_ARGS"


def test_sb_a_missing_folders_base_snapshots_empty(tmp_path):
    assert sweep.snapshot_darwin(os.getuid(), str(tmp_path / "missing")) == {}


# ================================================================ unlistable directories are opaque, not blind

_sb_needs_nonroot = pytest.mark.skipif(os.geteuid() == 0, reason="chmod-based denial does not bind root")


@pytest.fixture
def _sb_opaque(tmp_path):
    """A candidate-owned darwin tree with a directory its OWNER cannot list but OTHER identities can traverse
    (mode 0311). Since Option A (2026-11-08) a directory nobody else can enter is private and its contents are not
    tracked; this traversable-but-unlistable case must stay strict, because the dev identity could open a file in
    it by a name agreed in advance. Yields (base, opaque_dir, lock, unlock); perms are always restored."""
    base, root = _sb_folders(tmp_path)
    d = root / "T"
    (d / "kept").write_text("x")

    def lock():
        os.chmod(str(d), 0o311)

    def unlock():
        os.chmod(str(d), 0o755)

    lock()
    try:
        yield base, d, lock, unlock
    finally:
        unlock()


@_sb_needs_nonroot
def test_sb_an_unchanged_unlistable_directory_is_not_reported(_sb_opaque):
    base, d, _lock, _unlock = _sb_opaque
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    assert str(d) in snap                                   # the directory itself is recorded
    assert not any(k.startswith(str(d) + os.sep) for k in snap)   # its children cannot be seen
    assert sweep.darwin_changes(uid, snap, str(base)) == []


@_sb_needs_nonroot
def test_sb_a_file_created_inside_an_unlistable_directory_is_reported_as_the_directory_changing(_sb_opaque):
    base, d, lock, unlock = _sb_opaque
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    before = os.lstat(str(d)).st_mtime_ns
    unlock()
    (d / "dropped-by-escaped-process").write_text("x")
    os.utime(str(d), ns=(before, before + 10 ** 9))          # make the mtime advance whatever the FS granularity
    lock()
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(d)]


@_sb_needs_nonroot
def test_sb_an_opaque_signature_cannot_collide_with_a_listable_directorys(_sb_opaque):
    base, d, _lock, unlock = _sb_opaque
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    unlock()                                                # same dir, now listable: a different signature
    assert sweep.darwin_changes(uid, snap, str(base)) == sorted([str(d), str(d / "kept")])


@_sb_needs_nonroot
def test_sb_a_listable_directorys_mtime_still_does_not_count(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    st = os.lstat(str(root / "C"))
    os.utime(str(root / "C"), ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
    assert sweep.darwin_changes(uid, snap, str(base)) == []


@_sb_needs_nonroot
def test_sb_an_unlistable_directorys_ctime_counts_but_a_listable_directorys_does_not(_sb_opaque):
    base, d, lock, unlock = _sb_opaque
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    st = os.lstat(str(d))
    unlock()
    (d / "dropped").write_text("x")
    (d / "dropped").unlink()                                           # contents identical again
    os.utime(str(d), ns=(st.st_atime_ns, st.st_mtime_ns))              # mtime restored: only ctime moved
    lock()
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(d)]


# ================================================================ strict roots stay strict

def test_sb_sweep_roots_are_the_strict_roots_and_exclude_the_darwin_trees(tmp_path):
    paths = _sb_paths(tmp_path)
    roots = sweep.sweep_roots(paths, os.getuid())
    assert roots == tuple(sweep.DEFAULT_ROOTS) + (str(paths.candidate_home),)


def test_sb_a_candidate_owned_entry_in_a_strict_root_is_a_leftover_even_if_it_predates_launch(tmp_path):
    paths = _sb_paths(tmp_path)
    strict = tmp_path / "strictroot"
    strict.mkdir()
    (strict / "old").write_text("x")          # exists BEFORE any baseline is taken
    base, _root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    assert sweep.find_candidate_leftovers(paths, uid, roots=[str(strict)]) == [str(strict / "old")]
    assert sweep.darwin_changes(uid, snap, str(base)) == []


# ================================================================ the broker: orchestration

def _sb_ctx(E, base, **over):
    uid = os.getuid()
    seams = dict(sweep_baseline=lambda: sweep.snapshot_darwin(uid, str(base)),
                 sweep_darwin_changes=lambda b: sweep.darwin_changes(uid, b, str(base)))
    seams.update(over)
    return _t10_ctx(E, **seams)


def test_sb_run_with_preexisting_darwin_entries_and_a_quiet_candidate_completes(tmp_path):
    E = _t10_build(tmp_path)
    base, _root = _sb_folders(tmp_path)
    rc, _text, doc = _t10_run(E, ctx=_sb_ctx(E, base))
    assert rc == 0 and doc["ok"] is True
    assert _t10_burned(E) == set()


def test_sb_run_where_the_candidate_creates_a_darwin_file_is_a_sandbox_violation(tmp_path):
    E = _t10_build(tmp_path)
    base, root = _sb_folders(tmp_path)
    inner = _t10_ctx(E)

    def launching(run_id, corpus_sha, commit):
        (root / "T" / "dropped").write_text("x")      # between baseline and sweep
        return inner.launch_candidate(run_id, corpus_sha, commit)

    _t10_refused(_t10_run(E, ctx=_sb_ctx(E, base, launch_candidate=launching)), "SANDBOX_VIOLATION")
    assert _t10_burned(E)


def test_sb_run_where_the_candidate_modifies_a_preexisting_darwin_file_is_a_sandbox_violation(tmp_path):
    E = _t10_build(tmp_path)
    base, root = _sb_folders(tmp_path)
    inner = _t10_ctx(E)

    def launching(run_id, corpus_sha, commit):
        _sb_bump(root / "C" / "entry")
        return inner.launch_candidate(run_id, corpus_sha, commit)

    _t10_refused(_t10_run(E, ctx=_sb_ctx(E, base, launch_candidate=launching)), "SANDBOX_VIOLATION")


def test_sb_the_baseline_is_taken_strictly_before_the_candidate_is_launched(tmp_path):
    E = _t10_build(tmp_path)
    base, _root = _sb_folders(tmp_path)
    order = []
    inner = _t10_ctx(E)

    def launching(run_id, corpus_sha, commit):
        order.append("launch")
        return inner.launch_candidate(run_id, corpus_sha, commit)

    uid = os.getuid()

    def baseline():
        order.append("baseline")
        return sweep.snapshot_darwin(uid, str(base))

    assert _t10_run(E, ctx=_sb_ctx(E, base, launch_candidate=launching, sweep_baseline=baseline))[0] == 0
    assert order == ["baseline", "launch"]


@pytest.mark.parametrize("exc", [OSError("folders unreadable"), RuntimeError("boom")])
def test_sb_a_baseline_that_cannot_be_taken_is_a_sandbox_violation(tmp_path, exc):
    E = _t10_build(tmp_path)
    base, _root = _sb_folders(tmp_path)

    def broken():
        raise exc

    _t10_refused(_t10_run(E, ctx=_sb_ctx(E, base, sweep_baseline=broken)), "SANDBOX_VIOLATION")
    assert _t10_burned(E)


def test_sb_a_diff_that_cannot_be_computed_is_a_sandbox_violation(tmp_path):
    E = _t10_build(tmp_path)
    base, _root = _sb_folders(tmp_path)

    def exploding(_baseline):
        raise OSError("vanished")

    _t10_refused(_t10_run(E, ctx=_sb_ctx(E, base, sweep_darwin_changes=exploding)), "SANDBOX_VIOLATION")


def test_sb_the_strict_leftovers_seam_still_decides_independently_of_the_darwin_diff(tmp_path):
    E = _t10_build(tmp_path)
    base, _root = _sb_folders(tmp_path)
    ctx = _sb_ctx(E, base, sweep_leftovers=lambda: ["/private/tmp/dropped-by-candidate"])
    _t10_refused(_t10_run(E, ctx=ctx), "SANDBOX_VIOLATION")


def test_sb_broker_post_run_violation_passes_the_baseline_to_the_diff(tmp_path):
    seen = []
    ctx = types.SimpleNamespace(wipe=lambda r: None, sweep_leftovers=lambda: [], sweep_processes=lambda: 0,
                                sweep_darwin_changes=lambda b: seen.append(b) or [])
    assert B.broker_post_run_violation(ctx, "r" * 16, {"k": 1}) is False
    assert seen == [{"k": 1}]
    ctx.sweep_darwin_changes = lambda b: ["/x"]
    assert B.broker_post_run_violation(ctx, "r" * 16, {}) is True


def _sb_proc_ctx(procs, calls, leftovers=(), changes=()):
    seq = list(procs)
    return types.SimpleNamespace(
        wipe=lambda r: calls.append("wipe"),
        sweep_processes=lambda: calls.append("procs") or seq.pop(0),
        sweep_leftovers=lambda: calls.append("leftovers") or list(leftovers),
        sweep_darwin_changes=lambda b: calls.append("darwin") or list(changes))


def test_sb_a_live_process_before_the_filesystem_sweep_is_a_violation_without_touching_the_fs_seams(tmp_path):
    calls = []
    ctx = types.SimpleNamespace(wipe=lambda r: calls.append("wipe"),
                                sweep_processes=lambda: calls.append("procs") or [1, 0].pop(0))   # always 1
    assert B.broker_post_run_violation(ctx, "r" * 16, {}) is True      # no fs seams exist on this ctx at all
    assert calls == ["wipe", "procs"]


def test_sb_the_sweep_order_is_processes_then_strict_then_darwin_then_processes_again(tmp_path):
    calls = []
    ctx = _sb_proc_ctx([0, 0], calls)
    assert B.broker_post_run_violation(ctx, "r" * 16, {}) is False
    assert calls == ["wipe", "procs", "leftovers", "darwin", "procs"]


def test_sb_a_process_that_appears_during_the_filesystem_sweep_is_caught_by_the_second_check(tmp_path):
    calls = []
    assert B.broker_post_run_violation(_sb_proc_ctx([0, 2], calls), "r" * 16, {}) is True
    assert calls == ["wipe", "procs", "leftovers", "darwin", "procs"]


def test_sb_the_first_process_check_failing_is_a_violation(tmp_path):
    def boom():
        raise OSError("ps vanished")

    ctx = types.SimpleNamespace(wipe=lambda r: None, sweep_processes=boom)
    assert B.broker_post_run_violation(ctx, "r" * 16, {}) is True


# ================================================================ the production wiring

def test_sb_production_context_wires_strict_roots_and_the_darwin_diff(tmp_path, monkeypatch):
    uid = os.getuid()
    paths = _sb_paths(tmp_path)
    base, root = _sb_folders(tmp_path)
    strict = tmp_path / "strictroot"
    strict.mkdir()
    monkeypatch.setattr(B.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=uid))
    monkeypatch.setattr(sweep, "FOLDERS_BASE", str(base))
    monkeypatch.setattr(sweep, "DEFAULT_ROOTS", (str(strict),))
    monkeypatch.setattr(B, "broker_vm_leftovers", lambda p: [])
    calls = _sb_door(monkeypatch, base)
    ctx = B.production_context(paths)
    assert ctx.candidate_uid == uid

    baseline = ctx.sweep_baseline()
    assert ctx.sweep_leftovers() == []                         # the macOS-owned folder is NOT a strict leftover
    assert ctx.sweep_darwin_changes(baseline) == []

    (root / "T" / "dropped").write_text("x")
    assert ctx.sweep_darwin_changes(baseline) == [str(root / "T" / "dropped")]
    (strict / "dropped").write_text("x")
    assert ctx.sweep_leftovers() == [str(strict / "dropped")]
    # both darwin snapshots came through the door, as the candidate -- never read by the eval identity
    assert calls and all(c[:4] == ["/usr/bin/sudo", "-n", "-u", "zurvancandidate"] and c[-1] == "darwin-snapshot"
                         for c in calls)


# ================================================================ the darwin snapshot is taken AS THE CANDIDATE (gate 4, 2026-11-08)
# The first charged gate-4 run after the 2026-11-07 fix still ended SANDBOX_VIOLATION: the candidate's T/ is 0700,
# so from the eval identity it was OPAQUE and its own mtime was the only evidence -- and a transient temp file
# created and removed by the host-side VM machinery (running as the candidate) moved it at 12:16:57, inside the
# run window. The door now lists the candidate's own folders as the candidate and the broker diffs real entries.

from scripts.eval_seal import candidate_run as CR  # noqa: E402


def _sb_door(monkeypatch, base, rc=None, stdout=None):
    """Route the broker's door call for `darwin-snapshot` through candidate_run.main in-process (the test uid
    plays the candidate); other tool calls are refused. Returns the list of door argv seen."""
    import io
    import subprocess as sp
    calls = []

    def run_tool(cmd, env, *, data=None, timeout=B.CHECK_TIMEOUT):
        calls.append(list(cmd))
        if cmd[-1] != "darwin-snapshot":
            raise OSError("unexpected tool in this test: %r" % (cmd,))
        if rc is not None:
            return sp.CompletedProcess(cmd, rc, stdout or b"", b"")
        buf = io.StringIO()
        monkeypatch.setattr(CR.sys, "stdout", buf)
        code = CR.main(["darwin-snapshot"], darwin_base=str(base))
        return sp.CompletedProcess(cmd, code, buf.getvalue().encode(), b"")
    monkeypatch.setattr(B, "_broker_run_tool", run_tool)
    return calls


def test_sb_snapshot_round_trips_through_its_serialized_form(tmp_path):
    base, root = _sb_folders(tmp_path)
    snap = sweep.snapshot_darwin(os.getuid(), str(base))
    assert snap and sweep.parse_snapshot(sweep.serialize_snapshot(snap), str(base)) == snap
    assert sweep.parse_snapshot(sweep.serialize_snapshot(snap).encode(), str(base)) == snap  # bytes from a pipe


@pytest.mark.parametrize("doc", [
    "", "not json", "[]", "{}",
    '{"schema":"zurvan.z1b.darwin-snapshot.v0","entries":[]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[],"extra":1}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":{}}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["/elsewhere/x",[1,2,3,4,5,false]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a/../../etc",[1,2,3,4,5,false]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a",[1,2,3,4,5]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a",[1,2,3,4,5,0]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a",[1,2,3,4,true,false]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a",[1,2,3,4,-5,false]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a",[1,2,3,4,5.0,false]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a",[1,2,3,4,5,false]],["BASE/a",[1,2,3,4,5,false]]]}',
    '{"schema":"zurvan.z1b.darwin-snapshot.v1","entries":[["BASE/a\\nb",[1,2,3,4,5,false]]]}',
])
def test_sb_a_malformed_snapshot_is_refused_as_a_violation(tmp_path, doc):
    base = str(tmp_path / "folders")
    with pytest.raises(B.SealRefusal) as ei:
        sweep.parse_snapshot(doc.replace("BASE", base), base)
    assert ei.value.code == "SANDBOX_VIOLATION"


def test_sb_a_transient_file_the_vm_machinery_made_and_removed_is_not_a_change(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    before = sweep.snapshot_darwin(uid, str(base))
    (root / "T" / "lima-vz-transient").write_text("x")       # T/ seen AS ITS OWNER: listable, not opaque
    (root / "T" / "lima-vz-transient").unlink()
    assert sweep.diff_snapshots(before, sweep.snapshot_darwin(uid, str(base))) == []


def test_sb_a_residue_in_the_candidates_own_t_is_still_a_change(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    before = sweep.snapshot_darwin(uid, str(base))
    (root / "T" / "sub").mkdir()
    (root / "T" / "sub" / "leak").write_text("query text")
    _sb_bump(root / "C" / "entry")
    assert sweep.diff_snapshots(before, sweep.snapshot_darwin(uid, str(base))) == sorted(
        [str(root / "T" / "sub"), str(root / "T" / "sub" / "leak"), str(root / "C" / "entry")])


def test_sb_door_prints_the_candidates_snapshot_and_refuses_any_other_uid(tmp_path, monkeypatch, capsys):
    base, _root = _sb_folders(tmp_path)
    uid = os.getuid()
    monkeypatch.setattr(CR.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=uid))
    assert CR.main(["darwin-snapshot"], darwin_base=str(base)) == 0
    out = capsys.readouterr().out
    assert sweep.parse_snapshot(out, str(base)) == sweep.snapshot_darwin(uid, str(base))
    monkeypatch.setattr(CR.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=uid + 1))
    assert CR.main(["darwin-snapshot"], darwin_base=str(base)) == 2      # not the candidate: nothing printed
    assert capsys.readouterr().out == ""
    assert CR.main(["darwin-snapshot", "extra"], darwin_base=str(base)) == 2


@pytest.mark.parametrize("rc,stdout", [(2, b""), (3, b""), (0, b"garbage"), (0, b"")])
def test_sb_a_failed_or_garbled_door_snapshot_is_a_violation_before_and_after(tmp_path, monkeypatch, rc, stdout):
    uid = os.getuid()
    paths = _sb_paths(tmp_path)
    base, _root = _sb_folders(tmp_path)
    monkeypatch.setattr(B.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=uid))
    monkeypatch.setattr(sweep, "FOLDERS_BASE", str(base))
    _sb_door(monkeypatch, base, rc=rc, stdout=stdout)
    ctx = B.production_context(paths)
    assert B.broker_sweep_baseline(ctx) is B._BASELINE_FAILED          # before launch
    with pytest.raises(B.SealRefusal):
        ctx.sweep_darwin_changes({})                                    # after teardown
    probe = types.SimpleNamespace(wipe=lambda r: None, sweep_processes=lambda: 0, sweep_leftovers=lambda: [],
                                  sweep_darwin_changes=ctx.sweep_darwin_changes)
    assert B.broker_post_run_violation(probe, "r" * 16, {}) is True


# ================================================================ Spotlight workers started by launchd AS THE CANDIDATE (gate 4, 2026-11-08)
# The second charged gate-4 run (12:31) also ended SANDBOX_VIOLATION: right after it, `ps -U zurvancandidate` showed
# nine /System/.../mdworker_shared processes (Spotlight importers launchd starts for files the run wrote), ~40 s old,
# gone a minute or two later. The zero-process rule counted them. Now: the first check WAITS (bounded) for every
# candidate process to exit; the final check tolerates only a verified Apple worker (kernel exe path, sealed volume).

def test_sb_settle_waits_until_the_count_reaches_zero():
    seq, slept = [3, 2, 0], []
    clock = iter(range(100))
    n = sweep.settle_processes(lambda: seq.pop(0), timeout=50, poll=2,
                               sleep=slept.append, monotonic=lambda: next(clock))
    assert n == 0 and slept == [2, 2] and seq == []


def test_sb_settle_gives_up_at_the_deadline_and_returns_the_live_count():
    t = [0.0]

    def sleep(s):
        t[0] += s
    n = sweep.settle_processes(lambda: 1, timeout=10, poll=2, sleep=sleep, monotonic=lambda: t[0])
    assert n == 1 and t[0] >= 10                        # bounded: a process that never exits is still reported


def test_sb_settle_lets_a_failing_count_propagate():
    def boom():
        raise B.SealRefusal("SANDBOX_VIOLATION")
    with pytest.raises(B.SealRefusal):
        sweep.settle_processes(boom, timeout=10, poll=1, sleep=lambda s: None, monotonic=lambda: 0)


def _sb_ps(pids):
    return lambda cmd: (0, "".join("%d\n" % p for p in pids))


def test_sb_only_a_verified_apple_worker_is_not_counted():
    paths = {11: sweep.SPOTLIGHT_WORKER, 12: "/private/tmp/mdworker_shared",       # same name, wrong file
             13: "/Users/zurvancandidate/x/System/Library/Frameworks/CoreServices.framework/Versions/A/"
                 "Frameworks/Metadata.framework/Versions/A/Support/mdworker_shared"}  # suffix match is not enough
    n = sweep.candidate_processes(os.getuid(), runner=_sb_ps([11, 12, 13]), allow=sweep.SYSTEM_WORKERS,
                                  pid_path=paths.get, alive=lambda p: True)
    assert n == 2


def test_sb_an_unreadable_process_counts_unless_it_has_exited():
    n = sweep.candidate_processes(os.getuid(), runner=_sb_ps([21, 22]), allow=sweep.SYSTEM_WORKERS,
                                  pid_path=lambda p: None, alive=lambda p: p == 21)
    assert n == 1


def test_sb_without_an_allowance_every_process_counts_and_no_path_is_read():
    def never(pid):
        raise AssertionError("pid_path must not be consulted")
    assert sweep.candidate_processes(os.getuid(), runner=_sb_ps([1, 2, 3]), pid_path=never) == 3


def test_sb_the_real_kernel_path_lookup_reads_this_process_and_launchd():
    assert sweep._sweep_pid_path(1) == "/sbin/launchd"
    assert sweep._sweep_pid_path(os.getpid()) == os.path.realpath(__import__("sys").executable)


@pytest.mark.skipif(not os.path.isfile(sweep.SPOTLIGHT_WORKER), reason="not macOS with Spotlight")
def test_sb_the_allowlisted_worker_is_the_real_file_on_the_sealed_system_volume():
    st = os.lstat(sweep.SPOTLIGHT_WORKER)
    assert st.st_uid == 0 and not st.st_mode & 0o022


def _sb_settle_ctx(calls, all_procs, foreign_procs, settle_result=None):
    def settle(count):
        calls.append("settle")
        return count() if settle_result is None else settle_result
    return types.SimpleNamespace(
        wipe=lambda r: calls.append("wipe"),
        sweep_processes=lambda: calls.append("procs") or all_procs.pop(0),
        sweep_settle=settle,
        sweep_foreign_processes=lambda: calls.append("foreign") or foreign_procs.pop(0),
        sweep_leftovers=lambda: calls.append("leftovers") or [],
        sweep_darwin_changes=lambda b: calls.append("darwin") or [])


def test_sb_post_run_settles_first_then_sweeps_then_checks_foreign_processes():
    calls = []
    assert B.broker_post_run_violation(_sb_settle_ctx(calls, [], [0, 0]), "r" * 16, {}) is False
    # the settle waits on FOREIGN processes (Option A): Apple's per-user agents never count
    assert calls == ["wipe", "settle", "foreign", "leftovers", "darwin", "foreign"]


def test_sb_a_spotlight_worker_launchd_starts_during_the_sweep_is_not_a_violation():
    # launchd starts an importer during the sweep: the foreign (non-Apple) count stays 0 at both checks
    assert B.broker_post_run_violation(_sb_settle_ctx([], [], [0, 0]), "r" * 16, {}) is False


def test_sb_a_foreign_process_at_the_final_check_is_a_violation():
    assert B.broker_post_run_violation(_sb_settle_ctx([], [], [0, 1]), "r" * 16, {}) is True


def test_sb_a_process_that_never_exits_is_a_violation_and_the_fs_sweep_never_runs():
    calls = []
    assert B.broker_post_run_violation(_sb_settle_ctx(calls, [], [], settle_result=1), "r" * 16, {}) is True
    assert calls == ["wipe", "settle"]


def test_sb_without_the_new_seams_the_old_strict_rule_applies():
    calls = []
    ctx = _sb_proc_ctx([0, 1], calls)            # no sweep_settle / sweep_foreign_processes on this ctx
    assert B.broker_post_run_violation(ctx, "r" * 16, {}) is True
    assert calls == ["wipe", "procs", "leftovers", "darwin", "procs"]


def test_sb_production_context_wires_the_settle_and_the_verified_worker_allowance(tmp_path, monkeypatch):
    uid = os.getuid()
    monkeypatch.setattr(B.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=uid))
    ctx = B.production_context(_sb_paths(tmp_path))
    assert ctx.sweep_settle is sweep.settle_processes
    seen = {}

    def fake(cand_uid, runner=None, allow=frozenset(), pid_path=None, alive=None):
        seen["allow"] = allow
        return 0
    monkeypatch.setattr(sweep, "candidate_processes", fake)
    assert ctx.sweep_foreign_processes() == 0 and seen["allow"] == sweep.SYSTEM_WORKERS
    assert ctx.sweep_processes() == 0 and seen["allow"] == frozenset()   # the settle counts EVERY process


# ================================================================ which arm fired: counts only, in the private errors.log

@pytest.mark.parametrize("ctx_over,want", [
    (dict(settle_result=2), "processes_did_not_settle n=2 exe=unknown"),
    (dict(leftovers=["/private/tmp/a", "/private/tmp/b"]), "strict_leftovers n=2"),
    (dict(changes=["/private/var/folders/6f/h/T/q-text-chosen-by-candidate", "/private/var/folders/6f/h/T/x",
                   "/private/var/folders/6f/h/C/y"]), "darwin_changes n=3 C:1,T:2"),
    (dict(foreign=[0, 1]), "foreign_processes n=1 exe=unknown"),
])
def test_sb_the_violation_note_names_the_arm_with_counts_only(ctx_over, want):
    notes = []
    ctx = types.SimpleNamespace(
        wipe=lambda r: None, sweep_processes=lambda: 0,
        sweep_settle=lambda count: ctx_over.get("settle_result", count()),
        sweep_leftovers=lambda: list(ctx_over.get("leftovers", [])),
        sweep_darwin_changes=lambda b: list(ctx_over.get("changes", [])),
        sweep_foreign_processes=lambda: foreign_seq.pop(0))
    foreign_seq = list(ctx_over.get("foreign", [0, 0]))
    assert B.broker_post_run_violation(ctx, "r" * 16, {}, note=notes.append) is True
    assert notes == [want]
    assert "q-text" not in notes[0] and "/" not in notes[0]       # no path, no name ever reaches the note


def test_sb_a_clean_sweep_writes_no_note_and_a_broken_note_never_changes_the_verdict():
    notes = []
    ctx = _sb_settle_ctx([], [], [0, 0])
    assert B.broker_post_run_violation(ctx, "r" * 16, {}, note=notes.append) is False and notes == []

    def broken(text):
        raise OSError("disk full")
    assert B.broker_post_run_violation(_sb_settle_ctx([], [], [0, 1]), "r" * 16, {}, note=broken) is True
    assert B.broker_post_run_violation(_sb_settle_ctx([], [], [0, 0]), "r" * 16, {}, note=broken) is False


def test_sb_a_sweep_exception_is_noted_by_type_only():
    notes = []

    def boom():
        raise OSError("/secret/path/in/the/message")
    ctx = types.SimpleNamespace(wipe=lambda r: None, sweep_processes=boom)
    assert B.broker_post_run_violation(ctx, "r" * 16, {}, note=notes.append) is True
    assert notes == ["sweep_error OSError"]


def test_sb_a_real_violation_records_its_arm_in_the_private_errors_log(tmp_path):
    E = _t10_build(tmp_path)
    _t10_refused(_t10_run(E, ctx=_t10_ctx(E, sweep_processes=lambda: 3)), "SANDBOX_VIOLATION")
    log = (E.paths.runs_dir / "errors.log").read_text()
    assert "post-run sweep " in log and "processes_did_not_settle n=3" in log
    assert oct(os.lstat(str(E.paths.runs_dir / "errors.log")).st_mode & 0o777) == "0o600"



# ================================================================ Option A: a directory nobody else can enter is private (2026-11-08)
# Gate 4 failed three times on macOS's own per-user services (Spotlight importers, lsd, distnoted) writing into the
# candidate's 0700 T/ and C/ (and data vaults in 0/). Raouf chose Option A: judge by who could read it. A private
# directory is tracked by identity and mode only; anything another identity can enter keeps the strict diff.

def _sb_private_T(tmp_path):
    base, root = _sb_folders(tmp_path)
    t = root / "T"
    (t / "existing").write_text("x")
    os.chmod(str(t), 0o700)
    return base, root, t


def test_sb_content_inside_a_private_directory_is_not_tracked(tmp_path):
    base, root, t = _sb_private_T(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    assert snap[str(t)][5] is True and not any(k.startswith(str(t) + os.sep) for k in snap)
    (t / "mdworker-temp").write_text("x")                  # what Spotlight/lsd/distnoted do as the candidate
    (t / "sub").mkdir()
    (t / "sub" / "cache").write_text("y")
    _sb_bump(t / "existing")
    assert sweep.darwin_changes(uid, snap, str(base)) == []


@pytest.mark.parametrize("mode", [0o750, 0o710, 0o701, 0o755])
def test_sb_opening_a_private_directory_to_group_or_others_is_a_change(tmp_path, mode):
    base, root, t = _sb_private_T(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    os.chmod(str(t), mode)                                   # staff (the dev's group) or everyone may now enter
    assert str(t) in sweep.darwin_changes(uid, snap, str(base))


def test_sb_an_acl_added_to_a_private_directory_is_a_change(tmp_path):
    import subprocess as sp
    base, root, t = _sb_private_T(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    assert sp.run(["/bin/chmod", "+a", "everyone allow list,search,read", str(t)]).returncode == 0
    changes = sweep.darwin_changes(uid, snap, str(base))
    assert str(t) in changes and str(t / "existing") in changes   # no longer private: its contents now count


def test_sb_a_new_private_directory_in_a_traversable_folder_is_still_a_new_path(tmp_path):
    base, root = _sb_folders(tmp_path)
    uid = os.getuid()
    snap = sweep.snapshot_darwin(uid, str(base))
    (root / "X" / "hidden").mkdir(mode=0o700)
    assert sweep.darwin_changes(uid, snap, str(base)) == [str(root / "X" / "hidden")]


@_sb_needs_nonroot
def test_sb_a_mode_000_directory_is_private_and_its_content_is_not_tracked(tmp_path):
    base, root, t = _sb_private_T(tmp_path)
    uid = os.getuid()
    os.chmod(str(t), 0o000)
    try:
        snap = sweep.snapshot_darwin(uid, str(base))
        os.chmod(str(t), 0o700)
        (t / "dropped").write_text("x")
        os.chmod(str(t), 0o000)
        assert sweep.darwin_changes(uid, snap, str(base)) == []
    finally:
        os.chmod(str(t), 0o700)


def test_sb_the_acl_probe_fails_closed():
    assert sweep._sweep_has_acl("/nonexistent/zurvan/acl/probe") is True   # cannot tell -> treated as open



def test_sb_the_settle_waits_on_foreign_processes_not_on_apples_agents():
    # lsd/distnoted stay up for half an hour as the candidate; waiting for ALL processes would always time out
    seen = []
    ctx = types.SimpleNamespace(wipe=lambda r: None, sweep_processes=lambda: 3,
                                sweep_settle=lambda count: seen.append(count) or count(),
                                sweep_foreign_processes=lambda: 0, sweep_leftovers=lambda: [],
                                sweep_darwin_changes=lambda b: [])
    assert B.broker_post_run_violation(ctx, "r" * 16, {}) is False
    assert seen == [ctx.sweep_foreign_processes]


def test_sb_the_foreign_report_prints_only_sealed_volume_paths():
    paths = {1: "/usr/libexec/lsd", 2: "/usr/bin/python3", 3: "/Users/zurvancandidate/l/evil", 4: None,
             5: "/System/x y"}
    rep = sweep.foreign_process_report(os.getuid(), runner=_sb_ps([1, 2, 3, 4, 5]), pid_path=paths.get,
                                       alive=lambda p: True)
    assert rep == "/usr/bin/python3,other,unreadable"              # lsd allowed; candidate-chosen names hidden


def test_sb_the_allowlist_is_exactly_the_observed_apple_workers():
    # every entry was seen live AS THE CANDIDATE after a run; adding one is a reviewed decision, never a prefix
    assert sweep.SYSTEM_WORKERS == frozenset({
        sweep.SPOTLIGHT_WORKER, sweep._METADATA_SUPPORT + "mdbulkimport", "/usr/sbin/distnoted", "/usr/libexec/lsd",
        "/usr/sbin/cfprefsd", "/usr/libexec/trustd", "/usr/libexec/secinitd", "/usr/libexec/pkd",
        "/usr/libexec/containermanagerd", "/usr/libexec/secd"})
    assert "/usr/bin/python3" not in sweep.SYSTEM_WORKERS and "/bin/sh" not in sweep.SYSTEM_WORKERS


def test_sb_every_allowed_worker_is_a_root_owned_file_on_the_sealed_volume():
    for path in sorted(sweep.SYSTEM_WORKERS):
        if not os.path.exists(path):
            pytest.skip("not this macOS: %s" % path)
        st = os.lstat(path)
        assert path.startswith(sweep._SEALED_PREFIXES) and st.st_uid == 0 and not st.st_mode & 0o022, path


# ================================================================ where a CANDIDATE_FAILED run stopped (gate 4, 2026-11-08 13:17)

def test_sb_a_candidate_crash_records_the_stage_and_query_number_but_no_text(tmp_path):
    E = _t10_build(tmp_path)
    E.cand_cfg.update(mode="crash", at=3)
    _t10_refused(_t10_run(E), "CANDIDATE_FAILED")
    log = (E.paths.runs_dir / "errors.log").read_text()
    line = [ln for ln in log.splitlines() if "candidate_failed" in ln][-1]
    assert "stage=query qid=2 step=read" in line and "exc=SealRefusal:CANDIDATE_FAILED" in line
    assert not any(i["query"] in log for i in E.holdout)                 # never a query, never an answer


def test_sb_a_launch_failure_records_the_launch_stage(tmp_path):
    E = _t10_build(tmp_path)

    def launch(run_id, corpus_sha, commit):
        B._LAUNCH_PROGRESS["stage"] = "provision"            # what broker_vm_launch sets before provisioning
        raise B.SealRefusal("CANDIDATE_FAILED")
    _t10_refused(_t10_run(E, ctx=_t10_ctx(E, launch_candidate=launch)), "CANDIDATE_FAILED")
    log = (E.paths.runs_dir / "errors.log").read_text()
    assert "candidate_failed stage=provision qid=- step=- elapsed_s=- rc=- exc=SealRefusal:CANDIDATE_FAILED" in log


def test_sb_the_failure_note_only_admits_known_stage_and_step_names():
    note = B.broker_failure_note({"stage": "evil text", "step": "q=secret", "qid": "7", "rc": "x"},
                                 ValueError("the holdout query text"))
    assert note == "candidate_failed stage=- qid=- step=- elapsed_s=- rc=- exc=ValueError"


def test_sb_broker_vm_launch_marks_each_stage(monkeypatch):
    from scripts.eval_seal import vm_runner as V
    seen = []
    monkeypatch.setattr(V, "vm_start", lambda rid, paths: seen.append(B._LAUNCH_PROGRESS["stage"]))
    monkeypatch.setattr(B, "broker_push_candidate_tree", lambda *a: seen.append(B._LAUNCH_PROGRESS["stage"]))
    monkeypatch.setattr(B, "broker_provision_corpus", lambda *a: seen.append(B._LAUNCH_PROGRESS["stage"]))
    monkeypatch.setattr(V, "vm_launch", lambda *a, **k: seen.append(B._LAUNCH_PROGRESS["stage"]) or "proc")
    assert B.broker_vm_launch("r" * 16, None, "c" * 64, "d" * 40) == "proc"
    assert seen == ["vm_start", "push_tree", "provision", "launch"]


# ================================================================ the candidate must reach the stage dir (gate 4, 2026-11-08)
# The 13:17 charged run ended CANDIDATE_FAILED ~150 ms after the VM was READY: the door's vm-push-tree could not open
# the staged bundle because the installed sealed identities had PrimaryGroupID 20 (staff), so the candidate was not in
# the zurvaneval:zurvancandidate 0750 stage dir's group. No check caught it; seal-check now asks the candidate itself.

def test_sb_stage_probe_reports_ok_when_the_stage_dir_can_be_listed(tmp_path, capsys):
    p = _sb_paths(tmp_path)
    p.stage_dir.mkdir(parents=True, exist_ok=True)
    (p.stage_dir / "someone.bundle").write_text("x")
    assert CR.main(["stage-probe"], paths=p) == 0
    assert capsys.readouterr().out == "OK\n"                      # a verdict only: never a file name


def test_sb_stage_probe_reports_denied_when_the_stage_dir_cannot_be_listed(tmp_path, capsys):
    p = _sb_paths(tmp_path)
    p.stage_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(p.stage_dir), 0o000)
    try:
        assert CR.main(["stage-probe"], paths=p) == 0
        assert capsys.readouterr().out == "DENIED\n"
    finally:
        os.chmod(str(p.stage_dir), 0o700)


def test_sb_stage_probe_reports_denied_when_the_stage_dir_is_missing(tmp_path, capsys):
    p = _sb_paths(tmp_path)
    assert CR.main(["stage-probe"], paths=p) == 0
    assert capsys.readouterr().out == "DENIED\n"
    assert CR.main(["stage-probe", "extra"], paths=p) == 2


@pytest.mark.parametrize("rc,out,want", [
    (0, b"OK\n", True), (0, b"DENIED\n", False), (2, b"OK\n", False), (0, b"OK\nOK\n", False), (0, b"", False),
])
def test_sb_production_stage_access_asks_the_door_as_the_candidate(tmp_path, monkeypatch, rc, out, want):
    import subprocess as sp
    paths = _sb_paths(tmp_path)
    monkeypatch.setattr(B.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=os.getuid()))
    calls = []

    def run_tool(cmd, env, *, data=None, timeout=B.CHECK_TIMEOUT):
        calls.append(list(cmd))
        return sp.CompletedProcess(cmd, rc, out, b"")
    monkeypatch.setattr(B, "_broker_run_tool", run_tool)
    ctx = B.production_context(paths)
    assert ctx.candidate_stage_access() is want
    assert calls == [["/usr/bin/sudo", "-n", "-u", "zurvancandidate", str(paths.broker_bin / "zurvan-candidate-run"),
                      "stage-probe"]]


def test_sb_production_stage_access_is_false_when_the_door_cannot_run(tmp_path, monkeypatch):
    paths = _sb_paths(tmp_path)
    monkeypatch.setattr(B.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=os.getuid()))

    def run_tool(cmd, env, *, data=None, timeout=B.CHECK_TIMEOUT):
        raise OSError("sudo refused")
    monkeypatch.setattr(B, "_broker_run_tool", run_tool)
    assert B.production_context(paths).candidate_stage_access() is False


def test_sb_seal_check_fails_closed_without_a_stage_access_seam():
    assert B._broker_check_candidate_stage(None, types.SimpleNamespace()) is False
    assert B._broker_check_candidate_stage(None, types.SimpleNamespace(candidate_stage_access=None)) is False
    assert B._broker_check_candidate_stage(None, types.SimpleNamespace(candidate_stage_access=lambda: "OK")) is False
    assert B._broker_check_candidate_stage(None, types.SimpleNamespace(candidate_stage_access=lambda: True)) is True
