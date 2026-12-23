# CLI and API contract · draft v0.1

For implemented behavior, see [0.1 setup](setup.md) and [known gaps](verification.md). This document includes future commands. Model installation, retry as a separate command, corrections, profile management and source administration remain planned. The binary is `sift`. Use a library call in-process for the CLI, including when no server is running. HTTP clients opt into `sift serve` separately. [OpenAPI](../contracts/openapi.json) specifies the read surface.

## Commands

| Invocation | Contract |
| --- | --- |
| `sift doctor` | Explain capabilities, versions, limits, runtime locations and missing dependencies. Redact local paths in shared reports. |
| `sift models install <profile>` | Explicit download or offline import with manifest verification. |
| `sift index --source <alias> --root <dir> [--dry-run] [--verify] [--stride-ms 5000]` | Inventory and index a selected folder. Dry run is nonmutating. Verify rehashes unchanged files. |
| `sift status` | Per-source availability, latest successful scan, last run counters, coverage and backlog. |
| `sift retry --source <alias>` | Requeue eligible failed jobs without replaying completed stages. |
| `sift search [filters] [--json]` | Search without opening source files. One JSON object on stdout. |
| `sift why <hit_id>` | Return evidence, rule or model version, competing labels and applicable decisions. |
| `sift nearby <hit_id> --seconds 30` | For a frame use the same video timeline. For a photo use known capture times. No timestamp means an explicit unavailable result. |
| `sift correct <hit_id> --field kind --set receipt` | Append a decision against the selected asset or segment. Support rejection and reset with history. |
| `sift source disable <alias>` | Hide the source from new queries immediately. |
| `sift source forget <alias>` | Preview impact. Require a separate explicit confirmation. Never remove source files. |
| `sift serve [--port 7318]` | Start a read-only service on 127.0.0.1. Refuse a non-loopback bind. |

Global `--home` and `--profile` choose state explicitly. Machine output uses UTF-8 JSON on stdout and diagnostics on stderr. No ANSI in JSON. Empty success is exit 0, invalid input 2, unavailable dependency 3, partial indexing 4, permissions 5, unexpected failure 1. Preserve completed work on interrupt and exit 130.

## Agent-native CLI (implemented)

Machine-readable contracts live in [cli.json](../contracts/cli.json) and [errors.json](../contracts/errors.json); agent operating guidance lives in [SKILL.md](../skills/sift/SKILL.md).

| Invocation | Contract |
| --- | --- |
| `sift guide [--json]` | Compact (<1,000 token) operating manual (plain text by default; works without a catalog). |
| `sift capabilities` | Report worker/OCR/visual availability, media types, kinds, commands, and limits (no catalog needed). |
| `sift schema` | Emit embedded `contracts/cli.json` and `contracts/errors.json`. |
| `sift examples` | Return copy-paste workflows and JSONL batch examples. |
| `sift stats` | Summarize counts by media/kind, vectors, OCR, date range, GPS, and duplicate groups. |
| `sift logs [--run-id ID] [--level debug\|info\|warn\|error] [--after-id N] [--limit 1..500] [--live]` | Read structured progress and debug events from the single in-DB `runtime_logs` table (also supported as batch op `"logs"`). |
| `sift search [filters] --fields CSV [--contact-sheet OUT.png] [--include-historical]` | Compact column-aligned rows (`total`, `fields`, `results`) and optional numbered sheet (up to 36 hits). `--include-historical` also surfaces moved/replaced/pruned observations. Omitting `--fields` preserves the full `hits` schema. |
| `sift inspect <hit_id>` | Return full evidence, `resolved_paths`, `locations` (`current` / `historical`), `attributes`, and `has_vector`. |
| `sift asset <sha256_or_prefix>` | Look up a content fingerprint by SHA-256 (or 8+ hex prefix) with `attributes`, `locations` (`current` / `historical`), and `segments`. |
| `sift similar <hit_id> [--limit N] [--media M] [--fields CSV]` | Rank visual neighbors from stored CLIP vectors with zero Python worker startup. |
| `sift contact-sheet --ids ID1,... --out OUT.png [--cols 6] [--thumb 240]` | Render 1–36 numbered thumbnails into one atomic PNG outside source roots and checkout. |
| `sift batch --input <PATH|->` | Run up to 500 JSONL requests against one warm catalog snapshot and Python worker with per-line error isolation. |

