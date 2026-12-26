//! Optional, generation-bound postings for common vocabulary terms. Only
//! build-cache writes this file, never a reader. No query selects its terms.
use super::{FtsPool, Key, Posting, TermPostings, MAX_ROWS, MIN_COMMON, TERMS};
use crate::{config::Config, store::IndexMeta, vectors};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::Arc;

const TERMS_ON_DISK: usize = 8;
const NAME: &str = "common-terms.zfts";
const MAX_PAYLOAD: usize = MAX_ROWS * 2 + (1 << 16) * 8;
const MAX_BYTES: usize = 32 + TERMS_ON_DISK * (72 + MAX_PAYLOAD);

pub(in crate::search) struct Prepared {
    path: PathBuf,
    stamp: Key,
}

impl Prepared {
    fn new(dir: &Path, meta: &IndexMeta) -> io::Result<Self> {
        // The SQLite build that supplies BM25 must match. Replacing the
        // executable or the published database invalidates this shortcut.
        let exe = crate::store::generation(&std::env::current_exe()?)?;
        let stamp = Sha256::digest(format!(
            "ZFTS0001|{}|{}|{}|{}|{}|{}",
            vectors::cache_key(meta),
            rusqlite::version(),
            exe.dev,
            exe.ino,
            exe.size,
            exe.mtime_ns,
        ))
        .into();
        Ok(Self {
            path: dir.join(NAME),
            stamp,
        })
    }

    pub(in crate::search) fn discover(cfg: &Config, meta: &IndexMeta) -> Option<Self> {
        let dir = &cfg.cache_dir;
        if !dir.join(NAME).symlink_metadata().ok()?.is_file() {
            return None;
        }
        Self::new(dir, meta).ok()
    }

    fn read(&self, key: &Key, span: usize) -> Option<Posting> {
        let dir = self.path.parent()?.symlink_metadata().ok()?;
        // SAFETY: geteuid has no arguments or pointer requirements.
        if !dir.is_dir() || dir.uid() != unsafe { libc::geteuid() } || dir.mode() & 0o777 != 0o700 {
            return None;
        }
        let mut f = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&self.path)
            .ok()?;
        let meta = f.metadata().ok()?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.len() > MAX_BYTES as u64
            || meta.uid() != dir.uid()
            || meta.mode() & 0o777 != 0o600
        {
            return None;
        }
        let mut stamp = [0; 32];
        f.read_exact(&mut stamp).ok()?;
        if self.stamp != stamp {
            return None;
        }
        // Each record contains a term digest, byte count, content digest
        // and payload. Seek past the other terms without reading their data.
        for _ in 0..TERMS_ON_DISK {
            let mut header = [0; 72];
            f.read_exact(&mut header).ok()?;
            let len = usize::try_from(u64::from_le_bytes(header[32..40].try_into().ok()?)).ok()?;
            let palette = len.checked_sub(span * 2)?;
            if !(16..=(1 << 16) * 8).contains(&palette) || !palette.is_multiple_of(8) {
                return None;
            }
            if header[..32] != key[..] {
                f.seek(SeekFrom::Current(len as i64)).ok()?;
                continue;
            }
            let mut bytes = vec![0; len];
            f.read_exact(&mut bytes).ok()?;
            let hash = Sha256::new()
                .chain_update(stamp)
                .chain_update(key)
                .chain_update(&bytes)
                .finalize();
            if hash[..] != header[40..] {
                return None;
            }
            let (raw, codes) = bytes.split_at(palette);
            let scores: Vec<_> = raw
                .chunks_exact(8)
                .map(|b| f64::from_le_bytes(b.try_into().unwrap()))
                .collect();
            let codes: Vec<_> = codes
                .chunks_exact(2)
                .map(|b| u16::from_le_bytes(b.try_into().unwrap()))
                .collect();
            if scores[0] != 0.0
                || scores[1..].iter().any(|x| !x.is_finite() || *x >= 0.0)
                || codes.iter().any(|&n| n as usize >= scores.len())
            {
                return None;
            }
            return Some(Posting { codes, scores });
        }
        None
    }

    fn write(&self, pool: &FtsPool, file: &mut File) -> Result<usize, String> {
        // Use the index's actual vocabulary. A Porter stem may differ from
        // the user's spelling. Only an exact quoted-word match hits a record.
        let candidates = pool
            .with_conn(|conn| -> rusqlite::Result<Vec<String>> {
                conn.execute_batch(
                    "CREATE VIRTUAL TABLE temp.vocab USING fts5vocab(main, chunks_fts, row)",
                )?;
                let mut stmt = conn.prepare(
                    "SELECT term FROM temp.vocab WHERE doc >= ?1 AND length(term) BETWEEN 2 AND 50
                 AND term NOT GLOB '*[^a-z]*' ORDER BY doc DESC, term LIMIT ?2",
                )?;
                let words = stmt.query_map(
                    [
                        (pool.postings.span / 10).max(MIN_COMMON) as i64,
                        TERMS_ON_DISK as i64,
                    ],
                    |row| row.get(0),
                )?;
                words.collect()
            })
            .map_err(|e| e.to_string())?;
        file.write_all(&self.stamp).map_err(|e| e.to_string())?;
        let mut count = 0;
        for word in candidates {
            let term = format!("\"{word}\"");
            let key: Key = Sha256::digest(term.as_bytes()).into();
            let chunks = pool.match_expression(&term)?;
            if chunks.iter().map(Vec::len).sum::<usize>() < MIN_COMMON {
                continue;
            }
            let Some(p) = pool.postings.insert(key, chunks) else {
                continue;
            };
            let mut bytes = Vec::with_capacity(8 * p.scores.len() + 2 * p.codes.len());
            for &score in &p.scores {
                bytes.extend(score.to_le_bytes());
            }
            for &code in &p.codes {
                bytes.extend(code.to_le_bytes());
            }
            let hash = Sha256::new()
                .chain_update(self.stamp)
                .chain_update(key)
                .chain_update(&bytes)
                .finalize();
            for data in [
                &key[..],
                &(bytes.len() as u64).to_le_bytes(),
                &hash[..],
                &bytes,
            ] {
                file.write_all(data).map_err(|e| e.to_string())?;
            }
            count += 1;
        }
        Ok(count)
    }
}

