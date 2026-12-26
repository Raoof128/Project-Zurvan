//! The MCP protocol layer: listings from the captured Python fixtures (so the
//! surface is identical by construction), argument validation, dispatch on a
//! blocking thread, and the error flag of design §7A (A5).

use crate::args::validate;
use crate::bridge;
use crate::config::Config;
use crate::context;
use crate::pages;
use crate::graph;
use crate::search::{self, SearchState};
use crate::status;
use crate::store::{self, MetaCache};
use rmcp::model::{
    CacheScope, CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ErrorData, GetPromptRequestParams,
    GetPromptResponse, GetPromptResult, Implementation, InitializeResult, ListPromptsResult, ListResourceTemplatesResult,
    ListResourcesResult, ListToolsResult, PaginatedRequestParams, ProgressNotificationParam, Prompt, ReadResourceRequestParams,
    ReadResourceResponse, ReadResourceResult, Resource, ResourceContents, ResourceTemplate, ServerCapabilities, ServerConfig, Tool,
};
use rmcp::service::RequestContext;
use rmcp::{RoleServer, ServerHandler};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::sync::Arc;

pub const INSTRUCTIONS: &str = include_str!("../instructions.md");
const TOOLS_FIXTURE: &str = include_str!("../fixtures/tools_list.json");
const LISTINGS_FIXTURE: &str = include_str!("../fixtures/listings.json");
pub const LIST_TTL_MS: u64 = 300_000;

/// What a tool produced, before it becomes a `CallToolResult`.
#[derive(Debug, Clone, PartialEq)]
pub enum ToolOutput {
    Text(String),
    Plan { text: String, fields: Value },
    Stats { nodes: i64, edges: i64 },
    /// An explicit tool failure: structured content absent, as Python.
    ArgError(String),
}

/// How many tools this server lists (the captured fixture's count).
pub fn tool_count() -> usize {
    serde_json::from_str::<Value>(TOOLS_FIXTURE).ok().and_then(|v| v["tools"].as_array().map(|a| a.len())).unwrap_or(0)
}

impl From<Result<String, String>> for ToolOutput {
    fn from(result: Result<String, String>) -> Self {
        match result {
            Ok(text) => Self::Text(text),
            Err(error) => Self::ArgError(error),
        }
    }
}

struct Surface {
    tools: Vec<Tool>,
    schemas: HashMap<String, Value>,
    resources: Vec<Resource>,
    templates: Vec<ResourceTemplate>,
    prompts: Vec<Prompt>,
    capabilities: ServerCapabilities,
}

