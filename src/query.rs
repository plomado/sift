use super::*;
use chrono::NaiveDate;
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Near {
    lat: f64,
    lon: f64,
    km: f64,
}
impl std::str::FromStr for Near {
    type Err = anyhow::Error;
    fn from_str(s: &str) -> Result<Self> {
        let p = s
            .split(',')
            .map(str::parse::<f64>)
            .collect::<std::result::Result<Vec<_>, _>>()?;
        ensure!(p.len() == 3, "expected lat,lon,km");
        Ok(Self {
            lat: p[0],
            lon: p[1],
            km: p[2],
        })
    }
}
fn km(a: f64, b: f64, c: f64, d: f64) -> f64 {
    let h = ((a - c).to_radians() / 2.).sin().powi(2)
        + a.to_radians().cos() * c.to_radians().cos() * ((b - d).to_radians() / 2.).sin().powi(2);
    12742. * h.clamp(0., 1.).sqrt().asin()
}
#[derive(clap::Args, Serialize, Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub struct Search {
    #[arg(long)]
    text: Option<String>,
    #[arg(long)]
    visual: Option<String>,
    #[arg(long)]
    theme: Option<String>,
    #[arg(long)]
    kind: Option<String>,
    #[arg(long)]
    media: Option<String>,
    #[arg(long)]
    source: Option<String>,
    /// Filter hits to those produced by a specific plugin ID
    #[arg(long)]
    plugin: Option<String>,
    #[arg(long)]
    year: Option<u32>,
    #[arg(long)]
    from: Option<String>,
    #[arg(long)]
    until: Option<String>,
    #[arg(long, allow_hyphen_values = true)]
    near: Option<Near>,
    #[arg(long)]
    limit: Option<usize>,
    #[arg(long)]
    cursor: Option<String>,
}
fn sources(c: &Connection) -> Result<Vec<(String, bool)>> {
    let mut s = c.prepare("SELECT alias,root,device FROM sources ORDER BY alias")?;
    let mut out = vec![];
    for row in s.query_map([], |r| {
        Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
        ))
    })? {
        let (alias, root, dev) = row?;
        let available = fs::metadata(root).is_ok_and(|m| format!("{}:{}", m.dev(), m.ino()) == dev);
        out.push((alias, available))
    }
    Ok(out)
}
fn snapshot(c: &Connection) -> Result<String> {
    Ok(format!("rev_{}", scalar(c, "SELECT n FROM revision")?))
}
pub fn status(c: &Connection) -> Result<Value> {
    let mut list = vec![];
    let mut partial = false;
    for (name, available) in sources(c)? {
        let (last, report, running): (Option<String>, Option<String>, bool) = c.query_row(
            "SELECT last_complete,report,running FROM sources WHERE alias=?",
            [&name],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )?;
        let counts: Value = serde_json::from_str(&report.unwrap_or_else(|| "{}".into()))?;
        partial |= running
            || !available
            || counts["failed"].as_u64().unwrap_or(0) > 0
            || counts["unsupported"].as_u64().unwrap_or(0) > 0
            || counts["filtered_out"].as_u64().unwrap_or(0) > 0
            || counts["deferred"].as_u64().unwrap_or(0) > 0
            || counts["partial"].as_u64().unwrap_or(0) > 0
            || counts["walk_errors"].as_u64().unwrap_or(0) > 0;
        list.push(json!({"alias":name,"available":available,"running":running,"last_complete":last,"counts":counts}));
    }
    let has_any = scalar(c, "SELECT EXISTS(SELECT 1 FROM assets)")? == 1;
    let has_extracted = scalar(
        c,
        "SELECT EXISTS(SELECT 1 FROM assets WHERE policy!='sha-only')",
    )? == 1;
    let capabilities = if has_any && !has_extracted {
        vec!["sha_only"]
    } else {
        let mut caps = vec!["native_text", "metadata"];
        let (has_ocr, has_visual) = if has_table(c, "asset_attributes") {
            (
                scalar(
                    c,
                    "SELECT EXISTS(SELECT 1 FROM asset_attributes WHERE attribute='ocr' AND status='populated')",
                )? == 1,
                scalar(
                    c,
                    "SELECT EXISTS(SELECT 1 FROM asset_attributes WHERE attribute='visual_embed' AND status='populated')",
                )? == 1,
            )
        } else {
            let mut st = c.prepare("SELECT DISTINCT policy FROM assets")?;
            let mut rr = st.query([])?;
            let (mut ocr, mut vis) = (false, false);
            while let Some(r) = rr.next()? {
                let p: String = r.get(0)?;
                ocr |= p.split(':').nth(1) == Some("true");
                vis |= p.split(':').nth(2) == Some("true");
            }
            (ocr, vis)
        };
        if has_ocr {
            caps.push("ocr");
        }
        if has_visual {
            caps.push("visual");
        }
        caps
    };
    let mut failed_files = vec![];
    let mut failed_files_total: i64 = 0;
    if has_table(c, "files") {
        failed_files_total = scalar(c, "SELECT count(*) FROM files WHERE error IS NOT NULL")?;
        let mut fst = c.prepare(
            "SELECT alias, path, error FROM files WHERE error IS NOT NULL ORDER BY alias, path LIMIT 20",
        )?;
        let mut fr = fst.query([])?;
        while let Some(r) = fr.next()? {
            failed_files.push(json!({
                "alias": r.get::<_, String>(0)?,
                "path": r.get::<_, String>(1)?,
                "reason": r.get::<_, String>(2)?
            }));
        }
    }
    let mut failed_plugins = vec![];
    let mut failed_plugins_total: i64 = 0;
    if has_table(c, "asset_attributes") {
        let has_plugin_cols = c
            .prepare("SELECT plugin_id, plugin_version FROM asset_attributes LIMIT 0")
            .is_ok();
        if has_plugin_cols {
            failed_plugins_total = scalar(
                c,
                "SELECT count(*) FROM asset_attributes WHERE status='failed'",
            )?;
            if failed_plugins_total > 0 {
                let sql = if has_table(c, "files") {
                    "SELECT a.attribute, a.plugin_version, a.detail,
                            (SELECT f.alias FROM files f WHERE f.hash=a.hash AND f.present=1 ORDER BY f.alias, f.path LIMIT 1),
                            (SELECT f.path FROM files f WHERE f.hash=a.hash AND f.present=1 ORDER BY f.alias, f.path LIMIT 1)
                     FROM asset_attributes a
                     WHERE a.status='failed'
                     ORDER BY a.attribute, a.hash LIMIT 20"
                } else {
                    "SELECT a.attribute, a.plugin_version, a.detail, NULL, NULL
                     FROM asset_attributes a
                     WHERE a.status='failed'
                     ORDER BY a.attribute, a.hash LIMIT 20"
                };
                let mut pst = c.prepare(sql)?;
                let mut pr = pst.query([])?;
                while let Some(r) = pr.next()? {
                    failed_plugins.push(json!({
                        "plugin_id": r.get::<_, String>(0)?,
                        "plugin_version": r.get::<_, String>(1)?,
                        "reason": r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                        "alias": r.get::<_, Option<String>>(3)?,
                        "path": r.get::<_, Option<String>>(4)?
                    }));
                }
                partial = true;
            }
        }
    }
    let mut obj = json!({"snapshot":snapshot(c)?,"coverage":if partial{"partial"}else{"complete"},"sources":list,"capabilities":capabilities,
    "backlog":scalar(c,"SELECT count(*) FROM sources WHERE running=1")?});
    if !failed_files.is_empty() {
        obj["failed_files"] = Value::Array(failed_files);
        obj["failed_files_total"] = json!(failed_files_total);
    }
    if !failed_plugins.is_empty() {
        obj["failed_plugins"] = Value::Array(failed_plugins);
        obj["failed_plugins_total"] = json!(failed_plugins_total);
    }
    Ok(obj)
}
pub fn duplicates(c: &Connection) -> Result<Value> {
    let mut s=c.prepare("SELECT hash,json_group_array(json_object('alias',alias,'path',path)) FROM (SELECT * FROM files WHERE present=1 AND error IS NULL ORDER BY alias,path) GROUP BY hash HAVING count(*)>1 ORDER BY hash")?;
    let mut rows = s.query([])?;
    let mut out = vec![];
    while let Some(r) = rows.next()? {
        let paths: Value = serde_json::from_str(&r.get::<_, String>(1)?)?;
        out.push(json!({"asset_id":r.get::<_,String>(0)?,"sources":paths}));
    }
    Ok(json!({"groups":out}))
}
fn validate(q: &Search) -> Result<()> {
    for x in [&q.text, &q.visual, &q.theme, &q.source, &q.cursor]
        .into_iter()
        .flatten()
    {
        ensure!(
            !x.trim().is_empty() && x.chars().count() <= 1024 && !x.contains('\0'),
            "invalid query string"
        )
    }
    if let Some(x) = &q.source {
        ensure!(
            x.len() <= 128
                && x.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-'),
            "invalid source"
        );
    }
    if let Some(p) = &q.plugin {
        ensure!(plugin::valid_plugin_id(p), "invalid plugin filter");
    }
    ensure!(
        matches!(
            q.kind.as_deref(),
            None | Some(
                "receipt"
                    | "legal"
                    | "invoice"
                    | "email"
                    | "spreadsheet"
                    | "structured"
                    | "webpage"
                    | "archive"
                    | "unknown"
            )
        ),
        "invalid kind"
    );
    ensure!(
        matches!(
            q.media.as_deref(),
            None | Some("photo" | "video" | "document" | "email" | "archive")
        ),
        "invalid media"
    );
    ensure!(
        matches!(q.year, None | Some(1..=9999)) && matches!(q.limit, None | Some(1..=100)),
        "invalid range"
    );
    for s in [&q.from, &q.until].into_iter().flatten() {
        ensure!(
            s.len() == 10 && NaiveDate::parse_from_str(s, "%Y-%m-%d").is_ok(),
            "invalid date"
        )
    }
    if let (Some(a), Some(b)) = (&q.from, &q.until) {
        ensure!(a < b, "invalid date interval")
    }
    if let Some(n) = &q.near {
        ensure!(
            n.lat.abs() <= 90. && n.lon.abs() <= 180. && n.km > 0. && n.km <= 20100.,
            "invalid near"
        )
    }
    ensure!(
        q.theme.is_none() || q.visual.is_none(),
        "invalid: use one visual prompt"
    );
    Ok(())
}

struct SearchOutcome {
    info: Value,
    warnings: Vec<&'static str>,
    total: usize,
    cursor: Option<String>,
    hits: Vec<Value>,
    historical_only_matches: usize,
}

pub fn search(c: &Connection, q: &Search, worker: &mut Option<Worker>) -> Result<Value> {
    search_with_opts(c, q, worker, false)
}

pub fn search_with_opts(
    c: &Connection,
    q: &Search,
    worker: &mut Option<Worker>,
    include_historical: bool,
) -> Result<Value> {
    search_with_opts_grouped(c, q, worker, include_historical, false)
}

pub fn search_with_opts_grouped(
    c: &Connection,
    q: &Search,
    worker: &mut Option<Worker>,
    include_historical: bool,
    group_by_file: bool,
) -> Result<Value> {
    let out = search_inner(c, q, worker, include_historical, group_by_file)?;
    let mut obj = json!({
        "coverage": out.info["coverage"],
        "snapshot": out.info["snapshot"],
        "warnings": out.warnings,
        "next_cursor": out.cursor,
        "hits": out.hits
    });
    if out.historical_only_matches > 0 {
        obj["historical_only_matches"] = json!(out.historical_only_matches);
    }
    Ok(obj)
}

pub fn search_compact_with_ids_grouped(
    c: &Connection,
    q: &Search,
    fields_spec: &str,
    worker: &mut Option<Worker>,
    include_historical: bool,
    group_by_file: bool,
) -> Result<(Value, Vec<String>)> {
    let fields = parse_fields(fields_spec)?;
    let out = search_inner(c, q, worker, include_historical, group_by_file)?;
    let vec_map = vector_presence(c, &out.hits)?;
    let ids: Vec<String> = out
        .hits
        .iter()
        .filter_map(|h| h["hit_id"].as_str().map(str::to_string))
        .collect();
    let results: Vec<Value> = out
        .hits
        .iter()
        .map(|h| {
            let has_vec = h["hit_id"]
                .as_str()
                .and_then(|id| vec_map.get(id).copied())
                .unwrap_or(false);
            Value::Array(project_hit(h, &fields, has_vec))
        })
        .collect();
    let mut obj = json!({
        "coverage": out.info["coverage"],
        "snapshot": out.info["snapshot"],
        "warnings": out.warnings,
        "total": out.total,
        "fields": fields,
        "results": results,
        "next_cursor": out.cursor
    });
    if out.historical_only_matches > 0 {
        obj["historical_only_matches"] = json!(out.historical_only_matches);
    }
    Ok((obj, ids))
}

fn jump_suffix(loc: &Value) -> String {
    if let Some(page) = loc.get("page").and_then(Value::as_i64) {
        return format!("#page={page}");
    }
    if let Some(msg) = loc.get("message").and_then(Value::as_i64) {
        return format!("#msg={msg}");
    }
    if let Some(sheet) = loc.get("sheet").and_then(Value::as_i64) {
        let name: String = loc
            .get("name")
            .and_then(Value::as_str)
            .map(|s| {
                strip_control(s)
                    .replace('#', "")
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .chars()
                    .take(64)
                    .collect()
            })
            .unwrap_or_default();
        if !name.is_empty() {
            return format!("#sheet={name}");
        }
        return format!("#sheet={sheet}");
    }
    if let Some(ms) = loc.get("at_ms").and_then(Value::as_f64) {
        let sec = (ms / 10.0).round() / 100.0;
        return format!("#t={sec}s");
    }
    if let (Some(f), Some(l)) = (
        loc.get("first").and_then(Value::as_i64),
        loc.get("last").and_then(Value::as_i64),
    ) {
        if l > f {
            return format!("#L{f}-{l}");
        }
    }
    String::new()
}

fn group_hits_by_file(hits: Vec<Value>) -> Vec<Value> {
    let mut order: Vec<String> = Vec::new();
    let mut ungrouped: Vec<Value> = Vec::new();
    let mut by_asset: std::collections::HashMap<String, (Value, usize, Vec<String>)> =
        std::collections::HashMap::new();
    for h in hits {
        let key = h["asset_id"].as_str().unwrap_or("").to_string();
        if key.is_empty() {
            ungrouped.push(h);
            continue;
        }
        if let Some((_, count, others)) = by_asset.get_mut(&key) {
            *count += 1;
            let sfx = jump_suffix(&h["locator"]);
            if !sfx.is_empty() && !others.contains(&sfx) {
                others.push(sfx);
            }
        } else {
            order.push(key.clone());
            by_asset.insert(key, (h, 1, Vec::new()));
        }
    }
    let mut out: Vec<Value> = order
        .into_iter()
        .filter_map(|key| {
            let (mut primary, count, mut others) = by_asset.remove(&key)?;
            let primary_sfx = jump_suffix(&primary["locator"]);
            if !primary_sfx.is_empty() {
                others.retain(|s| s != &primary_sfx);
            }
            let total_others = others.len();
            let shown: Vec<Value> = others.into_iter().take(5).map(Value::String).collect();
            let more = total_others.saturating_sub(shown.len());
            primary["matched_segments"] = json!(count);
            primary["other_matches"] = Value::Array(shown);
            if more > 0 {
                primary["other_matches_more"] = json!(more);
            }
            Some(primary)
        })
        .collect();
    out.extend(ungrouped);
    out
}

fn search_inner(
    c: &Connection,
    q: &Search,
    worker: &mut Option<Worker>,
    include_historical: bool,
    group_by_file: bool,
) -> Result<SearchOutcome> {
    validate(q)?;
    let info = status(c)?;
    let mut warnings = vec![];
    if info["coverage"] == "partial" {
        warnings.push("incomplete_source_coverage");
    }
    let mut vector = vec![];
    if let Some(prompt) = q.visual.as_ref().or(q.theme.as_ref()) {
        ensure!(
            std::env::var_os("SIFT_MODELS").is_some()
                && scalar(
                    c,
                    "SELECT EXISTS(SELECT 1 FROM segments WHERE vector IS NOT NULL)"
                )? == 1,
            "capability_unavailable: visual index or model missing"
        );
        if worker.is_none() {
            *worker = Some(Worker::start()?);
        }
        let msg = worker.as_mut().unwrap().call(json!({"query":prompt}))?;
        vector = serde_json::from_value::<Vec<f32>>(msg["ok"].clone())
            .context("capability_unavailable: query encoder")?;
        if q.theme.is_some() {
            warnings.push("visual_theme_candidates_only");
        }
    }
    let mut identity = serde_json::to_value(q)?;
    identity["cursor"] = Value::Null;
    let key = format!(
        "{:x}",
        Sha256::digest(format!(
            "{}{identity}:{include_historical}:{group_by_file}",
            info["snapshot"]
        ))
    );
    let offset = if let Some(token) = q.cursor.as_ref() {
        let (k, v) = token.split_once('.').context("invalid cursor")?;
        ensure!(key == k, "stale_cursor");
        v.parse::<usize>().context("invalid cursor")?
    } else {
        0
    };
    let mut hits = select(c, q, &vector, None, None, include_historical)?;
    if group_by_file {
        hits = group_hits_by_file(hits);
    }
    let historical_only_matches = if !include_historical {
        count_lost_only_matches(c, q, &vector, group_by_file)?
    } else {
        0
    };
    let total = hits.len();
    let limit = q.limit.unwrap_or(25);
    ensure!(offset <= total, "invalid offset");
    let end = total.min(offset + limit);
    let cursor = (end < total).then(|| format!("{key}.{end}"));
    Ok(SearchOutcome {
        info,
        warnings,
        total,
        cursor,
        hits: hits.drain(offset..end).collect(),
        historical_only_matches,
    })
}

const VALID_FIELDS: &[&str] = &[
    "id",
    "hit_id",
    "asset_id",
    "media",
    "date",
    "captured_at",
    "score",
    "score_type",
    "jump",
    "match_reason",
    "matched_excerpt",
    "kinds",
    "path",
    "alias",
    "source",
    "observation_status",
    "asset_state",
    "locations_count",
    "at_ms",
    "at_s",
    "page",
    "plugin",
    "plugin_version",
    "excerpt",
    "total_candidate",
    "gps",
    "has_vector",
    "matched_segments",
    "other_matches",
    "locator",
];

pub fn parse_fields(spec: &str) -> Result<Vec<String>> {
    let mut out = Vec::new();
    for raw in spec.split(',') {
        let name = raw.trim();
        ensure!(!name.is_empty(), "invalid field: empty field name");
        ensure!(
            VALID_FIELDS.contains(&name),
            "invalid field: {name} (allowed: {})",
            VALID_FIELDS.join(",")
        );
        out.push(name.to_string());
    }
    ensure!(!out.is_empty(), "invalid field: empty field list");
    Ok(out)
}

fn vector_presence(
    c: &Connection,
    hits: &[Value],
) -> Result<std::collections::HashMap<String, bool>> {
    let mut map = std::collections::HashMap::new();
    let mut st = c.prepare("SELECT vector IS NOT NULL FROM segments WHERE hit=?1")?;
    for h in hits {
        if let Some(id) = h["hit_id"].as_str() {
            let present: bool = st
                .query_row([id], |r| r.get::<_, i64>(0))
                .optional()?
                .map(|v| v == 1)
                .unwrap_or(false);
            map.insert(id.to_string(), present);
        }
    }
    Ok(map)
}

