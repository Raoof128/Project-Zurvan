# Stale Decisions

You can use Zurvan to find old or unresolved decisions across your federation.

```bash
zurvan project decisions-stale --days 90
```

## Rules
Rejected, deprecated and superseded decisions are excluded. Remaining decisions qualify under any of these conditions.
- Its `status` is `pending` or `proposed` and it is older than 30 days.
- It has had no updates for more than the threshold (default 90 days), using the update date or, if absent, the creation date.
- It has missing date information.
