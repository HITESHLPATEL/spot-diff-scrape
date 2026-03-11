#!/usr/bin/env python3
"""Scrape spotdiffs.com public Supabase levels.

The frontend bundle exposes a public anon key and stores level records in
`levels_with_category` with image URLs and difference coordinates.
"""

from __future__ import annotations

import argparse
import json
import ssl
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image, ImageDraw

    PIL_OK = True
except Exception:
    PIL_OK = False

SUPABASE_URL = "https://nodtvnumjxuztbifwygn.supabase.co"
SUPABASE_ANON_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6Im5vZHR2bnVtanh1enRiaWZ3eWduIiwicm9sZSI6ImFub24iLCJpYXQiOjE3NjM3ODE2MDAsImV4cCI6MjA3OTM1NzYwMH0."
    "5sUU067O3VGegzsn90NX9w92fnZk5J7MCiwbgscmPzM"
)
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
    max_items: int
    include_unpublished: bool


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_json(url: str, context: ssl.SSLContext | None, timeout: int) -> object:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "apikey": SUPABASE_ANON_KEY,
            "Authorization": f"Bearer {SUPABASE_ANON_KEY}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def fetch_binary(url: str, context: ssl.SSLContext | None, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read()


def guess_ext(url: str, default_ext: str = ".jpg") -> str:
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
        return suffix
    return default_ext


def safe_component(text: str) -> str:
    out = []
    for ch in text:
        if ch.isalnum() or ch in ("-", "_", "."):
            out.append(ch)
        else:
            out.append("-")
    return "".join(out).strip("-") or "item"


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
            r = float(spot.get("radius", 5.0))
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


def fetch_levels(cfg: Config, context: ssl.SSLContext | None) -> list[dict[str, object]]:
    params = [
        ("select", "id,slug,title,difficulty,image_url_1,image_url_2,differences,published,created_at"),
        ("order", "created_at.desc"),
        ("limit", str(max(1, cfg.max_items))),
    ]
    if not cfg.include_unpublished:
        params.insert(1, ("published", "eq.true"))
    query = urllib.parse.urlencode(params, doseq=True)
    url = f"{SUPABASE_URL}/rest/v1/levels_with_category?{query}"
    payload = fetch_json(url, context=context, timeout=cfg.timeout)
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    return []


def run(cfg: Config) -> list[dict[str, object]]:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    context = make_ssl_context(cfg.insecure)

    rows = fetch_levels(cfg, context=context)
    records: list[dict[str, object]] = []

    for idx, row in enumerate(rows, start=1):
        item_id = str(row.get("id", "")).strip() or f"row_{idx:04d}"
        slug = str(row.get("slug", "")).strip()
        title = str(row.get("title", "")).strip()
        difficulty = str(row.get("difficulty", "")).strip() or None
        left_url = str(row.get("image_url_1", "")).strip()
        right_url = str(row.get("image_url_2", "")).strip()
        if not left_url.startswith("http") or not right_url.startswith("http"):
            continue

        spots_raw = row.get("differences")
        spots: list[dict[str, float]] = []
        if isinstance(spots_raw, list):
            for spot in spots_raw:
                if not isinstance(spot, dict):
                    continue
                try:
                    x = float(spot.get("x", 0.0))
                    y = float(spot.get("y", 0.0))
                    r = float(spot.get("radius", 5.0))
                except (TypeError, ValueError):
                    continue
                spots.append({"x": x, "y": y, "radius": r})

        page_url = f"https://spotdiffs.com/game/{slug}" if slug else "https://spotdiffs.com/games"
        rec_id = safe_component(item_id)
        rec: dict[str, object] = {
            "id": rec_id,
            "source": "spotdiffs_supabase",
            "source_page_url": page_url,
            "title": title or slug or rec_id,
            "difficulty": difficulty,
            "left_image_url": left_url,
            "right_image_url": right_url,
            "num_differences": len(spots) if spots else None,
            "count_confidence": "high" if spots else "unknown",
            "count_evidence": f"{len(spots)} spots from Supabase row" if spots else None,
            "answer_format": "coordinate_circles",
            "answer_spot_count": len(spots),
            "answer_spots": spots,
            "terms_url": "https://spotdiffs.com/privacy",
        }

        if cfg.download:
            out_dir = cfg.output_dir / "files" / "spotdiffs_supabase" / rec_id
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

    # Dedup by ID.
    out: list[dict[str, object]] = []
    seen: set[str] = set()
    for rec in records:
        rec_id = str(rec.get("id", ""))
        if rec_id in seen:
            continue
        seen.add(rec_id)
        out.append(rec)

    out_json = cfg.output_dir / "metadata.json"
    out_jsonl = cfg.output_dir / "metadata.jsonl"
    out_json.write_text(json.dumps(out, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in out:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scrape spotdiffs.com public Supabase levels")
    p.add_argument("--output-dir", type=Path, default=Path("output_spotdiffs_supabase"))
    p.add_argument("--download", action="store_true", help="Download image pairs and render answer overlays")
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument("--timeout", type=int, default=20, help="Network timeout in seconds")
    p.add_argument("--max-items", type=int, default=1000, help="Maximum level rows to fetch")
    p.add_argument(
        "--include-unpublished",
        action="store_true",
        help="Include unpublished levels (if accessible via public API)",
    )
    return p


def main() -> int:
    args = build_parser().parse_args()
    cfg = Config(
        output_dir=args.output_dir,
        download=bool(args.download),
        insecure=bool(args.insecure),
        timeout=int(args.timeout),
        max_items=int(args.max_items),
        include_unpublished=bool(args.include_unpublished),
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
