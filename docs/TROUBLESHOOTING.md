# Troubleshooting

## Missing Python modules

Activate the environment from [Setup](SETUP.md). Run the wrapper from the checkout and set `ZURVAN_PYTHON` to the interpreter with the dependencies. For module commands use `export PYTHONPATH="$PWD"` at the repository root.

## Stale results or missing pages

```bash
scripts/zurvan knowledge status
scripts/zurvan refresh status
scripts/zurvan index health --deep
```

Confirm the store, search database and ledger baseline. Check both index revisions. A watcher can publish one before the other, or queue a second revision while busy. Wait for an active worker. If the ledger is healthy and no publisher is running, use `scripts/zurvan refresh once` and check again. Verify the page directly and via a known search.

For suspect state or unexpected drift, inspect `scripts/zurvan knowledge doctor` before attempting repairs. Preserve the registry, claim ledger and source files. Avoid reinitializing an existing store.

## Poor semantic results

Check the provider and model recorded on the index. Install the matching dependencies and cache the weights for the client and builder. The canonical space uses `sentence_transformers` and `all-MiniLM-L6-v2` with 384 dimensions. Mock embeddings are for disposable fixtures. Changing a shell variable cannot repair an index built with the wrong provider.

## Write access denied

A [read-only MCP server](mcp/security.md) rejects writes by design. Verify authorization and the selected client configuration. Leave raw access disabled.

## Retrieval evaluation fails

Check instrument availability and the corpus revision. The old search gold file is retired and absent from public clones. Keep frozen records intact. Report missing inputs separately from failed assertions. See [testing](TESTING.md) and the [evaluation registry](../eval/datasets.json).
