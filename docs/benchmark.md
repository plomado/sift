# Reusable 250-File Sift Benchmark Harness

The benchmark harness ([tools/benchmark.py](../tools/benchmark.py) and `tools/bench/`) measures Sift locally against **250 distinct, non-user, offline-generated files** across ten common categories. It runs strictly offline using already-installed Python/system libraries and existing local Sift models — no Ollama, no cloud inference, no downloads, no uploads, and no access to `/Volumes/share` or personal files.

## Content isolation and safety guardrails

- **Outside-repo & non-share guard:** `guard_work_dir()` rejects symlinks, any path inside the Git checkout, and any path under `/Volumes/share`.
- **No content emitted to stdout or agents:** All CLI commands print only non-content status, aggregate metrics, and output file paths. Media, transcripts, OCR text, excerpts, query strings, and visual prompts are never printed.
- **Private local artifacts (`0o600`):** Provenance (`provenance.json`), ground truth (`ground_truth_dev.json`, `ground_truth_holdout.json`), summaries (`runs/<run_id>/summary.json`), per-file boolean diagnostics (`dev_detail_local.json`, `holdout_holdout_private.json`), history (`history.jsonl`), loop reports (`loops/`), and comparisons (`comparisons/`) are written atomically with mode `0o600`.
- **Read-only original verification:** Every run checks full SHA-256 digests of all files in the tested split after indexing and records `originals_unchanged`.

## Corpus structure (250 distinct files)

Files use opaque names (`d_001.<ext>`..`d_175.<ext>` and `h_001.<ext>`..`h_075.<ext>`) so filenames never leak expected labels.

| Category | Formats | Dev | Holdout | Total | Sift scope |
| --- | --- | ---: | ---: | ---: | --- |
| `picture` | `.jpg`, `.png`, `.webp` (EXIF/GPS on `.jpg`) | 28 | 12 | 40 | Full (`photo`) |
| `scanned_receipt_invoice` | `.png`, `.jpg`, scanned image `.pdf` | 22 | 10 | 32 | Full (OCR + classification + totals) |
| `native_pdf` | Multi-page `.pdf` (pure-stdlib writer) | 22 | 10 | 32 | Full (`document`) |
| `office_text` | `.docx`, `.txt`, `.md` | 26 | 10 | 36 | Full (`document`) |
| `video` | `.mp4`, `.mov` (12 s @ 2 fps) | 10 | 4 | 14 | Full (`video`, nonzero `at_ms`) |
| `email` | `.eml` (RFC 5322 + MIME) | 18 | 8 | 26 | SHA-only `other` (extraction unsupported) |
| `audio` | `.wav`, `.m4a` | 14 | 6 | 20 | SHA-only `other` (transcription unsupported) |
| `structured_web` | `.csv`, `.json`, `.html`, `.xml`, `.xlsx` | 18 | 8 | 26 | SHA-only `other` (extraction unsupported) |
| `archive_binary` | `.zip`, `.bin`, extensionless, zero-byte | 10 | 4 | 14 | SHA-only `other` (`size-desc` >= 1 MiB) |
| `corrupt_edge` | Malformed `.jpg`, `.pdf`, `.mp4`, `.docx`, `.png` | 7 | 3 | 10 | Graceful failure check |
| **Total** | | **175** | **75** | **250** | **250 distinct SHA-256 digests** |

## Leakage-resistant holdout

The holdout split (`75` files) uses an independent PRNG stream derived from `--holdout-salt` (or random OS entropy if omitted) and is disjoint from both `dev` and `tools/public100.json` across:

- SHA-256 digests (0 overlap with `dev` or `public100.json`)
- Template family identifiers
- Text query phrases and expected OCR phrases
- Visual scene classes and prompts (`dev`: lighthouse/bridge/mountain/windmill/desert/castle/harbor/forest; `holdout`: glacier/volcano/observatory/cactus/skyscraper/submarine)
- EXIF capture years (`dev`: `2017–2021`; `holdout`: `2022–2026`)
- GPS hemispheres and cities (`dev`: North America; `holdout`: Southern/Eastern hemisphere)

`audit-leakage` runs automatically after generation and before every benchmark run.

## Transparent scoring, unsupported capabilities, and subjective dimensions

Every scored ratio is reported as `{"numerator": int, "denominator": int, "rate": float | null}`.

- **Coverage & integrity:** `sha_only_indexed_rate`, `media_classification_rate`, `size_desc_1m_top5_exact`, `full_extract_success_rate`, `corrupt_graceful_failure_rate`, `arbitrary_other_sha_rate`, `repeat_unchanged_rate`, `integrity_ok`, `sidecars_clean` (staged mode), `in_db_logs_verified` (staged mode).
- **Failures:** `unexpected_failures`, `expected_corrupt_failures`, `total_failed`, `walk_errors`.
- **Accuracy (`full` mode):** `text_phrase_recall`, `text_decoy_precision`, `ocr_phrase_recall`, per-kind `receipt`/`legal`/`invoice` (`tp`, `fp`, `fn`, `precision`, `recall`, `f1`), `receipt_total_exact_rate`, `receipt_total_candidate_recall`, `year_filter_accuracy`, `gps_near_accuracy`, `video_nonzero_ts_rate`, and `visual_retrieval` (`top1`/`top5`, or `skipped_no_models` if local models are absent).
- **Speed:** `index_ms`, `wall_ms`, `files_per_sec`, `repeat_ms`, and query latency `min`/`p50`/`p95`/`mean`/`max` ms.
- **Explicitly unsupported (`status: "unsupported"`, `score: null`):** `email_header_body_extraction`, `audio_transcription`, `spreadsheet_structured_extraction`, `archive_inspection`, `object_detection`, `ai_summaries`.
- **Explicitly subjective (`status: "unscored_subjective"`, `score: null`):** `usefulness_ranking`. `counts_by_usefulness_tier` report stratification coverage only and are never converted into a synthetic score.

## CLI workflows

```bash
SIFT_PY="$HOME/Library/Application Support/Plomado/Sift/0.1-2/env/bin/python"
WORK="$HOME/Library/Application Support/Plomado/Sift/bench250"

# 1. Generate 250-file corpus (outside Git) and run leakage audit
"$SIFT_PY" tools/benchmark.py generate --work-dir "$WORK"

# 2. Run dev or holdout benchmarks across sha-only, staged-sha-only, and full
"$SIFT_PY" tools/benchmark.py run --work-dir "$WORK" --split dev --mode all-modes --label baseline-dev
"$SIFT_PY" tools/benchmark.py run --work-dir "$WORK" --split holdout --mode all-modes --label baseline-holdout

# 3. Repeatable loop and numeric comparison
"$SIFT_PY" tools/benchmark.py loop --work-dir "$WORK" --split dev --mode sha-only --iterations 2 --label loop-check
"$SIFT_PY" tools/benchmark.py compare --work-dir "$WORK" --baseline latest-1 --candidate latest

# 4. Inspect supported vs unsupported/subjective dimensions without touching files
"$SIFT_PY" tools/benchmark.py inspect-capabilities
```
