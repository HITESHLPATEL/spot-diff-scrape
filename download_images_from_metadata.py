#!/usr/bin/env python3
"""Download puzzle/solution images referenced in merged metadata."""

from __future__ import annotations

import argparse
import json
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


@dataclass
class Task:
    record_idx: int
    field_name: str | None
    list_field_name: str | None
    out_path: Path
    url: str


def make_ssl_context(insecure: bool) -> ssl.SSLContext | None:
    if insecure:
        return ssl._create_unverified_context()  # nosec B323
    return None


def guess_ext(url: str, default_ext: str = ".jpg") -> str:
    parsed = urllib.parse.urlparse(url)
    suffix = Path(parsed.path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
        return suffix
    qs = urllib.parse.parse_qs(parsed.query)
    fmt = (qs.get("format") or [""])[0].lower()
    if fmt in {"jpg", "jpeg", "pjpg"}:
        return ".jpg"
    if fmt in {"png", "webp", "gif", "bmp"}:
        return "." + fmt
    return default_ext


def safe_component(text: str) -> str:
    keep = []
    for ch in text:
        if ch.isalnum() or ch in ("-", "_", "."):
            keep.append(ch)
        else:
            keep.append("-")
    out = "".join(keep).strip("-")
    return out or "item"


def fetch_binary(url: str, context: ssl.SSLContext | None, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        return resp.read()


def build_tasks(
    records: list[dict[str, Any]],
    files_root: Path,
    include_candidate_images: bool,
    max_candidates_per_record: int,
) -> list[Task]:
    tasks: list[Task] = []
    for idx, rec in enumerate(records):
        source = safe_component(str(rec.get("source") or "unknown"))
        rec_id = safe_component(str(rec.get("id") or f"row_{idx:06d}"))
        out_dir = files_root / source / rec_id

        puzzle_url = rec.get("puzzle_image_url")
        if isinstance(puzzle_url, str) and puzzle_url.startswith("http"):
            ext = guess_ext(puzzle_url, ".jpg")
            tasks.append(
                Task(
                    record_idx=idx,
                    field_name="puzzle_image_local_path",
                    list_field_name=None,
                    out_path=out_dir / f"puzzle{ext}",
                    url=puzzle_url,
                )
            )

        solution_url = rec.get("solution_image_url")
        if isinstance(solution_url, str) and solution_url.startswith("http"):
            ext = guess_ext(solution_url, ".jpg")
            tasks.append(
                Task(
                    record_idx=idx,
                    field_name="solution_image_local_path",
                    list_field_name=None,
                    out_path=out_dir / f"solution{ext}",
                    url=solution_url,
                )
            )

        if include_candidate_images:
            cand_urls = rec.get("candidate_image_urls")
            if isinstance(cand_urls, list):
                seen_urls: set[str] = set()
                cidx = 0
                for raw in cand_urls:
                    if cidx >= max_candidates_per_record:
                        break
                    if not isinstance(raw, str):
                        continue
                    cu = raw.strip()
                    if not cu.startswith("http"):
                        continue
                    if cu in seen_urls:
                        continue
                    seen_urls.add(cu)
                    ext = guess_ext(cu, ".jpg")
                    cidx += 1
                    tasks.append(
                        Task(
                            record_idx=idx,
                            field_name=None,
                            list_field_name="candidate_image_local_paths",
                            out_path=out_dir / f"candidate_{cidx:02d}{ext}",
                            url=cu,
                        )
                    )
    return tasks


def download_one(task: Task, context: ssl.SSLContext | None, timeout: int) -> tuple[Task, bool, str | None]:
    try:
        if task.out_path.exists() and task.out_path.stat().st_size > 0:
            return task, True, None
        task.out_path.parent.mkdir(parents=True, exist_ok=True)
        data = fetch_binary(task.url, context=context, timeout=timeout)
        task.out_path.write_bytes(data)
        return task, True, None
    except Exception as exc:  # noqa: BLE001
        return task, False, str(exc)


def main() -> int:
    p = argparse.ArgumentParser(description="Download puzzle images from metadata JSON")
    p.add_argument("--metadata-json", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True, help="Dataset root where files/ will be created")
    p.add_argument("--workers", type=int, default=16)
    p.add_argument("--timeout", type=int, default=20)
    p.add_argument("--insecure", action="store_true")
    p.add_argument(
        "--include-candidate-images",
        action="store_true",
        help="Also download candidate_image_urls[] where present",
    )
    p.add_argument(
        "--max-candidates-per-record",
        type=int,
        default=20,
        help="Maximum candidate images to download per record",
    )
    args = p.parse_args()

    rows = json.loads(args.metadata_json.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise SystemExit("metadata must be a JSON array")

    records: list[dict[str, Any]] = [r for r in rows if isinstance(r, dict)]
    files_root = args.output_dir / "files"
    tasks = build_tasks(
        records,
        files_root,
        include_candidate_images=bool(args.include_candidate_images),
        max_candidates_per_record=max(1, int(args.max_candidates_per_record)),
    )

    context = make_ssl_context(bool(args.insecure))
    ok = 0
    fail = 0

    with ThreadPoolExecutor(max_workers=max(1, int(args.workers))) as pool:
        futs = [pool.submit(download_one, t, context, int(args.timeout)) for t in tasks]
        done = 0
        for fut in as_completed(futs):
            task, success, err = fut.result()
            done += 1
            if success:
                ok += 1
                resolved = str(task.out_path.resolve())
                if task.field_name:
                    records[task.record_idx][task.field_name] = resolved
                elif task.list_field_name:
                    prev = records[task.record_idx].get(task.list_field_name)
                    if isinstance(prev, list):
                        if resolved not in prev:
                            prev.append(resolved)
                    else:
                        records[task.record_idx][task.list_field_name] = [resolved]
            else:
                fail += 1
                # Keep concise progress visibility.
                if fail <= 20:
                    print(f"failed: {task.url} ({err})")
            if done % 200 == 0:
                print(f"progress: {done}/{len(tasks)} ok={ok} fail={fail}")

    out_json = args.output_dir / "metadata_with_local_paths.json"
    out_jsonl = args.output_dir / "metadata_with_local_paths.jsonl"
    out_json.write_text(json.dumps(records, indent=2), encoding="utf-8")
    with out_jsonl.open("w", encoding="utf-8") as fp:
        for rec in records:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"tasks_total: {len(tasks)}")
    print(f"download_ok: {ok}")
    print(f"download_fail: {fail}")
    print(f"metadata: {out_json.resolve()}")
    print(f"metadatal: {out_jsonl.resolve()}")
    print(f"files_dir: {(args.output_dir / 'files').resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
