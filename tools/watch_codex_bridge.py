#!/usr/bin/env python3
"""Watch the repo-local Codex bridge input directory and write result files."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CODEX_COMMAND = ["codex", "exec"]
POLL_INTERVAL_SECONDS = 2
TASK_GLOB = "codex_task_*.md"
TASK_PREFIX = "codex_task_"
RESULT_PREFIX = "codex_result_"

REPO_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_IN = REPO_ROOT / "bridge" / "codex_in"
BRIDGE_OUT = REPO_ROOT / "bridge" / "codex_out"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_bridge_paths() -> None:
    for path in (BRIDGE_IN, BRIDGE_OUT):
        if not path.exists():
            raise RuntimeError(f"Required bridge path is missing: {path}")
        if not path.is_dir():
            raise RuntimeError(f"Required bridge path is not a directory: {path}")


def extract_suffix(task_path: Path) -> str | None:
    stem = task_path.stem
    if not stem.startswith(TASK_PREFIX):
        return None
    suffix = stem[len(TASK_PREFIX) :]
    if not suffix.isdigit():
        return None
    return suffix


def result_path_for(task_path: Path) -> Path:
    suffix = extract_suffix(task_path)
    if suffix is None:
        raise RuntimeError(f"Unexpected task filename: {task_path.name}")
    return BRIDGE_OUT / f"{RESULT_PREFIX}{suffix}.md"


def format_result(
    task_filename: str,
    start_timestamp: str,
    end_timestamp: str,
    return_code: int,
    stdout: str,
    stderr: str,
) -> str:
    return "\n".join(
        [
            "# Codex Execution Result",
            "",
            f"- Task filename: `{task_filename}`",
            f"- Start timestamp: `{start_timestamp}`",
            f"- End timestamp: `{end_timestamp}`",
            f"- Return code: `{return_code}`",
            "",
            "## Stdout",
            "",
            "```text",
            stdout.rstrip("\n"),
            "```",
            "",
            "## Stderr",
            "",
            "```text",
            stderr.rstrip("\n"),
            "```",
            "",
        ]
    )


def run_codex(task_path: Path) -> subprocess.CompletedProcess[str]:
    command = [*CODEX_COMMAND, str(task_path)]
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def process_task(task_path: Path) -> None:
    result_path = result_path_for(task_path)
    if result_path.exists():
        print(f"Skipping {task_path.name}: {result_path.name} already exists.")
        return

    start_timestamp = utc_now()
    try:
        completed = run_codex(task_path)
        stdout = completed.stdout
        stderr = completed.stderr
        return_code = completed.returncode
    except FileNotFoundError as exc:
        stdout = ""
        stderr = f"Codex command unavailable: {exc}"
        return_code = 127
    except OSError as exc:
        stdout = ""
        stderr = f"Failed to execute Codex command: {exc}"
        return_code = 126

    end_timestamp = utc_now()
    result_path.write_text(
        format_result(
            task_filename=task_path.name,
            start_timestamp=start_timestamp,
            end_timestamp=end_timestamp,
            return_code=return_code,
            stdout=stdout,
            stderr=stderr,
        ),
        encoding="utf-8",
    )

    if return_code == 0:
        print(f"Processed {task_path.name} -> {result_path.name}")
    else:
        print(
            f"Processed {task_path.name} with errors -> {result_path.name} "
            f"(return code {return_code})",
            file=sys.stderr,
        )


def codex_command_available() -> bool:
    return shutil.which(CODEX_COMMAND[0]) is not None


def watch() -> int:
    validate_bridge_paths()
    if not codex_command_available():
        print(
            f"Warning: command '{CODEX_COMMAND[0]}' is not currently available. "
            "The watcher will record failures until it is installed or on PATH.",
            file=sys.stderr,
        )

    print(f"Watching {BRIDGE_IN} for {TASK_GLOB} files. Press Ctrl+C to stop.")
    while True:
        for task_path in sorted(BRIDGE_IN.glob(TASK_GLOB)):
            if not task_path.is_file():
                continue
            try:
                process_task(task_path)
            except Exception as exc:  # pragma: no cover - defensive fail-closed guard
                print(f"Unexpected error while processing {task_path.name}: {exc}", file=sys.stderr)
        time.sleep(POLL_INTERVAL_SECONDS)


def main() -> int:
    try:
        return watch()
    except KeyboardInterrupt:
        print("\nWatcher stopped by user.")
        return 0
    except Exception as exc:
        print(f"Watcher failed closed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
