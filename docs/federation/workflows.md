# Working across projects

Confirm the approved project names with `zurvan project list`. Replace the sample names and limit the request to the projects needed for the task.

```bash
zurvan project context-all --topic "authentication flow" --hybrid --graph --projects example-a example-b
```

Read the result privately. Check each source's project, revision and permissions before reusing it. Keep combined output out of shared directories, public logs and external services unless explicitly authorized.

## Missing results

Run `zurvan project federation doctor` to check the registered projects. For a target with a working Zurvan CLI, verify its checkout and any inherited root or index overrides. Use explicit dispatch for each step.

```bash
zurvan --project example-a knowledge status
zurvan --project example-a refresh status
```

If a worker is building, wait for publication. Otherwise, for a healthy initialized store that you are authorized to update, run `zurvan --project example-a refresh once`. Check both revisions again and repeat the scoped query. The registry selection alone does not redirect every CLI command.
