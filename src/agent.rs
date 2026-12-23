use super::*;
use std::collections::BTreeMap;

pub const CLI_CONTRACT: &str = include_str!("../contracts/cli.json");
pub const ERRORS_CONTRACT: &str = include_str!("../contracts/errors.json");

pub const GUIDE_TEXT: &str = r#"Sift — Agent-Native Local Search (photos, videos, documents)
Originals are read-only and never modified. SHA-256 is the content fingerprint (asset_id); file paths are observations (current vs historical). Keep local catalogs and contact sheets outside source roots and repo checkouts. Never point Sift at a live Photos library.

DISCOVER (no catalog needed)
  sift guide          This manual (<1,000 tokens)
  sift capabilities   Check worker/OCR/visual models, attributes, limits
  sift schema         Machine-readable cli.json + errors.json contracts
  sift examples       Copy-paste JSON and batch workflows
  sift plugins [--stale] [--human]   List core, optional probationary & external plugins (+ stale counts with --home)
  sift doctor         Probe Python worker, Tesseract OCR, ONNX models

UNDERSTAND A CATALOG
  sift status [--human]         Snapshot rev, source coverage, capabilities, failed files
  sift stats [--human]          Counts by media/kind/plugin, observations, vectors, dates, GPS
  sift logs [--run-id ID] [--level debug|info|warn|error] [--after-id N] [--limit 100] [--live] [--human]
  sift duplicates     Identical active files grouped by SHA-256 asset_id

INDEX (explicit folder or --file; safe to resume; partial scans never prune)
  sift --home <STATE> index --source <ALIAS> --root <DIR> --attributes none [--debug]
  sift --home <STATE> index --source <ALIAS> --root <DIR> [--attributes photo:visual_embed,pdf:ocr,txt:native_text]
  sift --home <STATE> index --source <ALIAS> --root <DIR> [--subdir <DIR>...] [--exclude <NAME_OR_REL>...] --min-size 1M --sort size-desc --max-files 5 --dry-run [--human]  # zero-write preview
  sift --home <STATE> index --source <ALIAS> --file <PATH> [--file <PATH>...] [--root <DIR>] --no-prune
  Staged snapshot (single-writer DELETE-mode SQLite, local 0700 work dir, zero WAL/SHM on share):
  sift --home <SHARE_DIR> --storage staged --work-dir <LOCAL_0700> index --source <ALIAS> --root <DIR> --allow-home-in-root --min-size 1M --sort size-desc --max-files 5 --attributes none
  SHA-only: --attributes none (exclusive; hashes arbitrary regular files as media="other"; skips Python worker completely; never downgrades enriched SHAs)
  --all-files hashes arbitrary regular files alongside extracted media/docs; media-only scans never prune "other" rows
  Core plugins: metadata (all non-other), native_text (docs/email/archive), ocr (photo/video/pdf), visual_embed (photo/video)
  Use --plugins (alias for --attributes) and optional --plugin-dir <DIR> (non-symlink, non-group/world-writable executables)
  Optional <type>:<plugin> scopes: photo, video, document, email, archive, pdf, docx, txt, md, csv, json, html, xml, xlsx, eml, mbox, zip, tar
  Versioning: every indexed record stores plugin_id + plugin_version; upgrades re-run only affected files and preserve sibling vectors/OCR
  Optional probationary (disabled by default, zero bundled downloads): audio_transcript
  Unproven / not added unless real use proves search value (exit 3): objects, summary_plain, summary_deep
  Logs live in one runtime_logs table inside catalog.sqlite3 (no file contents/EXIF/GPS/OCR/vectors; --live reads local staged work_dir during writes)
  Exclusions: dotfiles/dotdirs, .photoslibrary, staged --home, symlinks, FIFOs/sockets/devices. Unreadable subtrees emit exit 4 + enumeration_complete:false and never prune unobserved entries.

