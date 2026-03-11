#!/usr/bin/env python3
"""Discover candidate spot-the-difference websites at scale.

This script does not scrape puzzle assets directly.
It discovers and ranks candidate domains using search queries, then saves:
- candidate_domains.json
- candidate_domains.csv
- candidate_domains.txt
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import ssl
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

def build_default_queries() -> list[str]:
    heads = [
        "spot the difference",
        "find the difference",
        "find differences",
        "difference puzzle",
        "visual difference puzzle",
    ]
    tails = [
        "printable",
        "printable pdf",
        "worksheet",
        "with answers",
        "for kids",
        "for adults",
        "hard",
        "easy",
        "daily",
        "online",
        "newspaper",
        "brain teaser",
        "game",
        "free",
    ]
    out: list[str] = []
    for h in heads:
        for t in tails:
            out.append(f"{h} {t}")
    return out


DEFAULT_QUERIES = build_default_queries()

SEARCH_URLS = [
    "https://duckduckgo.com/html/?q={q}",
    "https://lite.duckduckgo.com/lite/?q={q}",
    "https://www.bing.com/search?q={q}",
]

BLOCKED_DOMAINS = {
    "duckduckgo.com",
    "bing.com",
    "r.bing.com",
    "th.bing.com",
    "msn.com",
    "google.com",
    "yahoo.com",
    "youtube.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "reddit.com",
    "pinterest.com",
    "wikipedia.org",
    "microsoft.com",
}


@dataclass
class Config:
    output_dir: Path
    max_domains: int
    timeout: int
    insecure: bool


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(url: str, context: ssl.SSLContext | None, timeout: int) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read().decode("utf-8", errors="replace")


def normalize_domain(url: str) -> str | None:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    host = parsed.netloc.lower()
    if not host:
        return None
    if ":" in host:
        host = host.split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def decode_search_redirect(url: str) -> str:
    # DuckDuckGo redirect format: /l/?uddg=<encoded_target>
    if "duckduckgo.com/l/?" in url:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg and uddg[0]:
            return urllib.parse.unquote(uddg[0])
    return url


def is_blocked_domain(domain: str) -> bool:
    for blocked in BLOCKED_DOMAINS:
        if domain == blocked or domain.endswith("." + blocked):
            return True
    return False


def extract_urls_from_html(html_text: str) -> list[str]:
    urls = re.findall(r'href="([^"]+)"', html_text, flags=re.IGNORECASE)
    # Also capture direct URLs present in text blobs/scripts.
    urls.extend(re.findall(r"(https?://[^\s\"'<>]+)", html_text, flags=re.IGNORECASE))
    # Capture relative DDG redirect targets.
    uddg_vals = re.findall(r"uddg=([^&\"'<>\\s]+)", html_text, flags=re.IGNORECASE)
    for encoded in uddg_vals:
        try:
            urls.append(urllib.parse.unquote(encoded))
        except Exception:
            continue

    out: list[str] = []
    seen: set[str] = set()
    for raw in urls:
        u = raw.strip()
        if not u:
            continue
        if u.startswith("//"):
            u = "https:" + u
        if u.startswith("/l/?uddg="):
            try:
                encoded = u.split("uddg=", 1)[1].split("&", 1)[0]
                u = urllib.parse.unquote(encoded)
            except Exception:
                continue
        if u.startswith("/"):
            continue
        if not re.match(r"^https?://", u, flags=re.IGNORECASE):
            continue
        u = decode_search_redirect(u)
        u = re.sub(r"[),.;]+$", "", u)
        if u in seen:
            continue
        seen.add(u)
        out.append(u)
    return out


def path_has_puzzle_signal(url: str) -> bool:
    low = url.lower()
    tokens = [
        "spot-the-difference",
        "spot_the_difference",
        "spot+the+difference",
        "spot the difference",
        "find-the-difference",
        "find-differences",
        "differences",
        "puzzle",
        "brain-teaser",
    ]
    return any(t in low for t in tokens)


def discover(cfg: Config, queries: list[str]) -> list[dict[str, object]]:
    context = make_ssl_context(cfg.insecure)
    domain_scores: dict[str, float] = defaultdict(float)
    domain_query_hits: dict[str, set[str]] = defaultdict(set)
    domain_examples: dict[str, list[str]] = defaultdict(list)

    for query in queries:
        q_encoded = urllib.parse.quote_plus(query)
        for template in SEARCH_URLS:
            url = template.format(q=q_encoded)
            try:
                html_text = fetch_text(url, context=context, timeout=cfg.timeout)
            except Exception:
                continue
            links = extract_urls_from_html(html_text)
            for link in links:
                domain = normalize_domain(link)
                if not domain:
                    continue
                if is_blocked_domain(domain):
                    continue
                if domain.endswith(".gov") or domain.endswith(".edu"):
                    continue
                bonus = 1.0
                if path_has_puzzle_signal(link):
                    bonus += 1.5
                if "pdf" in link.lower():
                    bonus += 0.5
                domain_scores[domain] += bonus
                domain_query_hits[domain].add(query)
                if len(domain_examples[domain]) < 5 and link not in domain_examples[domain]:
                    domain_examples[domain].append(link)

    ranked = sorted(
        domain_scores.items(),
        key=lambda kv: (kv[1], len(domain_query_hits[kv[0]])),
        reverse=True,
    )
    rows: list[dict[str, object]] = []
    for domain, score in ranked[: cfg.max_domains]:
        rows.append(
            {
                "domain": domain,
                "score": round(float(score), 2),
                "query_hit_count": len(domain_query_hits[domain]),
                "example_urls": domain_examples[domain],
            }
        )
    return rows


def write_outputs(rows: list[dict[str, object]], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "candidate_domains.json"
    csv_path = output_dir / "candidate_domains.csv"
    txt_path = output_dir / "candidate_domains.txt"

    json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=["domain", "score", "query_hit_count", "example_urls"])
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "domain": row["domain"],
                    "score": row["score"],
                    "query_hit_count": row["query_hit_count"],
                    "example_urls": " | ".join(row.get("example_urls", [])),
                }
            )

    with txt_path.open("w", encoding="utf-8") as fp:
        for row in rows:
            fp.write(str(row["domain"]) + "\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Discover candidate spot-the-difference source domains")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output_source_discovery"),
        help="Directory for candidate domain outputs",
    )
    parser.add_argument(
        "--max-domains",
        type=int,
        default=120,
        help="Maximum number of ranked domains to save",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=10,
        help="Network timeout in seconds",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable SSL verification",
    )
    parser.add_argument(
        "--queries-file",
        type=Path,
        default=None,
        help="Optional text file with one search query per line",
    )
    parser.add_argument(
        "--max-queries",
        type=int,
        default=0,
        help="If >0, only use the first N queries",
    )
    parser.add_argument(
        "--engines",
        type=str,
        default="duckduckgo_html,duckduckgo_lite,bing",
        help="Comma list: duckduckgo_html,duckduckgo_lite,bing",
    )
    return parser


def load_queries(queries_file: Path | None) -> list[str]:
    if not queries_file:
        return list(DEFAULT_QUERIES)
    if not queries_file.exists():
        raise SystemExit(f"queries file not found: {queries_file}")
    lines = [line.strip() for line in queries_file.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def parse_search_templates(raw_engines: str) -> list[str]:
    key_to_url = {
        "duckduckgo_html": "https://duckduckgo.com/html/?q={q}",
        "duckduckgo_lite": "https://lite.duckduckgo.com/lite/?q={q}",
        "bing": "https://www.bing.com/search?q={q}",
    }
    engines = [e.strip().lower() for e in raw_engines.split(",") if e.strip()]
    if not engines:
        return list(SEARCH_URLS)
    out: list[str] = []
    bad: list[str] = []
    for e in engines:
        if e in key_to_url:
            out.append(key_to_url[e])
        else:
            bad.append(e)
    if bad:
        raise SystemExit(f"Unsupported engines: {', '.join(bad)}")
    return out


def main() -> int:
    args = build_parser().parse_args()
    queries = load_queries(args.queries_file)
    if int(args.max_queries) > 0:
        queries = queries[: int(args.max_queries)]
    global SEARCH_URLS
    SEARCH_URLS = parse_search_templates(str(args.engines))
    cfg = Config(
        output_dir=args.output_dir,
        max_domains=int(args.max_domains),
        timeout=int(args.timeout),
        insecure=bool(args.insecure),
    )
    rows = discover(cfg, queries)
    write_outputs(rows, cfg.output_dir)

    print(f"queries:          {len(queries)}")
    print(f"domains_saved:    {len(rows)}")
    print(f"candidate json:   {(cfg.output_dir / 'candidate_domains.json').resolve()}")
    print(f"candidate csv:    {(cfg.output_dir / 'candidate_domains.csv').resolve()}")
    print(f"candidate txt:    {(cfg.output_dir / 'candidate_domains.txt').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
