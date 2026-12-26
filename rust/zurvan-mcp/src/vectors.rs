//! The vector cache (design §4.3): the index's float32 vectors as one
//! contiguous, mmap'd matrix per index GENERATION, so a full-scan cosine is a
//! sequential SIMD-friendly pass instead of 303k BLOB reads through SQLite.
//!
//! File `data/cache/vectors-<key>.zvec` (0600, in a 0700 dir — embeddings of
//! private pages are private): a 128-byte header (`ZVEC0001`, dim u32, 0u32,
//! rows u64, the 64-byte ASCII key), `rows × dim` f32 LE in `embeddings` rowid
//! order, `rows` chunk_ids as 64-byte ASCII, `rows` × i64 LE `chunks.rowid`
//! (FTS returns rowids: spike verdict). Built to a unique temp name, fsynced,
//! and renamed, so a reader never sees a partial file and racing builders end
//! with identical bytes. The map is file-backed page cache, not heap.

use crate::config::Config;
use crate::store::IndexMeta;
use memmap2::Mmap;
use rayon::prelude::*;
use rusqlite::Connection;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::io::{BufWriter, Seek, SeekFrom, Write};
use std::os::unix::fs::{DirBuilderExt, FileExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

const MAGIC: &[u8; 8] = b"ZVEC0001";
const HEADER: usize = 128;
const ID_BYTES: usize = 64;
const BLOCK_ROWS: usize = 8192;
const SCAN_ROWS: usize = 1024;
// For evicted mappings fall back to small positional reads. Initial
// scans read one whole norm block to amortize syscall and page costs.
const READ_ROWS: usize = 128;
/// Keyword's share of the fused score (hybrid_search.KEYWORD_WEIGHT).
pub const KEYWORD_WEIGHT: f64 = 0.2;

static TMP_NONCE: AtomicU64 = AtomicU64::new(0);

/// A build marker older than this belongs to a dead builder.
const MARKER_STALE: Duration = Duration::from_secs(15 * 60);
/// The longest a server waits for another process's build before its own.
const BUILD_WAIT: Duration = Duration::from_secs(180);

/// Binds the cache to EVERYTHING that defines the vectors: the source
/// manifest, the published file's identity, its build time, and the embedding
/// space. (Plan said the manifest alone; two builds from one manifest can hold
/// different vectors — a mock rebuild would — so the generation is in the key.)
pub fn cache_key(meta: &IndexMeta) -> String {
    let g = meta.generation;
    let s = format!(
        "{}|{}|{}|{}|{}|{}|{}|{}",
        meta.built_from_manifest.as_deref().unwrap_or(""),
        g.dev,
        g.ino,
        g.size,
        g.mtime_ns,
        meta.built_at.as_deref().unwrap_or(""),
        meta.provider.as_deref().unwrap_or(""),
        meta.model.as_deref().unwrap_or(""),
    );
    Sha256::digest(s.as_bytes()).iter().map(|b| format!("{b:02x}")).collect()
}

fn cache_name(key: &str) -> String {
    format!("vectors-{key}.zvec")
}

fn cache_path(cfg: &Config, key: &str) -> PathBuf {
    cfg.cache_dir.join(cache_name(key))
}

/// Where a server that cannot write `data/cache/` keeps its cache: one
/// directory per user under the temp dir (per-user on macOS already).
pub fn default_fallback_dir() -> PathBuf {
    std::env::temp_dir().join("zurvan-mcp-vectors")
}

/// Make `dir` a private directory this account owns: created 0700, never a
/// symlink, and chmod-able (only the owner can chmod), so a directory planted
/// under a shared temp name by another account is refused, not used.
pub(crate) fn private_dir(dir: &Path) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;
    match std::fs::DirBuilder::new().mode(0o700).create(dir) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
        Err(e) => return Err(e.to_string()),
    }
    let m = std::fs::symlink_metadata(dir).map_err(|e| e.to_string())?;
    if !m.file_type().is_dir() {
        return Err(format!("{} is not a private directory", dir.display()));
    }
    std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700)).map_err(|e| e.to_string())
}

/// Stream `embeddings` (with each chunk's rowid) into a new cache file in
/// the store's `data/cache/`.
pub fn build(cfg: &Config, conn: &Connection, key: &str, on_progress: &dyn Fn(u64, u64)) -> Result<PathBuf, String> {
    std::fs::DirBuilder::new().recursive(true).mode(0o700).create(&cfg.cache_dir).map_err(|e| e.to_string())?;
    // DirBuilder's mode applies only to directories it creates; an existing
    // cache dir (or one created under a permissive umask) is tightened here.
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&cfg.cache_dir, std::fs::Permissions::from_mode(0o700)).map_err(|e| e.to_string())?;
    }
    build_in(&cfg.cache_dir, conn, key, on_progress)
}