SEARCH (compact output saves tokens)
  sift --home <STATE> search --visual "Christmas tree" --fields id,media,date,score,path --limit 12
  sift --home <STATE> search --text "total" --kind receipt --year 2024 --fields id,date,total_candidate,path
  sift --home <STATE> search --text "lease" --group-by-file --human
  sift --home <STATE> search --text "lease" --include-historical --fields id,media,path
  Filters: --text --visual --theme --kind --media --source --plugin --year --from --until --near LAT,LON,KM --limit 1..100 --cursor --include-historical --group-by-file --human --contact-sheet <OUT_PNG>
  Natural queries: unquoted cardinals (0..99, compounds), ordinals (1st..12th), month abbrevs, bidirectional dates (october 8 <-> 10/08, 05/03/2025 <-> May 3 2025), safe singular/plural & apostrophe stems (lowes -> lowe), comma-money, and bare non-year 4+ digit integers (2450, 12500) expand safely; quoted "..." stays literal.

INSPECT BY HIT OR SHA & VISUAL REVIEW
  sift --home <STATE> asset <SHA256_OR_PREFIX> [--human]    Attributes + current/historical locations
  sift --home <STATE> inspect <HIT_OR_PREFIX> [--human]     Evidence + locations + attributes + has_vector
  sift --home <STATE> why <HIT_OR_PREFIX> [--human]         Stored match reason, plugin/version, evidence
  sift --home <STATE> similar <HIT_OR_PREFIX> --limit 10    Visual neighbors (no worker startup)
  sift --home <STATE> nearby <HIT_OR_PREFIX> --seconds 60   Adjacent frames or capture times
  sift --home <STATE> contact-sheet --ids ID1,ID2 --out <OUT_PNG> [--cols 6] [--thumb 240]

BATCH (keeps SQLite + Python worker warm; max 500 lines, 16 KB/line)
  sift --home <STATE> batch --input requests.jsonl   (or --input - for stdin)
  Line: {"id":"q1","op":"search","visual":"snow","fields":"id,date,score","limit":5}

ERRORS & EXIT CODES
  0 ok | 1 runtime/catalog/not_found/locked/corrupt | 2 invalid_input | 3 capability_unavailable | 4 partial/incomplete
  Stderr JSON includes: ok, code, error, recoverable, suggested_command.
"#;

pub fn capabilities(registry: &plugin::PluginRegistry) -> Value {
    let mut worker_ok = false;
    let mut ocr_ok = false;
    let mut visual_ok = false;
    let models_set = std::env::var_os("SIFT_MODELS").is_some();
    if let Ok(mut w) = Worker::start() {
        if w.call(json!({"probe": true, "ocr": false, "embed": false}))
            .is_ok()
        {
            worker_ok = true;
            ocr_ok = w
                .call(json!({"probe": true, "ocr": true, "embed": false}))
                .is_ok();
            visual_ok = models_set
                && w.call(json!({"probe": true, "ocr": false, "embed": true}))
                    .is_ok();
        }
    }
    json!({
        "tool": "sift",
        "version": env!("CARGO_PKG_VERSION"),
        "features": {
            "native_text": true,
            "metadata": true,
            "worker": worker_ok,
            "ocr": ocr_ok,
            "visual": visual_ok,
            "models_env_set": models_set,
            "compact_fields": true,
            "similar": true,
            "contact_sheet": worker_ok,
            "batch": true,
            "self_correcting_errors": true,
            "staged_storage": true,
            "partial_size_index": true,
            "specific_file_index": true,
            "selectable_attributes": true,
            "sha_only_mode": true,
            "arbitrary_file_sha_only": true,
            "resilient_enumeration": true,
            "scoped_attributes": true,
            "in_db_runtime_logs": true,
            "sha_observations": true,
            "versioned_plugins": true,
            "external_plugins": true
        },
        "arbitrary_regular_files_media": "other",
        "plugins": registry.list(),
        "attributes": {
            "none_mode": "none",
            "implemented": ingest::IMPLEMENTED_ATTRS,
            "optional_probationary": ingest::OPTIONAL_PROBATIONARY_ATTRS,
            "unsupported": ingest::UNSUPPORTED_ATTRS,
            "scopes": ingest::ATTR_SCOPES,
            "applicability": {
                "photo": ["metadata", "ocr", "visual_embed"],
                "video": ["metadata", "ocr", "visual_embed"],
                "pdf": ["metadata", "native_text", "ocr"],
                "docx": ["metadata", "native_text"],
                "txt": ["metadata", "native_text"],
                "md": ["metadata", "native_text"],
                "csv": ["metadata", "native_text"],
                "json": ["metadata", "native_text"],
                "html": ["metadata", "native_text"],
                "xml": ["metadata", "native_text"],
                "xlsx": ["metadata", "native_text"],
                "eml": ["metadata", "native_text"],
                "mbox": ["metadata", "native_text"],
                "zip": ["metadata", "native_text"],
                "tar": ["metadata", "native_text"]
            }
        },
        "storage_modes": ["local", "staged"],
        "media": {
            "photo": ["png", "jpg", "jpeg", "heic", "heif", "webp"],
            "video": ["mp4", "mov"],
            "document": ["pdf", "docx", "md", "txt", "csv", "json", "html", "htm", "xml", "xlsx"],
            "email": ["eml", "mbox"],
            "archive": ["zip", "tar", "tgz"]
        },
        "kinds": ["receipt", "legal", "invoice", "email", "spreadsheet", "structured", "webpage", "archive", "unknown"],
        "commands": [
            "guide", "capabilities", "schema", "examples", "doctor", "plugins",
            "index", "status", "stats", "logs", "duplicates",
            "search", "inspect", "asset", "why", "nearby", "similar",
            "contact-sheet", "batch", "serve"
        ],
        "limits": {
            "max_search_limit": 100,
            "max_log_limit": 500,
            "max_contact_sheet_ids": 36,
            "max_contact_sheet_cols": 12,
            "min_contact_sheet_thumb": 64,
            "max_contact_sheet_thumb": 512,
            "max_batch_lines": 500,
            "max_batch_line_bytes": 16384
        }
    })
}

