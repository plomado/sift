# Reusable 350-File Sift Benchmark Harness (v2.1.0)

The benchmark harness ([tools/benchmark.py](../tools/benchmark.py) and `tools/bench/`) measures Sift locally against **350 distinct, non-user, offline-generated files** across ten common categories and three splits (`dev`, `validation`, and `frozen_eval`). It runs strictly offline using already-installed Python/system libraries and existing local Sift models — no Ollama, no cloud inference, no downloads, no uploads, and no access to `/Volumes/share` or personal files.

See [benchmark-protocol.md](benchmark-protocol.md) for the pre-evaluation split contract, independent ground-truth rules, freeze-lock guarantees, and timing coordination specification.

> **Non-generalization caveat:** `frozen_eval` tests **synthetic** template, layout, typography, phrasing, and scenario shift only. It does **not** claim or prove real-world generalization on real camera photos, crumpled/handwritten scans, or messy user documents.

## Content isolation and safety guardrails

- **Outside-repo & non-share guard:** `guard_work_dir()` rejects symlinks (allowing only macOS top-level system symlinks `/var`, `/tmp`, and `/etc`), any path inside the Git checkout, and any path under `/Volumes/share`.
- **No content emitted to stdout or agents:** All CLI commands print only non-content status, aggregate metrics, and output file paths. Media, transcripts, OCR text, excerpts, query strings, and visual prompts are never printed.
- **Private local artifacts (`0o600`):** Provenance (`provenance.json`), ground truth (`ground_truth_dev.json`, `ground_truth_validation.json`, `ground_truth_frozen_eval.json`), freeze lock (`frozen_eval_lock.json`), summaries (`runs/<run_id>/summary.json`), per-file boolean diagnostics (`dev_detail_local.json`, `validation_detail_local.json`, `frozen_eval_private.json`), loop reports (`loops/`), and comparisons (`comparisons/`) are written atomically with mode `0o600`. History (`history.jsonl`) is appended via `O_APPEND` with mode `0o600`.
- **Read-only original verification:** Every run checks full SHA-256 digests of all files in the tested split after indexing and records `originals_unchanged`.
- **Timing contention coordination:** `run` and `loop` acquire an exclusive `fcntl.flock` lock (default `~/Library/Application Support/Plomado/Sift/.bench-timing.lock`, overridable via `--lock-file` or `SIFT_BENCH_LOCK`) and record `timing_coordination` (`lock_wait_ms`, `load_avg_start`, `load_avg_end`). Use `--no-wait-lock` to fail fast or `--lock-timeout` to bound wait time.

## Three-way corpus structure (350 distinct files)

Files use opaque names (`d_001.<ext>`..`d_175.<ext>`, `v_001.<ext>`..`v_075.<ext>`, and `e_001.<ext>`..`e_100.<ext>`) so filenames never leak expected labels.

- **`dev` (`175` files):** Development and iteration split.
- **`validation` (`75` files, relabeled from former `holdout`):** Disjoint hashes, entities, tokens, visual scenes, years, and GPS from `dev`, **intentionally sharing** document boilerplate/layout templates with `dev` (`validation_shared_with_dev` reported transparently by `audit-leakage`).
- **`frozen_eval` (`100` files):** Reserved frozen evaluation split locked by `frozen_eval_lock.json`, with strictly disjoint `template_family`, `layout_family`, `scenario_family`, `boilerplate_signature`, fonts/rendering styles, phrasing, visual classes, years, GPS regions, audio formats/frequencies, and corrupt container headers.

| Category | Formats | `dev` | `validation` | `frozen_eval` | Total | Sift scope |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `picture` | `.jpg`, `.png`, `.webp` (EXIF/GPS on `.jpg`) | 28 | 12 | 16 | 56 | Full (`photo`) |
| `scanned_receipt_invoice` | `.png`, `.jpg`, scanned image `.pdf` | 22 | 10 | 14 | 46 | Full (OCR + classification + totals) |
| `native_pdf` | Multi-page `.pdf` (pure-stdlib multi-font writer) | 22 | 10 | 14 | 46 | Full (`document`) |
| `office_text` | `.docx`, `.txt`, `.md` | 26 | 10 | 14 | 50 | Full (`document`) |
| `video` | `.mp4`, `.mov` (12 s @ 2 fps) | 10 | 4 | 6 | 20 | Full (`video`, nonzero `at_ms`) |
| `email` | `.eml` (RFC 5322 + MIME) | 18 | 8 | 10 | 36 | Full (`email`, header/body + MIME metadata) |
| `audio` | `.wav`, `.m4a` | 14 | 6 | 8 | 28 | SHA-only `other` (transcription unsupported) |
| `structured_web` | `.csv`, `.json`, `.html`, `.xml`, `.xlsx` | 18 | 8 | 10 | 36 | Full (`document`, structured extraction) |
| `archive_binary` | `.zip`, `.bin`, extensionless, tiny/zero-byte | 10 | 4 | 4 | 18 | `.zip` read-only `archive`; `.bin`/noext `other` |
| `corrupt_edge` | Malformed `.jpg`, `.pdf`, `.mp4`, `.docx`, `.png` | 7 | 3 | 4 | 14 | Graceful failure check |
| **Total** | | **175** | **75** | **100** | **350** | **350 distinct SHA-256 digests** |

