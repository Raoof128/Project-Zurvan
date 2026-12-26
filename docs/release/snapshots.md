# Partial archives

```bash
zurvan snapshot create
zurvan snapshot list
```

The command uses the selected store (`ZURVAN_ROOT` or the checkout root). It writes `zurvan_snapshot_TIMESTAMP.tar.gz` and `manifest_TIMESTAMP.json` under `dist/snapshots/`. It includes existing wiki, docs, eval, README, AGENTS, CHANGELOG, search and graph databases. The archiver hashes the same bytes it compresses and refuses symbolic links. Concurrent edits to separate files can still produce a mixed archive.

**The archive omits the registry and claim ledgers.** The [restore command](restore.md) preserves current indexes and ledger-derived claim pages. Follow the [migration guidance](packaging.md) for recovery. Measurement snapshots have a different purpose and lifecycle.

Raw inputs are excluded by default. The optional `--include-raw` adds sensitive originals that restore refuses to extract. Even a default archive can contain source text, excerpts, indexes and private project names. Keep both files private.
