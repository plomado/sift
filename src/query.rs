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
            || counts["unsupported"].as_u64().unwrap_or(0) > 0;
        list.push(json!({"alias":name,"available":available,"last_complete":last,"counts":counts}));
    }
    let mut capabilities = vec!["native_text", "metadata"];
    let policy: String = c
        .query_row("SELECT policy FROM assets LIMIT 1", [], |r| r.get(0))
        .optional()?
        .unwrap_or_default();
    if policy.split(':').nth(1) == Some("true") {
        capabilities.push("ocr");
    }
    if policy.split(':').nth(2) == Some("true") {
        capabilities.push("visual");
    }
    Ok(
        json!({"snapshot":snapshot(c)?,"coverage":if partial{"partial"}else{"complete"},"sources":list,"capabilities":capabilities,
    "backlog":scalar(c,"SELECT count(*) FROM sources WHERE running=1")?}),
    )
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
    ensure!(
        matches!(
            q.kind.as_deref(),
            None | Some("receipt" | "legal" | "invoice" | "unknown")
        ),
        "invalid kind"
    );
    ensure!(
        matches!(
            q.media.as_deref(),
            None | Some("photo" | "video" | "document")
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

pub fn search(c: &Connection, q: &Search, worker: &mut Option<Worker>) -> Result<Value> {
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
        Sha256::digest(format!("{}{identity}", info["snapshot"]))
    );
    let offset = if let Some(token) = q.cursor.as_ref() {
        let (k, v) = token.split_once('.').context("invalid cursor")?;
        ensure!(key == k, "stale_cursor");
        v.parse::<usize>().context("invalid cursor")?
    } else {
        0
    };
    let mut hits = select(c, q, &vector, None, None)?;
    let limit = q.limit.unwrap_or(25);
    ensure!(offset <= hits.len(), "invalid offset");
    let end = hits.len().min(offset + limit);
    let cursor = (end < hits.len()).then(|| format!("{key}.{end}"));
    Ok(
        json!({"coverage":info["coverage"],"snapshot":info["snapshot"],"warnings":warnings,"next_cursor":cursor,"hits":hits.drain(offset..end).collect::<Vec<_>>()}),
    )
}

pub fn inspect(c: &Connection, id: &str, seconds: Option<u32>) -> Result<Value> {
    let base = select(c, &Search::default(), &[], Some(id), None)?
        .pop()
        .context("not_found")?;
    if let Some(n) = seconds {
        ensure!((1..=86400).contains(&n), "invalid seconds");
        ensure!(
            base["locator"]["at_ms"].is_number() || base["captured_at"].is_string(),
            "capability_unavailable: no timestamp"
        );
        let mut hits = select(c, &Search::default(), &[], None, Some((&base, n)))?;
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

fn select(
    c: &Connection,
    q: &Search,
    vec: &[f32],
    id: Option<&str>,
    nearby: Option<(&Value, u32)>,
) -> Result<Vec<Value>> {
    let mut stmt=c.prepare("SELECT f.hash,f.alias,f.path FROM files f WHERE f.present=1 AND f.error IS NULL AND (?1 IS NULL OR f.alias=?1) ORDER BY f.alias,f.path")?;
    let avail = sources(c)?;
    let mut refs = std::collections::HashMap::<String, Vec<Value>>::new();
    let mut rr = stmt.query([&q.source])?;
    while let Some(r) = rr.next()? {
        let alias = r.get::<_, String>(1)?;
        let ok = avail.iter().any(|(a, ok)| a == &alias && *ok);
        refs.entry(r.get(0)?)
            .or_default()
            .push(json!({"alias":alias,"path":r.get::<_,String>(2)?,"available":ok}));
    }
    let phrase = q
        .text
        .as_ref()
        .map(|s| format!("\"{}\"", s.replace('"', "\"\"")));
    let (fields, restriction) = if phrase.is_some() {
        (
            "snippet(words,0,'','','…',24),bm25(words)",
            "words MATCH ?1",
        )
    } else {
        ("substr(words.body,1,220),0", "?1 IS NULL")
    };
    let sql=format!("SELECT a.hash,a.media,a.captured,a.lat,a.lon,s.hit,s.locator,s.kinds,s.method,s.evidence,s.vector,{fields}
      FROM words JOIN segments s ON s.id=words.rowid JOIN assets a ON a.hash=s.hash WHERE {restriction}
      AND (?2 IS NULL OR a.media=?2) AND (?3 IS NULL OR substr(a.captured,1,4)=?3)
      AND (?4 IS NULL OR substr(a.captured,1,10)>=?4)
      AND (?5 IS NULL OR substr(a.captured,1,10)<?5)
      AND (?6 IS NULL OR s.hit=?6)
      AND (?7 IS NULL OR EXISTS(SELECT 1 FROM json_each(s.kinds) WHERE value=?7))");
    let mut st = c.prepare(&sql)?;
    let mut rows = st.query(params![
        phrase,
        q.media,
        q.year.map(|y| format!("{y:04}")),
        q.from,
        q.until,
        id,
        q.kind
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
        let mut score = -r.get::<_, f64>(12)?;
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
            }
            ev.push(geo)
        } else if q.near.is_some() {
            continue;
        }
        if !vec.is_empty() {
            let Some(bytes) = r.get::<_, Option<Vec<u8>>>(10)? else {
                continue;
            };
            ensure!(bytes.len() == 4 * vec.len(), "incompatible vectors");
            score = bytes
                .as_chunks::<4>()
                .0
                .iter()
                .zip(vec)
                .map(|(v, x)| f64::from(f32::from_le_bytes(*v) * x))
                .sum();
            ev.push(json!({"field":"visual","method":"visual","version":"clip-vit-base-patch32-int8-6b7c523-pre1","score":score,"score_type":"cosine"}));
        }
        let snippet: String = r.get(11)?;
        if !snippet.is_empty() {
            ev.push(json!({"field":"text","method":r.get::<_,String>(8)?,"version":"extract-2","excerpt":snippet.chars().take(750).collect::<String>()}));
        }
        ev.push(json!({"method":"metadata","field":"locator","version":"1","value":loc}));
        let data = json!({"hit_id":hit,"asset_id":hash,"segment_id":hit,"media":r.get::<_,String>(1)?,"sources":paths,
             "captured_at":captured,"kinds":kinds,"locator":loc,"evidence":ev});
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
}
