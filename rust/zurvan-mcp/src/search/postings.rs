//! Generation-local BM25 postings for short disjunctions with one broad
//! term and at most 128 other rows. No query strings, vectors, permissions,
//! fused scores, or hydrated results are retained. The parent FtsPool owns
//! the pinned read-only connections and the lifetime of these entries.
pub(super) mod prepared;
use super::{FtsPool, VectorCache};
use rusqlite::params_from_iter;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

const MAX_ROWS: usize = 1 << 20;
const MAX_EXTRA: usize = 128;
const MIN_COMMON: usize = 2_048;
const TERMS: usize = 2;

type Key = [u8; 32];

struct Posting {
    // Each nonzero code identifies an exact SQLite f64 bit pattern. The
    // common case has few distinct (term frequency, document length) pairs.
    codes: Vec<u16>,
    scores: Vec<f64>,
}

pub(super) struct TermPostings {
    pub(super) prepared: Option<prepared::Prepared>,
    first: i64,
    span: usize,
    entries: Mutex<VecDeque<(Key, Arc<Posting>)>>,
}

impl TermPostings {
    pub(super) fn new(lo: Option<i64>, hi: Option<i64>) -> Self {
        let first = lo.unwrap_or_default();
        let span = hi
            .and_then(|h| h.checked_sub(first)?.checked_add(1))
            .and_then(|n| usize::try_from(n).ok())
            .filter(|n| (MIN_COMMON..=MAX_ROWS).contains(n))
            .unwrap_or_default();
        Self {
            prepared: None,
            first,
            span,
            entries: Mutex::default(),
        }
    }

    fn index(&self, id: i64) -> Option<usize> {
        usize::try_from(id.checked_sub(self.first)?)
            .ok()
            .filter(|&i| i < self.span)
    }

    fn lookup(&self, key: &Key) -> Option<Arc<Posting>> {
        self.entries
            .lock()
            .ok()?
            .iter()
            .find(|(k, _)| k == key)
            .map(|(_, rows)| rows.clone())
    }

    fn insert(&self, key: Key, parts: Vec<Vec<(i64, f64)>>) -> Option<Arc<Posting>> {
        let mut palette = HashMap::new();
        let mut codes = vec![0; self.span];
        let mut scores = vec![0.0];
        for (id, value) in parts.into_iter().flatten() {
            let bits = value.to_bits();
            let code = if let Some(&code) = palette.get(&bits) {
                code
            } else {
                let code = u16::try_from(scores.len()).ok()?;
                scores.push(value);
                palette.insert(bits, code);
                code
            };
            codes[self.index(id)?] = code;
        }
        let posting = Arc::new(Posting { scores, codes });
        let mut entries = self.entries.lock().ok()?;
        entries.retain(|(old, _)| old != &key);
        entries.truncate(TERMS - 1);
        entries.push_front((key, posting.clone()));
        Some(posting)
    }

    /// `expr` comes from fts_match, which quotes individual word runs and
    /// inserts exactly one " OR " separator. Keep all other shapes on the
    /// original path. The probes have fixed limits, even on common words.
    pub(super) fn dense(&self, pool: &FtsPool, cache: &VectorCache, expr: &str) -> Result<Option<Vec<f64>>, String> {
        if self.span == 0 {
            return Ok(None);
        }
        let terms: Vec<_> = expr.split(" OR ").take(5).collect();
        if !(2..=4).contains(&terms.len()) {
            return Ok(None);
        }
        let mut anchor = None;
        let mut extra = Vec::new();
        for term in terms {
            let key: Key = Sha256::digest(term.as_bytes()).into();
            let mut existing = self.lookup(&key);
            if existing.is_none() {
                let rows = probe(pool, term)?;
                if rows.len() <= MAX_EXTRA {
                    extra.extend(rows);
                    if extra.len() > MAX_EXTRA {
                        return Ok(None);
                    }
                    continue;
                }
                existing = self.load(key);
            }
            if anchor.is_some() {
                return Ok(None);
            }
            anchor = Some((term, key, existing));
        }
        let Some((term, key, existing)) = anchor else {
            return Ok(None);
        };
        let posting = if let Some(p) = existing {
            p
        } else {
            let parts = pool.match_expression(term)?;
            if parts.iter().map(Vec::len).sum::<usize>() < MIN_COMMON {
                return Ok(None);
            }
            let Some(p) = self.insert(key, parts) else {
                return Ok(None);
            };
            p
        };
        let mut codes = posting.codes.clone();
        extra.sort_unstable();
        extra.dedup();
        for &id in &extra {
            let Some(offset) = self.index(id) else { return Ok(None) };
            codes[offset] = 0;
        }
        // Do NOT sum independent term scores. Rounding for overlapping
        // phrases belongs to the original SQLite BM25 implementation.
        let patch = rescore(pool, expr, &extra)?;
        if patch.len() != extra.len() {
            return Ok(None);
        }
        let rows = codes
            .iter()
            .enumerate()
            .filter(|(_, code)| **code != 0)
            .map(|(i, &code)| (self.first + i as i64, posting.scores[code as usize]))
            .chain(patch.iter().copied());
        let (mut low, mut high) = (f64::INFINITY, f64::NEG_INFINITY);
        let mut weights = vec![f64::NAN; cache.rows()];
        for (id, score) in rows {
            // Min-max includes every chunk, even those without a vector.
            low = low.min(score);
            high = high.max(score);
            if let Some(row) = cache.row_for_rowid(id) {
                weights[row as usize] = score;
            }
        }
        for value in &mut weights {
            *value = if value.is_nan() {
                0.0
            } else if low == high {
                1.0
            } else {
                (high - *value) / (high - low)
            };
        }
        Ok(Some(weights))
    }
}

