"""Git plumbing for the commit gate: staged post-images and sink labelling.

Scanning diff hunks is unsafe and this module exists to avoid it. A protected
span can be assembled across a changed/unchanged boundary, split across two
hunks, or moved by a rename that produces no textual diff at all. The gate
therefore scans the COMPLETE staged post-image of every changed path.
"""
import subprocess
from pathlib import Path

from scripts.chunk import EXCLUDED_PATH_PREFIXES, ROOT_INDEX_FILES

# Paths the indexer reads. A file here is a RETRIEVAL_CORPUS member as well as a
# PUBLIC_ARTIFACT when tracked — labels are non-exclusive and deny overrides
# allow, so both must be reported or the stricter rule never fires.
INDEXED_PREFIXES = ("wiki/", "docs/")


def _git(repo, *args) -> bytes:
    return subprocess.run(["git", *args], cwd=str(repo), check=True,
                          stdout=subprocess.PIPE).stdout


def sinks_for(path: str):
    """Every sink label that applies to a repository path."""
    labels = ["PUBLIC_ARTIFACT"]
    posix = path.replace("\\", "/")
    excluded = any(posix == p or posix.startswith(p + "/") for p in EXCLUDED_PATH_PREFIXES)
    indexed = (any(posix.startswith(p) for p in INDEXED_PREFIXES) or posix in ROOT_INDEX_FILES)
    if indexed and not excluded:
        labels.append("RETRIEVAL_CORPUS")
    return labels


def staged_blobs(repo):
    """[(path, change_type, post_image_bytes)] for everything staged.

    Deletions are skipped: they have no post image and cannot move bytes INTO a
    sink. Renames are included under their NEW path with full content, which is
    the case a diff-driven scanner misses entirely.
    """
    out = _git(repo, "diff", "--cached", "--name-status", "-M", "-z").decode("utf-8")
    fields = [f for f in out.split("\0") if f != ""]
    results, i = [], 0
    while i < len(fields):
        status = fields[i]
        code = status[0]
        if code in ("R", "C"):                 # rename/copy: old NUL new
            path = fields[i + 2]
            i += 3
        else:
            path = fields[i + 1]
            i += 2
        if code == "D":
            continue
        try:
            data = _git(repo, "show", f":{path}")
        except subprocess.CalledProcessError:
            continue                            # not in the index; nothing to scan
        results.append((path, {"R": "rename", "C": "copy", "A": "add"}.get(code, "modify"), data))
    return results


def scan_staged(boundary_root, repo=None, baseline=None):
    """Scan every staged post-image against the sinks its path belongs to.

    Returns [(path, change_type, Verdict)] for BLOCKED paths only.

    ONE scan session covers the whole staged set, so the protected corpus is
    loaded and validated once per commit rather than once per file. Every path
    is therefore judged against the same view of protected state — and every
    path IS judged: there is no fail-fast, because an author who stages ten
    files deserves to see all ten verdicts, not the first one ten times.

    `baseline`, when supplied, is an accepted-sink snapshot the caller captured
    BEFORE staging. It is frozen for the batch and candidates are never added to
    it; otherwise staging the same leak twice would let the first copy make the
    second one "already public".
    """
    from scripts.boundary.session import ScanSession
    repo = Path(repo or ".")
    staged = staged_blobs(repo)
    if not staged:
        return []
    blocked = []
    with ScanSession(boundary_root, baseline=baseline) as session:
        for path, change, data in staged:
            verdict = session.scan(data, sinks_for(path))
            if verdict.blocked:
                blocked.append((path, change, verdict))
    return blocked


class AuditResult:
    """What `audit_tracked` found. `unreadable` is reported, never dropped:
    a tracked file the audit could not read was not audited."""

    __slots__ = ("blocked", "unreadable", "n_tracked")

    def __init__(self, blocked, unreadable, n_tracked):
        self.blocked, self.unreadable, self.n_tracked = blocked, unreadable, n_tracked


def tracked_paths(repo):
    """Every tracked path, exactly. `-z` because a path may contain whitespace:
    the CLI used to `.split()` plain output, so a path with a space came back as
    fragments that failed to open and were silently skipped."""
    raw = _git(repo, "ls-files", "-z")
    return [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]


def audit_tracked(boundary_root, repo) -> AuditResult:
    """Re-scan every tracked file against ONE frozen view of the store.

    One `batch_scan`, not a ScanSession per file: per-file sessions re-opened,
    re-validated and re-loaded the registry for each of 669 files, and a rebuild
    landing mid-audit would have judged early and late files against different
    registries — an audit that is not of one thing.

    Unlike the commit gate this has no sink baseline: material already in a
    public file IS reported, so a frozen artifact that predates a protection
    rule stays visible here rather than being exempted.
    """
    from scripts.boundary.session import batch_scan
    repo = Path(repo)
    paths = tracked_paths(repo)
    items, unreadable = [], []
    for rel in paths:
        try:
            data = (repo / rel).read_bytes()
        except OSError:
            unreadable.append(rel)
            continue
        items.append((rel, data, sinks_for(rel)))
    verdicts = batch_scan(boundary_root, items)
    blocked = [rel for rel, v in verdicts if v.blocked]
    return AuditResult(blocked=blocked, unreadable=unreadable, n_tracked=len(paths))