## SHA-first identity, selectable attributes, staged catalogs, and in-DB runtime logs (schema v3)

- **Content fingerprint & observations:** Each unique file's SHA-256 is its primary `asset_id`. Copies share one SHA across multiple `current` observations; editing a file creates a new SHA and transitions the previous SHA's observation at that path to `historical`. `observations` records `first_seen`, `last_seen`, `last_generation`, and `status` (`current` | `historical`).
- **Folder or specific files & partial size-ordered indexing:** `sift index` accepts a folder (`--root <DIR>`), optional repeatable `--subdir <DIR>` (restricts traversal inside `--root` while preserving canonical root-relative paths) and `--exclude <NAME_OR_REL_PATH>` (skips matching entry names or root-relative paths before stat/descend), or repeatable `--file <PATH>` (and a single positional regular file). `--min-size`, `--sort <name|size-desc|size-asc>`, `--max-files`, `--no-prune`, `--subdir`, `--exclude`, and `--file` automatically run in **partial mode**: unscanned or excluded entries are never marked absent/historical, `sources.last_complete` is untouched, and `status.coverage` reports `"partial"`. `--dry-run` returns `selected_preview` (up to 50 entries).
- **Selectable attributes & file-type-aware applicability (not layers):**
  - **True SHA-and-location-only mode (`--attributes none`) & arbitrary regular files (`--all-files`):** `--attributes none` cannot be combined with other attributes, `--ocr`, or `--embed` (exit `2`). **Never starts the Python worker** — skips EXIF, GPS, image/video decoding, OCR, and embeddings completely. With `--attributes none` (or explicitly via `--all-files` on mixed runs), Sift safely SHA-hashes **arbitrary regular file types** (including `.zip`, `.psd`, `.bin`, extensionless, and 0-byte files) as `media: "other"` using `O_NOFOLLOW | O_NONBLOCK` and an `f.metadata()?.is_file()` check. No extractor attribute ever applies to `"other"`, and later media-only full scans exclude `media='other'` rows from pruning so SHA-only records stay intact. Writes `assets(hash, media, 'sha-only', NULL, NULL, NULL)` + `files` + `observations` (zero `segments`/`words`/`asset_attributes`), never downgrades already-enriched SHAs, and reports `status.capabilities: ["sha_only"]`. Text/visual `search` returns 0 hits for `"other"` (use `asset <SHA>`, `stats`, `status`, and `duplicates`).
  - **Exclusions & size semantics:** Excluded before stat/open: entries starting with `.`, `.photoslibrary` bundles, the staged `--home` subdirectory (`--allow-home-in-root`), symlinks (never followed), and non-regular special files (FIFOs, sockets, block/char devices). Size filters use logical `st_size` bytes (`1M`/`1MiB` = `1,048,576`, `1MB` = `1,000,000`), inclusive (`>=`).
  - **Resilient remote-tree enumeration:** Iterative DFS replaces `WalkDir` with bounded retries (initial + 2 retries at `25 ms` / `50 ms`) on retryable errors (`ENOENT`, `ESTALE`, `EINTR`, `EAGAIN`). If a directory fails `read_dir`, a single directory entry errors during iteration/`file_type()`, a file fails `stat`, or a path is non-UTF-8, Sift logs `warn/walk_error` (capped at 100 stored records), emits `info/walk_progress` every 1,000 visited entries or 5 s, and **continues** instead of aborting or dropping sibling entries. Any `walk_errors > 0` or per-file IO failure forces `enumeration_complete: false` (or `partial: true`), `selection_scope: "partial_readable_subtrees_only"`, warnings `incomplete_enumeration` (and `selection_not_globally_complete` when sorting or `--max-files` is used), exit `4`, `status.coverage: "partial"`, and **disables pruning** so unobserved entries are never marked absent or historical. Note: live runs open `runtime_logs` before walking so `walk_progress`/`walk_error` stream immediately; if the root is unreadable or empty, `start`/`empty_source` may be logged in local `runtime_logs` while `assets`, `files`, `observations`, `sources`, and `revision` remain untouched (and staged mode drops `sift.lock` without publishing to the share).
  - **Global & scoped selection (`--attributes <CSV>`):** Accepts global names (`metadata`, `native_text`, `ocr`, `visual_embed`; aliases `visual`/`embed`) and optional `<scope>:<attr>` entries (`photo`, `video`, `document`, `email`, `archive`, `pdf`, `docx`, `txt`, `md`, `csv`, `json`, `html`, `xml`, `xlsx`, `eml`, `mbox`, `zip`, `tar`). Applicable attributes are resolved per file:
    - `photo`: `metadata`, `ocr`, `visual_embed`
    - `video`: `metadata`, `ocr`, `visual_embed`
    - `pdf`: `metadata`, `native_text`, `ocr`
    - `docx`, `txt`, `md`, `csv`, `json`, `html`, `xml`, `xlsx`: `metadata`, `native_text`
    - `email` (`eml`, `mbox`): `metadata`, `native_text` (safe stdlib headers/body + attachment metadata)
    - `archive` (`zip`, `tar`, `tgz`): `metadata`, `native_text` (read-only member inventory; never extracts to disk)
  - Unapplicable global attributes are recorded as `not_applicable` without failing (e.g. document-only `visual_embed` does not require `SIFT_MODELS`). Files whose scoped selection produces zero applicable attributes run SHA-and-location-only with zero Python worker startup. Enriching an existing SHA preserves previously populated attributes.
  - **Planned / unsupported (fail cleanly with exit `3` / `ATTRIBUTE_UNSUPPORTED`, no cloud calls):** `objects`, `summary_plain`, `summary_deep`, `transcript`.
