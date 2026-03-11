#!/usr/bin/env python3
"""Rebuild unified metadata with strict puzzle+solution normalization."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

SOLUTION_MARKER_RE = re.compile(
    r"(solved|solution|soution|answer|answers|(?:^|[-_/])sol(?:[-_.]|$))",
    re.IGNORECASE,
)


def load_rows(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def first_nonempty(rec: dict[str, Any], keys: list[str]) -> str | None:
    for key in keys:
        value = rec.get(key)
        if isinstance(value, str):
            v = value.strip()
            if v:
                return v
    return None


def pick_solution_from_candidates(
    rec: dict[str, Any],
    puzzle_url: str | None,
    puzzle_local: str | None,
) -> tuple[str | None, str | None]:
    solution_url = None
    solution_local = None

    cand_urls = rec.get("candidate_image_urls")
    if isinstance(cand_urls, list):
        for raw in cand_urls:
            if not isinstance(raw, str):
                continue
            cand = raw.strip()
            if not cand:
                continue
            if puzzle_url and cand == puzzle_url:
                continue
            if SOLUTION_MARKER_RE.search(cand):
                solution_url = cand
                break

    cand_locals = rec.get("candidate_image_local_paths")
    if isinstance(cand_locals, list):
        for raw in cand_locals:
            if not isinstance(raw, str):
                continue
            cand = raw.strip()
            if not cand:
                continue
            if puzzle_local and cand == puzzle_local:
                continue
            if SOLUTION_MARKER_RE.search(cand):
                solution_local = cand
                break
        # Fallback for folder-only recoveries where files are named image_1/2.
        if solution_local is None and len(cand_locals) >= 2:
            second = cand_locals[1]
            if isinstance(second, str) and second.strip() and second != (puzzle_local or ""):
                solution_local = second.strip()

    return solution_url, solution_local


def normalize_record(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)

    puzzle_url = first_nonempty(out, ["puzzle_image_url", "left_image_url", "right_image_url"])
    solution_url = first_nonempty(
        out,
        ["solution_image_url", "answer_overlay_left_url", "answer_overlay_right_url"],
    )
    puzzle_local = first_nonempty(
        out,
        ["puzzle_image_local_path", "left_image_local_path", "right_image_local_path"],
    )
    solution_local = first_nonempty(
        out,
        [
            "solution_image_local_path",
            "answer_overlay_left_local_path",
            "answer_overlay_right_local_path",
        ],
    )

    if solution_url is None or solution_local is None:
        cand_solution_url, cand_solution_local = pick_solution_from_candidates(out, puzzle_url, puzzle_local)
        if solution_url is None and cand_solution_url is not None:
            solution_url = cand_solution_url
        if solution_local is None and cand_solution_local is not None:
            solution_local = cand_solution_local

    if puzzle_url and solution_url and puzzle_url == solution_url:
        solution_url = None
    if puzzle_local and solution_local and puzzle_local == solution_local:
        solution_local = None

    if puzzle_url:
        out["puzzle_image_url"] = puzzle_url
    if solution_url:
        out["solution_image_url"] = solution_url
    if puzzle_local:
        out["puzzle_image_local_path"] = puzzle_local
    if solution_local:
        out["solution_image_local_path"] = solution_local

    return out


def has_puzzle(rec: dict[str, Any]) -> bool:
    return bool(
        first_nonempty(rec, ["puzzle_image_url", "puzzle_image_local_path", "left_image_url", "left_image_local_path"])
    )


def has_solution(rec: dict[str, Any]) -> bool:
    return bool(
        first_nonempty(
            rec,
            [
                "solution_image_url",
                "solution_image_local_path",
                "answer_overlay_left_url",
                "answer_overlay_left_local_path",
            ],
        )
    )


def reddit_canonical_key(rec: dict[str, Any]) -> tuple[str, str] | None:
    source = str(rec.get("source", ""))
    rec_id = str(rec.get("id", ""))
    if source.startswith("reddit_pullpush_recovered") and rec_id:
        return ("reddit_post", rec_id)
    return None


def pair_fingerprint(rec: dict[str, Any]) -> tuple[str, str]:
    puzzle = first_nonempty(rec, ["puzzle_image_local_path", "puzzle_image_url"]) or ""
    solution = first_nonempty(rec, ["solution_image_local_path", "solution_image_url"]) or ""
    return puzzle, solution


def find_metadata_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(root.glob("*/metadata.json")):
        name = path.parent.name
        if name in {"merged_all"}:
            continue
        files.append(path)
    return files


def write_json_and_jsonl(rows: list[dict[str, Any]], json_path: Path, jsonl_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    with jsonl_path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def rebuild(root: Path) -> None:
    metadata_files = find_metadata_files(root)
    merged: list[dict[str, Any]] = []

    seen_primary: set[tuple[str, str, str]] = set()
    seen_reddit: set[tuple[str, str]] = set()
    seen_pairs: set[tuple[str, str]] = set()

    for meta in metadata_files:
        for raw in load_rows(meta):
            rec = normalize_record(raw)
            if not (has_puzzle(rec) and has_solution(rec)):
                continue

            reddit_key = reddit_canonical_key(rec)
            if reddit_key is not None:
                if reddit_key in seen_reddit:
                    continue
                seen_reddit.add(reddit_key)

            primary = (
                str(rec.get("source", "")),
                str(rec.get("source_page_url", "")),
                str(rec.get("id", "")),
            )
            if primary in seen_primary:
                continue
            seen_primary.add(primary)

            fp = pair_fingerprint(rec)
            if fp in seen_pairs:
                continue
            seen_pairs.add(fp)

            merged.append(rec)

    merged.sort(key=lambda r: (str(r.get("source", "")), str(r.get("id", ""))))

    write_json_and_jsonl(merged, root / "metadata.json", root / "metadata.jsonl")
    write_json_and_jsonl(
        merged,
        root / "metadata_with_local_paths.json",
        root / "metadata_with_local_paths.jsonl",
    )
    write_json_and_jsonl(merged, root / "merged_all" / "metadata.json", root / "merged_all" / "metadata.jsonl")

    source_counts = Counter(str(r.get("source", "")) for r in merged)
    print(f"metadata_files: {len(metadata_files)}")
    print(f"strict_total:   {len(merged)}")
    print("source_counts:")
    for src, count in source_counts.most_common():
        print(f"  {src}: {count}")


def main() -> int:
    p = argparse.ArgumentParser(description="Rebuild strict unified puzzle+solution metadata")
    p.add_argument("--root-dir", type=Path, default=Path("output_unified_5k"))
    args = p.parse_args()
    rebuild(args.root_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
