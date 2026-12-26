//! Resolve keys from the configured store's own pages. The cache is per
//! SearchState, never shared across roots. It is only a list of candidates:
//! re-authorize and re-read each match before using its key or status.
use super::router::Route;
use crate::claims::{CLAIMS_PREFIX, NONCURRENT};
use crate::security::{allowed_canonical, open_target};
use crate::store::{generation, Generation};
use std::collections::{HashMap, HashSet};
use std::ffi::{CString, OsStr};
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex};

const MAX_PAGES: usize = 10;
const ROOT_DOCS: [&str; 4] = ["README.md", "AGENTS.md", "CLAUDE.md", "CHANGELOG.md"];

#[derive(Default)]
pub(crate) struct ResolverCache {
    claims: KeyCache,
    hashes: KeyCache,
}

type Entries = Vec<(String, String)>;
type KeyCache = Mutex<Option<(Generation, Arc<Entries>)>>;

pub(super) struct Resolution {
    pub status: &'static str,
    pub claim_status: Option<String>,
    pub pages: Vec<String>,
    pub partial_paths: Vec<String>,
}

fn target(root: &Path, rel: &str) -> Option<PathBuf> {
    // Stored paths in a selected index are data, not authorization. Block
    // aliases through ".." even when the path would resolve inside the root.
    if !rel.ends_with(".md") || rel.split('/').any(|s| matches!(s, "." | ".." | "")) {
        return None;
    }
    open_target(root, rel, false).ok().filter(|p| p.is_file())
}

pub(super) fn visible(root: &Path, rel: &str, explicit_claim: bool) -> bool {
    let Some(path) = target(root, rel) else {
        return false;
    };
    let Ok(stored) = path.strip_prefix(root) else {
        return false;
    };
    if stored.starts_with("wiki/claims") || rel.starts_with(CLAIMS_PREFIX) {
        // Resolving an explicit claim key retains the fact that a record is
        // historical. An alias or a normal search must not evade that filter.
        if explicit_claim {
            return rel.starts_with(CLAIMS_PREFIX) && stored == Path::new(rel);
        }
        let Ok(header) = front(root, &path) else {
            return false;
        };
        return !matches!(
            header.get("authority").map(String::as_str),
            Some("structured")
        ) || !header
            .get("status")
            .is_some_and(|s| NONCURRENT.contains(&s.as_str()));
    }
    true
}

pub(super) fn decision_exists(root: &Path, slug: &str) -> bool {
    target(root, &format!("wiki/decisions/{slug}.md")).is_some()
}

const READ_FLAGS: i32 = libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC;

/// Open one child of an already pinned directory. A check on the leaf
/// alone would follow a symlink substituted for any ancestor after resolve.
fn child(parent: &File, name: &OsStr, dir: bool) -> io::Result<File> {
    if name.is_empty() || name == "." || name == ".." || name.as_bytes().contains(&b'/') {
        return Err(io::Error::other("invalid page component"));
    }
    let name = CString::new(name.as_bytes())?;
    let flags = READ_FLAGS | if dir { libc::O_DIRECTORY } else { 0 };
    // SAFETY: parent and the NUL-terminated single component outlive openat.
    // O_CREAT is absent, so no variadic mode argument is required.
    let fd = unsafe { libc::openat(parent.as_raw_fd(), name.as_ptr(), flags) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: a successful openat returned a fresh descriptor owned here.
    Ok(unsafe { File::from_raw_fd(fd) })
}

fn pin_dir(root: &Path, dir: &Path) -> io::Result<File> {
    let rel = dir
        .strip_prefix(root)
        .map_err(|_| io::Error::other("outside store"))?;
    let mut parent = OpenOptions::new()
        .read(true)
        .custom_flags(READ_FLAGS | libc::O_DIRECTORY)
        .open(root)?;
    for part in rel.components() {
        let Component::Normal(name) = part else {
            return Err(io::Error::other("invalid page directory"));
        };
        parent = child(&parent, name, true)?;
    }
    Ok(parent)
}

fn front(root: &Path, path: &Path) -> io::Result<HashMap<String, String>> {
    let parent = path
        .parent()
        .ok_or_else(|| io::Error::other("missing page directory"))?;
    front_in(&pin_dir(root, parent)?, path)
}

fn front_in(parent: &File, path: &Path) -> io::Result<HashMap<String, String>> {
    // No general YAML loader and no whole-page reads. O_NONBLOCK keeps a
    // last-moment substitution of a named pipe from hanging the server.
    let name = path
        .file_name()
        .ok_or_else(|| io::Error::other("missing page name"))?;
    let file = child(parent, name, false)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::other("expected a regular page"));
    }
    let mut out = HashMap::new();
    let mut lines = BufReader::new(file.take(64 * 1024)).lines();
    if !lines
        .next()
        .transpose()?
        .is_some_and(|line| line.trim() == "---")
    {
        return Ok(out);
    }
    for line in lines.take(80) {
        let line = line?;
        if line.trim() == "---" {
            break;
        }
        let Some((key, value)) = line.split_once(':') else {
            continue;
        };
        if matches!(
            key,
            "claim_id" | "legacy_id" | "status" | "authority" | "hash"
        ) {
            let value = value.trim().trim_matches('"').trim_matches('\'');
            if !value.is_empty() && value.len() <= 128 && !value.contains(char::is_control) {
                out.insert(key.to_string(), value.to_string());
            }
        }
    }
    Ok(out)
}

