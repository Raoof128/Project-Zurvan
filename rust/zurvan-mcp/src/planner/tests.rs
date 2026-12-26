//! Exercise all tiers against throwaway stores. Do not depend on a project
//! registry, a model download, or a production index.
use super::*;
use crate::config::Config;
use crate::embed::mock;
use crate::testutil::{search_db, Chunk};
use std::fs;
use std::os::unix::fs::symlink;
use std::path::Path;

const CLAIM: &str = "clm_0123456789abcdef";
const CLAIM_PAGE: &str = "wiki/claims/claim-0a1b2c3d.md";
const HASH: &str = "abcd01234567";
type Row<'a> = (&'a str, &'a str, &'a str);

fn create_index(path: &Path, rows: &[Row<'_>], provider: &str, revision: &str) {
    let chunks: Vec<_> = rows
        .iter()
        .map(|&(chunk_id, source_path, text)| Chunk {
            chunk_id,
            source_path,
            heading: None,
            text,
            indexed_at: "2026-12-20T00:00:00",
            vector: mock(text),
        })
        .collect();
    search_db(
        path,
        provider,
        "deterministic_hash",
        &chunks,
        &[("built_from_revision", revision)],
    );
}

fn page(root: &Path, rel: &str, text: &str) {
    let target = root.join(rel);
    fs::create_dir_all(target.parent().unwrap()).unwrap();
    fs::write(target, text).unwrap();
}

fn store(rows: &[Row<'_>], provider: &str) -> (tempfile::TempDir, SearchState) {
    let tmp = tempfile::tempdir().unwrap();
    let cfg = Config::resolve_from(Some(tmp.path().to_owned()), |_| None);
    for &(_, path, text) in rows {
        page(&cfg.root, path, text);
    }
    create_index(&cfg.search_db, rows, provider, "1");
    (tmp, SearchState::new(cfg))
}

fn plan(state: &SearchState, query: &str) -> PlanResult {
    plan_search(state, query, 10, &|_, _| {}).unwrap()
}

fn claim(status: &str) -> String {
    format!("---\nauthority: structured\nclaim_id: \"{CLAIM}\"\nstatus: {status}\n---\n\n# Record\nstate_marker")
}

#[test]
fn semantic_search_is_identity_and_limits_fail_before_io() {
    let q = "how knowledge evolves";
    let (_tmp, state) = store(&[("c1", "wiki/a.md", q)], "mock");
    for (q, limit) in [
        ("plain", 0),
        ("plain", 51),
        ("x\0y", 1),
        (&"a".repeat(4097), 1),
    ] {
        assert!(plan_search(&state, q, limit, &|_, _| {}).is_err());
    }
    let keys = (0..33)
        .map(|i| format!("claim-{i:08x}"))
        .collect::<Vec<_>>()
        .join(" ");
    assert!(plan_search(&state, &keys, 10, &|_, _| {}).is_err());
    assert_eq!(state.meta.computations(), 0);
    let r = plan(&state, q);
    assert_eq!(r.status, "ok");
    assert_eq!(r.route, "semantic");
    assert_eq!(r.search.hits, state.hybrid(q, 10).unwrap());
    assert_eq!(r.tiers, ["T2"]);
    assert_eq!(r.policy_id, "weighted_sum_v1_kw0.2");
}

#[test]
fn direct_resolution_and_status_recheck_after_in_place_change() {
    let (_tmp, state) = store(
        &[
            ("c1", CLAIM_PAGE, &claim("asserted")),
            (
                "c2",
                "wiki/decisions/choose-red.md",
                "Prefer this alternative",
            ),
            ("c3", "wiki/note.md", "Another state_marker here"),
        ],
        "mock",
    );
    let r = plan(&state, CLAIM);
    assert_eq!(r.resolver, "hit");
    assert_eq!(r.status, "ok");
    assert_eq!(r.search.hits[0].source_path, CLAIM_PAGE);
    assert_eq!(r.tiers[0], "T0");
    assert_eq!(r.search.hits[0].score_f64(), 1.0);
    assert_eq!(
        r.search.hits.iter().filter(|h| h.chunk_id == "c1").count(),
        1
    );
    let r = plan(&state, "choose-red");
    assert_eq!(r.search.hits[0].chunk_id, "c2");
    assert_eq!(r.route, "exact_identifier");
    page(&state.cfg.root, CLAIM_PAGE, &claim("superseded"));
    for key in [CLAIM, "claim-0a1b2c3d"] {
        let r = plan(&state, key);
        assert_eq!(r.status, "not_current");
        assert_eq!(r.claim_status.as_deref(), Some("superseded"));
        assert_eq!(r.tiers[0], "T0");
    }
    assert!(plan(&state, "state_marker")
        .search
        .hits
        .iter()
        .all(|h| h.source_path != CLAIM_PAGE));
    assert_eq!(plan(&state, "clm_ffffffffffffffff").status, "not_found");
}

#[test]
fn selected_index_and_authorized_path_uniqueness() {
    let (_tmp, mut state) = store(
        &[
            ("c1", "docs/guide.md", "read this first"),
            ("c2", "wiki/traces/guide.md", "read private event"),
            (
                "c3",
                "docs/evaluation/retrieval/guide.md",
                "excluded report",
            ),
        ],
        "mock",
    );
    let mut cfg = (*state.cfg).clone();
    cfg.search_db = cfg.root.join("data").join("main ? #.sqlite");
    fs::rename(&state.cfg.search_db, &cfg.search_db).unwrap();
    state = SearchState::new(cfg);
    for q in ["./docs/guide.md", "guide.md"] {
        let r = plan(&state, q);
        assert_eq!(r.route, "path");
        assert_eq!(r.tiers, ["T0"]);
        assert_eq!(r.search.hits[0].chunk_id, "c1");
    }
    assert!(!state.cfg.root.join("data/search.sqlite").exists());
    let path = state.cfg.root.join("docs/guide.md");
    fs::remove_file(&path).unwrap();
    symlink(state.cfg.root.join("wiki/traces/guide.md"), path).unwrap();
    assert!(plan(&state, "guide.md").search.hits.is_empty());
    assert!(plan(&state, "read this first").search.hits.is_empty());
}

#[test]
fn path_suffix_candidates_are_ranked_and_never_escape_root() {
    let (tmp, state) = store(
        &[
            ("long", "docs/user-guide/intro.md", "one"),
            ("short", "wiki/intro.md", "two"),
        ],
        "mock",
    );
    let outside = tempfile::tempdir().unwrap();
    page(outside.path(), "intro.md", "secret");
    symlink(
        outside.path().join("intro.md"),
        tmp.path().join("docs/intro.md"),
    )
    .unwrap();
    let r = plan(&state, "intro.md");
    assert_eq!(&r.tiers[..2], &["T1", "T1"]);
    assert_eq!(r.search.hits[0].source_path, "wiki/intro.md");
    assert_eq!(r.search.hits[1].source_path, "docs/user-guide/intro.md");
    assert_eq!(plan(&state, "user-guide/intro.md").tiers[0], "T0");
}

#[test]
fn hash_prefix_and_ambiguous_round_robin() {
    let first = format!("---\nhash: {HASH}{}\n---\n", "1".repeat(52));
    let second = format!("---\nhash: {HASH}{}\n---\n", "2".repeat(52));
    let (_tmp, state) = store(
        &[
            ("a1", "wiki/sources/a.md", &first),
            ("a2", "wiki/sources/a.md", &first),
            ("b1", "wiki/sources/b.md", &second),
            ("b2", "wiki/sources/b.md", &second),
            ("c", "wiki/note.md", "revision 1afedca312346789"),
        ],
        "mock",
    );
    let r = plan(&state, HASH);
    assert_eq!(r.resolver, "ambiguous");
    assert_eq!(&r.tiers[..4], &["T0"; 4]);
    assert_eq!(
        r.search
            .hits
            .iter()
            .take(4)
            .map(|h| h.chunk_id.as_str())
            .collect::<Vec<_>>(),
        ["a1", "b1", "a2", "b2"]
    );
    let r = plan(&state, "1AFEDCA31234");
    assert_eq!(r.status, "ok");
    assert_eq!(r.tiers[0], "T1");
    assert_eq!(r.search.hits[0].chunk_id, "c");
    assert_eq!(plan(&state, &"a1".repeat(32)).status, "not_found");
    assert_eq!(plan(&state, &"a1".repeat(20)).status, "ok");
}

#[test]
fn selective_literal_is_verified_and_common_literal_keeps_hybrid_first() {
    let (_tmp, state) = store(
        &[
            ("a", "wiki/a.md", "some --freeze flag"),
            ("b", "wiki/b.md", "plain freeze"),
            ("c", "wiki/c.md", "freeze"),
        ],
        "mock",
    );
    let r = plan(&state, "--freeze");
    assert_eq!(r.tiers.iter().filter(|&&t| t == "T1").count(), 1);
    assert_eq!(r.search.hits[0].score_f64(), 0.99);
    assert_eq!(r.search.hits[0].chunk_id, "a");
    assert_eq!(r.t1_selective, Some(true));
    let q = "\"freeze\"";
    let r = plan_search(&state, q, 2, &|_, _| {}).unwrap();
    assert_eq!(r.t1_selective, Some(false));
    let h = state.hybrid(q, 2).unwrap();
    assert_eq!(&r.search.hits[..h.len()], h);
    assert!(r.search.hits.len() <= 2);
    let r = plan(&state, "\u{60}freeze\" OR \"flag\u{60}");
    assert!(!r.tiers.contains(&"T1"));
    assert_eq!(r.status, "ok");
}

#[test]
fn unavailable_model_cannot_turn_into_keyword_fill_or_unqualified_success() {
    let (_tmp, state) = store(&[("a", "wiki/note.md", "search_hybrid")], "unsupported");
    let r = plan(&state, "search_hybrid");
    assert_eq!(r.tiers, ["T1"]);
    assert_eq!(r.status, "degraded");
    assert!(r.search.notice.is_some());
    assert!(plan_search(&state, "plain query", 3, &|_, _| {}).is_err());
}

#[test]
fn stale_claim_and_new_page_are_not_confused_with_a_miss() {
    let (_tmp, state) = store(&[("n", "wiki/note.md", "ordinary")], "mock");
    assert_eq!(plan(&state, CLAIM).status, "not_found");
    page(&state.cfg.root, CLAIM_PAGE, &claim("asserted"));
    let r = plan(&state, CLAIM);
    assert_eq!(r.status, "degraded");
    assert!(r.search.notice.is_some());
}

#[test]
fn promotion_between_hybrid_and_exact_restarts_the_whole_plan() {
    let q = "answer_code";
    let (_tmp, state) = store(&[("old", "wiki/page.md", q)], "mock");
    let old = state.cfg.search_db.clone();
    let new = old.with_extension("next");
    create_index(&new, &[("next", "wiki/page.md", q)], "mock", "2");
    // This hook is Fn rather than FnMut, so use an atomic one-shot flag.
    let once = std::sync::atomic::AtomicBool::new(false);
    *state.after_hydrate.lock().unwrap() = Some(Box::new(move || {
        if !once.swap(true, std::sync::atomic::Ordering::Relaxed) {
            fs::rename(&new, &old).unwrap();
        }
    }));
    let r = plan(&state, q);
    let Served::Index(meta) = r.search.served else {
        panic!("expected index metadata")
    };
    assert_eq!(meta.built_from_revision, Some(2));
    assert_eq!(r.search.hits.len(), 1);
    assert_eq!(r.search.hits[0].chunk_id, "next");
    assert_eq!(r.tiers, ["T1"]);
}

#[test]
fn cached_candidates_cannot_supply_a_key_after_an_in_place_rewrite() {
    let source = "wiki/sources/a.md";
    let digest = format!("{HASH}{}", "1".repeat(52));
    let text = format!("---\nhash: {digest}\n---\n");
    let (_tmp, state) = store(
        &[
            ("a", "wiki/claims/member.md", &claim("asserted")),
            ("b", source, &text),
        ],
        "mock",
    );
    assert_eq!(plan(&state, CLAIM).resolver, "hit");
    assert_eq!(plan(&state, &digest).resolver, "hit");
    page(
        &state.cfg.root,
        "wiki/claims/member.md",
        &claim("asserted").replace(CLAIM, "clm_aaaabbbbccccdddd"),
    );
    page(&state.cfg.root, source, &text.replace(HASH, "aa11bb22cc33"));
    for q in [CLAIM, &digest] {
        let r = plan(&state, q);
        assert_eq!(r.status, "not_found");
        assert!(!r.tiers.contains(&"T0"));
    }
}