impl TermPostings {
    pub(super) fn load(&self, key: Key) -> Option<Arc<Posting>> {
        let p = Arc::new(self.prepared.as_ref()?.read(&key, self.span)?);
        let mut entries = self.entries.lock().ok()?;
        entries.retain(|(old, _)| *old != key);
        entries.truncate(TERMS - 1);
        entries.push_front((key, p.clone()));
        Some(p)
    }
}

/// Check before any build-cache work. Never displace another store's data.
pub fn check_postings_destination(cfg: &Config) -> Result<(), String> {
    let dir = &cfg.cache_dir;
    let data = cfg.root.join("data");
    if cfg.search_db != data.join("search.sqlite")
        || cfg.search_db.canonicalize().as_ref().ok() != Some(&cfg.search_db)
        || dir.is_symlink()
        || dir != &data.join("cache")
        || data.canonicalize().as_ref().ok() != Some(&data)
        || cfg
            .root
            .components()
            .any(|c| matches!(c.as_os_str().to_str(), Some("wiki" | "raw")))
    {
        return Err("expected a local store cache directory".into());
    }
    Ok(())
}

/// Called only on explicit cache preparation. Racing prepares can only
/// replace one complete file with another. Stale files are ignored.
pub fn prepare_common_terms(cfg: &Config, meta: &IndexMeta) -> Result<usize, String> {
    let pool = FtsPool::open(&cfg.search_db, meta.generation, 1)?;
    if pool.postings.span == 0 {
        return Ok(0);
    }
    check_postings_destination(cfg)?;
    let dir = &cfg.cache_dir;
    vectors::private_dir(dir)?;
    let p = Prepared::new(&cfg.cache_dir, meta).map_err(|e| e.to_string())?;
    if let Ok(existing) = p.path.symlink_metadata() {
        // SAFETY: geteuid has no arguments or pointer requirements.
        if !existing.is_file()
            || existing.nlink() != 1
            || existing.uid() != unsafe { libc::geteuid() }
        {
            return Err("unsafe common-term cache destination".into());
        }
    }
    let tmp = cfg
        .cache_dir
        .join(format!(".{NAME}.tmp-{}", std::process::id()));
    let mut file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&tmp)
        .map_err(|e| e.to_string())?;
    let result = (|| {
        let count = p.write(&pool, &mut file)?;
        file.sync_all().map_err(|e| e.to_string())?;
        if crate::store::generation(&cfg.search_db).ok() != Some(meta.generation) {
            return Err(crate::store::GENERATION_CHANGED.to_string());
        }
        std::fs::rename(&tmp, &p.path).map_err(|e| e.to_string())?;
        File::open(&cfg.cache_dir)
            .and_then(|f| f.sync_all())
            .map_err(|e| e.to_string())?;
        Ok(count)
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::search::{fts_scores, SearchState};
    use crate::store::{open_at, MetaCache};
    use crate::testutil::{search_db, Chunk};
    use std::os::unix::fs::{symlink, PermissionsExt};

    #[test]
    fn prepared_terms_are_exact_generation_bound_and_optional() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = Config::resolve_from(Some(dir.path().to_owned()), |_| None);
        let rows: Vec<_> = (0..MIN_COMMON + 128)
            .map(|i| {
                let plant = if i % 32 == 0 { "moss" } else { "fern" };
                (
                    format!("id{i}"),
                    format!("{} badge{i}", format!("{plant} ").repeat(1 + i % 3)),
                )
            })
            .collect();
        let chunks: Vec<_> = rows
            .iter()
            .map(|(id, text)| Chunk {
                chunk_id: id,
                source_path: "wiki/t.md",
                heading: None,
                text,
                indexed_at: "2026-12-27",
                vector: vec![1.0],
            })
            .collect();
        search_db(&cfg.search_db, "mock", "mock", &chunks, &[]);
        let meta = MetaCache::default().index_at(&cfg.search_db).unwrap();
        assert!(Prepared::discover(&cfg, &meta).is_none());
        assert_eq!(prepare_common_terms(&cfg, &meta).unwrap(), 1);
        let path = cfg.cache_dir.join(NAME);
        let mut other = cfg.clone();
        other.search_db = path.clone();
        assert!(check_postings_destination(&other).is_err());
        assert_eq!(path.metadata().unwrap().mode() & 0o777, 0o600);
        let reader = SearchState::new(cfg.clone());
        let cache = reader.loader.get(&cfg, &meta, &|_, _| {}).unwrap();
        let conn = open_at(&cfg.search_db, meta.generation).unwrap();
        let pool = reader.fts_pool(&meta).unwrap();
        let disk = pool.postings.prepared.as_ref().unwrap();
        let key: Key = Sha256::digest(b"\"fern\"").into();
        let span = pool.postings.span;
        assert_eq!(disk.read(&key, span).unwrap().codes.len(), rows.len());
        assert!(disk.read(&[1; 32], span).is_none());
        for query in [
            "fern badge0",
            "badge17 fern",
            "fern badge3 badge5",
            "fern unknown",
        ] {
            let want = fts_scores(&conn, &cache, query).unwrap();
            let got = pool.dense_scores(&cache, query).unwrap();
            assert_eq!(got.len(), rows.len());
            for (i, x) in got.iter().enumerate() {
                assert_eq!(
                    x.to_bits(),
                    want.get(&(i as u32)).copied().unwrap_or(0.0).to_bits(),
                    "{query} {i}"
                );
            }
        }
        let next = dir.path().join("next");
        std::fs::copy(&cfg.search_db, &next).unwrap();
        std::fs::rename(next, &cfg.search_db).unwrap();
        let replacement = MetaCache::default().index_at(&cfg.search_db).unwrap();
        assert_ne!(meta.generation, replacement.generation);
        assert!(Prepared::discover(&cfg, &replacement)
            .unwrap()
            .read(&key, span)
            .is_none());
        assert!(disk.read(&key, span).is_some());
        assert!(prepare_common_terms(&cfg, &meta).is_err());
        let mut bytes = std::fs::read(&path).unwrap();
        *bytes.last_mut().unwrap() ^= 1;
        std::fs::write(&path, &bytes).unwrap();
        assert!(disk.read(&key, span).is_none());
        pool.postings.entries.lock().unwrap().clear();
        assert_eq!(
            pool.dense_scores(&cache, "fern badge12").unwrap().len(),
            rows.len()
        );
        bytes[64..72].fill(0xff);
        std::fs::write(&path, &bytes).unwrap();
        assert!(disk.read(&key, span).is_none());
        std::fs::write(&path, &bytes[..52]).unwrap();
        assert!(disk.read(&key, span).is_none());
        assert_eq!(prepare_common_terms(&cfg, &replacement).unwrap(), 1);
        let new_disk = Prepared::discover(&cfg, &replacement).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644)).unwrap();
        assert!(new_disk.read(&key, span).is_none());
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        assert!(new_disk.read(&key, span).is_some());
        let regular = dir.path().join("actual");
        std::fs::rename(&path, &regular).unwrap();
        symlink(regular, &path).unwrap();
        assert!(new_disk.read(&key, span).is_none());
        assert!(Prepared::discover(&cfg, &replacement).is_none());
        assert!(prepare_common_terms(&cfg, &replacement).is_err());
        assert!(path.is_symlink());
    }
}
