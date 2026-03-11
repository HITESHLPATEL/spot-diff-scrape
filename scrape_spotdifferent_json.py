#!/usr/bin/env python3
"""Scrape spotdifferent.com JSON puzzle sets.

Source pages reference `DATA_JSON` files that contain:
- image pair paths
- answer spot coordinates (x, y, radius)
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image, ImageDraw

    PIL_OK = True
except Exception:
    PIL_OK = False

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


@dataclass
class Config:
    output_dir: Path
    download: bool
    insecure: bool
    timeout: int


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(url: str, context: ssl.SSLContext | None, timeout: int) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_json(url: str, context: ssl.SSLContext | None, timeout: int) -> object:
    return json.loads(fetch_text(url, context=context, timeout=timeout))


def fetch_binary(url: str, context: ssl.SSLContext | None, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read()


def safe_component(text: str) -> str:
    out = []
    for ch in text:
        if ch.isalnum() or ch in ("-", "_", "."):
            out.append(ch)
        else:
            out.append("-")
    return "".join(out).strip("-") or "item"


def unique_preserve(seq: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in seq:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def guess_ext(url: str, default_ext: str = ".jpg") -> str:
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
        return suffix
    return default_ext


def to_pixels(value: float, size: int) -> float:
    if value <= 1.0:
        return value * size
    if value <= 100.0:
        return (value / 100.0) * size
    return value


def render_marked(
    image_path: Path,
    spots: list[dict[str, float]],
    output_path: Path,
) -> bool:
    if not PIL_OK or not image_path.exists():
        return False
    try:
        img = Image.open(image_path).convert("RGB")
        draw = ImageDraw.Draw(img)
        for idx, spot in enumerate(spots, start=1):
            x = float(spot.get("x", 0.0))
            y = float(spot.get("y", 0.0))
            r = float(spot.get("radius", 0.06))
            cx = to_pixels(x, img.width)
            cy = to_pixels(y, img.height)
            rr = to_pixels(r, min(img.width, img.height))
            draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(255, 0, 0), width=3)
            draw.text((cx + 2, cy + 2), str(idx), fill=(255, 0, 0))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path)
        return True
    except Exception:
        return False


def compose_side_by_side(left_image_path: Path, right_image_path: Path, output_path: Path) -> bool:
    if not PIL_OK:
        return False
    try:
        left = Image.open(left_image_path).convert("RGB")
        right = Image.open(right_image_path).convert("RGB")
    except Exception:
        return False

    try:
        target_h = max(left.height, right.height)
        if left.height != target_h:
            new_w = max(1, int(round(left.width * (target_h / max(1, left.height)))))
            left = left.resize((new_w, target_h))
        if right.height != target_h:
            new_w = max(1, int(round(right.width * (target_h / max(1, right.height)))))
            right = right.resize((new_w, target_h))
        canvas = Image.new("RGB", (left.width + right.width, target_h), (255, 255, 255))
        canvas.paste(left, (0, 0))
        canvas.paste(right, (left.width, 0))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(output_path)
        return True
    except Exception:
        return False


def parse_data_json_path(page_html: str) -> str | None:
    match = re.search(r"DATA_JSON\s*=\s*'([^']+)'", page_html)
    if not match:
        return None
    return match.group(1).strip()


def list_candidate_pages() -> list[str]:
    pages = [
        "index.html",
        "casual.html",
        "challenge.html",
        "mirror.html",
        "colors.html",
        "illustration.html",
        "weekly.html",
    ]
    # Probe weekly pages directly; some are not linked but still published.
    for i in range(1, 53):
        pages.append(f"week{i}.html")
    return unique_preserve(pages)


def run(cfg: Config) -> list[dict[str, object]]:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    context = make_ssl_context(cfg.insecure)
    base = "https://spotdifferent.com/"

    data_to_pages: dict[str, list[str]] = {}
    for rel_page in list_candidate_pages():
        page_url = urllib.parse.urljoin(base, rel_page)
        try:
            html_text = fetch_text(page_url, context=context, timeout=cfg.timeout)
        except Exception:
            continue
        data_rel = parse_data_json_path(html_text)
        if not data_rel:
            continue
        data_to_pages.setdefault(data_rel, []).append(page_url)

    # Also probe data files directly (some are published without visible page links).
    fallback_files = ["data/levels.json", "data/illustration.json"]
    fallback_files.extend([f"data/week{i}.json" for i in range(1, 53)])
    for rel_data in fallback_files:
        data_to_pages.setdefault(rel_data, []).append(urllib.parse.urljoin(base, "weekly.html"))

    records: list[dict[str, object]] = []
    for data_rel, page_urls in sorted(data_to_pages.items()):
        data_url = urllib.parse.urljoin(base, data_rel)
        try:
            payload = fetch_json(data_url, context=context, timeout=cfg.timeout)
        except Exception:
            continue
        levels: list[dict[str, object]]
        if isinstance(payload, dict) and isinstance(payload.get("levels"), list):
            levels = [x for x in payload["levels"] if isinstance(x, dict)]  # type: ignore[index]
        elif isinstance(payload, list):
            levels = [x for x in payload if isinstance(x, dict)]
        else:
            levels = []
        if not levels:
            continue

        data_slug = safe_component(Path(data_rel).stem)
        for idx, level in enumerate(levels, start=1):
            level_id = level.get("id")
            if isinstance(level_id, int):
                item_part = f"{level_id:04d}"
            else:
                item_part = f"{idx:04d}"

            images = level.get("images")
            if not isinstance(images, dict):
                continue
            left_rel = images.get("a")
            right_rel = images.get("b")
            if not isinstance(left_rel, str) or not isinstance(right_rel, str):
                continue
            left_url = urllib.parse.urljoin(base, left_rel)
            right_url = urllib.parse.urljoin(base, right_rel)

            spots_raw = level.get("spots")
            spots: list[dict[str, float]] = []
            if isinstance(spots_raw, list):
                for spot in spots_raw:
                    if not isinstance(spot, dict):
                        continue
                    try:
                        x = float(spot.get("x", 0.0))
                        y = float(spot.get("y", 0.0))
                        r = float(spot.get("radius", 0.06))
                    except (TypeError, ValueError):
                        continue
                    spots.append({"x": x, "y": y, "radius": r})

            page_url = page_urls[0]
            rec_id = f"{data_slug}_{item_part}"
            rec: dict[str, object] = {
                "id": rec_id,
                "source": "spotdifferent_json",
                "source_page_url": page_url,
                "data_json_url": data_url,
                "title": f"SpotDifferent {data_slug} #{item_part}",
                "left_image_url": left_url,
                "right_image_url": right_url,
                "num_differences": len(spots) if spots else None,
                "count_confidence": "high" if spots else "unknown",
                "count_evidence": f"{len(spots)} spots from JSON" if spots else None,
                "answer_format": "coordinate_circles",
                "answer_spot_count": len(spots),
                "answer_spots": spots,
                "terms_url": "https://spotdifferent.com/terms.html",
            }

            if cfg.download:
                out_dir = cfg.output_dir / "files" / "spotdifferent_json" / rec_id
                out_dir.mkdir(parents=True, exist_ok=True)
                left_ext = guess_ext(left_url)
                right_ext = guess_ext(right_url)
                left_path = out_dir / f"left{left_ext}"
                right_path = out_dir / f"right{right_ext}"
                left_marked: Path | None = None
                right_marked: Path | None = None
                try:
                    left_data = fetch_binary(left_url, context=context, timeout=max(cfg.timeout, 20))
                    left_path.write_bytes(left_data)
                    rec["left_image_local_path"] = str(left_path.resolve())
                except Exception:
                    pass
                try:
                    right_data = fetch_binary(right_url, context=context, timeout=max(cfg.timeout, 20))
                    right_path.write_bytes(right_data)
                    rec["right_image_local_path"] = str(right_path.resolve())
                except Exception:
                    pass

                if spots and left_path.exists():
                    marked_left = out_dir / "left_answer_marked.png"
                    if render_marked(left_path, spots, marked_left):
                        left_marked = marked_left
                        rec["answer_overlay_left_local_path"] = str(marked_left.resolve())
                if spots and right_path.exists():
                    marked_right = out_dir / "right_answer_marked.png"
                    if render_marked(right_path, spots, marked_right):
                        right_marked = marked_right
                        rec["answer_overlay_right_local_path"] = str(marked_right.resolve())

                # Canonical two-panel puzzle + solved images.
                if left_path.exists() and right_path.exists():
                    puzzle_path = out_dir / "puzzle.png"
                    if compose_side_by_side(left_path, right_path, puzzle_path):
                        rec["puzzle_image_local_path"] = str(puzzle_path.resolve())

                    solved_left = left_marked if left_marked is not None else left_path
                    solved_right = right_marked if right_marked is not None else right_path
                    solution_path = out_dir / "solution.png"
                    if compose_side_by_side(solved_left, solved_right, solution_path):
                        rec["solution_image_local_path"] = str(solution_path.resolve())

            records.append(rec)

    # Deduplicate by ID.
    deduped: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for rec in records:
        rec_id = str(rec.get("id", ""))
        if not rec_id or rec_id in seen_ids:
            continue
        seen_ids.add(rec_id)
        deduped.append(rec)

    out_json = cfg.output_dir / "metadata.json"
    out_jsonl = cfg.output_dir / "metadata.jsonl"
    out_json.write_text(json.dumps(deduped, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in deduped:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return deduped


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scrape spotdifferent.com JSON puzzle sets")
    p.add_argument("--output-dir", type=Path, default=Path("output_spotdifferent_json"))
    p.add_argument("--download", action="store_true", help="Download images and render answer overlays")
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument("--timeout", type=int, default=20, help="Network timeout in seconds")
    return p


def main() -> int:
    args = build_parser().parse_args()
    cfg = Config(
        output_dir=args.output_dir,
        download=bool(args.download),
        insecure=bool(args.insecure),
        timeout=int(args.timeout),
    )
    records = run(cfg)
    print(f"saved {len(records)} records")
    print(f"metadata json:  {(cfg.output_dir / 'metadata.json').resolve()}")
    print(f"metadata jsonl: {(cfg.output_dir / 'metadata.jsonl').resolve()}")
    if cfg.download:
        print(f"files dir:      {(cfg.output_dir / 'files').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
