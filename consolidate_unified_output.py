#!/usr/bin/env python3
"""Consolidate output_unified_5k into a single files/ tree + metadata.json."""

from __future__ import annotations

import argparse
import json
import shutil
import ssl
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}

PUZZLE_LOCAL_KEYS = [
    "puzzle_image_local_path",
    "left_image_local_path",
    "right_image_local_path",
]
SOLUTION_LOCAL_KEYS = [
    "solution_image_local_path",
    "answer_overlay_left_local_path",
    "answer_overlay_right_local_path",
]
PUZZLE_URL_KEYS = [
    "puzzle_image_url",
    "left_image_url",
    "right_image_url",
]
SOLUTION_URL_KEYS = [
    "solution_image_url",
    "answer_overlay_left_url",
    "answer_overlay_right_url",
]


def safe_component(text: str) -> str:
    out = []
    for ch in text:
        if ch.isalnum() or ch in ("-", "_", "."):
            out.append(ch)
        else:
            out.append("-")
    return "".join(out).strip("-") or "item"


def first_nonempty_str(rec: dict[str, Any], keys: list[str]) -> str | None:
    for key in keys:
        val = rec.get(key)
        if isinstance(val, str):
            val = val.strip()
            if val:
                return val
    return None


def first_existing_path(rec: dict[str, Any], keys: list[str]) -> Path | None:
    for key in keys:
        val = rec.get(key)
        if not isinstance(val, str):
            continue
        val = val.strip()
        if not val:
            continue
        path = Path(val)
        if path.is_file():
            return path
    return None


def guess_ext(local_path: Path | None, url: str | None) -> str:
    if local_path is not None:
        ext = local_path.suffix.lower()
        if ext in IMAGE_EXTS:
            return ext
    if url:
        ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
        if ext in IMAGE_EXTS:
            return ext
    return ".jpg"


def download_file(url: str, out_path: Path, context: ssl.SSLContext | None, timeout: int) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(resp.read())
        return out_path.is_file() and out_path.stat().st_size > 0
    except Exception:
        return False


def materialize_image(
    rec: dict[str, Any],
    local_keys: list[str],
    url_keys: list[str],
    out_path: Path,
    context: ssl.SSLContext | None,
    timeout: int,
) -> tuple[bool, str | None]:
    local_src = first_existing_path(rec, local_keys)
    src_url = first_nonempty_str(rec, url_keys)

    if out_path.exists() and out_path.stat().st_size > 0:
        return True, src_url

    out_path.parent.mkdir(parents=True, exist_ok=True)

    if local_src is not None:
        try:
            shutil.copy2(local_src, out_path)
            if out_path.is_file() and out_path.stat().st_size > 0:
                return True, src_url
        except Exception:
            pass

    if src_url:
        ok = download_file(src_url, out_path, context=context, timeout=timeout)
        if ok:
            return True, src_url

    return False, src_url


def build_record(
    rec: dict[str, Any],
    puzzle_out: Path,
    solution_out: Path,
    puzzle_url: str | None,
    solution_url: str | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": rec.get("id"),
        "source": rec.get("source"),
        "source_page_url": rec.get("source_page_url"),
        "title": rec.get("title"),
        "puzzle_image_local_path": str(puzzle_out.resolve()),
        "solution_image_local_path": str(solution_out.resolve()),
        "puzzle_image_url": puzzle_url,
        "solution_image_url": solution_url,
        "num_differences": rec.get("num_differences"),
        "count_confidence": rec.get("count_confidence"),
        "count_evidence": rec.get("count_evidence"),
        "answer_format": rec.get("answer_format"),
        "terms_url": rec.get("terms_url"),
    }

    # Keep useful optional fields when present.
    for key in ("difficulty", "answer_spot_count", "answer_spots"):
        if key in rec:
            out[key] = rec.get(key)

    return out