pub fn schema() -> Result<Value> {
    let cli: Value = serde_json::from_str(CLI_CONTRACT)?;
    let errors: Value = serde_json::from_str(ERRORS_CONTRACT)?;
    Ok(json!({"cli": cli, "errors": errors}))
}

pub fn examples() -> Value {
    json!({
        "version": env!("CARGO_PKG_VERSION"),
        "workflows": [
            {
                "name": "onboard",
                "commands": [
                    "sift guide",
                    "sift capabilities",
                    "sift --home <STATE> stats"
                ]
            },
            {
                "name": "staged_share_5file_sha_only_pilot",
                "commands": [
                    "sift --home <SHARE_SIFT_SUBDIR> --storage staged --work-dir <LOCAL_0700> index --source share --root <SHARE_ROOT> --allow-home-in-root --min-size 1M --sort size-desc --max-files 5 --attributes none --debug --dry-run",
                    "sift --home <SHARE_SIFT_SUBDIR> --storage staged --work-dir <LOCAL_0700> index --source share --root <SHARE_ROOT> --allow-home-in-root --min-size 1M --sort size-desc --max-files 5 --attributes none --debug",
                    "sift --home <SHARE_SIFT_SUBDIR> --work-dir <LOCAL_0700> logs --live --level info --limit 50",
                    "sift --home <SHARE_SIFT_SUBDIR> --work-dir <LOCAL_0700> status",
                    "sift --home <SHARE_SIFT_SUBDIR> --work-dir <LOCAL_0700> asset <SHA256>"
                ]
            },
            {
                "name": "specific_files_and_scoped_attribute_enrichment",
                "commands": [
                    "sift --home <STATE> index --source fam --root <DIR> --file <DIR>/a.jpg --attributes none",
                    "sift --home <STATE> index --source fam --root <DIR> --file <DIR>/a.jpg --attributes photo:metadata,photo:ocr,txt:native_text",
                    "sift --home <STATE> logs --run-id <RUN_ID> --level debug --limit 100",
                    "sift --home <STATE> search --include-historical --fields id,media,path --limit 25"
                ]
            },
            {
                "name": "christmas_film_selection",
                "commands": [
                    "sift --home <STATE> search --theme \"Christmas morning\" --fields id,media,date,score,at_ms,path --limit 36 --contact-sheet <OUT_PNG>",
                    "sift --home <STATE> similar <HIT_ID> --limit 10 --fields id,media,date,score,path",
                    "sift --home <STATE> nearby <HIT_ID> --seconds 60",
                    "sift --home <STATE> inspect <HIT_ID>"
                ]
            },
            {
                "name": "warm_batch",
                "commands": [
                    "sift --home <STATE> batch --input -"
                ],
                "stdin_jsonl": [
                    {"id": "s1", "op": "stats"},
                    {"id": "s2", "op": "asset", "sha": "<SHA256_OR_PREFIX>"},
                    {"id": "s3", "op": "search", "visual": "Christmas tree", "fields": "id,media,score,path", "limit": 10}
                ]
            }
        ]
    })
}

