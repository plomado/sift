# Sift Synthetic Benchmark Protocol (v2.1.0)

This protocol defines the **3-way split architecture**, **independent ground-truth rules**, **freeze-lock guarantees**, **timing contention coordination**, and **evaluation limits** for the reusable local Sift benchmark harness (`HARNESS_VERSION = "2.1.0"`). It is finalized **before** any `v2.1.0` `frozen_eval` run is executed.

## 1. Three-way split architecture (350 distinct non-user files)

All files are generated procedurally offline from synthetic assets only — zero personal files, zero `/Volumes/share` access, zero network calls, zero Ollama/cloud inference, and zero overlap with `tools/public100.json` (including `answer` group entries).

| Split | Files | Filename prefix | Role | Template/layout relationship to `dev` |
| --- | ---: | --- | --- | --- |
| `dev` | 175 | `d_001`..`d_175` | `development` | Reference synthetic templates, layouts, entities, and scenarios for iteration and debugging. |
| `validation` | 75 | `v_001`..`v_075` | `validation_same_template` | Former `holdout` split explicitly relabeled `validation`. Disjoint SHA-256 digests, entities, merchants, vendors, email domains, tokens, visual scenes, audio frequencies, years, and GPS hemispheres from `dev`, **intentionally sharing** document boilerplate and layout families with `dev`. Measures entity/scene/date/GPS shift only — **not** layout or wording out-of-distribution generalization. |
| `frozen_eval` | 100 | `e_001`..`e_100` | `frozen_evaluation_disjoint_templates` | Reserved frozen evaluation split. Strictly disjoint from both `dev` and `validation` across SHA-256 digests, `template_family`, `layout_family`, `scenario_family`, `boilerplate_signature`, fonts/rendering styles, phrasing, visual scene classes, canvas geometry, audio formats/frequencies, years, GPS regions, email MIME structure, structured-file dialects, and corrupt container signatures. |

Category distribution `(dev, validation, frozen_eval)` = `350` total distinct SHA-256 digests:

| Category | Formats | `dev` | `validation` | `frozen_eval` | Total |
| --- | --- | ---: | ---: | ---: | ---: |
| `picture` | `.jpg`, `.png`, `.webp` (EXIF/GPS on `.jpg`) | 28 | 12 | 16 | 56 |
| `scanned_receipt_invoice` | `.png`, `.jpg`, scanned `.pdf` | 22 | 10 | 14 | 46 |
| `native_pdf` | Multi-page `.pdf` (pure-stdlib writer) | 22 | 10 | 14 | 46 |
| `office_text` | `.docx`, `.txt`, `.md` | 26 | 10 | 14 | 50 |
| `video` | `.mp4`, `.mov` (12 s @ 2 fps) | 10 | 4 | 6 | 20 |
| `email` | `.eml` (RFC 5322 + MIME) | 18 | 8 | 10 | 36 |
| `audio` | `.wav`, `.m4a` | 14 | 6 | 8 | 28 |
| `structured_web` | `.csv`, `.json`, `.html`, `.xml`, `.xlsx` | 18 | 8 | 10 | 36 |
| `archive_binary` | `.zip`, `.bin`, extensionless, tiny/zero-byte | 10 | 4 | 4 | 18 |
| `corrupt_edge` | Malformed containers | 7 | 3 | 4 | 14 |
| **Total** | | **175** | **75** | **100** | **350** |

## 2. Structural and feature separation on `frozen_eval`

`audit-leakage` enforces zero overlap between `frozen_eval` and `dev` ∪ `validation` across:

