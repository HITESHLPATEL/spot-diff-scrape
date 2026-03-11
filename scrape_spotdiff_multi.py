#!/usr/bin/env python3
"""Automated multi-source spot-the-difference scraper.

Goal:
- Collect puzzle assets from multiple websites.
- Extract `num_differences` where possible.
- Save normalized metadata as JSON + JSONL.

Current source adapters:
- printitfree: puzzle PDF + solution PDF pairs
- allkidsnetwork: worksheet pages + count from page text/meta
- spotthedifference: explorer/practice game pages + ndiff from inline JS
- jagran_us (optional): scan US puzzle URLs for "N differences" mentions
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import socket
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

try:
    from PIL import Image, ImageDraw

    PIL_OK = True
except Exception:
    PIL_OK = False

try:
    import numpy as np

    NUMPY_OK = True
except Exception:
    NUMPY_OK = False

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


@dataclass
class ScrapeConfig:
    output_dir: Path
    download: bool
    convert_pdf_to_png: bool
    insecure: bool
    timeout: int
    max_items_per_source: int
    printitfree_pages: int
    spotdiff_start_g: int
    spotdiff_max_g: int
    include_scraps: bool
    sources: tuple[str, ...]


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(
    url: str,
    context: ssl.SSLContext | None,
    timeout: int = 30,
    extra_headers: dict[str, str] | None = None,
) -> str:
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_binary(
    url: str,
    context: ssl.SSLContext | None,
    timeout: int = 60,
    extra_headers: dict[str, str] | None = None,
) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read()


def safe_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def convert_pdf_first_page_to_png(pdf_path: Path, png_path: Path) -> bool:
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return False
    png_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = png_path.with_suffix("")
    cmd = [pdftoppm, "-f", "1", "-singlefile", "-png", str(pdf_path), str(prefix)]
    try:
        proc = subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        return False
    return proc.returncode == 0 and png_path.exists()


def extract_num_differences_from_pdf(pdf_path: Path) -> tuple[int | None, str | None]:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return None, None
    cmd = [pdftotext, "-f", "1", "-l", "1", "-nopgbrk", str(pdf_path), "-"]
    try:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    except Exception:
        return None, None
    if proc.returncode != 0:
        return None, None
    return extract_num_differences(proc.stdout or "")


def extract_num_differences_from_image_ocr(image_path: Path) -> tuple[int | None, str | None]:
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return None, None
    cmd = [tesseract, str(image_path), "stdout", "--psm", "6"]
    try:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    except Exception:
        return None, None
    if proc.returncode != 0:
        return None, None
    return extract_num_differences(proc.stdout or "")


def estimate_red_marker_count_from_solution_png(image_path: Path) -> int | None:
    if not PIL_OK or not NUMPY_OK:
        return None
    try:
        arr = np.array(Image.open(image_path).convert("RGB"))
    except Exception:
        return None

    red_mask = (arr[:, :, 0] > 170) & (arr[:, :, 1] < 120) & (arr[:, :, 2] < 120)
    if int(red_mask.sum()) < 200:
        return None

    h, w = red_mask.shape
    visited = np.zeros((h, w), dtype=np.uint8)
    count = 0

    # 4-neighbor connected components for red marker strokes.
    for y in range(h):
        starts = np.where(red_mask[y] & (visited[y] == 0))[0]
        for x in starts:
            stack: list[tuple[int, int]] = [(int(y), int(x))]
            visited[y, x] = 1
            area = 0
            min_x = max_x = int(x)
            min_y = max_y = int(y)

            while stack:
                cy, cx = stack.pop()
                area += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy

                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and red_mask[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = 1
                        stack.append((ny, nx))

            box_w = max_x - min_x + 1
            box_h = max_y - min_y + 1
            if area >= 80 and box_w >= 10 and box_h >= 10:
                count += 1

    if 1 <= count <= 30:
        return count
    return None


def strip_tags(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def first_match(pattern: str, text: str, flags: int = re.IGNORECASE | re.DOTALL) -> str | None:
    match = re.search(pattern, text, flags=flags)
    if not match:
        return None
    return match.group(1).strip()


def extract_num_differences(text: str) -> tuple[int | None, str | None]:
    patterns = [
        r"\bfind\s+all\s+(\d{1,2})\s+differences?\b",
        r"\bspot\s+all\s+(\d{1,2})\s+differences?\b",
        r"\bthere\s+are\s+(\d{1,2})\s+differences?\b",
        r"\b(\d{1,2})\s+differences?\b",
        r"\b(\d{1,2})\s+changes?\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return int(match.group(1)), match.group(0)
    return None, None


def urljoin(base: str, maybe_relative: str) -> str:
    return urllib.parse.urljoin(base, maybe_relative)


def unique(seq: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in seq:
        if item not in seen:
            out.append(item)
            seen.add(item)
    return out


def source_slug(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    slug = parsed.path.strip("/") or "root"
    slug = slug.replace("/", "_")
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", slug).strip("-")


def scrape_printitfree(
    cfg: ScrapeConfig,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    base_index = "https://www.printitfree.net/spot-the-difference-picture-puzzles/"
    records: list[dict[str, object]] = []
    post_urls: list[str] = []

    for page in range(1, cfg.printitfree_pages + 1):
        index_url = base_index if page == 1 else urljoin(base_index, f"{page}/")
        try:
            html_text = fetch_text(index_url, context=context, timeout=cfg.timeout)
        except (urllib.error.URLError, TimeoutError, socket.timeout):
            continue
        found = re.findall(
            r"https://www\.printitfree\.net/[a-z0-9-]+spot-the-difference-picture-puzzle/?",
            html_text,
            flags=re.IGNORECASE,
        )
        for url in found:
            if url not in post_urls:
                post_urls.append(url)
        if len(post_urls) >= cfg.max_items_per_source:
            break

    for post_url in post_urls[: cfg.max_items_per_source]:
        try:
            post_html = fetch_text(post_url, context=context, timeout=cfg.timeout)
        except urllib.error.URLError:
            continue

        title = first_match(r"<h1[^>]*class=\"entry-title\"[^>]*>(.*?)</h1>", post_html)
        if title:
            title = strip_tags(title)
        else:
            title = strip_tags(first_match(r"<title>(.*?)</title>", post_html) or "")

        pdf_urls = unique(
            re.findall(
                r'href="(https://www\.printitfree\.net/wp-content/uploads/[^"]+?\.pdf)"',
                post_html,
                flags=re.IGNORECASE,
            )
        )
        puzzle_pdf = None
        solution_pdf = None
        for pdf_url in pdf_urls:
            lowered = pdf_url.lower()
            if "solution" in lowered and not solution_pdf:
                solution_pdf = pdf_url
            elif not puzzle_pdf:
                puzzle_pdf = pdf_url
        if not puzzle_pdf or not solution_pdf:
            continue

        plain_text = strip_tags(post_html)
        num_diff, evidence = extract_num_differences(plain_text)

        item_id = source_slug(post_url)
        record: dict[str, object] = {
            "id": item_id,
            "source": "printitfree",
            "source_page_url": post_url,
            "title": title,
            "puzzle_pdf_url": puzzle_pdf,
            "solution_pdf_url": solution_pdf,
            "num_differences": num_diff,
            "count_confidence": "high" if num_diff is not None else "unknown",
            "count_evidence": evidence,
            "answer_format": "solution_pdf_visual_markup",
            "terms_url": "https://www.printitfree.net/terms-of-use/",
        }

        if cfg.download:
            out_dir = cfg.output_dir / "files" / "printitfree" / item_id
            try:
                puzzle_data = fetch_binary(puzzle_pdf, context=context, timeout=cfg.timeout)
                solution_data = fetch_binary(solution_pdf, context=context, timeout=cfg.timeout)
            except urllib.error.URLError:
                records.append(record)
                continue
            puzzle_path = out_dir / "puzzle.pdf"
            solution_path = out_dir / "solution.pdf"
            safe_write_bytes(puzzle_path, puzzle_data)
            safe_write_bytes(solution_path, solution_data)
            record["puzzle_pdf_local_path"] = str(puzzle_path.resolve())
            record["solution_pdf_local_path"] = str(solution_path.resolve())
            if record.get("num_differences") is None:
                pdf_count, pdf_evidence = extract_num_differences_from_pdf(puzzle_path)
                if pdf_count is not None:
                    record["num_differences"] = pdf_count
                    record["count_confidence"] = "high"
                    record["count_evidence"] = pdf_evidence
            if cfg.convert_pdf_to_png:
                puzzle_png_path = out_dir / "puzzle.png"
                solution_png_path = out_dir / "solution.png"
                if convert_pdf_first_page_to_png(puzzle_path, puzzle_png_path):
                    record["puzzle_image_local_path"] = str(puzzle_png_path.resolve())
                    if record.get("num_differences") is None:
                        ocr_count, ocr_evidence = extract_num_differences_from_image_ocr(puzzle_png_path)
                        if ocr_count is not None:
                            record["num_differences"] = ocr_count
                            record["count_confidence"] = "medium"
                            record["count_evidence"] = ocr_evidence
                if convert_pdf_first_page_to_png(solution_path, solution_png_path):
                    record["solution_image_local_path"] = str(solution_png_path.resolve())
                    if record.get("num_differences") is None:
                        marker_count = estimate_red_marker_count_from_solution_png(solution_png_path)
                        if marker_count is not None:
                            record["num_differences"] = marker_count
                            record["count_confidence"] = "medium"
                            record["count_evidence"] = f"red_marker_components={marker_count}"

        records.append(record)
    return records


def parse_allkids_listing_urls(listing_html: str) -> list[str]:
    links = re.findall(
        r'href="(/worksheets/spot-the-difference/find-differences-[a-z0-9-]+\.asp)"',
        listing_html,
        flags=re.IGNORECASE,
    )
    return unique(links)


def parse_allkids_print_pdf_url(print_html: str, print_url: str) -> str | None:
    iframe_src = first_match(r'<iframe[^>]*id="printable"[^>]*src="([^"]+)"', print_html)
    if iframe_src:
        return urljoin(print_url, iframe_src)
    return None


def scrape_allkidsnetwork(
    cfg: ScrapeConfig,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    listing_url = "https://www.allkidsnetwork.com/worksheets/spot-the-difference/"
    try:
        listing_html = fetch_text(listing_url, context=context, timeout=cfg.timeout)
    except urllib.error.URLError:
        return []

    detail_rel_urls = parse_allkids_listing_urls(listing_html)
    records: list[dict[str, object]] = []
    for rel in detail_rel_urls[: cfg.max_items_per_source]:
        detail_url = urljoin(listing_url, rel)
        try:
            detail_html = fetch_text(detail_url, context=context, timeout=cfg.timeout)
        except urllib.error.URLError:
            continue

        title = strip_tags(first_match(r"<title>(.*?)</title>", detail_html) or "")
        description = first_match(r'<meta name="description" content="([^"]+)"', detail_html) or ""
        count_val, evidence = extract_num_differences(description + "\n" + strip_tags(detail_html))

        preview_print_url = detail_url + ("&print=1" if "?" in detail_url else "?print=1")
        preview_pdf_url = None
        try:
            print_html = fetch_text(preview_print_url, context=context, timeout=cfg.timeout)
            preview_pdf_url = parse_allkids_print_pdf_url(print_html, preview_print_url)
        except urllib.error.URLError:
            pass

        item_id = source_slug(detail_url)
        record: dict[str, object] = {
            "id": item_id,
            "source": "allkidsnetwork",
            "source_page_url": detail_url,
            "title": title,
            "preview_pdf_url": preview_pdf_url,
            "num_differences": count_val,
            "count_confidence": "high" if count_val is not None else "unknown",
            "count_evidence": evidence,
            "terms_url": "https://www.allkidsnetwork.com/terms-of-use/",
        }

        if cfg.download and preview_pdf_url:
            out_dir = cfg.output_dir / "files" / "allkidsnetwork" / item_id
            try:
                pdf_data = fetch_binary(preview_pdf_url, context=context, timeout=cfg.timeout)
            except urllib.error.URLError:
                records.append(record)
                continue
            pdf_path = out_dir / "worksheet_preview.pdf"
            safe_write_bytes(pdf_path, pdf_data)
            record["preview_pdf_local_path"] = str(pdf_path.resolve())
            if cfg.convert_pdf_to_png:
                png_path = out_dir / "worksheet_preview.png"
                if convert_pdf_first_page_to_png(pdf_path, png_path):
                    record["preview_image_local_path"] = str(png_path.resolve())

        records.append(record)
    return records


def parse_spotdiff_addimg_urls(page_html: str, base_url: str) -> list[str]:
    rels = re.findall(r'addimg\("([^"]+)"\)', page_html)
    return [urljoin(base_url, rel) for rel in rels]


def parse_spotdiff_frame_block(page_html: str, frame_id: str) -> str | None:
    match = re.search(
        rf'<DIV id="{re.escape(frame_id)}">(.*?)</DIV>',
        page_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    return match.group(1)


def parse_spotdiff_frame_base_url(frame_html: str, page_url: str) -> str | None:
    candidates = re.findall(r'<IMG\s+SRC="([^"]+)"', frame_html, flags=re.IGNORECASE)
    for src in candidates:
        low = src.lower()
        if "transparent.gif" in low or "scrapbg.gif" in low:
            continue
        return urljoin(page_url, src)
    return None


def parse_spotdiff_map_block(page_html: str, map_name: str) -> str | None:
    match = re.search(
        rf'<MAP\s+NAME="{re.escape(map_name)}">(.*?)</MAP>',
        page_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    return match.group(1)


def parse_spotdiff_answer_spots(page_html: str, map_name: str = "map1") -> list[dict[str, object]]:
    block = parse_spotdiff_map_block(page_html, map_name)
    if not block:
        return []

    out: list[dict[str, object]] = []
    seen: set[int] = set()
    for area_tag in re.findall(r"<AREA\b[^>]*>", block, flags=re.IGNORECASE):
        diff_match = re.search(r"diff\((-?\d+)\)", area_tag, flags=re.IGNORECASE)
        coords_match = re.search(r'COORDS\s*=\s*"([^"]+)"', area_tag, flags=re.IGNORECASE)
        shape_match = re.search(r"SHAPE\s*=\s*([A-Z]+)", area_tag, flags=re.IGNORECASE)
        if not diff_match or not coords_match:
            continue
        try:
            idx = int(diff_match.group(1))
        except ValueError:
            continue
        if idx < 0 or idx in seen:
            continue
        shape = (shape_match.group(1).upper() if shape_match else "RECT")
        try:
            coords = [int(x.strip()) for x in coords_match.group(1).split(",")]
        except ValueError:
            continue
        if len(coords) < 2:
            continue

        center_x: float
        center_y: float
        if shape == "RECT" and len(coords) >= 4:
            x1, y1, x2, y2 = coords[:4]
            center_x = (x1 + x2) / 2.0
            center_y = (y1 + y2) / 2.0
        elif shape == "CIRCLE" and len(coords) >= 3:
            center_x = float(coords[0])
            center_y = float(coords[1])
        elif shape == "POLY" and len(coords) >= 6:
            xs = coords[0::2]
            ys = coords[1::2]
            center_x = sum(xs) / len(xs)
            center_y = sum(ys) / len(ys)
        else:
            center_x = float(coords[0])
            center_y = float(coords[1])

        seen.add(idx)
        out.append(
            {
                "diff_index": idx,
                "shape": shape,
                "coords": coords,
                "center_xy": [round(center_x, 2), round(center_y, 2)],
            }
        )

    return sorted(out, key=lambda d: int(d.get("diff_index", 0)))


def render_spotdiff_answer_overlay(
    source_image_path: Path,
    answer_spots: list[dict[str, object]],
    output_path: Path,
) -> bool:
    if not PIL_OK or not source_image_path.exists():
        return False
    try:
        img = Image.open(source_image_path).convert("RGB")
        draw = ImageDraw.Draw(img)
        for spot in answer_spots:
            shape = str(spot.get("shape", "RECT")).upper()
            coords = [int(v) for v in (spot.get("coords") or [])]
            idx = int(spot.get("diff_index", 0))
            if shape == "RECT" and len(coords) >= 4:
                x1, y1, x2, y2 = coords[:4]
                draw.rectangle([x1, y1, x2, y2], outline=(255, 0, 0), width=3)
                draw.text((x1 + 2, y1 + 2), str(idx + 1), fill=(255, 0, 0))
            elif shape == "CIRCLE" and len(coords) >= 3:
                x, y, r = coords[:3]
                draw.ellipse([x - r, y - r, x + r, y + r], outline=(255, 0, 0), width=3)
                draw.text((x + 2, y + 2), str(idx + 1), fill=(255, 0, 0))
            elif shape == "POLY" and len(coords) >= 6:
                pts = [(coords[i], coords[i + 1]) for i in range(0, len(coords) - 1, 2)]
                draw.polygon(pts, outline=(255, 0, 0))
                draw.text(pts[0], str(idx + 1), fill=(255, 0, 0))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path)
        return True
    except Exception:
        return False


def compose_side_by_side(
    left_image_path: Path,
    right_image_path: Path,
    output_path: Path,
) -> bool:
    if not PIL_OK:
        return False
    if not left_image_path.exists() or not right_image_path.exists():
        return False
    try:
        left = Image.open(left_image_path).convert("RGB")
        right = Image.open(right_image_path).convert("RGB")
        out_h = max(left.height, right.height)
        out_w = left.width + right.width
        if out_w < 100 or out_h < 80:
            return False
        canvas = Image.new("RGB", (out_w, out_h), (255, 255, 255))
        canvas.paste(left, (0, 0))
        canvas.paste(right, (left.width, 0))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(output_path)
        return True
    except Exception:
        return False


def parse_spotdiff_icache_positions(frame_html: str) -> dict[int, tuple[int, int]]:
    mapping: dict[int, tuple[int, int]] = {}
    for idx, left, top in re.findall(
        r'id="icache(\d+)"[^>]*left:(\d+)px;\s*top:(\d+)px;',
        frame_html,
        flags=re.IGNORECASE,
    ):
        mapping[int(idx)] = (int(left), int(top))
    return mapping


def render_spotdiff_side_image(
    base_image_url: str | None,
    overlays: list[tuple[str, tuple[int, int]]],
    output_path: Path,
    context: ssl.SSLContext | None,
    timeout: int,
) -> bool:
    if not PIL_OK:
        return False

    def make_canvas(width: int, height: int) -> Image.Image:
        return Image.new("RGBA", (width, height), (255, 255, 255, 0))

    def ensure_canvas_size(canvas: Image.Image, min_w: int, min_h: int) -> Image.Image:
        if canvas.width >= min_w and canvas.height >= min_h:
            return canvas
        grown = make_canvas(max(canvas.width, min_w), max(canvas.height, min_h))
        grown.alpha_composite(canvas, dest=(0, 0))
        return grown

    canvas = None
    use_base = bool(base_image_url)
    if base_image_url:
        low = base_image_url.lower()
        if "transparent.gif" in low or "scrapbg.gif" in low:
            use_base = False
    if use_base and base_image_url:
        try:
            base_bytes = fetch_binary(base_image_url, context=context, timeout=timeout)
            from io import BytesIO

            canvas = Image.open(BytesIO(base_bytes)).convert("RGBA")
        except Exception:
            canvas = None

    if canvas is None or canvas.width < 10 or canvas.height < 10:
        # Fallback size for this site's puzzle canvas.
        canvas = make_canvas(640, 480)

    from io import BytesIO

    for overlay_url, (x, y) in overlays:
        try:
            tile_data = fetch_binary(overlay_url, context=context, timeout=timeout)
            tile = Image.open(BytesIO(tile_data)).convert("RGBA")
            required_w = x + tile.width + 1
            required_h = y + tile.height + 1
            canvas = ensure_canvas_size(canvas, required_w, required_h)
            canvas.alpha_composite(tile, dest=(x, y))
        except Exception:
            continue

    alpha_bbox = canvas.getchannel("A").getbbox()
    if not alpha_bbox:
        return False
    if canvas.width < 80 or canvas.height < 80:
        return False

    # Trim transparent margins so outputs keep only puzzle content.
    x0, y0, x1, y1 = alpha_bbox
    pad = 2
    x0 = max(0, x0 - pad)
    y0 = max(0, y0 - pad)
    x1 = min(canvas.width, x1 + pad)
    y1 = min(canvas.height, y1 + pad)
    cropped = canvas.crop((x0, y0, x1, y1))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    cropped.convert("RGB").save(output_path)
    return True


def scrape_spotthedifference(
    cfg: ScrapeConfig,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    cookie_header = "stage=100; spots=9999; master=1; exptimes=0; besttimes=0"
    for g in range(cfg.spotdiff_start_g, cfg.spotdiff_max_g + 1):
        if len(records) >= cfg.max_items_per_source:
            break
        page_url = f"https://www.spotthedifference.com/explorer.asp?g={g}"
        try:
            page_html = fetch_text(
                page_url,
                context=context,
                timeout=cfg.timeout,
                extra_headers={"Cookie": cookie_header},
            )
        except urllib.error.URLError:
            continue

        ndiff_match = first_match(r"var\s+ndiff=(\d+);", page_html)
        if ndiff_match is None:
            continue
        answer_spots = parse_spotdiff_answer_spots(page_html, "map1")
        if not answer_spots:
            answer_spots = parse_spotdiff_answer_spots(page_html, "map2")

        addimg_urls = parse_spotdiff_addimg_urls(page_html, page_url)
        if not addimg_urls:
            continue

        frame0 = parse_spotdiff_frame_block(page_html, "frame0")
        frame1 = parse_spotdiff_frame_block(page_html, "frame1")
        if not frame0 or not frame1:
            continue

        frame0_base = parse_spotdiff_frame_base_url(frame0, page_url)
        frame1_base = parse_spotdiff_frame_base_url(frame1, page_url)
        frame0_icache = parse_spotdiff_icache_positions(frame0)
        frame1_icache = parse_spotdiff_icache_positions(frame1)

        lower_addimg = [u.lower() for u in addimg_urls]
        scrap_mode = any("/images/scraps/" in u for u in lower_addimg)
        if frame0_base and "/images/scraps/" in frame0_base.lower():
            scrap_mode = True
        if frame1_base and "/images/scraps/" in frame1_base.lower():
            scrap_mode = True
        if scrap_mode and not cfg.include_scraps:
            continue

        left_overlays: list[tuple[str, tuple[int, int]]] = []
        right_overlays: list[tuple[str, tuple[int, int]]] = []

        # Map addimg[i] -> icache{i}; identify side from per-frame icache maps.
        for idx, img_url in enumerate(addimg_urls):
            if idx in frame0_icache:
                left_overlays.append((img_url, frame0_icache[idx]))
            elif idx in frame1_icache:
                right_overlays.append((img_url, frame1_icache[idx]))

        if not left_overlays and not right_overlays:
            # Could not map layers to sides reliably.
            continue

        item_id = f"g_{g:03d}"
        record: dict[str, object] = {
            "id": item_id,
            "source": "spotthedifference",
            "source_page_url": page_url,
            "answer_format": "interactive_click_spots",
            "num_differences": int(ndiff_match),
            "count_confidence": "high",
            "count_evidence": f"var ndiff={ndiff_match}",
            "layer_count": len(addimg_urls),
            "variant": "scraps" if scrap_mode else "photogrid",
            "terms_url": "https://www.spotthedifference.com/help.asp",
        }
        if answer_spots:
            record["answer_spot_count"] = len(answer_spots)
            record["answer_spots"] = answer_spots

        if cfg.download:
            src_dir = cfg.output_dir / "files" / "spotthedifference" / item_id
            src_dir.mkdir(parents=True, exist_ok=True)
            # Save raw layer URLs in order for reproducibility.
            layers_json = src_dir / "layers.json"
            layers_json.write_text(
                json.dumps(
                    {
                        "base_left_url": frame0_base,
                        "base_right_url": frame1_base,
                        "layers": [{"index": i, "url": u} for i, u in enumerate(addimg_urls)],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            record["layers_json_path"] = str(layers_json.resolve())
            if answer_spots:
                answer_json = src_dir / "answer_spots.json"
                answer_json.write_text(json.dumps(answer_spots, indent=2), encoding="utf-8")
                record["answer_spots_json_path"] = str(answer_json.resolve())

            left_path = src_dir / "left.png"
            right_path = src_dir / "right.png"
            left_marked: Path | None = None
            right_marked: Path | None = None
            left_ok = render_spotdiff_side_image(
                base_image_url=frame0_base,
                overlays=left_overlays,
                output_path=left_path,
                context=context,
                timeout=cfg.timeout,
            )
            right_ok = render_spotdiff_side_image(
                base_image_url=frame1_base,
                overlays=right_overlays,
                output_path=right_path,
                context=context,
                timeout=cfg.timeout,
            )
            if left_ok:
                record["left_image_local_path"] = str(left_path.resolve())
            if right_ok:
                record["right_image_local_path"] = str(right_path.resolve())
            if answer_spots and left_ok:
                left_marked_candidate = src_dir / "left_answer_marked.png"
                if render_spotdiff_answer_overlay(left_path, answer_spots, left_marked_candidate):
                    left_marked = left_marked_candidate
                    record["answer_overlay_left_local_path"] = str(left_marked.resolve())
            if answer_spots and right_ok:
                right_marked_candidate = src_dir / "right_answer_marked.png"
                if render_spotdiff_answer_overlay(right_path, answer_spots, right_marked_candidate):
                    right_marked = right_marked_candidate
                    record["answer_overlay_right_local_path"] = str(right_marked.resolve())

            # Build canonical two-panel puzzle + solved images.
            if left_ok and right_ok:
                puzzle_path = src_dir / "puzzle.png"
                if compose_side_by_side(left_path, right_path, puzzle_path):
                    record["puzzle_image_local_path"] = str(puzzle_path.resolve())

                solved_left = left_marked if left_marked is not None else left_path
                solved_right = right_marked if right_marked is not None else right_path
                solution_path = src_dir / "solution.png"
                if compose_side_by_side(solved_left, solved_right, solution_path):
                    record["solution_image_local_path"] = str(solution_path.resolve())

        records.append(record)
    return records


def scrape_jagran_us(
    cfg: ScrapeConfig,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    # Optional/experimental source: can be sparse depending on the date.
    sitemap_url = "https://www.jagranjosh.com/us/sitemaps/us.xml"
    try:
        xml_text = fetch_text(sitemap_url, context=context, timeout=cfg.timeout)
    except urllib.error.URLError:
        return []

    urls = re.findall(r"<loc>(https://www\.jagranjosh\.com/us/puzzles/[^<]+)</loc>", xml_text)
    urls = unique(urls)

    records: list[dict[str, object]] = []
    for page_url in urls:
        if len(records) >= cfg.max_items_per_source:
            break
        # Soft prefilter.
        if not re.search(r"(difference|differences|spot)", page_url, flags=re.IGNORECASE):
            continue
        try:
            page_html = fetch_text(page_url, context=context, timeout=cfg.timeout)
        except urllib.error.URLError:
            continue

        title = first_match(r"<title>(.*?)</title>", page_html) or ""
        description = first_match(r'<meta name="description" content="([^"]+)"', page_html) or ""
        og_image = first_match(r'<meta property="og:image" content="([^"]+)"', page_html)
        count, evidence = extract_num_differences(title + "\n" + description + "\n" + strip_tags(page_html))
        if count is None:
            continue

        record: dict[str, object] = {
            "id": source_slug(page_url),
            "source": "jagran_us",
            "source_page_url": page_url,
            "title": strip_tags(title),
            "preview_image_url": og_image,
            "num_differences": count,
            "count_confidence": "medium",
            "count_evidence": evidence,
            "terms_url": "https://www.jagranjosh.com/terms-and-conditions",
        }
        records.append(record)
    return records


def run(cfg: ScrapeConfig) -> list[dict[str, object]]:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    context = make_ssl_context(cfg.insecure)

    all_records: list[dict[str, object]] = []

    if "printitfree" in cfg.sources:
        all_records.extend(scrape_printitfree(cfg, context))
    if "allkidsnetwork" in cfg.sources:
        all_records.extend(scrape_allkidsnetwork(cfg, context))
    if "spotthedifference" in cfg.sources:
        all_records.extend(scrape_spotthedifference(cfg, context))
    if "jagran_us" in cfg.sources:
        all_records.extend(scrape_jagran_us(cfg, context))

    # Deduplicate by (source, source_page_url).
    deduped: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for rec in all_records:
        key = (str(rec.get("source", "")), str(rec.get("source_page_url", "")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(rec)

    metadata_json = cfg.output_dir / "metadata.json"
    metadata_jsonl = cfg.output_dir / "metadata.jsonl"
    metadata_json.write_text(json.dumps(deduped, indent=2), encoding="utf-8")
    with metadata_jsonl.open("w", encoding="utf-8") as fp:
        for rec in deduped:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return deduped


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Automated multi-source spot-the-difference scraper")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output_multi"),
        help="Output directory for metadata and downloaded files",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download available assets locally (PDFs/images)",
    )
    parser.add_argument(
        "--convert-pdf-to-png",
        action="store_true",
        help="When downloading PDFs, also convert first page to PNG (requires pdftoppm)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable SSL verification (for broken local cert stores)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=20,
        help="Network timeout in seconds per request",
    )
    parser.add_argument(
        "--max-items-per-source",
        type=int,
        default=500,
        help="Limit per source adapter",
    )
    parser.add_argument(
        "--printitfree-pages",
        type=int,
        default=10,
        help="How many listing pages to scan on PrintItFree",
    )
    parser.add_argument(
        "--spotdiff-start-g",
        type=int,
        default=0,
        help="Starting explorer game id (g) to probe on SpotTheDifference",
    )
    parser.add_argument(
        "--spotdiff-max-g",
        type=int,
        default=80,
        help="Maximum explorer game id (g) to probe on SpotTheDifference (inclusive)",
    )
    parser.add_argument(
        "--include-scraps",
        action="store_true",
        help="Include SpotTheDifference scrap-style puzzles (tiny fragments). Default excludes them.",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default="printitfree,allkidsnetwork,spotthedifference",
        help=(
            "Comma-separated sources to run. Supported: "
            "printitfree,allkidsnetwork,spotthedifference,jagran_us"
        ),
    )
    parser.add_argument(
        "--enable-jagran",
        action="store_true",
        help="Add jagran_us source to --sources",
    )
    return parser


def parse_sources(raw_sources: str, enable_jagran: bool) -> tuple[str, ...]:
    supported = {"printitfree", "allkidsnetwork", "spotthedifference", "jagran_us"}
    selected = [s.strip().lower() for s in raw_sources.split(",") if s.strip()]
    if enable_jagran and "jagran_us" not in selected:
        selected.append("jagran_us")
    if not selected:
        return ("printitfree", "allkidsnetwork", "spotthedifference")

    invalid = [s for s in selected if s not in supported]
    if invalid:
        raise SystemExit(f"Unsupported source(s): {', '.join(invalid)}")

    # Preserve input order while deduplicating.
    deduped: list[str] = []
    seen: set[str] = set()
    for src in selected:
        if src in seen:
            continue
        deduped.append(src)
        seen.add(src)
    return tuple(deduped)


def main() -> int:
    args = build_parser().parse_args()
    sources = parse_sources(args.sources, bool(args.enable_jagran))
    cfg = ScrapeConfig(
        output_dir=args.output_dir,
        download=bool(args.download),
        convert_pdf_to_png=bool(args.convert_pdf_to_png),
        insecure=bool(args.insecure),
        timeout=int(args.timeout),
        max_items_per_source=int(args.max_items_per_source),
        printitfree_pages=int(args.printitfree_pages),
        spotdiff_start_g=int(args.spotdiff_start_g),
        spotdiff_max_g=int(args.spotdiff_max_g),
        include_scraps=bool(args.include_scraps),
        sources=sources,
    )
    records = run(cfg)
    print(f"saved {len(records)} records")
    print(f"sources:        {', '.join(cfg.sources)}")
    print(f"metadata json:  {(cfg.output_dir / 'metadata.json').resolve()}")
    print(f"metadata jsonl: {(cfg.output_dir / 'metadata.jsonl').resolve()}")
    if cfg.download:
        print(f"files dir:      {(cfg.output_dir / 'files').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
