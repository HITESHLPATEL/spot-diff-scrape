# Spot-the-Difference Scrapers

Unified scraping for multiple puzzle sources, including:
- `printitfree`
- `allkidsnetwork`
- `spotthedifference`
- `jagran_us`
- `jagranjosh` (deep sitemap crawl)
- `jagran.com oddnews` (via candidate URL file)
- `reddit` (via PullPush index)
- `pinterest` (via `r.jina.ai` mirror)

## One command (all sources)

```bash
python3 /Users/hiteshlp/spot_diff_scrape/run_spotdiff_unified.py \
  --output-dir /Users/hiteshlp/spot_diff_scrape/output_unified \
  --max-items-per-source 200 \
  --download \
  --insecure
```

## Main outputs

- Merged JSON: `/Users/hiteshlp/spot_diff_scrape/output_unified/metadata.json`
- Merged JSONL: `/Users/hiteshlp/spot_diff_scrape/output_unified/metadata.jsonl`
- Run summary: `/Users/hiteshlp/spot_diff_scrape/output_unified/run_summary.json`

Per-component metadata is also written in:
- `/Users/hiteshlp/spot_diff_scrape/output_unified/multi`
- `/Users/hiteshlp/spot_diff_scrape/output_unified/jagran_deep`
- `/Users/hiteshlp/spot_diff_scrape/output_unified/social`

## Social-only run (Reddit + Pinterest)

```bash
python3 /Users/hiteshlp/spot_diff_scrape/scrape_social_spotdiff.py \
  --output-dir /Users/hiteshlp/spot_diff_scrape/output_social \
  --max-items-per-source 200 \
  --download \
  --insecure
```

## Note on answers

Most sources provide visual answer formats (solution image/PDF overlays), not natural-language textual descriptions of each difference.

## Jagran Oddnews Pattern (spot/find differences)

Collect candidate URLs:

```bash
python3 /Users/hiteshlp/spot_diff_scrape/collect_jagran_oddnews_candidates.py \
  --output-txt /Users/hiteshlp/spot_diff_scrape/jagran_oddnews_candidates.txt \
  --output-json /Users/hiteshlp/spot_diff_scrape/jagran_oddnews_candidates.json \
  --insecure
```

Scrape them with the main Jagran scraper:

```bash
python3 /Users/hiteshlp/spot_diff_scrape/scrape_jagran_spotdiff.py \
  --candidate-urls-file /Users/hiteshlp/spot_diff_scrape/jagran_oddnews_candidates.txt \
  --max-pages 200 \
  --output-dir /Users/hiteshlp/spot_diff_scrape/output_jagran_oddnews \
  --download \
  --insecure
```
