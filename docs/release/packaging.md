# Moving a Zurvan installation

Treat the public checkout and the private store separately. Reinstall dependencies in the target environment. Preserve approved sources, the wiki, registry and claim databases, and required private configuration using a consistent backup taken with writers stopped. Include any separately managed stores. Keep backups private.

The [legacy snapshot](snapshots.md) covers only part of that state. Check recovery in a separate location before switching clients. Verify ledger history, refresh the derived indexes with the intended model and check a known result in the target client. Update absolute paths and any worker registration after a move. Retain the original until recovery is verified.
