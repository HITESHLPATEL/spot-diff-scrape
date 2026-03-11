#!/usr/bin/env python3
"""Scrape spot-the-difference puzzle + solution PDF pairs from PrintItFree.

This scraper collects puzzle post URLs from the paginated index and extracts:
- puzzle PDF URL
- solution PDF URL (visual answer key)
- metadata (title/date/post URL/preview image)

It can optionally download the PDFs for each collected item.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Iterable

BASE_INDEX = "https://www.printitfree.net/spot-the-difference-picture-puzzles/"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def fetch_text(url: str, timeout: int = 30, context: ssl.SSLContext | None = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_binary(
    url: str,
    timeout: int = 60,
    context: ssl.SSLContext | None = None,
) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read()


def index_page_urls(max_pages: int) -> Iterable[str]:
    yield BASE_INDEX
    for page_num in range(2, max_pages + 1):
        yield urllib.parse.urljoin(BASE_INDEX, f"{page_num}/")


def extract_post_urls(index_html: str) -> list[str]:
    pattern = re.compile(
        r"https://www\.printitfree\.net/[a-z0-9-]+spot-the-difference-picture-puzzle/?"
    )
    return sorted(set(pattern.findall(index_html)))


def strip_tags(value: str) -> str:
    no_tags = re.sub(r"<[^>]+>", "", value)
    return html.unescape(no_tags).strip()


def first_match(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else None


def pick_pdf_urls(post_html: str) -> tuple[str | None, str | None]:
    pdf_urls = re.findall(
        r'href="(https://www\.printitfree\.net/wp-content/uploads/[^"]+?\.pdf)"',
        post_html,
        flags=re.IGNORECASE,
    )
    if not pdf_urls:
        return None, None

    # De-duplicate while preserving order.
    seen: set[str] = set()
    unique = []
    for url in pdf_urls:
        if url not in seen:
            unique.append(url)
            seen.add(url)

    solution_url = None
    puzzle_url = None
    for url in unique:
        lowered = url.lower()
        if "solution" in lowered and solution_url is None:
            solution_url = url
        elif puzzle_url is None:
            puzzle_url = url

    return puzzle_url, solution_url


def parse_difference_count(post_html: str) -> int | None:
    # Best-effort parse from post text if a number is explicitly mentioned.
    match = re.search(
        r"(\d{1,2})\s+(?:differences?|changes?)",
        post_html,
        flags=re.IGNORECASE,
    )
    return int(match.group(1)) if match else None


def parse_post(post_url: str, post_html: str) -> dict[str, object] | None:
    title = first_match(r"<h1[^>]*class=\"entry-title\"[^>]*>(.*?)</h1>", post_html)
    if title:
        title = strip_tags(title)
    else:
        title = first_match(r"<title>(.*?)</title>", post_html)
        title = strip_tags(title) if title else None

    og_image = first_match(
        r'<meta\s+property="og:image"\s+content="([^"]+)"',
        post_html,
    )
    pub_date = first_match(
        r'<time[^>]*class="entry-date published"[^>]*datetime="([^"]+)"',
        post_html,
    )
    description = first_match(
        r'<meta\s+name="description"\s+content="([^"]+)"',
        post_html,
    )
    if description:
        description = html.unescape(description)

    puzzle_pdf, solution_pdf = pick_pdf_urls(post_html)
    if not puzzle_pdf or not solution_pdf:
        return None

    slug = urllib.parse.urlparse(post_url).path.strip("/").split("/")[-1]
    diff_count = parse_difference_count(post_html)

    return {
        "id": slug,
        "title": title,
        "source_page_url": post_url,
        "published_datetime": pub_date,
        "description": description,
        "preview_image_url": og_image,
        "puzzle_pdf_url": puzzle_pdf,
        "solution_pdf_url": solution_pdf,
        "answer_format": "solution_pdf_visual_markup",
        "difference_count_hint": diff_count,
        "terms_url": "https://www.printitfree.net/terms-of-use/",
    }


def safe_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def download_assets(
    record: dict[str, object],
    output_dir: Path,
    ssl_context: ssl.SSLContext | None,
) -> dict[str, str]:
    puzzle_url = str(record["puzzle_pdf_url"])
    solution_url = str(record["solution_pdf_url"])
    item_dir = output_dir / "files" / str(record["id"])
    puzzle_path = item_dir / "puzzle.pdf"
    solution_path = item_dir / "solution.pdf"

    puzzle_data = fetch_binary(puzzle_url, context=ssl_context)
    safe_write_bytes(puzzle_path, puzzle_data)
    solution_data = fetch_binary(solution_url, context=ssl_context)
    safe_write_bytes(solution_path, solution_data)

    return {
        "puzzle_pdf_local_path": str(puzzle_path.resolve()),
        "solution_pdf_local_path": str(solution_path.resolve()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scrape puzzle + solution pairs from PrintItFree spot-the-difference pages."
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=5,
        help="Maximum paginated index pages to scan (default: 5)",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=5,
        help="Maximum number of puzzle records to collect (default: 5)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Directory where metadata and optional files are saved",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download puzzle and solution PDFs locally",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable SSL certificate verification (only if your local cert store is broken)",
    )
    args = parser.parse_args()

    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    ssl_context = None
    if args.insecure:
        ssl_context = ssl._create_unverified_context()  # nosec B323

    all_posts: list[str] = []
    for index_url in index_page_urls(args.max_pages):
        try:
            index_html = fetch_text(index_url, context=ssl_context)
        except urllib.error.URLError as exc:
            print(f"[warn] failed to fetch index page: {index_url} ({exc})", file=sys.stderr)
            continue
        page_posts = extract_post_urls(index_html)
        for url in page_posts:
            if url not in all_posts:
                all_posts.append(url)
        if len(all_posts) >= args.max_items:
            break

    records: list[dict[str, object]] = []
    for post_url in all_posts:
        if len(records) >= args.max_items:
            break
        try:
            post_html = fetch_text(post_url, context=ssl_context)
        except urllib.error.URLError as exc:
            print(f"[warn] failed to fetch post: {post_url} ({exc})", file=sys.stderr)
            continue
        parsed = parse_post(post_url, post_html)
        if not parsed:
            continue
        if args.download:
            try:
                local_paths = download_assets(parsed, output_dir, ssl_context)
                parsed.update(local_paths)
            except urllib.error.URLError as exc:
                print(
                    f"[warn] failed to download assets for: {post_url} ({exc})",
                    file=sys.stderr,
                )
        records.append(parsed)

    metadata_json = output_dir / "metadata.json"
    metadata_jsonl = output_dir / "metadata.jsonl"
    metadata_json.write_text(json.dumps(records, indent=2), encoding="utf-8")
    with metadata_jsonl.open("w", encoding="utf-8") as fp:
        for record in records:
            fp.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(f"saved {len(records)} records")
    print(f"metadata json:  {metadata_json.resolve()}")
    print(f"metadata jsonl: {metadata_jsonl.resolve()}")
    if args.download:
        print(f"files dir:      {(output_dir / 'files').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
