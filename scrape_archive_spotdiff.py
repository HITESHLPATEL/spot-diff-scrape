#!/usr/bin/env python3
"""Scrape Internet Archive spot-the-difference books.

This adapter targets Internet Archive "texts" items and extracts puzzle/solution
page pairs from PDF books. It is designed for high-volume dataset expansion.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import ssl
import subprocess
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

DEFAULT_QUERY = (
    '(mediatype:texts) AND ('
    '(title:"spot the difference") OR (title:"find the difference") OR '
    '(subject:"spot the difference") OR (subject:"find the difference")'
    ")"
)


@dataclass
class Config:
    output_dir: Path
    download: bool
    insecure: bool
    timeout: int
    max_items: int
    max_pairs_per_item: int
    max_pages_per_pdf: int
    pdf_dpi: int
    search_query: str


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def fetch_text(url: str, context: ssl.SSLContext | None, timeout: int) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_json(url: str, context: ssl.SSLContext | None, timeout: int) -> dict[str, object]:
    raw = fetch_text(url, context=context, timeout=timeout)
    parsed = json.loads(raw)
    if isinstance(parsed, dict):
        return parsed
    return {}


def fetch_binary(url: str, context: ssl.SSLContext | None, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read()


def safe_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def has_spotdiff_signal(text: str) -> bool:
    if not text:
        return False
    return bool(
        re.search(r"\bspot[-\s]+the[-\s]+difference\b", text, flags=re.IGNORECASE)
        or re.search(r"\bfind[-\s]+the[-\s]+difference(s)?\b", text, flags=re.IGNORECASE)
        or re.search(r"\bspot[-\s]+differences?\b", text, flags=re.IGNORECASE)
        or re.search(r"\bfind[-\s]+differences?\b", text, flags=re.IGNORECASE)
        or re.search(r"\bspot[-\s]+\d{1,2}\s+differences?\b", text, flags=re.IGNORECASE)
        or re.search(r"\bfind[-\s]+\d{1,2}\s+differences?\b", text, flags=re.IGNORECASE)
    )


def is_archive_puzzle_book(
    title: str,
    subject_text: str,
    identifier: str,
) -> bool:
    title_low = (title or "").lower()
    subject_low = (subject_text or "").lower()
    ident_low = (identifier or "").lower()

    has_core_phrase = bool(
        re.search(r"\bspot[-\s]+the[-\s]+difference\b", title_low)
        or re.search(r"\bfind[-\s]+the[-\s]+difference(s)?\b", title_low)
        or re.search(r"\bspot[-\s]+differences?\b", title_low)
        or re.search(r"\bfind[-\s]+differences?\b", title_low)
        or re.search(r"\bspot[-\s]+\d{1,2}\s+differences?\b", title_low)
        or re.search(r"\bfind[-\s]+\d{1,2}\s+differences?\b", title_low)
    )
    if not has_core_phrase:
        return False

    # Filter out non-puzzle "difference of ..." scientific usages.
    if re.search(r"\bfind\s+the\s+difference\s+of\b", title_low):
        return False

    academic_noise = [
        "arxiv",
        "journal",
        "conference",
        "observations",
        "astronomical",
        "transactions",
        "gravity",
        "algorithm",
        "model",
        "analysis",
        "thesis",
        "paper",
        "galax",
        "differential",
        "equation",
        "physics",
        "chemistry",
        "mathematics",
    ]
    if any(tok in title_low for tok in academic_noise):
        return False
    if ident_low.startswith("arxiv-") or ident_low.startswith("jstor-"):
        return False

    puzzle_hints = [
        "puzzle",
        "book",
        "activity",
        "worksheet",
        "game",
        "kids",
        "children",
        "sticker",
        "challenge",
        "brain",
        "teaser",
    ]
    probe = f"{title_low}\n{subject_low}\n{ident_low}"
    return any(tok in probe for tok in puzzle_hints)


def extract_num_differences(text: str) -> tuple[int | None, str | None]:
    patterns = [
        r"\bfind\s+all\s+(\d{1,2})\s+differences?\b",
        r"\bspot\s+all\s+(\d{1,2})\s+differences?\b",
        r"\bfind\s+(\d{1,2})\s+differences?\b",
        r"\bspot\s+(\d{1,2})\s+differences?\b",
        r"\bcan\s+you\s+find\s+(\d{1,2})\s+differences?\b",
        r"\bthere\s+are\s+(\d{1,2})\s+differences?\b",
        r"\b(\d{1,2})\s+differences?\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            try:
                value = int(match.group(1))
            except ValueError:
                continue
            return value, match.group(0)
    return None, None


def archive_search(cfg: Config, context: ssl.SSLContext | None) -> list[dict[str, object]]:
    rows = 100
    page = 1
    out: list[dict[str, object]] = []

    while len(out) < cfg.max_items:
        params: list[tuple[str, str]] = [
            ("q", cfg.search_query),
            ("rows", str(rows)),
            ("page", str(page)),
            ("output", "json"),
            ("sort[]", "downloads desc"),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "year"),
            ("fl[]", "downloads"),
            ("fl[]", "subject"),
        ]
        query = urllib.parse.urlencode(params, doseq=True)
        url = f"https://archive.org/advancedsearch.php?{query}"
        try:
            payload = fetch_json(url, context=context, timeout=cfg.timeout)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            break

        response = payload.get("response")
        if not isinstance(response, dict):
            break
        docs = response.get("docs")
        if not isinstance(docs, list) or not docs:
            break

        for doc in docs:
            if not isinstance(doc, dict):
                continue
            identifier = str(doc.get("identifier", "")).strip()
            if not identifier:
                continue
            title = str(doc.get("title", "")).strip()
            subject_raw = doc.get("subject")
            subject_text = ""
            if isinstance(subject_raw, list):
                subject_text = " ".join([str(x) for x in subject_raw])
            elif isinstance(subject_raw, str):
                subject_text = subject_raw
            if not is_archive_puzzle_book(title, subject_text, identifier):
                continue
            out.append(doc)
            if len(out) >= cfg.max_items:
                break

        page += 1

    # Dedupe by identifier while preserving order.
    deduped: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    for row in out:
        identifier = str(row.get("identifier", "")).strip()
        if not identifier or identifier in seen_ids:
            continue
        seen_ids.add(identifier)
        deduped.append(row)
    return deduped[: cfg.max_items]


def score_pdf_candidate(name: str, frow: dict[str, object], identifier: str) -> int:
    low = name.lower()
    wanted_exact = f"{identifier.lower()}.pdf"
    fmt = str(frow.get("format", "")).lower()
    source = str(frow.get("source", "")).lower()
    private_val = str(frow.get("private", "")).strip().lower()
    private = private_val in {"1", "true", "yes"}

    try:
        size = int(str(frow.get("size", "0")) or "0")
    except ValueError:
        size = 0
    score = size

    if low == wanted_exact:
        score += 5_000_000_000
    # ACS-encrypted PDFs from IA are often not parseable by poppler.
    if low.endswith("_encrypted.pdf") or "encrypted pdf" in fmt:
        score -= 5_000_000_000
    if private:
        score -= 3_000_000_000
    if source == "original":
        score += 2_500_000_000
    if "_text" in low or low.endswith("_text.pdf"):
        score -= 1_000_000_000
    if "abbyy" in low or "djvu" in low:
        score -= 2_000_000_000
    if "bw" in low:
        score -= 200_000_000
    if "jp2" in low:
        score -= 100_000_000
    return score


def list_pdf_candidates(files: list[dict[str, object]], identifier: str) -> list[str]:
    scored: list[tuple[int, str]] = []
    for frow in files:
        if not isinstance(frow, dict):
            continue
        name = str(frow.get("name", "")).strip()
        if not name:
            continue
        if not name.lower().endswith(".pdf"):
            continue
        score = score_pdf_candidate(name, frow, identifier)
        scored.append((score, name))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [name for _, name in scored]


def get_pdf_page_count(pdf_path: Path) -> int | None:
    pdfinfo = shutil.which("pdfinfo")
    if not pdfinfo:
        return None
    try:
        proc = subprocess.run(
            [pdfinfo, str(pdf_path)],
            check=False,
            capture_output=True,
            text=True,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    match = re.search(r"^Pages:\s+(\d+)\s*$", proc.stdout, flags=re.MULTILINE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def extract_pdf_page_texts(pdf_path: Path, max_pages: int) -> list[str]:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext or max_pages <= 0:
        return []
    cmd = [pdftotext, "-f", "1", "-l", str(max_pages), str(pdf_path), "-"]
    try:
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    except Exception:
        return []
    if proc.returncode != 0:
        return []

    raw = proc.stdout or ""
    if not raw:
        return []
    parts = raw.split("\f")
    out: list[str] = []
    for part in parts:
        text = part.strip()
        if not text and not out:
            continue
        out.append(text)
        if len(out) >= max_pages:
            break
    return out


def build_pairs_from_page_texts(
    page_texts: list[str],
    title: str,
    max_pairs_per_item: int,
) -> tuple[list[tuple[int, int, str]], dict[int, tuple[int | None, str | None]]]:
    if not page_texts or max_pairs_per_item <= 0:
        return [], {}

    puzzle_re = re.compile(
        r"\b(spot\s+the\s+difference|find\s+the\s+difference|spot\s+\d{1,2}\s+differences?|find\s+\d{1,2}\s+differences?)\b",
        flags=re.IGNORECASE,
    )
    solution_re = re.compile(r"\b(answer|answers|solution|solutions)\b", flags=re.IGNORECASE)

    puzzle_pages: list[int] = []
    solution_pages_set: set[int] = set()
    page_num_meta: dict[int, tuple[int | None, str | None]] = {}

    for idx, page_text in enumerate(page_texts, start=1):
        text = page_text or ""
        num_diff, evidence = extract_num_differences(text)
        page_num_meta[idx] = (num_diff, evidence)
        is_puzzle = bool(puzzle_re.search(text))
        is_solution = bool(solution_re.search(text))
        if is_puzzle:
            puzzle_pages.append(idx)
        if is_solution:
            solution_pages_set.add(idx)

    pairs: list[tuple[int, int, str]] = []
    used_solution: set[int] = set()
    for puzzle_page in puzzle_pages:
        # Most books place answer right after puzzle or within next few pages.
        for sol_page in range(puzzle_page + 1, min(len(page_texts), puzzle_page + 8) + 1):
            if sol_page in solution_pages_set and sol_page not in used_solution:
                pairs.append((puzzle_page, sol_page, "high"))
                used_solution.add(sol_page)
                break
        if len(pairs) >= max_pairs_per_item:
            break

    if pairs:
        return pairs[:max_pairs_per_item], page_num_meta

    # Fallback for sparse/no OCR: pair sequential odd/even pages for any
    # title that clearly indicates spot/find-difference content.
    title_low = title.lower()
    title_has_spotdiff = bool(
        re.search(r"\bspot[-\s]+the[-\s]+difference\b", title_low)
        or re.search(r"\bfind[-\s]+the[-\s]+difference(s)?\b", title_low)
        or re.search(r"\bspot[-\s]+\d{1,2}\s+differences?\b", title_low)
        or re.search(r"\bfind[-\s]+\d{1,2}\s+differences?\b", title_low)
    )
    if title_has_spotdiff:
        # Most books have covers/intros up front; start later when OCR gives no clue.
        start_page = puzzle_pages[0] if puzzle_pages else 5
        if start_page % 2 == 0:
            start_page += 1
        if start_page < 1:
            start_page = 1
        for puzzle_page in range(start_page, len(page_texts), 2):
            sol_page = puzzle_page + 1
            if sol_page > len(page_texts):
                break
            pairs.append((puzzle_page, sol_page, "low"))
            if len(pairs) >= max_pairs_per_item:
                break

    return pairs, page_num_meta


def render_pdf_page_to_jpeg(pdf_path: Path, page_no: int, out_path: Path, dpi: int) -> bool:
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = out_path.with_suffix("")
    cmd = [
        pdftoppm,
        "-jpeg",
        "-r",
        str(dpi),
        "-f",
        str(page_no),
        "-l",
        str(page_no),
        "-singlefile",
        str(pdf_path),
        str(prefix),
    ]
    try:
        proc = subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        return False
    return proc.returncode == 0 and out_path.exists()


def run(cfg: Config) -> list[dict[str, object]]:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    context = make_ssl_context(cfg.insecure)

    search_rows = archive_search(cfg, context=context)
    records: list[dict[str, object]] = []

    for idx, row in enumerate(search_rows, start=1):
        identifier = str(row.get("identifier", "")).strip()
        if not identifier:
            continue
        page_url = f"https://archive.org/details/{identifier}"
        title = str(row.get("title", "")).strip() or identifier
        print(f"archive item {idx}/{len(search_rows)}: {identifier}")

        meta_url = f"https://archive.org/metadata/{urllib.parse.quote(identifier)}"
        try:
            metadata_payload = fetch_json(meta_url, context=context, timeout=cfg.timeout)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            continue

        files_raw = metadata_payload.get("files")
        files: list[dict[str, object]]
        if isinstance(files_raw, list):
            files = [f for f in files_raw if isinstance(f, dict)]
        else:
            files = []

        pdf_candidates = list_pdf_candidates(files, identifier)
        if not pdf_candidates:
            continue

        if not cfg.download:
            pdf_name = pdf_candidates[0]
            pdf_url = (
                "https://archive.org/download/"
                f"{urllib.parse.quote(identifier)}/{urllib.parse.quote(pdf_name)}"
            )
            record = {
                "id": f"{identifier}_book",
                "source": "archive_books",
                "source_page_url": page_url,
                "archive_identifier": identifier,
                "archive_pdf_url": pdf_url,
                "title": title,
                "answer_format": "book_pdf_unknown",
                "terms_url": "https://archive.org/about/terms.php",
            }
            records.append(record)
            continue

        item_dir = cfg.output_dir / "files" / "archive_books" / identifier
        pdf_path = item_dir / "source.pdf"
        selected_pdf_url: str | None = None
        page_count: int | None = None

        # Reuse local PDF only if parseable.
        if pdf_path.exists() and pdf_path.read_bytes()[:5] == b"%PDF-":
            page_count = get_pdf_page_count(pdf_path)
            if page_count and page_count >= 2:
                best_name = pdf_candidates[0]
                selected_pdf_url = (
                    "https://archive.org/download/"
                    f"{urllib.parse.quote(identifier)}/{urllib.parse.quote(best_name)}"
                )

        if page_count is None or page_count < 2:
            if pdf_path.exists():
                try:
                    pdf_path.unlink()
                except OSError:
                    pass

            for pdf_name in pdf_candidates:
                # Skip ACS-encrypted files that pdfinfo/pdftoppm cannot read.
                if pdf_name.lower().endswith("_encrypted.pdf"):
                    continue
                pdf_url = (
                    "https://archive.org/download/"
                    f"{urllib.parse.quote(identifier)}/{urllib.parse.quote(pdf_name)}"
                )
                try:
                    pdf_data = fetch_binary(pdf_url, context=context, timeout=max(cfg.timeout, 60))
                except (urllib.error.URLError, TimeoutError):
                    continue
                if not pdf_data.startswith(b"%PDF-"):
                    continue
                safe_write_bytes(pdf_path, pdf_data)
                parsed_pages = get_pdf_page_count(pdf_path)
                if parsed_pages is None or parsed_pages < 2:
                    try:
                        pdf_path.unlink()
                    except OSError:
                        pass
                    continue
                selected_pdf_url = pdf_url
                page_count = parsed_pages
                break

        if page_count is None or page_count < 2 or not pdf_path.exists():
            continue
        max_pages = min(page_count, max(2, cfg.max_pages_per_pdf))

        page_texts = extract_pdf_page_texts(pdf_path, max_pages=max_pages)
        if not page_texts:
            # Last-resort fallback when OCR extraction fails.
            page_texts = [""] * max_pages

        pairs, page_num_meta = build_pairs_from_page_texts(
            page_texts=page_texts,
            title=title,
            max_pairs_per_item=cfg.max_pairs_per_item,
        )
        if not pairs:
            continue

        rendered_pages: set[int] = set()
        for pair_idx, (puzzle_page, solution_page, pair_confidence) in enumerate(pairs, start=1):
            puzzle_path = item_dir / f"puzzle_p{puzzle_page:03d}.jpg"
            solution_path = item_dir / f"solution_p{solution_page:03d}.jpg"

            if puzzle_page not in rendered_pages and not puzzle_path.exists():
                render_pdf_page_to_jpeg(pdf_path, puzzle_page, puzzle_path, dpi=cfg.pdf_dpi)
                rendered_pages.add(puzzle_page)
            if solution_page not in rendered_pages and not solution_path.exists():
                render_pdf_page_to_jpeg(pdf_path, solution_page, solution_path, dpi=cfg.pdf_dpi)
                rendered_pages.add(solution_page)

            if not puzzle_path.exists() or not solution_path.exists():
                continue

            num_diff, evidence = page_num_meta.get(puzzle_page, (None, None))
            record: dict[str, object] = {
                "id": f"{identifier}_pair_{pair_idx:03d}",
                "source": "archive_books",
                "source_page_url": page_url,
                "archive_identifier": identifier,
                "archive_pdf_url": selected_pdf_url,
                "title": title,
                "puzzle_page_number": puzzle_page,
                "solution_page_number": solution_page,
                "num_differences": num_diff,
                "count_confidence": pair_confidence if num_diff is not None else pair_confidence,
                "count_evidence": evidence,
                "answer_format": "solution_page_image",
                "puzzle_image_local_path": str(puzzle_path.resolve()),
                "solution_image_local_path": str(solution_path.resolve()),
                "terms_url": "https://archive.org/about/terms.php",
            }
            records.append(record)

    # Deduplicate by (source, id)
    deduped: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for rec in records:
        key = (str(rec.get("source", "")), str(rec.get("id", "")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(rec)

    out_json = cfg.output_dir / "metadata.json"
    out_jsonl = cfg.output_dir / "metadata.jsonl"
    out_json.write_text(json.dumps(deduped, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in deduped:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")

    return deduped


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Scrape Internet Archive spot-the-difference books")
    p.add_argument("--output-dir", type=Path, default=Path("output_archive_spotdiff"))
    p.add_argument("--download", action="store_true", help="Download PDFs and render page pairs")
    p.add_argument("--insecure", action="store_true", help="Disable SSL verification")
    p.add_argument("--timeout", type=int, default=20, help="Network timeout in seconds")
    p.add_argument("--max-items", type=int, default=50, help="Maximum archive items (books) to process")
    p.add_argument(
        "--max-pairs-per-item",
        type=int,
        default=60,
        help="Maximum puzzle/solution page pairs per item",
    )
    p.add_argument(
        "--max-pages-per-pdf",
        type=int,
        default=260,
        help="Maximum pages parsed per PDF",
    )
    p.add_argument("--pdf-dpi", type=int, default=120, help="DPI for rendered JPEG pages")
    p.add_argument(
        "--search-query",
        type=str,
        default=DEFAULT_QUERY,
        help="Internet Archive advancedsearch query",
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
        max_pairs_per_item=int(args.max_pairs_per_item),
        max_pages_per_pdf=int(args.max_pages_per_pdf),
        pdf_dpi=int(args.pdf_dpi),
        search_query=str(args.search_query),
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