- **Staged share-home catalogs (`--storage staged`):**
  - Default `--storage local` keeps the existing safeguards (`0700` owner-only home, disjoint from `--root`, live local SQLite WAL).
  - `--storage staged` builds and updates SQLite **only** in a local `0700` `--work-dir` (default `~/.local/share/plomado/sift-stage/<sha256-16>`), checkpoints to `PRAGMA journal_mode=DELETE`, runs `PRAGMA integrity_check`, and atomically publishes a single `catalog.sqlite3` plus SHA-256 manifest (`sift-staged.json`) with **zero `-wal`/`-shm` sidecars** on the share. Reads verify `sift-staged.json` and sync/reuse a local `0700` `read-cache`.
  - `--allow-home-in-root` requires `--storage staged`, requires `--home` to be a proper subdirectory strictly inside `--root`, refuses non-Sift entries inside `--home`, and excludes `--home` from traversal.
  - **Honest limits:** Single-writer only (`O_EXCL` `sift.lock` prevents accidental concurrent staged runs, not multi-host SMB advisory locking guarantees); share permissions are not guaranteed `0700` (emits `shared_home_non_0700_rely_on_share_acls` warning — rely on share ACLs); live SMB dialect behavior remains unverified until an explicit pilot run.
- **In-DB runtime log stream (`runtime_logs`, no separate log files):**
  - All progress and debug output is stored inside **one** `runtime_logs` table in `catalog.sqlite3` (`id`, `run_id`, `at`, `level`, `stage`, `source`, `path`, `asset_id`, `message`, `detail`), indexed on `(run_id, id)` and `(level, id)`. Every `index` run returns its `run_id`. Passing `--debug` on `index` adds `debug` events (`file_skip`, `file_deferred`, `worker_probe`); without `--debug`, `info`/`warn`/`error` lifecycle and per-file events are recorded.
  - **Privacy / SHA-only guarantee:** `runtime_logs` stores operational fields only (relative path, SHA-256 `asset_id`, byte size, media/subtype, attributes, counters, elapsed ms, error reason codes) — **never** file contents, extracted/OCR text, EXIF, GPS, or embedding vectors. In `--attributes none` mode, no Python worker is started and no `worker_probe` events are emitted.
  - **Live visibility & crash behavior:**
    - **Local WAL mode (`--storage local`):** `sift logs` reads `catalog.sqlite3` concurrently in WAL read-only mode while `index` is actively committing per-file transactions. On crash, all committed events remain intact in `runtime_logs` for inspection via `--run-id`.
    - **Staged mode (`--storage staged`):** Normal reads (including `sift logs` without `--live`) check `sift.lock` (including during the initial run before `sift-staged.json` exists) and fail with `CATALOG_LOCKED` while a writer holds the lock. With `--live`, `sift logs --live` reads the local `0700` `--work-dir/catalog.sqlite3` directly without failing on `sift.lock` and without reading `catalog.sqlite3` from the share (`source_db: "staged_live_workdir"`, `active_lock: true|false`). Staged runs log `staged_ready` before publishing (and `staged_publish_failed` if checkpoint/journal/integrity preflight fails); holding an open `--live` read snapshot during the exact instant of `PRAGMA wal_checkpoint(TRUNCATE)` can briefly contend and return `CATALOG_LOCKED`. If the writer crashes before publishing `sift-staged.json`, committed in-progress logs stay visible locally via `sift logs --live` (and the previously published share snapshot remains unchanged at its prior manifest SHA-256); once the stale `sift.lock` is confirmed dead and removed, resuming with the same `--work-dir` preserves prior `runtime_logs` and publishes them on completion. Note: `--live` only exposes the local `--work-dir` on the writer host — other hosts cannot see uncommitted staged logs until publish.