- **SHA-256 digests:** All pairwise split intersections and `public100.json` (every entry carrying `sha256`, including `answer` group entries).
- **Structural identifiers:** `template_family` (all pairs), `layout_family`, `scenario_family`, and `boilerplate_signature` (`frozen_eval` vs `dev` ∪ `validation`).
- **Entity/query/signal pools:** `query_phrases`, `decoy_phrases`, `expected_ocr_phrases`, `visual_prompt`, `captured_year`, and `gps_region`.
- **Shared-template honesty for `validation`:** `audit-leakage` separately reports `validation_shared_with_dev` counts (`layout_family`, `scenario_family`, `boilerplate_signature`) as informational metadata — proving honestly that `validation` shares boilerplate templates with `dev`.

Disjoint scene, temporal, geographic, and acoustic assignments:

| Dimension | `dev` | `validation` | `frozen_eval` |
| --- | --- | --- | --- |
| Visual classes (disjoint from `tools/fixtures.py`) | `lighthouse`, `bridge`, `mountain`, `windmill`, `desert`, `castle`, `harbor`, `forest` | `glacier`, `volcano`, `observatory`, `cactus`, `skyscraper`, `submarine` | `igloo`, `pyramid`, `tent`, `barn`, `rocket`, `waterfall` |
| EXIF capture years | `2017–2020` | `2021–2023` | `2024–2026` |
| GPS cities / regions | `Austin`, `Denver`, `Seattle`, `Chicago` (North America) | `Sydney`, `Tokyo`, `CapeTown` (Asia-Pacific / Southern) | `Zurich`, `Reykjavik`, `BuenosAires`, `Lisbon` (Europe / South America) |
| Audio frequency bands | `260–585 Hz` mono 16 kHz | `620–745 Hz` mono 16 kHz | `820–995 Hz` stereo 22.05 kHz (`.wav`) / dual-tone harmonic (`.m4a`) |
| Document typography & layout | Plain white `Arial` cards, `Helvetica` PDFs, flat `.txt`/`.md`/`.docx` memos | Same as `dev` (intentionally shared) | Narrow cream thermal-tape `Courier New`, boxed shaded `Georgia` serif store slips (subtle rotation/noise), formal bordered letterhead statements, `Times-Roman` & `Courier` multi-margin PDFs, YAML-frontmatter runbooks, meeting minutes, 3-column `.docx` reports |
| Video slate | `480×360` white card, `"VIDEO CHECKPOINT"` (frames 10–14) | Same layout as `dev` | `640×360` dark slate cream text, `"CHAPTER MARKER"` (frames 14–18) |
| Corrupt signatures | Synthetic `SIFT_CORRUPT_dev_*` bytes | Synthetic `SIFT_CORRUPT_validation_*` bytes | Distinct truncated JPEG/PDF/MP4/OOXML container headers |

## 3. Independent ground-truth basis

Labels and expected values are defined from **document semantics**, independent of Sift's internal regexes, keyword lists, or extraction heuristics:

- **`receipt`:** Proof of a completed point-of-sale purchase identifying the merchant, itemized goods or tax, and final amount paid. `expected_total` is the true final paid amount regardless of formatting, currency symbol/code, label phrasing (`TOTAL`, `GRAND TOTAL`, `AMOUNT CHARGED`, `BALANCE PAID`), column layout, or dot-leaders.
- **`invoice`:** A request for future payment / billing statement identifying biller, reference number, due date or payment terms, and balance due (distinct from a completed point-of-sale receipt).
- **`legal`:** A binding legal instrument (commercial lease, mutual NDA, master services agreement, software license) naming parties and containing operative legal clauses (term, confidentiality, indemnification, arbitration, termination). Casual mentions of lawyers or contracts in narrative prose do **not** qualify.
- **`unclassified / decoy` (`expected_kinds = []`):** Manuals, inspection logs, technical research abstracts, meeting minutes, restaurant reviews, courtroom drama synopses, budget essays, and stub notes that may casually contain prices, totals, or legal words.
- **`visual`:** The drawn scene class embedded in the image. Class-level `top1`/`top5` test whether a distinct prompt retrieves a member of that class; `photo_top5` checks whether each individual image lands within the top 5 hits for its class prompt.
- **`corrupt_edge`:** Malformed/truncated container bytes expected to record a graceful per-file error without crashing the indexer or affecting valid files.
- **Graduated offline extractors (`v2.1.0`, scored independently in `full` mode):**
  - `email_phrase_recall`: `.eml`/`.mbox` header/body retrieval (`media: "email"`, `kind: "email"`).
  - `structured_web_recall`: `.csv`/`.json`/`.html`/`.xml`/`.xlsx` extraction (`media: "document"`, kinds `spreadsheet`/`structured`/`webpage`).
  - `archive_member_recall`: read-only `.zip`/`.tar`/`.tgz` member inventory (`media: "archive"`, `kind: "archive"`; never extracts to disk).
