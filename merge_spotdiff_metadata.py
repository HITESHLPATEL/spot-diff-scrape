#!/usr/bin/env python3
"""Merge chunked metadata JSON files into one deduplicated dataset."""

from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path


def merge(input_glob: str, output_dir: Path) -> int:
    files = sorted(glob.glob(input_glob))
    merged: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()

    for fp in files:
        try:
            rows = json.loads(Path(fp).read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = (
                str(row.get("source", "")),
                str(row.get("source_page_url", "")),
                str(row.get("id", "")),
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(row)

    output_dir.mkdir(parents=True, exist_ok=True)
    out_json = output_dir / "metadata.json"
    out_jsonl = output_dir / "metadata.jsonl"
    out_json.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as f:
        for row in merged:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"input_files: {len(files)}")
    print(f"records:     {len(merged)}")
    print(f"metadata:    {out_json.resolve()}")
    print(f"metadatal:   {out_jsonl.resolve()}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Merge chunk metadata files")
    p.add_argument("--input-glob", required=True, help="Glob like '/path/chunks/*/metadata.json'")
    p.add_argument("--output-dir", type=Path, required=True, help="Output directory")
    args = p.parse_args()
    return merge(args.input_glob, args.output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
