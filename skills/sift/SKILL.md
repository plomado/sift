---
name: sift
description: Operate Sift, an offline agent-native CLI for searching local photos, videos, and documents without modifying originals. Use whenever searching media collections, finding visual matches, reading receipts/legal clauses, inspecting timestamps, running warm JSONL batches, or generating contact-sheet PNGs.
---

# Sift — Agent-Native Local Search

Sift indexes explicit local directories or specific files read-only and searches them offline. Originals are never modified. SHA-256 is the primary content fingerprint (`asset_id`); file paths are observations distinguishing `current` vs `historical` locations. Never point Sift at a live Photos library.

## Start here (no catalog required)

```bash
sift guide          # Compact (<1,000 token) operating manual
sift capabilities   # Check worker, OCR, visual models, implemented vs unsupported attributes, limits
sift schema         # Machine-readable cli.json + errors.json contracts
sift examples       # Working workflows and batch JSONL examples
sift doctor         # Probe Python worker, Tesseract OCR, and ONNX models
```

## Understand a catalog

```bash
sift --home <STATE> status      # Snapshot rev, source coverage, backlog
sift --home <STATE> stats       # Assets, media, kinds, attributes, observations, vectors, dates, GPS
sift --home <STATE> logs [--run-id ID] [--level debug|info|warn|error] [--after-id N] [--limit 100] [--live]
sift --home <STATE> duplicates  # Identical active files grouped by SHA-256 asset_id
```

## Index explicitly (folder or specific files; partial scans never prune)

```bash
# True SHA-and-location-only pilot (zero Python worker startup; no EXIF/GPS/decoding/OCR/embeddings)
sift --home <STATE> index --source <ALIAS> --root <DIR> --attributes none

# Default local WAL catalog (0700 owner-only, disjoint from --root)
sift --home <STATE> index --source <ALIAS> --root <DIR> [--attributes photo:visual_embed,pdf:ocr,txt:native_text]

# Partial size-ordered dry-run and batch (leaves unscanned/excluded files present/current)
sift --home <STATE> index --source <ALIAS> --root <DIR> [--subdir <DIR>...] [--exclude <NAME_OR_REL>...] --min-size 1M --sort size-desc --max-files 5 --attributes none --dry-run

# Specific files (repeatable; enriches existing SHAs without losing prior attributes)
sift --home <STATE> index --source <ALIAS> --root <DIR> --file <DIR>/a.jpg --attributes photo:ocr,photo:visual_embed

# Staged single-writer DELETE-mode snapshot catalog inside a dedicated share subdir (zero WAL/SHM on share)
sift --home <SHARE_SUBDIR> --storage staged --work-dir <LOCAL_0700> index --source share --root <SHARE_ROOT> --allow-home-in-root --min-size 1M --sort size-desc --max-files 5 --attributes none --debug
# Live-inspect staged runtime logs from local work_dir even while sift.lock is held
sift --home <SHARE_SUBDIR> --work-dir <LOCAL_0700> logs --live --level info --limit 100
```

- **SHA-only & arbitrary files:** `--attributes none` (exclusive; no Python worker; hashes arbitrary regular files as `media: "other"` via `O_NOFOLLOW | O_NONBLOCK`; never downgrades enriched SHAs). `--all-files` adds arbitrary regular files to mixed runs; media-only scans keep `"other"` rows.
- **Exclusions & sizes:** Skips dotfiles, `.photoslibrary`, staged `--home`, symlinks, FIFOs/sockets/devices. `--min-size` uses `st_size` (`1M`/`1MiB`=1,048,576 `>=`; `1MB`=1,000,000).
- **Resilient walk:** Retries transient `ENOENT`/`ESTALE`/`EINTR`/`EAGAIN` (2x); unreadable subtrees/files log `walk_error`/`file_failed`, set `enumeration_complete: false`, exit `4`, keep `coverage: "partial"`, and never prune.
- **Attributes:** `metadata` (non-`other`), `native_text` (docs/email/archive: `pdf`/`docx`/`txt`/`md`/`csv`/`json`/`html`/`xml`/`xlsx`/`eml`/`mbox`/`zip`/`tar`), `ocr` (`photo`/`video`/`pdf`), `visual_embed` (`photo`/`video`); `<type>:<attr>` scopes supported. Archives are inspected read-only (never extracted).
- **Logs:** One `runtime_logs` table inside `catalog.sqlite3` (no separate file; no content/EXIF/GPS/OCR/vectors). `--debug` adds skips/deferrals/probes.
- **Unsupported (exit 3, `ATTRIBUTE_UNSUPPORTED`):** `objects`, `summary_plain`, `summary_deep`, `transcript`.

## Token-efficient search & SHA inspection

```bash
sift --home <STATE> search --visual "Christmas tree" --fields id,media,date,score,at_ms,path --limit 12
sift --home <STATE> search --text "total" --kind receipt --year 2024 --fields id,date,total_candidate,path
sift --home <STATE> search --text "lease" --include-historical --fields id,media,path
sift --home <STATE> asset <SHA256_OR_PREFIX>
sift --home <STATE> inspect <HIT_ID>
```

## Visual contact sheets & deep inspection

```bash
sift --home <STATE> search --theme "winter morning" --limit 36 --contact-sheet /tmp/sheet.png
sift --home <STATE> contact-sheet --ids ID1,ID2,ID3 --out /tmp/grid.png [--cols 6] [--thumb 240]
sift --home <STATE> similar <HIT_ID> --limit 10 --fields id,media,date,score,path
sift --home <STATE> nearby <HIT_ID> --seconds 60
sift --home <STATE> why <HIT_ID>
```

## Warm batch mode

```bash
sift --home <STATE> batch --input requests.jsonl   # or --input - for stdin (max 500 lines, 16 KB/line)
```

## Exit codes & self-correcting errors

- `0`: success
- `1`: runtime, catalog, `not_found`, `stale_cursor`, `CATALOG_LOCKED`, `CATALOG_CORRUPT`, or boundary error
- `2`: invalid input (`INVALID_ARGS`, including clap parse errors)
- `3`: capability unavailable (`ATTRIBUTE_UNSUPPORTED`, `MODEL_MISSING`, `WORKER_UNAVAILABLE`, `NO_VECTOR`, `NO_TIMESTAMP`)

Stderr emits JSON with `ok`, `code`, `error`, `recoverable`, and `suggested_command`.