fn surface() -> Surface {
    let tools_v: Value = serde_json::from_str(TOOLS_FIXTURE).expect("tools fixture");
    let listings: Value = serde_json::from_str(LISTINGS_FIXTURE).expect("listings fixture");
    let tools: Vec<Tool> = serde_json::from_value(tools_v["tools"].clone()).expect("tools parse");
    let schemas = tools_v["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| (t["name"].as_str().unwrap().to_string(), t["inputSchema"].clone()))
        .collect();
    Surface {
        tools,
        schemas,
        resources: serde_json::from_value(listings["resources"]["resources"].clone()).expect("resources parse"),
        templates: serde_json::from_value(listings["resourceTemplates"]["resourceTemplates"].clone()).expect("templates parse"),
        prompts: serde_json::from_value(listings["prompts"]["prompts"].clone()).expect("prompts parse"),
        capabilities: serde_json::from_value(listings["initialize"]["capabilities"].clone()).expect("capabilities parse"),
    }
}

#[derive(Clone)]
pub struct ZurvanServer {
    cfg: Arc<Config>,
    surface: Arc<Surface>,
    meta: Arc<MetaCache>,
    search: Arc<SearchState>,
    reader: Arc<bridge::ClaimReader>,
}

impl ZurvanServer {
    pub fn new(cfg: Config) -> Self {
        let cfg = Arc::new(cfg);
        let meta = Arc::new(MetaCache::default());
        let search = Arc::new(SearchState::with(cfg.clone(), meta.clone()));
        ZurvanServer { cfg, surface: Arc::new(surface()), meta, search, reader: Default::default() }
    }

    /// Load everything a first call would otherwise wait for — store
    /// metadata (one full scan of `chunks`), the vector cache (built once per
    /// index generation) and the embedder — off the request path (§7.7).
    pub fn warm(&self) {
        let me = self.clone();
        std::thread::spawn(move || {
            let _ = me.meta.graph(&me.cfg);
            if let Ok(meta) = me.meta.index(&me.cfg) {
                let _ = me.search.loader.get(&me.cfg, &meta, &|_, _| {});
                if crate::embed::Space::for_index(meta.provider.as_deref(), meta.model.as_deref()) == crate::embed::Space::Real {
                    let _ = me.search.embedder();
                }
                // Avoid mapping a second large corpus into hybrid-only
                // clients. A first keyword request still builds or opens it.
                #[cfg(target_os = "macos")]
                if meta.embeddings >= 8192 && search::join_requested() {
                    return;
                }
            }
            me.search.keywords.warm(&me.cfg.root);
        });
    }

    /// `tool_zurvan_orient` (§7A A12): the freshness line (stamp under it),
    /// the search results, then the first 2,000 characters of the top three
    /// distinct result pages; sections separated by a blank line; budgeted.
    fn orient_tool(&self, topic: &str, limit: usize, progress: &dyn Fn(u64, u64)) -> Result<String, String> {
        match self.search.search(topic, true, limit, progress) {
            Err(e) => Err(format!("Error orienting on '{topic}': {e}")),
            Ok(r) => {
                let (hits, notice) = (r.hits, r.notice);
                let mut head = format!("Search index: {}", status::staleness_text(&status::freshness(&self.cfg, &self.meta)));
                // The top pages below are read from the LIVE files, not the
                // index generation the hits came from; their header says so.
                let stamp = status::stamp_for(&self.cfg, &r.served, &self.meta, &[]);
                if !stamp.is_empty() {
                    head.push('\n');
                    head.push_str(&stamp);
                }
                if let Some(n) = notice {
                    head.push('\n');
                    head.push_str(&n);
                }
                let mut parts = vec![head, search::format_results_raw(&hits)];
                let mut paths: Vec<&str> = Vec::new();
                for h in &hits {
                    if !paths.contains(&h.source_path.as_str()) {
                        paths.push(&h.source_path);
                    }
                    if paths.len() == 3 {
                        break;
                    }
                }
                if !paths.is_empty() {
                    parts.push(status::top_pages_header(&self.cfg));
                    parts.extend(paths.iter().map(|p| pages::read_file_slice(&self.cfg, p, 0, 2000)));
                }
                Ok(crate::text::budget(&parts.join("\n\n"), crate::text::RESULT_CHAR_BUDGET))
            }
        }
    }

    /// `tool_zurvan_search`, led by the generation stamp.
    fn search_tool(&self, query: &str, hybrid: bool, limit: usize, progress: &dyn Fn(u64, u64)) -> Result<String, String> {
        match self.search.search(query, hybrid, limit, progress) {
            Err(e) => Err(format!("Error searching Zurvan for '{query}': {e}")),
            Ok(r) => {
                let mut parts = Vec::new();
                let stamp = status::stamp_for(&self.cfg, &r.served, &self.meta, &[]);
                if !stamp.is_empty() {
                    parts.push(stamp);
                }
                parts.extend(r.notice);
                parts.push(search::format_results(&r.hits));
                Ok(parts.join("\n"))
            }
        }
    }

    fn planned_search(&self, query: &str, limit: usize, progress: &dyn Fn(u64, u64)) -> ToolOutput {
        let p = match crate::planner::plan_search(&self.search, query, limit, progress) {
            Ok(plan) => plan,
            Err(_) => return ToolOutput::ArgError(
                "Unable to plan search. Check query bounds and zurvan_status.".into(),
            ),
        };
        // Clients that only show text must also see misses and non-current
        // claims. A related hybrid result is not proof of an exact match.
        let r = &p.search;
        let mut lines = Vec::new();
        let stamp = status::stamp_for(&self.cfg, &r.served, &self.meta, &[]);
        if !stamp.is_empty() {
            lines.push(stamp);
        }
        lines.push(format!("Plan: {} ({}), resolver {}", p.status, p.route, p.resolver));
        if let Some(status) = &p.claim_status {
            lines.push(format!("Claim status: {status}"));
        }
        lines.extend(r.notice.iter().cloned());
        lines.push(search::format_results(&r.hits));
        let text = crate::text::budget(&lines.join("\n"), crate::text::RESULT_CHAR_BUDGET);
        let fields = json!({
            "result": text, "status": p.status, "route": p.route,
            "rules_fired": p.rules_fired, "resolver": p.resolver,
            "policy_id": p.policy_id, "claim_status": p.claim_status,
            "t1_selective": p.t1_selective, "tiers": p.tiers,
            "chunk_ids": r.hits.iter().map(|h| &h.chunk_id).collect::<Vec<_>>(),
        });
        ToolOutput::Plan { text, fields }
    }

    /// Run one already-validated tool call. Blocking: callers run it on a
    /// blocking thread.
    pub fn dispatch(&self, name: &str, args: &Map<String, Value>) -> ToolOutput {
        self.dispatch_with_progress(name, args, &|_, _| {})
    }

    pub fn dispatch_with_progress(&self, name: &str, args: &Map<String, Value>, progress: &dyn Fn(u64, u64)) -> ToolOutput {
        let s = |k: &str| args.get(k).and_then(Value::as_str).unwrap_or("").to_string();
        let i = |k: &str| args.get(k).and_then(Value::as_i64);
        if let Some((tool, writes)) = bridge::bridge_tool(name) {
            let env = bridge::BridgeEnv::from_env(&self.cfg);
            let timeout = if writes { bridge::WRITE_TIMEOUT } else { bridge::EVAL_TIMEOUT };
            let result = if matches!(tool, "claim_history" | "claim_show") {
                self.reader.call(&env, tool, args, std::time::Duration::from_secs(30), progress)
            } else {
                bridge::call(&env, tool, args, timeout, progress)
            };
            return match result {
                Ok((text, Some(rev))) if writes => ToolOutput::Text(format!("{text}\nLedger revision: {rev}")),
                Ok((text, _)) => ToolOutput::Text(text),
                Err(error) => ToolOutput::ArgError(error),
            };
        }
        match name {
            "zurvan_read_page" => ToolOutput::from(pages::read_page(&self.cfg, &s("path"), i("offset"), i("limit"))),
            "zurvan_status" => {
                let (summary, index) = status::status_with_index(&self.cfg, &self.meta);
                ToolOutput::Text(format!(
                    "{summary}\n{}\n{}",
                    self.search.model_status(),
                    self.search.cache_status_for(index.as_deref())
                ))
            }
            "zurvan_context" => {
                let topic = s("topic");
                let hybrid = args.get("hybrid").and_then(Value::as_bool).unwrap_or(true);
                let graph = args.get("graph").and_then(Value::as_bool).unwrap_or(true);
                let limit = i("limit").unwrap_or(10).clamp(1, 50) as usize;
                ToolOutput::Text(match context::bundle(&self.search, &topic, hybrid, graph, limit, progress) {
                    Err(e) => return ToolOutput::ArgError(format!("Error building context for '{topic}': {e}")),
                    Ok(b) => {
                        let mut parts = Vec::new();
                        let extra: Vec<String> = status::graph_part(&self.cfg, &self.meta, b.graph).into_iter().collect();
                        let stamp = status::stamp_for(&self.cfg, &b.served, &self.meta, &extra);
                        if !stamp.is_empty() {
                            parts.push(stamp);
                        }
                        parts.extend(b.notice);
                        parts.push(crate::text::budget(&b.text, crate::text::RESULT_CHAR_BUDGET));
                        parts.join("\n")
                    }
                })
            }
            "zurvan_orient" => {
                let limit = i("limit").unwrap_or(10).clamp(1, 50) as usize;
                ToolOutput::from(self.orient_tool(&s("topic"), limit, progress))
            }
            "zurvan_search" => {
                let hybrid = args.get("hybrid").and_then(Value::as_bool).unwrap_or(true);
                let limit = i("limit").unwrap_or(10).clamp(1, 50) as usize;
                if args.get("plan").and_then(Value::as_bool) == Some(true) {
                    if !hybrid {
                        return ToolOutput::ArgError("Planned search requires hybrid=true.".into());
                    }
                    return self.planned_search(&s("query"), limit, progress);
                }
                ToolOutput::from(self.search_tool(&s("query"), hybrid, limit, progress))
            }
            "zurvan_graph_neighbours" => {
                let conn = store::open_graph(&self.cfg);
                ToolOutput::from(graph::neighbours_tool(conn.as_ref().map_err(Clone::clone), &s("path_or_node_id"), i("limit"), i("cursor")))
            }
            "zurvan_graph_expand" => {
                let conn = store::open_graph(&self.cfg);
                let depth = i("depth").unwrap_or(2).clamp(1, 5) as u32;
                ToolOutput::from(graph::expand_tool(conn.as_ref().map_err(Clone::clone), &s("path_or_node_id"), depth, i("limit"), i("cursor")))
            }
            // Python raises here and the SDK masks an unexpected exception's
            // message: the result is exactly "Error executing tool <name>",
            // isError, no structured content (captured 2026-10-19).
            "zurvan_graph_stats" => match self.meta.graph(&self.cfg) {
                Ok(g) => ToolOutput::Stats { nodes: g.nodes, edges: g.edges },
                Err(_) => ToolOutput::ArgError("Error executing tool zurvan_graph_stats".into()),
            },
            other => ToolOutput::ArgError(format!("Error: {other} not implemented in this build.")),
        }
    }

    /// `resource_graph_stats` (no thousands separators, as Python).
    pub fn graph_stats_text(&self) -> String {
        match self.meta.graph(&self.cfg) {
            Ok(g) => format!("Graph stats: {} nodes, {} edges", g.nodes, g.edges),
            Err(e) => format!("Error: {e}"),
        }
    }
}

fn to_result(out: ToolOutput) -> CallToolResult {
    match out {
        ToolOutput::Plan { text, fields } => {
            let mut r = CallToolResult::success(vec![ContentBlock::text(text)]);
            r.structured_content = Some(fields);
            r.is_error = Some(false);
            r
        }
        ToolOutput::Text(t) => {
            let mut r = CallToolResult::success(vec![ContentBlock::text(t.clone())]);
            r.structured_content = Some(json!({ "result": t }));
            r.is_error = Some(false);
            r
        }
        ToolOutput::Stats { nodes, edges } => {
            let v = json!({ "nodes": nodes, "edges": edges });
            let text = format!("{{\n  \"nodes\": {nodes},\n  \"edges\": {edges}\n}}");
            let mut r = CallToolResult::success(vec![ContentBlock::text(text)]);
            r.structured_content = Some(v);
            r.is_error = Some(false);
            r
        }
        ToolOutput::ArgError(t) => {
            let mut r = CallToolResult::error(vec![ContentBlock::text(t)]);
            r.structured_content = None;
            r
        }
    }
}

impl ServerHandler for ZurvanServer {
    fn get_info(&self) -> ServerConfig {
        let mut info = Implementation::new("Zurvan", env!("CARGO_PKG_VERSION"));
        info.title = Some("Zurvan knowledge engine".into());
        info.description =
            Some("Local-first knowledge base: hybrid search, a knowledge graph, and durable project memory.".into());
        InitializeResult::new(self.surface.capabilities.clone())
            .with_server_info(info)
            .with_instructions(INSTRUCTIONS)
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        Ok(ListToolsResult::with_all_items(self.surface.tools.clone())
            .with_ttl_ms(LIST_TTL_MS)
            .with_cache_scope(CacheScope::Private))
    }

    fn get_tool(&self, name: &str) -> Option<Tool> {
        self.surface.tools.iter().find(|t| t.name == name).cloned()
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let name = request.name.to_string();
        let Some(schema) = self.surface.schemas.get(&name).cloned() else {
            return Ok(to_result(ToolOutput::ArgError(format!("Unknown tool: {name}"))).into());
        };
        let args = match validate(&name, &schema, request.arguments.as_ref()) {
            Ok(a) => a,
            Err(text) => return Ok(to_result(ToolOutput::ArgError(text)).into()),
        };
        // §7A A6: progress only when the caller asked for it with a token —
        // vector-cache builds, model loads and bridge calls report through it.
        let token = context
            .meta
            .get_progress_token()
            .or_else(|| request.meta.as_ref().and_then(|m| m.get_progress_token()));
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<(u64, u64)>();
        let forwarder = token.map(|tok| {
            let peer = context.peer.clone();
            tokio::spawn(async move {
                while let Some((done, total)) = rx.recv().await {
                    let p = ProgressNotificationParam::new(tok.clone(), done as f64).with_total(total as f64);
                    let _ = peer.notify_progress(p).await;
                }
            })
        });
        let me = self.clone();
        let queue = search::stage("blocking_queue");
        let out = tokio::task::spawn_blocking(move || {
            drop(queue);
            let report = |done: u64, total: u64| {
                let _ = tx.send((done, total));
            };
            me.dispatch_with_progress(&name, &args, &report)
        })
        .await
        .unwrap_or_else(|e| ToolOutput::ArgError(format!("Error: tool task failed: {e}")));
        // The sender is gone with the closure; let the last notes out before the result.
        if let Some(f) = forwarder {
            let _ = f.await;
        }
        Ok(to_result(out).into())
    }

    async fn list_resources(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListResourcesResult, ErrorData> {
        Ok(ListResourcesResult::with_all_items(self.surface.resources.clone())
            .with_ttl_ms(LIST_TTL_MS)
            .with_cache_scope(CacheScope::Private))
    }

    async fn list_resource_templates(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListResourceTemplatesResult, ErrorData> {
        Ok(ListResourceTemplatesResult::with_all_items(self.surface.templates.clone())
            .with_ttl_ms(LIST_TTL_MS)
            .with_cache_scope(CacheScope::Private))
    }

    async fn read_resource(
        &self,
        request: ReadResourceRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<ReadResourceResponse, ErrorData> {
        let uri = request.uri.clone();
        let me = self.clone();
        let text = tokio::task::spawn_blocking(move || pages::resource(&me.cfg, &uri, || me.graph_stats_text()))
            .await
            .map_err(|e| ErrorData::internal_error(e.to_string(), None))?;
        match text {
            Some(t) => Ok(ReadResourceResult::new(vec![ResourceContents::text(t, request.uri)]).into()),
            None => Err(ErrorData::resource_not_found(format!("Unknown resource: {}", request.uri), None)),
        }
    }

    async fn list_prompts(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListPromptsResult, ErrorData> {
        Ok(ListPromptsResult::with_all_items(self.surface.prompts.clone())
            .with_ttl_ms(LIST_TTL_MS)
            .with_cache_scope(CacheScope::Private))
    }

    async fn get_prompt(
        &self,
        request: GetPromptRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<GetPromptResponse, ErrorData> {
        let Some((description, text)) = pages::prompt(&request.name) else {
            return Err(ErrorData::invalid_params(format!("Unknown prompt: {}", request.name), None));
        };
        let result: GetPromptResult = serde_json::from_value(json!({
            "description": description,
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}]
        }))
        .map_err(|e| ErrorData::internal_error(e.to_string(), None))?;
        Ok(result.into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::embed::mock;
    use crate::testutil::{registry_db, search_db, Chunk};

    /// A throwaway store whose hybrid search finds `wiki/a.md`, with the page
    /// on disk; the ledger is at `ledger` when given.
    fn orient_store(ledger: Option<i64>) -> (tempfile::TempDir, ZurvanServer) {
        let dir = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(dir.path().join("wiki")).unwrap();
        std::fs::write(dir.path().join("wiki/a.md"), "the seed page body").unwrap();
        let cfg = Config::resolve_from(Some(dir.path().to_path_buf()), |_| None);
        let t = "the seed page";
        let cs = [Chunk { chunk_id: "s", source_path: "wiki/a.md", heading: None, text: t, indexed_at: "2026-10-18T00:00:00", vector: mock(t) }];
        search_db(&cfg.search_db, "mock", "deterministic_hash", &cs, &[("built_from_revision", "1")]);
        if let Some(rev) = ledger {
            registry_db(&cfg.registry_db, rev, "CLEAN");
        }
        (dir, ZurvanServer::new(cfg))
    }

    #[test]
    fn status_stays_bound_to_its_snapshot_when_a_new_map_loads() {
        let (_dir, s) = orient_store(Some(1));
        s.search.hybrid("seed", 1).unwrap();
        let (_, displayed) = status::status_with_index(&s.cfg, &s.meta);
        let mut wrong_count = displayed.as_deref().unwrap().clone();
        wrong_count.embeddings += 1;
        assert!(!s.search.cache_status_for(Some(&wrong_count)).contains("cache: ready"));

        let next = s.cfg.root.join("next.sqlite");
        std::fs::copy(&s.cfg.search_db, &next).unwrap();
        std::fs::rename(&next, &s.cfg.search_db).unwrap();
        s.search.hybrid("seed", 1).unwrap();
        assert!(s.search.cache_status().contains("cache: ready"));
        assert!(!s.search.cache_status_for(displayed.as_deref()).contains("cache: ready"));
    }

    #[test]
    fn status_only_reports_a_cache_ready_for_the_displayed_generation() {
        let (_dir, s) = orient_store(Some(1));
        let status = || match s.dispatch("zurvan_status", &Map::new()) {
            ToolOutput::Text(text) => text,
            _ => panic!("expected a status text"),
        };
        assert!(status().contains("Vector cache: not loaded"));
        s.search.hybrid("seed", 1).unwrap();
        assert!(status().contains("Vector cache: ready (1 rows)"));
        let builds = s.search.loader.builds();

        // Replacement keeps the same row count and revision. Only its generation changes.
        let next = s.cfg.root.join("next.sqlite");
        std::fs::copy(&s.cfg.search_db, &next).unwrap();
        std::fs::rename(&next, &s.cfg.search_db).unwrap();
        let after = status();
        assert!(after.contains("Vector cache: not loaded"), "{after}");
        assert_eq!(s.search.loader.builds(), builds, "status must not prepare vectors");
        s.search.hybrid("seed", 1).unwrap();
        assert!(status().contains("Vector cache: ready (1 rows)"));
        std::fs::remove_file(&s.cfg.search_db).unwrap();
        assert!(!status().contains("Vector cache: ready"));
    }

    /// F6 (plan Task 7): the pages orient appends are read from the LIVE files,
    /// not from the index generation the hits came from, and the header says
    /// so with the ledger revision they were read at. The Python server emits
    /// the identical header (`tests/test_mcp_tools.py`).
    #[test]
    fn orient_labels_its_top_pages_as_live_files_at_the_ledger_revision() {
        let (_d, s) = orient_store(Some(42));
        let out = s.orient_tool("the seed page", 10, &|_, _| {}).unwrap();
        assert!(out.contains("\n\n## Top pages (live files, ledger rev 42)\n\n[wiki/a.md"), "{out}");
        assert!(!out.contains("\n## Top pages\n"), "the bare header is gone: {out}");
    }

    #[test]
    fn orient_header_says_unknown_when_there_is_no_ledger() {
        let (_d, s) = orient_store(None);
        let out = s.orient_tool("the seed page", 10, &|_, _| {}).unwrap();
        assert!(out.contains("\n\n## Top pages (live files, ledger rev ?)\n\n"), "{out}");
    }
}