- **Unsupported capabilities (`status: "unsupported"`, `score: null`, awaiting user-approved local models):** `audio_transcription`, `object_detection`, and `ai_summaries`. Never invented or proxied.
- **Subjective dimensions (`status: "unscored_subjective"`, `score: null`):** `usefulness_ranking`. `counts_by_usefulness_tier` record stratification counts only.

## 4. Freeze lock and evaluation hygiene

1. **Freeze lock (`frozen_eval_lock.json`, `0o600`):** Records `manifest_sha256` (SHA-256 of `ground_truth_frozen_eval.json`) and `corpus_tree_sha256` (SHA-256 over canonical sorted `[file_id, sha256]` pairs).
   - Running `generate --overwrite` **preserves** `corpus/frozen_eval`, `ground_truth_frozen_eval.json`, and `frozen_eval_lock.json` unless `--force-unfreeze-eval` is explicitly passed.
   - `audit-leakage` re-hashes every file on disk across all 3 splits, verifies all container and child paths are non-symlinks, and fails if `frozen_eval_lock.json` does not match either the manifest or the on-disk `frozen_eval` files.
   - `compare` refuses to compare runs with differing `frozen_eval_lock_sha256`, `harness_version`, `split`, `mode`, or `models_available`.
2. **No tuning on `frozen_eval`:** Never modify Sift heuristics or `frozen_eval` templates to raise `frozen_eval` scores after viewing its metrics. Any failure surfaced on `frozen_eval` (for example, missed receipt totals on alternate phrasing, missed invoice/legal classifications, OCR drops on rotated/noisy scans, or visual misrankings) is reported honestly as a baseline gap.
3. **Content isolation:** Ground-truth manifests, per-file diagnostics (`dev_detail_local.json`, `validation_detail_local.json`, `frozen_eval_private.json`), and media stay strictly outside Git with mode `0o600`. Only aggregate non-content metrics and paths are emitted.

## 5. Timing contention coordination

All `run` and `loop` invocations coordinate via an exclusive `fcntl.flock` lock file (default `~/Library/Application Support/Plomado/Sift/.bench-timing.lock`, overridable via `--lock-file` or `SIFT_BENCH_LOCK`, refusing symlinks except macOS `/var`, `/tmp`, `/etc`).

- `loop` holds the lock **across all iterations** so no external benchmark process can interleave between iterations.
- `--no-wait-lock` fails immediately with `BenchmarkLockContentionError` when another run holds the lock; default waiting mode polls up to `--lock-timeout` seconds (default `300`).
- Every run and loop records `timing_coordination` (`lock_coordinated`, `lock_path`, `lock_wait_ms`, `load_avg_start`, `load_avg_end`) at the top level of the summary JSON (outside `splits`, preserving determinism comparisons).

## 6. Explicit non-generalization caveat

`frozen_eval` measures Sift's robustness to **synthetic** template, layout, typography, phrasing, visual-scene, temporal, geographic, and scenario shifts created offline by this harness. It does **not** prove, claim, or substitute for real-world generalization on actual camera photos, crumpled/handwritten/skewed scans, multi-language archives, or messy personal documents.