- **Schema v1/v2 → v3 migration & rollback:** Opening a v1 catalog for write runs in-transaction forward migrations creating `observations`, `asset_attributes`, and `runtime_logs` (`PRAGMA user_version=3`); opening a v2 catalog adds `runtime_logs` (`v2 → v3`). Read-only opens remain compatible with v1 and v2 catalogs (returning empty `entries` from `sift logs`). To roll back, restore the stopped catalog directory from a backup taken before upgrading.

Errors write self-correcting JSON (`ok`, `code`, `error`, `recoverable`, `suggested_command`) to stderr with exit codes `1` (runtime/catalog/not_found/boundary/locked/corrupt), `2` (invalid input), and `3` (capability unavailable).

## Search correspondence

Each CLI option maps to the same snake_case key in the search request. The `--near LAT,LON,KM` convenience syntax maps to `near` with `lat`, `lon` and `km`. Dates use ISO calendar dates and a half-open interval. With `--year` use capture-local time and exclude unknown years. `--text` is a literal phrase. `--visual` ranks image and frame content. `--kind` selects a supported document label. `--theme` selects an inferred or confirmed event. `--source` restricts occurrence visibility. `--limit` defaults to 25, maximum 100. `--cursor` continues a snapshot. No filters lists the most recent captures with bounded pagination.

```sh
sift search --kind legal --text "automatic renewal" --limit 5 --json
sift search --media photo --kind receipt --text "Northline"
sift search --media video --visual "opening presents" --year 2019
sift search --theme christmas --year 2019 --near 35,-80,25
```

The first query maps to `POST /v1/search` with this invented request.

```json
{"kind":"legal","text":"automatic renewal","limit":5}
```

```json
{
  "snapshot":"snap_12",
  "coverage":"complete",
  "warnings":[],
  "next_cursor":null,
  "hits":[{
    "hit_id":"hit_42",
    "asset_id":"asset_a",
    "segment_id":"seg_7",
    "media":"document",
    "kinds":["legal"],
    "sources":[{"alias":"archive","path":"demo/lease.pdf","available":true}],
    "locator":{"type":"page","page":7},
    "captured_at":null,
    "evidence":[
      {"method":"native_text","version":"parser-1","field":"text","excerpt":"Section 8. Automatic renewal requires written consent."},
      {"method":"rule","version":"legal-1","field":"kind","excerpt":"Lease agreement • parties • governing law"}
    ]
  }]
}
```

