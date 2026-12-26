//! Bound all three exact lookups to one read-only, generation-pinned handle.
//! No SQL path scan by substring. FTS punctuation is lossy, so verify bytes
//! against the original heading and text before counting a literal hit.
use super::resolver::Resolution;
use super::router::Route;
use crate::search::{Hit, Score};
use crate::text::py_isspace;
use rusqlite::{params, Connection, Row};
use std::collections::HashSet;

fn read_hit(row: &Row<'_>, score: f64) -> rusqlite::Result<Hit> {
    Ok(Hit {
        chunk_id: row.get(0)?,
        source_path: row.get(1)?,
        heading: row.get(2)?,
        text: row.get::<_, Option<String>>(3)?.unwrap_or_default(),
        keyword: 0.0,
        semantic: 0.0,
        score: Score::F(score),
    })
}

fn page_chunks(
    conn: &Connection,
    page: &str,
    limit: usize,
    score: f64,
) -> rusqlite::Result<Vec<Hit>> {
    let mut stmt = conn.prepare_cached(
        "SELECT chunk_id, source_path, heading, text FROM chunks WHERE source_path = ? ORDER BY rowid LIMIT ?",
    )?;
    let hits = stmt.query_map(params![page, limit as i64], |r| read_hit(r, score))?;
    hits.collect()
}

/// Round-robin across pages so one long page cannot hide an ambiguous prefix.
pub(super) fn direct(
    conn: &Connection,
    res: &Resolution,
    limit: usize,
) -> rusqlite::Result<Vec<Hit>> {
    let mut pages = res
        .pages
        .iter()
        .map(|p| page_chunks(conn, p, limit, 1.0).map(Vec::into_iter))
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut out = Vec::new();
    for _ in 0..limit {
        let before = out.len();
        out.extend(
            pages
                .iter_mut()
                .filter_map(Iterator::next)
                .take(limit - before),
        );
        if out.len() == before || out.len() == limit {
            break;
        }
    }
    Ok(out)
}

fn verified(conn: &Connection, literal: &str, prefix: bool) -> rusqlite::Result<Vec<Hit>> {
    let lit = literal.trim_matches(py_isspace);
    if lit.chars().count() < 3 || !lit.contains(char::is_alphanumeric) {
        return Ok(vec![]);
    }
    if prefix && (!(12..=64).contains(&lit.len()) || !lit.bytes().all(|b| b.is_ascii_hexdigit())) {
        return Ok(vec![]);
    }
    let needle = lit.to_lowercase();
    // Only the fixed suffix can be interpreted as a prefix operator. Quotes
    // supplied by the user are doubled within one bound FTS phrase.
    let expr = format!(
        "\"{}\"{}",
        lit.replace('"', "\"\""),
        if prefix { "*" } else { "" }
    );
    let mut stmt = conn.prepare_cached(
        "SELECT chunk_id, source_path, heading, text FROM chunks WHERE rowid = ?",
    )?;
    let mut candidates = conn.prepare_cached(
        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts), chunk_id LIMIT 200",
    )?;
    let mut hits = vec![];
    for id in candidates.query_map([expr], |r| r.get::<_, i64>(0))? {
        let h = stmt.query_row([id?], |r| read_hit(r, 0.99))?;
        if h.text.to_lowercase().contains(&needle)
            || h.heading
                .as_deref()
                .is_some_and(|s| s.to_lowercase().contains(&needle))
        {
            hits.push(h);
            if hits.len() == 50 {
                break;
            }
        }
    }
    Ok(hits)
}

pub(super) fn literals(
    conn: &Connection,
    route: &Route<'_>,
    res: &Resolution,
) -> rusqlite::Result<Vec<Hit>> {
    let mut hits = vec![];
    for page in &res.partial_paths {
        hits.extend(page_chunks(conn, page, 1, 0.99)?);
    }
    if let Some(lit) = route.literal() {
        hits.extend(verified(conn, lit, false)?);
    }
    if route.class == "hash" {
        let mut have: HashSet<_> = hits.iter().map(|h| h.chunk_id.clone()).collect();
        for key in &route.keys {
            hits.extend(
                verified(conn, key, true)?
                    .into_iter()
                    .filter(|h| have.insert(h.chunk_id.clone())),
            );
        }
    }
    Ok(hits)
}