fn project_hit(hit: &Value, fields: &[String], has_vec: bool) -> Vec<Value> {
    let ev = hit["evidence"].as_array();
    let first_src = hit["sources"].as_array().and_then(|a| {
        a.iter()
            .find(|s| s["available"].as_bool() == Some(true))
            .or_else(|| a.first())
    });
    let visual_ev = ev.and_then(|a| a.iter().find(|e| e["field"] == "visual"));
    let gps_ev = ev.and_then(|a| a.iter().find(|e| e["field"] == "gps"));
    let text_ev = ev.and_then(|a| a.iter().find(|e| e["field"] == "text"));
    let total_ev = ev.and_then(|a| a.iter().find(|e| e["field"] == "total_candidate"));
    fields
        .iter()
        .map(|f| match f.as_str() {
            "id" | "hit_id" => hit["hit_id"].clone(),
            "asset_id" => hit["asset_id"].clone(),
            "media" => hit["media"].clone(),
            "date" => hit["captured_at"]
                .as_str()
                .map(|s| Value::String(s.chars().take(10).collect()))
                .unwrap_or(Value::Null),
            "captured_at" => hit["captured_at"].clone(),
            "score" => hit
                .get("score")
                .cloned()
                .or_else(|| {
                    visual_ev
                        .and_then(|e| e.get("score"))
                        .or_else(|| gps_ev.and_then(|e| e.get("score")))
                        .cloned()
                })
                .unwrap_or(Value::Null),
            "score_type" => hit
                .get("score_type")
                .cloned()
                .or_else(|| {
                    visual_ev
                        .and_then(|e| e.get("score_type"))
                        .or_else(|| gps_ev.and_then(|e| e.get("score_type")))
                        .cloned()
                })
                .unwrap_or(Value::Null),
            "jump" => hit.get("jump").cloned().unwrap_or(Value::Null),
            "match_reason" => hit.get("match_reason").cloned().unwrap_or(Value::Null),
            "matched_excerpt" => hit.get("matched_excerpt").cloned().unwrap_or(Value::Null),
            "kinds" => hit["kinds"].clone(),
            "path" => first_src
                .and_then(|s| s.get("path"))
                .cloned()
                .unwrap_or(Value::Null),
            "alias" | "source" => first_src
                .and_then(|s| s.get("alias"))
                .cloned()
                .unwrap_or(Value::Null),
            "observation_status" => first_src
                .and_then(|s| s.get("observation_status"))
                .cloned()
                .unwrap_or(Value::Null),
            "asset_state" => hit.get("asset_state").cloned().unwrap_or(Value::Null),
            "locations_count" => hit.get("locations_count").cloned().unwrap_or(Value::Null),
            "at_ms" => hit["locator"].get("at_ms").cloned().unwrap_or(Value::Null),
            "at_s" => hit["locator"]
                .get("at_ms")
                .and_then(|v| v.as_f64())
                .map(|ms| json!((ms / 10.0).round() / 100.0))
                .unwrap_or(Value::Null),
            "page" => hit["locator"].get("page").cloned().unwrap_or(Value::Null),
            "plugin" => hit.get("plugin_id").cloned().unwrap_or(Value::Null),
            "plugin_version" => hit.get("plugin_version").cloned().unwrap_or(Value::Null),
            "excerpt" => text_ev
                .and_then(|e| e.get("excerpt"))
                .cloned()
                .unwrap_or(Value::Null),
            "total_candidate" => total_ev
                .and_then(|e| e.get("value"))
                .cloned()
                .unwrap_or(Value::Null),
            "gps" => gps_ev
                .and_then(|e| e.get("value"))
                .cloned()
                .unwrap_or(Value::Null),
            "has_vector" => Value::Bool(has_vec),
            "matched_segments" => hit.get("matched_segments").cloned().unwrap_or(Value::Null),
            "other_matches" => hit.get("other_matches").cloned().unwrap_or(Value::Null),
            "locator" => hit["locator"].clone(),
            _ => Value::Null,
        })
        .collect()
}

pub fn all_source_roots(c: &Connection) -> Result<Vec<PathBuf>> {
    let mut st = c.prepare("SELECT root FROM sources ORDER BY alias")?;
    let rows = st.query_map([], |r| r.get::<_, String>(0))?;
    let mut out = Vec::new();
    for row in rows {
        let p = PathBuf::from(row?);
        if p.exists() {
            out.push(p.canonicalize().unwrap_or(p));
        } else {
            out.push(p);
        }
    }
    Ok(out)
}

fn source_root_map(c: &Connection) -> Result<std::collections::HashMap<String, String>> {
    let mut st = c.prepare("SELECT alias, root FROM sources")?;
    let rows = st.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?;
    let mut map = std::collections::HashMap::new();
    for row in rows {
        let (a, r) = row?;
        map.insert(a, r);
    }
    Ok(map)
}

pub fn has_table(c: &Connection, name: &str) -> bool {
    c.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1)",
        [name],
        |r| r.get::<_, i64>(0),
    )
    .map(|v| v == 1)
    .unwrap_or(false)
}

pub fn logs(
    c: &Connection,
    run_id: Option<&str>,
    level: Option<&str>,
    after_id: Option<i64>,
    limit: usize,
    source_db: &str,
    active_lock: bool,
) -> Result<Value> {
    ensure!(
        (1..=500).contains(&limit),
        "invalid range: limit must be 1..=500"
    );
    ensure!(
        matches!(level, None | Some("debug" | "info" | "warn" | "error")),
        "invalid level: expected debug, info, warn, or error"
    );
    if let Some(rid) = run_id {
        ensure!(
            !rid.trim().is_empty() && rid.len() <= 128 && !rid.contains('\0'),
            "invalid run_id"
        );
    }
    if let Some(aid) = after_id {
        ensure!(aid >= 0, "invalid after_id: must be >= 0");
    }
    if !has_table(c, "runtime_logs") {
        return Ok(json!({
            "source_db": source_db,
            "active_lock": active_lock,
            "run_id": run_id,
            "total": 0,
            "last_id": Value::Null,
            "entries": []
        }));
    }
    let mut st = c.prepare(
        "SELECT id, run_id, at, level, stage, source, path, asset_id, message, detail
         FROM runtime_logs
         WHERE (?1 IS NULL OR run_id=?1)
           AND (?2 IS NULL OR level=?2)
           AND (?3 IS NULL OR id>?3)
         ORDER BY id ASC
         LIMIT ?4",
    )?;
    let mut rows = st.query(params![run_id, level, after_id, limit as i64])?;
    let mut entries = Vec::new();
    let mut last_id: Option<i64> = None;
    while let Some(r) = rows.next()? {
        let id: i64 = r.get(0)?;
        last_id = Some(id);
        let detail_raw: Option<String> = r.get(9)?;
        let detail: Value = detail_raw
            .as_deref()
            .and_then(|s| serde_json::from_str(s).ok())
            .unwrap_or_else(|| detail_raw.map(Value::String).unwrap_or(Value::Null));
        entries.push(json!({
            "id": id,
            "run_id": r.get::<_, String>(1)?,
            "at": r.get::<_, String>(2)?,
            "level": r.get::<_, String>(3)?,
            "stage": r.get::<_, String>(4)?,
            "source": r.get::<_, Option<String>>(5)?,
            "path": r.get::<_, Option<String>>(6)?,
            "asset_id": r.get::<_, Option<String>>(7)?,
            "message": r.get::<_, String>(8)?,
            "detail": detail
        }));
    }
    let total: i64 = c.query_row(
        "SELECT count(*) FROM runtime_logs
         WHERE (?1 IS NULL OR run_id=?1)
           AND (?2 IS NULL OR level=?2)
           AND (?3 IS NULL OR id>?3)",
        params![run_id, level, after_id],
        |r| r.get(0),
    )?;
    Ok(json!({
        "source_db": source_db,
        "active_lock": active_lock,
        "run_id": run_id,
        "total": total,
        "last_id": last_id,
        "entries": entries
    }))
}

fn asset_locations(c: &Connection, hash: &str) -> Result<Value> {
    let roots = source_root_map(c)?;
    let avail = sources(c)?;
    let mut current = Vec::new();
    let mut historical = Vec::new();
    if has_table(c, "observations") {
        let sql = if has_table(c, "files") {
            "SELECT o.alias, o.path, o.status, o.first_seen, o.last_seen, o.last_generation,
                    CASE WHEN o.status='historical' AND EXISTS(
                        SELECT 1 FROM files f2
                        WHERE f2.alias=o.alias AND f2.path=o.path AND f2.present=1
                          AND f2.hash IS NOT NULL AND f2.hash!=o.hash
                    ) THEN 1 ELSE 0 END AS replaced
             FROM observations o WHERE o.hash=?1 ORDER BY o.status ASC, o.alias ASC, o.path ASC"
        } else {
            "SELECT alias, path, status, first_seen, last_seen, last_generation, 0 AS replaced
             FROM observations WHERE hash=?1 ORDER BY status ASC, alias ASC, path ASC"
        };
        let mut st = c.prepare(sql)?;
        let mut rows = st.query([hash])?;
        while let Some(r) = rows.next()? {
            let alias: String = r.get(0)?;
            let rel: String = r.get(1)?;
            let status: String = r.get(2)?;
            let first_seen: String = r.get(3)?;
            let last_seen: String = r.get(4)?;
            let gen: i64 = r.get(5)?;
            let replaced: i64 = r.get(6)?;
            let ok = avail.iter().any(|(a, ok)| a == &alias && *ok);
            let abs = roots.get(&alias).map(|rt| Path::new(rt).join(&rel));
            let mut entry = json!({
                "alias": alias,
                "path": rel,
                "absolute_path": abs,
                "available": ok,
                "status": status,
                "first_seen": first_seen,
                "last_seen": last_seen,
                "last_generation": gen
            });
            if replaced == 1 {
                entry["replaced"] = json!(true);
            }
            if status == "current" {
                current.push(entry);
            } else {
                historical.push(entry);
            }
        }
    } else {
        let mut st = c.prepare(
            "SELECT alias, path, present, generation FROM files WHERE hash=?1 ORDER BY alias, path",
        )?;
        let mut rows = st.query([hash])?;
        while let Some(r) = rows.next()? {
            let alias: String = r.get(0)?;
            let rel: String = r.get(1)?;
            let present: i64 = r.get(2)?;
            let gen: i64 = r.get(3)?;
            let ok = avail.iter().any(|(a, ok)| a == &alias && *ok);
            let abs = roots.get(&alias).map(|rt| Path::new(rt).join(&rel));
            let status = if present == 1 {
                "current"
            } else {
                "historical"
            };
            let entry = json!({
                "alias": alias,
                "path": rel,
                "absolute_path": abs,
                "available": ok,
                "status": status,
                "first_seen": null,
                "last_seen": null,
                "last_generation": gen
            });
            if present == 1 {
                current.push(entry);
            } else {
                historical.push(entry);
            }
        }
    }
    Ok(json!({ "current": current, "historical": historical }))
}

fn plugin_records_for_asset(c: &Connection, hash: &str) -> Result<Vec<Value>> {
    if !has_table(c, "plugin_records") {
        return Ok(vec![]);
    }
    let mut st = c.prepare(
        "SELECT plugin_id, plugin_version, locator, status, metadata_json, kinds, produced_at
         FROM plugin_records WHERE hash=?1 ORDER BY plugin_id ASC, locator ASC",
    )?;
    let mut rows = st.query([hash])?;
    let mut out = Vec::new();
    while let Some(r) = rows.next()? {
        let loc: Value = serde_json::from_str(&r.get::<_, String>(2)?)
            .unwrap_or_else(|_| json!({"raw": "invalid"}));
        let meta: Value =
            serde_json::from_str(&r.get::<_, String>(4)?).unwrap_or_else(|_| json!({}));
        let kinds: Value =
            serde_json::from_str(&r.get::<_, String>(5)?).unwrap_or_else(|_| json!([]));
        out.push(json!({
            "plugin_id": r.get::<_, String>(0)?,
            "plugin_version": r.get::<_, String>(1)?,
            "locator": loc,
            "status": r.get::<_, String>(3)?,
            "metadata": meta,
            "kinds": kinds,
            "produced_at": r.get::<_, String>(6)?
        }));
    }
    Ok(out)
}

pub fn plugins(
    c: Option<&Connection>,
    registry: &plugin::PluginRegistry,
    stale_only: bool,
) -> Result<Value> {
    plugins_with_home(c, None, registry, stale_only)
}

pub fn plugins_with_home(
    c: Option<&Connection>,
    home: Option<&Path>,
    registry: &plugin::PluginRegistry,
    stale_only: bool,
) -> Result<Value> {
    let mut list_out = Vec::new();
    let mut sources_out = Vec::new();
    if let Some(conn) = c {
        if has_table(conn, "sources") {
            let mut st = conn.prepare("SELECT alias, root FROM sources ORDER BY alias")?;
            let mut rr = st.query([])?;
            while let Some(r) = rr.next()? {
                sources_out.push(json!({
                    "alias": r.get::<_, String>(0)?,
                    "root": r.get::<_, String>(1)?
                }));
            }
        }
    }
    for spec in registry.list() {
        let mut entry = serde_json::to_value(spec)?;
        let mut version_counts = serde_json::Map::new();
        let mut stale_assets: i64 = 0;
        let mut active_stale_assets: i64 = 0;
        let mut historical_stale_assets: i64 = 0;
        let mut indexed_assets: i64 = 0;
        let mut failed_assets: i64 = 0;
        if let Some(conn) = c {
            if has_table(conn, "asset_attributes") {
                let has_obs = has_table(conn, "observations");
                let has_plugin_cols = conn
                    .prepare("SELECT plugin_id, plugin_version FROM asset_attributes LIMIT 0")
                    .is_ok();
                if has_plugin_cols {
                    let sql = if has_obs {
                        "SELECT CASE WHEN a.plugin_version!='' THEN a.plugin_version ELSE a.extractor END,
                                a.status,
                                count(*),
                                COALESCE(SUM(CASE WHEN EXISTS(
                                    SELECT 1 FROM observations o WHERE o.hash=a.hash AND o.status='current'
                                ) THEN 1 ELSE 0 END), 0)
                         FROM asset_attributes a
                         WHERE (a.plugin_id=?1 OR (a.plugin_id='' AND a.attribute=?1)) AND a.status IN ('populated','failed')
                         GROUP BY 1, 2 ORDER BY 1, 2"
                    } else {
                        "SELECT CASE WHEN plugin_version!='' THEN plugin_version ELSE extractor END, status, count(*), count(*)
                         FROM asset_attributes
                         WHERE (plugin_id=?1 OR (plugin_id='' AND attribute=?1)) AND status IN ('populated','failed')
                         GROUP BY 1, 2 ORDER BY 1, 2"
                    };
                    let mut st = conn.prepare(sql)?;
                    let mut rr = st.query([&spec.id])?;
                    while let Some(r) = rr.next()? {
                        let ver: String = r.get(0)?;
                        let status: String = r.get(1)?;
                        let cnt: i64 = r.get(2)?;
                        let active_cnt: i64 = r.get(3)?;
                        if status == "populated" {
                            indexed_assets += cnt;
                        } else if status == "failed" {
                            failed_assets += cnt;
                        }
                        if ver != spec.version {
                            stale_assets += cnt;
                            active_stale_assets += active_cnt;
                            historical_stale_assets += cnt - active_cnt;
                        }
                        version_counts
                            .entry(ver)
                            .and_modify(|v| *v = json!(v.as_i64().unwrap_or(0) + cnt))
                            .or_insert_with(|| json!(cnt));
                    }
                } else {
                    let sql = if has_obs {
                        "SELECT a.extractor,
                                count(*),
                                COALESCE(SUM(CASE WHEN EXISTS(
                                    SELECT 1 FROM observations o WHERE o.hash=a.hash AND o.status='current'
                                ) THEN 1 ELSE 0 END), 0)
                         FROM asset_attributes a
                         WHERE a.attribute=?1 AND a.status='populated'
                         GROUP BY 1 ORDER BY 1"
                    } else {
                        "SELECT extractor, count(*), count(*) FROM asset_attributes
                         WHERE attribute=?1 AND status='populated' GROUP BY 1 ORDER BY 1"
                    };
                    let mut st = conn.prepare(sql)?;
                    let mut rr = st.query([&spec.id])?;
                    while let Some(r) = rr.next()? {
                        let ext: String = r.get(0)?;
                        let cnt: i64 = r.get(1)?;
                        let active_cnt: i64 = r.get(2)?;
                        let (_, ver) = plugin::legacy_extractor_to_plugin(&ext, &spec.id);
                        indexed_assets += cnt;
                        if ver != spec.version {
                            stale_assets += cnt;
                            active_stale_assets += active_cnt;
                            historical_stale_assets += cnt - active_cnt;
                        }
                        version_counts
                            .entry(ver)
                            .and_modify(|v| *v = json!(v.as_i64().unwrap_or(0) + cnt))
                            .or_insert_with(|| json!(cnt));
                    }
                }
            }
        }
        if stale_only && stale_assets == 0 {
            continue;
        }
        if c.is_some() {
            entry["indexed_assets"] = json!(indexed_assets);
            entry["stale_assets"] = json!(stale_assets);
            entry["active_stale_assets"] = json!(active_stale_assets);
            entry["historical_stale_assets"] = json!(historical_stale_assets);
            if failed_assets > 0 {
                entry["failed_assets"] = json!(failed_assets);
            }
            entry["indexed_by_version"] = Value::Object(version_counts);
        }
        list_out.push(entry);
    }
    let mut obj = json!({
        "plugin_dir": registry.plugin_dir(),
        "stale_only": stale_only,
        "plugins": list_out,
        "refused_unproven": ingest::UNSUPPORTED_ATTRS
    });
    if c.is_some() {
        obj["sources"] = Value::Array(sources_out);
    }
    if let Some(h) = home {
        obj["catalog_home"] = json!(h);
    }
    Ok(obj)
}

fn asset_attributes_value(c: &Connection, hash: &str) -> Result<Value> {
    let mut populated = Vec::new();
    let mut all = serde_json::Map::new();
    if has_table(c, "asset_attributes") {
        let has_plugin_cols = c
            .prepare("SELECT plugin_id, plugin_version FROM asset_attributes LIMIT 0")
            .is_ok();
        let sql = if has_plugin_cols {
            "SELECT attribute, status, extractor, updated_at, detail, plugin_id, plugin_version
             FROM asset_attributes WHERE hash=?1 ORDER BY attribute"
        } else {
            "SELECT attribute, status, extractor, updated_at, detail, '', ''
             FROM asset_attributes WHERE hash=?1 ORDER BY attribute"
        };
        let mut st = c.prepare(sql)?;
        let mut rows = st.query([hash])?;
        while let Some(r) = rows.next()? {
            let attr: String = r.get(0)?;
            let status: String = r.get(1)?;
            let extractor: String = r.get(2)?;
            let updated_at: String = r.get(3)?;
            let detail: Option<String> = r.get(4)?;
            let raw_pid: String = r.get(5)?;
            let raw_pver: String = r.get(6)?;
            let (pid, pver) = if raw_pid.is_empty() || raw_pver.is_empty() {
                plugin::legacy_extractor_to_plugin(&extractor, &attr)
            } else {
                (raw_pid, raw_pver)
            };
            if status == "populated" {
                populated.push(Value::String(attr.clone()));
            }
            all.insert(
                attr,
                json!({
                    "status": status,
                    "extractor": extractor,
                    "plugin_id": pid,
                    "plugin_version": pver,
                    "updated_at": updated_at,
                    "detail": detail
                }),
            );
        }
    } else {
        let policy: Option<String> = c
            .query_row("SELECT policy FROM assets WHERE hash=?1", [hash], |r| {
                r.get(0)
            })
            .optional()?;
        if let Some(p) = policy {
            populated.push(json!("metadata"));
            populated.push(json!("native_text"));
            all.insert(
                "metadata".into(),
                json!({"status": "populated", "extractor": "metadata-1", "plugin_id": "metadata", "plugin_version": plugin::PLUGIN_METADATA_VER}),
            );
            all.insert(
                "native_text".into(),
                json!({"status": "populated", "extractor": "extract-3", "plugin_id": "native_text", "plugin_version": "native_text/3.0.0"}),
            );
            if p.split(':').nth(1) == Some("true") {
                populated.push(json!("ocr"));
                all.insert(
                    "ocr".into(),
                    json!({"status": "populated", "extractor": "tesseract-eng-1", "plugin_id": "ocr", "plugin_version": "ocr/1.0.0"}),
                );
            }
            if p.split(':').nth(2) == Some("true") {
                populated.push(json!("visual_embed"));
                all.insert("visual_embed".into(), json!({"status": "populated", "extractor": "clip-vit-base-patch32-int8-6b7c523-pre1", "plugin_id": "visual_embed", "plugin_version": plugin::PLUGIN_VISUAL_EMBED_VER}));
            }
        }
    }
    Ok(json!({ "populated": populated, "details": all }))
}