def consolidate(root_dir: Path, timeout: int, insecure: bool) -> int:
    metadata_input = root_dir / "metadata_with_local_paths.json"
    if not metadata_input.exists():
        metadata_input = root_dir / "metadata.json"
    if not metadata_input.exists():
        raise SystemExit(f"metadata file not found in {root_dir}")

    rows = json.loads(metadata_input.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise SystemExit("metadata must be a JSON array")
    records = [r for r in rows if isinstance(r, dict)]

    staging = root_dir / "_final_build"
    files_root = staging / "files"
    files_root.mkdir(parents=True, exist_ok=True)

    context = ssl._create_unverified_context() if insecure else None

    output_rows: list[dict[str, Any]] = []
    skipped = 0

    for idx, rec in enumerate(records, start=1):
        source = safe_component(str(rec.get("source") or "unknown"))
        rec_id = safe_component(str(rec.get("id") or f"row_{idx:06d}"))
        out_dir = files_root / source / rec_id

        puzzle_local = first_existing_path(rec, PUZZLE_LOCAL_KEYS)
        puzzle_url = first_nonempty_str(rec, PUZZLE_URL_KEYS)
        puzzle_ext = guess_ext(puzzle_local, puzzle_url)
        puzzle_out = out_dir / f"puzzle{puzzle_ext}"

        solution_local = first_existing_path(rec, SOLUTION_LOCAL_KEYS)
        solution_url = first_nonempty_str(rec, SOLUTION_URL_KEYS)
        solution_ext = guess_ext(solution_local, solution_url)
        solution_out = out_dir / f"solution{solution_ext}"

        puzzle_ok, puzzle_url_selected = materialize_image(
            rec,
            PUZZLE_LOCAL_KEYS,
            PUZZLE_URL_KEYS,
            puzzle_out,
            context=context,
            timeout=timeout,
        )
        solution_ok, solution_url_selected = materialize_image(
            rec,
            SOLUTION_LOCAL_KEYS,
            SOLUTION_URL_KEYS,
            solution_out,
            context=context,
            timeout=timeout,
        )

        if puzzle_ok and solution_ok:
            output_rows.append(
                build_record(
                    rec,
                    puzzle_out=puzzle_out,
                    solution_out=solution_out,
                    puzzle_url=puzzle_url_selected,
                    solution_url=solution_url_selected,
                )
            )
        else:
            skipped += 1

        if idx % 250 == 0:
            print(f"progress: {idx}/{len(records)} kept={len(output_rows)} skipped={skipped}")

    metadata_out = staging / "metadata.json"
    metadata_out.write_text(json.dumps(output_rows, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"input_records:  {len(records)}")
    print(f"kept_records:   {len(output_rows)}")
    print(f"skipped_records:{skipped}")
    print(f"staging_dir:    {staging.resolve()}")
    return 0


def finalize(root_dir: Path) -> int:
    staging = root_dir / "_final_build"
    files_staging = staging / "files"
    metadata_staging = staging / "metadata.json"
    if not files_staging.exists() or not metadata_staging.exists():
        raise SystemExit("staging output missing; run consolidate first")

    # Remove everything in root except the staging directory.
    for item in root_dir.iterdir():
        if item.name == "_final_build":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()

    (root_dir / "files").mkdir(parents=True, exist_ok=True)
    shutil.move(str(files_staging), str(root_dir / "files"))
    shutil.move(str(metadata_staging), str(root_dir / "metadata.json"))

    # files ended up as files/files after move from staging/files -> root/files.
    nested_files = root_dir / "files" / "files"
    if nested_files.exists() and nested_files.is_dir():
        for child in nested_files.iterdir():
            shutil.move(str(child), str(root_dir / "files" / child.name))
        nested_files.rmdir()

    # Rewrite local paths from staging prefix to final root/files prefix.
    final_meta = root_dir / "metadata.json"
    try:
        rows = json.loads(final_meta.read_text(encoding="utf-8"))
    except Exception:
        rows = []
    if isinstance(rows, list):
        old_prefix = str((root_dir / "_final_build" / "files").resolve())
        new_prefix = str((root_dir / "files").resolve())
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in ("puzzle_image_local_path", "solution_image_local_path"):
                raw = row.get(key)
                if not isinstance(raw, str):
                    continue
                val = raw.strip()
                if not val:
                    continue
                if val.startswith(old_prefix):
                    row[key] = new_prefix + val[len(old_prefix) :]
        final_meta.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")

    if staging.exists():
        shutil.rmtree(staging)

    print(f"final_root: {root_dir.resolve()}")
    print("final_layout: files/ + metadata.json")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Consolidate output_unified_5k to a clean final layout")
    p.add_argument("--root-dir", type=Path, default=Path("output_unified_5k"))
    p.add_argument("--timeout", type=int, default=20)
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification for download fallback")
    p.add_argument(
        "--finalize",
        action="store_true",
        help="After consolidate, delete old structure and keep only files/ + metadata.json",
    )
    args = p.parse_args()

    root = args.root_dir.resolve()
    rc = consolidate(root, timeout=max(5, int(args.timeout)), insecure=bool(args.insecure))
    if rc != 0:
        return rc
    if args.finalize:
        return finalize(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
