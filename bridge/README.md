# Repo-Local Codex Bridge

This bridge is a bounded, repo-local file handoff for moving ChatGPT-generated Codex tasks into this repository and collecting Codex results back out. It is not a global daemon, does not introduce autonomous orchestration, and only acts on files placed under `bridge/`.

## Layout

- `bridge/codex_in/`: drop `codex_task_<nnn>.md` files here.
- `bridge/codex_out/`: watcher writes `codex_result_<nnn>.md` files here.
- `bridge/archive/codex_in/`: post-commit archive destination for processed task files.
- `bridge/archive/codex_out/`: post-commit archive destination for result files.

## Add A Task

Place a markdown task file into `bridge/codex_in/` using the naming pattern `codex_task_<nnn>.md`, for example `codex_task_001.md`.

The watcher scans that directory for matching files, extracts the numeric suffix, and runs the configured Codex command against the task file path.

## Watcher Output

For each task file, the watcher writes `bridge/codex_out/codex_result_<same_suffix>.md`.

Each result file includes:

- task filename
- start timestamp
- end timestamp
- return code
- stdout
- stderr

If a matching result file already exists, the watcher skips that task to avoid reprocessing it.

## Run The Watcher

Manual command on macOS/Linux:

```bash
python3 tools/watch_codex_bridge.py
```

Manual command on Windows if `python3` is unavailable:

```bash
python tools/watch_codex_bridge.py
```

The watcher runs until interrupted and does not archive or delete files while it is processing tasks.

## VS Code Task

This repository includes a VS Code task named `ORA: Watch Codex Bridge`.

Run it from the VS Code task runner to launch:

```bash
python3 tools/watch_codex_bridge.py
```

## Post-Commit Archiving

The local `post-commit` hook runs:

```bash
python3 tools/archive_codex_bridge_files.py
```

That script moves markdown files from:

- `bridge/codex_in/` to `bridge/archive/codex_in/`
- `bridge/codex_out/` to `bridge/archive/codex_out/`

If an archive filename already exists, the script appends a timestamp before the `.md` extension instead of overwriting the existing file.

## Activate Hooks Locally

Git hooks are local and do not activate just because the files are committed. To use the repo-managed hook, point Git at `.githooks` in this clone:

```bash
git config core.hooksPath .githooks
chmod +x .githooks/post-commit
```

After that, each successful local commit will trigger the archive script. The hook prints its own status and does not retroactively fail a completed commit if archiving has a problem.