pub fn asset(c: &Connection, sha_or_prefix: &str) -> Result<Value> {
    let key = sha_or_prefix.trim().to_ascii_lowercase();
    ensure!(
        key.len() >= 8 && key.len() <= 64 && key.bytes().all(|b| b.is_ascii_hexdigit()),
        "invalid: supply an 8..=64 hex character SHA-256 or prefix"
    );
    let mut matches: Vec<String> = Vec::new();
    let mut st = if key.len() == 64 {
        c.prepare("SELECT hash FROM assets WHERE hash=?1")?
    } else {
        c.prepare("SELECT hash FROM assets WHERE hash LIKE ?1 ORDER BY hash LIMIT 2")?
    };
    let param = if key.len() == 64 {
        key.clone()
    } else {
        format!("{key}%")
    };
    let mut rows = st.query([param])?;
    while let Some(r) = rows.next()? {
        matches.push(r.get(0)?);
    }
    ensure!(!matches.is_empty(), "not_found");
    ensure!(matches.len() == 1, "invalid: ambiguous sha prefix");
    let hash = matches.remove(0);

    let (media, policy, captured, lat, lon): (
        String,
        String,
        Option<String>,
        Option<f64>,
        Option<f64>,
    ) = c.query_row(
        "SELECT media, policy, captured, lat, lon FROM assets WHERE hash=?1",
        [&hash],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
    )?;
    let gps = match (lat, lon) {
        (Some(a), Some(b)) => json!([a, b]),
        _ => Value::Null,
    };
    let mut segments = Vec::new();
    let mut sst = c.prepare(
        "SELECT hit, locator, kinds, method, vector IS NOT NULL FROM segments WHERE hash=?1 ORDER BY id",
    )?;
    let mut srows = sst.query([&hash])?;
    while let Some(r) = srows.next()? {
        let hit: String = r.get(0)?;
        let loc: Value = serde_json::from_str(&r.get::<_, String>(1)?)?;
        let kinds: Value = serde_json::from_str(&r.get::<_, String>(2)?)?;
        let method: String = r.get(3)?;
        let has_vector: bool = r.get::<_, i64>(4)? == 1;
        segments.push(json!({
            "hit_id": hit,
            "locator": loc,
            "kinds": kinds,
            "method": method,
            "has_vector": has_vector
        }));
    }
    let locations = asset_locations(c, &hash)?;
    let attributes = asset_attributes_value(c, &hash)?;
    let plugin_records = plugin_records_for_asset(c, &hash)?;
    Ok(json!({
        "asset_id": hash,
        "media": media,
        "policy": policy,
        "captured_at": captured,
        "gps": gps,
        "attributes": attributes,
        "plugin_records": plugin_records,
        "locations": locations,
        "segments": segments
    }))
}

pub fn resolve_hit_id(c: &Connection, raw: &str) -> Result<String> {
    let key = raw.trim();
    ensure!(!key.is_empty() && !key.contains('\0'), "invalid hit_id");
    let lower = key.to_ascii_lowercase();
    if (8..=64).contains(&lower.len()) && lower.bytes().all(|b| b.is_ascii_hexdigit()) {
        if lower.len() == 64 {
            return Ok(lower);
        }
        let mut st =
            c.prepare("SELECT hit FROM segments WHERE hit LIKE ?1 ORDER BY hit LIMIT 2")?;
        let pat = format!("{lower}%");
        let mut rows = st.query([pat])?;
        let mut matches = Vec::new();
        while let Some(r) = rows.next()? {
            matches.push(r.get::<_, String>(0)?);
        }
        ensure!(!matches.is_empty(), "not_found");
        ensure!(matches.len() == 1, "invalid: ambiguous hit_id prefix");
        return Ok(matches.remove(0));
    }
    Ok(key.to_string())
}

pub fn inspect_full(c: &Connection, raw_id: &str) -> Result<Value> {
    let id = resolve_hit_id(c, raw_id)?;
    let mut v = inspect(c, &id, None)?;
    let roots = source_root_map(c)?;
    let mut resolved = Vec::new();
    if let Some(srcs) = v["hit"]["sources"].as_array() {
        for s in srcs {
            if let (Some(alias), Some(rel)) = (s["alias"].as_str(), s["path"].as_str()) {
                if let Some(root) = roots.get(alias) {
                    let abs = Path::new(root).join(rel);
                    resolved.push(json!({
                        "alias": alias,
                        "path": rel,
                        "absolute_path": abs,
                        "available": s["available"].as_bool().unwrap_or(false)
                    }));
                }
            }
        }
    }
    let has_vector: bool = c
        .query_row(
            "SELECT vector IS NOT NULL FROM segments WHERE hit=?1",
            [&id],
            |r| r.get::<_, i64>(0),
        )
        .optional()?
        .map(|x| x == 1)
        .unwrap_or(false);
    v["resolved_paths"] = Value::Array(resolved);
    v["has_vector"] = Value::Bool(has_vector);
    if let Some(hash) = v["hit"]["asset_id"].as_str().map(str::to_string) {
        v["locations"] = asset_locations(c, &hash)?;
        v["attributes"] = asset_attributes_value(c, &hash)?;
        v["plugin_records"] = Value::Array(plugin_records_for_asset(c, &hash)?);
    }
    Ok(v)
}

pub fn similar(
    c: &Connection,
    raw_id: &str,
    limit: usize,
    media: Option<&str>,
    fields_spec: Option<&str>,
) -> Result<Value> {
    let id = resolve_hit_id(c, raw_id)?;
    ensure!((1..=100).contains(&limit), "invalid range");
    ensure!(
        matches!(
            media,
            None | Some("photo" | "video" | "document" | "email" | "archive")
        ),
        "invalid media"
    );
    let fields = match fields_spec {
        Some(spec) => Some(parse_fields(spec)?),
        None => None,
    };
    let anchor_vec_opt: Option<Option<Vec<u8>>> = c
        .query_row("SELECT vector FROM segments WHERE hit=?1", [&id], |r| {
            r.get(0)
        })
        .optional()?;
    let anchor_bytes = anchor_vec_opt
        .context("not_found")?
        .context("capability_unavailable: no_vector")?;
    ensure!(
        anchor_bytes.len() >= 4 && anchor_bytes.len() % 4 == 0,
        "invalid vector"
    );
    let vec: Vec<f32> = anchor_bytes
        .as_chunks::<4>()
        .0
        .iter()
        .map(|b| f32::from_le_bytes(*b))
        .collect();
    let q = Search {
        media: media.map(str::to_string),
        limit: Some(limit),
        ..Search::default()
    };
    let mut hits = select(c, &q, &vec, None, None, false)?;
    hits.retain(|h| h["hit_id"] != id);
    let total = hits.len();
    hits.truncate(limit);
    let info = status(c)?;
    if let Some(f) = fields {
        let vec_map = vector_presence(c, &hits)?;
        let results: Vec<Value> = hits
            .iter()
            .map(|h| {
                let has_vec = h["hit_id"]
                    .as_str()
                    .and_then(|hid| vec_map.get(hid).copied())
                    .unwrap_or(false);
                Value::Array(project_hit(h, &f, has_vec))
            })
            .collect();
        Ok(json!({
            "coverage": info["coverage"],
            "snapshot": info["snapshot"],
            "anchor": id,
            "total": total,
            "fields": f,
            "results": results
        }))
    } else {
        Ok(json!({
            "coverage": info["coverage"],
            "snapshot": info["snapshot"],
            "anchor": id,
            "total": total,
            "hits": hits
        }))
    }
}

pub fn resolve_contact_sheet_items(c: &Connection, ids: &[String]) -> Result<Vec<Value>> {
    ensure!(!ids.is_empty(), "invalid: supply at least one hit_id");
    ensure!(ids.len() <= 36, "invalid: contact-sheet max 36 ids");
    let roots = source_root_map(c)?;
    let mut out = Vec::with_capacity(ids.len());
    for (idx, raw_id) in ids.iter().enumerate() {
        let id = raw_id.trim();
        ensure!(!id.is_empty() && !id.contains('\0'), "invalid hit_id");
        let base = select(c, &Search::default(), &[], Some(id), None, false)?
            .pop()
            .context("not_found")?;
        let media = base["media"].as_str().unwrap_or("document");
        let loc = &base["locator"];
        let src = base["sources"]
            .as_array()
            .and_then(|a| {
                a.iter()
                    .find(|s| s["available"].as_bool() == Some(true))
                    .or_else(|| a.first())
            })
            .context("not_found")?;
        let alias = src["alias"].as_str().unwrap_or("");
        let rel = src["path"].as_str().unwrap_or("");
        let root = roots.get(alias).context("not_found")?;
        let abs = Path::new(root).join(rel);
        let base_name = Path::new(rel)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or(rel);
        let suffix = if let Some(ms) = loc["at_ms"].as_i64() {
            let secs = ms / 1000;
            format!(" @{}:{:02}", secs / 60, secs % 60)
        } else if let Some(page) = loc["page"].as_i64() {
            format!(" p.{page}")
        } else {
            String::new()
        };
        let label = format!("#{} {}{}", idx + 1, base_name, suffix);
        let excerpt = base["evidence"]
            .as_array()
            .and_then(|a| a.iter().find(|e| e["field"] == "text"))
            .and_then(|e| e["excerpt"].as_str())
            .unwrap_or("")
            .chars()
            .take(120)
            .collect::<String>();
        out.push(json!({
            "index": idx + 1,
            "hit_id": id,
            "media": media,
            "path": abs,
            "available": src["available"].as_bool().unwrap_or(false),
            "locator": loc,
            "label": label,
            "excerpt": excerpt
        }));
    }
    Ok(out)
}

pub fn inspect(c: &Connection, raw_id: &str, seconds: Option<u32>) -> Result<Value> {
    let id = resolve_hit_id(c, raw_id)?;
    let base = select(c, &Search::default(), &[], Some(&id), None, true)?
        .pop()
        .context("not_found")?;
    if let Some(n) = seconds {
        ensure!((1..=86400).contains(&n), "invalid seconds");
        ensure!(
            base["locator"]["at_ms"].is_number() || base["captured_at"].is_string(),
            "capability_unavailable: no timestamp"
        );
        let mut hits = select(c, &Search::default(), &[], None, Some((&base, n)), false)?;
        hits.retain(|h| h["hit_id"] != id);
        hits.reverse();
        let info = status(c)?;
        let mut warnings = vec![];
        if hits.len() > 100 {
            hits.truncate(100);
            warnings.push("truncated_to_100");
        }
        Ok(
            json!({"coverage":info["coverage"],"snapshot":info["snapshot"],"warnings":warnings,"hits":hits,"next_cursor":null}),
        )
    } else {
        Ok(json!({"hit":base,"decisions":[],"alternatives":[]}))
    }
}

const NUMBER_WORDS_0_19: &[&str] = &[
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
];
const TENS_WORDS: &[(&str, u32)] = &[
    ("twenty", 20),
    ("thirty", 30),
    ("forty", 40),
    ("fifty", 50),
    ("sixty", 60),
    ("seventy", 70),
    ("eighty", 80),
    ("ninety", 90),
];
const ORDINALS: &[(&str, &str)] = &[
    ("1st", "first"),
    ("2nd", "second"),
    ("3rd", "third"),
    ("4th", "fourth"),
    ("5th", "fifth"),
    ("6th", "sixth"),
    ("7th", "seventh"),
    ("8th", "eighth"),
    ("9th", "ninth"),
    ("10th", "tenth"),
    ("11th", "eleventh"),
    ("12th", "twelfth"),
];
const MONTH_GROUPS: &[&[&str]] = &[
    &["jan", "january"],
    &["feb", "february"],
    &["mar", "march"],
    &["apr", "april"],
    &["jun", "june"],
    &["jul", "july"],
    &["aug", "august"],
    &["sep", "sept", "september"],
    &["oct", "october"],
    &["nov", "november"],
    &["dec", "december"],
];

fn quote_fts(s: &str) -> String {
    format!("\"{}\"", s.replace('"', "\"\""))
}

fn word_to_0_19(w: &str) -> Option<u32> {
    NUMBER_WORDS_0_19
        .iter()
        .position(|&x| x == w)
        .map(|i| i as u32)
}

fn word_to_tens(w: &str) -> Option<u32> {
    TENS_WORDS.iter().find(|&&(tw, _)| tw == w).map(|&(_, v)| v)
}

fn word_to_1_9(w: &str) -> Option<u32> {
    let v = word_to_0_19(w)?;
    (1..=9).contains(&v).then_some(v)
}

fn num_to_words(n: u32) -> Option<(String, Option<String>)> {
    if n <= 19 {
        return Some((NUMBER_WORDS_0_19[n as usize].to_string(), None));
    }
    if n <= 99 {
        let tens = (n / 10) * 10;
        let ones = n % 10;
        let tw = TENS_WORDS
            .iter()
            .find(|&&(_, v)| v == tens)
            .map(|&(w, _)| w)?;
        if ones == 0 {
            return Some((tw.to_string(), None));
        }
        return Some((
            tw.to_string(),
            Some(NUMBER_WORDS_0_19[ones as usize].to_string()),
        ));
    }
    None
}

fn trim_edge_punct(s: &str) -> &str {
    s.trim_matches(|c: char| matches!(c, ',' | ';' | ':' | '!' | '?'))
}

fn comma_insert(int_part: &str) -> String {
    let mut out = String::new();
    for (i, ch) in int_part.chars().rev().enumerate() {
        if i > 0 && i % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out.chars().rev().collect()
}

fn month_num_to_names(mm: u32) -> Option<&'static [&'static str]> {
    match mm {
        1 => Some(&["jan", "january"]),
        2 => Some(&["feb", "february"]),
        3 => Some(&["mar", "march"]),
        4 => Some(&["apr", "april"]),
        5 => Some(&["may"]),
        6 => Some(&["jun", "june"]),
        7 => Some(&["jul", "july"]),
        8 => Some(&["aug", "august"]),
        9 => Some(&["sep", "sept", "september"]),
        10 => Some(&["oct", "october"]),
        11 => Some(&["nov", "november"]),
        12 => Some(&["dec", "december"]),
        _ => None,
    }
}

fn parse_numeric_date_full(tok: &str) -> Option<(i32, u32, u32)> {
    let k = trim_edge_punct(tok).trim_end_matches('.');
    let sep = if k.contains('/') {
        '/'
    } else if k.contains('-') {
        '-'
    } else {
        return None;
    };
    let parts: Vec<&str> = k.split(sep).collect();
    if parts.len() != 3
        || parts
            .iter()
            .any(|p| p.is_empty() || !p.bytes().all(|b| b.is_ascii_digit()))
    {
        return None;
    }
    let (y, m, d) = if parts[0].len() == 4 && parts[1].len() <= 2 && parts[2].len() <= 2 {
        (
            parts[0].parse::<i32>().ok()?,
            parts[1].parse::<u32>().ok()?,
            parts[2].parse::<u32>().ok()?,
        )
    } else if parts[2].len() == 4 && parts[0].len() <= 2 && parts[1].len() <= 2 {
        (
            parts[2].parse::<i32>().ok()?,
            parts[0].parse::<u32>().ok()?,
            parts[1].parse::<u32>().ok()?,
        )
    } else {
        return None;
    };
    if !(1800..=2100).contains(&y) || NaiveDate::from_ymd_opt(y, m, d).is_none() {
        return None;
    }
    Some((y, m, d))
}

const INVARIANT_S_WORDS: &[&str] = &[
    "this",
    "these",
    "those",
    "means",
    "does",
    "goes",
    "plus",
    "thus",
    "less",
    "always",
    "sometimes",
    "perhaps",
    "across",
    "unless",
    "hers",
    "ours",
    "yours",
    "theirs",
    "lens",
    "news",
    "series",
    "species",
    "christmas",
    "texas",
    "canvas",
    "atlas",
    "alias",
    "versus",
    "minus",
    "bonus",
    "focus",
    "campus",
    "status",
    "virus",
    "circus",
    "basis",
    "analysis",
    "crisis",
    "thesis",
    "census",
    "nexus",
    "bias",
    "chaos",
];

fn plural_singular_variant(tok: &str) -> Option<String> {
    let clean = trim_edge_punct(tok).trim_end_matches('.');
    if clean.is_empty() || !clean.bytes().all(|b| b.is_ascii_alphabetic()) {
        return None;
    }
    let w = clean.to_ascii_lowercase();
    if INVARIANT_S_WORDS.contains(&w.as_str()) {
        return None;
    }
    let len = w.len();
    if w.ends_with('s') {
        if w.ends_with("sses") && len >= 6 {
            return Some(w[..len - 2].to_string());
        }
        if w.ends_with("ss") && len >= 4 {
            return Some(format!("{w}es"));
        }
        if w.ends_with("us")
            || w.ends_with("is")
            || w.ends_with("as")
            || w.ends_with("os")
            || w.ends_with("ics")
        {
            return None;
        }
        if matches!(
            w.as_str(),
            "movies"
                | "cookies"
                | "zombies"
                | "brownies"
                | "selfies"
                | "calories"
                | "beanies"
                | "hoodies"
                | "veggies"
                | "genies"
                | "goalies"
                | "hippies"
        ) {
            return Some(w[..len - 1].to_string());
        }
        if w.ends_with("ies") && len >= 5 {
            return Some(format!("{}y", &w[..len - 3]));
        }
        if (w.ends_with("ches") || w.ends_with("shes") || w.ends_with("xes") || w.ends_with("zes"))
            && len >= 5
        {
            return Some(w[..len - 2].to_string());
        }
        if len >= 4 {
            return Some(w[..len - 1].to_string());
        }
        return None;
    }
    if w.ends_with('y') && len >= 4 {
        let prev = w.as_bytes()[len - 2];
        if !matches!(prev, b'a' | b'e' | b'i' | b'o' | b'u') {
            return Some(format!("{}ies", &w[..len - 1]));
        }
    }
    if (w.ends_with("ch") || w.ends_with("sh")) && len >= 4
        || (w.ends_with('x') || w.ends_with('z')) && len >= 3
    {
        return Some(format!("{w}es"));
    }
    if len >= 4 {
        return Some(format!("{w}s"));
    }
    None
}

fn month_name_to_num(w: &str) -> Option<(u32, &'static [&'static str])> {
    let k = w.trim_end_matches('.');
    match k {
        "jan" | "january" => Some((1, &["jan", "january"])),
        "feb" | "february" => Some((2, &["feb", "february"])),
        "mar" | "march" => Some((3, &["mar", "march"])),
        "apr" | "april" => Some((4, &["apr", "april"])),
        "may" => Some((5, &["may"])),
        "jun" | "june" => Some((6, &["jun", "june"])),
        "jul" | "july" => Some((7, &["jul", "july"])),
        "aug" | "august" => Some((8, &["aug", "august"])),
        "sep" | "sept" | "september" => Some((9, &["sep", "sept", "september"])),
        "oct" | "october" => Some((10, &["oct", "october"])),
        "nov" | "november" => Some((11, &["nov", "november"])),
        "dec" | "december" => Some((12, &["dec", "december"])),
        _ => None,
    }
}

