# Cross-Project Search

Cross-project search allows you to query multiple Zurvan projects simultaneously. 

## Usage

```bash
# Search all projects for a keyword
zurvan project search-all "security"

# Search all projects using hybrid search (semantic + keyword)
zurvan project search-all "agent memory" --hybrid

# Search specific projects only
zurvan project search-all "roadmap" --projects work-project side-hustle
```

## Results and coverage

The output includes ranked results, warnings and a list of selected projects. Check warnings for skips and search failures. A listed project may have produced no usable results. Keep excerpts and index paths private.

`--strict` rejects invalid registered workspaces during discovery. A missing hybrid search index or a per-project search error can still produce a warning and partial results. Verify each expected project separately when coverage matters. See [recovery steps](workflows.md).
