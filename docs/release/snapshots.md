# Partial archives

```bash
zurvan snapshot create
zurvan snapshot list
```

The legacy script uses its checkout root and writes a timestamped archive and a separate `manifest_TIMESTAMP.json` to `dist/snapshots/`. It includes existing `wiki/`, `docs/`, `eval/`, README, AGENTS, CHANGELOG, search and graph databases. It walks these files in sequence, so concurrent edits can produce a mixed archive.

**The archive omits the registry and claim ledgers.** Follow the [migration guidance](packaging.md) for recovery. Measurement snapshots have a different purpose and lifecycle.

Raw inputs are excluded by default. The optional `--include-raw` adds sensitive originals that the [restore command](restore.md) refuses to extract. Even a default archive can contain source text, excerpts, indexes and private project names. Keep the archive and manifest private.