fn parse_day_1_31(w: &str) -> Option<(u32, Vec<String>)> {
    let k = trim_edge_punct(w)
        .trim_end_matches('.')
        .to_ascii_lowercase();
    let num_part = ["st", "nd", "rd", "th"]
        .iter()
        .find_map(|suf| k.strip_suffix(suf))
        .filter(|stem| !stem.is_empty() && stem.bytes().all(|b| b.is_ascii_digit()))
        .unwrap_or(k.as_str());
    if num_part.len() <= 2 && !num_part.is_empty() && num_part.bytes().all(|b| b.is_ascii_digit()) {
        let d = num_part.parse::<u32>().ok()?;
        if (1..=31).contains(&d) {
            let mut forms = vec![quote_fts(&d.to_string())];
            if d < 10 {
                forms.push(quote_fts(&format!("{d:02}")));
            }
            if let Some((tw, ow)) = num_to_words(d) {
                if let Some(o) = ow {
                    forms.push(format!("({} + {})", quote_fts(&tw), quote_fts(&o)));
                } else {
                    forms.push(quote_fts(&tw));
                }
            }
            return Some((d, vec![format!("({})", forms.join(" OR "))]));
        }
    }
    if let Some(d) = word_to_0_19(&k) {
        if (1..=19).contains(&d) {
            let mut forms = vec![quote_fts(&k), quote_fts(&d.to_string())];
            if d < 10 {
                forms.push(quote_fts(&format!("{d:02}")));
            }
            return Some((d, vec![format!("({})", forms.join(" OR "))]));
        }
    }
    if let Some(&(_, d)) = TENS_WORDS
        .iter()
        .find(|&&(word, val)| word == k && (val == 20 || val == 30))
    {
        return Some((
            d,
            vec![format!(
                "({} OR {})",
                quote_fts(&k),
                quote_fts(&d.to_string())
            )],
        ));
    }
    None
}

fn expand_unquoted_token(tok: &str, next_tok: Option<&str>) -> (String, usize) {
    let low = trim_edge_punct(tok).to_ascii_lowercase();
    // Month + day natural date match: "october 8" / "oct 8" / "may 3" also matches numeric "10/08" or "2025-10-08".
    if let (Some((mm, grp)), Some(nt)) = (month_name_to_num(&low), next_tok) {
        if let Some((dd, day_exprs)) = parse_day_1_31(nt) {
            let month_expr = if grp.len() == 1 {
                quote_fts(grp[0])
            } else {
                format!(
                    "({})",
                    grp.iter()
                        .map(|m| quote_fts(m))
                        .collect::<Vec<_>>()
                        .join(" OR ")
                )
            };
            let mm_pad = format!("{mm:02}");
            let mm_plain = mm.to_string();
            let dd_pad = format!("{dd:02}");
            let dd_plain = dd.to_string();
            let mut alts = vec![format!("({month_expr} AND {})", day_exprs[0])];
            alts.push(format!("({} + {})", quote_fts(&mm_pad), quote_fts(&dd_pad)));
            if dd_pad != dd_plain {
                alts.push(format!(
                    "({} + {})",
                    quote_fts(&mm_pad),
                    quote_fts(&dd_plain)
                ));
            }
            if mm_pad != mm_plain {
                alts.push(format!(
                    "({} + {})",
                    quote_fts(&mm_plain),
                    quote_fts(&dd_pad)
                ));
                if dd_pad != dd_plain {
                    alts.push(format!(
                        "({} + {})",
                        quote_fts(&mm_plain),
                        quote_fts(&dd_plain)
                    ));
                }
            }
            return (format!("({})", alts.join(" OR ")), 2);
        }
    }
    // Thousands-grouped money/number equivalence: "1840.00" <-> "1,840.00" (skip bare 4-digit years like 2025).
    let had_cur = low.starts_with(['$', '€', '£', '¥']);
    let num_clean = low
        .trim_start_matches(['$', '€', '£', '¥'])
        .trim_end_matches('.');
    let had_comma = num_clean.contains(',');
    if !num_clean.is_empty()
        && num_clean
            .bytes()
            .all(|b| b.is_ascii_digit() || b == b',' || b == b'.')
    {
        let no_commas = num_clean.replace(',', "");
        let (int_p, frac_opt) = match no_commas.split_once('.') {
            Some((a, b)) => (a, Some(b)),
            None => (no_commas.as_str(), None),
        };
        let bare_non_year_int = frac_opt.is_none()
            && !had_cur
            && !had_comma
            && !int_p.starts_with('0')
            && int_p.bytes().all(|b| b.is_ascii_digit())
            && (int_p.len() >= 5
                || (int_p.len() == 4
                    && int_p
                        .parse::<u32>()
                        .is_ok_and(|y| y != 1099 && !(1800..=2100).contains(&y))));
        if (frac_opt.is_some() || had_cur || had_comma || bare_non_year_int)
            && int_p.len() >= 4
            && int_p.bytes().all(|b| b.is_ascii_digit())
            && !int_p.starts_with('0')
            && frac_opt.is_none_or(|f| !f.is_empty() && f.bytes().all(|b| b.is_ascii_digit()))
        {
            let with_commas = comma_insert(int_p);
            let (plain_form, comma_form) = match frac_opt {
                Some(f) => (format!("{int_p}.{f}"), format!("{with_commas}.{f}")),
                None => (int_p.to_string(), with_commas),
            };
            return (
                format!("({} OR {})", quote_fts(&plain_form), quote_fts(&comma_form)),
                1,
            );
        }
    }
    // Compound two-word spelled number: "twenty four" -> (("twenty" "four") OR "24").
    if let (Some(tens), Some(nt)) = (word_to_tens(&low), next_tok) {
        let nlow = trim_edge_punct(nt).to_ascii_lowercase();
        if let Some(ones) = word_to_1_9(&nlow) {
            let val = tens + ones;
            let (tw, ow) = num_to_words(val).unwrap();
            let ow = ow.unwrap();
            return (
                format!(
                    "(({} + {}) OR {})",
                    quote_fts(&tw),
                    quote_fts(&ow),
                    quote_fts(&val.to_string())
                ),
                2,
            );
        }
        return (
            format!("({} OR {})", quote_fts(&low), quote_fts(&tens.to_string())),
            1,
        );
    }
    // Hyphenated compound spelled number: "twenty-four" -> (("twenty" "four") OR "24").
    if let Some((left, right)) = low.split_once('-') {
        if let (Some(tens), Some(ones)) = (word_to_tens(left), word_to_1_9(right)) {
            let val = tens + ones;
            return (
                format!(
                    "(({} + {}) OR {})",
                    quote_fts(left),
                    quote_fts(right),
                    quote_fts(&val.to_string())
                ),
                1,
            );
        }
    }
    // Single-word cardinal 0..19 -> ("fourteen" OR "14").
    if let Some(val) = word_to_0_19(&low) {
        return (
            format!("({} OR {})", quote_fts(&low), quote_fts(&val.to_string())),
            1,
        );
    }
    // Digits 0..99 (avoid leading-zero codes like "04").
    if (low.len() == 1 || (low.len() == 2 && !low.starts_with('0')))
        && low.bytes().all(|b| b.is_ascii_digit())
    {
        if let Ok(val) = low.parse::<u32>() {
            if let Some((tw, ow)) = num_to_words(val) {
                return match ow {
                    None => (format!("({} OR {})", quote_fts(&low), quote_fts(&tw)), 1),
                    Some(o) => (
                        format!(
                            "({} OR ({} + {}))",
                            quote_fts(&low),
                            quote_fts(&tw),
                            quote_fts(&o)
                        ),
                        1,
                    ),
                };
            }
        }
    }
    // Ordinals 1st..12th <-> first..twelfth.
    for &(dig, word) in ORDINALS {
        if low == dig || low == word {
            return (format!("({} OR {})", quote_fts(dig), quote_fts(word)), 1);
        }
    }
    // Reverse numeric full date match: "05/03/2025", "5/3/2025", or "2025-05-03" also matches "May 3, 2025" and alternate numeric forms.
    if let Some((y, mm, dd)) = parse_numeric_date_full(&low) {
        let mm_pad = format!("{mm:02}");
        let mm_plain = mm.to_string();
        let dd_pad = format!("{dd:02}");
        let dd_plain = dd.to_string();
        let yyyy = y.to_string();
        let mut alts: Vec<String> = Vec::new();
        let mut push_uniq = |s: String| {
            if !alts.contains(&s) {
                alts.push(s);
            }
        };
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&mm_pad),
            quote_fts(&dd_pad),
            quote_fts(&yyyy)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&mm_plain),
            quote_fts(&dd_plain),
            quote_fts(&yyyy)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&mm_pad),
            quote_fts(&dd_plain),
            quote_fts(&yyyy)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&mm_plain),
            quote_fts(&dd_pad),
            quote_fts(&yyyy)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&yyyy),
            quote_fts(&mm_pad),
            quote_fts(&dd_pad)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&yyyy),
            quote_fts(&mm_plain),
            quote_fts(&dd_plain)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&yyyy),
            quote_fts(&mm_pad),
            quote_fts(&dd_plain)
        ));
        push_uniq(format!(
            "({} + {} + {})",
            quote_fts(&yyyy),
            quote_fts(&mm_plain),
            quote_fts(&dd_pad)
        ));
        if let Some(grp) = month_num_to_names(mm) {
            let month_expr = if grp.len() == 1 {
                quote_fts(grp[0])
            } else {
                format!(
                    "({})",
                    grp.iter()
                        .map(|m| quote_fts(m))
                        .collect::<Vec<_>>()
                        .join(" OR ")
                )
            };
            let mut day_forms = vec![quote_fts(&dd_plain)];
            if dd < 10 {
                day_forms.push(quote_fts(&dd_pad));
            }
            if let Some((tw, ow)) = num_to_words(dd) {
                if let Some(o) = ow {
                    day_forms.push(format!("({} + {})", quote_fts(&tw), quote_fts(&o)));
                } else {
                    day_forms.push(quote_fts(&tw));
                }
            }
            push_uniq(format!(
                "({month_expr} AND ({}) AND {})",
                day_forms.join(" OR "),
                quote_fts(&yyyy)
            ));
        }
        return (format!("({})", alts.join(" OR ")), 1);
    }
    // Unambiguous month abbreviations <-> full month names.
    let month_key = low.trim_end_matches('.');
    for grp in MONTH_GROUPS {
        if grp.contains(&month_key) {
            let alts = grp
                .iter()
                .map(|m| quote_fts(m))
                .collect::<Vec<_>>()
                .join(" OR ");
            return (format!("({alts})"), 1);
        }
    }
    // Safe singular/plural equivalence (and possessive/apostrophe stems like "lowes" -> "lowe" matching FTS5 "Lowe's").
    if let Some(alt) = plural_singular_variant(tok) {
        let base = trim_edge_punct(tok).trim_end_matches('.');
        return (format!("({} OR {})", quote_fts(base), quote_fts(&alt)), 1);
    }
    (quote_fts(tok), 1)
}

fn build_fts_query(raw: &str) -> (String, Option<String>) {
    let trimmed = raw.trim();
    if trimmed.len() >= 2
        && trimmed.starts_with('"')
        && trimmed.ends_with('"')
        && !trimmed[1..trimmed.len() - 1].contains('"')
    {
        let inner = &trimmed[1..trimmed.len() - 1];
        if !inner.trim().is_empty() {
            return (quote_fts(inner), None);
        }
    }
    // Parse alternating quoted phrases (literal) and unquoted tokens (with number/ordinal/month expansion) joined with AND.
    let mut parts: Vec<String> = Vec::new();
    let mut boost_tokens: Vec<String> = Vec::new();
    let mut chars = trimmed.chars().peekable();
    while let Some(&ch) = chars.peek() {
        if ch.is_whitespace() {
            chars.next();
            continue;
        }
        if ch == '"' {
            chars.next();
            let mut phrase = String::new();
            for c in chars.by_ref() {
                if c == '"' {
                    break;
                }
                phrase.push(c);
            }
            if !phrase.trim().is_empty() {
                parts.push(quote_fts(&phrase));
            }
        } else {
            let mut run: Vec<String> = Vec::new();
            while let Some(&c) = chars.peek() {
                if c == '"' {
                    break;
                }
                if c.is_whitespace() {
                    chars.next();
                    continue;
                }
                let mut tok = String::new();
                while let Some(&tc) = chars.peek() {
                    if tc.is_whitespace() || tc == '"' {
                        break;
                    }
                    tok.push(tc);
                    chars.next();
                }
                if !tok.is_empty() {
                    boost_tokens.push(tok.to_lowercase());
                    run.push(tok);
                }
            }
            let mut idx = 0;
            while idx < run.len() {
                let next = run.get(idx + 1).map(String::as_str);
                let (clause, consumed) = expand_unquoted_token(&run[idx], next);
                parts.push(clause);
                idx += consumed;
            }
        }
    }
    if parts.is_empty() {
        return (quote_fts(trimmed), None);
    }
    let expr = parts.join(" AND ");
    let phrase_lower =
        (!trimmed.contains('"') && boost_tokens.len() >= 2).then(|| boost_tokens.join(" "));
    (expr, phrase_lower)
}

fn extract_decimal_tokens(raw: &str) -> Vec<String> {
    let mut out = Vec::new();
    for tok in raw.split_whitespace() {
        let stripped = tok
            .trim_matches(|c: char| !c.is_ascii_digit() && c != '.' && c != ',')
            .trim_end_matches('.')
            .replace(',', "");
        if let Some((int_p, frac_p)) = stripped.split_once('.') {
            if !int_p.is_empty()
                && int_p.bytes().all(|b| b.is_ascii_digit())
                && frac_p.len() == 2
                && frac_p.bytes().all(|b| b.is_ascii_digit())
            {
                out.push(format!("{int_p}.{frac_p}"));
            }
        }
    }
    out
}

fn build_jump_target(path: &str, loc: &Value) -> String {
    let sfx = jump_suffix(loc);
    if sfx.is_empty() {
        path.to_string()
    } else {
        format!("{path}{sfx}")
    }
}

fn round3(v: f64) -> f64 {
    (v * 1000.0).round() / 1000.0
}

fn strip_control(s: &str) -> String {
    s.chars().filter(|c| !c.is_control()).collect()
}

fn fmt_date_prefix(ts: Option<&str>) -> Option<String> {
    let cleaned = strip_control(ts?.trim());
    (!cleaned.is_empty()).then(|| cleaned.chars().take(10).collect())
}

fn format_hit_locations(h: &Value) -> Vec<String> {
    let mut out = Vec::new();
    let state = h["asset_state"].as_str().unwrap_or("available");
    let srcs = h["sources"].as_array();
    let hist = h["historical_locations"].as_array();
    let src_len = srcs.map_or(0, Vec::len);
    let has_hist = hist.is_some_and(|a| !a.is_empty());
    if src_len > 1 || state != "available" || has_hist {
        if let Some(arr) = srcs {
            let mut items = Vec::new();
            for s in arr.iter().take(4) {
                let alias = strip_control(s["alias"].as_str().unwrap_or("?"));
                let path = strip_control(s["path"].as_str().unwrap_or("?"));
                let obs = s["observation_status"].as_str().unwrap_or("current");
                let avail = s["available"].as_bool() == Some(true);
                let tag = if obs == "historical" {
                    let kind_word = if s["replaced"].as_bool() == Some(true) {
                        "replaced"
                    } else {
                        "lost"
                    };
                    match fmt_date_prefix(s["last_seen"].as_str()) {
                        Some(d) => format!("{alias} ({kind_word}, last seen {d})"),
                        None => format!("{alias} ({kind_word})"),
                    }
                } else if !avail {
                    format!("{alias} (offline)")
                } else {
                    alias
                };
                items.push(format!("[{tag}] {path}"));
            }
            if arr.len() > 4 {
                items.push(format!("(+{} more)", arr.len() - 4));
            }
            if !items.is_empty() {
                out.push(format!("    locations: {}", items.join(", ")));
            }
        }
        if let Some(harr) = hist.filter(|a| !a.is_empty()) {
            let mut fitems = Vec::new();
            for l in harr.iter().take(3) {
                let alias = strip_control(l["alias"].as_str().unwrap_or("?"));
                let path = strip_control(l["path"].as_str().unwrap_or("?"));
                let rep_word = if l["replaced"].as_bool() == Some(true) {
                    "replaced, "
                } else {
                    ""
                };
                let tag = match fmt_date_prefix(l["last_seen"].as_str()) {
                    Some(d) => format!("{alias}, {rep_word}last seen {d}"),
                    None if !rep_word.is_empty() => format!("{alias}, replaced"),
                    None => alias,
                };
                fitems.push(format!("[{tag}] {path}"));
            }
            if harr.len() > 3 {
                fitems.push(format!("(+{} more)", harr.len() - 3));
            }
            out.push(format!("    formerly: {}", fitems.join(", ")));
        }
    }
    out
}

