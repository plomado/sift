---
name: sift
description: Operate Sift, an offline agent-native CLI for searching local photos, videos, and documents without modifying originals. Use for visual search, receipts/legal clauses, timestamps, versioned plugins, warm JSONL batches, and contact-sheet PNGs.
---

# Sift — Agent-Native Local Search

Sift indexes explicit folders or files read-only and searches offline. Originals are never modified. SHA-256 is the content fingerprint (`asset_id`); paths are `current` or `historical` observations. Never point Sift at a live Photos library.

## Start here (no catalog needed)

```bash
sift guide             # Compact (<1,000 token) manual
sift plugins [--stale] [--human] # List core, probationary & external plugins (+ stale counts)
sift capabilities      # Probe worker, OCR, models, plugins, limits
sift schema            # cli.json + errors.json contracts
sift examples          # Workflow and batch JSONL examples
sift doctor            # Probe Python worker, Tesseract, ONNX models
```

## Understand a catalog

```bash
sift --home <STATE> status [--human]  # Snapshot rev, coverage, failed files
sift --home <STATE> stats [--human]   # Counts by media, kind, plugin version, vectors, dates, GPS
sift --home <STATE> logs [--run-id ID] [--level debug|info|warn|error] [--after-id N] [--limit 100] [--live] [--human]
sift --home <STATE> duplicates  # Active duplicates by SHA-256 asset_id
```

## Index explicitly (partial scans never prune)

```bash
# SHA+location-only (zero Python worker; arbitrary regular files as media="other")
sift --home <STATE> index --source <ALIAS> --root <DIR> --attributes none

# Local WAL catalog with scoped plugins
sift --home <STATE> index --source <ALIAS> --root <DIR> --plugins photo:visual_embed,pdf:ocr,txt:native_text

# Partial size-ordered batch (unscanned files remain current)
sift --home <STATE> index --source <ALIAS> --root <DIR> [--subdir <D>...] [--exclude <X>...] --min-size 1M --sort size-desc --max-files 5 --attributes none --dry-run [--human]

# Specific files (enriches existing SHAs)
sift --home <STATE> index --source <ALIAS> --root <DIR> --file <DIR>/a.jpg --plugins photo:ocr,photo:visual_embed

# Staged DELETE-mode snapshot on share (zero WAL/SHM on share)
sift --home <SHARE_SUBDIR> --storage staged --work-dir <LOCAL_0700> index --source share --root <SHARE_ROOT> --allow-home-in-root --min-size 1M --sort size-desc --max-files 5 --attributes none --debug
sift --home <SHARE_SUBDIR> --work-dir <LOCAL_0700> logs --live --level info --limit 100
```

- **Versioned plugins:** Core built-ins: `metadata`, `native_text` (docs/email/archive), `ocr` (`photo`/`video`/`pdf`), `visual_embed` (`photo`/`video`). `--plugins` aliases `--attributes`; `<type>:<plugin>` scopes supported. Every record stores `plugin_id` + `plugin_version`; upgrades re-run only affected files and preserve sibling outputs. External plugins require `--plugin-dir` (non-symlink, non-group/world-writable). Archives are read-only.
- **Optional probationary:** `audio_transcript` (disabled by default, zero bundled downloads; must prove itself on real footage search).
- **Refused unproven (exit 3):** `objects`, `summary_plain`, `summary_deep`.
- **Safety & logs:** Skips dotfiles, `.photoslibrary`, staged `--home`, symlinks, FIFOs/sockets/devices. Transient walk errors retry 2x; unreadable subtrees exit `4` and never prune. One `runtime_logs` table inside `catalog.sqlite3` (no content/EXIF/GPS/OCR/vectors). `--dry-run` previews new, edited, upgrade (incl. bumped failed), and failed files zero-write.

## Search & inspect

```bash
sift --home <STATE> search --visual "Christmas tree" --fields id,media,date,score,at_s,path --limit 12
sift --home <STATE> search --text "meridian december 19" --group-by-file --human
sift --home <STATE> search --text "meridian december 19" --fields id,media,jump,match_reason,plugin,path
sift --home <STATE> search --text "\"exact phrase\"" --plugin dept_tagger --fields id,media,path
# Unquoted --text expands dates (oct 8 <-> 10/08, 05/03/2025 <-> May 3 2025), plurals, lowes->Lowe's, numbers.
sift --home <STATE> search --text "lease" --include-historical --fields id,media,path
sift --home <STATE> asset <SHA256_OR_PREFIX> [--human]
sift --home <STATE> inspect <HIT_OR_PREFIX> [--human]
sift --home <STATE> search --theme "winter morning" --limit 36 --contact-sheet /tmp/sheet.png
sift --home <STATE> contact-sheet --ids ID1,ID2 --out /tmp/grid.png [--cols 6] [--thumb 240]
sift --home <STATE> similar <HIT_OR_PREFIX> --limit 10 --fields id,media,date,score,path
sift --home <STATE> nearby <HIT_OR_PREFIX> --seconds 60
sift --home <STATE> why <HIT_OR_PREFIX> [--human]
sift --home <STATE> batch --input requests.jsonl   # max 500 lines, 16 KB/line
```

## Exit codes

- `0`: ok | `1`: runtime/catalog/`not_found`/`stale_cursor`/`CATALOG_LOCKED`/boundary | `2`: `INVALID_ARGS` | `3`: `ATTRIBUTE_UNSUPPORTED`/`MODEL_MISSING`/`WORKER_UNAVAILABLE`/`NO_VECTOR`/`NO_TIMESTAMP` | `4`: partial/incomplete

Stderr emits JSON with `ok`, `code`, `error`, `recoverable`, `suggested_command`.
