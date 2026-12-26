//! `zurvan-mcp [--root DIR] [serve]` — stdio MCP server. Logs go to stderr;
//! stdout carries JSON-RPC only.
use rmcp::ServiceExt;
use std::path::PathBuf;
use zurvan_mcp::config::Config;
use zurvan_mcp::server::ZurvanServer;

fn parse_args() -> (Option<PathBuf>, String) {
    let mut root = None;
    let mut cmd = "serve".to_string();
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        match a.as_str() {
            "--root" => root = it.next().map(PathBuf::from),
            other => cmd = other.to_string(),
        }
    }
    (root, cmd)
}

#[tokio::main(flavor = "multi_thread")]
async fn main() -> anyhow::Result<()> {
    let (root, cmd) = parse_args();
    let cfg = Config::resolve(root);
    match cmd.as_str() {
        "serve" => {
            let server = ZurvanServer::new(cfg);
            server.warm();
            let running = server.serve(rmcp::transport::stdio()).await?;
            running.waiting().await?;
            Ok(())
        }
        "build-cache" => {
            let prepare = std::env::var("ZURVAN_PREPARE_POSTINGS").as_deref() == Ok("1");
            if prepare {
                zurvan_mcp::search::check_postings_destination(&cfg).map_err(anyhow::Error::msg)?;
            }
            let meta = zurvan_mcp::store::MetaCache::default().index(&cfg).map_err(anyhow::Error::msg)?;
            let t = std::time::Instant::now();
            // The store's cache only: a fallback build would "succeed" where
            // the server does not look first.
            let loader = zurvan_mcp::vectors::Loader::with_fallback(None);
            let cache = loader
                .get(&cfg, &meta, &|n, total| eprintln!("  {n}/{total} vectors"))
                .map_err(anyhow::Error::msg)?;
            let path = cfg.cache_dir.join(format!("vectors-{}.zvec", cache.key()));
            let bytes = std::fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
            if prepare {
                let n = zurvan_mcp::search::prepare_common_terms(&cfg, &meta).map_err(anyhow::Error::msg)?;
                eprintln!("prepared {n} common FTS terms");
            }
            println!(
                "vector cache ready: {} rows × {} dims, {} bytes, {:.2} s\n{}",
                cache.rows(),
                cache.dim(),
                bytes,
                t.elapsed().as_secs_f64(),
                path.display()
            );
            Ok(())
        }
        "doctor" | "self-test" => {
            let (report, ok) =
                if cmd == "doctor" { zurvan_mcp::doctor::run(&cfg) } else { zurvan_mcp::selftest::run(&cfg) };
            println!("{report}");
            std::process::exit(if ok { 0 } else { 1 });
        }
        other => {
            eprintln!("zurvan-mcp: unknown command {other:?} (expected: serve | build-cache | doctor | self-test)");
            std::process::exit(2);
        }
    }
}
