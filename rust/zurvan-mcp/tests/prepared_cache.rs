//! Cross-language contract. Requires Python with the indexer's dependencies.
use std::{fs, path::Path, process::Command};
use zurvan_mcp::{config::Config, search::SearchState, store::MetaCache, vectors};

fn publish(cfg: &Config, name: &str) {
    let wiki = cfg.root.join("wiki");
    fs::create_dir_all(&wiki).unwrap();
    fs::write(wiki.join("a.md"), format!("# Notes\n\n{name} orchard")).unwrap();
    fs::write(wiki.join("b.md"), "# Other\n\na different topic").unwrap();
    if !cfg.search_db.exists() {
        run_cli(cfg, &["knowledge", "bootstrap"]);
    }
    run_cli(cfg, &["index", "search", "--prepare-cache"]);
}

fn run_cli(cfg: &Config, args: &[&str]) {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let result = Command::new(std::env::var("ZURVAN_PYTHON").unwrap_or_else(|_| "python3".into()))
        .current_dir(&cfg.root)
        .env("PYTHONPATH", repo)
        .env("ZURVAN_ROOT", &cfg.root)
        .env("ZURVAN_SEARCH_DB", &cfg.search_db)
        .env("ZURVAN_EMBED_PROVIDER", "mock")
        .env("ZURVAN_CONFIG_DIR", cfg.root.join("config"))
        .args(["-m", "scripts.cli"])
        .args(args)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
}

fn check(reader: &SearchState, word: &str) {
    let hits = reader.hybrid(word, 2).unwrap();
    assert!(hits.iter().any(|h| h.text.contains(word)), "{hits:?}");
    let meta = reader.meta.index(&reader.cfg).unwrap();
    assert!(meta.built_from_manifest.is_some());
    assert!(meta.built_from_revision.is_some());
    assert_eq!(reader.meta.computations(), 0, "must skip the metadata scan");
    assert_eq!(reader.loader.builds(), 0, "must skip the vector build");
    assert_eq!(
        meta,
        MetaCache::default()
            .index_at(&reader.cfg.search_db)
            .unwrap()
    );
}

#[test]
#[ignore = "requires Python with sqlite-vec"]
fn python_to_active_and_fresh_rust_readers() {
    let dir = tempfile::tempdir().unwrap();
    let cfg = Config::resolve_from(Some(dir.path().to_path_buf()), |_| None);
    publish(&cfg, "apricot");
    let active = SearchState::new(cfg.clone());
    check(&active, "apricot");
    let old = active.loader.current().unwrap();
    let old_key = old.key().to_owned();
    let old_row = old.vector(0).to_vec();
    for word in ["peach", "cherry"] {
        publish(&cfg, word);
        check(&active, word);
        check(&SearchState::new(cfg.clone()), word);
    }
    let current = active.loader.current().unwrap();
    assert_ne!(old.key(), current.key());
    assert_eq!(old.rows(), current.rows());
    assert_eq!(old.vector(0), old_row);
    vectors::prune(&cfg.cache_dir, 0);
    let old_path = cfg.cache_dir.join(format!("vectors-{old_key}.zvec"));
    assert!(old_path.exists(), "leased generations survive pruning");
    drop(old);
    vectors::prune(&cfg.cache_dir, 0);
    assert!(!old_path.exists());
}

#[test]
#[ignore = "requires Python with sqlite-vec"]
fn altered_identity_or_lost_cache_rebuilds_from_the_pinned_database() {
    let dir = tempfile::tempdir().unwrap();
    let cfg = Config::resolve_from(Some(dir.path().to_path_buf()), |_| None);
    publish(&cfg, "orchard");
    let meta = MetaCache::default().index(&cfg).unwrap();
    let path = cfg
        .cache_dir
        .join(format!("vectors-{}.zvec", vectors::cache_key(&meta)));
    let manifest = fs::read_dir(&cfg.cache_dir)
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .find(|p| p.extension().is_some_and(|ext| ext == "json"))
        .unwrap();
    for field in [
        "built_from_manifest",
        "built_at",
        "embedding_identity",
        "built_from_revision",
    ] {
        let mut stale = serde_json::to_value(&*meta).unwrap();
        stale[field] = serde_json::Value::Null;
        fs::write(&manifest, serde_json::to_vec(&stale).unwrap()).unwrap();
        let rebuilt = MetaCache::default();
        assert_eq!(rebuilt.index(&cfg).unwrap(), meta, "{field}");
        assert_eq!(rebuilt.computations(), 1);
    }
    let expected = fs::read(&path).unwrap();
    let mut damaged = expected.clone();
    damaged[88] ^= 1;
    let tmp = cfg.cache_dir.join("corrupt-copy");
    fs::write(&tmp, damaged).unwrap();
    fs::rename(tmp, &path).unwrap();
    for _ in 0..2 {
        let reader = SearchState::new(cfg.clone());
        reader.hybrid("orchard", 2).unwrap();
        assert_eq!(reader.loader.builds(), 1);
        assert_eq!(fs::read(&path).unwrap(), expected);
        fs::remove_file(&path).unwrap();
    }
}