/// The cache file itself, written to a temp name in `dir`, fsynced, renamed.
fn build_in(dir: &Path, conn: &Connection, key: &str, on_progress: &dyn Fn(u64, u64)) -> Result<PathBuf, String> {
    let _timing = crate::search::stage("vector_build");
    let total: i64 = conn.query_row("SELECT count(*) FROM embeddings", [], |r| r.get(0)).map_err(|e| e.to_string())?;
    let final_path = dir.join(cache_name(key));
    let tmp = dir.join(format!(
        "vectors-{key}.zvec.tmp-{}-{}",
        std::process::id(),
        TMP_NONCE.fetch_add(1, Ordering::SeqCst)
    ));
    let result = (|| -> Result<(), String> {
        let file = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp).map_err(|e| e.to_string())?;
        let mut w = BufWriter::with_capacity(8 << 20, file);
        w.write_all(&[0u8; HEADER]).map_err(|e| e.to_string())?;
        let mut st = conn
            .prepare("SELECT e.chunk_id, e.vector, c.rowid FROM embeddings e LEFT JOIN chunks c ON c.chunk_id = e.chunk_id ORDER BY e.rowid")
            .map_err(|e| e.to_string())?;
        let mut rows = st.query([]).map_err(|e| e.to_string())?;
        let (mut n, mut dim) = (0u64, 0usize);
        let mut ids: Vec<u8> = Vec::with_capacity(total as usize * ID_BYTES);
        let mut rowids: Vec<u8> = Vec::with_capacity(total as usize * 8);
        while let Some(r) = rows.next().map_err(|e| e.to_string())? {
            let id: String = r.get(0).map_err(|e| e.to_string())?;
            let blob = r.get_ref(1).map_err(|e| e.to_string())?.as_blob().map_err(|e| e.to_string())?;
            let rowid: Option<i64> = r.get(2).map_err(|e| e.to_string())?;
            if n == 0 {
                dim = blob.len() / 4;
            }
            if blob.len() != dim * 4 || blob.len() % 4 != 0 {
                return Err(format!("embedding {n} has {} bytes, expected {}", blob.len(), dim * 4));
            }
            if id.len() > ID_BYTES || !id.is_ascii() {
                return Err(format!("chunk_id at row {n} is not ASCII of at most {ID_BYTES} bytes"));
            }
            w.write_all(blob).map_err(|e| e.to_string())?;
            let mut padded = [0u8; ID_BYTES];
            padded[..id.len()].copy_from_slice(id.as_bytes());
            ids.extend_from_slice(&padded);
            rowids.extend_from_slice(&rowid.unwrap_or(-1).to_le_bytes());
            n += 1;
            if n % 10_000 == 0 {
                on_progress(n, total as u64);
            }
        }
        if n != total as u64 {
            return Err(format!("read {n} embeddings, expected {total}"));
        }
        w.write_all(&ids).map_err(|e| e.to_string())?;
        w.write_all(&rowids).map_err(|e| e.to_string())?;
        let mut header = [0u8; HEADER];
        header[..8].copy_from_slice(MAGIC);
        header[8..12].copy_from_slice(&(dim as u32).to_le_bytes());
        header[16..24].copy_from_slice(&n.to_le_bytes());
        header[24..24 + key.len().min(64)].copy_from_slice(&key.as_bytes()[..key.len().min(64)]);
        if let Some(identity) = crate::store::meta_value(conn, "index_meta", "embedding_identity") {
            header[88..120].copy_from_slice(&Sha256::digest(identity.as_bytes()));
        }
        w.seek(SeekFrom::Start(0)).map_err(|e| e.to_string())?;
        w.write_all(&header).map_err(|e| e.to_string())?;
        let file = w.into_inner().map_err(|e| e.to_string())?;
        file.sync_all().map_err(|e| e.to_string())?;
        on_progress(n, total as u64);
        Ok(())
    })();
    match result {
        Ok(()) => {
            std::fs::rename(&tmp, &final_path).map_err(|e| e.to_string())?;
            Ok(final_path)
        }
        Err(e) => {
            let _ = std::fs::remove_file(&tmp);
            Err(e)
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct Ranked {
    pub score: f64,
    pub row: u32,
    pub semantic: f64,
    pub keyword: f64,
}

/// FTS5 reports chunks.rowid, but the matrix is in embeddings.rowid order.
/// A single deletion can shift the entire suffix. Verify the identity once
/// on open, otherwise use a bounded direct map for an ordinary edited store.
/// A remote outlier in the rowids must never dictate an allocation size.
enum RowMap {
    Identity(u32),
    Dense { first: i64, rows: Box<[u32]> },
    Sparse(Vec<(i64, u32)>),
}

impl RowMap {
    fn from_le_bytes(bytes: &[u8]) -> Self {
        // open() has already checked this is exactly rows * 8 bytes and
        // that rows <= u32::MAX. No valid row can equal this sentinel.
        let n = bytes.len() / 8;
        let ids = || bytes.chunks_exact(8).map(|b| i64::from_le_bytes(b.try_into().unwrap()));
        if ids().enumerate().all(|(i, id)| id == i as i64 + 1) {
            return Self::Identity(n as u32);
        }
        let (lo, hi) = ids().filter(|&id| id >= 0).fold((i64::MAX, -1), |(lo, hi), id| {
            (lo.min(id), hi.max(id))
        });
        if hi >= lo && hi - lo < (n as i64) * 2 {
            let mut rows = vec![u32::MAX; (hi - lo) as usize + 1];
            for (index, id) in ids().enumerate() {
                if id >= 0 {
                    rows[(id - lo) as usize] = index as u32;
                }
            }
            return Self::Dense { first: lo, rows: rows.into_boxed_slice() };
        }
        let mut sorted: Vec<_> = ids().enumerate()
            .filter_map(|(i, id)| (id >= 0).then_some((id, i as u32)))
            .collect();
        sorted.sort_unstable();
        Self::Sparse(sorted)
    }

    #[inline]
    fn lookup(&self, id: i64) -> Option<u32> {
        match self {
            Self::Identity(count) => (id > 0 && id <= i64::from(*count)).then(|| (id - 1) as u32),
            Self::Dense { first, rows } => {
                let offset = usize::try_from(id.checked_sub(*first)?).ok()?;
                rows.get(offset).copied().filter(|&row| row != u32::MAX)
            }
            Self::Sparse(sorted) => sorted.binary_search_by_key(&id, |&(key, _)| key)
                .ok().map(|i| sorted[i].1),
        }
    }
}

// On an evicted mapping a page fault on each 16 KiB page can dominate
// the arithmetic. A 4 ms stall per 1,024 rows is roughly two seconds per
// worker at scale. Wait for two observations to tolerate a scheduling hiccup.
// This hint is private to one request. It never affects which rows are scored.
#[derive(Default)]
struct MappingStalls(AtomicU64);

impl MappingStalls {
    fn observe(&self, elapsed: Duration) {
        if elapsed >= Duration::from_millis(4) {
            self.0.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn use_reads(&self) -> bool {
        self.0.load(Ordering::Relaxed) >= 2
    }
}

enum Lengths<'a> {
    Compute(&'a mut [f32]),
    Cached(&'a [f32]),
}

pub struct VectorCache {
    mmap: Mmap,
    // Hold a shared lock as long as any reader holds this generation.
    _lease: std::fs::File,
    key: String,
    dim: usize,
    rows: usize,
    norms: Vec<OnceLock<Box<[f32]>>>,
    by_rowid: RowMap,
}

impl VectorCache {
    pub fn open(path: &Path, key: &str, expected_rows: u64) -> Result<Self, String> {
        let file = std::fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)
            .map_err(|e| e.to_string())?;
        file.try_lock_shared().map_err(|e| e.to_string())?;
        // SAFETY: the file is published by rename and never modified in place
        // (a rebuild writes a NEW file under a new key).
        let mmap = unsafe { Mmap::map(&file) }.map_err(|e| e.to_string())?;
        if mmap.len() < HEADER || &mmap[..8] != MAGIC {
            return Err("not a vector cache".into());
        }
        let dim = u32::from_le_bytes(mmap[8..12].try_into().unwrap()) as usize;
        let rows = u64::from_le_bytes(mmap[16..24].try_into().unwrap());
        let stored_key = String::from_utf8_lossy(&mmap[24..88]).trim_end_matches('\0').to_string();
        if stored_key != key {
            return Err("vector cache key mismatch".into());
        }
        if rows != expected_rows {
            return Err(format!("vector cache holds {rows} rows, index has {expected_rows}"));
        }
        if rows > u32::MAX as u64 || (rows > 0 && dim == 0) {
            return Err("invalid vector cache shape".into());
        }
        let rows = rows as usize;
        let expected = rows.checked_mul(dim * 4 + ID_BYTES + 8).and_then(|n| n.checked_add(HEADER));
        if expected != Some(mmap.len()) {
            return Err("vector cache has the wrong length".into());
        }
        let norms = (0..rows.div_ceil(SCAN_ROWS)).map(|_| OnceLock::new()).collect();
        let base = HEADER + rows * dim * 4 + rows * ID_BYTES;
        let by_rowid = RowMap::from_le_bytes(&mmap[base..]);
        Ok(VectorCache { mmap, _lease: file, key: key.to_string(), dim, rows, norms, by_rowid })
    }

    fn open_for(path: &Path, key: &str, meta: &IndexMeta) -> Result<Self, String> {
        let cache = Self::open(path, key, meta.embeddings as u64)?;
        // ZVEC0001 reserved bytes 88..120 now bind the full stamp, including
        // pooling and normalization. Legacy unstamped fixtures use zeros.
        if let Some(identity) = &meta.embedding_identity {
            let expected = Sha256::digest(identity.as_bytes());
            if cache.mmap[88..120] != expected[..] {
                return Err("cache embedding identity mismatch".into());
            }
            let fields: serde_json::Value = serde_json::from_str(identity).map_err(|e| e.to_string())?;
            if fields["dimension"].as_u64() != Some(cache.dim as u64)
                || fields["provider"].as_str() != meta.provider.as_deref()
                || fields["model"].as_str() != meta.model.as_deref()
            {
                return Err("cache embedding space mismatch".into());
            }
        } else if cache.mmap[88..120] != [0; 32] {
            return Err("unexpected cache embedding identity".into());
        }
        Ok(cache)
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn leased_identity(&self) -> std::io::Result<[u8; 32]> {
        use std::os::unix::fs::MetadataExt;
        let meta = self._lease.metadata()?;
        let mut id = [0; 32];
        id[..8].copy_from_slice(&meta.dev().to_le_bytes());
        id[8..16].copy_from_slice(&meta.ino().to_le_bytes());
        id[16..24].copy_from_slice(&meta.mtime().to_le_bytes());
        id[24..].copy_from_slice(&meta.mtime_nsec().to_le_bytes());
        Ok(id)
    }

    pub fn key(&self) -> &str {
        &self.key
    }
    pub fn rows(&self) -> usize {
        self.rows
    }
    pub fn dim(&self) -> usize {
        self.dim
    }

    pub fn vector(&self, row: u32) -> &[f32] {
        let start = HEADER + row as usize * self.dim * 4;
        let bytes = &self.mmap[start..start + self.dim * 4];
        // SAFETY: HEADER is 128 and dim*4 is a multiple of 4, so every vector
        // starts 4-aligned within a page-aligned map; f32 has no invalid bits.
        unsafe { std::slice::from_raw_parts(bytes.as_ptr() as *const f32, self.dim) }
    }

    pub fn chunk_id(&self, row: u32) -> &str {
        let start = HEADER + self.rows * self.dim * 4 + row as usize * ID_BYTES;
        let raw = &self.mmap[start..start + ID_BYTES];
        let end = raw.iter().position(|b| *b == 0).unwrap_or(ID_BYTES);
        std::str::from_utf8(&raw[..end]).unwrap_or("")
    }

    pub fn row_for_rowid(&self, rowid: i64) -> Option<u32> {
        self.by_rowid.lookup(rowid)
    }

    /// `score DESC, chunk_id ASC` (hybrid_search._Ranked).
    fn outranks(&self, a: &Ranked, b: &Ranked) -> bool {
        if a.score != b.score {
            return a.score > b.score;
        }
        self.chunk_id(a.row) < self.chunk_id(b.row)
    }

    fn insert_bounded(&self, best: &mut Vec<Ranked>, r: Ranked, k: usize) {
        if best.len() == k && !self.outranks(&r, &best[k - 1]) {
            return;
        }
        let pos = best.partition_point(|x| self.outranks(x, &r));
        best.insert(pos, r);
        best.truncate(k);
    }

    /// Full scan (never KNN): every row gets a fused score, exactly as
    /// `_score_semantic_top_k`. Cosine is computed the way sqlite-vec does —
    /// f32 distance `1 - dot/(|q|·|r|)`, then similarity `1 - d` in f64 — and
    /// a NaN similarity maps to semantic 0, as Python's `max(0.0, nan)` does.
    pub fn top_k(&self, q: &[f32], keyword: &HashMap<u32, f64>, k: usize) -> Vec<Ranked> {
        if k == 0 {
            return Vec::new();
        }
        self.rank(&self.semantic_scores(q), k, |row| keyword.get(&(row as u32)).copied().unwrap_or(0.0))
    }

    pub(crate) fn semantic_scores(&self, q: &[f32]) -> Vec<f64> {
        self.scan(q, &MappingStalls::default())
    }

    fn scan(&self, q: &[f32], stalls: &MappingStalls) -> Vec<f64> {
        if self.rows == 0 || q.len() != self.dim {
            return Vec::new();
        }
        let can_buffer = cfg!(target_os = "macos") && self.dim == 384 && self.rows >= SCAN_ROWS;
        let qn = q.iter().map(|x| x * x).sum::<f32>().sqrt();
        let mut scores = vec![0.0; self.rows];
        scores.par_chunks_mut(SCAN_ROWS).enumerate().for_each_init(Vec::new, |scratch, (b, block)| {
            let base = b * SCAN_ROWS;
            // Exactly one caller initializes each block. Its scores are private
            // to this request. Other queries reuse only the vector lengths.
            let mut filled = false;
            let norms = self.norms[b].get_or_init(|| {
                let mut norms = vec![0.0; block.len()];
                if can_buffer {
                    scratch.resize(block.len() * self.dim, 0.0);
                    let buffered = self.read_stripe(base, scratch);
                    self.score_block(base, q, qn, block, buffered, Lengths::Compute(&mut norms));
                } else {
                    self.score_block(base, q, qn, block, &[], Lengths::Compute(&mut norms));
                }
                filled = true;
                norms.into_boxed_slice()
            });
            if filled {
                return;
            }
            if can_buffer && stalls.use_reads() {
                scratch.resize(READ_ROWS * self.dim, 0.0);
                for (i, (dst, lengths)) in block.chunks_mut(READ_ROWS).zip(norms.chunks(READ_ROWS)).enumerate() {
                    let start = base + i * READ_ROWS;
                    let buf = &mut scratch[..dst.len() * self.dim];
                    let buffered = self.read_stripe(start, buf);
                    self.score_block(start, q, qn, dst, buffered, Lengths::Cached(lengths));
                }
            } else {
                let started = can_buffer.then(Instant::now);
                self.score_block(base, q, qn, block, &[], Lengths::Cached(norms));
                if let Some(t) = started {
                    stalls.observe(t.elapsed());
                }
            }
        });
        scores
    }

    // A newly published file or an evicted map may be cold. Use a bounded
    // positional read on the leased inode to avoid a fault per mapped page.
    // A short read never supplies partially initialized scores.
    fn read_stripe<'a>(&self, base: usize, values: &'a mut [f32]) -> &'a [f32] {
        // SAFETY: the owned initialized slice is exclusively borrowed for
        // this read. Every bit pattern represents a valid f32 on this LE host.
        let bytes = unsafe {
            std::slice::from_raw_parts_mut(values.as_mut_ptr().cast::<u8>(), std::mem::size_of_val(values))
        };
        let offset = HEADER + base * self.dim * 4;
        if self._lease.read_exact_at(bytes, offset as u64).is_ok() { values } else { &[] }
    }

    fn score_block(
        &self, base: usize, q: &[f32], qn: f32, block: &mut [f64],
        buffered: &[f32], lengths: Lengths<'_>,
    ) {
        let (stored, mut init): (&[f32], _) = match lengths {
            Lengths::Compute(out) => (&[], Some(out)),
            Lengths::Cached(norms) => (norms, None),
        };
        let vector = |index: usize| if !buffered.is_empty() {
            &buffered[index * self.dim..(index + 1) * self.dim]
        } else {
            self.vector((base + index) as u32)
        };
        let similarity = |norm: f32, dot: f32| {
            let distance = 1.0f32 - dot / (qn * norm);
            let sim = 1.0f64 - distance as f64;
            if sim.is_nan() { 0.0 } else { ((sim + 1.0) / 2.0).max(0.0) }
        };
        let mut start = 0;
        if let Ok(query) = <&[f32; 384]>::try_from(q) {
            for group in block.chunks_exact_mut(4) {
                let rows: [&[f32; 384]; 4] = std::array::from_fn(|lane| {
                    vector(start + lane).try_into().expect("validated query dimension")
                });
                // Independent accumulators preserve the original f32 order
                // for both the dot product and the squared length.
                let mut dots = [0.0f32; 4];
                let mut squares = [0.0f32; 4];
                for (i, &x) in query.iter().enumerate() {
                    for lane in 0..4 {
                        let y = rows[lane][i];
                        dots[lane] += y * x;
                        if init.is_some() {
                            squares[lane] += y * y;
                        }
                    }
                }
                for lane in 0..4 {
                    let at = start + lane;
                    let norm = match &mut init {
                        Some(out) => {
                            out[at] = squares[lane].sqrt();
                            out[at]
                        }
                        None => stored[at],
                    };
                    group[lane] = similarity(norm, dots[lane]);
                }
                start += 4;
            }
        }
        for (offset, score) in block.iter_mut().enumerate().skip(start) {
            let row = vector(offset);
            let dot = row.iter().zip(q).fold(0.0f32, |d, (a, b)| d + a * b);
            let norm = match &mut init {
                Some(out) => {
                    out[offset] = row.iter().map(|x| x * x).sum::<f32>().sqrt();
                    out[offset]
                }
                None => stored[offset],
            };
            *score = similarity(norm, dot);
        }
    }

    pub(crate) fn rank(&self, scores: &[f64], k: usize, keyword: impl Fn(usize) -> f64 + Sync) -> Vec<Ranked> {
        if k == 0 || scores.is_empty() {
            return Vec::new();
        }
        let k = k.min(self.rows);
        let blocks: Vec<Vec<Ranked>> = scores
            .par_chunks(BLOCK_ROWS)
            .enumerate()
            .map(|(b, block)| {
                let mut best: Vec<Ranked> = Vec::with_capacity(k.min(block.len()) + 1);
                for (offset, &semantic) in block.iter().enumerate() {
                    let row = b * BLOCK_ROWS + offset;
                    let kw = keyword(row);
                    let r = Ranked { score: KEYWORD_WEIGHT * kw + (1.0 - KEYWORD_WEIGHT) * semantic, row: row as u32, semantic, keyword: kw };
                    self.insert_bounded(&mut best, r, k);
                }
                best
            })
            .collect();
        let mut best: Vec<Ranked> = Vec::with_capacity(k + 1);
        for r in blocks.into_iter().flatten() {
            self.insert_bounded(&mut best, r, k);
        }
        best
    }
}

/// The Python publisher also holds shared locks from staging through
/// rename. Never unlink a mapped or still-unpublished generation.
pub(crate) fn remove_unleased(path: &Path) {
    use std::os::unix::fs::MetadataExt;
    let Ok(file) = std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(path) else { return };
    if file.try_lock().is_err() {
        return;
    }
    if let (Ok(held), Ok(named)) = (file.metadata(), std::fs::symlink_metadata(path)) {
        if held.is_file() && held.dev() == named.dev() && held.ino() == named.ino() {
            let _ = std::fs::remove_file(path);
        }
    }
}

/// Keep the newest `keep` caches; remove crash-leftover temp files older than an hour.
pub fn prune(cache_dir: &Path, keep: usize) {
    let Ok(rd) = std::fs::read_dir(cache_dir) else { return };
    let mut caches: Vec<(std::time::SystemTime, PathBuf)> = Vec::new();
    for e in rd.filter_map(Result::ok) {
        let name = e.file_name().to_string_lossy().into_owned();
        let mtime = e.metadata().and_then(|m| m.modified()).unwrap_or(std::time::UNIX_EPOCH);
        if name.contains(".zvec.tmp-") {
            if mtime.elapsed().is_ok_and(|d| d.as_secs() > 3600) {
                let _ = std::fs::remove_file(e.path());
            }
        } else if name.ends_with(".zvec") {
            caches.push((mtime, e.path()));
        }
    }
    caches.sort_by_key(|c| std::cmp::Reverse(c.0));
    for (_, p) in caches.into_iter().skip(keep) {
        remove_unleased(&p);
    }
}

/// The loaded cache for the index generation being served: reused while the
/// key matches; otherwise opened from disk or built (blocking the caller),
/// one builder at a time per process.
pub struct Loader {
    current: Mutex<Option<Arc<VectorCache>>>,
    building: Mutex<()>,
    /// Used only when `data/cache/` cannot be written (final review I3).
    fallback: Option<PathBuf>,
    builds: std::sync::atomic::AtomicUsize,
}

impl Default for Loader {
    fn default() -> Self {
        Loader::with_fallback(Some(default_fallback_dir()))
    }
}

impl Loader {
    /// `None` = the store's cache or nothing (`build-cache` must not succeed
    /// somewhere the server would not look first).
    pub fn with_fallback(fallback: Option<PathBuf>) -> Loader {
        Loader { current: Mutex::new(None), building: Mutex::new(()), fallback, builds: Default::default() }
    }

    /// Build the store's cache unless another PROCESS is already building the
    /// same key (final review minor 8: N servers each wrote ~490 MB per
    /// promote). The builder holds `vectors-<key>.zvec.building`, created
    /// O_EXCL; everyone else waits for the finished file. A marker older than
    /// `MARKER_STALE`, or a wait longer than `BUILD_WAIT`, is taken over.
    fn build_once(&self, cfg: &Config, conn: &Connection, key: &str, meta: &IndexMeta, on_progress: &dyn Fn(u64, u64)) -> Result<PathBuf, String> {
        std::fs::DirBuilder::new().recursive(true).mode(0o700).create(&cfg.cache_dir).map_err(|e| e.to_string())?;
        let marker = cfg.cache_dir.join(format!("{}.building", cache_name(key)));
        let done = cache_path(cfg, key);
        let waited_since = Instant::now();
        loop {
            // The other builder may have finished since the last look.
            if VectorCache::open_for(&done, key, meta).is_ok() {
                return Ok(done);
            }
            match std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&marker) {
                Ok(_) => {
                    // ...including between that look and taking the marker.
                    if VectorCache::open_for(&done, key, meta).is_ok() {
                        let _ = std::fs::remove_file(&marker);
                        return Ok(done);
                    }
                    self.builds.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                    let built = build(cfg, conn, key, on_progress);
                    let _ = std::fs::remove_file(&marker);
                    return built;
                }
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                    let stale = std::fs::metadata(&marker)
                        .and_then(|m| m.modified())
                        .map(|t| t.elapsed().unwrap_or_default() > MARKER_STALE)
                        .unwrap_or(false);
                    if stale || waited_since.elapsed() > BUILD_WAIT {
                        let _ = std::fs::remove_file(&marker);
                        continue;
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
                Err(e) => return Err(e.to_string()),
            }
        }
    }

    /// Cache files this loader built (tests; doctor).
    pub fn builds(&self) -> usize {
        self.builds.load(std::sync::atomic::Ordering::SeqCst)
    }

    pub fn current(&self) -> Option<Arc<VectorCache>> {
        self.current.lock().unwrap().clone()
    }

    pub fn get(&self, cfg: &Config, meta: &IndexMeta, on_progress: &dyn Fn(u64, u64)) -> Result<Arc<VectorCache>, String> {
        let key = cache_key(meta);
        if let Some(c) = self.current().filter(|c| c.key() == key) {
            return Ok(c);
        }
        let _single_flight = self.building.lock().unwrap();
        if let Some(c) = self.current().filter(|c| c.key() == key) {
            return Ok(c);
        }
        let cache = match VectorCache::open_for(&cache_path(cfg, &key), &key, meta) {
            Ok(c) => {
                // A dir created loose before the 0700 fix is tightened here too
                // (final review minor 5); best-effort, the file itself is 0600.
                use std::os::unix::fs::PermissionsExt;
                let _ = std::fs::set_permissions(&cfg.cache_dir, std::fs::Permissions::from_mode(0o700));
                c
            }
            Err(_) => match self
                .fallback
                .as_ref()
                .filter(|d| d.is_dir() && private_dir(d).is_ok())
                .and_then(|d| VectorCache::open_for(&d.join(cache_name(&key)), &key, meta).ok())
            {
                Some(c) => c,
                None => {
                    // Built from exactly the generation the key names (I2).
                    let conn = crate::store::open_at(&cfg.search_db, meta.generation)?;
                    let built = match self.build_once(cfg, &conn, &key, meta, on_progress) {
                        Ok(p) => p,
                        Err(e1) => {
                            let fix = format!(
                                "run `zurvan-mcp build-cache` as an account that can write {}",
                                cfg.cache_dir.display()
                            );
                            let Some(dir) = self.fallback.as_ref() else {
                                return Err(format!("cannot write {} ({e1}); {fix}", cfg.cache_dir.display()));
                            };
                            match private_dir(dir).and_then(|_| {
                                self.builds.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                                build_in(dir, &conn, &key, on_progress)
                            }) {
                                Ok(p) => {
                                    prune(dir, 2);
                                    p
                                }
                                Err(e2) => {
                                    return Err(format!(
                                        "cannot write {} ({e1}) or {} ({e2}); {fix}",
                                        cfg.cache_dir.display(),
                                        dir.display()
                                    ))
                                }
                            }
                        }
                    };
                    VectorCache::open_for(&built, &key, meta)?
                }
            },
        };
        prune(&cfg.cache_dir, 2);
        let cache = Arc::new(cache);
        *self.current.lock().unwrap() = Some(cache.clone());
        Ok(cache)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::Config;
    use crate::store::{open_ro, MetaCache};
    use crate::testutil::{search_db, Chunk};
    use std::collections::HashMap;

    const DIM: usize = 384;

    fn lcg(seed: &mut u64) -> f32 {
        *seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        ((*seed >> 33) as f32 / (1u64 << 31) as f32) * 2.0 - 1.0
    }

    fn vectors(n: usize, seed: u64) -> Vec<Vec<f32>> {
        let mut s = seed;
        (0..n).map(|_| (0..DIM).map(|_| lcg(&mut s)).collect()).collect()
    }

    fn ids(n: usize) -> Vec<String> {
        // Not in id order: row order must come from `embeddings` rowid, not chunk_id.
        (0..n).map(|i| format!("{:064x}", (i * 7919) % 100_003)).collect()
    }

    fn build_db(root: &std::path::Path, vs: &[Vec<f32>], ids: &[String], revision: &str) -> Config {
        let cfg = Config::resolve_from(Some(root.to_path_buf()), |_| None);
        let chunks: Vec<Chunk> = vs
            .iter()
            .zip(ids)
            .map(|(v, id)| Chunk { chunk_id: id, source_path: "wiki/x.md", heading: None, text: "t", indexed_at: "2026-10-18T00:00:00", vector: v.clone() })
            .collect();
        search_db(&cfg.search_db, "sentence_transformers", "all-MiniLM-L6-v2", &chunks,
                  &[("built_from_revision", revision), ("built_at", "2026-10-18T08:23:19+00:00"), ("built_from_manifest", "m1")]);
        cfg
    }

    fn built(cfg: &Config) -> (VectorCache, String) {
        let meta = MetaCache::default().index(cfg).unwrap();
        let key = cache_key(&meta);
        let conn = open_ro(&cfg.search_db).unwrap();
        let path = build(cfg, &conn, &key, &|_, _| {}).unwrap();
        (VectorCache::open(&path, &key, meta.chunks as u64).unwrap(), key)
    }

    #[test]
    fn roundtrip_bytes() {
        let dir = tempfile::tempdir().unwrap();
        let (vs, idv) = (vectors(1000, 1), ids(1000));
        let cfg = build_db(dir.path(), &vs, &idv, "7");
        let (c, _) = built(&cfg);
        assert_eq!(c.rows(), 1000);
        for row in [0usize, 1, 499, 999] {
            assert_eq!(c.vector(row as u32), vs[row].as_slice());
            assert_eq!(c.chunk_id(row as u32), idv[row]);
        }
        // chunks.rowid of the fixture's i-th insert is i+1.
        assert_eq!(c.row_for_rowid(1), Some(0));
        assert_eq!(c.row_for_rowid(1000), Some(999));
        assert_eq!(c.row_for_rowid(5000), None);
    }

    /// Embeddings of private pages are private: the cache dir is 0700 and
    /// each cache file 0600, even when the directory already existed.
    #[test]
    fn cache_permissions_are_private() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(10, 4), &ids(10), "7");
        std::fs::create_dir_all(&cfg.cache_dir).unwrap();
        std::fs::set_permissions(&cfg.cache_dir, std::fs::Permissions::from_mode(0o755)).unwrap();
        let _ = built(&cfg);
        let mode = |p: &std::path::Path| std::fs::metadata(p).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode(&cfg.cache_dir), 0o700);
        for e in std::fs::read_dir(&cfg.cache_dir).unwrap() {
            assert_eq!(mode(&e.unwrap().path()), 0o600);
        }
    }

    #[test]
    fn refuses_wrong_key_and_row_mismatch() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(50, 2), &ids(50), "7");
        let meta = MetaCache::default().index(&cfg).unwrap();
        let key = cache_key(&meta);
        let conn = open_ro(&cfg.search_db).unwrap();
        let path = build(&cfg, &conn, &key, &|_, _| {}).unwrap();
        assert!(VectorCache::open(&path, "some-other-key", 50).is_err());
        assert!(VectorCache::open(&path, &key, 51).is_err());
        assert!(VectorCache::open(&path, &key, 50).is_ok());
    }

    #[test]
    fn semantic_scores_keep_scalar_bits_across_blocks_and_tails() {
        for (n, dim) in [(BLOCK_ROWS + 7, DIM), (11, 17)] {
            let dir = tempfile::tempdir().unwrap();
            let mut vs = vectors(n, 43);
            for v in &mut vs {
                v.truncate(dim);
            }
            vs[2].fill(0.0);
            let cfg = build_db(dir.path(), &vs, &ids(n), "7");
            let (cache, _) = built(&cfg);
            assert!(cache.semantic_scores(&[]).is_empty());
            for query in [&vs[0], &vs[2]] {
                let norm = |v: &[f32]| v.iter().map(|x| x * x).sum::<f32>().sqrt();
                let scores = cache.semantic_scores(query);
                assert_eq!(scores.len(), n);
                for (row, v) in vs.iter().enumerate() {
                    let mut dot = 0.0f32;
                    for (a, b) in v.iter().zip(query) {
                        dot += a * b;
                    }
                    let d = 1.0f32 - dot / (norm(query) * norm(v));
                    let want = ((1.0f64 - f64::from(d) + 1.0) / 2.0).max(0.0);
                    assert_eq!(scores[row].to_bits(), want.to_bits(), "row={row} dim={dim}");
                }
            }
        }
    }

    #[test]
    fn simultaneous_first_queries_share_lengths_but_never_scores() {
        let dir = tempfile::tempdir().unwrap();
        let rows = 2 * SCAN_ROWS + 5;
        let vs = vectors(rows, 711);
        let cfg = build_db(dir.path(), &vs, &ids(rows), "13");
        let (cache, _) = built(&cfg);
        assert!(cache.semantic_scores(&[0.0]).is_empty());
        assert!(cache.norms.iter().all(|slot| slot.get().is_none()));
        let barrier = std::sync::Barrier::new(4);
        std::thread::scope(|scope| {
            for query in &vs[..4] {
                let (barrier, cache, vs) = (&barrier, &cache, &vs);
                scope.spawn(move || {
                    barrier.wait();
                    let scores = cache.semantic_scores(query);
                    let repeat = cache.semantic_scores(query);
                    assert_eq!(scores, repeat);
                    for (index, v) in vs.iter().enumerate() {
                        let dot = v.iter().zip(query).fold(0.0f32, |s, (a, b)| s + a * b);
                        let norm = |x: &[f32]| x.iter().map(|a| a * a).sum::<f32>().sqrt();
                        let d = 1.0f32 - dot / (norm(v) * norm(query));
                        let expected = ((1.0f64 - f64::from(d) + 1.0) / 2.0).max(0.0);
                        assert_eq!(scores[index].to_bits(), expected.to_bits());
                    }
                });
            }
        });
        assert_eq!(cache.norms.len(), 3);
        assert_eq!(cache.norms[2].get().unwrap().len(), 5);
    }

    #[test]
    fn only_repeated_mapping_stalls_change_the_rest_of_one_scan() {
        let stalls = MappingStalls::default();
        for _ in 0..20 {
            stalls.observe(Duration::from_micros(3_999));
        }
        stalls.observe(Duration::from_millis(50));
        assert!(!stalls.use_reads());
        stalls.observe(Duration::from_millis(4));
        assert!(stalls.use_reads());
        assert!(!MappingStalls::default().use_reads());
    }

    #[test]
    fn first_scan_stays_on_the_leased_inode_after_replacement() {
        let dir = tempfile::tempdir().unwrap();
        let n = SCAN_ROWS + 3;
        let vs = vectors(n, 123);
        let cfg = build_db(dir.path(), &vs, &ids(n), "15");
        let (cache, key) = built(&cfg);
        let path = cache_path(&cfg, &key);
        let replacement = dir.path().join("replacement");
        std::fs::write(&replacement, b"other").unwrap();
        std::fs::rename(replacement, path).unwrap();
        let first = cache.semantic_scores(&vs[1]);
        assert_eq!(first, cache.semantic_scores(&vs[1]));
        assert!(first[1] > 0.99999);
        assert!(first[0] < 0.9);
        // With lengths already cached, force stripes on another query and
        // cover the three-row tail after the public path has been replaced.
        let mapped = cache.semantic_scores(&vs[2]);
        let stalls = MappingStalls::default();
        stalls.observe(Duration::from_millis(5));
        stalls.observe(Duration::from_millis(5));
        let buffered = cache.scan(&vs[2], &stalls);
        assert_eq!(buffered.len(), n);
        for (got, expected) in buffered.iter().zip(mapped) {
            assert_eq!(got.to_bits(), expected.to_bits());
        }
        // A short positional read falls back to the mapping, never its
        // partially initialized buffer.
        let mut short = vec![0.0; READ_ROWS * DIM];
        assert!(cache.read_stripe(n - 1, &mut short).is_empty());
    }

    #[test]
    fn rowid_hint_never_assumes_contiguity() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(4, 3), &ids(4), "7");
        let (mut cache, _) = built(&cfg);
        cache.by_rowid = RowMap::Sparse(vec![(0, 3), (1, 2), (3, 1), (80, 0)]);
        for (rid, expected) in [(i64::MIN, None), (0, Some(3)), (1, Some(2)), (2, None), (3, Some(1)), (80, Some(0)), (i64::MAX, None)] {
            assert_eq!(cache.row_for_rowid(rid), expected);
        }
    }

    #[test]
    fn edited_row_maps_preserve_positions_and_bound_large_gaps() {
        let map = |ids: &[i64]| {
            let bytes: Vec<_> = ids.iter().flat_map(|id| id.to_le_bytes()).collect();
            RowMap::from_le_bytes(&bytes)
        };
        assert!(matches!(map(&[1, 2, 3]), RowMap::Identity(3)));
        assert!(matches!(map(&[4, 2, 5]), RowMap::Dense { .. }));
        assert!(matches!(map(&[1, i64::MAX]), RowMap::Sparse(_)));
        for ids in [
            &[1_i64, 2, 3][..], &[0, 2, 1, 4], &[4, 2, 5], &[-1, 1, -1, 3],
            &[i64::MAX, i64::MAX - 2], &[1, i64::MAX], &[-1], &[],
        ] {
            let index = map(ids);
            for id in [i64::MIN, -1, 0, 1, 2, 3, 4, 5, i64::MAX - 2, i64::MAX - 1, i64::MAX] {
                let want = ids.iter().position(|&key| key >= 0 && key == id).map(|i| i as u32);
                assert_eq!(index.lookup(id), want, "ids={ids:?} id={id}");
            }
        }
    }

    #[test]
    fn top_k_matches_bruteforce_f64() {
        let dir = tempfile::tempdir().unwrap();
        let (vs, idv) = (vectors(1000, 3), ids(1000));
        let cfg = build_db(dir.path(), &vs, &idv, "7");
        let (c, _) = built(&cfg);
        let q = vectors(1, 99).remove(0);
        let keyword: HashMap<u32, f64> = [(3u32, 1.0), (10, 0.5), (700, 0.25)].into_iter().collect();
        let got = c.top_k(&q, &keyword, 10);

        let norm = |v: &[f32]| v.iter().map(|x| (*x as f64).powi(2)).sum::<f64>().sqrt();
        let mut brute: Vec<(f64, String)> = vs
            .iter()
            .enumerate()
            .map(|(i, v)| {
                let cos = v.iter().zip(&q).map(|(a, b)| *a as f64 * *b as f64).sum::<f64>() / (norm(v) * norm(&q));
                let sem = ((cos + 1.0) / 2.0).max(0.0);
                let kw = *keyword.get(&(i as u32)).unwrap_or(&0.0);
                (0.2 * kw + 0.8 * sem, idv[i].clone())
            })
            .collect();
        brute.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap().then_with(|| a.1.cmp(&b.1)));
        let got_ids: Vec<&str> = got.iter().map(|r| c.chunk_id(r.row)).collect();
        let want_ids: Vec<&str> = brute.iter().take(10).map(|b| b.1.as_str()).collect();
        assert_eq!(got_ids, want_ids);
        for (r, b) in got.iter().zip(&brute) {
            assert!((r.score - b.0).abs() < 1e-6, "{} vs {}", r.score, b.0);
        }
        assert!(got.iter().any(|r| r.keyword > 0.0) || !keyword.keys().any(|k| got.iter().any(|r| r.row == *k)));
    }

    #[test]
    fn ties_break_by_chunk_id() {
        let dir = tempfile::tempdir().unwrap();
        let v = vectors(1, 5).remove(0);
        // Five identical vectors: equal scores, so only chunk_id can order them.
        let idv: Vec<String> = ["e", "b", "d", "a", "c"].iter().map(|s| format!("{s:0>64}")).collect();
        let cfg = build_db(dir.path(), &vec![v.clone(); 5], &idv, "7");
        let (c, _) = built(&cfg);
        let got: Vec<&str> = c.top_k(&v, &HashMap::new(), 3).iter().map(|r| c.chunk_id(r.row)).collect();
        assert_eq!(got, vec![idv[3].as_str(), idv[1].as_str(), idv[4].as_str()]); // a, b, c
    }

    fn chmod(p: &std::path::Path, mode: u32) {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(p, std::fs::Permissions::from_mode(mode)).unwrap();
    }

    /// Final review 2026-10-19 (I3): the Python server searched a store it
    /// could not write; Rust lost semantic search whenever `data/cache/` was
    /// not writable (a sandboxed session). It now builds a private cache in
    /// the user's temp directory instead, and never writes the store.
    #[test]
    fn unwritable_cache_dir_falls_back_to_a_private_temp_cache() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(12, 9), &ids(12), "7");
        // Locked BEFORE the metadata is read: persisting it would otherwise
        // create data/cache/ first and the store would look writable.
        let data = cfg.cache_dir.parent().unwrap().to_path_buf();
        chmod(&data, 0o555);
        let meta = MetaCache::default().index(&cfg).unwrap();
        let tmp = tempfile::tempdir().unwrap();
        let fallback = tmp.path().join("zurvan-mcp-vectors");
        let got = Loader::with_fallback(Some(fallback.clone())).get(&cfg, &meta, &|_, _| {});
        chmod(&data, 0o755);
        let cache = got.expect("served from the fallback cache");
        assert_eq!(cache.rows(), 12);
        assert!(!cfg.cache_dir.exists(), "the store was not written");
        assert_eq!(std::fs::metadata(&fallback).unwrap().permissions().mode() & 0o777, 0o700);
        let file = fallback.join(format!("vectors-{}.zvec", cache.key()));
        assert_eq!(std::fs::metadata(&file).unwrap().permissions().mode() & 0o777, 0o600);
    }

    #[test]
    fn cache_failure_names_the_path_and_the_fix() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(4, 3), &ids(4), "7");
        // Locked BEFORE the metadata is read: persisting it would otherwise
        // create data/cache/ first and the store would look writable.
        let data = cfg.cache_dir.parent().unwrap().to_path_buf();
        chmod(&data, 0o555);
        let meta = MetaCache::default().index(&cfg).unwrap();
        let tmp = tempfile::tempdir().unwrap();
        chmod(tmp.path(), 0o555);
        let got = Loader::with_fallback(Some(tmp.path().join("zurvan-mcp-vectors"))).get(&cfg, &meta, &|_, _| {});
        chmod(&data, 0o755);
        chmod(tmp.path(), 0o755);
        let err = got.err().expect("nowhere writable");
        assert!(err.contains(&cfg.cache_dir.display().to_string()), "{err}");
        assert!(err.contains("zurvan-mcp build-cache"), "{err}");
    }

    #[test]
    fn a_fallback_dir_owned_by_someone_else_is_refused() {
        // /tmp is shared on Linux: a directory planted under the fallback name
        // by another account must never hold our cache. A directory we do not
        // own is simulated by one that is not a directory at all.
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(4, 3), &ids(4), "7");
        // Locked BEFORE the metadata is read: persisting it would otherwise
        // create data/cache/ first and the store would look writable.
        let data = cfg.cache_dir.parent().unwrap().to_path_buf();
        chmod(&data, 0o555);
        let meta = MetaCache::default().index(&cfg).unwrap();
        let tmp = tempfile::tempdir().unwrap();
        let planted = tmp.path().join("zurvan-mcp-vectors");
        std::os::unix::fs::symlink(tmp.path(), &planted).unwrap();
        let got = Loader::with_fallback(Some(planted)).get(&cfg, &meta, &|_, _| {});
        chmod(&data, 0o755);
        assert!(got.is_err(), "a symlinked fallback dir is refused");
    }

    #[test]
    fn new_generation_triggers_rebuild() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(20, 6), &ids(20), "7");
        let metas = MetaCache::default();
        let loader = Loader::default();
        let a = loader.get(&cfg, &metas.index(&cfg).unwrap(), &|_, _| {}).unwrap();
        let again = loader.get(&cfg, &metas.index(&cfg).unwrap(), &|_, _| {}).unwrap();
        assert!(Arc::ptr_eq(&a, &again), "same generation reuses the loaded map");

        let other = tempfile::tempdir().unwrap();
        let next = build_db(other.path(), &vectors(30, 7), &ids(30), "8");
        std::fs::rename(&next.search_db, &cfg.search_db).unwrap();
        let b = loader.get(&cfg, &metas.index(&cfg).unwrap(), &|_, _| {}).unwrap();
        assert_eq!(b.rows(), 30);
        assert_ne!(a.key(), b.key());
        let files = std::fs::read_dir(&cfg.cache_dir).unwrap().filter(|e| e.as_ref().unwrap().path().extension().is_some_and(|x| x == "zvec")).count();
        assert_eq!(files, 2);
    }

    #[test]
    fn concurrent_builders_agree() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(300, 8), &ids(300), "7");
        let meta = MetaCache::default().index(&cfg).unwrap();
        let key = cache_key(&meta);
        let paths: Vec<std::path::PathBuf> = std::thread::scope(|s| {
            let hs: Vec<_> = (0..4)
                .map(|_| s.spawn(|| build(&cfg, &open_ro(&cfg.search_db).unwrap(), &key, &|_, _| {}).unwrap()))
                .collect();
            hs.into_iter().map(|h| h.join().unwrap()).collect()
        });
        assert!(paths.windows(2).all(|w| w[0] == w[1]));
        let raced = std::fs::read(&paths[0]).unwrap();
        // A single build elsewhere produces byte-identical output.
        let solo_dir = tempfile::tempdir().unwrap();
        let solo_cfg = Config { cache_dir: solo_dir.path().join("cache"), ..cfg.clone() };
        let solo = build(&solo_cfg, &open_ro(&cfg.search_db).unwrap(), &key, &|_, _| {}).unwrap();
        assert_eq!(raced, std::fs::read(solo).unwrap());
        let leftovers = std::fs::read_dir(&cfg.cache_dir).unwrap().filter(|e| e.as_ref().unwrap().file_name().to_string_lossy().contains(".tmp-")).count();
        assert_eq!(leftovers, 0, "no temp files survive");
    }

    #[test]
    fn prune_keeps_two() {
        let dir = tempfile::tempdir().unwrap();
        let d = dir.path();
        for (i, name) in ["vectors-a.zvec", "vectors-b.zvec", "vectors-c.zvec", "vectors-d.zvec"].iter().enumerate() {
            let p = d.join(name);
            std::fs::write(&p, b"x").unwrap();
            let t = std::time::SystemTime::UNIX_EPOCH + std::time::Duration::from_secs(1_000_000 + i as u64 * 10);
            std::fs::File::options().write(true).open(&p).unwrap().set_modified(t).unwrap();
        }
        std::fs::write(d.join("unrelated.txt"), b"keep").unwrap();
        prune(d, 2);
        let mut left: Vec<String> = std::fs::read_dir(d).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
        left.sort();
        assert_eq!(left, vec!["unrelated.txt", "vectors-c.zvec", "vectors-d.zvec"]);
    }

    /// Final review minor 5: only `build` tightened the cache dir, so a dir
    /// created loose (0755) before that fix stayed listable by other accounts.
    #[test]
    fn opening_an_existing_cache_tightens_a_loose_cache_dir() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(6, 1), &ids(6), "7");
        let meta = MetaCache::default().index(&cfg).unwrap();
        Loader::with_fallback(None).get(&cfg, &meta, &|_, _| {}).unwrap();
        chmod(&cfg.cache_dir, 0o755);
        let again = Loader::with_fallback(None);
        again.get(&cfg, &meta, &|_, _| {}).unwrap();
        assert_eq!(again.builds(), 0, "opened, not rebuilt");
        assert_eq!(std::fs::metadata(&cfg.cache_dir).unwrap().permissions().mode() & 0o777, 0o700);
    }

    /// Final review minor 8: every server rebuilt the ~490 MB cache after each
    /// promote. A build in progress in another process (its marker) is now
    /// waited for, not repeated.
    #[test]
    fn a_build_in_progress_elsewhere_is_waited_for_not_repeated() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(8, 2), &ids(8), "7");
        let meta = MetaCache::default().index(&cfg).unwrap();
        let key = cache_key(&meta);
        std::fs::create_dir_all(&cfg.cache_dir).unwrap();
        let marker = cfg.cache_dir.join(format!("vectors-{key}.zvec.building"));
        std::fs::write(&marker, b"other process").unwrap();
        let loader = Loader::with_fallback(None);
        std::thread::scope(|s| {
            s.spawn(|| {
                std::thread::sleep(std::time::Duration::from_millis(400));
                build_in(&cfg.cache_dir, &open_ro(&cfg.search_db).unwrap(), &key, &|_, _| {}).unwrap();
                std::fs::remove_file(&marker).unwrap();
            });
            let c = loader.get(&cfg, &meta, &|_, _| {}).unwrap();
            assert_eq!(c.rows(), 8);
        });
        assert_eq!(loader.builds(), 0, "waited for the other builder instead of building again");
    }

    #[test]
    fn a_stale_build_marker_is_taken_over() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(5, 3), &ids(5), "7");
        let meta = MetaCache::default().index(&cfg).unwrap();
        let key = cache_key(&meta);
        std::fs::create_dir_all(&cfg.cache_dir).unwrap();
        let marker = cfg.cache_dir.join(format!("vectors-{key}.zvec.building"));
        let f = std::fs::File::create(&marker).unwrap();
        f.set_modified(std::time::SystemTime::now() - std::time::Duration::from_secs(3600)).unwrap();
        let loader = Loader::with_fallback(None);
        assert_eq!(loader.get(&cfg, &meta, &|_, _| {}).unwrap().rows(), 5);
        assert_eq!(loader.builds(), 1, "a dead builder's marker does not block forever");
        assert!(!marker.exists(), "the build removes its marker");
    }

    #[test]
    fn a_build_leaves_no_marker_behind() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = build_db(dir.path(), &vectors(4, 4), &ids(4), "7");
        let meta = MetaCache::default().index(&cfg).unwrap();
        let loader = Loader::with_fallback(None);
        loader.get(&cfg, &meta, &|_, _| {}).unwrap();
        assert_eq!(loader.builds(), 1);
        let leftovers: Vec<_> = std::fs::read_dir(&cfg.cache_dir).unwrap().filter_map(Result::ok)
            .filter(|e| e.file_name().to_string_lossy().ends_with(".building")).collect();
        assert!(leftovers.is_empty());
    }
}
