---
name: sift
description: Operate Sift, an offline agent-native CLI for searching local photos, videos, and documents without modifying originals. Use whenever searching media collections, finding visual matches, reading receipts/legal clauses, inspecting timestamps, running warm JSONL batches, or generating contact-sheet PNGs.
---

# Sift — Agent-Native Local Search

Sift indexes explicit local directories read-only and searches them offline. Originals are never modified. Never point Sift at a live Photos library or store `--home` or output PNGs inside source directories or git checkouts.

## Start here (no catalog required)

```bash
sift guide          # Compact (<1,000 token) operating manual
sift capabilities   # Check worker, OCR, visual model availability, limits
sift schema         # Machine-readable cli.json + errors.json contracts
sift examples       # Working workflows and batch JSONL examples
sift doctor         # Probe Python worker, Tesseract OCR, and ONNX models
```

## Understand a catalog

```bash
sift --home <STATE> status      # Snapshot revision, source coverage, backlog
sift --home <STATE> stats       # Asset counts, media, kinds, vectors, OCR, date range, GPS, dupes
sift --home <STATE> duplicates  # Identical active files grouped by SHA-256 asset_id
```

## Index explicitly (safe to resume)

```bash
sift --home <STATE> index --source <ALIAS> --root <DIR> [--ocr] [--embed] [--dry-run] [--verify]
```

## Token-efficient search

Use `--fields` to return compact column-aligned rows (`total`, `fields`, `results`) instead of full evidence objects:

```bash
sift --home <STATE> search --visual "Christmas tree" --fields id,media,date,score,at_ms,path --limit 12
sift --home <STATE> search --text "total" --kind receipt --year 2024 --fields id,date,total_candidate,path
sift --home <STATE> search --kind legal --text "governing law" --fields id,page,excerpt,path
```

Omit `--fields` when you need the full provenance `hits` schema.

## Visual contact sheets & deep inspection

Review up to 36 candidates in one image before touching individual originals:

```bash
sift --home <STATE> search --theme "winter morning" --limit 36 --contact-sheet /tmp/sheet.png
sift --home <STATE> contact-sheet --ids ID1,ID2,ID3 --out /tmp/grid.png [--cols 6] [--thumb 240]
sift --home <STATE> similar <HIT_ID> --limit 10 --fields id,media,date,score,path
sift --home <STATE> nearby <HIT_ID> --seconds 60
sift --home <STATE> inspect <HIT_ID>
sift --home <STATE> why <HIT_ID>
```

`similar` uses stored CLIP vectors directly with zero Python worker startup.

## Warm batch mode

Keep SQLite and the Python worker warm across up to 500 JSONL requests:

```bash
sift --home <STATE> batch --input requests.jsonl   # or --input - for stdin
```

Example line:

```json
{"id":"q1","op":"search","visual":"Christmas morning","fields":"id,media,date,score,path","limit":10}
```

Per-line errors never abort the batch.

## Exit codes & self-correcting errors

- `0`: success
- `1`: runtime, catalog, `not_found`, `stale_cursor`, or boundary error
- `2`: invalid input (`INVALID_ARGS`)
- `3`: capability unavailable (`MODEL_MISSING`, `WORKER_UNAVAILABLE`, `NO_VECTOR`, `NO_TIMESTAMP`)

Stderr emits JSON with `ok`, `code`, `error`, `recoverable`, and `suggested_command`.
