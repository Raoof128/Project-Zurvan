//! Opt-in MCP port of scripts/query_planner.py, including Z3a-H. The caller
//! can supply text and a result count, never a project, root, path override
//! or authorization flag. All lanes use the server's configured store.
mod exact;
mod resolver;
mod router;
#[cfg(test)]
mod tests;

use crate::claims::NONCURRENT;
use crate::search::{stage, Hit, SearchResult, SearchState, Served};
use crate::store::{open_at, GENERATION_CHANGED, GENERATION_RETRIES};
pub(crate) use resolver::ResolverCache;
use router::Route;
use std::collections::HashSet;

#[derive(Debug)]
pub struct PlanResult {
    pub search: SearchResult,
    pub status: &'static str,
    pub route: &'static str,
    pub rules_fired: Vec<&'static str>,
    pub resolver: &'static str,
    pub policy_id: &'static str,
    pub claim_status: Option<String>,
    pub t1_selective: Option<bool>,
    /// Aligned with search.hits in final (deduplicated) order.
    pub tiers: Vec<&'static str>,
}

pub fn plan_search(
    state: &SearchState,
    query: &str,
    limit: usize,
    on_progress: &dyn Fn(u64, u64),
) -> Result<PlanResult, String> {
    if !(1..=50).contains(&limit) || query.contains('\0') || query.chars().count() > 4096 {
        return Err(
            "Planner requires a limit of 1–50 and at most 4096 characters without NUL.".into(),
        );
    }
    let root = &state.cfg.root;
    for attempt in 0..=GENERATION_RETRIES {
        let r = {
            let _timing = stage("planner_route");
            router::route(query, |slug| resolver::decision_exists(root, slug))
        };
        if r.keys.len() > 32 {
            return Err("Planner accepts at most 32 distinct keys.".into());
        }
        if r.class == "semantic" {
            // Identity on ordinary semantic calls. Model failure has no
            // exact answer to fall back on, so propagate it to the handler.
            let (mut hits, meta) = state.hybrid_or_unavailable(query, limit, on_progress)??;
            // The selected index can outlive permission for a page. Recheck
            // its current target without reordering the still-authorized rows.
            hits.retain(|h| resolver::visible(root, &h.source_path, false));
            return Ok(PlanResult {
                tiers: vec!["T2"; hits.len()],
                search: SearchResult {
                    hits,
                    notice: None,
                    served: Served::Index(meta),
                },
                status: "ok",
                route: r.class,
                rules_fired: r.rules,
                resolver: "n/a",
                policy_id: "weighted_sum_v1_kw0.2",
                claim_status: None,
                t1_selective: None,
            });
        }
        match routed(state, query, limit, on_progress, r) {
            Err(e) if e == GENERATION_CHANGED && attempt < GENERATION_RETRIES => continue,
            result => return result,
        }
    }
    Err(GENERATION_CHANGED.into())
}

fn routed(
    state: &SearchState,
    query: &str,
    limit: usize,
    on_progress: &dyn Fn(u64, u64),
    route: Route<'_>,
) -> Result<PlanResult, String> {
    let cfg = &state.cfg;
    // Start with hybrid's ACTUAL served generation. A publication between
    // its hydration and open_at forces the whole plan to restart. Never
    // combine scores from one generation with exact hits from another.
    let mut degraded = false;
    let (mut t2, meta) = match state.hybrid_or_unavailable(query, limit, on_progress) {
        Ok(Ok((hits, meta))) => (hits, meta),
        Err(e) | Ok(Err(e)) if e.contains(GENERATION_CHANGED) => {
            return Err(GENERATION_CHANGED.into())
        }
        _ => {
            degraded = true;
            (vec![], state.meta.index(cfg)?)
        }
    };
    let conn = open_at(&cfg.search_db, meta.generation)?;
    let res = {
        let _timing = stage("planner_resolve");
        state
            .planner_cache
            .resolve(&cfg.root, &route)
            .map_err(|_| "Could not read the planner directory or page metadata.")?
    };
    let mut t0 = {
        let _timing = stage("planner_t0");
        exact::direct(&conn, &res, limit).unwrap_or_else(|_| {
            degraded = true;
            vec![]
        })
    };
    let mut t1 = {
        let _timing = stage("planner_t1");
        exact::literals(&conn, &route, &res).unwrap_or_else(|_| {
            degraded = true;
            vec![]
        })
    };
    // Recheck authorization at use, including stale index entries. Explicit
    // claim keys keep historical T0 answers, labelled with their live status.
    t0.retain(|h| resolver::visible(&cfg.root, &h.source_path, route.claim));
    t1.retain(|h| resolver::visible(&cfg.root, &h.source_path, false));
    t2.retain(|h| resolver::visible(&cfg.root, &h.source_path, false));
    let missing = !res.pages.is_empty() && t0.is_empty();
    let status = if route.authoritative() && res.status == "miss" {
        "not_found"
    } else if res
        .claim_status
        .as_deref()
        .is_some_and(|s| NONCURRENT.contains(&s))
    {
        "not_current"
    } else if degraded || missing {
        "degraded"
    } else {
        "ok"
    };
    let notice = if degraded {
        Some("One or more search lanes were unavailable. Results may be incomplete.".into())
    } else if missing && status == "degraded" {
        Some("A resolved page is absent from the selected index. Check refresh status.".into())
    } else {
        None
    };
    let selective = t1.len() <= limit / 2;
    let (hits, tiers) = merge(t0, t1, t2, selective, limit);
    Ok(PlanResult {
        search: SearchResult {
            hits,
            notice,
            served: Served::Index(meta),
        },
        status,
        route: route.class,
        rules_fired: route.rules,
        resolver: res.status,
        policy_id: "routed_tiers_v2",
        claim_status: res.claim_status,
        t1_selective: Some(selective),
        tiers,
    })
}

fn merge(
    t0: Vec<Hit>,
    t1: Vec<Hit>,
    t2: Vec<Hit>,
    selective: bool,
    limit: usize,
) -> (Vec<Hit>, Vec<&'static str>) {
    let mut lanes = [("T0", t0), ("T1", t1), ("T2", t2)];
    if !selective {
        lanes.swap(1, 2);
    }
    let mut seen = HashSet::new();
    lanes
        .into_iter()
        .flat_map(|(tier, rows)| rows.into_iter().map(move |r| (r, tier)))
        .filter(|(row, _)| seen.insert(row.chunk_id.clone()))
        .take(limit)
        .unzip()
}
