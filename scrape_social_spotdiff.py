#!/usr/bin/env python3
"""Scrape social sources for spot-the-difference puzzle images.

Sources:
- reddit (via PullPush index API)
- pinterest (via r.jina.ai mirror of Pinterest search pages)
"""

from __future__ import annotations

import argparse
import html
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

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
    max_items_per_source: int
    reddit_max_pages_per_query: int
    sources: tuple[str, ...]
    reddit_queries: tuple[str, ...]
    pinterest_queries: tuple[str, ...]
    web_queries: tuple[str, ...]
    web_max_pages_per_query: int
    web_follow_links_per_page: int


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(
    url: str,
    context: ssl.SSLContext | None,
    timeout: int,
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
    timeout: int,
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


def unique_preserve(seq: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in seq:
        if item in seen:
            continue
        out.append(item)
        seen.add(item)
    return out


def source_slug(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    slug = parsed.path.strip("/") or "root"
    slug = slug.replace("/", "_")
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", slug).strip("-")


def page_slug(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    stem = (parsed.netloc + parsed.path).strip("/") or "root"
    stem = stem.replace("/", "_")
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", stem).strip("-")


def guess_ext_from_url(url: str, default_ext: str = ".jpg") -> str:
    parsed = urllib.parse.urlparse(url)
    suffix = Path(parsed.path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        return suffix
    query = urllib.parse.parse_qs(parsed.query)
    fmt = (query.get("format") or [""])[0].lower()
    if fmt in {"jpg", "jpeg", "pjpg"}:
        return ".jpg"
    if fmt in {"png", "webp", "gif"}:
        return f".{fmt}"
    return default_ext


def image_canonical_key(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    return f"{parsed.netloc.lower()}{parsed.path}"


def clean_url(raw: str) -> str:
    out = html.unescape(raw.strip())
    out = out.replace("\\u0026", "&").replace("&amp;", "&")
    out = re.sub(r"[),.;]+$", "", out)
    return out


def normalize_domain(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except ValueError:
        return ""
    if ":" in host:
        host = host.split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def extract_num_differences(text: str) -> tuple[int | None, str | None]:
    patterns = [
        r"\bfind\s+all\s+(\d{1,2})\s+differences?\b",
        r"\bspot\s+all\s+(\d{1,2})\s+differences?\b",
        r"\bfind\s+(\d{1,2})\s+differences?\b",
        r"\bspot\s+(\d{1,2})\s+differences?\b",
        r"\bthere\s+are\s+(\d{1,2})\s+differences?\b",
        r"\b(\d{1,2})\s+differences?\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return int(match.group(1)), match.group(0)
    return None, None


def normalize_reddit_url(url: str) -> str:
    out = html.unescape(url.strip())
    # Common escaped separators from JSON strings.
    out = out.replace("\\u0026", "&").replace("&amp;", "&")
    return out


def normalize_pinterest_pin_url(url: str) -> str:
    match = re.search(r"https://www\.pinterest\.com/pin/(\d+)", url, flags=re.IGNORECASE)
    if not match:
        return url
    return f"https://www.pinterest.com/pin/{match.group(1)}/"


def is_image_like_url(url: str) -> bool:
    low = url.lower()
    if any(low.endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".webp", ".gif"]):
        return True
    return any(token in low for token in ["i.redd.it", "preview.redd.it", "i.pinimg.com"])


def has_explicit_spotdiff_phrase(text: str) -> bool:
    patterns = [
        r"\bspot\s+the\s+difference\b",
        r"\bfind\s+the\s+difference\b",
        r"\bspot\s+all\s+\d{1,2}\s+differences?\b",
        r"\bfind\s+all\s+\d{1,2}\s+differences?\b",
        r"\bspot\s+\d{1,2}\s+differences?\b",
        r"\bfind\s+\d{1,2}\s+differences?\b",
        r"\bcan\s+you\s+find\s+\d{1,2}\s+differences?\b",
    ]
    for pattern in patterns:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return True
    return False


def extract_urls_from_html(html_text: str, base_url: str) -> list[str]:
    raw_urls = re.findall(r'href="([^"]+)"', html_text, flags=re.IGNORECASE)
    raw_urls.extend(re.findall(r"(https?://[^\s\"'<>]+)", html_text, flags=re.IGNORECASE))
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_urls:
        url = clean_url(raw)
        if not url:
            continue
        if "duckduckgo.com/l/?" in url:
            parsed = urllib.parse.urlparse(url)
            qs = urllib.parse.parse_qs(parsed.query)
            uddg = (qs.get("uddg") or [""])[0]
            if uddg:
                url = urllib.parse.unquote(uddg)
        elif url.startswith("/l/?uddg="):
            try:
                encoded = url.split("uddg=", 1)[1].split("&", 1)[0]
                url = urllib.parse.unquote(encoded)
            except Exception:
                continue
        if url.startswith("//"):
            url = "https:" + url
        if url.startswith("/"):
            url = urllib.parse.urljoin(base_url, url)
        if not re.match(r"^https?://", url, flags=re.IGNORECASE):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
    return out


def extract_image_urls_from_page_html(page_html: str, page_url: str) -> list[str]:
    urls: list[str] = []
    for pattern in [
        r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"',
        r'<meta[^>]+name="twitter:image"[^>]+content="([^"]+)"',
        r'<img[^>]+src="([^"]+)"',
    ]:
        for match in re.findall(pattern, page_html, flags=re.IGNORECASE):
            u = clean_url(match)
            if not u:
                continue
            u = urllib.parse.urljoin(page_url, u)
            if not u.startswith("http"):
                continue
            urls.append(u)

    filtered = []
    for u in urls:
        low = u.lower()
        if is_image_like_url(u):
            filtered.append(u)
            continue
        if re.search(r"\.(jpg|jpeg|png|webp|gif|avif)(\?|$)", low):
            filtered.append(u)
            continue
        if any(tok in low for tok in ["/wp-content/uploads/", "img", "image", "cdn"]):
            filtered.append(u)
    return unique_preserve(filtered)


def pick_puzzle_solution_image(
    image_urls: list[str],
) -> tuple[str | None, str | None]:
    if not image_urls:
        return None, None
    def score(url: str) -> int:
        parsed = urllib.parse.urlparse(url)
        low = (parsed.path + "?" + parsed.query).lower()
        s = 0
        has_positive_token = any(tok in low for tok in ["spot", "difference", "differences", "find", "puzzle", "illusion"])
        if has_positive_token:
            s += 4
        else:
            s -= 2
        if any(tok in low for tok in ["logo", "icon", "avatar", "banner", "sprite", "checkbox", "button", "favicon"]):
            s -= 8
        if re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", low):
            s += 1
        if low.endswith(".gif"):
            s -= 2
        return s

    ranked = sorted(image_urls, key=score, reverse=True)
    best = ranked[0]
    if score(best) <= 0:
        return None, None

    solution_candidates = [
        u
        for u in ranked
        if re.search(r"(solution|answer|solved|answers|ans)", u, flags=re.IGNORECASE)
    ]
    puzzle_candidates = [
        u
        for u in ranked
        if not re.search(r"(solution|answer|solved|answers|ans|logo|icon|avatar)", u, flags=re.IGNORECASE)
    ]
    puzzle = puzzle_candidates[0] if puzzle_candidates else best
    solution = solution_candidates[0] if solution_candidates else None
    return puzzle, solution


def page_looks_like_spotdiff(page_url: str, page_html: str) -> bool:
    text = re.sub(r"<[^>]+>", " ", page_html)
    text = html.unescape(text)
    low = (page_url + "\n" + text).lower()
    if "difference between" in low:
        return False
    if any(tok in low for tok in ["optical illusion", "hidden object"]):
        return False
    if has_explicit_spotdiff_phrase(low):
        return True
    fallback_tokens = [
        "find differences",
        "spot differences",
        "find 3 differences",
        "find 5 differences",
    ]
    return any(tok in low for tok in fallback_tokens)


def scrape_websearch(
    cfg: Config,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    blocked_domains = {
        "duckduckgo.com",
        "lite.duckduckgo.com",
        "bing.com",
        "r.bing.com",
        "msn.com",
        "google.com",
        "yahoo.com",
        "youtube.com",
        "facebook.com",
        "instagram.com",
        "tiktok.com",
    }
    records: list[dict[str, object]] = []
    seen_pages: set[str] = set()

    for query in cfg.web_queries:
        if len(records) >= cfg.max_items_per_source:
            break
        q = urllib.parse.quote_plus(query)
        search_urls = [
            f"https://lite.duckduckgo.com/lite/?q={q}",
            f"https://duckduckgo.com/html/?q={q}",
            f"https://www.bing.com/search?q={q}",
        ]

        candidate_pages: list[str] = []
        seen_candidates: set[str] = set()
        for search_url in search_urls:
            try:
                search_html = fetch_text(search_url, context=context, timeout=cfg.timeout)
            except Exception:
                continue
            for url in extract_urls_from_html(search_html, search_url):
                domain = normalize_domain(url)
                if not domain or domain in blocked_domains:
                    continue
                if url in seen_candidates:
                    continue
                seen_candidates.add(url)
                candidate_pages.append(url)
                if len(candidate_pages) >= cfg.web_max_pages_per_query:
                    break
            if len(candidate_pages) >= cfg.web_max_pages_per_query:
                break

        for page_url in candidate_pages:
            if len(records) >= cfg.max_items_per_source:
                break
            if page_url in seen_pages:
                continue
            try:
                page_html = fetch_text(page_url, context=context, timeout=cfg.timeout)
            except Exception:
                continue
            base_domain = normalize_domain(page_url)
            sub_links: list[str] = []
            for link in extract_urls_from_html(page_html, page_url):
                if normalize_domain(link) != base_domain:
                    continue
                if not re.search(r"(spot|find|difference|puzzle|illusion|hidden|brain|teaser)", link, flags=re.IGNORECASE):
                    continue
                if link == page_url:
                    continue
                sub_links.append(link)
                if len(sub_links) >= cfg.web_follow_links_per_page:
                    break

            targets: list[tuple[str, str | None]] = [(page_url, page_html)]
            targets.extend([(u, None) for u in sub_links])

            for target_url, prefetched_html in targets:
                if len(records) >= cfg.max_items_per_source:
                    break
                if target_url in seen_pages:
                    continue
                seen_pages.add(target_url)
                html_text = prefetched_html
                if html_text is None:
                    try:
                        html_text = fetch_text(target_url, context=context, timeout=cfg.timeout)
                    except Exception:
                        continue
                if not page_looks_like_spotdiff(target_url, html_text):
                    continue

                title_match = re.search(r"<title>(.*?)</title>", html_text, flags=re.IGNORECASE | re.DOTALL)
                title = html.unescape(title_match.group(1)).strip() if title_match else ""
                text_blob = re.sub(r"<[^>]+>", " ", html_text)
                text_blob = html.unescape(text_blob)
                image_urls = extract_image_urls_from_page_html(html_text, target_url)
                puzzle_url, solution_url = pick_puzzle_solution_image(image_urls)
                if not puzzle_url:
                    continue

                num_diff, evidence = extract_num_differences("\n".join([title, text_blob]))
                item_id = page_slug(target_url)
                record: dict[str, object] = {
                    "id": item_id,
                    "source": "websearch",
                    "source_page_url": target_url,
                    "source_domain": normalize_domain(target_url),
                    "title": title or None,
                    "puzzle_image_url": puzzle_url,
                    "solution_image_url": solution_url,
                    "num_differences": num_diff,
                    "count_confidence": "high" if num_diff is not None else "unknown",
                    "count_evidence": evidence,
                    "answer_format": "image_pair_or_single_from_page",
                    "search_query": query,
                    "image_urls": image_urls[:10],
                    "collection_method": "search_engine_page_scrape",
                }

                if cfg.download:
                    out_dir = cfg.output_dir / "files" / "websearch" / item_id
                    out_dir.mkdir(parents=True, exist_ok=True)
                    puzzle_ext = guess_ext_from_url(puzzle_url, default_ext=".jpg")
                    puzzle_path = out_dir / f"puzzle{puzzle_ext}"
                    try:
                        pdata = fetch_binary(puzzle_url, context=context, timeout=cfg.timeout)
                        safe_write_bytes(puzzle_path, pdata)
                        record["puzzle_image_local_path"] = str(puzzle_path.resolve())
                    except Exception:
                        pass
                    if solution_url:
                        sol_ext = guess_ext_from_url(solution_url, default_ext=".jpg")
                        sol_path = out_dir / f"solution{sol_ext}"
                        try:
                            sdata = fetch_binary(solution_url, context=context, timeout=cfg.timeout)
                            safe_write_bytes(sol_path, sdata)
                            record["solution_image_local_path"] = str(sol_path.resolve())
                        except Exception:
                            pass

                records.append(record)

    return records


def extract_reddit_image_urls(post: dict[str, object]) -> list[str]:
    urls: list[str] = []

    for key in ("url_overridden_by_dest", "url", "thumbnail"):
        val = post.get(key)
        if isinstance(val, str) and val.startswith("http"):
            urls.append(normalize_reddit_url(val))

    media_metadata = post.get("media_metadata")
    if isinstance(media_metadata, dict):
        for value in media_metadata.values():
            if not isinstance(value, dict):
                continue
            source = value.get("s")
            if isinstance(source, dict):
                src_url = source.get("u")
                if isinstance(src_url, str):
                    urls.append(normalize_reddit_url(src_url))
            previews = value.get("p")
            if isinstance(previews, list) and previews:
                best = previews[-1]
                if isinstance(best, dict):
                    prev_url = best.get("u")
                    if isinstance(prev_url, str):
                        urls.append(normalize_reddit_url(prev_url))

    preview = post.get("preview")
    if isinstance(preview, dict):
        images = preview.get("images")
        if isinstance(images, list):
            for image in images:
                if not isinstance(image, dict):
                    continue
                source = image.get("source")
                if isinstance(source, dict):
                    src_url = source.get("url")
                    if isinstance(src_url, str):
                        urls.append(normalize_reddit_url(src_url))

    filtered = [u for u in urls if u.startswith("http") and is_image_like_url(u)]
    unique_urls = unique_preserve(filtered)
    out: list[str] = []
    seen_keys: set[str] = set()
    for url in unique_urls:
        key = image_canonical_key(url)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        out.append(url)
    return out


def build_reddit_search_url(query: str, size: int, before: int | None) -> str:
    params: dict[str, str] = {
        "q": query,
        "size": str(size),
        "sort": "desc",
        "sort_type": "created_utc",
    }
    if before is not None:
        params["before"] = str(before)
    return "https://api.pullpush.io/reddit/search/submission/?" + urllib.parse.urlencode(params)


def scrape_reddit_pullpush(
    cfg: Config,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    seen_post_ids: set[str] = set()

    for query in cfg.reddit_queries:
        if len(records) >= cfg.max_items_per_source:
            break

        before: int | None = None
        for _page in range(cfg.reddit_max_pages_per_query):
            if len(records) >= cfg.max_items_per_source:
                break

            api_url = build_reddit_search_url(query=query, size=25, before=before)
            try:
                payload_text = fetch_text(api_url, context=context, timeout=cfg.timeout)
                payload = json.loads(payload_text)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                break

            rows = payload.get("data")
            if not isinstance(rows, list) or not rows:
                break

            oldest_seen: int | None = None
            for row in rows:
                if not isinstance(row, dict):
                    continue

                post_id = str(row.get("id", "")).strip()
                if not post_id or post_id in seen_post_ids:
                    continue
                seen_post_ids.add(post_id)

                title = str(row.get("title") or "").strip()
                selftext = str(row.get("selftext") or "").strip()
                permalink = str(row.get("permalink") or "").strip()
                src_url = str(row.get("url_overridden_by_dest") or row.get("url") or "").strip()
                subreddit = str(row.get("subreddit") or "").strip()
                combined = "\n".join([title, selftext, src_url, subreddit])
                if "difference" not in combined.lower():
                    continue

                image_urls = extract_reddit_image_urls(row)
                if not image_urls:
                    continue

                puzzle_url = image_urls[0]
                solution_url: str | None = None
                solution_confidence = "none"
                for candidate_url in image_urls[1:]:
                    if re.search(r"(solution|answer|solved|answers|ans)", candidate_url, flags=re.IGNORECASE):
                        solution_url = candidate_url
                        solution_confidence = "medium"
                        break
                if not solution_url and len(image_urls) >= 2:
                    # Heuristic: gallery posts often place solved image after puzzle.
                    solution_url = image_urls[1]
                    solution_confidence = "low"

                num_diff, evidence = extract_num_differences(combined)
                source_page_url = (
                    f"https://www.reddit.com{permalink}" if permalink.startswith("/") else src_url
                )
                if not source_page_url:
                    source_page_url = f"https://www.reddit.com/comments/{post_id}/"

                record: dict[str, object] = {
                    "id": f"t3_{post_id}",
                    "source": "reddit_pullpush",
                    "source_page_url": source_page_url,
                    "title": title,
                    "subreddit": subreddit,
                    "post_url": src_url,
                    "puzzle_image_url": puzzle_url,
                    "image_urls": image_urls[:10],
                    "num_differences": num_diff,
                    "count_confidence": "high" if num_diff is not None else "unknown",
                    "count_evidence": evidence,
                    "answer_format": (
                        "gallery_pair_inferred_order"
                        if solution_url
                        else "single_or_gallery_images_no_structured_text"
                    ),
                    "solution_selection_confidence": solution_confidence if solution_url else "none",
                    "search_query": query,
                    "terms_url": "https://www.redditinc.com/policies/data-api-terms",
                    "collection_method": "pullpush",
                }
                if solution_url:
                    record["solution_image_url"] = solution_url

                if cfg.download:
                    out_dir = cfg.output_dir / "files" / "reddit_pullpush" / f"t3_{post_id}"
                    local_paths: list[str] = []
                    local_path_by_url: dict[str, str] = {}
                    for idx, image_url in enumerate(image_urls[:6], start=1):
                        ext = guess_ext_from_url(image_url, default_ext=".jpg")
                        out_path = out_dir / f"image_{idx}{ext}"
                        try:
                            image_data = fetch_binary(image_url, context=context, timeout=cfg.timeout)
                            safe_write_bytes(out_path, image_data)
                            local_abs = str(out_path.resolve())
                            local_paths.append(local_abs)
                            local_path_by_url[image_url] = local_abs
                        except (urllib.error.URLError, TimeoutError):
                            continue
                    if local_paths:
                        record["image_local_paths"] = local_paths
                    if puzzle_url in local_path_by_url:
                        record["puzzle_image_local_path"] = local_path_by_url[puzzle_url]
                    elif local_paths:
                        record["puzzle_image_local_path"] = local_paths[0]
                    if solution_url and solution_url in local_path_by_url:
                        record["solution_image_local_path"] = local_path_by_url[solution_url]

                records.append(record)
                if len(records) >= cfg.max_items_per_source:
                    break

                created_raw = row.get("created_utc")
                if isinstance(created_raw, (int, float)):
                    created_utc = int(created_raw)
                    if oldest_seen is None or created_utc < oldest_seen:
                        oldest_seen = created_utc

            if oldest_seen is None:
                break
            before = oldest_seen - 1
            if before <= 0:
                break

    return records


def build_pinterest_jina_search_url(query: str) -> str:
    encoded_q = urllib.parse.quote(query, safe="")
    return f"https://r.jina.ai/http://www.pinterest.com/search/pins/?q={encoded_q}"


def parse_pinterest_jina_page(markdown_text: str) -> list[dict[str, str]]:
    title_by_pin: dict[str, str] = {}
    for raw_title, raw_pin in re.findall(
        r"\[([^\]]+)\]\((https://www\.pinterest\.com/pin/\d+/?[^\)]*)\)",
        markdown_text,
        flags=re.IGNORECASE,
    ):
        title = raw_title.strip()
        pin_url = normalize_pinterest_pin_url(raw_pin)
        if not title or title.startswith("http") or title.lower().startswith("image "):
            continue
        if "i.pinimg.com" in title:
            continue
        title_by_pin[pin_url] = title

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    pair_pattern = re.compile(
        r"\[\!\[([^\]]*)\]\((https://i\.pinimg\.com/[^\)]+)\)\]\((https://www\.pinterest\.com/pin/\d+/?[^\)]*)\)",
        flags=re.IGNORECASE,
    )
    for raw_alt, raw_img, raw_pin in pair_pattern.findall(markdown_text):
        pin_url = normalize_pinterest_pin_url(raw_pin)
        image_url = raw_img.strip()
        key = f"{pin_url}|{image_url}"
        if key in seen:
            continue
        seen.add(key)

        alt = re.sub(r"^\s*Image\s+\d+:\s*", "", raw_alt.strip(), flags=re.IGNORECASE)
        title = title_by_pin.get(pin_url) or alt
        out.append(
            {
                "pin_url": pin_url,
                "image_url": image_url,
                "title": title,
                "alt_text": alt,
            }
        )

    return out


def scrape_pinterest_jina(
    cfg: Config,
    context: ssl.SSLContext | None,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    seen_pin_urls: set[str] = set()

    for query in cfg.pinterest_queries:
        if len(records) >= cfg.max_items_per_source:
            break

        search_url = build_pinterest_jina_search_url(query)
        try:
            # r.jina.ai can reject some detailed browser UA strings with 403.
            markdown_text = fetch_text(
                search_url,
                context=context,
                timeout=cfg.timeout,
                extra_headers={"User-Agent": "Mozilla/5.0"},
            )
        except (urllib.error.URLError, TimeoutError):
            continue

        for row in parse_pinterest_jina_page(markdown_text):
            if len(records) >= cfg.max_items_per_source:
                break

            pin_url = row["pin_url"]
            if pin_url in seen_pin_urls:
                continue
            seen_pin_urls.add(pin_url)

            title = row.get("title", "").strip()
            alt_text = row.get("alt_text", "").strip()
            combined = "\n".join([title, alt_text, query])
            if not has_explicit_spotdiff_phrase(combined):
                continue

            num_diff, evidence = extract_num_differences(combined)
            pin_match = re.search(r"/pin/(\d+)/?", pin_url)
            item_id = f"pin_{pin_match.group(1)}" if pin_match else source_slug(pin_url)

            record: dict[str, object] = {
                "id": item_id,
                "source": "pinterest_jina",
                "source_page_url": pin_url,
                "title": title or None,
                "puzzle_image_url": row["image_url"],
                "num_differences": num_diff,
                "count_confidence": "high" if num_diff is not None else "unknown",
                "count_evidence": evidence,
                "answer_format": "single_image_pin",
                "search_query": query,
                "terms_url": "https://policy.pinterest.com/terms-of-service",
                "collection_method": "r.jina.ai_search_mirror",
            }

            if cfg.download:
                out_dir = cfg.output_dir / "files" / "pinterest_jina" / item_id
                ext = guess_ext_from_url(row["image_url"], default_ext=".jpg")
                out_path = out_dir / f"puzzle{ext}"
                try:
                    image_data = fetch_binary(row["image_url"], context=context, timeout=cfg.timeout)
                    safe_write_bytes(out_path, image_data)
                    record["puzzle_image_local_path"] = str(out_path.resolve())
                except (urllib.error.URLError, TimeoutError):
                    pass

            records.append(record)

    return records


def run(cfg: Config) -> list[dict[str, object]]:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    context = make_ssl_context(cfg.insecure)

    all_records: list[dict[str, object]] = []
    if "reddit" in cfg.sources:
        all_records.extend(scrape_reddit_pullpush(cfg, context))
    if "pinterest" in cfg.sources:
        all_records.extend(scrape_pinterest_jina(cfg, context))
    if "websearch" in cfg.sources:
        all_records.extend(scrape_websearch(cfg, context))

    deduped: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    seen_puzzle_urls: set[str] = set()
    for rec in all_records:
        key = (str(rec.get("source", "")), str(rec.get("source_page_url", "")))
        if key in seen:
            continue
        puzzle_url = str(rec.get("puzzle_image_url", "")).strip()
        if puzzle_url and puzzle_url in seen_puzzle_urls:
            continue
        seen.add(key)
        if puzzle_url:
            seen_puzzle_urls.add(puzzle_url)
        deduped.append(rec)

    out_json = cfg.output_dir / "metadata.json"
    out_jsonl = cfg.output_dir / "metadata.jsonl"
    out_json.write_text(json.dumps(deduped, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in deduped:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return deduped


def parse_csv(raw: str) -> tuple[str, ...]:
    return tuple([s.strip() for s in raw.split(",") if s.strip()])


def load_queries_file(path: Path | None) -> list[str]:
    if not path:
        return []
    if not path.exists():
        raise SystemExit(f"queries file not found: {path}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[str] = []
    for line in lines:
        q = line.strip()
        if not q or q.startswith("#"):
            continue
        out.append(q)
    return out


def load_domains_file(path: Path | None) -> list[str]:
    if not path:
        return []
    if not path.exists():
        raise SystemExit(f"domains file not found: {path}")

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[str] = []
    for line in lines:
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue

        first = raw.split(",", 1)[0].strip().strip('"').strip("'")
        if not first or first.lower() == "domain":
            continue

        if first.startswith("http://") or first.startswith("https://"):
            domain = normalize_domain(first)
        else:
            domain = normalize_domain("https://" + first)
        if domain:
            out.append(domain)
    return unique_preserve(out)


def build_web_queries(
    base_queries: tuple[str, ...],
    queries_file: Path | None,
    domains_file: Path | None,
    max_domain_queries: int,
) -> tuple[str, ...]:
    queries: list[str] = list(base_queries)
    queries.extend(load_queries_file(queries_file))

    domains = load_domains_file(domains_file)
    if max_domain_queries > 0:
        domains = domains[:max_domain_queries]
    for domain in domains:
        queries.append(f"site:{domain} spot the difference puzzle with answers")
        queries.append(f"site:{domain} find the difference puzzle solution")

    return tuple(unique_preserve([q for q in queries if q.strip()]))


def parse_sources(raw_sources: str) -> tuple[str, ...]:
    supported = {"reddit", "pinterest", "websearch"}
    selected = [s.strip().lower() for s in raw_sources.split(",") if s.strip()]
    if not selected:
        return ("reddit", "pinterest")
    invalid = [s for s in selected if s not in supported]
    if invalid:
        raise SystemExit(f"Unsupported source(s): {', '.join(invalid)}")
    out: list[str] = []
    seen: set[str] = set()
    for src in selected:
        if src in seen:
            continue
        seen.add(src)
        out.append(src)
    return tuple(out)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scrape social spot-the-difference image sources")
    p.add_argument("--output-dir", type=Path, default=Path("output_social_spotdiff"))
    p.add_argument("--download", action="store_true", help="Download images locally")
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument("--timeout", type=int, default=20, help="Network timeout per request")
    p.add_argument(
        "--max-items-per-source",
        type=int,
        default=500,
        help="Maximum records per source",
    )
    p.add_argument(
        "--reddit-max-pages-per-query",
        type=int,
        default=8,
        help="Pagination depth for PullPush query crawling",
    )
    p.add_argument(
        "--sources",
        type=str,
        default="reddit,pinterest,websearch",
        help="Comma-separated sources: reddit,pinterest,websearch",
    )
    p.add_argument(
        "--reddit-queries",
        type=str,
        default="spot the difference puzzle,find the difference puzzle,spot 5 differences",
        help="Comma-separated search queries for Reddit",
    )
    p.add_argument(
        "--pinterest-queries",
        type=str,
        default="spot the difference,find the difference puzzle,challenging find the difference",
        help="Comma-separated search queries for Pinterest",
    )
    p.add_argument(
        "--web-queries",
        type=str,
        default=(
            "spot the difference puzzle,find the difference puzzle,spot 5 differences,"
            "challenging find the difference,spot the difference printable with answers"
        ),
        help="Comma-separated web search queries for multi-domain page scraping",
    )
    p.add_argument(
        "--web-queries-file",
        type=Path,
        default=None,
        help="Optional text file with one web search query per line",
    )
    p.add_argument(
        "--web-domains-file",
        type=Path,
        default=None,
        help="Optional text/CSV file of domains to expand into site: queries",
    )
    p.add_argument(
        "--web-max-domain-queries",
        type=int,
        default=0,
        help="If >0, limit number of domains loaded from --web-domains-file",
    )
    p.add_argument(
        "--web-max-pages-per-query",
        type=int,
        default=80,
        help="Maximum candidate pages to fetch per web query",
    )
    p.add_argument(
        "--web-follow-links-per-page",
        type=int,
        default=4,
        help="Internal spotdiff-like links to follow per candidate page",
    )
    return p


def main() -> int:
    args = build_parser().parse_args()
    web_queries = build_web_queries(
        base_queries=parse_csv(args.web_queries),
        queries_file=args.web_queries_file,
        domains_file=args.web_domains_file,
        max_domain_queries=int(args.web_max_domain_queries),
    )
    cfg = Config(
        output_dir=args.output_dir,
        download=bool(args.download),
        insecure=bool(args.insecure),
        timeout=int(args.timeout),
        max_items_per_source=int(args.max_items_per_source),
        reddit_max_pages_per_query=int(args.reddit_max_pages_per_query),
        sources=parse_sources(args.sources),
        reddit_queries=parse_csv(args.reddit_queries),
        pinterest_queries=parse_csv(args.pinterest_queries),
        web_queries=web_queries,
        web_max_pages_per_query=int(args.web_max_pages_per_query),
        web_follow_links_per_page=int(args.web_follow_links_per_page),
    )
    records = run(cfg)
    print(f"saved {len(records)} records")
    print(f"sources:        {', '.join(cfg.sources)}")
    print(f"web_queries:    {len(cfg.web_queries)}")
    print(f"metadata json:  {(cfg.output_dir / 'metadata.json').resolve()}")
    print(f"metadata jsonl: {(cfg.output_dir / 'metadata.jsonl').resolve()}")
    if cfg.download:
        print(f"files dir:      {(cfg.output_dir / 'files').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
