#!/usr/bin/env python3
"""Normalize dataset image files to one target format and rewrite metadata paths."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from PIL import Image

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


def to_rgb(img: Image.Image) -> Image.Image:
    if img.mode in {"RGB"}:
        return img
    if img.mode in {"RGBA", "LA"}:
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def unique_target_path(src: Path, ext: str) -> Path:
    candidate = src.with_suffix(ext)
    if not candidate.exists() or candidate == src:
        return candidate
    idx = 1
    while True:
        alt = src.with_name(f"{src.stem}_{idx}{ext}")
        if not alt.exists():
            return alt
        idx += 1


def convert_file(src: Path, target_ext: str, quality: int) -> Path | None:
    ext = src.suffix.lower()
    if ext == target_ext:
        return src
    if ext == ".jpeg" and target_ext == ".jpg":
        dst = unique_target_path(src, target_ext)
        src.rename(dst)
        return dst
    try:
        with Image.open(src) as img:
            rgb = to_rgb(img)
            dst = unique_target_path(src, target_ext)
            save_kwargs: dict[str, Any] = {}
            if target_ext in {".jpg", ".jpeg"}:
                save_kwargs = {"quality": quality, "optimize": True}
            rgb.save(dst, **save_kwargs)
        src.unlink()
        return dst
    except Exception:
        return None


def replace_paths(obj: Any, mapping: dict[str, str]) -> Any:
    if isinstance(obj, dict):
        return {k: replace_paths(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [replace_paths(v, mapping) for v in obj]
    if isinstance(obj, str):
        return mapping.get(obj, obj)
    return obj


def rewrite_json(path: Path, mapping: dict[str, str]) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    new_data = replace_paths(data, mapping)
    if new_data == data:
        return False
    path.write_text(json.dumps(new_data, indent=2, ensure_ascii=False), encoding="utf-8")
    return True


def rewrite_jsonl(path: Path, mapping: dict[str, str]) -> bool:
    changed = False
    out_lines: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return False
    for line in lines:
        try:
            row = json.loads(line)
        except Exception:
            out_lines.append(line)
            continue
        new_row = replace_paths(row, mapping)
        if new_row != row:
            changed = True
        out_lines.append(json.dumps(new_row, ensure_ascii=False))
    if changed:
        path.write_text("\n".join(out_lines) + ("\n" if out_lines else ""), encoding="utf-8")
    return changed


def main() -> int:
    p = argparse.ArgumentParser(description="Normalize images to one format and update metadata paths")
    p.add_argument("--root-dir", type=Path, required=True)
    p.add_argument("--target", choices=["jpg", "png"], default="jpg")
    p.add_argument("--quality", type=int, default=92, help="JPEG quality (used for jpg target)")
    args = p.parse_args()

    root = args.root_dir.resolve()
    target_ext = f".{args.target.lower()}"
    quality = max(1, min(100, int(args.quality)))

    mapping: dict[str, str] = {}
    converted = 0
    failed = 0

    for fp in root.rglob("*"):
        if not fp.is_file():
            continue
        if fp.suffix.lower() not in IMAGE_EXTS:
            continue
        new_fp = convert_file(fp, target_ext=target_ext, quality=quality)
        if new_fp is None:
            failed += 1
            continue
        if new_fp != fp:
            converted += 1
            mapping[str(fp.resolve())] = str(new_fp.resolve())

    json_changed = 0
    jsonl_changed = 0

    if mapping:
        for jp in root.rglob("*.json"):
            if rewrite_json(jp, mapping):
                json_changed += 1
        for jlp in root.rglob("*.jsonl"):
            if rewrite_jsonl(jlp, mapping):
                jsonl_changed += 1

    print(f"root:           {root}")
    print(f"target_ext:     {target_ext}")
    print(f"converted:      {converted}")
    print(f"failed:         {failed}")
    print(f"path_updates:   {len(mapping)}")
    print(f"json_changed:   {json_changed}")
    print(f"jsonl_changed:  {jsonl_changed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

