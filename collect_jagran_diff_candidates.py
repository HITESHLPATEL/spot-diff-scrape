#!/usr/bin/env python3
"""Build a strict Jagran spot/find-difference candidate URL list.

This script paginates Jagran's search API and keeps only records that look like
actual "spot/find differences" puzzle pages in general-knowledge.
"""

from __future__ import annotations

import argparse
import json
import re
import ssl
import urllib.parse
import urllib.request
from pathlib import Path

API_TEMPLATE = "https://api.jagranjosh.com/api-articles/search/{query}/{offset}/{limit}"
AUTH_TOKEN = (
    "Bearer "
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJkYXRlIjoxNjg4NTYzOTcxOTI2LCJpYXQiOjE2ODg1NjM5NzF9."
    "vUq5xQzoGqPk6ojN28zS_atrbWSdXYu0TzcWcBQl_kw"
)


def parse_csv(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_docs(
    query: str,
    offset: int,
    limit: int,
    timeout: int,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    url = API_TEMPLATE.format(query=urllib.parse.quote(query, safe="-"), offset=offset, limit=limit)
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": AUTH_TOKEN,
            "User-Agent": "Mozilla/5.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        payload = json.loads(response.read().decode("utf-8", errors="replace"))
    docs = (payload.get("data") or {}).get("docs") if isinstance(payload, dict) else None
    if not isinstance(docs, list):
        return []
    return [d for d in docs if isinstance(d, dict)]


def is_strict_difference_doc(doc: dict[str, object]) -> bool:
    folder = str(doc.get("folder_name") or "").strip().lower()
    slug = str(doc.get("url_title") or "").strip().lower()
    title = str(doc.get("title") or "").strip().lower()
    if folder != "general-knowledge":
        return False
    if not slug:
        return False
    if "difference-between" in slug:
        return False

    slug_ok = bool(re.search(r"(spot|find)[-a-z0-9]*differences?|spot-the-difference|find-the-difference", slug))
    title_ok = bool(re.search(r"(spot|find)\s+(the\s+)?\d*\s*differences?|spot the difference|find the difference", title))
    return slug_ok or title_ok


def article_url(doc: dict[str, object]) -> str | None:
    folder = str(doc.get("folder_name") or "").strip()
    slug = str(doc.get("url_title") or "").strip()
    article_id = str(doc.get("article_id") or "").strip()
    lang = str(doc.get("language_id") or "1").strip() or "1"
    if not folder or not slug or not article_id:
        return None
    return f"https://www.jagranjosh.com/{folder}/{slug}-{article_id}-{lang}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Collect strict Jagran spot/find-difference candidate URLs")
    p.add_argument(
        "--queries",
        type=str,
        default="can-you-find-3-differences,find-3-differences,spot-3-differences,spot-the-difference,find-the-difference",
        help="Comma-separated Jagran search queries",
    )
    p.add_argument("--max-offset", type=int, default=3000, help="Largest offset to request")
    p.add_argument("--limit", type=int, default=10, help="Page size per API request")
    p.add_argument("--timeout", type=int, default=8, help="Network timeout per API request (seconds)")
    p.add_argument(
        "--stop-after-misses",
        type=int,
        default=8,
        help="Stop a query after N consecutive errors/empty pages",
    )
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument(
        "--output-txt",
        type=Path,
        default=Path("jagran_strict_diff_candidates.txt"),
        help="Output text file with one URL per line",
    )
    p.add_argument(
        "--output-json",
        type=Path,
        default=Path("jagran_strict_diff_candidates.json"),
        help="Output JSON metadata file",
    )
    return p


def main() -> int:
    args = build_parser().parse_args()
    queries = parse_csv(args.queries)
    context = make_ssl_context(bool(args.insecure))

    seen: set[tuple[str, str]] = set()
    rows: list[dict[str, object]] = []

    for query in queries:
        misses = 0
        for offset in range(0, int(args.max_offset) + 1, int(args.limit)):
            try:
                docs = fetch_docs(
                    query=query,
                    offset=offset,
                    limit=int(args.limit),
                    timeout=int(args.timeout),
                    context=context,
                )
            except Exception:
                misses += 1
                if misses >= int(args.stop_after_misses):
                    break
                continue

            if not docs:
                misses += 1
                if misses >= int(args.stop_after_misses):
                    break
                continue
            misses = 0

            for doc in docs:
                if not is_strict_difference_doc(doc):
                    continue
                aid = str(doc.get("article_id") or "").strip()
                slug = str(doc.get("url_title") or "").strip()
                key = (aid, slug)
                if not aid or not slug or key in seen:
                    continue

                page_url = article_url(doc)
                if not page_url:
                    continue
                seen.add(key)
                rows.append(
                    {
                        "query": query,
                        "offset": offset,
                        "article_id": aid,
                        "slug": slug,
                        "title": str(doc.get("title") or "").strip(),
                        "source_page_url": page_url,
                    }
                )

    args.output_txt.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_txt.write_text(
        "\n".join([str(r["source_page_url"]) for r in rows]) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    args.output_json.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    print(f"queries:      {len(queries)}")
    print(f"candidates:   {len(rows)}")
    print(f"output txt:   {args.output_txt.resolve()}")
    print(f"output json:  {args.output_json.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
