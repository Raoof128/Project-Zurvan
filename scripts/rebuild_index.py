import os
import subprocess
import stat
from pathlib import Path


def _gitignored(rel_paths: list[str], cwd: str) -> set[str]:
    """Ask Git once, with exact path bytes even for quoted and non-ASCII titles."""
    if not rel_paths:
        return set()
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"],
            input=b"".join(os.fsencode(name) + b"\0" for name in rel_paths),
            capture_output=True,
            cwd=cwd,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return set(rel_paths)
    # Git exits 1 for no matches. A failure cannot authorize private titles.
    if result.returncode not in (0, 1):
        return set(rel_paths)
    return {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}


def _unchanged(path: Path, expected: bytes) -> bool:
    # A byte-identical rewrite would advance the ledger and wake both publishers.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, "rb") as current:
        info = os.fstat(current.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError("navigation index must be a regular file")
        if info.st_nlink != 1:
            raise PermissionError("refused a hard-linked navigation index")
        return info.st_size == len(expected) and current.read(len(expected) + 1) == expected


def rebuild_index(wiki_dir=None):
    # The STORE's wiki, not the cwd's: run from another directory this wrote
    # (or failed to write) a stray wiki/index.md there.
    if wiki_dir is None:
        from scripts.config import PROJECT_ROOT
        wiki_dir = str(PROJECT_ROOT / "wiki")
    from scripts.knowledge_revision import require_active_operation
    from scripts.safe_write import is_safe_path, write_file_safely

    wiki_dir = os.path.abspath(wiki_dir)
    index_path = Path(wiki_dir) / "index.md"
    if not is_safe_path(index_path) or index_path.is_symlink():
        raise PermissionError("refused unsafe navigation index path")
    require_active_operation("rebuild_index", root=Path(wiki_dir).parent)

    categories = {
        "sources": [],
        "concepts": [],
        "entities": [],
        "claims": [],
        "contradictions": [],
        "experiments": [],
        "decisions": []
    }

    # Collect candidate pages, then drop any that git ignores (private/ingested)
    # so the index only ever references trackable pages.
    candidates = []  # (cat, file, rel_path)
    for cat in categories.keys():
        cat_dir = os.path.join(wiki_dir, cat)
        if os.path.isdir(cat_dir) and not os.path.islink(cat_dir):
            for file in os.listdir(cat_dir):
                if file.endswith(".md") and "\n" not in file and "\r" not in file:
                    candidates.append((cat, file, os.path.join(wiki_dir, cat, file)))

    repo_root = os.path.dirname(os.path.abspath(wiki_dir))
    ignored = _gitignored([c[2] for c in candidates], repo_root)
    for cat, file, rel in candidates:
        if rel not in ignored:
            categories[cat].append(file)
                    
    parts = ["# Wiki Index\n\nWelcome to the local LLM Wiki.\n\n## Navigation\n- [Overview](overview.md)\n- [Open Questions](open-questions.md)\n- [Log](log.md)\n\n"]
    for cat, files in categories.items():
        if files:
            parts.append(f"## {cat.capitalize()}\n")
            for file in sorted(files):
                parts.append(f"- [{file}]({cat}/{file})\n")
            parts.append("\n")

    # Through the barrier (filed 2026-09-28): wiki/index.md is knowledge, and a
    # raw open() here left drift the next managed write minted as external.
    content = "".join(parts)
    if _unchanged(index_path, content.encode("utf-8")):
        print(f"Already current: {index_path}")
        return
    if not write_file_safely(str(index_path), content):
        raise PermissionError(f"refused unsafe index write: {index_path}")
    print(f"Rebuilt {index_path} successfully.")

if __name__ == "__main__":
    from scripts import knowledge_revision as kr
    with kr.operation(writer="cli"):
        rebuild_index()
