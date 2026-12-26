# Inspecting a legacy archive

Use a disposable copy of the selected store. `ZURVAN_ROOT` takes precedence over the checkout root. The restore command overlays documents and cannot recover missing registry or claim history. For full recovery use a [consistent backup](packaging.md).

1. Confirm the archive and its manifest come from a trusted source. Review the member names before restoring. Keep the original installation untouched.
2. Put private copies in the disposable store's `dist/snapshots/`. Check the store with `scripts/zurvan knowledge status` and list its archives with `scripts/zurvan snapshot list`.
3. Only in that disposable store, once an overwrite is intended, run `scripts/zurvan snapshot restore ARCHIVE_NAME.tar.gz --force`. Without the flag the operation refuses to proceed.
4. Check `scripts/zurvan knowledge status` and `scripts/zurvan refresh status` before using restored documents. If a watcher exists, let it finish. Otherwise use `scripts/zurvan refresh once` with the intended embedding provider. Check the graph, search and ledger revisions.

Archives named `zurvan_snapshot_TIMESTAMP.tar.gz` require the matching `manifest_TIMESTAMP.json`. Restore verifies its file list and each member digest before changing documents. This detects mismatched files. It cannot authenticate the archive if someone replaced both files. Legacy archives with other names still require manual verification.

The command rejects links, raw files and unexpected top-level components. It preserves existing SQLite databases, active claim projections and frozen provenance pilots. It stages the remaining documents privately and skips byte-identical files. Wiki changes pass through the ledger. The pre-restore backup in `dist/backups/` covers existing wiki, docs, eval, data, README, AGENTS and CHANGELOG. A failure during the final file replacements can leave partial changes. Inspect the ledger and use the backup for recovery.
