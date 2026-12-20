# Building Evidence Packs

Building an evidence pack aggregates cross-project context using hybrid search, graph traversal, and policy radars.

## Basic Command

```bash
zurvan evidence build --topic "MCP security"
```

## Advanced Command

Combine multiple context streams into one robust pack:

```bash
zurvan evidence build \
  --topic "public repo safety" \
  --hybrid \
  --graph \
  --include-decisions \
  --include-policy-radar
```

## Exporting

Replace `PACK_ID` with the ID from the build. Inspect the pack before export.

```bash
zurvan evidence export PACK_ID --format markdown
```