pub fn format_hits_human(res: &Value) -> String {
    let mut lines = Vec::new();
    let hist_only = res["historical_only_matches"].as_u64().unwrap_or(0);
    let hits = res.get("hits").and_then(Value::as_array);
    let results = res.get("results").and_then(Value::as_array);
    if let Some(arr) = hits {
        if arr.is_empty() {
            if hist_only > 0 {
                lines.push(format!(
                    "No active files matched, but {hist_only} lost/historical match(es) exist in the index."
                ));
                lines.push(
                    "Re-run with --include-historical to see what they contained and where they were last seen."
                        .to_string(),
                );
            } else {
                lines.push("No matching files found.".to_string());
            }
        } else {
            for (idx, h) in arr.iter().enumerate() {
                let jump = strip_control(
                    h.get("jump")
                        .and_then(Value::as_str)
                        .or_else(|| {
                            h["sources"]
                                .as_array()
                                .and_then(|s| s.first())
                                .and_then(|s| s["path"].as_str())
                        })
                        .unwrap_or("<unknown>"),
                );
                let media = strip_control(h["media"].as_str().unwrap_or("other"));
                let kinds = strip_control(
                    &h["kinds"]
                        .as_array()
                        .map(|ks| {
                            ks.iter()
                                .filter_map(Value::as_str)
                                .collect::<Vec<_>>()
                                .join(", ")
                        })
                        .unwrap_or_default(),
                );
                let pver = strip_control(h["plugin_version"].as_str().unwrap_or(""));
                let total_str = h["evidence"]
                    .as_array()
                    .and_then(|ev| ev.iter().find(|e| e["field"] == "total_candidate"))
                    .and_then(|e| e.get("value"))
                    .map(|v| {
                        let dec = strip_control(v["decimal"].as_str().unwrap_or(""));
                        match v["currency"].as_str() {
                            Some(cur) if !cur.is_empty() => {
                                format!("  total: {} {dec}", strip_control(cur))
                            }
                            _ => format!("  total: {dec}"),
                        }
                    })
                    .unwrap_or_default();
                let state_badge = match h["asset_state"].as_str().unwrap_or("available") {
                    "offline" => "  [offline]".to_string(),
                    "lost" => {
                        let all_replaced = h["sources"].as_array().is_some_and(|a| {
                            !a.is_empty() && a.iter().all(|s| s["replaced"].as_bool() == Some(true))
                        });
                        let label = if all_replaced { "replaced" } else { "lost" };
                        let newest_seen = h["sources"].as_array().and_then(|a| {
                            a.iter()
                                .filter_map(|s| s["last_seen"].as_str())
                                .max()
                                .and_then(|s| fmt_date_prefix(Some(s)))
                        });
                        match newest_seen {
                            Some(d) => format!("  [{label} · last seen {d}]"),
                            None => format!("  [{label}]"),
                        }
                    }
                    _ => String::new(),
                };
                lines.push(format!(
                    "#{}  {jump}  [{media} | {kinds}]  ({pver}){total_str}{state_badge}",
                    idx + 1
                ));
                let short_hit: String = h["hit_id"]
                    .as_str()
                    .map(|s| strip_control(s).chars().take(8).collect::<String>())
                    .unwrap_or_default();
                let short_sha: String = h["asset_id"]
                    .as_str()
                    .map(|s| strip_control(s).chars().take(8).collect::<String>())
                    .unwrap_or_default();
                let id_tag = if !short_hit.is_empty() && !short_sha.is_empty() {
                    format!("  [hit:{short_hit} sha:{short_sha}]")
                } else {
                    String::new()
                };
                let score_tag = match (h["score_type"].as_str(), h["score"].as_f64()) {
                    (Some("text_rank"), Some(sc)) => format!("  [score {sc:.3}]"),
                    _ => String::new(),
                };
                if let Some(why) = h["match_reason"].as_str() {
                    lines.push(format!(
                        "    why: {}{score_tag}{id_tag}",
                        strip_control(why)
                    ));
                } else if !score_tag.is_empty() || !id_tag.is_empty() {
                    let meta = format!("{score_tag}{id_tag}");
                    lines.push(format!("    id: {}", meta.trim_start()));
                }
                if let Some(em) = h["evidence"]
                    .as_array()
                    .and_then(|ev| ev.iter().find(|e| e["field"] == "email_meta"))
                    .and_then(|e| e.get("value"))
                {
                    let from_s: String = em["from"]
                        .as_str()
                        .map(|s| strip_control(s).chars().take(80).collect())
                        .unwrap_or_default();
                    let subj_s: String = em["subject"]
                        .as_str()
                        .map(|s| strip_control(s).chars().take(100).collect())
                        .unwrap_or_default();
                    let meta_parts: Vec<&str> = [from_s.as_str(), subj_s.as_str()]
                        .into_iter()
                        .filter(|s| !s.is_empty())
                        .collect();
                    if !meta_parts.is_empty() {
                        lines.push(format!("    email: {}", meta_parts.join(" · ")));
                    }
                }
                let snip = h["matched_excerpt"]
                    .as_str()
                    .or_else(|| {
                        h["evidence"]
                            .as_array()
                            .and_then(|ev| ev.iter().find(|e| e["field"] == "text"))
                            .and_then(|e| e["excerpt"].as_str())
                    })
                    .unwrap_or("");
                let one_line = snip.split_whitespace().collect::<Vec<_>>().join(" ");
                if !one_line.is_empty() {
                    let clipped: String = strip_control(&one_line).chars().take(180).collect();
                    lines.push(format!("    \"{clipped}\""));
                }
                lines.extend(format_hit_locations(h));
                if let Some(mcount) = h["matched_segments"].as_u64() {
                    if mcount > 1 {
                        let others: Vec<String> = h["other_matches"]
                            .as_array()
                            .map(|a| {
                                a.iter()
                                    .filter_map(Value::as_str)
                                    .map(strip_control)
                                    .collect()
                            })
                            .unwrap_or_default();
                        let more = h["other_matches_more"].as_u64().unwrap_or(0);
                        let mut suffix = others.join(", ");
                        if more > 0 {
                            if !suffix.is_empty() {
                                suffix.push_str(&format!(" (+{more} more)"));
                            } else {
                                suffix = format!("+{more} more");
                            }
                        }
                        if !suffix.is_empty() {
                            lines.push(format!("    also matched: {suffix} ({mcount} segments)"));
                        }
                    }
                }
            }
            if hist_only > 0 {
                lines.push(format!(
                    "Note: {hist_only} additional lost/historical match(es) exist in the index (add --include-historical to inspect)."
                ));
            }
        }
    } else if let Some(arr) = results {
        let fields: Vec<&str> = res["fields"]
            .as_array()
            .map(|f| f.iter().filter_map(Value::as_str).collect())
            .unwrap_or_default();
        if arr.is_empty() {
            if hist_only > 0 {
                lines.push(format!(
                    "No active files matched, but {hist_only} lost/historical match(es) exist in the index."
                ));
                lines.push(
                    "Re-run with --include-historical to see what they contained and where they were last seen."
                        .to_string(),
                );
            } else {
                lines.push("No matching files found.".to_string());
            }
        } else {
            for (idx, row) in arr.iter().enumerate() {
                if let Some(vals) = row.as_array() {
                    let pairs: Vec<String> = fields
                        .iter()
                        .zip(vals.iter())
                        .map(|(k, v)| {
                            format!("{}={}", strip_control(k), strip_control(&v.to_string()))
                        })
                        .collect();
                    lines.push(format!("#{}  {}", idx + 1, pairs.join("  ")));
                }
            }
            if hist_only > 0 {
                lines.push(format!(
                    "Note: {hist_only} additional lost/historical match(es) exist in the index (add --include-historical to inspect)."
                ));
            }
        }
    }
    if let Some(warns) = res["warnings"].as_array() {
        let ws: Vec<String> = warns
            .iter()
            .filter_map(Value::as_str)
            .map(strip_control)
            .collect();
        if !ws.is_empty() {
            lines.push(format!("warnings: {}", ws.join(", ")));
        }
    }
    lines.join("\n") + "\n"
}

fn posix_quote(s: &str) -> String {
    format!("'{}'", strip_control(s).replace('\'', "'\\''"))
}

pub fn format_plugins_human(res: &Value) -> String {
    let mut lines = Vec::new();
    let plugins = res["plugins"].as_array();
    let Some(arr) = plugins else {
        return "No plugins reported.\n".to_string();
    };
    if arr.is_empty() {
        lines.push(if res["stale_only"].as_bool() == Some(true) {
            "All indexed plugins are up to date (0 stale assets).".to_string()
        } else {
            "No plugins loaded.".to_string()
        });
        return lines.join("\n") + "\n";
    }
    let mut total_stale: i64 = 0;
    let mut total_active_stale: i64 = 0;
    let mut total_hist_stale: i64 = 0;
    let mut stale_plugin_count: usize = 0;
    for p in arr {
        let id = strip_control(p["id"].as_str().unwrap_or("?"));
        let raw_ver = p["version"].as_str().unwrap_or("?");
        let ver = strip_control(raw_ver);
        let status = strip_control(p["status"].as_str().unwrap_or("core"));
        let kind = strip_control(p["kind"].as_str().unwrap_or("builtin"));
        let enabled = if p["enabled_by_default"].as_bool() == Some(true) {
            "default"
        } else {
            "opt-in"
        };
        let extra = match (
            p.get("indexed_assets").and_then(Value::as_i64),
            p.get("stale_assets").and_then(Value::as_i64),
        ) {
            (Some(idx), Some(st)) => {
                let active_st = p
                    .get("active_stale_assets")
                    .and_then(Value::as_i64)
                    .unwrap_or(st);
                let hist_st = p
                    .get("historical_stale_assets")
                    .and_then(Value::as_i64)
                    .unwrap_or(0);
                total_stale += st;
                total_active_stale += active_st;
                total_hist_stale += hist_st;
                if active_st > 0 {
                    stale_plugin_count += 1;
                }
                let hist_note = if hist_st > 0 {
                    format!(" [incl. {hist_st} historical/lost]")
                } else {
                    String::new()
                };
                let mut stored_note = String::new();
                if st > 0 {
                    if let Some(by_ver) = p["indexed_by_version"].as_object() {
                        let stale_parts: Vec<String> = by_ver
                            .iter()
                            .filter(|(k, _)| k.as_str() != raw_ver)
                            .map(|(k, v)| {
                                format!("{} ({})", strip_control(k), v.as_i64().unwrap_or(0))
                            })
                            .collect();
                        if !stale_parts.is_empty() {
                            stored_note = format!(" [stored: {}]", stale_parts.join(", "));
                        }
                    }
                }
                let fail_note = match p.get("failed_assets").and_then(Value::as_i64) {
                    Some(f) if f > 0 => format!(" failed={f}"),
                    _ => String::new(),
                };
                format!("  indexed={idx} stale={st}{fail_note}{hist_note}{stored_note}")
            }
            _ => String::new(),
        };
        lines.push(format!(
            "- {id:<18} {ver:<32} [{kind}/{status}/{enabled}]{extra}"
        ));
    }
    if total_active_stale > 0 {
        let home_arg = res["catalog_home"]
            .as_str()
            .map(posix_quote)
            .unwrap_or_else(|| "<STATE>".to_string());
        let need_ocr = arr.iter().any(|p| {
            p["id"] == "ocr"
                && p["active_stale_assets"]
                    .as_i64()
                    .or_else(|| p["stale_assets"].as_i64())
                    .unwrap_or(0)
                    > 0
        });
        let need_embed = arr.iter().any(|p| {
            p["id"] == "visual_embed"
                && p["active_stale_assets"]
                    .as_i64()
                    .or_else(|| p["stale_assets"].as_i64())
                    .unwrap_or(0)
                    > 0
        });
        let need_ext = arr.iter().any(|p| {
            p["kind"] == "external"
                && p["active_stale_assets"]
                    .as_i64()
                    .or_else(|| p["stale_assets"].as_i64())
                    .unwrap_or(0)
                    > 0
        });
        let stale_opt_in: Vec<String> = arr
            .iter()
            .filter(|p| {
                p["kind"] == "external"
                    && p["enabled_by_default"].as_bool() != Some(true)
                    && p["active_stale_assets"]
                        .as_i64()
                        .or_else(|| p["stale_assets"].as_i64())
                        .unwrap_or(0)
                        > 0
            })
            .filter_map(|p| p["id"].as_str().map(strip_control))
            .collect();
        let stale_default_ext: Vec<String> = arr
            .iter()
            .filter(|p| {
                p["kind"] == "external"
                    && p["enabled_by_default"].as_bool() == Some(true)
                    && p["active_stale_assets"]
                        .as_i64()
                        .or_else(|| p["stale_assets"].as_i64())
                        .unwrap_or(0)
                        > 0
            })
            .filter_map(|p| p["id"].as_str().map(strip_control))
            .collect();
        let mut extra_flags = String::new();
        if need_ext {
            if let Some(pd) = res["plugin_dir"].as_str() {
                extra_flags.push_str(&format!(" --plugin-dir {}", posix_quote(pd)));
            }
        }
        let mut idx_flags = String::new();
        if !stale_opt_in.is_empty() {
            let mut csv: Vec<String> = vec!["metadata".into(), "native_text".into()];
            if need_ocr {
                csv.push("ocr".into());
            }
            if need_embed {
                csv.push("visual_embed".into());
            }
            for s in stale_default_ext {
                if !csv.contains(&s) {
                    csv.push(s);
                }
            }
            for s in stale_opt_in {
                if !csv.contains(&s) {
                    csv.push(s);
                }
            }
            idx_flags.push_str(&format!(" --plugins {}", posix_quote(&csv.join(","))));
        } else {
            if need_ocr {
                idx_flags.push_str(" --ocr");
            }
            if need_embed {
                idx_flags.push_str(" --embed");
            }
        }
        let target_label = if stale_plugin_count > 1 {
            format!("{total_active_stale} active stale plugin record(s)")
        } else {
            format!("{total_active_stale} active stale asset(s)")
        };
        if let Some(srcs) = res["sources"].as_array().filter(|s| !s.is_empty()) {
            lines.push(format!(
                "\nNext: re-run to upgrade only the {target_label}:"
            ));
            for s in srcs {
                let alias = posix_quote(s["alias"].as_str().unwrap_or("<ALIAS>"));
                let root = posix_quote(s["root"].as_str().unwrap_or("<DIR>"));
                lines.push(format!(
                    "  sift --home {home_arg}{extra_flags} index --source {alias} --root {root}{idx_flags}"
                ));
            }
        } else {
            lines.push(format!(
                "\nNext: re-run `sift --home {home_arg}{extra_flags} index --source <ALIAS> --root <DIR>{idx_flags}` to upgrade only the {target_label}."
            ));
        }
        if total_hist_stale > 0 {
            lines.push(format!(
                "Note: {total_hist_stale} stale record(s) belong to historical/lost assets and will not be re-run by index."
            ));
        }
    } else if total_stale > 0 {
        lines.push(format!(
            "\nNote: all {total_stale} stale record(s) belong to historical/lost assets and will not be re-run by index."
        ));
    }
    let has_indexed_opt_in = arr.iter().any(|p| {
        p["kind"] == "external"
            && p["enabled_by_default"].as_bool() != Some(true)
            && p["indexed_assets"].as_i64().unwrap_or(0) > 0
    });
    if has_indexed_opt_in {
        lines.push("Note: omitting an opt-in plugin on later index runs preserves its already-indexed records.".to_string());
    }
    if let Some(refused) = res["refused_unproven"].as_array() {
        let names: Vec<&str> = refused.iter().filter_map(Value::as_str).collect();
        if !names.is_empty() {
            lines.push(format!(
                "Unproven / not added (exit 3): {}",
                names.join(", ")
            ));
        }
    }
    lines.join("\n") + "\n"
}

fn format_locator_label(loc: &Value) -> String {
    if let Some(p) = loc["page"].as_i64() {
        return format!("page {p}");
    }
    if let Some(m) = loc["message"].as_i64() {
        return format!("msg {m}");
    }
    if let Some(s) = loc["sheet"].as_i64() {
        let nm: String = loc["name"]
            .as_str()
            .map(|v| {
                strip_control(v)
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .chars()
                    .take(48)
                    .collect()
            })
            .unwrap_or_default();
        return if !nm.is_empty() {
            format!("sheet {s} ({nm})")
        } else {
            format!("sheet {s}")
        };
    }
    if let Some(ms) = loc["at_ms"].as_f64() {
        let sec = (ms / 10.0).round() / 100.0;
        return format!("t={sec}s");
    }
    if let Some(name) = loc["name"].as_str() {
        return format!("tag {}", strip_control(name));
    }
    if let (Some(f), Some(l)) = (loc["first"].as_i64(), loc["last"].as_i64()) {
        return format!("L{f}-{l}");
    }
    strip_control(loc["type"].as_str().unwrap_or("segment"))
}

pub fn format_inspect_human(res: &Value) -> String {
    let mut lines = Vec::new();
    let hit = &res["hit"];
    let jump = strip_control(hit["jump"].as_str().unwrap_or("<unknown>"));
    let media = strip_control(hit["media"].as_str().unwrap_or("other"));
    let kinds = strip_control(
        &hit["kinds"]
            .as_array()
            .map(|ks| {
                ks.iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(", ")
            })
            .unwrap_or_default(),
    );
    let pver = strip_control(hit["plugin_version"].as_str().unwrap_or(""));
    lines.push(format!("Hit: {jump}  [{media} | {kinds}]  ({pver})"));
    lines.push(format!(
        "  hit_id:   {}",
        strip_control(hit["hit_id"].as_str().unwrap_or(""))
    ));
    lines.push(format!(
        "  asset_id: {}",
        strip_control(hit["asset_id"].as_str().unwrap_or(""))
    ));
    if let Some(why) = hit["match_reason"].as_str() {
        let label = strip_control(why).replacen("filter match", "indexed record", 1);
        lines.push(format!("  why:      {label}"));
    }
    let cur_locs = res["locations"]["current"]
        .as_array()
        .filter(|a| !a.is_empty());
    let hist_locs = res["locations"]["historical"]
        .as_array()
        .filter(|a| !a.is_empty());
    if let Some(arr) = cur_locs {
        lines.push("Current locations:".to_string());
        for loc in arr {
            let alias = strip_control(loc["alias"].as_str().unwrap_or(""));
            let path = strip_control(
                loc["absolute_path"]
                    .as_str()
                    .or_else(|| loc["path"].as_str())
                    .unwrap_or(""),
            );
            let av = if loc["available"].as_bool() == Some(true) {
                "available"
            } else {
                "offline"
            };
            let seen = fmt_date_prefix(loc["last_seen"].as_str())
                .map(|d| format!("  (last seen {d})"))
                .unwrap_or_default();
            lines.push(format!("  - [{alias} | {av}] {path}{seen}"));
        }
    } else if hist_locs.is_none() {
        if let Some(paths) = res["resolved_paths"].as_array().filter(|a| !a.is_empty()) {
            lines.push("Locations:".to_string());
            for p in paths {
                let alias = strip_control(p["alias"].as_str().unwrap_or(""));
                let ap = strip_control(p["absolute_path"].as_str().unwrap_or(""));
                let av = if p["available"].as_bool() == Some(true) {
                    "available"
                } else {
                    "offline"
                };
                lines.push(format!("  - [{alias} | {av}] {ap}"));
            }
        }
    }
    if let Some(arr) = hist_locs {
        let heading = if arr.iter().any(|l| l["replaced"].as_bool() == Some(true)) {
            "Historical locations (replaced, lost, or moved):"
        } else {
            "Historical locations (lost or moved):"
        };
        lines.push(heading.to_string());
        for loc in arr {
            let alias = strip_control(loc["alias"].as_str().unwrap_or(""));
            let path = strip_control(
                loc["absolute_path"]
                    .as_str()
                    .or_else(|| loc["path"].as_str())
                    .unwrap_or(""),
            );
            let state = if loc["replaced"].as_bool() == Some(true) {
                "replaced"
            } else {
                "lost"
            };
            let seen = fmt_date_prefix(loc["last_seen"].as_str())
                .map(|d| format!("  (last seen {d})"))
                .unwrap_or_default();
            lines.push(format!("  - [{alias} | {state}] {path}{seen}"));
        }
    }
    if let Some(details) = res["attributes"]["details"].as_object() {
        lines.push("Plugins on this asset:".to_string());
        for (attr, info) in details {
            let attr_s = strip_control(attr);
            let st = strip_control(info["status"].as_str().unwrap_or(""));
            let pv = strip_control(info["plugin_version"].as_str().unwrap_or(""));
            let err_note = if st == "failed" {
                info["detail"]
                    .as_str()
                    .filter(|d| !d.is_empty())
                    .map(|d| {
                        let clipped: String = strip_control(d).chars().take(120).collect();
                        format!("  ({clipped})")
                    })
                    .unwrap_or_default()
            } else {
                String::new()
            };
            lines.push(format!("  - {attr_s:<16} {st:<15} {pv}{err_note}"));
        }
    }
    if let Some(recs) = res["plugin_records"].as_array().filter(|a| !a.is_empty()) {
        lines.push(format!("Indexed records ({}):", recs.len()));
        for r in recs.iter().take(12) {
            let pv = strip_control(r["plugin_version"].as_str().unwrap_or(""));
            let st = strip_control(r["status"].as_str().unwrap_or(""));
            let ll = format_locator_label(&r["locator"]);
            let ks = strip_control(
                &r["kinds"]
                    .as_array()
                    .map(|a| {
                        a.iter()
                            .filter_map(Value::as_str)
                            .collect::<Vec<_>>()
                            .join(",")
                    })
                    .unwrap_or_default(),
            );
            lines.push(format!("  - {ll:<12} {st:<8} [{ks}]  {pv}"));
        }
        if recs.len() > 12 {
            lines.push(format!("  ... ({} more records)", recs.len() - 12));
        }
    }
    if let Some(ev) = hit["evidence"].as_array() {
        if let Some(txt) = ev
            .iter()
            .find(|e| e["field"] == "text")
            .and_then(|e| e["excerpt"].as_str())
        {
            let one_line = strip_control(&txt.split_whitespace().collect::<Vec<_>>().join(" "));
            let clipped: String = one_line.chars().take(240).collect();
            if !clipped.is_empty() {
                lines.push(format!("Excerpt: \"{clipped}\""));
            }
        }
    }
    lines.join("\n") + "\n"
}

