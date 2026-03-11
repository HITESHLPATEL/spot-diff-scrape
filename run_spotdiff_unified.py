#!/usr/bin/env python3
"""Run all spot-the-difference scrapers and emit one merged dataset."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import scrape_archive_spotdiff as archive_scraper
import scrape_jagran_spotdiff as jagran_scraper
import scrape_social_spotdiff as social_scraper
import scrape_spotdifferent_json as spotdifferent_scraper
import scrape_spotdiffs_supabase as spotdiffs_scraper
import scrape_spotdiff_multi as multi_scraper


def dedupe_records(records: list[dict[str, object]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()
    for rec in records:
        key = (
            str(rec.get("source", "")),
            str(rec.get("source_page_url", "")),
            str(rec.get("id", "")),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out


def parse_csv(raw: str) -> tuple[str, ...]:
    return tuple([s.strip() for s in raw.split(",") if s.strip()])


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Unified spot-the-difference scraper runner")
    p.add_argument("--output-dir", type=Path, default=Path("output_unified_spotdiff"))

    p.add_argument("--download", action="store_true", help="Download available assets locally")
    p.add_argument("--convert-pdf-to-png", action="store_true", help="Convert PDFs to PNG where possible")
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument("--timeout", type=int, default=20, help="Network timeout in seconds")
    p.add_argument("--max-items-per-source", type=int, default=500, help="Per-source limit")

    p.add_argument("--disable-multi", action="store_true", help="Skip scrape_spotdiff_multi adapters")
    p.add_argument("--disable-jagran-deep", action="store_true", help="Skip deep Jagran crawler")
    p.add_argument("--disable-social", action="store_true", help="Skip social adapters")
    p.add_argument("--disable-archive", action="store_true", help="Skip Internet Archive books adapter")
    p.add_argument("--disable-spotdifferent-json", action="store_true", help="Skip spotdifferent.com JSON adapter")
    p.add_argument("--disable-spotdiffs-supabase", action="store_true", help="Skip spotdiffs.com Supabase adapter")

    p.add_argument(
        "--multi-sources",
        type=str,
        default="printitfree,allkidsnetwork,spotthedifference,jagran_us",
        help="Comma-separated sources for scrape_spotdiff_multi",
    )
    p.add_argument("--printitfree-pages", type=int, default=10)
    p.add_argument("--spotdiff-start-g", type=int, default=0)
    p.add_argument("--spotdiff-max-g", type=int, default=80)
    p.add_argument("--include-scraps", action="store_true")

    p.add_argument("--jagran-max-sitemaps", type=int, default=600)
    p.add_argument("--jagran-max-article-urls", type=int, default=4000)
    p.add_argument("--jagran-page-start", type=int, default=0)
    p.add_argument("--jagran-max-pages", type=int, default=1000)
    p.add_argument("--jagran-no-hindi", action="store_true")

    p.add_argument("--social-sources", type=str, default="reddit,pinterest")
    p.add_argument(
        "--reddit-queries",
        type=str,
        default="spot the difference puzzle,find the difference puzzle,spot 5 differences",
    )
    p.add_argument(
        "--pinterest-queries",
        type=str,
        default="spot the difference,find the difference puzzle,challenging find the difference",
    )
    p.add_argument("--reddit-max-pages-per-query", type=int, default=8)

    p.add_argument("--archive-max-items", type=int, default=50, help="Max Internet Archive items (books)")
    p.add_argument("--archive-max-pairs-per-item", type=int, default=60, help="Max puzzle/solution pairs per item")
    p.add_argument("--archive-max-pages-per-pdf", type=int, default=260, help="Max pages parsed per archive PDF")
    p.add_argument("--archive-pdf-dpi", type=int, default=120, help="DPI when rendering archive PDF pages")
    p.add_argument("--archive-query", type=str, default=archive_scraper.DEFAULT_QUERY, help="Archive query")

    p.add_argument("--spotdiffs-max-items", type=int, default=1000, help="Max spotdiffs Supabase rows")
    return p


def main() -> int:
    args = build_parser().parse_args()
    out_root = args.output_dir
    out_root.mkdir(parents=True, exist_ok=True)

    all_records: list[dict[str, object]] = []
    component_stats: dict[str, int] = {}

    if not args.disable_multi:
        try:
            multi_sources = multi_scraper.parse_sources(args.multi_sources, enable_jagran=False)
            multi_cfg = multi_scraper.ScrapeConfig(
                output_dir=out_root / "multi",
                download=bool(args.download),
                convert_pdf_to_png=bool(args.convert_pdf_to_png),
                insecure=bool(args.insecure),
                timeout=int(args.timeout),
                max_items_per_source=int(args.max_items_per_source),
                printitfree_pages=int(args.printitfree_pages),
                spotdiff_start_g=int(args.spotdiff_start_g),
                spotdiff_max_g=int(args.spotdiff_max_g),
                include_scraps=bool(args.include_scraps),
                sources=multi_sources,
            )
            multi_records = multi_scraper.run(multi_cfg)
            component_stats["multi"] = len(multi_records)
            all_records.extend(multi_records)
            print(f"multi:          {len(multi_records)}")
        except Exception as exc:
            component_stats["multi"] = 0
            print(f"multi failed:   {exc}")

    if not args.disable_jagran_deep:
        try:
            jagran_cfg = jagran_scraper.Config(
                output_dir=out_root / "jagran_deep",
                download=bool(args.download),
                insecure=bool(args.insecure),
                timeout=int(args.timeout),
                max_sitemaps=int(args.jagran_max_sitemaps),
                max_article_urls=int(args.jagran_max_article_urls),
                page_start=int(args.jagran_page_start),
                max_pages=int(args.jagran_max_pages),
                include_hindi=not bool(args.jagran_no_hindi),
            )
            jagran_records = jagran_scraper.run(jagran_cfg)
            component_stats["jagran_deep"] = len(jagran_records)
            all_records.extend(jagran_records)
            print(f"jagran_deep:    {len(jagran_records)}")
        except Exception as exc:
            component_stats["jagran_deep"] = 0
            print(f"jagran_deep failed: {exc}")

    if not args.disable_social:
        try:
            social_cfg = social_scraper.Config(
                output_dir=out_root / "social",
                download=bool(args.download),
                insecure=bool(args.insecure),
                timeout=int(args.timeout),
                max_items_per_source=int(args.max_items_per_source),
                reddit_max_pages_per_query=int(args.reddit_max_pages_per_query),
                sources=social_scraper.parse_sources(args.social_sources),
                reddit_queries=parse_csv(args.reddit_queries),
                pinterest_queries=parse_csv(args.pinterest_queries),
            )
            social_records = social_scraper.run(social_cfg)
            component_stats["social"] = len(social_records)
            all_records.extend(social_records)
            print(f"social:         {len(social_records)}")
        except Exception as exc:
            component_stats["social"] = 0
            print(f"social failed:  {exc}")

    if not args.disable_archive:
        try:
            archive_cfg = archive_scraper.Config(
                output_dir=out_root / "archive_books",
                download=bool(args.download),
                insecure=bool(args.insecure),
                timeout=int(args.timeout),
                max_items=int(args.archive_max_items),
                max_pairs_per_item=int(args.archive_max_pairs_per_item),
                max_pages_per_pdf=int(args.archive_max_pages_per_pdf),
                pdf_dpi=int(args.archive_pdf_dpi),
                search_query=str(args.archive_query),
            )
            archive_records = archive_scraper.run(archive_cfg)
            component_stats["archive_books"] = len(archive_records)
            all_records.extend(archive_records)
            print(f"archive_books:  {len(archive_records)}")
        except Exception as exc:
            component_stats["archive_books"] = 0
            print(f"archive_books failed: {exc}")

    if not args.disable_spotdifferent_json:
        try:
            spotdifferent_cfg = spotdifferent_scraper.Config(
                output_dir=out_root / "spotdifferent_json",
                download=bool(args.download),
                insecure=bool(args.insecure),
                timeout=int(args.timeout),
            )
            spotdifferent_records = spotdifferent_scraper.run(spotdifferent_cfg)
            component_stats["spotdifferent_json"] = len(spotdifferent_records)
            all_records.extend(spotdifferent_records)
            print(f"spotdifferent:  {len(spotdifferent_records)}")
        except Exception as exc:
            component_stats["spotdifferent_json"] = 0
            print(f"spotdifferent failed: {exc}")

    if not args.disable_spotdiffs_supabase:
        try:
            spotdiffs_cfg = spotdiffs_scraper.Config(
                output_dir=out_root / "spotdiffs_supabase",
                download=bool(args.download),
                insecure=bool(args.insecure),
                timeout=int(args.timeout),
                max_items=int(args.spotdiffs_max_items),
            )
            spotdiffs_records = spotdiffs_scraper.run(spotdiffs_cfg)
            component_stats["spotdiffs_supabase"] = len(spotdiffs_records)
            all_records.extend(spotdiffs_records)
            print(f"spotdiffs:      {len(spotdiffs_records)}")
        except Exception as exc:
            component_stats["spotdiffs_supabase"] = 0
            print(f"spotdiffs failed: {exc}")

    merged = dedupe_records(all_records)
    out_json = out_root / "metadata.json"
    out_jsonl = out_root / "metadata.jsonl"
    out_json.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in merged:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")

    source_counts: dict[str, int] = {}
    for rec in merged:
        source = str(rec.get("source", ""))
        source_counts[source] = source_counts.get(source, 0) + 1

    summary = {
        "total_records": len(merged),
        "component_counts": component_stats,
        "source_counts": source_counts,
        "output_dir": str(out_root.resolve()),
    }
    summary_path = out_root / "run_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"merged_total:    {len(merged)}")
    print(f"metadata json:   {out_json.resolve()}")
    print(f"metadata jsonl:  {out_jsonl.resolve()}")
    print(f"summary json:    {summary_path.resolve()}")
    if args.download:
        print(f"files root:      {(out_root / 'files').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
