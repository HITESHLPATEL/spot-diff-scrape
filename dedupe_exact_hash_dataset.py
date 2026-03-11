#!/usr/bin/env python3
"""Deduplicate dataset records by exact image content hashes.

By default this dedupes by puzzle image hash so only one record is kept per
unique puzzle image. Optionally dedupe by (puzzle, solution) hash pair.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_rows(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise SystemExit(f"metadata must be a JSON array: {path}")
    return [row for row in data if isinstance(row, dict)]


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def unique_parent_dirs(paths: list[Path]) -> set[Path]:
    out: set[Path] = set()
    for p in paths:
        out.add(p.parent.resolve())
    return out


def find_record_dirs(files_root: Path) -> set[Path]:
    dirs: set[Path] = set()
    for p in files_root.rglob("puzzle.*"):
        if p.is_file():
            dirs.add(p.parent.resolve())
    for p in files_root.rglob("solution.*"):
        if p.is_file():
            dirs.add(p.parent.resolve())
    return dirs


def prune_unreferenced_record_dirs(files_root: Path, keep_dirs: set[Path]) -> tuple[int, int]:
    all_dirs = find_record_dirs(files_root)
    remove_dirs = sorted((d for d in all_dirs if d not in keep_dirs), key=lambda p: len(str(p)), reverse=True)

    removed_files = 0
    removed_dirs = 0
    for d in remove_dirs:
        if not d.exists():
            continue
        for fp in d.rglob("*"):
            if fp.is_file():
                removed_files += 1
        shutil.rmtree(d, ignore_errors=True)
        removed_dirs += 1

    for source_dir in files_root.iterdir():
        if source_dir.is_dir() and not any(source_dir.iterdir()):
            source_dir.rmdir()
            removed_dirs += 1

    return removed_dirs, removed_files


def dedupe(
    root_dir: Path,
    mode: str,
    activate: bool,
    prune_files: bool,
) -> dict[str, Any]:
    metadata_path = root_dir / "metadata.json"
    rows = load_rows(metadata_path)
    files_root = root_dir / "files"

    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    keep_paths: list[Path] = []

    seen: set[tuple[str, ...]] = set()
    skipped_invalid = 0

    for row in rows:
        puzzle_raw = row.get("puzzle_image_local_path")
        solution_raw = row.get("solution_image_local_path")
        if not isinstance(puzzle_raw, str) or not isinstance(solution_raw, str):
            skipped_invalid += 1
            removed.append(
                {
                    "source": row.get("source"),
                    "id": row.get("id"),
                    "reason": "missing_local_path_field",
                }
            )
            continue
        puzzle = Path(puzzle_raw).resolve()
        solution = Path(solution_raw).resolve()
        if not puzzle.is_file() or not solution.is_file():
            skipped_invalid += 1
            removed.append(
                {
                    "source": row.get("source"),
                    "id": row.get("id"),
                    "reason": "missing_local_file",
                }
            )
            continue

        puzzle_hash = sha256_file(puzzle)
        solution_hash = sha256_file(solution)
        if mode == "pair":
            key = (puzzle_hash, solution_hash)
        else:
            key = (puzzle_hash,)

        if key in seen:
            removed.append(
                {
                    "source": row.get("source"),
                    "id": row.get("id"),
                    "reason": "duplicate_exact_hash",
                    "puzzle_hash": puzzle_hash,
                    "solution_hash": solution_hash,
                }
            )
            continue

        seen.add(key)
        kept.append(row)
        keep_paths.append(puzzle)
        keep_paths.append(solution)

    out_kept_json = root_dir / "metadata_deduped_exact.json"
    out_kept_jsonl = root_dir / "metadata_deduped_exact.jsonl"
    out_removed_json = root_dir / "metadata_deduped_removed.json"
    out_summary_json = root_dir / "metadata_deduped_summary.json"

    write_json(out_kept_json, kept)
    write_jsonl(out_kept_jsonl, kept)
    write_json(out_removed_json, removed)

    removed_dirs = 0
    removed_files = 0
    if prune_files:
        keep_dirs = unique_parent_dirs(keep_paths)
        removed_dirs, removed_files = prune_unreferenced_record_dirs(files_root, keep_dirs)

    if activate:
        write_json(root_dir / "metadata.json", kept)
        write_jsonl(root_dir / "metadata.jsonl", kept)

    summary: dict[str, Any] = {
        "root": str(root_dir.resolve()),
        "mode": mode,
        "input_records": len(rows),
        "kept_records": len(kept),
        "removed_records": len(removed),
        "invalid_removed_records": skipped_invalid,
        "activate": activate,
        "prune_files": prune_files,
        "pruned_record_dirs": removed_dirs,
        "pruned_files": removed_files,
        "outputs": {
            "kept_json": str(out_kept_json.resolve()),
            "kept_jsonl": str(out_kept_jsonl.resolve()),
            "removed_json": str(out_removed_json.resolve()),
            "summary_json": str(out_summary_json.resolve()),
        },
    }
    write_json(out_summary_json, summary)
    return summary


def main() -> int:
    p = argparse.ArgumentParser(description="Deduplicate exact repeated dataset images")
    p.add_argument("--root-dir", type=Path, default=Path("output_unified_5k"))
    p.add_argument(
        "--mode",
        choices=("puzzle", "pair"),
        default="puzzle",
        help="puzzle: dedupe by puzzle hash only, pair: dedupe by puzzle+solution hash",
    )
    p.add_argument("--activate", action="store_true", help="Overwrite metadata.json/jsonl with deduped output")
    p.add_argument("--prune-files", action="store_true", help="Delete unreferenced record folders")
    args = p.parse_args()

    summary = dedupe(
        root_dir=args.root_dir.resolve(),
        mode=args.mode,
        activate=bool(args.activate),
        prune_files=bool(args.prune_files),
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
