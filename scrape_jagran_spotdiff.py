#!/usr/bin/env python3
"""Scrape Jagran spot-the-difference pages (visual-answer format).

Approach:
- Crawl Jagran sitemaps (including monthly feeds) to collect candidate article URLs.
- Keep only pages that look like spot/find-difference puzzles.
- Extract puzzle image + solved image (if available) from page JSON/HTML.
- Save normalized metadata as JSON + JSONL.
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

SUPPORTED_IMAGE_HOSTS = (
    "img.jagranjosh.com",
    "www.jagranimages.com",
)

SEED_SITEMAPS = [
    "https://www.jagranjosh.com/daily-sitemap.xml",
    "https://www.jagranjosh.com/newsitemap-general-knowledge-english.xml",
    "https://www.jagranjosh.com/newsitemap-articles-english.xml",
    # This is a sitemap index of monthly feeds and has deep history.
    "https://www.jagranjosh.com/general-knowledge-hindi.xml",
]


@dataclass
class Config:
    output_dir: Path
    download: bool
    insecure: bool
    timeout: int
    max_sitemaps: int
    max_article_urls: int
    page_start: int
    max_pages: int
    include_hindi: bool
    candidate_urls_file: Path | None


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(url: str, context: ssl.SSLContext | None, timeout: int) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_binary(url: str, context: ssl.SSLContext | None, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read()


def extract_locs(xml_text: str) -> list[str]:
    return re.findall(r"<loc>([^<]+)</loc>", xml_text, flags=re.IGNORECASE)


def clean_url(url: str) -> str:
    u = html.unescape(url).strip()
    u = u.replace("\\u0026", "&")
    u = u.rstrip('\\"',)
    u = u.rstrip('",.)]}')
    return u


def normalize_image_download_url(url: str) -> str:
    # Some Jagran image URLs include spaces in path segments.
    parsed = urllib.parse.urlparse(url)
    safe_path = urllib.parse.quote(parsed.path, safe="/%:@()+,;=-_.~")
    safe_query = urllib.parse.quote_plus(parsed.query, safe="=&%:@()+,;/-_.~")
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, safe_path, "", safe_query, ""))


def is_supported_image_url(url: str) -> bool:
    try:
        netloc = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return False
    return any(host in netloc for host in SUPPORTED_IMAGE_HOSTS)


def recursive_strings(obj: object):
    if isinstance(obj, dict):
        for value in obj.values():
            yield from recursive_strings(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from recursive_strings(value)
    elif isinstance(obj, str):
        yield obj


def extract_num_differences(text: str) -> tuple[int | None, str | None]:
    patterns = [
        r"\bfind\s+(\d{1,2})\s+differences?\b",
        r"\bspot\s+(\d{1,2})\s+differences?\b",
        r"\b(\d{1,2})\s+differences?\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return int(match.group(1)), match.group(0)
    return None, None


def html_to_text(raw_html: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", raw_html))


def looks_like_spotdiff(page_url: str, title: str, body: str) -> bool:
    slug = urllib.parse.urlparse(page_url).path.lower()

    # Reject generic "difference(s) between X and Y" explainer pages.
    if re.search(r"differences?-between", slug):
        return False

    # Strong URL patterns for spot-the-difference puzzle pages only.
    strong_slug_patterns = [
        r"spot-the-difference",
        r"find-the-difference",
        r"(find|spot)-(?:\d{1,2}|three|four|five|six|seven|eight|nine|ten)-differences?",
        r"(find|spot)-[a-z0-9-]*differences?",
    ]
    if any(re.search(pat, slug, flags=re.IGNORECASE) for pat in strong_slug_patterns):
        return True

    text = (title + "\n" + body).lower()
    # Reject generic explainers unless they explicitly refer to puzzle imagery.
    if re.search(r"\bdifferences?\s+between\b", text) and not re.search(
        r"\b(picture|image|scene|quiz|challenge|seconds?)\b",
        text,
    ):
        return False

    if re.search(
        r"\b(spot|find)[\s-]+(the[\s-]+)?(\d{1,2}|three|four|five|six|seven|eight|nine|ten)?[\s-]*differences?\b",
        text,
        flags=re.IGNORECASE,
    ):
        return True
    if re.search(r"\b(spot\s+the\s+difference|find\s+the\s+difference)\b", text, flags=re.IGNORECASE):
        return True
    return False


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


def extract_img_urls_from_text(text: str) -> list[str]:
    host_re = r"(?:img\.jagranjosh\.com|www\.jagranimages\.com)"
    urls = re.findall(rf"https://{host_re}[^\s\"'<>]+", text, flags=re.IGNORECASE)
    # Escaped URLs commonly present inside JSON strings.
    for esc in re.findall(rf"https:\\\\/\\\\/{host_re}[^\"'\\s<>]+", text, flags=re.IGNORECASE):
        decoded = esc.replace("\\/", "/")
        urls.append(decoded)
    # Next.js optimized image URLs; decode the embedded source URL.
    for encoded in re.findall(r"/_next/image\?url=([^&\"'<>]+)", text, flags=re.IGNORECASE):
        try:
            decoded = urllib.parse.unquote(encoded)
        except Exception:
            continue
        if decoded.startswith("http") and is_supported_image_url(decoded):
            urls.append(decoded)

    out: list[str] = []
    seen: set[str] = set()
    for raw in urls:
        u = clean_url(raw)
        if not u or u in seen:
            continue
        seen.add(u)
        out.append(u)
    return out


def extract_story_body_html(next_data: dict[str, object] | None) -> str | None:
    if not next_data:
        return None
    page_props = next_data.get("props", {}).get("pageProps", {})
    if not isinstance(page_props, dict):
        return None

    # Jagran Josh pages.
    story_data = page_props.get("StoryData", {}).get("data", {})
    if isinstance(story_data, dict):
        for key in ("body", "content", "article_subbody", "schema_article_body", "summary"):
            value = story_data.get(key)
            if isinstance(value, str) and value.strip():
                return value

    # Dainik Jagran oddnews pages.
    article_detail = page_props.get("ARTICLE_DETAIL_DATA", {})
    if isinstance(article_detail, dict):
        body = article_detail.get("body")
        if isinstance(body, str) and body.strip():
            return body
    return None


def extract_story_body_image_urls(next_data: dict[str, object] | None, page_url: str) -> list[str]:
    content = extract_story_body_html(next_data)
    if not isinstance(content, str):
        return []

    raw_urls = re.findall(r'(?:data-src|src)="([^"]+)"', content, flags=re.IGNORECASE)
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_urls:
        u = clean_url(raw)
        if not u:
            continue
        u = urllib.parse.urljoin(page_url, u)
        if not u.startswith("http"):
            continue
        if not is_supported_image_url(u):
            continue
        if u in seen:
            continue
        seen.add(u)
        out.append(u)
    return out


def rank_image_url(url: str) -> tuple[int, int]:
    low = url.lower()
    ext_rank = 0
    if low.endswith(".jpg") or low.endswith(".jpeg"):
        ext_rank = 3
    elif low.endswith(".png"):
        ext_rank = 2
    elif low.endswith(".webp"):
        ext_rank = 1
    solution_rank = 1 if any(k in low for k in ["solved", "solution", "answer"]) else 0
    return (solution_rank, ext_rank)


def url_tokens(text: str) -> set[str]:
    raw = re.sub(r"[^a-z0-9]+", " ", text.lower()).split()
    stop = {
        "the",
        "and",
        "with",
        "from",
        "that",
        "this",
        "your",
        "have",
        "only",
        "can",
        "you",
        "are",
        "for",
        "into",
        "between",
        "seconds",
        "second",
        "difference",
        "differences",
        "spot",
        "find",
        "image",
        "images",
        "picture",
        "pictures",
        "challenge",
        "puzzle",
        "quiz",
    }
    return {tok for tok in raw if len(tok) >= 3 and tok not in stop and not tok.isdigit()}


def score_image_relevance(image_url: str, page_url: str, title: str) -> int:
    base = Path(urllib.parse.urlparse(image_url).path).name.lower()
    page_path = urllib.parse.urlparse(page_url).path.lower()
    page_tokens = url_tokens(page_path + " " + title.lower())
    image_tokens = url_tokens(base)
    overlap = len(page_tokens & image_tokens)
    score = overlap * 10
    low = image_url.lower()
    # Slight boost for obvious puzzle naming.
    if any(k in low for k in ["spot", "difference", "find"]):
        score += 2
    return score


def parse_image_date_parts(url: str) -> tuple[int, int, int] | None:
    path = urllib.parse.urlparse(url).path
    # Jagran images commonly use /images/YYYY/MM/DD/... paths.
    match = re.search(r"/images/(\d{4})/(\d{2})/(\d{2})/", path)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def extract_trailing_number(url: str) -> int | None:
    name = Path(urllib.parse.urlparse(url).path).name
    match = re.search(r"-(\d{8,})\.(?:jpg|jpeg|png|webp)$", name, flags=re.IGNORECASE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def stem_tokens(url: str) -> set[str]:
    name = Path(urllib.parse.urlparse(url).path).stem.lower()
    name = re.sub(r"-\d{8,}$", "", name)
    tokens = re.split(r"[^a-z0-9]+", name)
    stop = {
        "answer",
        "answers",
        "solution",
        "solved",
        "with",
        "the",
        "a",
        "an",
        "and",
        "img",
        "image",
        "article",
        "template",
    }
    return {t for t in tokens if t and t not in stop and len(t) > 1}


def is_thumb_variant(url: str) -> bool:
    low = url.lower()
    return low.endswith("_m.webp") or low.endswith("_t.webp")


def score_solution_candidate(url: str, page_url: str, title: str) -> int:
    low = url.lower()
    score = score_image_relevance(url, page_url, title)
    if "/template/image/" in low:
        score += 40
    if re.search(
        r"(spot[-_]?the[-_]?differences?[-_](answer|solution|soution)|differences?[-_](answer|solution|soution))",
        low,
    ):
        score += 40
    if "with-answer" in low or "with-answers" in low:
        # "with-answer" article cards are often generic related-story images.
        score -= 25
    if is_thumb_variant(url):
        score -= 15
    if low.endswith(".jpg") or low.endswith(".jpeg"):
        score += 4
    return score


def is_solution_marker_url(url: str) -> bool:
    low = url.lower()
    return bool(
        re.search(
            r"(solved|solution|soution|answer|answers|(?:^|[-_/])sol(?:[-_.]|$))",
            low,
        )
    )


def score_puzzle_candidate_for_solution(
    puzzle_url: str,
    solution_url: str,
    page_url: str,
    title: str,
) -> int:
    low = puzzle_url.lower()
    score = score_image_relevance(puzzle_url, page_url, title)
    if is_thumb_variant(puzzle_url):
        score -= 15
    if "answer" in low or "solution" in low or "solved" in low:
        score -= 50

    p_date = parse_image_date_parts(puzzle_url)
    s_date = parse_image_date_parts(solution_url)
    if p_date and s_date:
        if p_date == s_date:
            score += 50
        elif p_date[0] == s_date[0] and p_date[1] == s_date[1]:
            score += 25
        elif abs(p_date[0] - s_date[0]) >= 2:
            score -= 30

    p_num = extract_trailing_number(puzzle_url)
    s_num = extract_trailing_number(solution_url)
    if p_num is not None and s_num is not None:
        diff = abs(p_num - s_num)
        if diff <= 5_000_000:
            score += 45
        elif diff <= 20_000_000:
            score += 20

    p_tokens = stem_tokens(puzzle_url)
    s_tokens = stem_tokens(solution_url)
    if p_tokens and s_tokens:
        overlap = len(p_tokens & s_tokens)
        score += overlap * 12

    if "/template/image/" in low and "/template/image/" in solution_url.lower():
        score += 20
    return score


def pick_puzzle_solution(urls: list[str], page_url: str, title: str) -> tuple[str | None, str | None, list[str]]:
    # Keep likely puzzle assets.
    filtered = [
        u
        for u in urls
        if re.search(
            r"(spot|difference|differences|find|puzzle|illusion|hidden|teaser|brain)",
            u,
            flags=re.IGNORECASE,
        )
        or is_solution_marker_url(u)
    ]
    if not filtered:
        # Fallback: keep valid image-looking URLs and rank by URL/title overlap.
        filtered = [u for u in urls if re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", u, flags=re.IGNORECASE)]
        if not filtered:
            return None, None, []

    puzzle_candidates = [u for u in filtered if not is_solution_marker_url(u)]
    solution_candidates = [u for u in filtered if is_solution_marker_url(u)]

    puzzle = None
    solution = None
    if puzzle_candidates:
        puzzle = sorted(
            puzzle_candidates,
            key=lambda u: (
                score_image_relevance(u, page_url, title) - (15 if is_thumb_variant(u) else 0),
                rank_image_url(u),
            ),
            reverse=True,
        )[0]
    if solution_candidates:
        solution = sorted(
            solution_candidates,
            key=lambda u: (score_solution_candidate(u, page_url, title), rank_image_url(u)),
            reverse=True,
        )[0]

    # If a solution exists, pick the puzzle image that best pairs with it.
    if solution and puzzle_candidates:
        puzzle = sorted(
            puzzle_candidates,
            key=lambda u: score_puzzle_candidate_for_solution(u, solution, page_url, title),
            reverse=True,
        )[0]

    # Some pages use neutral filenames (for example, screenshot-*.jpg) for the
    # answer image. Infer a paired solution only when the pair quality is high.
    if puzzle and solution is None:
        remaining = [u for u in filtered if u != puzzle]
        if remaining:
            inferred = sorted(
                remaining,
                key=lambda u: (
                    score_puzzle_candidate_for_solution(puzzle, u, page_url, title),
                    extract_trailing_number(u) or -1,
                    rank_image_url(u),
                ),
                reverse=True,
            )[0]
            inferred_score = score_puzzle_candidate_for_solution(puzzle, inferred, page_url, title)
            if inferred_score >= 70:
                solution = inferred

    if puzzle is None:
        puzzle = sorted(
            filtered,
            key=lambda u: (
                score_image_relevance(u, page_url, title) - (15 if is_thumb_variant(u) else 0),
                rank_image_url(u),
            ),
            reverse=True,
        )[0]

    return puzzle, solution, filtered


def slug_from_url(url: str) -> str:
    path = urllib.parse.urlparse(url).path.strip("/")
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", path).strip("-")


def collect_candidate_article_urls(cfg: Config, context: ssl.SSLContext | None) -> list[str]:
    queue: list[str] = []
    for seed in SEED_SITEMAPS:
        if (not cfg.include_hindi) and seed.endswith("general-knowledge-hindi.xml"):
            continue
        queue.append(seed)

    visited_sitemaps: set[str] = set()
    article_urls: list[str] = []
    seen_article: set[str] = set()

    while queue and len(visited_sitemaps) < cfg.max_sitemaps and len(article_urls) < cfg.max_article_urls:
        sitemap_url = queue.pop(0)
        if sitemap_url in visited_sitemaps:
            continue
        visited_sitemaps.add(sitemap_url)

        try:
            xml_text = fetch_text(sitemap_url, context=context, timeout=cfg.timeout)
        except Exception:
            continue

        for loc in extract_locs(xml_text):
            loc = clean_url(loc)
            if not loc.startswith("https://www.jagranjosh.com/"):
                continue

            # Nested sitemap.
            if loc.endswith(".xml") or loc.endswith(".xml.gz"):
                if len(visited_sitemaps) + len(queue) >= cfg.max_sitemaps:
                    continue
                queue.append(loc)
                continue

            # Keep article-like pages first; later we classify strictly by page text.
            if "/general-knowledge/" not in loc and "/articles/" not in loc:
                continue
            low_loc = loc.lower()
            if re.search(r"differences?-between", low_loc):
                continue
            # Candidate prefilter for spot/find-differences pages only.
            if "difference" not in low_loc:
                continue
            if "spot" not in low_loc and "find" not in low_loc:
                continue
            if not re.search(r"(spot|find)[-a-z0-9]*differences?|spot-the-difference|find-the-difference", low_loc):
                continue
            if loc in seen_article:
                continue
            seen_article.add(loc)
            article_urls.append(loc)
            if len(article_urls) >= cfg.max_article_urls:
                break

    return article_urls


def save_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def run(cfg: Config) -> list[dict[str, object]]:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    context = make_ssl_context(cfg.insecure)

    candidate_urls: list[str]
    if cfg.candidate_urls_file and cfg.candidate_urls_file.exists():
        lines = cfg.candidate_urls_file.read_text(encoding="utf-8", errors="replace").splitlines()
        candidate_urls = [clean_url(line) for line in lines if clean_url(line).startswith("https://")]
        # Stable dedupe from file input.
        seen_urls: set[str] = set()
        candidate_urls = [u for u in candidate_urls if not (u in seen_urls or seen_urls.add(u))]
    else:
        candidate_urls = collect_candidate_article_urls(cfg, context)
    records: list[dict[str, object]] = []
    candidate_slice = candidate_urls[cfg.page_start : cfg.page_start + cfg.max_pages]
    print(f"candidate_urls_total: {len(candidate_urls)}")
    print(f"processing_slice:     start={cfg.page_start}, count={len(candidate_slice)}")

    for idx, page_url in enumerate(candidate_slice, start=1):
        if idx % 25 == 0:
            print(f"processed {idx}/{len(candidate_slice)} pages, kept {len(records)}")
        try:
            html_text = fetch_text(page_url, context=context, timeout=cfg.timeout)
        except Exception:
            continue

        title_match = re.search(r"<title>(.*?)</title>", html_text, flags=re.IGNORECASE | re.DOTALL)
        html_title = html.unescape(title_match.group(1)).strip() if title_match else ""
        h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, flags=re.IGNORECASE | re.DOTALL)
        h1_text = html.unescape(re.sub(r"<[^>]+>", "", h1_match.group(1))).strip() if h1_match else ""
        title = h1_text or html_title

        next_data = extract_next_data(html_text)
        story_body_html = extract_story_body_html(next_data) or ""
        body_for_classification = html_to_text(story_body_html)[:500000]

        if not looks_like_spotdiff(page_url=page_url, title=title, body=body_for_classification):
            continue

        strings_blob = ""
        if next_data:
            strings_blob = "\n".join(recursive_strings(next_data))
        body_img_urls = extract_story_body_image_urls(next_data, page_url)
        img_urls = []
        # Prefer image URLs that appear in the actual story body.
        img_urls.extend(body_img_urls)
        img_urls.extend(extract_img_urls_from_text(html_text))
        if next_data:
            img_urls.extend(extract_img_urls_from_text(strings_blob))
        # Stable unique.
        seen: set[str] = set()
        unique_img_urls: list[str] = []
        for u in img_urls:
            if u in seen:
                continue
            seen.add(u)
            unique_img_urls.append(u)

        puzzle_url = None
        solution_url = None
        candidate_img_urls: list[str] = []

        # Dainik Jagran oddnews spot-difference pages commonly include exactly
        # two in-body images in order: puzzle first, solved-answer second.
        if "jagran.com/news/oddnews-" in page_url and len(body_img_urls) == 2:
            first, second = body_img_urls[0], body_img_urls[1]
            if first != second:
                puzzle_url = first
                solution_url = second
                candidate_img_urls = body_img_urls[:20]

        # First try selecting from story-body images only when it has enough
        # signal (at least two unique images). Some pages expose only one body
        # image even though the second image exists elsewhere in page JSON.
        body_unique_count = len(set(body_img_urls))
        use_body_pool = body_unique_count >= 2
        if use_body_pool and not puzzle_url:
            puzzle_url, solution_url, candidate_img_urls = pick_puzzle_solution(
                body_img_urls,
                page_url=page_url,
                title=title,
            )
            # Degenerate pick from body-only pool; retry using the broader pool.
            if puzzle_url and solution_url and puzzle_url == solution_url:
                puzzle_url = None
                solution_url = None
                candidate_img_urls = []

        # Fallback to the broader image pool when needed.
        if not puzzle_url:
            puzzle_url, solution_url, candidate_img_urls = pick_puzzle_solution(
                unique_img_urls,
                page_url=page_url,
                title=title,
            )
        if not puzzle_url:
            continue

        # Never keep duplicate puzzle/solution URLs.
        if solution_url and solution_url == puzzle_url:
            solution_url = None

        # Recovery fallback: some Jagran pages use "-sol" suffixes for marked
        # answers. If selection missed them, recover from body/global image pools.
        if not solution_url:
            marker_pool = [u for u in body_img_urls if u != puzzle_url and is_solution_marker_url(u)]
            if not marker_pool:
                marker_pool = [u for u in unique_img_urls if u != puzzle_url and is_solution_marker_url(u)]
            if marker_pool:
                solution_url = sorted(
                    marker_pool,
                    key=lambda u: (score_solution_candidate(u, page_url, title), rank_image_url(u)),
                    reverse=True,
                )[0]

        num_diff, evidence = extract_num_differences(title)
        if num_diff is None:
            num_diff, evidence = extract_num_differences(body_for_classification)
        item_id = slug_from_url(page_url)
        source_name = "jagranjosh" if "jagranjosh.com" in page_url else "jagran_oddnews"
        terms_url = (
            "https://www.jagranjosh.com/terms-and-conditions"
            if source_name == "jagranjosh"
            else "https://www.jagran.com"
        )
        record: dict[str, object] = {
            "id": item_id,
            "source": source_name,
            "source_page_url": page_url,
            "title": title,
            "puzzle_image_url": puzzle_url,
            "solution_image_url": solution_url,
            "num_differences": num_diff,
            "count_confidence": "high" if num_diff is not None else "unknown",
            "count_evidence": evidence,
            "answer_format": "visual_marked_solution_image" if solution_url else "single_puzzle_image",
            "terms_url": terms_url,
            "candidate_image_urls": candidate_img_urls[:20],
            "story_body_image_urls": body_img_urls[:20],
        }

        if cfg.download:
            out_dir = cfg.output_dir / "files" / source_name / item_id
            puzzle_ext = Path(urllib.parse.urlparse(puzzle_url).path).suffix.lower() or ".jpg"
            puzzle_path = out_dir / f"puzzle{puzzle_ext}"
            try:
                pdata = fetch_binary(
                    normalize_image_download_url(puzzle_url),
                    context=context,
                    timeout=cfg.timeout,
                )
                save_bytes(puzzle_path, pdata)
                record["puzzle_image_local_path"] = str(puzzle_path.resolve())
            except Exception:
                pass

            if solution_url:
                sol_ext = Path(urllib.parse.urlparse(solution_url).path).suffix.lower() or ".jpg"
                sol_path = out_dir / f"solution{sol_ext}"
                try:
                    sdata = fetch_binary(
                        normalize_image_download_url(solution_url),
                        context=context,
                        timeout=cfg.timeout,
                    )
                    save_bytes(sol_path, sdata)
                    record["solution_image_local_path"] = str(sol_path.resolve())
                except Exception:
                    pass

        records.append(record)

    # Dedup by source page.
    final: list[dict[str, object]] = []
    seen_pages: set[str] = set()
    for rec in records:
        page = str(rec.get("source_page_url", ""))
        if page in seen_pages:
            continue
        seen_pages.add(page)
        final.append(rec)

    out_json = cfg.output_dir / "metadata.json"
    out_jsonl = cfg.output_dir / "metadata.jsonl"
    out_json.write_text(json.dumps(final, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in final:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return final


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Scrape Jagran spot-the-difference pages")
    parser.add_argument("--output-dir", type=Path, default=Path("output_jagran_spotdiff"))
    parser.add_argument("--download", action="store_true", help="Download puzzle/solution images")
    parser.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    parser.add_argument("--timeout", type=int, default=20, help="Network timeout (seconds)")
    parser.add_argument("--max-sitemaps", type=int, default=600, help="Maximum sitemap links to process")
    parser.add_argument("--max-article-urls", type=int, default=4000, help="Maximum candidate article URLs")
    parser.add_argument("--page-start", type=int, default=0, help="Start offset in candidate article URL list")
    parser.add_argument("--max-pages", type=int, default=1000, help="Maximum article pages to fetch")
    parser.add_argument(
        "--candidate-urls-file",
        type=Path,
        default=None,
        help="Optional text file with one candidate page URL per line (bypasses sitemap crawling)",
    )
    parser.add_argument(
        "--no-hindi",
        action="store_true",
        help="Skip Hindi monthly sitemap index (faster, less complete)",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cfg = Config(
        output_dir=args.output_dir,
        download=bool(args.download),
        insecure=bool(args.insecure),
        timeout=int(args.timeout),
        max_sitemaps=int(args.max_sitemaps),
        max_article_urls=int(args.max_article_urls),
        page_start=int(args.page_start),
        max_pages=int(args.max_pages),
        include_hindi=not bool(args.no_hindi),
        candidate_urls_file=args.candidate_urls_file,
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
