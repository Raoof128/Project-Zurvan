# Multi-Project Setup

You can register any valid Zurvan project using the CLI.

## Registering a Project

```bash
zurvan project register --name my-project --path /absolute/path/to/project
```

## Listing Projects

```bash
zurvan project list
```

## Switching Projects

Set the current registry selection.

```bash
zurvan project use my-project
```

## Running Commands Against a Project

Use a leading `--project` to select a registered checkout. Confirm store overrides before writing. A `--project` after `decision add` identifies the decision subject instead.

```bash
zurvan --project my-project search "query"
zurvan --project my-project doctor
zurvan --project my-project snapshot create
```