pub fn format_index_human(res: &Value) -> String {
    let c = &res["counts"];
    let indexed = c["indexed"].as_u64().unwrap_or(0);
    let unchanged = c["unchanged"].as_u64().unwrap_or(0);
    let dup = c["duplicate"].as_u64().unwrap_or(0);
    let failed = c["failed"].as_u64().unwrap_or(0);
    let upgraded = res["plugin_upgrades"].as_u64().unwrap_or(0);
    let elapsed_ms = res["elapsed_ms"].as_u64().unwrap_or(0);
    let dry = res["dry_run"].as_bool() == Some(true);
    let header = if dry {
        let selected = res["selected_count"]
            .as_u64()
            .or_else(|| c["supported"].as_u64())
            .unwrap_or(0);
        if let Some(cp) = res.get("catalog_preview").filter(|v| v.is_object()) {
            let add_c = cp["would_add"]
                .as_u64()
                .or_else(|| cp["would_index"].as_u64())
                .unwrap_or(0);
            let edit_c = cp["would_edit"].as_u64().unwrap_or(0);
            let upg_c = cp["would_upgrade"].as_u64().unwrap_or(0);
            let unch_c = cp["unchanged"].as_u64().unwrap_or(0);
            let pf_c = cp["previous_failed"].as_u64().unwrap_or(0);
            if edit_c > 0 {
                format!("Dry run: {selected} selected · {add_c} new · {edit_c} edited · {upg_c} would upgrade · {unch_c} unchanged · {pf_c} previously failed ({elapsed_ms} ms)")
            } else {
                format!("Dry run: {selected} selected · {add_c} new · {upg_c} would upgrade · {unch_c} unchanged · {pf_c} previously failed ({elapsed_ms} ms)")
            }
        } else {
            let deferred = c["deferred"].as_u64().unwrap_or(0);
            let excluded = c["excluded"].as_u64().unwrap_or(0);
            format!("Dry run: {selected} selected · {deferred} deferred · {excluded} excluded ({elapsed_ms} ms)")
        }
    } else {
        let removed = c["removed"].as_u64().unwrap_or(0);
        let rem_part = if removed > 0 {
            format!(" · {removed} removed")
        } else {
            String::new()
        };
        format!("Indexed: {indexed} processed · {upgraded} upgraded · {unchanged} unchanged · {dup} duplicate · {failed} failed{rem_part} ({elapsed_ms} ms)")
    };
    let mut lines = vec![header];
    if dry {
        if let Some(cp) = res.get("catalog_preview").filter(|v| v.is_object()) {
            for (key, total_key, label) in [
                ("new_paths", "would_add", "new"),
                ("edited_paths", "would_edit", "edited"),
            ] {
                if let Some(arr) = cp[key].as_array().filter(|a| !a.is_empty()) {
                    let total_n = cp[total_key].as_u64().unwrap_or(arr.len() as u64);
                    lines.push(format!("  {label} ({total_n}):"));
                    let shown = arr.len().min(10);
                    for item in arr.iter().take(shown) {
                        let p = strip_control(item["path"].as_str().unwrap_or(""));
                        lines.push(format!("    - {p}"));
                    }
                    if total_n > shown as u64 {
                        lines.push(format!("    ... ({} more)", total_n - shown as u64));
                    }
                }
            }
            if let Some(ubp) = cp["upgrade_by_plugin"]
                .as_object()
                .filter(|m| !m.is_empty())
            {
                let parts: Vec<String> = ubp
                    .iter()
                    .map(|(k, v)| format!("{}={}", strip_control(k), v.as_u64().unwrap_or(0)))
                    .collect();
                lines.push(format!("  would upgrade plugins: {}", parts.join(", ")));
            }
            if let Some(upaths) = cp["upgrade_paths"].as_array().filter(|a| !a.is_empty()) {
                let total_u = cp["would_upgrade"].as_u64().unwrap_or(upaths.len() as u64);
                lines.push(format!("  would upgrade ({total_u}):"));
                let shown = upaths.len().min(10);
                for u in upaths.iter().take(shown) {
                    let p = strip_control(u["path"].as_str().unwrap_or(""));
                    let ps: Vec<String> = u["plugins"]
                        .as_array()
                        .map(|a| {
                            a.iter()
                                .filter_map(Value::as_str)
                                .map(strip_control)
                                .collect()
                        })
                        .unwrap_or_default();
                    lines.push(format!("    - {p} [{}]", ps.join(", ")));
                }
                if total_u > shown as u64 {
                    lines.push(format!("    ... ({} more)", total_u - shown as u64));
                }
            }
            if let Some(fpaths) = cp["failed_paths"].as_array().filter(|a| !a.is_empty()) {
                let total_f = cp["previous_failed"]
                    .as_u64()
                    .unwrap_or(fpaths.len() as u64);
                lines.push(format!("  previously failed ({total_f}):"));
                let shown = fpaths.len().min(10);
                for f in fpaths.iter().take(shown) {
                    let p = strip_control(f["path"].as_str().unwrap_or(""));
                    let r = strip_control(f["reason"].as_str().unwrap_or("error"));
                    lines.push(format!("    - {p} ({r})"));
                }
                if total_f > shown as u64 {
                    lines.push(format!("    ... ({} more)", total_f - shown as u64));
                }
            }
        }
    }
    if let Some(pr) = res["plugins_run"].as_object().filter(|m| !m.is_empty()) {
        let parts: Vec<String> = pr
            .iter()
            .map(|(k, v)| format!("{}={}", strip_control(k), v.as_u64().unwrap_or(0)))
            .collect();
        lines.push(format!("  plugins run: {}", parts.join(", ")));
    }
    if res["enumeration_complete"].as_bool() == Some(false) {
        lines.push(
            "  warning: enumeration incomplete (unobserved files were NOT pruned)".to_string(),
        );
    }
    if let Some(ws) = res["warnings"].as_array() {
        let list: Vec<String> = ws
            .iter()
            .filter_map(Value::as_str)
            .map(strip_control)
            .collect();
        if !list.is_empty() {
            lines.push(format!("  warnings: {}", list.join(", ")));
        }
    }
    if let Some(errs) = res["errors"].as_array().filter(|a| !a.is_empty()) {
        lines.push(format!("  errors ({}):", errs.len()));
        for e in errs.iter().take(5) {
            lines.push(format!("    - {}", strip_control(&e.to_string())));
        }
        if errs.len() > 5 {
            lines.push(format!("    ... ({} more error(s))", errs.len() - 5));
        }
    }
    lines.join("\n") + "\n"
}

pub fn format_status_human(res: &Value) -> String {
    let snap = strip_control(res["snapshot"].as_str().unwrap_or(""));
    let cov = strip_control(res["coverage"].as_str().unwrap_or("unknown"));
    let caps: Vec<String> = res["capabilities"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(strip_control)
                .collect()
        })
        .unwrap_or_default();
    let backlog = res["backlog"].as_u64().unwrap_or(0);
    let mut lines = vec![format!(
        "Catalog: {snap}  coverage={cov}  capabilities=[{}]  backlog={backlog}",
        caps.join(", ")
    )];
    if let Some(srcs) = res["sources"].as_array() {
        lines.push(format!("Sources ({}):", srcs.len()));
        for s in srcs {
            let alias = strip_control(s["alias"].as_str().unwrap_or("?"));
            let avail = if s["available"].as_bool() == Some(true) {
                "available"
            } else {
                "offline"
            };
            let c = &s["counts"];
            let idx = c["indexed"].as_u64().unwrap_or(0);
            let unch = c["unchanged"].as_u64().unwrap_or(0);
            let dup = c["duplicate"].as_u64().unwrap_or(0);
            let fail = c["failed"].as_u64().unwrap_or(0);
            let sup = c["supported"].as_u64().unwrap_or(0);
            let last = fmt_date_prefix(s["last_complete"].as_str())
                .map(|d| format!("  last={d}"))
                .unwrap_or_default();
            let mut reasons = Vec::new();
            if s["available"].as_bool() != Some(true) {
                reasons.push("offline");
            }
            if s["running"].as_bool() == Some(true) {
                reasons.push("indexing in progress");
            }
            if c["partial"].as_u64().unwrap_or(0) > 0 {
                reasons.push("subset/single-file scan");
            }
            if fail > 0 {
                reasons.push("has failures");
            }
            if c["filtered_out"].as_u64().unwrap_or(0) > 0 {
                reasons.push("filtered");
            }
            if c["deferred"].as_u64().unwrap_or(0) > 0 {
                reasons.push("deferred");
            }
            if c["walk_errors"].as_u64().unwrap_or(0) > 0 {
                reasons.push("walk errors");
            }
            if c["unsupported"].as_u64().unwrap_or(0) > 0 {
                reasons.push("unsupported files");
            }
            let partial_note = if !reasons.is_empty() {
                format!("  (partial: {})", reasons.join(", "))
            } else {
                String::new()
            };
            lines.push(format!(
                "  - [{alias} | {avail}] supported={sup} indexed={idx} unchanged={unch} dup={dup} failed={fail}{last}{partial_note}"
            ));
        }
    }
    if let Some(fps) = res["failed_plugins"].as_array().filter(|a| !a.is_empty()) {
        let total_fp = res["failed_plugins_total"]
            .as_u64()
            .unwrap_or(fps.len() as u64);
        lines.push(format!("Failed plugin records ({total_fp}):"));
        for f in fps.iter().take(20) {
            let pid = strip_control(f["plugin_id"].as_str().unwrap_or("?"));
            let pver = strip_control(f["plugin_version"].as_str().unwrap_or(""));
            let alias = f["alias"].as_str().map(strip_control).unwrap_or_default();
            let path = f["path"].as_str().map(strip_control).unwrap_or_default();
            let reason = strip_control(f["reason"].as_str().unwrap_or("error"));
            let loc = if !alias.is_empty() && !path.is_empty() {
                format!("[{alias}] {path}")
            } else {
                "<historical/offline asset>".to_string()
            };
            lines.push(format!("  - {loc} [{pid} {pver}] ({reason})"));
        }
        if total_fp > fps.len().min(20) as u64 {
            lines.push(format!(
                "  ... ({} more failed plugin record(s))",
                total_fp - fps.len().min(20) as u64
            ));
        }
    }
    if let Some(ffs) = res["failed_files"].as_array().filter(|a| !a.is_empty()) {
        let total_f = res["failed_files_total"]
            .as_u64()
            .unwrap_or(ffs.len() as u64);
        lines.push(format!("Failed files ({total_f}):"));
        for f in ffs.iter().take(20) {
            let alias = strip_control(f["alias"].as_str().unwrap_or("?"));
            let path = strip_control(f["path"].as_str().unwrap_or("?"));
            let reason = strip_control(f["reason"].as_str().unwrap_or("error"));
            lines.push(format!("  - [{alias}] {path} ({reason})"));
        }
        if total_f > ffs.len().min(20) as u64 {
            lines.push(format!(
                "  ... ({} more failed file(s))",
                total_f - ffs.len().min(20) as u64
            ));
        }
        lines.push("Next: run `sift logs --level error --human` for failure details.".to_string());
    }
    lines.join("\n") + "\n"
}

pub fn format_stats_human(res: &Value) -> String {
    let snap = strip_control(res["snapshot"].as_str().unwrap_or(""));
    let cov = strip_control(res["coverage"].as_str().unwrap_or("unknown"));
    let assets = res["assets"].as_u64().unwrap_or(0);
    let active_f = res["files"]["active"].as_u64().unwrap_or(0);
    let failed_f = res["files"]["failed"].as_u64().unwrap_or(0);
    let cur_obs = res["observations"]["current"].as_u64().unwrap_or(0);
    let hist_obs = res["observations"]["historical"].as_u64().unwrap_or(0);
    let dup_g = res["duplicate_groups"].as_u64().unwrap_or(0);
    let seg_tot = res["segments"]["total"].as_u64().unwrap_or(0);
    let seg_ocr = res["segments"]["with_ocr"].as_u64().unwrap_or(0);
    let seg_vec = res["segments"]["with_vector"].as_u64().unwrap_or(0);
    let mut lines = vec![
        format!("Catalog stats: {snap}  coverage={cov}"),
        format!("  assets:       {assets}  (files active={active_f}, failed={failed_f}, duplicate_groups={dup_g})"),
        format!("  observations: current={cur_obs}, historical={hist_obs}"),
        format!("  segments:     {seg_tot}  (with_ocr={seg_ocr}, with_vector={seg_vec})"),
    ];
    if let Some(bm) = res["by_media"].as_object().filter(|m| !m.is_empty()) {
        let parts: Vec<String> = bm
            .iter()
            .map(|(k, v)| format!("{}={}", strip_control(k), v.as_u64().unwrap_or(0)))
            .collect();
        lines.push(format!("  by media:     {}", parts.join(", ")));
    }
    if let Some(bk) = res["by_kind"].as_object().filter(|m| !m.is_empty()) {
        let parts: Vec<String> = bk
            .iter()
            .map(|(k, v)| format!("{}={}", strip_control(k), v.as_u64().unwrap_or(0)))
            .collect();
        lines.push(format!("  by kind:      {}", parts.join(", ")));
    }
    if let Some(bp) = res["by_plugin_version"]
        .as_object()
        .filter(|m| !m.is_empty())
    {
        let parts: Vec<String> = bp
            .iter()
            .map(|(k, v)| format!("{}={}", strip_control(k), v.as_u64().unwrap_or(0)))
            .collect();
        lines.push(format!("  by plugin:    {}", parts.join(", ")));
    }
    if failed_f > 0 {
        lines.push("Next: run `sift status --human` or `sift logs --level error --human` to inspect failures.".to_string());
    }
    lines.join("\n") + "\n"
}

pub fn format_logs_human(res: &Value) -> String {
    let sdb = strip_control(res["source_db"].as_str().unwrap_or("local_live"));
    let lock = if res["active_lock"].as_bool() == Some(true) {
        "locked"
    } else {
        "unlocked"
    };
    let Some(entries) = res["entries"].as_array() else {
        return format!("Logs ({sdb}, {lock}): 0 entries\n");
    };
    if entries.is_empty() {
        return format!("Logs ({sdb}, {lock}): 0 matching entries\n");
    }
    let mut lines = vec![format!("Logs ({sdb}, {lock}): {} entries", entries.len())];
    for e in entries {
        let at = strip_control(e["at"].as_str().unwrap_or(""));
        let lvl = strip_control(e["level"].as_str().unwrap_or("info"));
        let stage = strip_control(e["stage"].as_str().unwrap_or(""));
        let path = e["path"]
            .as_str()
            .map(|p| format!(" {}", strip_control(p)))
            .unwrap_or_default();
        let msg = strip_control(e["message"].as_str().unwrap_or(""));
        let reason = e["detail"]["reason"]
            .as_str()
            .map(|r| format!(" ({})", strip_control(r)))
            .unwrap_or_default();
        lines.push(format!("  {at} [{lvl}] {stage}{path} — {msg}{reason}"));
    }
    lines.join("\n") + "\n"
}

pub fn format_why_human(res: &Value) -> String {
    let hit = &res["hit"];
    let jump = strip_control(hit["jump"].as_str().unwrap_or("<unknown>"));
    let media = strip_control(hit["media"].as_str().unwrap_or("other"));
    let kinds = strip_control(
        &hit["kinds"]
            .as_array()
            .map(|ks| {
                ks.iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(", ")
            })
            .unwrap_or_default(),
    );
    let pver = strip_control(hit["plugin_version"].as_str().unwrap_or(""));
    let state = strip_control(hit["asset_state"].as_str().unwrap_or("available"));
    let mut lines = vec![format!(
        "Why: {jump}  [{media} | {kinds}]  ({pver})  [{state}]"
    )];
    lines.push(format!(
        "  hit_id:   {}",
        strip_control(hit["hit_id"].as_str().unwrap_or(""))
    ));
    lines.push(format!(
        "  asset_id: {}",
        strip_control(hit["asset_id"].as_str().unwrap_or(""))
    ));
    if let Some(why) = hit["match_reason"].as_str() {
        let label = strip_control(why).replacen("filter match", "indexed record", 1);
        lines.push(format!("  why:      {label}"));
    }
    if let Some(ev) = hit["evidence"].as_array() {
        lines.push("Evidence:".to_string());
        for e in ev {
            let field = strip_control(e["field"].as_str().unwrap_or("?"));
            let ver = strip_control(
                e["version"]
                    .as_str()
                    .or_else(|| e["plugin_id"].as_str())
                    .unwrap_or(""),
            );
            match field.as_str() {
                "text" => {
                    let snip = e["excerpt"].as_str().unwrap_or("");
                    let one_line: String =
                        strip_control(&snip.split_whitespace().collect::<Vec<_>>().join(" "))
                            .chars()
                            .take(180)
                            .collect();
                    lines.push(format!("  - text ({ver}): \"{one_line}\""));
                }
                "kind" => {
                    let val = strip_control(e["value"].as_str().unwrap_or(""));
                    let ex = strip_control(e["excerpt"].as_str().unwrap_or(""));
                    lines.push(format!("  - kind={val} ({ver}): {ex}"));
                }
                "total_candidate" => {
                    let dec = strip_control(e["value"]["decimal"].as_str().unwrap_or(""));
                    let cur = strip_control(e["value"]["currency"].as_str().unwrap_or(""));
                    let ex = strip_control(e["excerpt"].as_str().unwrap_or(""));
                    let amt = if cur.is_empty() {
                        dec
                    } else {
                        format!("{cur} {dec}")
                    };
                    lines.push(format!("  - total={amt} ({ver}): {ex}"));
                }
                "locator" => {}
                _ => {
                    let val = strip_control(&e["value"].to_string());
                    let clipped: String = val.chars().take(120).collect();
                    lines.push(format!("  - {field} ({ver}): {clipped}"));
                }
            }
        }
    }
    lines.extend(format_hit_locations(hit));
    lines.join("\n") + "\n"
}

pub fn format_asset_human(res: &Value) -> String {
    let mut lines = Vec::new();
    let aid = strip_control(res["asset_id"].as_str().unwrap_or(""));
    let media = strip_control(res["media"].as_str().unwrap_or("other"));
    let policy = strip_control(res["policy"].as_str().unwrap_or(""));
    lines.push(format!("Asset: {aid}  [{media}]  policy={policy}"));
    if let Some(cap) = res["captured_at"].as_str() {
        lines.push(format!("  captured: {}", strip_control(cap)));
    }
    for (bucket, label) in [
        ("current", "Current locations"),
        ("historical", "Historical locations (lost or moved)"),
    ] {
        if let Some(arr) = res["locations"][bucket]
            .as_array()
            .filter(|a| !a.is_empty())
        {
            let heading = if bucket == "historical"
                && arr.iter().any(|l| l["replaced"].as_bool() == Some(true))
            {
                "Historical locations (replaced, lost, or moved)"
            } else {
                label
            };
            lines.push(format!("{heading}:"));
            for loc in arr {
                let alias = strip_control(loc["alias"].as_str().unwrap_or(""));
                let path = strip_control(
                    loc["absolute_path"]
                        .as_str()
                        .or_else(|| loc["path"].as_str())
                        .unwrap_or(""),
                );
                let state = if bucket == "historical" {
                    if loc["replaced"].as_bool() == Some(true) {
                        "replaced"
                    } else {
                        "lost"
                    }
                } else if loc["available"].as_bool() == Some(true) {
                    "available"
                } else {
                    "offline"
                };
                let seen = fmt_date_prefix(loc["last_seen"].as_str())
                    .map(|d| format!("  (last seen {d})"))
                    .unwrap_or_default();
                lines.push(format!("  - [{alias} | {state}] {path}{seen}"));
            }
        }
    }
    if let Some(details) = res["attributes"]["details"].as_object() {
        lines.push("Plugins on this asset:".to_string());
        for (attr, info) in details {
            let attr_s = strip_control(attr);
            let st = strip_control(info["status"].as_str().unwrap_or(""));
            let pv = strip_control(info["plugin_version"].as_str().unwrap_or(""));
            let err_note = if st == "failed" {
                info["detail"]
                    .as_str()
                    .filter(|d| !d.is_empty())
                    .map(|d| {
                        let clipped: String = strip_control(d).chars().take(120).collect();
                        format!("  ({clipped})")
                    })
                    .unwrap_or_default()
            } else {
                String::new()
            };
            lines.push(format!("  - {attr_s:<16} {st:<15} {pv}{err_note}"));
        }
    }
    if let Some(segs) = res["segments"].as_array().filter(|a| !a.is_empty()) {
        lines.push(format!("Segments ({}):", segs.len()));
        for s in segs.iter().take(12) {
            let ll = format_locator_label(&s["locator"]);
            let method = strip_control(s["method"].as_str().unwrap_or(""));
            let ks = strip_control(
                &s["kinds"]
                    .as_array()
                    .map(|a| {
                        a.iter()
                            .filter_map(Value::as_str)
                            .collect::<Vec<_>>()
                            .join(",")
                    })
                    .unwrap_or_default(),
            );
            lines.push(format!("  - {ll:<12} {method:<14} [{ks}]"));
        }
        if segs.len() > 12 {
            lines.push(format!("  ... ({} more segments)", segs.len() - 12));
        }
    }
    lines.join("\n") + "\n"
}

