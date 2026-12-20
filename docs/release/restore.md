# Inspecting a legacy archive

Restore writes into the checkout containing `scripts/restore_snapshot.py`. It overlays files and can leave partial changes on error. It cannot recreate missing registry or claim history. For full recovery use a [consistent backup](packaging.md).

1. Use a separate disposable checkout. Inspect the trusted archive and verify its contents against the matching manifest. Reject unexpected entries, links and raw files. Keep the original installation untouched.
2. Place a private copy under the disposable checkout's `dist/snapshots/`. Verify the selected executable and archive name with `scripts/zurvan snapshot list`.
3. Only in that checkout, after confirming overwrite is intended, run `scripts/zurvan snapshot restore ARCHIVE_NAME.tar.gz --force`. Without the flag the operation refuses to proceed.
4. Review the restored files before use. The pre-restore archive in `dist/backups/` covers existing wiki, docs, eval, data, AGENTS and CHANGELOG. It omits README and cannot automatically undo a partial extraction. Do not point a production client at the result.
