#!/usr/bin/env python3
"""Archive repo-local Codex bridge markdown files."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MOVE_PAIRS = (
    (REPO_ROOT / "bridge" / "codex_in", REPO_ROOT / "bridge" / "archive" / "codex_in"),
    (REPO_ROOT / "bridge" / "codex_out", REPO_ROOT / "bridge" / "archive" / "codex_out"),
)


def timestamp_suffix() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def validate_directories() -> None:
    for source_dir, destination_dir in MOVE_PAIRS:
        for path in (source_dir, destination_dir):
            if not path.exists():
                raise RuntimeError(f"Required bridge path is missing: {path}")
            if not path.is_dir():
                raise RuntimeError(f"Required bridge path is not a directory: {path}")
        if REPO_ROOT not in source_dir.resolve().parents or REPO_ROOT not in destination_dir.resolve().parents:
            raise RuntimeError("Archive paths must remain inside the repository root.")


def unique_destination_path(destination_dir: Path, filename: str) -> Path:
    destination_path = destination_dir / filename
    if not destination_path.exists():
        return destination_path

    stem = Path(filename).stem
    suffix = Path(filename).suffix
    candidate = destination_dir / f"{stem}_{timestamp_suffix()}{suffix}"
    counter = 1
    while candidate.exists():
        candidate = destination_dir / f"{stem}_{timestamp_suffix()}_{counter}{suffix}"
        counter += 1
    return candidate


def archive_markdown_files() -> list[tuple[Path, Path]]:
    validate_directories()
    moved_files: list[tuple[Path, Path]] = []

    for source_dir, destination_dir in MOVE_PAIRS:
        for source_path in sorted(source_dir.glob("*.md")):
            if not source_path.is_file():
                raise RuntimeError(f"Unexpected non-file match in source directory: {source_path}")
            destination_path = unique_destination_path(destination_dir, source_path.name)
            shutil.move(str(source_path), str(destination_path))
            moved_files.append((source_path, destination_path))

    return moved_files


def main() -> int:
    moved_files = archive_markdown_files()
    if not moved_files:
        print("No bridge markdown files were moved.")
        return 0

    print("Archived bridge markdown files:")
    for source_path, destination_path in moved_files:
        print(f"- {source_path.relative_to(REPO_ROOT)} -> {destination_path.relative_to(REPO_ROOT)}")
    print(f"Total moved files: {len(moved_files)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