fn count_lost_only_matches(
    c: &Connection,
    q: &Search,
    vec: &[f32],
    group_by_file: bool,
) -> Result<usize> {
    let has_obs = has_table(c, "observations");
    let lost_exists: i64 = if has_obs {
        c.query_row(
            "SELECT EXISTS(
                SELECT 1 FROM observations o
                WHERE o.status='historical'
                  AND (?1 IS NULL OR o.alias=?1)
                  AND NOT EXISTS(
                      SELECT 1 FROM observations cur
                      WHERE cur.hash=o.hash AND cur.status='current' AND (?1 IS NULL OR cur.alias=?1)
                  )
            )",
            [&q.source],
            |r| r.get(0),
        )?
    } else {
        c.query_row(
            "SELECT EXISTS(
                SELECT 1 FROM files f
                WHERE f.present=0 AND f.error IS NULL AND f.hash IS NOT NULL
                  AND (?1 IS NULL OR f.alias=?1)
                  AND NOT EXISTS(
                      SELECT 1 FROM files cur
                      WHERE cur.hash=f.hash AND cur.present=1 AND cur.error IS NULL AND (?1 IS NULL OR cur.alias=?1)
                  )
            )",
            [&q.source],
            |r| r.get(0),
        )?
    };
    if lost_exists == 0 {
        return Ok(0);
    }
    let phrase = q.text.as_deref().map(|raw| build_fts_query(raw).0);
    let restriction = if phrase.is_some() {
        "words MATCH ?1"
    } else {
        "?1 IS NULL"
    };
    let has_plugin_cols = c.prepare("SELECT plugin_id FROM segments LIMIT 0").is_ok();
    let plugin_filter = if has_plugin_cols {
        "(?7 IS NULL OR s.plugin_id=?7)"
    } else {
        "?7 IS NULL"
    };
    let lost_filter = if has_obs {
        "EXISTS(SELECT 1 FROM observations o WHERE o.hash=a.hash AND o.status='historical' AND (?8 IS NULL OR o.alias=?8))
         AND NOT EXISTS(SELECT 1 FROM observations cur WHERE cur.hash=a.hash AND cur.status='current' AND (?8 IS NULL OR cur.alias=?8))"
    } else {
        "EXISTS(SELECT 1 FROM files f WHERE f.hash=a.hash AND f.present=0 AND f.error IS NULL AND (?8 IS NULL OR f.alias=?8))
         AND NOT EXISTS(SELECT 1 FROM files cur WHERE cur.hash=a.hash AND cur.present=1 AND cur.error IS NULL AND (?8 IS NULL OR cur.alias=?8))"
    };
    let sql = format!(
        "SELECT a.hash, a.lat, a.lon, s.vector
         FROM words JOIN segments s ON s.id=words.rowid JOIN assets a ON a.hash=s.hash
         WHERE {restriction}
           AND (?2 IS NULL OR a.media=?2)
           AND (?3 IS NULL OR substr(a.captured,1,4)=?3)
           AND (?4 IS NULL OR substr(a.captured,1,10)>=?4)
           AND (?5 IS NULL OR substr(a.captured,1,10)<?5)
           AND (?6 IS NULL OR EXISTS(SELECT 1 FROM json_each(s.kinds) WHERE value=?6))
           AND {plugin_filter}
           AND {lost_filter}"
    );
    let mut st = c.prepare(&sql)?;
    let mut rows = st.query(params![
        phrase,
        q.media,
        q.year.map(|y| format!("{y:04}")),
        q.from,
        q.until,
        q.kind,
        q.plugin,
        q.source
    ])?;
    let mut count = 0usize;
    let mut seen_hashes = std::collections::HashSet::<String>::new();
    while let Some(r) = rows.next()? {
        if let Some(n) = &q.near {
            match (r.get::<_, Option<f64>>(1)?, r.get::<_, Option<f64>>(2)?) {
                (Some(lat), Some(lon)) if km(lat, lon, n.lat, n.lon) <= n.km => {}
                _ => continue,
            }
        }
        if !vec.is_empty() {
            let Some(bytes) = r.get::<_, Option<Vec<u8>>>(3)? else {
                continue;
            };
            if bytes.len() != 4 * vec.len() {
                continue;
            }
        }
        if group_by_file {
            if seen_hashes.insert(r.get::<_, String>(0)?) {
                count += 1;
            }
        } else {
            count += 1;
        }
    }
    Ok(count)
}

