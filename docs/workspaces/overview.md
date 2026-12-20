# Workspace Overview

Zurvan supports managing multiple projects (vaults) from a single installation. 
A single launcher can dispatch commands to registered Zurvan checkouts. Each target needs a working installation and its own data.

## Key Concepts

- **Project (Vault)**: A directory containing a Zurvan knowledge base (needs `AGENTS.md`, `README.md`, `wiki/`, `docs/`, `scripts/`).
- **Registry**: The central list of projects managed by your Zurvan installation. Stored in `~/.zurvan/projects.json`.
- **Current Project**: The registry selection used by workspace-aware operations. Use a leading `--project NAME` to explicitly dispatch a command in that registered checkout. Verify any inherited store overrides.

## Privacy & Safety

To protect your private knowledge base structure and absolute paths, the registry is intentionally kept out of the main repository. 
When committing to public repositories, ensure you do not track your real `~/.zurvan/projects.json` or any local databases.