pub fn stats(c: &Connection) -> Result<Value> {
    let info = query::status(c)?;
    let total_sources = scalar(c, "SELECT count(*) FROM sources")?;
    let available_sources = info["sources"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter(|s| s["available"].as_bool() == Some(true))
                .count()
        })
        .unwrap_or(0);
    let total_assets = scalar(
        c,
        "SELECT count(DISTINCT hash) FROM files WHERE present=1 AND error IS NULL",
    )?;
    let total_files = scalar(
        c,
        "SELECT count(*) FROM files WHERE present=1 AND error IS NULL",
    )?;
    let failed_files = scalar(c, "SELECT count(*) FROM files WHERE error IS NOT NULL")?;
    let total_segments = scalar(c, "SELECT count(*) FROM segments")?;
    let with_vector = scalar(c, "SELECT count(*) FROM segments WHERE vector IS NOT NULL")?;
    let with_ocr = scalar(c, "SELECT count(*) FROM segments WHERE method='ocr'")?;
    let gps_count = scalar(
        c,
        "SELECT count(*) FROM assets WHERE lat IS NOT NULL AND lon IS NOT NULL",
    )?;
    let duplicate_groups = scalar(
        c,
        "SELECT count(*) FROM (SELECT hash FROM files WHERE present=1 AND error IS NULL GROUP BY hash HAVING count(*)>1)",
    )?;
    let (min_date, max_date): (Option<String>, Option<String>) = c.query_row(
        "SELECT min(substr(captured,1,10)), max(substr(captured,1,10)) FROM assets WHERE captured IS NOT NULL",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;

    let mut by_media = BTreeMap::<String, i64>::new();
    {
        let mut st = c.prepare(
            "SELECT a.media, count(DISTINCT a.hash) FROM assets a JOIN files f ON f.hash=a.hash WHERE f.present=1 AND f.error IS NULL GROUP BY a.media ORDER BY a.media",
        )?;
        let rows = st.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))?;
        for row in rows {
            let (m, n) = row?;
            by_media.insert(m, n);
        }
    }

    let mut by_kind = BTreeMap::<String, i64>::new();
    {
        let mut st = c.prepare(
            "SELECT j.value, count(*) FROM segments s, json_each(s.kinds) j GROUP BY j.value ORDER BY j.value",
        )?;
        let rows = st.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))?;
        for row in rows {
            let (k, n) = row?;
            by_kind.insert(k, n);
        }
    }

    let mut by_attribute = BTreeMap::<String, i64>::new();
    let mut by_plugin_version = BTreeMap::<String, i64>::new();
    if query::has_table(c, "asset_attributes") {
        let mut st = c.prepare(
            "SELECT attribute, count(*) FROM asset_attributes WHERE status='populated' GROUP BY attribute ORDER BY attribute",
        )?;
        let rows = st.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))?;
        for row in rows {
            let (a, n) = row?;
            by_attribute.insert(a, n);
        }
        if c.prepare("SELECT plugin_version FROM asset_attributes LIMIT 0")
            .is_ok()
        {
            let mut vst = c.prepare(
                "SELECT CASE WHEN plugin_version!='' THEN plugin_version ELSE extractor END, count(*)
                 FROM asset_attributes WHERE status='populated' GROUP BY 1 ORDER BY 1",
            )?;
            let vrows = vst.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?)))?;
            for row in vrows {
                let (v, n) = row?;
                by_plugin_version.insert(v, n);
            }
        }
    }

    let (obs_current, obs_historical) = if query::has_table(c, "observations") {
        (
            scalar(
                c,
                "SELECT count(*) FROM observations WHERE status='current'",
            )?,
            scalar(
                c,
                "SELECT count(*) FROM observations WHERE status='historical'",
            )?,
        )
    } else {
        (
            scalar(
                c,
                "SELECT count(*) FROM files WHERE present=1 AND hash IS NOT NULL",
            )?,
            scalar(
                c,
                "SELECT count(*) FROM files WHERE present=0 AND hash IS NOT NULL",
            )?,
        )
    };

    Ok(json!({
        "snapshot": info["snapshot"],
        "coverage": info["coverage"],
        "sources": {
            "total": total_sources,
            "available": available_sources
        },
        "files": {
            "active": total_files,
            "failed": failed_files
        },
        "assets": total_assets,
        "by_media": by_media,
        "by_attribute": by_attribute,
        "by_plugin_version": by_plugin_version,
        "observations": {
            "current": obs_current,
            "historical": obs_historical
        },
        "segments": {
            "total": total_segments,
            "with_vector": with_vector,
            "with_ocr": with_ocr
        },
        "by_kind": by_kind,
        "date_range": {
            "min": min_date,
            "max": max_date
        },
        "gps_assets": gps_count,
        "duplicate_groups": duplicate_groups,
        "capabilities": info["capabilities"]
    }))
}