fn select(
    c: &Connection,
    q: &Search,
    vec: &[f32],
    id: Option<&str>,
    nearby: Option<(&Value, u32)>,
    include_historical: bool,
) -> Result<Vec<Value>> {
    let avail = sources(c)?;
    let has_obs = has_table(c, "observations");
    let mut refs = std::collections::HashMap::<String, Vec<Value>>::new();
    let mut hist_refs = std::collections::HashMap::<String, Vec<Value>>::new();
    if !include_historical && has_obs {
        let hsql = if has_table(c, "files") {
            "SELECT o.hash, o.alias, o.path, o.last_seen,
                    CASE WHEN EXISTS(
                        SELECT 1 FROM files f2
                        WHERE f2.alias=o.alias AND f2.path=o.path AND f2.present=1
                          AND f2.hash IS NOT NULL AND f2.hash!=o.hash
                    ) THEN 1 ELSE 0 END AS replaced
             FROM observations o
             WHERE o.status='historical' AND (?1 IS NULL OR o.alias=?1)
             ORDER BY o.last_seen DESC, o.alias, o.path"
        } else {
            "SELECT o.hash, o.alias, o.path, o.last_seen, 0 AS replaced
             FROM observations o
             WHERE o.status='historical' AND (?1 IS NULL OR o.alias=?1)
             ORDER BY o.last_seen DESC, o.alias, o.path"
        };
        let mut hstmt = c.prepare(hsql)?;
        let mut hrr = hstmt.query([&q.source])?;
        while let Some(r) = hrr.next()? {
            let replaced: i64 = r.get(4)?;
            let mut entry = json!({
                "alias": r.get::<_, String>(1)?,
                "path": r.get::<_, String>(2)?,
                "last_seen": r.get::<_, String>(3)?,
                "observation_status": "historical"
            });
            if replaced == 1 {
                entry["replaced"] = json!(true);
            }
            hist_refs.entry(r.get(0)?).or_default().push(entry);
        }
    }
    if include_historical && has_obs {
        let sql = if has_table(c, "files") {
            "SELECT o.hash, o.alias, o.path, o.status, o.last_seen,
                    CASE WHEN o.status='historical' AND EXISTS(
                        SELECT 1 FROM files f2
                        WHERE f2.alias=o.alias AND f2.path=o.path AND f2.present=1
                          AND f2.hash IS NOT NULL AND f2.hash!=o.hash
                    ) THEN 1 ELSE 0 END AS replaced
             FROM observations o
             WHERE (?1 IS NULL OR o.alias=?1) ORDER BY o.status ASC, o.alias, o.path"
        } else {
            "SELECT o.hash, o.alias, o.path, o.status, o.last_seen, 0 AS replaced
             FROM observations o
             WHERE (?1 IS NULL OR o.alias=?1) ORDER BY o.status ASC, o.alias, o.path"
        };
        let mut stmt = c.prepare(sql)?;
        let mut rr = stmt.query([&q.source])?;
        while let Some(r) = rr.next()? {
            let alias = r.get::<_, String>(1)?;
            let status = r.get::<_, String>(3)?;
            let replaced: i64 = r.get(5)?;
            let ok = avail.iter().any(|(a, ok)| a == &alias && *ok) && status == "current";
            let mut entry = json!({
                "alias": alias,
                "path": r.get::<_, String>(2)?,
                "available": ok,
                "observation_status": status,
                "last_seen": r.get::<_, String>(4)?
            });
            if replaced == 1 {
                entry["replaced"] = json!(true);
            }
            refs.entry(r.get(0)?).or_default().push(entry);
        }
    } else if include_historical {
        let mut stmt = c.prepare(
            "SELECT f.hash, f.alias, f.path, f.present FROM files f
             WHERE f.error IS NULL AND f.hash IS NOT NULL AND (?1 IS NULL OR f.alias=?1)
             ORDER BY f.present DESC, f.alias, f.path",
        )?;
        let mut rr = stmt.query([&q.source])?;
        while let Some(r) = rr.next()? {
            let alias = r.get::<_, String>(1)?;
            let present: i64 = r.get(3)?;
            let status = if present == 1 {
                "current"
            } else {
                "historical"
            };
            let ok = avail.iter().any(|(a, ok)| a == &alias && *ok) && present == 1;
            refs.entry(r.get(0)?).or_default().push(json!({
                "alias": alias,
                "path": r.get::<_, String>(2)?,
                "available": ok,
                "observation_status": status
            }));
        }
    } else if has_obs {
        let mut stmt = c.prepare(
            "SELECT f.hash, f.alias, f.path, o.last_seen FROM files f
             LEFT JOIN observations o ON o.hash=f.hash AND o.alias=f.alias AND o.path=f.path
             WHERE f.present=1 AND f.error IS NULL AND (?1 IS NULL OR f.alias=?1)
             ORDER BY f.alias, f.path",
        )?;
        let mut rr = stmt.query([&q.source])?;
        while let Some(r) = rr.next()? {
            let alias = r.get::<_, String>(1)?;
            let ok = avail.iter().any(|(a, ok)| a == &alias && *ok);
            let mut src_obj = json!({
                "alias": alias,
                "path": r.get::<_, String>(2)?,
                "available": ok
            });
            if let Some(ls) = r.get::<_, Option<String>>(3)? {
                src_obj["last_seen"] = json!(ls);
            }
            refs.entry(r.get(0)?).or_default().push(src_obj);
        }
    } else {
        let mut stmt = c.prepare(
            "SELECT f.hash,f.alias,f.path FROM files f WHERE f.present=1 AND f.error IS NULL AND (?1 IS NULL OR f.alias=?1) ORDER BY f.alias,f.path",
        )?;
        let mut rr = stmt.query([&q.source])?;
        while let Some(r) = rr.next()? {
            let alias = r.get::<_, String>(1)?;
            let ok = avail.iter().any(|(a, ok)| a == &alias && *ok);
            refs.entry(r.get(0)?).or_default().push(json!({
                "alias": alias,
                "path": r.get::<_, String>(2)?,
                "available": ok
            }));
        }
    }
    let (phrase, phrase_boost) = match q.text.as_deref() {
        Some(raw) => {
            let (expr, boost) = build_fts_query(raw);
            (Some(expr), boost)
        }
        None => (None, None),
    };
    let query_decimals = q
        .text
        .as_deref()
        .map(extract_decimal_tokens)
        .unwrap_or_default();
    let (fields, restriction) = if phrase.is_some() {
        (
            "snippet(words,0,'','','…',24),bm25(words),snippet(words,0,'[',']','…',20)",
            "words MATCH ?1",
        )
    } else {
        (
            "substr(words.body,1,220),0,substr(words.body,1,200)",
            "?1 IS NULL",
        )
    };
    let has_plugin_cols = c
        .prepare("SELECT plugin_id, plugin_version, vector_plugin_version FROM segments LIMIT 0")
        .is_ok();
    let (plugin_cols, plugin_filter) = if has_plugin_cols {
        (
            "s.plugin_id,s.plugin_version,s.vector_plugin_version",
            "(?8 IS NULL OR s.plugin_id=?8)",
        )
    } else {
        (
            "CASE s.method WHEN 'ocr' THEN 'ocr' WHEN 'native_text' THEN 'native_text' ELSE 'metadata' END,CASE s.method WHEN 'ocr' THEN 'ocr/1.0.0' WHEN 'native_text' THEN 'native_text/3.0.0' ELSE 'metadata/1.0.0' END,NULL",
            "?8 IS NULL",
        )
    };
    let sql = format!(
        "SELECT a.hash,a.media,a.captured,a.lat,a.lon,s.hit,s.locator,s.kinds,s.method,s.evidence,s.vector,{fields},{plugin_cols},CASE WHEN ?9 IS NOT NULL AND instr(lower(words.body), ?9) > 0 THEN 1 ELSE 0 END
      FROM words JOIN segments s ON s.id=words.rowid JOIN assets a ON a.hash=s.hash WHERE {restriction}
      AND (?2 IS NULL OR a.media=?2) AND (?3 IS NULL OR substr(a.captured,1,4)=?3)
      AND (?4 IS NULL OR substr(a.captured,1,10)>=?4)
      AND (?5 IS NULL OR substr(a.captured,1,10)<?5)
      AND (?6 IS NULL OR s.hit=?6)
      AND (?7 IS NULL OR EXISTS(SELECT 1 FROM json_each(s.kinds) WHERE value=?7))
      AND {plugin_filter}"
    );
    let mut st = c.prepare(&sql)?;
    let mut rows = st.query(params![
        phrase,
        q.media,
        q.year.map(|y| format!("{y:04}")),
        q.from,
        q.until,
        id,
        q.kind,
        q.plugin,
        phrase_boost
    ])?;
    let mut items = Vec::new();
    while let Some(r) = rows.next()? {
        let hash: String = r.get(0)?;
        let Some(paths) = refs.get(&hash) else {
            continue;
        };
        let captured: Option<String> = r.get(2)?;
        let hit: String = r.get(5)?;
        let loc: Value = serde_json::from_str(&r.get::<_, String>(6)?)?;
        let kinds: Value = serde_json::from_str(&r.get::<_, String>(7)?)?;
        let mut ev: Vec<Value> = serde_json::from_str(&r.get::<_, String>(9)?)?;
        let method_s: String = r.get(8)?;
        let raw_pid: String = r.get(14)?;
        let raw_pver: String = r.get(15)?;
        let vec_pver: Option<String> = r.get(16)?;
        let exact_phrase_hit: i64 = r.get(17)?;
        let matched_snip: String = r.get(13)?;
        let seg_plugin_id = if raw_pid.is_empty() {
            match method_s.as_str() {
                "ocr" => "ocr".to_string(),
                "native_text" => "native_text".to_string(),
                _ => "metadata".to_string(),
            }
        } else {
            raw_pid
        };
        let seg_plugin_ver = if raw_pver.is_empty() {
            match seg_plugin_id.as_str() {
                "ocr" => "ocr/1.0.0".to_string(),
                "native_text" => "native_text/3.0.0".to_string(),
                _ => plugin::PLUGIN_METADATA_VER.to_string(),
            }
        } else {
            raw_pver
        };
        // Decoupled query-time scoring: base BM25 + exact-phrase boost + receipt/invoice total match boost.
        let mut score = -r.get::<_, f64>(12)? + if exact_phrase_hit == 1 { 2.0 } else { 0.0 };
        let mut score_type: Option<&'static str> = if phrase.is_some() {
            Some("text_rank")
        } else {
            None
        };
        let mut total_matched_label: Option<String> = None;
        if !query_decimals.is_empty() {
            for e in &ev {
                if e.get("field").and_then(Value::as_str) == Some("total_candidate") {
                    if let Some(dec) = e["value"].get("decimal").and_then(Value::as_str) {
                        if query_decimals.iter().any(|qd| qd == dec) {
                            score += 3.0;
                            let cur = e["value"]
                                .get("currency")
                                .and_then(Value::as_str)
                                .unwrap_or("");
                            total_matched_label = Some(if cur.is_empty() {
                                format!("total {dec}")
                            } else {
                                format!("total {cur} {dec}")
                            });
                            break;
                        }
                    }
                }
            }
        }
        if let Some((anchor, window)) = nearby {
            if let Some(t) = anchor["locator"]["at_ms"].as_i64() {
                if anchor["asset_id"] != hash {
                    continue;
                }
                let Some(ms) = loc["at_ms"].as_i64() else {
                    continue;
                };
                if (ms - t).abs() > i64::from(window) * 1000 {
                    continue;
                }
                score = ms as f64;
                score_type = Some("nearby");
            } else {
                let Some(time) = &captured else { continue };
                let diff: i64 = c.query_row(
                    "SELECT unixepoch(?1)-unixepoch(?2)",
                    params![time, anchor["captured_at"].as_str()],
                    |r| r.get(0),
                )?;
                if diff.abs() > i64::from(window) {
                    continue;
                }
                score = diff as f64;
                score_type = Some("nearby");
            }
        }
        if let (Some(lat), Some(lon)) = (r.get::<_, Option<f64>>(3)?, r.get::<_, Option<f64>>(4)?) {
            let mut geo =
                json!({"method":"metadata","field":"gps","value":[lat,lon],"version":"exif-1"});
            if let Some(n) = &q.near {
                let distance = km(lat, lon, n.lat, n.lon);
                if distance > n.km {
                    continue;
                }
                geo["score"] = json!(distance);
                geo["score_type"] = json!("distance_km");
                if score_type.is_none() {
                    score = -distance;
                    score_type = Some("distance_km");
                }
            }
            ev.push(geo)
        } else if q.near.is_some() {
            continue;
        }
        let mut visual_score: Option<f64> = None;
        if !vec.is_empty() {
            let Some(bytes) = r.get::<_, Option<Vec<u8>>>(10)? else {
                continue;
            };
            ensure!(bytes.len() == 4 * vec.len(), "incompatible vectors");
            let vs: f64 = bytes
                .as_chunks::<4>()
                .0
                .iter()
                .zip(vec)
                .map(|(v, x)| f64::from(f32::from_le_bytes(*v) * x))
                .sum();
            score = vs;
            score_type = Some("cosine");
            visual_score = Some(vs);
            let v_ver = vec_pver
                .as_deref()
                .unwrap_or(plugin::PLUGIN_VISUAL_EMBED_VER);
            ev.push(json!({"field":"visual","method":"visual","plugin_id":"visual_embed","version":v_ver,"score":vs,"score_type":"cosine"}));
        }
        let snippet: String = r.get(11)?;
        if !snippet.is_empty() {
            ev.push(json!({"field":"text","method":method_s,"plugin_id":seg_plugin_id,"version":seg_plugin_ver,"excerpt":snippet.chars().take(750).collect::<String>()}));
        }
        ev.push(json!({"method":"metadata","field":"locator","version":"1","value":loc}));
        let primary_path = paths
            .iter()
            .find(|p| p["available"].as_bool() == Some(true))
            .or_else(|| paths.first())
            .and_then(|p| p["path"].as_str())
            .unwrap_or("");
        let jump = build_jump_target(primary_path, &loc);
        let mut reason_parts: Vec<String> = Vec::new();
        if let Some(vs) = visual_score {
            reason_parts.push(format!("visual match ({:.3})", vs));
        } else if phrase.is_some() {
            let mut tags = Vec::new();
            if exact_phrase_hit == 1 {
                tags.push("exact phrase".to_string());
            } else if q
                .text
                .as_deref()
                .is_some_and(|t| t.trim().starts_with('"') && t.trim().ends_with('"'))
            {
                tags.push("quoted phrase".to_string());
            } else {
                tags.push("all words".to_string());
            }
            if let Some(tm) = &total_matched_label {
                tags.push(tm.clone());
            }
            reason_parts.push(format!("text match ({})", tags.join(", ")));
        } else if q.plugin.is_some() {
            reason_parts.push("plugin match".to_string());
        } else if score_type == Some("nearby") {
            reason_parts.push("nearby capture".to_string());
        } else if q.near.is_some() {
            reason_parts.push("GPS proximity".to_string());
        } else {
            reason_parts.push("filter match".to_string());
        }
        if let Some(page) = loc.get("page").and_then(Value::as_i64) {
            reason_parts.push(format!("page {page}"));
        } else if let Some(ms) = loc.get("at_ms").and_then(Value::as_f64) {
            let total_s = (ms / 1000.0).round() as u64;
            reason_parts.push(format!("{}:{:02}", total_s / 60, total_s % 60));
        }
        reason_parts.push(seg_plugin_ver.clone());
        let match_reason = reason_parts.join(" · ");
        let current_count = paths
            .iter()
            .filter(|p| p["observation_status"].as_str().unwrap_or("current") == "current")
            .count();
        let asset_state = if paths.iter().any(|p| {
            p["observation_status"].as_str().unwrap_or("current") == "current"
                && p["available"].as_bool() == Some(true)
        }) {
            "available"
        } else if current_count > 0 {
            "offline"
        } else {
            "lost"
        };
        let mut data = json!({"hit_id":hit,"asset_id":hash,"segment_id":hit,"media":r.get::<_,String>(1)?,"sources":paths,
             "asset_state":asset_state,"locations_count":current_count,
             "captured_at":captured,"kinds":kinds,"locator":loc,"jump":jump,"match_reason":match_reason,
             "matched_excerpt":matched_snip.chars().take(360).collect::<String>(),"score":score_type.map(|_| round3(score)),"score_type":score_type,
             "plugin_id":seg_plugin_id,"plugin_version":seg_plugin_ver,"evidence":ev});
        if !include_historical {
            if let Some(hl) = hist_refs.get(&hash).filter(|v| !v.is_empty()) {
                data["historical_locations"] = Value::Array(hl.clone());
            }
        }
        if let Some(vp) = vec_pver {
            data["vector_plugin_version"] = Value::String(vp);
        }
        items.push((score, captured, hit, data))
    }
    items.sort_by(|a, b| {
        b.0.total_cmp(&a.0)
            .then_with(|| b.1.cmp(&a.1))
            .then_with(|| a.2.cmp(&b.2))
    });
    Ok(items.into_iter().map(|t| t.3).collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn geodesic_wraps() {
        assert!((km(0., 179.9, 0., -179.9) - 22.239).abs() < 0.01);
        assert_eq!(km(0., 0., 0., 0.), 0.);
    }
    #[test]
    fn bounds_and_exclusions() {
        for bad in [
            json!({"limit":101}),
            json!({"until":"2025-02-29"}),
            json!({"media":"receipt"}),
            json!({"near":{"lat":35,"lon":-80,"km":0}}),
            json!({"source":"../outside"}),
            json!({"text":"  "}),
        ] {
            assert!(validate(&serde_json::from_value(bad).unwrap()).is_err());
        }
        assert!(serde_json::from_value::<Search>(json!({"path":"/"})).is_err());
    }
    #[test]
    fn accepts_local_calendar() {
        assert!(validate(
            &serde_json::from_value(json!({"from":"2024-02-29","until":"2024-03-01","year":2024}))
                .unwrap()
        )
        .is_ok());
    }
    #[test]
    fn multiword_fts_and_quoted_phrase() {
        assert_eq!(
            build_fts_query("meridian december 19"),
            (
                "(\"meridian\" OR \"meridians\") AND (((\"dec\" OR \"december\") AND (\"19\" OR \"nineteen\")) OR (\"12\" + \"19\"))"
                    .to_string(),
                Some("meridian december 19".to_string())
            )
        );
        assert_eq!(
            build_fts_query("october 8"),
            (
                "(((\"oct\" OR \"october\") AND (\"8\" OR \"08\" OR \"eight\")) OR (\"10\" + \"08\") OR (\"10\" + \"8\"))".to_string(),
                Some("october 8".to_string())
            )
        );
        assert_eq!(
            build_fts_query("\"oct 8\""),
            ("\"oct 8\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("05/03/2025"),
            (
                "((\"05\" + \"03\" + \"2025\") OR (\"5\" + \"3\" + \"2025\") OR (\"05\" + \"3\" + \"2025\") OR (\"5\" + \"03\" + \"2025\") OR (\"2025\" + \"05\" + \"03\") OR (\"2025\" + \"5\" + \"3\") OR (\"2025\" + \"05\" + \"3\") OR (\"2025\" + \"5\" + \"03\") OR (\"may\" AND (\"3\" OR \"03\" OR \"three\") AND \"2025\"))".to_string(),
                None
            )
        );
        for d in [
            "5/3/2025",
            "05-03-2025",
            "2025-05-03",
            "2025-5-3",
            "2025/05/03",
            "05/03/2025,",
        ] {
            let (expr, boost) = build_fts_query(d);
            assert!(
                expr.contains("(\"2025\" + \"5\" + \"3\")")
                    && expr.contains("(\"may\" AND (\"3\" OR \"03\" OR \"three\") AND \"2025\")"),
                "{d}: {expr}"
            );
            assert_eq!(boost, None, "{d}");
        }
        assert!(build_fts_query("02/29/2024")
            .0
            .contains("(\"feb\" OR \"february\")"));
        assert_eq!(
            build_fts_query("02/29/2025"),
            ("\"02/29/2025\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("13/01/2025"),
            ("\"13/01/2025\"".to_string(), None)
        );
        assert_eq!(build_fts_query("3/4"), ("\"3/4\"".to_string(), None));
        let (md_expr, md_boost) = build_fts_query("05/03/2025 foo");
        assert!(
            md_expr.contains("(\"2025\" + \"5\" + \"3\")") && md_expr.ends_with(" AND \"foo\"")
        );
        assert_eq!(md_boost, Some("05/03/2025 foo".to_string()));
        assert_eq!(
            build_fts_query("\"05/03/2025\""),
            ("\"05/03/2025\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("02/31/2025"),
            ("\"02/31/2025\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("policies."),
            ("(\"policies\" OR \"policy\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("policy"),
            ("(\"policy\" OR \"policies\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("policies"),
            ("(\"policies\" OR \"policy\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("switches"),
            ("(\"switches\" OR \"switch\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("lowes"),
            ("(\"lowes\" OR \"lowe\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("tax"),
            ("(\"tax\" OR \"taxes\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("taxes"),
            ("(\"taxes\" OR \"tax\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("address"),
            ("(\"address\" OR \"addresses\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("addresses"),
            ("(\"addresses\" OR \"address\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("movies"),
            ("(\"movies\" OR \"movie\")".to_string(), None)
        );
        assert_eq!(build_fts_query("these"), ("\"these\"".to_string(), None));
        assert_eq!(build_fts_query("less"), ("\"less\"".to_string(), None));
        assert_eq!(build_fts_query("across"), ("\"across\"".to_string(), None));
        assert_eq!(build_fts_query("unless"), ("\"unless\"".to_string(), None));
        assert_eq!(build_fts_query("café"), ("\"café\"".to_string(), None));
        assert_eq!(build_fts_query("..."), ("\"...\"".to_string(), None));
        assert_eq!(build_fts_query("status"), ("\"status\"".to_string(), None));
        assert_eq!(
            build_fts_query("circuit fourteen"),
            (
                "(\"circuit\" OR \"circuits\") AND (\"fourteen\" OR \"14\")".to_string(),
                Some("circuit fourteen".to_string())
            )
        );
        assert_eq!(
            build_fts_query("30 days notice"),
            (
                "(\"30\" OR \"thirty\") AND (\"days\" OR \"day\") AND (\"notice\" OR \"notices\")"
                    .to_string(),
                Some("30 days notice".to_string())
            )
        );
        assert_eq!(
            build_fts_query("twenty four inches"),
            (
                "((\"twenty\" + \"four\") OR \"24\") AND (\"inches\" OR \"inch\")".to_string(),
                Some("twenty four inches".to_string())
            )
        );
        assert_eq!(
            build_fts_query("twenty-four inches"),
            (
                "((\"twenty\" + \"four\") OR \"24\") AND (\"inches\" OR \"inch\")".to_string(),
                Some("twenty-four inches".to_string())
            )
        );
        assert_eq!(
            build_fts_query("third joist"),
            (
                "(\"3rd\" OR \"third\") AND (\"joist\" OR \"joists\")".to_string(),
                Some("third joist".to_string())
            )
        );
        assert_eq!(
            build_fts_query("1840.00"),
            ("(\"1840.00\" OR \"1,840.00\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("2450"),
            ("(\"2450\" OR \"2,450\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("12500"),
            ("(\"12500\" OR \"12,500\")".to_string(), None)
        );
        assert_eq!(build_fts_query("2025"), ("\"2025\"".to_string(), None));
        assert_eq!(build_fts_query("1899"), ("\"1899\"".to_string(), None));
        assert_eq!(build_fts_query("1099"), ("\"1099\"".to_string(), None));
        assert_eq!(build_fts_query("\"2450\""), ("\"2450\"".to_string(), None));
        let st_h = format_status_human(&json!({
            "snapshot": "rev_1",
            "coverage": "partial",
            "capabilities": ["metadata", "ocr"],
            "backlog": 0,
            "sources": [{"alias":"s","available":true,"counts":{"supported":2,"indexed":1,"unchanged":0,"duplicate":0,"failed":1},"last_complete":"2026-12-23T00:00:00Z"}],
            "failed_files": [{"alias":"s","path":"bad\x1b.pdf","reason":"PdfiumError"}]
        }));
        assert!(
            st_h.contains("bad.pdf (PdfiumError)") && st_h.contains("logs --level error --human")
        );
        let dr_h = format_index_human(&json!({
            "dry_run": true,
            "selected_count": 3,
            "elapsed_ms": 5,
            "counts": {},
            "catalog_preview": {
                "would_index": 0, "would_upgrade": 2, "unchanged": 1, "previous_failed": 0,
                "upgrade_by_plugin": {"doc_marker": 2},
                "upgrade_paths": [{"path":"a.pdf","plugins":["doc_marker"]}],
                "failed_paths": []
            }
        }));
        assert!(
            dr_h.contains("2 would upgrade · 1 unchanged")
                && dr_h.contains("doc_marker=2")
                && dr_h.contains("a.pdf [doc_marker]")
        );
        let dr_edit = format_index_human(&json!({
            "dry_run": true,
            "selected_count": 4,
            "elapsed_ms": 3,
            "counts": {},
            "catalog_preview": {
                "would_index": 2, "would_add": 1, "would_edit": 1,
                "would_upgrade": 1, "unchanged": 1, "previous_failed": 0,
                "new_paths": [{"path":"new.jpg"}],
                "edited_paths": [{"path":"notes/a.md"}],
                "upgrade_by_plugin": {"doc_tagger": 1},
                "upgrade_paths": [{"path":"tax.pdf","plugins":["doc_tagger"]}],
                "failed_paths": []
            }
        }));
        assert!(
            dr_edit.contains("1 new · 1 edited · 1 would upgrade · 1 unchanged")
                && dr_edit.contains("new (1):\n    - new.jpg")
                && dr_edit.contains("edited (1):\n    - notes/a.md"),
            "{dr_edit}"
        );
        let idx_rem = format_index_human(&json!({
            "elapsed_ms": 12,
            "plugin_upgrades": 0,
            "counts": {"indexed": 0, "unchanged": 2, "duplicate": 0, "failed": 0, "removed": 1}
        }));
        assert!(idx_rem.contains("· 1 removed (12 ms)"), "{idx_rem}");
        let rep_h = format_hits_human(&json!({
            "hits": [{
                "jump": "notes/a.md#L1-2", "media": "document", "kinds": ["unknown"],
                "plugin_version": "native_text/3.1.0", "asset_state": "lost",
                "sources": [{"alias":"p","path":"notes/a.md","observation_status":"historical","available":false,"last_seen":"2026-12-23T00:00:00Z","replaced":true}],
                "match_reason": "text match (exact phrase)", "matched_excerpt": "old text"
            }]
        }));
        assert!(
            rep_h.contains("[replaced · last seen 2026-12-23]")
                && rep_h.contains("[p (replaced, last seen 2026-12-23)] notes/a.md"),
            "{rep_h}"
        );
        // Mixed multi-location lost asset (1 replaced + 1 truly lost) + formerly replaced cue.
        let mix_h = format_hits_human(&json!({
            "hits": [{
                "jump": "notes/a.md#L1-2", "media": "document", "kinds": ["unknown"],
                "plugin_version": "native_text/3.1.0", "asset_state": "lost",
                "sources": [
                    {"alias":"p","path":"notes/a.md","observation_status":"historical","available":false,"last_seen":"2026-12-23T00:00:00Z","replaced":true},
                    {"alias":"u","path":"bak/a.md","observation_status":"historical","available":false,"last_seen":"2026-12-22T00:00:00Z"}
                ],
                "historical_locations": [
                    {"alias":"p","path":"notes/old.md","last_seen":"2026-12-21T00:00:00Z","replaced":true}
                ],
                "match_reason": "text match (all words)", "matched_excerpt": "old text"
            }]
        }));
        assert!(
            mix_h.contains("[lost · last seen 2026-12-23]")
                && mix_h.contains("[p (replaced, last seen 2026-12-23)] notes/a.md")
                && mix_h.contains("[u (lost, last seen 2026-12-22)] bak/a.md")
                && mix_h.contains("formerly: [p, replaced, last seen 2026-12-21] notes/old.md"),
            "{mix_h}"
        );
        let mix_ins = format_inspect_human(&json!({
            "hit": {"jump":"notes/a.md","media":"document","kinds":["unknown"],"plugin_version":"native_text/3.1.0","hit_id":"h","asset_id":"a"},
            "locations": {
                "current": [],
                "historical": [
                    {"alias":"p","absolute_path":"/p/a.md","last_seen":"2026-12-23T00:00:00Z","replaced":true},
                    {"alias":"u","absolute_path":"/u/a.md","last_seen":"2026-12-22T00:00:00Z"}
                ]
            }
        }));
        assert!(
            mix_ins.contains("replaced, lost, or moved")
                && mix_ins.contains("[p | replaced]")
                && mix_ins.contains("[u | lost]"),
            "{mix_ins}"
        );
        let mix_as = format_asset_human(&json!({
            "asset_id":"a","media":"document","policy":"extract-3:false:false:5000",
            "locations": {
                "current": [],
                "historical": [
                    {"alias":"p","absolute_path":"/p/a.md","last_seen":"2026-12-23T00:00:00Z","replaced":true},
                    {"alias":"u","absolute_path":"/u/a.md","last_seen":"2026-12-22T00:00:00Z"}
                ]
            }
        }));
        assert!(
            mix_as.contains("replaced, lost, or moved")
                && mix_as.contains("[p | replaced]")
                && mix_as.contains("[u | lost]"),
            "{mix_as}"
        );
        // >10-item truncation + strip_control on new_paths / edited_paths
        let twelve_new: Vec<Value> = (0..12)
            .map(|i| json!({"path": format!("new\x1b_{i}.txt")}))
            .collect();
        let twelve_edit: Vec<Value> = (0..12)
            .map(|i| json!({"path": format!("edit\n_{i}.md")}))
            .collect();
        let dr_trunc = format_index_human(&json!({
            "dry_run": true, "selected_count": 24, "elapsed_ms": 2, "counts": {},
            "catalog_preview": {
                "would_index": 24, "would_add": 12, "would_edit": 12,
                "would_upgrade": 0, "unchanged": 0, "previous_failed": 0,
                "new_paths": twelve_new, "edited_paths": twelve_edit,
                "upgrade_by_plugin": {}, "upgrade_paths": [], "failed_paths": []
            }
        }));
        assert!(
            dr_trunc.contains("new (12):")
                && dr_trunc.contains("edited (12):")
                && dr_trunc.contains("new_0.txt")
                && dr_trunc.contains("edit_0.md")
                && !dr_trunc.contains('\x1b')
                && dr_trunc.matches("... (2 more)").count() == 2,
            "{dr_trunc}"
        );
        assert_eq!(
            build_fts_query("$1,840.00"),
            ("(\"1840.00\" OR \"1,840.00\")".to_string(), None)
        );
        assert_eq!(
            build_fts_query("Dec 19 2025"),
            (
                "(((\"dec\" OR \"december\") AND (\"19\" OR \"nineteen\")) OR (\"12\" + \"19\")) AND \"2025\"".to_string(),
                Some("dec 19 2025".to_string())
            )
        );
        assert_eq!(
            build_fts_query("\"circuit fourteen\""),
            ("\"circuit fourteen\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("\"renewal deadline\""),
            ("\"renewal deadline\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("\"foo\" \"bar\""),
            ("\"foo\" AND \"bar\"".to_string(), None)
        );
        assert_eq!(
            build_fts_query("foo OR NOT bar"),
            (
                "\"foo\" AND \"OR\" AND \"NOT\" AND \"bar\"".to_string(),
                Some("foo or not bar".to_string())
            )
        );
        assert!(
            validate(&serde_json::from_value(json!({"plugin":"dept_tagger"})).unwrap()).is_ok()
        );
        assert!(validate(&serde_json::from_value(json!({"plugin":"../bad"})).unwrap()).is_err());
        assert_eq!(
            extract_decimal_tokens("acme $284.50, 1,250.00."),
            vec!["284.50", "1250.00"]
        );
        assert_eq!(strip_control("a\x1b[31mb\n"), "a[31mb");
        assert_eq!(
            fmt_date_prefix(Some("2026-12-23T01:02:03Z")),
            Some("2026-12-23".into())
        );
        assert_eq!(
            fmt_date_prefix(Some("hélloééééé")),
            Some("hélloééééé".into())
        );
        assert_eq!(
            fmt_date_prefix(Some("2026\x1b-12-23T00")),
            Some("2026-12-23".into())
        );
        assert_eq!(
            build_jump_target("a.pdf", &json!({"type":"page","page":3})),
            "a.pdf#page=3"
        );
        assert_eq!(
            build_jump_target("v.mp4", &json!({"type":"transcript","at_ms":6500})),
            "v.mp4#t=6.5s"
        );
        assert_eq!(
            build_jump_target("mail.mbox", &json!({"type":"message","message":3})),
            "mail.mbox#msg=3"
        );
        assert_eq!(
            build_jump_target(
                "budget.xlsx",
                &json!({"type":"sheet","sheet":2,"name":"Elec\x1b#trical"})
            ),
            "budget.xlsx#sheet=Electrical"
        );
        assert_eq!(
            build_jump_target("budget.xlsx", &json!({"type":"sheet","sheet":2,"name":""})),
            "budget.xlsx#sheet=2"
        );
        assert_eq!(
            format_locator_label(&json!({"type":"message","message":3})),
            "msg 3"
        );
        assert_eq!(
            format_locator_label(&json!({"type":"sheet","sheet":2,"name":"Electrical"})),
            "sheet 2 (Electrical)"
        );
        assert_eq!(
            format_locator_label(&json!({"type":"sheet","sheet":2,"name":""})),
            "sheet 2"
        );
        assert_eq!(
            format_locator_label(&json!({"type":"tag","name":"confirm"})),
            "tag confirm"
        );
    }

    #[test]
    fn resolve_hit_id_prefix_and_ambiguity() {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch("CREATE TABLE segments(hit TEXT UNIQUE NOT NULL);")
            .unwrap();
        let h1 = "deadbeef00000000000000000000000000000000000000000000000000000001";
        let h2 = "deadbeef00000000000000000000000000000000000000000000000000000002";
        let h3 = "cafebabe00000000000000000000000000000000000000000000000000000003";
        for h in [h1, h2, h3] {
            c.execute("INSERT INTO segments(hit) VALUES (?1)", [h])
                .unwrap();
        }
        assert_eq!(resolve_hit_id(&c, "CAFEBABE").unwrap(), h3);
        assert_eq!(resolve_hit_id(&c, &h3.to_ascii_uppercase()).unwrap(), h3);
        assert!(resolve_hit_id(&c, "deadbeef")
            .unwrap_err()
            .to_string()
            .contains("ambiguous"));
        assert!(resolve_hit_id(&c, "11112222")
            .unwrap_err()
            .to_string()
            .contains("not_found"));
        assert!(resolve_hit_id(&c, "")
            .unwrap_err()
            .to_string()
            .contains("invalid"));
        assert!(resolve_hit_id(&c, "cafe\0babe")
            .unwrap_err()
            .to_string()
            .contains("invalid"));
        assert_eq!(resolve_hit_id(&c, "cafe").unwrap(), "cafe");
        assert_eq!(resolve_hit_id(&c, "not-hex!").unwrap(), "not-hex!");
        // Natural month+day edge cases
        assert_eq!(build_fts_query("october 08").0, build_fts_query("oct 8").0);
        assert_eq!(build_fts_query("oct 8.").0, build_fts_query("oct 8").0);
        assert_eq!(build_fts_query("october 8th").0, build_fts_query("oct 8").0);
        assert!(build_fts_query("october eight")
            .0
            .contains("\"10\" + \"08\""));
        assert!(build_fts_query("october twenty")
            .0
            .contains("\"10\" + \"20\""));
        assert!(build_fts_query("sept. 8").0.contains("\"09\" + \"08\""));
        assert!(build_fts_query("jan 1").0.contains("\"01\" + \"01\""));
        assert!(build_fts_query("dec 31").0.contains("\"12\" + \"31\""));
        assert!(!build_fts_query("october 00").0.contains("\"10\" + \"00\""));
        assert!(!build_fts_query("october 32").0.contains("\"10\" + \"32\""));
    }
}
