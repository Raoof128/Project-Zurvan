//! The corpus walk Python does with `glob.glob(dir + "/**/*.md", recursive=True)`,
//! in the SAME order: pre-order over directories, each directory's matching
//! entries in `readdir` order, dot-entries skipped, symlinked directories
//! followed. Verified on the live store 2026-10-19: a Python model of this
//! walk reproduced glob's order over all 11,912 files (not name-sorted).
//!
//! Keyword search depends on this order: its scores are small integers, so
//! ties are everywhere and a tie keeps traversal order.

use std::path::{Path, PathBuf};

/// Paths (absolute, `base`-joined) of every `*.md` entry under `top`, in glob order.
pub fn glob_md(top: &Path) -> Vec<PathBuf> {
    glob_md_entries(top).into_iter().map(|e| e.path).collect()
}

/// One `*.md` entry of the walk: the path as walked, the canonical (stored)
/// path of its directory, its stored leaf name, and whether the leaf itself
/// is a symlink. The keyword cache gates from these without re-resolving.
pub struct MdEntry {
    pub path: PathBuf,
    pub dir_canonical: PathBuf,
    pub name: String,
    pub is_symlink: bool,
}

/// `glob_md` with each entry's resolved directory, in the same order.
pub fn glob_md_entries(top: &Path) -> Vec<MdEntry> {
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();
    if top.is_dir() {
        visit(top, &mut out, &mut seen);
    }
    out
}

/// Each REAL directory is walked once (by canonical path), so a symlink loop
/// cannot repeat the corpus; the live store has no symlinks, so glob order is
/// unaffected there.
fn visit(dir: &Path, out: &mut Vec<MdEntry>, seen: &mut std::collections::HashSet<PathBuf>) {
    let Ok(canonical) = std::fs::canonicalize(dir) else { return };
    if !seen.insert(canonical.clone()) {
        return;
    }
    let Ok(rd) = std::fs::read_dir(dir) else { return };
    let entries: Vec<_> = rd
        .filter_map(Result::ok)
        .map(|e| {
            let name = e.file_name().to_string_lossy().into_owned();
            (name, e.path(), e.file_type().ok())
        })
        .filter(|(name, _, _)| !name.starts_with('.'))
        .collect();
    // glob's "*.md" matches any entry name (files and directories alike),
    // case-sensitively (posix normcase is the identity).
    for (name, path, kind) in &entries {
        if name.ends_with(".md") {
            out.push(MdEntry {
                path: path.clone(),
                dir_canonical: canonical.clone(),
                name: name.clone(),
                is_symlink: kind.is_some_and(|t| t.is_symlink()),
            });
        }
    }
    // Reuse the type from readdir. Only links and unknown types need a
    // following stat, and visiting in a second pass preserves glob order.
    for (_, path, kind) in &entries {
        let directory = match kind {
            Some(t) if !t.is_symlink() => t.is_dir(),
            _ => path.is_dir(),
        };
        if directory {
            visit(path, out, seen);
        }
    }
}

/// Repo-relative path with `/` separators.
pub fn rel(root: &Path, p: &Path) -> String {
    p.strip_prefix(root).unwrap_or(p).to_string_lossy().into_owned()
}

/// `scripts/chunk.py::scan_markdown_files`: wiki/ + docs/ (skipping any `raw`
/// or `traces` segment and the `docs/evaluation/retrieval` prefix), then the
/// root index files that exist.
pub const ROOT_INDEX_FILES: [&str; 3] = ["README.md", "AGENTS.md", "CLAUDE.md"];
pub const EXCLUDED_PATH_PREFIXES: [&str; 1] = ["docs/evaluation/retrieval"];

pub fn scan_markdown_files(root: &Path) -> Vec<String> {
    let mut files = Vec::new();
    for top in ["wiki", "docs"] {
        for p in glob_md(&root.join(top)) {
            let r = rel(root, &p);
            if r.split('/').any(|seg| seg == "raw" || seg == "traces") {
                continue;
            }
            if EXCLUDED_PATH_PREFIXES.iter().any(|x| r == *x || r.starts_with(&format!("{x}/"))) {
                continue;
            }
            files.push(r);
        }
    }
    for name in ROOT_INDEX_FILES {
        if root.join(name).is_file() {
            files.push(name.to_string());
        }
    }
    files
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn walk_keeps_leaf_links_and_follows_directory_links_after_files() {
        use std::os::unix::fs::symlink;
        let dir = tempfile::tempdir().unwrap();
        let wiki = dir.path().join("wiki");
        let other = dir.path().join("other");
        std::fs::create_dir(&wiki).unwrap();
        std::fs::create_dir(&other).unwrap();
        std::fs::write(other.join("nested.md"), "x").unwrap();
        symlink(&other, wiki.join("linked")).unwrap();
        symlink(other.join("nested.md"), wiki.join("leaf.md")).unwrap();
        std::fs::write(wiki.join(".hidden.md"), "x").unwrap();
        let entries = glob_md_entries(&wiki);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].path, wiki.join("leaf.md"));
        assert!(entries[0].is_symlink);
        assert_eq!(entries[1].path, wiki.join("linked/nested.md"));
        assert!(!entries[1].is_symlink);
    }

    #[test]
    fn glob_md_terminates_on_a_symlink_loop() {
        let dir = tempfile::tempdir().unwrap();
        let wiki = dir.path().join("wiki");
        std::fs::create_dir_all(wiki.join("sub")).unwrap();
        std::fs::write(wiki.join("a.md"), "x").unwrap();
        std::fs::write(wiki.join("sub/b.md"), "x").unwrap();
        std::os::unix::fs::symlink(&wiki, wiki.join("sub/loop")).unwrap();
        let found = glob_md(&wiki);
        // Each real directory is walked once: the OS stops a loop only after
        // ~40 hops, collecting the same files again on every lap.
        assert_eq!(found.len(), 2, "{found:?}");
        assert!(found.iter().any(|p| p.ends_with("a.md")) && found.iter().any(|p| p.ends_with("sub/b.md")));
    }
}
