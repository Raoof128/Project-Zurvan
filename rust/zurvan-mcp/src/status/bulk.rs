//! Read each directory's mtimes in batches. The ordinary walk remains the
//! reference for links, unsupported volumes, unusual entries and errors.
use crate::corpus::{EXCLUDED_PATH_PREFIXES, ROOT_INDEX_FILES};
use chrono::{DateTime, Local, NaiveDateTime};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

const WANTED: u32 = libc::ATTR_CMN_RETURNED_ATTRS
    | libc::ATTR_CMN_NAME
    | libc::ATTR_CMN_OBJTYPE
    | libc::ATTR_CMN_MODTIME;

// Darwin attr.h packs each returned field at a four-byte boundary. Never
// dereference an unaligned buffer pointer or assume all attributes arrived.
fn word(data: &[u8], offset: usize) -> Option<u32> {
    Some(u32::from_ne_bytes(
        data.get(offset..offset + 4)?.try_into().ok()?,
    ))
}

fn entry(record: &[u8]) -> Option<(&str, u32, i64, u32)> {
    // record length, attribute_set_t, attrreference_t, fsobj_type_t, timespec
    if word(record, 4)? != WANTED || record.len() < 52 {
        return None;
    }
    let start = 24usize.checked_add(word(record, 24)? as usize)?;
    let end = start.checked_add(word(record, 28)? as usize)?;
    if start < 52 {
        return None;
    }
    let name = std::ffi::CStr::from_bytes_with_nul(record.get(start..end)?)
        .ok()?
        .to_str()
        .ok()?;
    if name.is_empty() || name.contains('/') {
        return None;
    }
    let seconds = i64::from_ne_bytes(record[36..44].try_into().ok()?);
    let ns = u32::try_from(i64::from_ne_bytes(record[44..52].try_into().ok()?)).ok()?;
    if ns >= 1_000_000_000 {
        return None;
    }
    Some((name, word(record, 32)?, seconds, ns))
}

pub(super) fn count(root: &Path, after: NaiveDateTime) -> Option<usize> {
    let mut pending = Vec::new();
    for top in ["wiki", "docs"] {
        let dir = root.join(top);
        if dir.try_exists().ok()? {
            pending.push((dir, false));
        }
    }
    let mut attrs = libc::attrlist {
        bitmapcount: libc::ATTR_BIT_MAP_COUNT,
        reserved: 0,
        commonattr: WANTED,
        volattr: 0,
        dirattr: 0,
        fileattr: 0,
        forkattr: 0,
    };
    let mut bytes = vec![0u8; 128 * 1024];
    let mut newer = 0;
    // Do not follow even an intermediate link on the fast path. A link can
    // change the order in which aliases are excluded by the original walk.
    while let Some((dir, excluded)) = pending.pop() {
        let file = std::fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW_ANY | libc::O_DIRECTORY)
            .open(&dir)
            .ok()?;
        loop {
            // SAFETY: fd and request remain live and the exclusive buffer
            // spans exactly the number of bytes passed to the kernel.
            let n = unsafe {
                libc::getattrlistbulk(
                    file.as_raw_fd(),
                    std::ptr::from_mut(&mut attrs).cast(),
                    bytes.as_mut_ptr().cast(),
                    bytes.len(),
                    0,
                )
            };
            if n < 0 {
                return None;
            }
            if n == 0 {
                break;
            }
            let mut tail = bytes.as_slice();
            for _ in 0..n {
                let len = word(tail, 0)? as usize;
                let record = tail.get(..len)?;
                tail = tail.get(len..)?;
                let (name, kind, seconds, ns) = entry(record)?;
                if name.starts_with('.') {
                    continue;
                }
                // Darwin vnode types VREG and VDIR. Any alias or special
                // entry sends the entire operation back to the normal path.
                if kind == 2 {
                    let path = dir.join(name);
                    // The reference walk resolves aliases before excluding
                    // subtrees. Look for links there too, without counting them.
                    let skip = excluded
                        || matches!(name, "raw" | "traces")
                        || EXCLUDED_PATH_PREFIXES
                            .iter()
                            .any(|prefix| path.strip_prefix(root).ok() == Some(Path::new(prefix)));
                    pending.push((path, skip));
                } else if kind != 1 {
                    return None;
                }
                if !excluded
                    && name.ends_with(".md")
                    && DateTime::from_timestamp(seconds, ns)?
                        .with_timezone(&Local)
                        .naive_local()
                        > after
                {
                    newer += 1;
                }
            }
        }
    }
    for name in ROOT_INDEX_FILES {
        let path = root.join(name);
        if path.is_file()
            && DateTime::<Local>::from(path.metadata().ok()?.modified().ok()?).naive_local() > after
        {
            newer += 1;
        }
    }
    Some(newer)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    #[test]
    fn counts_the_same_files_with_exact_local_times_and_falls_back_on_links() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().canonicalize().unwrap();
        for path in [
            "docs/evaluation/retrieval",
            "wiki/raw",
            "docs/traces",
            "wiki/.hidden",
            "wiki/more.md",
        ] {
            fs::create_dir_all(root.join(path)).unwrap();
            fs::write(root.join(path).join("page.md"), "sample").unwrap();
        }
        fs::write(root.join("README.md"), "title").unwrap();
        fs::write(root.join("wiki/نوشته.md"), "test").unwrap();
        let threshold = fs::metadata(root.join("README.md"))
            .unwrap()
            .modified()
            .unwrap();
        for after in [
            threshold - std::time::Duration::from_secs(30),
            threshold,
            threshold + std::time::Duration::from_secs(30),
        ] {
            let date = DateTime::<Local>::from(after).naive_local();
            let expected = crate::corpus::scan_markdown_files(&root)
                .iter()
                .filter(|p| {
                    DateTime::<Local>::from(fs::metadata(root.join(p)).unwrap().modified().unwrap())
                        .naive_local()
                        > date
                })
                .count();
            assert_eq!(count(&root, date), Some(expected));
        }
        std::os::unix::fs::symlink(root.join("README.md"), root.join("wiki/link.md")).unwrap();
        assert!(count(&root, Local::now().naive_local()).is_none());
    }

    #[test]
    fn incomplete_records_are_rejected() {
        for n in 0..80 {
            let mut record = vec![0xff; n];
            if n >= 8 {
                record[4..8].copy_from_slice(&WANTED.to_ne_bytes());
            }
            assert!(entry(&record).is_none());
        }
    }
}