fn probe(pool: &FtsPool, term: &str) -> Result<Vec<i64>, String> {
    pool.with_conn(|c| -> rusqlite::Result<_> {
        let mut st = c.prepare_cached("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?1 LIMIT ?2")?;
        let ids = st.query_map(rusqlite::params![term, (MAX_EXTRA + 1) as i64], |r| r.get(0))?;
        ids.collect()
    })
    .map_err(|e| e.to_string())
}

fn rescore(pool: &FtsPool, expr: &str, ids: &[i64]) -> Result<Vec<(i64, f64)>, String> {
    let Some((&first, &last)) = ids.first().zip(ids.last()) else {
        return Ok(Vec::new());
    };
    // Unary + keeps SQLite from issuing a separate FTS query for every
    // rowid. Each query would recompute document frequencies for the whole
    // corpus. The outer BETWEEN can still seek directly to the narrow span.
    let placeholders = vec!["?"; ids.len()].join(",");
    let sql = format!(
        "SELECT rowid, bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ?1
        AND rowid BETWEEN ?2 AND ?3 AND +rowid IN ({placeholders})"
    );
    pool.with_conn(|c| -> rusqlite::Result<_> {
        let mut st = c.prepare(&sql)?;
        let args = [&expr as &dyn rusqlite::ToSql, &first, &last]
            .into_iter()
            .chain(ids.iter().map(|id| id as &dyn rusqlite::ToSql));
        let rows = st.query_map(params_from_iter(args), |r| Ok((r.get(0)?, r.get(1)?)))?;
        rows.collect()
    })
    .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::Config;
    use crate::search::{fts_match, fts_scores};
    use crate::store::{open_ro, MetaCache};
    use crate::testutil::{search_db, Chunk};
    use crate::vectors::Loader;

    #[test]
    fn phrase_postings_are_exact_bounded_and_per_generation() {
        let root = tempfile::tempdir().unwrap();
        let cfg = Config::resolve_from(Some(root.path().to_owned()), |_| None);
        let rows: Vec<_> = (0..MIN_COMMON + 128)
            .map(|i| {
                let tag = if i % 32 == 0 { "fern" } else { "cedar" };
                (
                    format!("id{i}"),
                    format!(
                        "{tag} {} badge{i} region{} méridien",
                        "grove ".repeat(1 + i % 3),
                        i % 71
                    ),
                )
            })
            .collect();
        let chunks: Vec<_> = rows
            .iter()
            .map(|(id, text)| Chunk {
                chunk_id: id,
                source_path: "wiki/t.md",
                heading: Some("rain forest"),
                text,
                indexed_at: "2026-12-27",
                vector: vec![1.0],
            })
            .collect();
        search_db(&cfg.search_db, "mock", "mock", &chunks, &[]);
        let meta = MetaCache::default().index(&cfg).unwrap();
        let cache = Loader::default().get(&cfg, &meta, &|_, _| {}).unwrap();
        let pool = FtsPool::open(&cfg.search_db, meta.generation, 2).unwrap();
        let conn = open_ro(&cfg.search_db).unwrap();
        for query in [
            "cedar badge0",
            "cedar badge1",
            "badge2 cedar",
            "grove badge3 badge4",
            "grove badge7 badge7",
            "grove zzz",
            "cedar fern",
            "forests region6",
            "méridien badge12",
            "méridien badge76 badge0 badge8",
            "grove cedar",
            "grove grove",
            "cedar",
            "grove badge3 badge4 badge2 badge7",
        ] {
            let want = fts_scores(&conn, &cache, query).unwrap();
            let got = pool.dense_scores(&cache, query).unwrap();
            for (i, w) in got.iter().enumerate() {
                assert_eq!(
                    w.to_bits(),
                    want.get(&(i as u32)).copied().unwrap_or(0.0).to_bits(),
                    "{query} row {i}"
                );
            }
            assert_eq!(got.len(), rows.len());
            let len = pool.postings.entries.lock().unwrap().len();
            assert!(len <= TERMS);
            if query == "cedar badge0" {
                assert_eq!(len, 1);
            }
        }
        assert_eq!(pool.postings.entries.lock().unwrap().len(), TERMS);
        let other = FtsPool::open(&cfg.search_db, meta.generation, 1).unwrap();
        assert!(other.postings.entries.lock().unwrap().is_empty());
        let many = fts_match("grove fern region17 region23").unwrap();
        assert!(pool.postings.dense(&pool, &cache, &many).unwrap().is_none());
    }

    #[test]
    fn suspicious_rowids_cannot_force_an_unbounded_postings_table() {
        assert_eq!(TermPostings::new(None, None).span, 0);
        assert_eq!(TermPostings::new(Some(i64::MIN), Some(i64::MAX)).span, 0);
        assert_eq!(TermPostings::new(Some(0), Some(MAX_ROWS as i64)).span, 0);
        assert_eq!(TermPostings::new(Some(0), Some(MIN_COMMON as i64 - 1)).span, MIN_COMMON);
        let p = TermPostings::new(Some(-3), Some(MIN_COMMON as i64));
        assert_eq!(p.index(i64::MAX), None);
        assert_eq!(p.index(-3), Some(0));
        assert!(p.insert([1; 32], vec![vec![(i64::MAX, -1.0)]]).is_none());
    }
}
