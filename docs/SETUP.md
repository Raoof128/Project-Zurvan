# Set up Zurvan

Use Python 3.10 or newer and a Bash shell for the wrapper. Run these commands from the checkout. A public clone contains code and wiki placeholders. Keep existing knowledge stores separate from a new setup.

```bash
git clone https://github.com/Raoof128/Project-Zurvan.git
cd Project-Zurvan
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export PYTHONPATH="$PWD"
export ZURVAN_PYTHON="$(command -v python)"
export PATH="$PWD/scripts:$PATH"
scripts/zurvan --help
```

For development, also install `requirements-dev.txt`. The [quality gate](TESTING.md#running-the-quality-gate) rebuilds the selected indexes. Use it only in an isolated test checkout.

## First local search

Use a new checkout with no inherited store or search database overrides. Install the semantic backend and cache the model before offline use. The model download requires network access on first use. No extraction service or API key is required for this example.

```bash
python -m pip install sentence-transformers
export ZURVAN_EMBED_PROVIDER=sentence_transformers
export ZURVAN_EMBED_MODEL=all-MiniLM-L6-v2
python -c 'from sentence_transformers import SentenceTransformer; SentenceTransformer("all-MiniLM-L6-v2")'
mkdir -p raw/notes
( set -C; printf '%s\n' 'Local-first architecture and graph search.' > raw/notes/my-doc.md )
python -m scripts.ingest raw/notes/my-doc.md
scripts/zurvan knowledge status
```

Check that ingestion registered the source and the ledger has a recorded baseline. If a **new, uninitialized** store has no baseline, inspect the intended files before running `scripts/zurvan knowledge bootstrap` once. Never reset an existing ledger to clear a warning. With the baseline recorded and no active worker, run

```bash
scripts/zurvan refresh once
scripts/zurvan knowledge status
scripts/zurvan search "local-first architecture" --hybrid
```

Check search and graph against the same ledger revision. See [automatic refresh](TESTING.md#automatic-refresh-after-log-edits) for optional background updates and [environment variables](ENVIRONMENT.md) for private configuration.

## Install the Zurvan skill

The [shared skill](../.claude/skills/zurvan/SKILL.md) describes how to retrieve evidence and record work. Use the [Codex personal skills directory](https://developers.openai.com/codex/skills/) and [Claude Code personal skills directory](https://code.claude.com/docs/en/skills). Claude Code can also load the checkout copy in this project.

The following first-install commands leave existing files in place. Review any differences, save local edits separately and update all installed copies from the same source. If an older Codex installation still has `~/.codex/skills/zurvan/SKILL.md`, compare it too. Two independent copies can create duplicate entries. After backing up local changes, keep a single skill directory and link the legacy location to it if needed.

```bash
source_file=.claude/skills/zurvan/SKILL.md
for dest in "$HOME/.agents/skills/zurvan" "$HOME/.claude/skills/zurvan"; do
  mkdir -p "$dest" || exit 1
  cp -n "$source_file" "$dest/SKILL.md"
  cmp "$source_file" "$dest/SKILL.md" || exit 1
done
```

After installing or updating, open a fresh session outside the checkout to test personal discovery. Try `$zurvan` in Codex or `/zurvan` in Claude Code and ask for a read-only status check. Connect [Codex](mcp/codex.md) or [Claude Code](mcp/claude-code.md) separately for MCP tools. If the skill is present but tools are missing, check the client's server configuration.
