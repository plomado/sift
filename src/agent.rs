use super::*;
use std::collections::BTreeMap;

pub const CLI_CONTRACT: &str = include_str!("../contracts/cli.json");
pub const ERRORS_CONTRACT: &str = include_str!("../contracts/errors.json");

pub const GUIDE_TEXT: &str = r#"Sift — Agent-Native Local Search (photos, videos, documents)
Originals are read-only and never modified. Keep --home and output PNGs outside source roots and repo checkouts. Never point Sift at a live Photos library.

DISCOVER (no catalog needed)
  sift guide          This manual (<1,000 tokens)
  sift capabilities   Check worker/OCR/visual models, limits, supported media
  sift schema         Machine-readable cli.json + errors.json contracts
  sift examples       Copy-paste JSON and batch workflows
  sift doctor         Probe Python worker, Tesseract OCR, ONNX models

UNDERSTAND A CATALOG
  sift status         Snapshot rev, source coverage, capabilities
  sift stats          Counts by media/kind, vectors, OCR, date range, GPS, dupes
  sift duplicates     Identical active files grouped by SHA-256 asset_id

INDEX (explicit directory only; safe to re-run)
  sift --home <STATE> index --source <ALIAS> --root <DIR> [--ocr] [--embed] [--dry-run] [--verify]

SEARCH (compact output saves tokens)
  sift --home <STATE> search --visual "Christmas tree" --fields id,media,date,score,path --limit 12
  sift --home <STATE> search --text "total" --kind receipt --year 2024 --fields id,date,total_candidate,path
  sift --home <STATE> search --theme "winter morning" --limit 36 --contact-sheet /tmp/sheet.png
  Filters: --text --visual --theme --kind (receipt|legal|invoice|unknown) --media (photo|video|document)
           --source --year --from YYYY-MM-DD --until YYYY-MM-DD --near LAT,LON,KM --limit 1..100 --cursor
  Fields:  id,hit_id,asset_id,media,date,captured_at,score,score_type,kinds,path,alias,source,at_ms,page,excerpt,total_candidate,gps,has_vector,locator

INSPECT & VISUAL REVIEW
  sift --home <STATE> inspect <HIT_ID>                     Evidence + resolved_paths + has_vector
  sift --home <STATE> similar <HIT_ID> --limit 10          Visual neighbors from stored vectors (no worker)
  sift --home <STATE> nearby <HIT_ID> --seconds 60         Video frames or photos near same time
  sift --home <STATE> why <HIT_ID>                         Evidence provenance
  sift --home <STATE> contact-sheet --ids ID1,ID2 --out /tmp/grid.png [--cols 6] [--thumb 240]
  Max 36 thumbnails per contact sheet. Inspect one image before reading originals.

BATCH (keeps SQLite + Python worker warm)
  sift --home <STATE> batch --input requests.jsonl   (or --input - for stdin; max 500 lines)
  Line format: {"id":"q1","op":"search","visual":"snow","fields":"id,date,score","limit":5}
  Per-line errors never abort the batch.

ERRORS & EXIT CODES
  0 ok | 1 runtime/catalog/not_found | 2 invalid_input | 3 capability_unavailable
  Stderr JSON includes: ok, code, error, recoverable, suggested_command.
"#;

pub fn capabilities() -> Value {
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
            "self_correcting_errors": true
        },
        "media": {
            "photo": ["png", "jpg", "jpeg", "heic", "heif", "webp"],
            "video": ["mp4", "mov"],
            "document": ["pdf", "docx", "md", "txt"]
        },
        "kinds": ["receipt", "legal", "invoice", "unknown"],
        "commands": [
            "guide", "capabilities", "schema", "examples", "doctor",
            "index", "status", "stats", "duplicates",
            "search", "inspect", "why", "nearby", "similar",
            "contact-sheet", "batch", "serve"
        ],
        "limits": {
            "max_search_limit": 100,
            "max_contact_sheet_ids": 36,
            "max_contact_sheet_cols": 12,
            "min_contact_sheet_thumb": 64,
            "max_contact_sheet_thumb": 512,
            "max_batch_lines": 500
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
                "name": "christmas_film_selection",
                "commands": [
                    "sift --home <STATE> search --theme \"Christmas morning\" --fields id,media,date,score,at_ms,path --limit 36 --contact-sheet <OUT_PNG>",
                    "sift --home <STATE> similar <HIT_ID> --limit 10 --fields id,media,date,score,path",
                    "sift --home <STATE> nearby <HIT_ID> --seconds 60",
                    "sift --home <STATE> inspect <HIT_ID>"
                ]
            },
            {
                "name": "receipt_totals",
                "commands": [
                    "sift --home <STATE> search --kind receipt --year 2024 --fields id,date,total_candidate,path --limit 25"
                ]
            },
            {
                "name": "legal_clauses",
                "commands": [
                    "sift --home <STATE> search --kind legal --text \"governing law\" --fields id,page,excerpt,path --limit 20"
                ]
            },
            {
                "name": "warm_batch",
                "commands": [
                    "sift --home <STATE> batch --input -"
                ],
                "stdin_jsonl": [
                    {"id": "s1", "op": "stats"},
                    {"id": "s2", "op": "search", "kind": "receipt", "fields": "id,date,path", "limit": 5},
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
        .contains("visual index or model missing")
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