Paths are relative to the authorized source. A hit ID must keep resolving to its exact segment within the retained generation. If history has been purged, return an explicit not-found error. Stable asset IDs survive path changes.

## Service boundary

- Authenticate all endpoints with a per-profile bearer token held outside the repository. Reject unauthorized callers before catalog lookup. Forbid wildcard CORS, enforce expected Host, refuse cross-origin browser requests, disable access log bodies and return `Cache-Control: no-store`.
- Search uses POST to avoid disclosing queries in URLs. It never mutates the index. No endpoints for indexing arbitrary paths, arbitrary SQL, launching processes, serving files, or downloading originals.
- Unknown parameters and incompatible combinations are errors. Limit request size, concurrency and execution time. An expired cursor returns 409. Missing visual support returns 503. Partial coverage returns 200 with explicit warnings.
- Keep additive fields compatible within v1. Clients ignore unknown response keys. Require a new major contract for changed units, field meaning or removal. Use the same fixtures for the CLI, in-process calls and HTTP tests.

## Versioned plugins (schema v4)

- **Core built-in plugins:** `metadata/1.0.0`, `native_text/3.1.0`, `ocr/1.5.0`, and `visual_embed/1.0.0`. Every indexed row in `asset_attributes`, `segments`, and `plugin_records` stores `plugin_id` and `plugin_version` (plus `vector_plugin_version` on vector segments). `ocr/1.5.0` adds lightweight projection-variance deskew (clamped strictly to `±10°`, min `2°`, converting non-RGB/L modes safely to RGB) on light document/receipt scans when row variance peaks off-axis (`> 1.30×`) and the deskewed read never regresses financial signals, numeric dates (2- or 4-digit year), or single-letter noise while keeping at least 85% of baseline words, plus natural-casing scoring on `90°/180°/270°` rotated scans to reject upside-down gibberish. External plugin failures are isolated whenever core extraction, an already-populated plugin record, or another plugin succeeded: healthy records commit and stay searchable, the failed plugin is recorded with `status='failed'` (surfaced in `status --human`, `plugins --human`, `inspect --human`, and `asset --human`), unchanged plugin versions do not loop infinitely, and bumping the plugin version automatically marks and retries the failed asset. `native_text/3.1.0` emits per-message locators for `.mbox` (`#msg=N`), per-sheet locators for `.xlsx` (`#sheet=NAME`), and `from`/`subject` inside `email_meta` for `.eml`/`.mbox`. Archive inspection (`.zip`/`.tar`/`.tgz`) remains read-only member inventory listing without extracting or searching nested file contents.
- **Optional probationary plugin:** `audio_transcript/0.1.0-probation` is disabled by default with zero bundled downloads. It may be supplied only via an explicit local external provider and must prove retrieval value on a real footage search before graduating.
- **Unproven capabilities intentionally omitted:** `objects`, `summary_plain`, and `summary_deep` are refused (exit `3`, `ATTRIBUTE_UNSUPPORTED`) unless a real usage loop proves they help find a file.
- **External subprocess plugins:** Loaded only from explicit `--plugin-dir <DIR>` (`SIFT_PLUGIN_DIR`). Directories and executables must not be symlinks, must not be group/world-writable (`mode & 0o022 == 0`), must not overlap source roots, never receive `SIFT_TOKEN`, run with `--manifest` (5s / 64 KB cap) and stdin JSON `{"op":"run",...}` (30s / 4 MB cap), and cannot override core built-in IDs.
- **Selective version upgrades:** Re-indexing compares stored `plugin_version` against active versions per applicable plugin. Only missing or stale plugins re-run on affected files; unaffected files skip as `unchanged`, and sibling outputs (such as existing CLIP vectors during an OCR upgrade or existing OCR text during a vector upgrade) are preserved in place without recomputation.
- **Discovery & search ergonomics:** Use `sift plugins [--stale] [--human]` (with or without `--home`; shows stored stale versions, distinguishes `active_stale_assets` vs `historical_stale_assets` because `index` only re-runs active files, and prints concrete source upgrade hints including stale default and opt-in external plugins), `sift index --plugins <CSV> [--dry-run] [--human]` (when a catalog already exists — or an already-synced local `read-cache` for staged catalogs — and `--verify` is not set, `--dry-run` inspects it zero-write without locks/copies/hashing and previews `selected_slice` via `catalog_preview`: `would_index`, `would_add`/`new_paths`, `would_edit`/`edited_paths`, `would_upgrade`/`upgrade_by_plugin` (including previously failed plugins whose version was bumped), `unchanged`, and `previous_failed`; non-dry `index --human` also shows `removed` when files were dropped), `sift status [--human]` (lists failed files and reasons with total count), `sift stats [--human]`, `sift logs [--human]`, `sift search --plugin <PLUGIN_ID> [--group-by-file] [--human]` (prints 8-char `hit:`/`sha:` prefixes), `sift inspect <HIT_OR_PREFIX> [--human]`, `sift why <HIT_OR_PREFIX> [--human]`, `sift asset <SHA> [--human]`, and compact fields `page`, `at_s`, `jump`, `match_reason`, `matched_excerpt`, `matched_segments`, `other_matches`, `asset_state`, `locations_count`, `plugin`, and `plugin_version`. `inspect`, `why`, `nearby`, and `similar` accept 8+ hex `hit_id` prefixes (case-insensitive; ambiguous prefixes rejected; `contact-sheet --ids` still takes full IDs). Active searches emit `historical_only_matches` when lost/historical matches exist and `historical_locations` on hits with prior renamed/moved paths; `locations_count` counts active/current locations regardless of `--include-historical` (`--human` highlights `[offline]`, `[lost · last seen YYYY-MM-DD]`, `[replaced · last seen YYYY-MM-DD]` when a historical observation's exact path is now occupied by a different active SHA with `replaced: true` while keeping `asset_state: "lost"`, multiple copies/drives, and prior renamed paths). Unquoted multi-word `--text` queries use safe FTS5 `AND` matching with cardinal (`0..99`, compounds with adjacency `+`), ordinal (`1st..12th`), month-abbreviation, bidirectional date matching (`october 8` ↔ `10/08` / `2025-10-08`, full valid calendar numeric dates `05/03/2025` / `5/3/2025` / `2025-05-03` ↔ `May 3 2025`), safe singular/plural & apostrophe-stem equivalence (e.g., `policies` ↔ `policy`, `switches` ↔ `switch`, `taxes` ↔ `tax`, `lowes` → `lowe` matching `Lowe's`, including `-ss`/`-sses` (`address` ↔ `addresses`) and skipping `-us`/`-is`/`-as`/`-os`/`-ics` and invariants like `status`/`christmas`/`these`/`less`), comma-money, and bare non-year 4+ digit integer (`2450`, `12500`; `1800..=2100` and `1099` untouched) expansion plus decoupled exact-phrase (`+2.0`) and decimal `total_candidate` (`+3.0`) boosts; quoted `"..."` queries stay literal.
- **Optional external `audio_transcript` plugin example:** [examples/plugins/audio_transcript_whisper.py](../examples/plugins/audio_transcript_whisper.py) wraps an already-installed local `whisper-cli` + `ffmpeg` using a user-supplied `SIFT_WHISPER_MODEL` (zero bundled downloads, refuses symlinks, never modifies originals). It remains `optional_probationary` and disabled by default even when present in `--plugin-dir` (only runs when explicitly opted in via `--plugins ...,audio_transcript`), and must prove retrieval value on real footage before graduating.
