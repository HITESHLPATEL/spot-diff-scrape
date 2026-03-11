#!/usr/bin/env python3
"""Collect Jagran oddnews spot-the-difference candidate URLs via search pages."""

from __future__ import annotations

import argparse
import json
import re
import ssl
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def parse_csv(raw: str) -> list[str]:
    return [s.strip() for s in raw.split(",") if s.strip()]


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(url: str, timeout: int, context: ssl.SSLContext | None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read().decode("utf-8", errors="replace")


def extract_next_data(html_text: str) -> dict[str, object] | None:
    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def listing_docs_from_search_html(html_text: str) -> list[dict[str, object]]:
    next_data = extract_next_data(html_text)
    if not next_data:
        return []
    docs = (
        next_data.get("props", {})
        .get("pageProps", {})
        .get("ARTICLE_LISTING_DATA", [])
    )
    if not isinstance(docs, list):
        return []
    return [d for d in docs if isinstance(d, dict)]


def looks_like_spotdiff_doc(doc: dict[str, object]) -> bool:
    category = str(doc.get("category") or "").strip().lower()
    subcategory = str(doc.get("subcategory") or "").strip().lower()
    slug = str(doc.get("webTitleUrl") or "").strip().lower()
    title = str(doc.get("headline") or "").strip().lower()
    if category != "news" or subcategory != "oddnews":
        return False
    if not slug:
        return False

    text = f"{slug}\n{title}"
    if "difference-between" in slug:
        return False
    if re.search(r"\bdifferences?\s+between\b", text) and not re.search(
        r"\b(picture|image|scene|quiz|challenge|seconds?)\b",
        text,
    ):
        return False

    return bool(
        re.search(
            r"(spot|find)[-a-z0-9]*differences?|spot-the-difference|find-the-difference|spot the difference|find the difference",
            text,
        )
    )


def article_url(doc: dict[str, object]) -> str | None:
    category = str(doc.get("category") or "").strip()
    subcategory = str(doc.get("subcategory") or "").strip()
    slug = str(doc.get("webTitleUrl") or "").strip()
    article_id = str(doc.get("id") or "").strip()
    if not category or not subcategory or not slug or not article_id:
        return None
    return f"https://www.jagran.com/{category}/{subcategory}-{slug}-{article_id}.html"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Collect Jagran oddnews spot-difference candidate URLs")
    p.add_argument(
        "--queries",
        type=str,
        default=(
            "spot the difference,spot the differences,find 3 differences,"
            "optical illusion spot differences,find differences in this picture"
        ),
        help="Comma-separated Jagran search queries",
    )
    p.add_argument("--max-offset", type=int, default=4000, help="Largest offset value to request")
    p.add_argument("--offset-step", type=int, default=20, help="Offset increment per request")
    p.add_argument("--timeout", type=int, default=15, help="Network timeout per request (seconds)")
    p.add_argument(
        "--stop-after-misses",
        type=int,
        default=8,
        help="Stop a query after N consecutive empty/error pages",
    )
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument(
        "--output-txt",
        type=Path,
        default=Path("jagran_oddnews_candidates.txt"),
        help="Output text file with one URL per line",
    )
    p.add_argument(
        "--output-json",
        type=Path,
        default=Path("jagran_oddnews_candidates.json"),
        help="Output JSON metadata file",
    )
    return p


def main() -> int:
    args = build_parser().parse_args()
    queries = parse_csv(args.queries)
    context = make_ssl_context(bool(args.insecure))

    rows: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()

    for query in queries:
        misses = 0
        encoded = urllib.parse.quote(query, safe="")
        for offset in range(0, int(args.max_offset) + 1, int(args.offset_step)):
            search_url = f"https://www.jagran.com/search/{encoded}?offset={offset}"
            try:
                html_text = fetch_text(search_url, timeout=int(args.timeout), context=context)
            except Exception:
                misses += 1
                if misses >= int(args.stop_after_misses):
                    break
                continue

            docs = listing_docs_from_search_html(html_text)
            if not docs:
                misses += 1
                if misses >= int(args.stop_after_misses):
                    break
                continue
            misses = 0

            kept_in_page = 0
            for doc in docs:
                if not looks_like_spotdiff_doc(doc):
                    continue
                article_id = str(doc.get("id") or "").strip()
                slug = str(doc.get("webTitleUrl") or "").strip()
                if not article_id or not slug:
                    continue
                key = (article_id, slug)
                if key in seen:
                    continue
                url = article_url(doc)
                if not url:
                    continue
                seen.add(key)
                kept_in_page += 1
                rows.append(
                    {
                        "query": query,
                        "offset": offset,
                        "article_id": article_id,
                        "slug": slug,
                        "title": str(doc.get("headline") or "").strip(),
                        "source_page_url": url,
                    }
                )

            # If there were docs but none matched across several offsets, stop early.
            if kept_in_page == 0:
                misses += 1
                if misses >= int(args.stop_after_misses):
                    break

    args.output_txt.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_txt.write_text(
        "\n".join(str(r["source_page_url"]) for r in rows) + ("\n" if rows else ""),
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
