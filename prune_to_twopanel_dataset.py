#!/usr/bin/env python3
"""Keep only strict two-panel spot-the-difference pairs and optionally prune files."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image


def corrcoef(a: np.ndarray, b: np.ndarray) -> float:
    va = a.astype(np.float32).ravel()
    vb = b.astype(np.float32).ravel()
    n = min(len(va), len(vb))
    if n == 0:
        return 0.0
    va = va[:n]
    vb = vb[:n]
    va = va - float(va.mean())
    vb = vb - float(vb.mean())
    denom = float(np.sqrt((va * va).sum() * (vb * vb).sum()))
    if denom <= 0:
        return 0.0
    return float((va * vb).sum() / denom)


def image_gray(path: Path, width: int, height: int) -> np.ndarray:
    with Image.open(path) as im:
        return np.array(im.convert("L").resize((width, height)))


def aspect_ratio(path: Path) -> float:
    with Image.open(path) as im:
        return float(im.width) / float(max(1, im.height))


def puzzle_half_corr(path: Path) -> float:
    img = image_gray(path, width=600, height=338)
    h, w = img.shape
    half = w // 2
    left = img[:, :half]
    right = img[:, w - half :]
    m = min(left.shape[1], right.shape[1])
    if m <= 0:
        return 0.0
    return corrcoef(left[:, :m], right[:, :m])


def puzzle_solution_corr(puzzle: Path, solution: Path) -> float:
    a = image_gray(puzzle, width=320, height=180)
    b = image_gray(solution, width=320, height=180)
    return corrcoef(a, b)


def load_rows(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected JSON list in {path}")
    return [r for r in data if isinstance(r, dict)]


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def unique_parent_dirs(paths: list[Path]) -> set[Path]:
    out: set[Path] = set()
    for p in paths:
        out.add(p.parent.resolve())
    return out


def find_record_dirs(files_root: Path) -> set[Path]:
    record_dirs: set[Path] = set()
    for p in files_root.rglob("puzzle.*"):
        if p.is_file():
            record_dirs.add(p.parent.resolve())
    for p in files_root.rglob("solution.*"):
        if p.is_file():
            record_dirs.add(p.parent.resolve())
    return record_dirs


def prune_unreferenced_record_dirs(files_root: Path, keep_dirs: set[Path]) -> tuple[int, int]:
    all_dirs = find_record_dirs(files_root)
    remove_dirs = sorted([d for d in all_dirs if d not in keep_dirs], key=lambda p: len(str(p)), reverse=True)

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

    # Remove now-empty source folders.
    for source_dir in files_root.iterdir():
        if source_dir.is_dir() and not any(source_dir.iterdir()):
            source_dir.rmdir()
            removed_dirs += 1

    return removed_dirs, removed_files


def main() -> int:
    p = argparse.ArgumentParser(description="Prune dataset to strict two-panel puzzle+solution records")
    p.add_argument("--root-dir", type=Path, default=Path("output_unified_5k"))
    p.add_argument("--metadata-file", type=Path, default=None, help="Defaults to <root-dir>/metadata.json")
    p.add_argument("--min-aspect-ratio", type=float, default=1.50)
    p.add_argument("--min-puzzle-half-corr", type=float, default=0.00)
    p.add_argument("--min-puzzle-solution-corr", type=float, default=0.90)
    p.add_argument("--printitfree-min-aspect-ratio", type=float, default=0.70)
    p.add_argument("--printitfree-min-puzzle-half-corr", type=float, default=-1.00)
    p.add_argument("--printitfree-min-puzzle-solution-corr", type=float, default=0.50)
    p.add_argument("--activate", action="store_true", help="Overwrite metadata.json/jsonl with filtered output")
    p.add_argument("--prune-files", action="store_true", help="Delete record folders not referenced by kept metadata")
    args = p.parse_args()

    root = args.root_dir.resolve()
    files_root = root / "files"
    metadata_path = args.metadata_file.resolve() if args.metadata_file else (root / "metadata.json")
    rows = load_rows(metadata_path)

    kept: list[dict] = []
    removed: list[dict] = []
    keep_paths: list[Path] = []

    for rec in rows:
        rec_id = str(rec.get("id", ""))
        source = str(rec.get("source", "")).strip().lower()
        puzzle_raw = rec.get("puzzle_image_local_path")
        solution_raw = rec.get("solution_image_local_path")
        puzzle = Path(str(puzzle_raw)).resolve() if isinstance(puzzle_raw, str) and puzzle_raw.strip() else None
        solution = Path(str(solution_raw)).resolve() if isinstance(solution_raw, str) and solution_raw.strip() else None
        reasons: list[str] = []
        metrics: dict[str, float] = {}

        min_aspect_ratio = float(args.min_aspect_ratio)
        min_half_corr = float(args.min_puzzle_half_corr)
        min_ps_corr = float(args.min_puzzle_solution_corr)
        if source == "printitfree":
            min_aspect_ratio = float(args.printitfree_min_aspect_ratio)
            min_half_corr = float(args.printitfree_min_puzzle_half_corr)
            min_ps_corr = float(args.printitfree_min_puzzle_solution_corr)

        if puzzle is None or (not puzzle.exists()) or (not puzzle.is_file()):
            reasons.append("missing_puzzle")
        if solution is None or (not solution.exists()) or (not solution.is_file()):
            reasons.append("missing_solution")

        if not reasons:
            try:
                p_ratio = aspect_ratio(puzzle)
                s_ratio = aspect_ratio(solution)
                half_corr = puzzle_half_corr(puzzle)
                ps_corr = puzzle_solution_corr(puzzle, solution)
                metrics = {
                    "puzzle_ratio": p_ratio,
                    "solution_ratio": s_ratio,
                    "puzzle_half_corr": half_corr,
                    "puzzle_solution_corr": ps_corr,
                    "applied_min_aspect_ratio": min_aspect_ratio,
                    "applied_min_puzzle_half_corr": min_half_corr,
                    "applied_min_puzzle_solution_corr": min_ps_corr,
                }

                if p_ratio < min_aspect_ratio:
                    reasons.append("puzzle_not_wide_enough")
                if s_ratio < min_aspect_ratio:
                    reasons.append("solution_not_wide_enough")
                if half_corr < min_half_corr:
                    reasons.append("puzzle_halves_not_similar_enough")
                if ps_corr < min_ps_corr:
                    reasons.append("puzzle_solution_not_matching_enough")
            except Exception as exc:  # pragma: no cover
                reasons.append(f"image_metric_error:{type(exc).__name__}")

        if reasons:
            removed.append(
                {
                    "id": rec_id,
                    "source": rec.get("source"),
                    "source_page_url": rec.get("source_page_url"),
                    "puzzle_image_local_path": str(puzzle) if puzzle is not None else "",
                    "solution_image_local_path": str(solution) if solution is not None else "",
                    "reasons": reasons,
                    "metrics": metrics,
                }
            )
        else:
            kept.append(rec)
            keep_paths.append(puzzle)
            keep_paths.append(solution)

    out_json = root / "metadata_twopanel_clean.json"
    out_jsonl = root / "metadata_twopanel_clean.jsonl"
    removed_json = root / "metadata_twopanel_removed_records.json"
    summary_json = root / "metadata_twopanel_summary.json"

    write_json(out_json, kept)
    write_jsonl(out_jsonl, kept)
    write_json(removed_json, removed)

    removed_dirs = 0
    removed_files = 0
    if args.prune_files:
        keep_dirs = unique_parent_dirs(keep_paths)
        removed_dirs, removed_files = prune_unreferenced_record_dirs(files_root=files_root, keep_dirs=keep_dirs)

    if args.activate:
        write_json(root / "metadata.json", kept)
        write_jsonl(root / "metadata.jsonl", kept)

    summary = {
        "root": str(root),
        "input_records": len(rows),
        "kept_records": len(kept),
        "removed_records": len(removed),
        "thresholds": {
            "min_aspect_ratio": float(args.min_aspect_ratio),
            "min_puzzle_half_corr": float(args.min_puzzle_half_corr),
            "min_puzzle_solution_corr": float(args.min_puzzle_solution_corr),
            "printitfree_min_aspect_ratio": float(args.printitfree_min_aspect_ratio),
            "printitfree_min_puzzle_half_corr": float(args.printitfree_min_puzzle_half_corr),
            "printitfree_min_puzzle_solution_corr": float(args.printitfree_min_puzzle_solution_corr),
        },
        "outputs": {
            "metadata_twopanel_clean_json": str(out_json),
            "metadata_twopanel_clean_jsonl": str(out_jsonl),
            "removed_records_json": str(removed_json),
        },
        "activate": bool(args.activate),
        "prune_files": bool(args.prune_files),
        "pruned_record_dirs": removed_dirs,
        "pruned_files": removed_files,
    }
    write_json(summary_json, summary)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