The legacy `--split holdout` selector is rejected with a clear message directing callers to `validation` or `frozen_eval`.

## Freeze lock and leakage audit

- `generate --overwrite` regenerates `dev` and `validation` while **preserving** `corpus/frozen_eval`, `ground_truth_frozen_eval.json`, and `frozen_eval_lock.json` unless `--force-unfreeze-eval` is explicitly supplied.
- `audit-leakage` runs automatically after generation and before every benchmark run: it checks container/child symlinks, re-hashes all 350 files on disk (`hash_mismatches`), validates `frozen_eval_lock.json` (`frozen_eval_lock_valid`), enforces zero overlap across all pairwise SHA/phrase/scene/year/GPS sets, `tools/public100.json` (including `answer` entries), `template_family`, and `frozen_eval` vs `dev` ∪ `validation` `layout_family` / `scenario_family` / `boilerplate_signature`, and reports `validation_shared_with_dev` honestly.

## Transparent scoring, unsupported capabilities, and subjective dimensions

Every scored ratio is reported as `{"numerator": int, "denominator": int, "rate": float | null}`.

- **Coverage & integrity:** `sha_only_indexed_rate`, `media_classification_rate`, `size_desc_1m_top5_exact`, `full_extract_success_rate`, `corrupt_graceful_failure_rate`, `arbitrary_other_sha_rate`, `repeat_unchanged_rate`, `integrity_ok`, `sidecars_clean` (staged mode), `in_db_logs_verified` (staged mode).
- **Failures:** `unexpected_failures` (`max(0, total_failed - corrupt_observed_failures)` so unflagged corrupt files never mask real failures), `expected_corrupt_failures`, `corrupt_observed_failures`, `non_corrupt_db_errors`, `total_failed`, `walk_errors`.
- **Accuracy (`full` mode):** `text_phrase_recall`, `email_phrase_recall`, `structured_web_recall`, `archive_member_recall`, `text_decoy_precision`, `ocr_phrase_recall`, per-kind `receipt`/`legal`/`invoice` (`tp`, `fp`, `fn`, `precision`, `recall`, `f1`), `receipt_total_exact_rate`, `receipt_total_candidate_recall`, `year_filter_recall`, `gps_near_recall`, `video_nonzero_ts_rate`, and `visual_retrieval` (class-level `top1`/`top5` per distinct prompt plus per-photo `photo_top5`, or `skipped_no_models` if local models are absent). Query-hit mapping reads `sources[0]["path"]` (exact while all 350 SHA-256 digests stay unique).
- **Comparisons & loops:** `compare` requires matching `harness_version`, `split`, `mode`, `models_available`, and `frozen_eval_lock_sha256`, and tracks numeric metrics, boolean invariants, and `status` fields. `loop` holds the timing lock across all iterations and checks all non-speed comparable fields plus `models_available` consistency for `accuracy_deterministic`.
- **Explicitly unsupported (`status: "unsupported"`, `score: null`):** `audio_transcription`, `object_detection`, `ai_summaries` (model-gated; awaiting user approval for local model downloads).
- **Explicitly subjective (`status: "unscored_subjective"`, `score: null`):** `usefulness_ranking`. `counts_by_usefulness_tier` report stratification coverage only and are never converted into a synthetic score.

## CLI workflows

```bash
SIFT_PY="$HOME/Library/Application Support/Plomado/Sift/0.1-2/env/bin/python"
WORK="$HOME/Library/Application Support/Plomado/Sift/bench_v2"

# 1. Generate 350-file corpus (outside Git) and lock frozen_eval
"$SIFT_PY" tools/benchmark.py generate --work-dir "$WORK"

# 2. Regenerate dev + validation later WITHOUT touching frozen_eval
"$SIFT_PY" tools/benchmark.py generate --work-dir "$WORK" --overwrite

# 3. Run sequentially under the shared timing coordination lock
"$SIFT_PY" tools/benchmark.py run --work-dir "$WORK" --split dev --mode all-modes --label v2-dev
"$SIFT_PY" tools/benchmark.py run --work-dir "$WORK" --split validation --mode all-modes --label v2-validation
"$SIFT_PY" tools/benchmark.py run --work-dir "$WORK" --split frozen_eval --mode all-modes --label v2-frozen-eval

# 4. Fail-fast timing check / custom lock path / repeatable loop / comparison
"$SIFT_PY" tools/benchmark.py loop --work-dir "$WORK" --split validation --mode sha-only --iterations 2 --no-wait-lock --label v2-val-loop
"$SIFT_PY" tools/benchmark.py compare --work-dir "$WORK" --baseline latest-1 --candidate latest

# 5. Inspect supported vs unsupported/subjective dimensions and split roles
"$SIFT_PY" tools/benchmark.py inspect-capabilities
```