pub fn error_json(msg: &str) -> (Value, i32) {
    let (code, exit_code, recoverable, suggested): (&str, i32, bool, Option<&str>) = if msg
        .contains("is unproven and intentionally not added")
        || msg.contains("is not implemented in this local preview")
        || msg.contains("plugin 'audio_transcript' is optional and probationary")
    {
        ("ATTRIBUTE_UNSUPPORTED", 3, true, Some("sift plugins"))
    } else if msg.contains("visual index or model missing")
        || msg.contains("model_missing_or_invalid")
    {
        (
            "MODEL_MISSING",
            3,
            true,
            Some("SIFT_MODELS=/path/to/models sift index --root <DIR> --embed"),
        )
    } else if msg.contains("Python worker")
        || msg.contains("extraction worker exited")
        || msg.contains("missing_tesseract")
        || msg.contains("missing_english")
    {
        ("WORKER_UNAVAILABLE", 3, true, Some("sift doctor"))
    } else if msg.contains("no_vector") {
        (
            "NO_VECTOR",
            3,
            true,
            Some("sift index --root <DIR> --embed"),
        )
    } else if msg.contains("no timestamp") {
        ("NO_TIMESTAMP", 3, false, None)
    } else if msg.starts_with("capability_unavailable") {
        ("CAPABILITY_UNAVAILABLE", 3, true, Some("sift capabilities"))
    } else if msg.starts_with("invalid") {
        ("INVALID_ARGS", 2, true, Some("sift schema"))
    } else if msg.starts_with("catalog_locked") {
        (
            "CATALOG_LOCKED",
            1,
            true,
            Some("Confirm no other writer is active before removing stale sift.lock"),
        )
    } else if msg.starts_with("catalog_corrupt") {
        ("CATALOG_CORRUPT", 1, false, Some("sift doctor"))
    } else if msg.contains("overlapping source, state or checkout")
        || msg.contains("refusing Photos library")
        || msg.contains("avoid '..' in state paths")
    {
        ("BOUNDARY_VIOLATION", 1, true, Some("sift guide"))
    } else if msg.contains("catalog unavailable") {
        (
            "CATALOG_MISSING",
            1,
            true,
            Some("sift index --home <STATE_DIR> --root <SOURCE_DIR>"),
        )
    } else if msg == "stale_cursor" {
        (
            "STALE_CURSOR",
            1,
            true,
            Some("sift search <same filters without --cursor>"),
        )
    } else if msg == "not_found" {
        (
            "NOT_FOUND",
            1,
            true,
            Some("sift search --limit 5 --fields id,media,path"),
        )
    } else {
        ("INTERNAL_ERROR", 1, false, Some("sift doctor"))
    };
    (
        json!({
            "ok": false,
            "code": code,
            "error": msg,
            "recoverable": recoverable,
            "suggested_command": suggested
        }),
        exit_code,
    )
}