fn directory(root: &Path, rel: &str) -> io::Result<Option<PathBuf>> {
    let path = root.join(rel);
    let stored = match path.canonicalize() {
        Ok(p) => p,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    // Never enumerate a symlinked directory or a forbidden subtree.
    Ok((stored == path && allowed_canonical(root, &stored, false)).then_some(stored))
}

fn read_keys(root: &Path, base: &Path, claims: bool) -> io::Result<Entries> {
    let parent = pin_dir(root, base)?;
    let mut pages = Vec::new();
    for entry in fs::read_dir(base)? {
        let entry = entry?;
        if entry.file_type()?.is_file() && entry.path().extension().is_some_and(|s| s == "md") {
            pages.push(entry.path());
        }
    }
    pages.sort();
    let mut entries = Vec::new();
    let mut seen = HashSet::new();
    for page in pages {
        // The canonical parent and regular leaf are already checked. Avoid
        // walking all ancestors again for every file in a large sources dir.
        let Ok(stored) = page.strip_prefix(root) else {
            continue;
        };
        let Some(rel) = stored.to_str() else { continue };
        let header = front_in(&parent, &page)?;
        if claims {
            let keys = [
                header.get("claim_id").map(String::as_str),
                header.get("legacy_id").map(String::as_str),
                page.file_stem().and_then(|s| s.to_str()),
            ];
            for key in keys.into_iter().flatten() {
                if (key.starts_with("clm_") || key.starts_with("claim-"))
                    && seen.insert(key.to_owned())
                {
                    entries.push((key.to_owned(), rel.to_owned()));
                }
            }
        } else if let Some(h) = header.get("hash") {
            let hash = h.to_ascii_lowercase();
            if seen.insert(hash.clone()) {
                entries.push((hash, rel.to_owned()));
            }
        }
    }
    Ok(entries)
}

impl ResolverCache {
    fn keys(&self, root: &Path, claims: bool) -> io::Result<Arc<Entries>> {
        let (name, slot) = if claims {
            ("wiki/claims", &self.claims)
        } else {
            ("wiki/sources", &self.hashes)
        };
        let Some(base) = directory(root, name)? else {
            return Ok(Arc::default());
        };
        let mut locked = slot
            .lock()
            .map_err(|_| io::Error::other("planner cache unavailable"))?;
        let stamp = generation(&base)?;
        if let Some((_, entries)) = locked.as_ref().filter(|(g, _)| *g == stamp) {
            return Ok(entries.clone());
        }
        let entries = Arc::new(read_keys(root, &base, claims)?);
        if generation(&base)? != stamp {
            return Err(io::Error::other("resolver directory changed"));
        }
        *locked = Some((stamp, entries.clone()));
        Ok(entries)
    }

    pub(super) fn resolve(&self, root: &Path, route: &Route<'_>) -> io::Result<Resolution> {
        let mut res = Resolution {
            status: "n/a",
            claim_status: None,
            pages: vec![],
            partial_paths: vec![],
        };
        if route.class == "path" {
            (res.pages, res.partial_paths) = path_hits(root, route.literal().unwrap_or_default())?;
            return Ok(res);
        }
        if !matches!(route.class, "exact_identifier" | "hash") {
            return Ok(res);
        }
        if route.class == "exact_identifier" && !route.claim {
            if decision_exists(root, &route.keys[0]) {
                res.pages
                    .push(format!("wiki/decisions/{}.md", route.keys[0]));
            }
        } else {
            let entries = self.keys(root, route.claim)?;
            for query in &route.keys {
                for (key, page) in entries.iter() {
                    let matches = if route.claim || query.len() == 64 {
                        key == query
                    } else {
                        key.starts_with(query)
                    };
                    if !matches || res.pages.contains(page) {
                        continue;
                    }
                    let Some(path) = target(root, page).filter(|p| *p == root.join(page)) else {
                        continue;
                    };
                    let header = front(root, &path)?;
                    if route.claim {
                        let id_match = ["claim_id", "legacy_id"]
                            .iter()
                            .any(|k| header.get(*k) == Some(query));
                        if !id_match && !path.file_stem().is_some_and(|s| s == query.as_str()) {
                            continue;
                        }
                        let status = header.get("status");
                        if res.pages.is_empty()
                            || (!res
                                .claim_status
                                .as_deref()
                                .is_some_and(|s| NONCURRENT.contains(&s))
                                && status.is_some_and(|s| NONCURRENT.contains(&s.as_str())))
                        {
                            res.claim_status = status.cloned();
                        }
                    } else if !header
                        .get("hash")
                        .is_some_and(|h| h.eq_ignore_ascii_case(key))
                    {
                        continue;
                    }
                    res.pages.push(page.clone());
                    if !route.claim && res.pages.len() == MAX_PAGES {
                        break;
                    }
                }
                if !route.claim && res.pages.len() == MAX_PAGES {
                    break;
                }
            }
        }
        res.status = match res.pages.len() {
            0 => "miss",
            1 => "hit",
            _ if route.class == "hash" => "ambiguous",
            _ => "hit",
        };
        Ok(res)
    }
}

fn path_hits(root: &Path, literal: &str) -> io::Result<(Vec<String>, Vec<String>)> {
    let lit = literal.trim_start_matches("./");
    if lit.is_empty() {
        return Ok((vec![], vec![]));
    }
    // Exact stored spelling is the common case. The router supplies a
    // candidate, never an unrestricted path to open.
    if (lit.starts_with("wiki/") || lit.starts_with("docs/") || ROOT_DOCS.contains(&lit))
        && target(root, lit).is_some_and(|p| p == root.join(lit))
        && visible(root, lit, false)
    {
        return Ok((vec![lit.to_owned()], vec![]));
    }
    let suffix = format!("/{lit}");
    let lower = lit.to_lowercase();
    let mut matches = Vec::new();
    let mut consider = |page: String| {
        if page == lit || page.ends_with(&suffix) || page.to_lowercase().contains(&lower) {
            matches.push(page);
        }
    };
    for f in ROOT_DOCS {
        consider(f.to_string());
    }
    let mut dirs = vec!["wiki".to_string(), "docs".to_string()];
    while let Some(rel) = dirs.pop() {
        let Some(base) = directory(root, &rel)? else {
            continue;
        };
        for entry in fs::read_dir(base)? {
            let entry = entry?;
            let Some(name) = entry.file_name().into_string().ok() else {
                continue;
            };
            let kind = entry.file_type()?;
            if kind.is_dir() {
                dirs.push(format!("{rel}/{name}"));
            } else if name.ends_with(".md") && (kind.is_file() || kind.is_symlink()) {
                consider(format!("{rel}/{name}"));
            }
        }
    }
    matches.sort_by_cached_key(|p| (p.chars().count(), p.clone()));
    // Authorize before applying either the uniqueness rule or the cap.
    let allowed = |p: &&String| visible(root, p, false);
    if matches.iter().any(|p| p == lit && allowed(&p)) {
        return Ok((vec![lit.to_string()], vec![]));
    }
    let tails: Vec<_> = matches
        .iter()
        .filter(|p| p.ends_with(&suffix))
        .filter(allowed)
        .take(MAX_PAGES)
        .cloned()
        .collect();
    match tails.len() {
        0 => Ok((
            vec![],
            matches
                .iter()
                .filter(allowed)
                .take(MAX_PAGES)
                .cloned()
                .collect(),
        )),
        1 => Ok((tails, vec![])),
        _ => Ok((vec![], tails)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    #[test]
    fn metadata_open_rejects_redirected_directory_and_leaf() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let dir = root.join("wiki/claims");
        fs::create_dir_all(&dir).unwrap();
        let target = dir.join("claim.md");
        fs::write(&target, "---\nstatus: asserted\n---\n").unwrap();
        let pinned = pin_dir(root, &dir).unwrap();
        let real = root.join("original");
        fs::rename(&dir, &real).unwrap();
        let outside = tempfile::tempdir().unwrap();
        fs::write(
            outside.path().join("claim.md"),
            "---\nstatus: retracted\n---\n",
        )
        .unwrap();
        symlink(outside.path(), &dir).unwrap();
        assert!(front(root, &target).is_err());
        assert_eq!(front_in(&pinned, &target).unwrap()["status"], "asserted");
        let leaf = real.join("claim.md");
        fs::remove_file(&leaf).unwrap();
        symlink(outside.path().join("claim.md"), leaf).unwrap();
        assert!(front_in(&pinned, &target).is_err());
    }
}
