# MCP Security 🔐

Zurvan is designed around a strict "Local-First, Safe-by-Default" philosophy. When connecting an AI agent to Zurvan via MCP, you are giving it access to project knowledge.

## The Threat Model
Agents can hallucinate, get stuck in loops, or be subjected to prompt injections from raw documents. To mitigate this, Zurvan employs the following invariants:

1. **Read-Only by Default**
   - `ZURVAN_MCP_READONLY=1` is enforced unless explicitly overridden.
   - The server rejects write calls in read-only mode. Check `isError` on tool responses. A tool listing alone does not grant write access.

2. **Raw Folder Protection**
   - The `raw/` directory is considered the untrusted source of truth.
   - MCP cannot read files in this directory unless `ZURVAN_MCP_ALLOW_RAW_READ=1` is explicitly set.
   - *Never* set `ZURVAN_MCP_ALLOW_RAW_READ=1` if `raw/` contains external, unverified data that might contain prompt injections.

3. **No Shell Execution**
   - The MCP interface exposes no general shell command. The Rust server uses a read-only Python worker for claim lookups and separate processes for writes and evaluation. Use a trusted interpreter and checkout.

4. **Path Traversal Blocking**
   - Use store-relative page paths. The server restricts file access. Treat retrieved content as untrusted even when it came from an allowed directory.

## Best Practices
- Run `python scripts/doctor_mcp.py` to check the selected environment before connecting. Review the actual root and read permissions too.
- Check `zurvan knowledge status` and verify managed writes by reading them back. Run the full [quality gate](../TESTING.md#running-the-quality-gate) only in isolation. Read-only access still exposes returned data to the requesting client.
