//! Sift: one local catalog for files, pages, and video frames.
use anyhow::{bail, ensure, Context, Result};
use clap::{Parser, Subcommand};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    io::{self, BufRead, BufReader, Write},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    process::{Child, ChildStdout, Command, Stdio},
};
mod agent;
mod http;
mod ingest;
mod plugin;
mod query;
mod storage;
use query::Search;

#[derive(clap::Args)]
struct SearchCli {
    #[command(flatten)]
    query: Search,
    /// Return compact column-aligned results (comma-separated field names)
    #[arg(long)]
    fields: Option<String>,
    /// Render up to 36 matched hits into one numbered contact-sheet PNG
    #[arg(long)]
    contact_sheet: Option<PathBuf>,
    /// Include assets whose observations are historical (moved/replaced/pruned)
    #[arg(long)]
    include_historical: bool,
    /// Collapse multiple matching pages/frames from the same file into one top hit
    #[arg(long)]
    group_by_file: bool,
    /// Print readable terminal output with jump targets, match reasons, and excerpts
    #[arg(long)]
    human: bool,
}

#[derive(Parser)]
#[command(version, about = "Local search for photos, footage and documents")]
struct Cli {
    /// Private catalog directory, disjoint from source roots and checkout (or subdir with --storage staged --allow-home-in-root)
    #[arg(long, global = true, env = "SIFT_HOME")]
    home: Option<PathBuf>,
    /// Catalog storage backend: local WAL (default) or staged DELETE-mode snapshot
    #[arg(long, global = true, value_enum, default_value_t = storage::StorageMode::Local, env = "SIFT_STORAGE")]
    storage: storage::StorageMode,
    /// Local 0700 working directory for --storage staged (defaults to ~/.local/share/plomado/sift-stage/<hash>)
    #[arg(long, global = true, env = "SIFT_WORK_DIR")]
    work_dir: Option<PathBuf>,
    /// Optional directory containing external executable plugins (non-symlink, non-group/world-writable)
    #[arg(long, global = true, env = "SIFT_PLUGIN_DIR")]
    plugin_dir: Option<PathBuf>,
    /// Machine output (the default in this release; wraps guide when passed)
    #[arg(long, global = true)]
    json: bool,
    #[command(subcommand)]
    command: Action,
}
#[derive(Subcommand)]
enum Action {
    /// Print compact (<1,000 token) AI operating manual
    Guide,
    /// Report available capabilities, limits, and media types (no catalog needed)
    Capabilities,
    /// Return machine-readable cli.json and errors.json contracts
    Schema,
    /// Return copy-paste workflow examples and batch JSONL requests
    Examples,
    /// Check offline worker dependencies without opening an archive
    Doctor,
    /// List core, optional probationary, and external plugins (and stale counts with --home)
    Plugins {
        /// Report only plugins with stale indexed assets needing selective upgrade
        #[arg(long)]
        stale: bool,
        /// Print readable plugin status table instead of JSON
        #[arg(long)]
        human: bool,
    },
    /// Index one explicit directory. Reuse the same flags to resume.
    Index(ingest::Index),
    Status {
        /// Print readable catalog status and failed files instead of JSON
        #[arg(long)]
        human: bool,
    },
    /// Summarize catalog counts, media, kinds, vectors, date range, and GPS
    Stats {
        /// Print readable catalog summary instead of JSON
        #[arg(long)]
        human: bool,
    },
    /// Inspect in-DB runtime logs (progress and debug events)
    Logs {
        #[arg(long)]
        run_id: Option<String>,
        #[arg(long)]
        level: Option<String>,
        #[arg(long)]
        after_id: Option<i64>,
        #[arg(long, default_value_t = 100)]
        limit: usize,
        /// For staged catalogs, read local 0700 work-dir DB directly even while sift.lock is held
        #[arg(long)]
        live: bool,
        /// Print readable log lines instead of JSON
        #[arg(long)]
        human: bool,
    },
    Duplicates,
    Search(Box<SearchCli>),
    /// Return full evidence, resolved file paths, and vector availability for one hit
    Inspect {
        hit_id: String,
        /// Print readable provenance, plugin versions, and record summary instead of JSON
        #[arg(long)]
        human: bool,
    },
    /// Look up content fingerprint by SHA-256 (or 8+ hex prefix) with current/historical locations and attributes
    Asset {
        sha: String,
        /// Print readable locations, plugin versions, and segment summary instead of JSON
        #[arg(long)]
        human: bool,
    },
    /// Explain why one hit matched, including plugin/version, rules, evidence, and locations
    Why {
        hit_id: String,
        /// Print readable explanation instead of JSON
        #[arg(long)]
        human: bool,
    },
    Nearby {
        hit_id: String,
        #[arg(long, default_value_t = 30)]
        seconds: u32,
    },
    /// Find visually similar hits from stored vectors without starting the worker
    Similar {
        hit_id: String,
        #[arg(long, default_value_t = 10)]
        limit: usize,
        #[arg(long)]
        media: Option<String>,
        #[arg(long)]
        fields: Option<String>,
    },
    /// Render up to 36 numbered thumbnails into a single PNG outside sources/checkout
    ContactSheet {
        #[arg(long)]
        ids: String,
        #[arg(long)]
        out: PathBuf,
        #[arg(long, default_value_t = 6)]
        cols: u32,
        #[arg(long, default_value_t = 240)]
        thumb: u32,
    },
    /// Execute up to 500 JSONL requests against one warm catalog and worker
    Batch {
        #[arg(long)]
        input: String,
    },
    /// Read-only HTTP. Set SIFT_TOKEN to a long random value first.
    Serve {
        #[arg(long, default_value_t = 7318)]
        port: u16,
    },
}

struct Worker {
    child: Child,
    output: BufReader<ChildStdout>,
}
impl Worker {
    fn start() -> Result<Self> {
        let mut child =
            Command::new(std::env::var_os("SIFT_PYTHON").unwrap_or_else(|| "python3".into()))
                .args(["-I", "-u", "-c", include_str!("worker.py")])
                .env_remove("SIFT_TOKEN")
                .env("OMP_THREAD_LIMIT", "1")
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()
                .context("capability_unavailable: Python worker")?;
        let output = BufReader::new(child.stdout.take().unwrap());
        Ok(Self { child, output })
    }
    fn call(&mut self, request: Value) -> Result<Value> {
        let stdin = self.child.stdin.as_mut().unwrap();
        writeln!(stdin, "{}", request)?;
        stdin.flush()?;
        let mut line = String::new();
        ensure!(
            self.output.read_line(&mut line)? > 0,
            "capability_unavailable: extraction worker exited, check dependencies or input limits"
        );
        let mut r: Value = serde_json::from_str(&line)?;
        if let Some(msg) = r["unavailable"].as_str() {
            bail!("capability_unavailable: {msg}")
        }
        if request.get("probe").is_some() || request.get("query").is_some() {
            ensure!(
                r.get("ok").is_some(),
                "capability_unavailable: worker check failed"
            );
        }
        Ok(r.take())
    }
}
impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn canonical_new(p: &Path) -> Result<PathBuf> {
    let absolute = std::env::current_dir()?.join(p);
    let mut current = PathBuf::new();
    for part in absolute.components() {
        ensure!(
            part != std::path::Component::ParentDir,
            "avoid '..' in state paths"
        );
        current.push(part);
        if current.symlink_metadata().is_ok() {
            current = current.canonicalize()?;
        }
    }
    Ok(current)
}
fn separate(a: &Path, b: &Path) -> Result<()> {
    ensure!(
        !a.starts_with(b) && !b.starts_with(a),
        "overlapping source, state or checkout"
    );
    Ok(())
}
fn checkout_guard(path: &Path) -> Result<()> {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR"));
    if repo.exists() {
        separate(&repo.canonicalize()?, path)?;
    }
    for p in std::env::current_dir()?.ancestors() {
        if p.join("src/worker.py").is_file() && p.join("Cargo.toml").is_file() {
            separate(p, path)?;
            break;
        }
    }
    Ok(())
}

fn migrate_v1_to_v2(conn: &Connection) -> Result<()> {
    let tx = conn.unchecked_transaction()?;
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS observations(hash TEXT NOT NULL,alias TEXT NOT NULL REFERENCES sources,path TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('current','historical')),
            first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,last_generation INTEGER NOT NULL,
            PRIMARY KEY(hash,alias,path));
         CREATE INDEX IF NOT EXISTS obs_by_hash ON observations(hash,status);
         CREATE INDEX IF NOT EXISTS obs_by_loc ON observations(alias,path,status);
         CREATE TABLE IF NOT EXISTS asset_attributes(hash TEXT NOT NULL REFERENCES assets,attribute TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('populated','not_applicable','failed')),
            extractor TEXT NOT NULL,updated_at TEXT NOT NULL,detail TEXT,
            PRIMARY KEY(hash,attribute));",
    )?;
    let now = storage::now_iso();
    tx.execute(
        "INSERT OR IGNORE INTO observations(hash,alias,path,status,first_seen,last_seen,last_generation)
         SELECT hash, alias, path, CASE WHEN present=1 THEN 'current' ELSE 'historical' END, ?1, ?1, generation
         FROM files WHERE hash IS NOT NULL",
        [&now],
    )?;
    let mut rows_out = Vec::new();
    {
        let mut st = tx.prepare("SELECT hash, media, policy FROM assets")?;
        let mut rr = st.query([])?;
        while let Some(r) = rr.next()? {
            rows_out.push((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
            ));
        }
    }
    for (hash, media, policy) in rows_out {
        tx.execute(
            "INSERT OR IGNORE INTO asset_attributes VALUES(?1,'metadata','populated','metadata-1',?2,NULL)",
            params![hash, now],
        )?;
        let nat_status = if media == "document" {
            "populated"
        } else {
            "not_applicable"
        };
        tx.execute(
            "INSERT OR IGNORE INTO asset_attributes VALUES(?1,'native_text',?2,'extract-2',?3,NULL)",
            params![hash, nat_status, now],
        )?;
        if policy.split(':').nth(1) == Some("true") {
            tx.execute(
                "INSERT OR IGNORE INTO asset_attributes VALUES(?1,'ocr','populated','tesseract-eng-1',?2,NULL)",
                params![hash, now],
            )?;
        }
        if policy.split(':').nth(2) == Some("true") {
            let vis_status = if media == "photo" || media == "video" {
                "populated"
            } else {
                "not_applicable"
            };
            tx.execute(
                "INSERT OR IGNORE INTO asset_attributes VALUES(?1,'visual_embed',?2,'clip-vit-base-patch32-int8-6b7c523-pre1',?3,NULL)",
                params![hash, vis_status, now],
            )?;
        }
    }
    tx.execute_batch("PRAGMA user_version=2;")?;
    tx.commit()?;
    Ok(())
}

fn migrate_v2_to_v3(conn: &Connection) -> Result<()> {
    let tx = conn.unchecked_transaction()?;
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS runtime_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,
            at TEXT NOT NULL,level TEXT NOT NULL CHECK(level IN ('info','debug','warn','error')),
            stage TEXT NOT NULL,source TEXT,path TEXT,asset_id TEXT,message TEXT NOT NULL,detail TEXT);
         CREATE INDEX IF NOT EXISTS logs_by_run ON runtime_logs(run_id,id);
         CREATE INDEX IF NOT EXISTS logs_by_level ON runtime_logs(level,id);
         PRAGMA user_version=3;",
    )?;
    tx.commit()?;
    Ok(())
}

fn migrate_v3_to_v4(conn: &Connection) -> Result<()> {
    let tx = conn.unchecked_transaction()?;
    tx.execute_batch(
        "ALTER TABLE asset_attributes ADD COLUMN plugin_id TEXT NOT NULL DEFAULT '';
         ALTER TABLE asset_attributes ADD COLUMN plugin_version TEXT NOT NULL DEFAULT '';
         ALTER TABLE segments ADD COLUMN plugin_id TEXT NOT NULL DEFAULT '';
         ALTER TABLE segments ADD COLUMN plugin_version TEXT NOT NULL DEFAULT '';
         ALTER TABLE segments ADD COLUMN vector_plugin_version TEXT;
         CREATE TABLE IF NOT EXISTS plugin_records(
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             hash TEXT NOT NULL REFERENCES assets,
             plugin_id TEXT NOT NULL,
             plugin_version TEXT NOT NULL,
             locator TEXT NOT NULL,
             status TEXT NOT NULL CHECK(status IN ('ok','empty','failed','not_applicable')),
             metadata_json TEXT NOT NULL,
             text_body TEXT NOT NULL DEFAULT '',
             kinds TEXT NOT NULL DEFAULT '[]',
             evidence TEXT NOT NULL DEFAULT '[]',
             produced_at TEXT NOT NULL,
             UNIQUE(hash,plugin_id,locator));
         CREATE INDEX IF NOT EXISTS plugin_records_by_hash ON plugin_records(hash,plugin_id);
         CREATE INDEX IF NOT EXISTS plugin_records_by_plugin_ver ON plugin_records(plugin_id,plugin_version);",
    )?;
    let now = storage::now_iso();
    let mut attr_rows = Vec::new();
    {
        let mut st = tx.prepare("SELECT hash, attribute, extractor FROM asset_attributes")?;
        let mut rr = st.query([])?;
        while let Some(r) = rr.next()? {
            attr_rows.push((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
            ));
        }
    }
    for (hash, attribute, extractor) in attr_rows {
        let (pid, pver) = plugin::legacy_extractor_to_plugin(&extractor, &attribute);
        tx.execute(
            "UPDATE asset_attributes SET plugin_id=?1, plugin_version=?2 WHERE hash=?3 AND attribute=?4",
            params![pid, pver, hash, attribute],
        )?;
    }
    tx.execute(
        "UPDATE segments SET
            plugin_id = CASE method
                WHEN 'ocr' THEN 'ocr'
                WHEN 'native_text' THEN 'native_text'
                ELSE 'metadata'
            END
         WHERE plugin_id = ''",
        [],
    )?;
    tx.execute(
        "UPDATE segments SET
            plugin_version = COALESCE(
                (SELECT a.plugin_version FROM asset_attributes a
                 WHERE a.hash = segments.hash AND a.plugin_id = segments.plugin_id AND a.plugin_version != ''),
                CASE plugin_id
                    WHEN 'ocr' THEN 'ocr/1.0.0'
                    WHEN 'native_text' THEN 'native_text/3.0.0'
                    ELSE 'metadata/1.0.0'
                END
            ),
            vector_plugin_version = CASE WHEN vector IS NOT NULL THEN 'visual_embed/1.0.0' ELSE NULL END
         WHERE plugin_version = ''",
        [],
    )?;
    tx.execute(
        "INSERT OR IGNORE INTO plugin_records(hash,plugin_id,plugin_version,locator,status,metadata_json,text_body,kinds,evidence,produced_at)
         SELECT s.hash, s.plugin_id, s.plugin_version, s.locator, 'ok', '{}',
                COALESCE(w.body, ''), COALESCE(s.kinds, '[]'), COALESCE(s.evidence, '[]'), ?1
         FROM segments s LEFT JOIN words w ON w.rowid = s.id",
        [&now],
    )?;
    tx.execute_batch("PRAGMA user_version=4;")?;
    tx.commit()?;
    Ok(())
}

fn open(home: &Path, write: bool) -> Result<Connection> {
    let db = home.join("catalog.sqlite3");
    ensure!(!db.is_symlink(), "refusing symlink catalog");
    let mode = if write {
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_CREATE
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    };
    let conn = Connection::open_with_flags(db, mode)
        .context("catalog unavailable, check --home or index a directory first")?;
    conn.busy_timeout(std::time::Duration::from_secs(5))?;
    let version: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
    if version == 0 && !write && scalar(&conn, "SELECT count(*) FROM sqlite_master")? == 0 {
        bail!("catalog unavailable: catalog is still initializing");
    }
    ensure!(
        version == 4
            || version == 3
            || version == 2
            || version == 1
            || (version == 0 && write && scalar(&conn, "SELECT count(*) FROM sqlite_master")? == 0),
        "unsupported catalog schema"
    );
    if write {
        conn.execute_batch("PRAGMA journal_mode=WAL;PRAGMA foreign_keys=ON;")?;
        if version == 0 {
            conn.execute_batch(include_str!("schema.sql"))?;
        } else if version == 1 {
            migrate_v1_to_v2(&conn)?;
            migrate_v2_to_v3(&conn)?;
            migrate_v3_to_v4(&conn)?;
        } else if version == 2 {
            migrate_v2_to_v3(&conn)?;
            migrate_v3_to_v4(&conn)?;
        } else if version == 3 {
            migrate_v3_to_v4(&conn)?;
        }
    }
    Ok(conn)
}
fn scalar(c: &Connection, sql: &str) -> Result<i64> {
    Ok(c.query_row(sql, [], |r| r.get(0))?)
}
fn decode_b64(s: &str) -> Result<Vec<u8>> {
    fn val(b: u8) -> Option<u8> {
        match b {
            b'A'..=b'Z' => Some(b - b'A'),
            b'a'..=b'z' => Some(b - b'a' + 26),
            b'0'..=b'9' => Some(b - b'0' + 52),
            b'+' => Some(62),
            b'/' => Some(63),
            _ => None,
        }
    }
    let clean: Vec<u8> = s.bytes().filter(|b| !b.is_ascii_whitespace()).collect();
    ensure!(clean.len().is_multiple_of(4), "invalid base64 payload");
    let mut out = Vec::with_capacity(clean.len() / 4 * 3);
    for chunk in clean.chunks(4) {
        let a = val(chunk[0]).context("invalid base64 payload")?;
        let b = val(chunk[1]).context("invalid base64 payload")?;
        out.push((a << 2) | (b >> 4));
        if chunk[2] != b'=' {
            let c = val(chunk[2]).context("invalid base64 payload")?;
            out.push((b << 4) | (c >> 2));
            if chunk[3] != b'=' {
                let d = val(chunk[3]).context("invalid base64 payload")?;
                out.push((c << 6) | d);
            }
        }
    }
    Ok(out)
}

fn write_atomic_private(out: &Path, bytes: &[u8]) -> Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    let parent = out.parent().context("invalid output path")?;
    ensure!(parent.is_dir(), "invalid output directory does not exist");
    let name = out
        .file_name()
        .and_then(|n| n.to_str())
        .context("invalid output filename")?;
    let mut attempt = 0u32;
    let tmp = loop {
        let candidate = parent.join(format!(".{name}.{}.{}.tmp", std::process::id(), attempt));
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(&candidate)
        {
            Ok(mut f) => {
                f.write_all(bytes)?;
                f.sync_all()?;
                break candidate;
            }
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists && attempt < 32 => {
                attempt += 1;
            }
            Err(e) => return Err(e.into()),
        }
    };
    if let Err(e) = fs::rename(&tmp, out) {
        let _ = fs::remove_file(&tmp);
        return Err(e.into());
    }
    Ok(())
}

fn render_contact_sheet(
    c: &Connection,
    ids: &[String],
    out_raw: &Path,
    cols: u32,
    thumb: u32,
    worker: &mut Option<Worker>,
) -> Result<Value> {
    ensure!((1..=12).contains(&cols), "invalid cols (1..=12)");
    ensure!((64..=512).contains(&thumb), "invalid thumb (64..=512)");
    ensure!(
        !out_raw.symlink_metadata().is_ok_and(|m| m.is_symlink()),
        "invalid: refusing symlink output"
    );
    let out = canonical_new(out_raw)?;
    checkout_guard(&out)?;
    for root in query::all_source_roots(c)? {
        separate(&root, &out)?;
    }
    ensure!(
        !out.symlink_metadata().is_ok_and(|m| m.is_symlink()),
        "invalid: refusing symlink output"
    );
    let items = query::resolve_contact_sheet_items(c, ids)?;
    if worker.is_none() {
        *worker = Some(Worker::start()?);
    }
    let resp = worker.as_mut().unwrap().call(json!({
        "contact_sheet": {
            "items": items,
            "cols": cols,
            "thumb": thumb
        }
    }))?;
    let payload = &resp["ok"];
    let b64 = payload["png_b64"]
        .as_str()
        .context("capability_unavailable: contact sheet failed")?;
    let png = decode_b64(b64)?;
    write_atomic_private(&out, &png)?;
    Ok(json!({
        "path": out,
        "count": payload["count"],
        "width": payload["width"],
        "height": payload["height"],
        "cols": payload["cols"],
        "rows": payload["rows"],
        "missing": payload["missing"],
        "bytes": png.len()
    }))
}

fn run_batch(
    c: &Connection,
    input: &str,
    worker: &mut Option<Worker>,
    logs_source_db: &str,
    registry: &plugin::PluginRegistry,
) -> Result<Value> {
    use std::io::Read;
    let mut reader: Box<dyn BufRead> = if input == "-" {
        Box::new(BufReader::new(io::stdin()))
    } else {
        let p = Path::new(input);
        ensure!(p.is_file(), "invalid batch input file");
        Box::new(BufReader::new(fs::File::open(p)?))
    };
    const MAX_LINE_BYTES: usize = 16384;
    let mut processed = 0usize;
    let mut failed = 0usize;
    let mut line_no = 0usize;
    loop {
        let mut buf = Vec::new();
        let n = (&mut reader)
            .take((MAX_LINE_BYTES + 2) as u64)
            .read_until(b'\n', &mut buf)?;
        if n == 0 {
            break;
        }
        let truncated = !buf.ends_with(b"\n") && buf.len() > MAX_LINE_BYTES;
        if truncated {
            // Drain only through the end of this oversized line without discarding subsequent lines.
            loop {
                let avail = reader.fill_buf()?;
                if avail.is_empty() {
                    break;
                }
                if let Some(pos) = avail.iter().position(|&b| b == b'\n') {
                    reader.consume(pos + 1);
                    break;
                }
                let len = avail.len();
                reader.consume(len);
            }
        }
        if line_no >= 500 {
            bail!("invalid: batch max 500 lines");
        }
        line_no += 1;
        if truncated {
            processed += 1;
            failed += 1;
            let (mut err, _) = agent::error_json("invalid: batch line too large");
            err["id"] = Value::Null;
            println!("{err}");
            continue;
        }
        let line = match String::from_utf8(buf) {
            Ok(s) => s,
            Err(_) => {
                processed += 1;
                failed += 1;
                let (mut err, _) = agent::error_json("invalid: batch line must be UTF-8");
                err["id"] = Value::Null;
                println!("{err}");
                continue;
            }
        };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        processed += 1;
        let mut rid_out = Value::Null;
        let outcome: Result<(Value, Value)> = (|| {
            ensure!(
                trimmed.len() <= MAX_LINE_BYTES,
                "invalid: batch line too large"
            );
            let mut req: Value = serde_json::from_str(trimmed).context("invalid JSONL request")?;
            let rid = req.get("id").cloned().unwrap_or(Value::Null);
            rid_out = rid.clone();
            let op = req
                .get("op")
                .or_else(|| req.get("cmd"))
                .and_then(|v| v.as_str())
                .context("invalid: missing op")?
                .to_string();
            let obj = req.as_object_mut().context("invalid JSON object")?;
            obj.remove("id");
            obj.remove("op");
            obj.remove("cmd");
            let opt_str =
                |map: &mut serde_json::Map<String, Value>, key: &str| -> Result<Option<String>> {
                    match map.remove(key) {
                        None | Some(Value::Null) => Ok(None),
                        Some(Value::String(s)) => Ok(Some(s)),
                        Some(_) => bail!("invalid: {key} must be a string"),
                    }
                };
            let opt_u64 = |map: &mut serde_json::Map<String, Value>,
                           key: &str,
                           default: u64|
             -> Result<u64> {
                match map.remove(key) {
                    None | Some(Value::Null) => Ok(default),
                    Some(Value::Number(n)) => n
                        .as_u64()
                        .with_context(|| format!("invalid: {key} must be an unsigned integer")),
                    Some(_) => bail!("invalid: {key} must be an unsigned integer"),
                }
            };
            let res = match op.as_str() {
                "status" => query::status(c)?,
                "stats" => agent::stats(c)?,
                "logs" => {
                    let run_id = opt_str(obj, "run_id")?;
                    let level = opt_str(obj, "level")?;
                    let after_id = match obj.remove("after_id") {
                        None | Some(Value::Null) => None,
                        Some(Value::Number(n)) => {
                            Some(n.as_i64().context("invalid: after_id must be an integer")?)
                        }
                        Some(_) => bail!("invalid: after_id must be an integer"),
                    };
                    let limit =
                        usize::try_from(opt_u64(obj, "limit", 100)?).context("invalid range")?;
                    query::logs(
                        c,
                        run_id.as_deref(),
                        level.as_deref(),
                        after_id,
                        limit,
                        logs_source_db,
                        false,
                    )?
                }
                "duplicates" => query::duplicates(c)?,
                "capabilities" => agent::capabilities(registry),
                "plugins" => {
                    let stale_only = match obj.remove("stale") {
                        None | Some(Value::Null) => false,
                        Some(Value::Bool(b)) => b,
                        Some(_) => bail!("invalid: stale must be a boolean"),
                    };
                    query::plugins(Some(c), registry, stale_only)?
                }
                "schema" => agent::schema()?,
                "examples" => agent::examples(),
                "search" => {
                    let fields = opt_str(obj, "fields")?;
                    let include_historical = match obj.remove("include_historical") {
                        None | Some(Value::Null) => false,
                        Some(Value::Bool(b)) => b,
                        Some(_) => bail!("invalid: include_historical must be a boolean"),
                    };
                    let group_by_file = match obj.remove("group_by_file") {
                        None | Some(Value::Null) => false,
                        Some(Value::Bool(b)) => b,
                        Some(_) => bail!("invalid: group_by_file must be a boolean"),
                    };
                    let q: Search = serde_json::from_value(Value::Object(obj.clone()))
                        .context("invalid search request")?;
                    if let Some(f) = fields {
                        let (v, _) = query::search_compact_with_ids_grouped(
                            c,
                            &q,
                            &f,
                            worker,
                            include_historical,
                            group_by_file,
                        )?;
                        v
                    } else {
                        query::search_with_opts_grouped(
                            c,
                            &q,
                            worker,
                            include_historical,
                            group_by_file,
                        )?
                    }
                }
                "inspect" => {
                    let hid = opt_str(obj, "hit_id")?.context("invalid: missing hit_id")?;
                    query::inspect_full(c, &hid)?
                }
                "asset" => {
                    let sha = opt_str(obj, "sha")?.context("invalid: missing sha")?;
                    query::asset(c, &sha)?
                }
                "why" => {
                    let hid = obj
                        .get("hit_id")
                        .and_then(|v| v.as_str())
                        .context("invalid: missing hit_id")?;
                    query::inspect(c, hid, None)?
                }
                "nearby" => {
                    let hid = opt_str(obj, "hit_id")?.context("invalid: missing hit_id")?;
                    let seconds = opt_u64(obj, "seconds", 30)?;
                    let seconds = u32::try_from(seconds).context("invalid seconds")?;
                    query::inspect(c, &hid, Some(seconds))?
                }
                "similar" => {
                    let hid = opt_str(obj, "hit_id")?.context("invalid: missing hit_id")?;
                    let limit =
                        usize::try_from(opt_u64(obj, "limit", 10)?).context("invalid range")?;
                    let media = opt_str(obj, "media")?;
                    let fields = opt_str(obj, "fields")?;
                    query::similar(c, &hid, limit, media.as_deref(), fields.as_deref())?
                }
                other => bail!("invalid batch op: {other}"),
            };
            Ok((rid, res))
        })();
        match outcome {
            Ok((rid, result)) => {
                println!("{}", json!({"id": rid, "ok": true, "result": result}));
            }
            Err(e) => {
                failed += 1;
                let (mut err, _) = agent::error_json(&e.to_string());
                err["id"] = rid_out;
                println!("{err}");
            }
        }
    }
    Ok(json!({"batch_complete": true, "processed": processed, "failed": failed}))
}

fn run() -> Result<(Option<String>, Value, i32)> {
    let cli = match Cli::try_parse() {
        Ok(c) => c,
        Err(e) => {
            if matches!(
                e.kind(),
                clap::error::ErrorKind::DisplayHelp | clap::error::ErrorKind::DisplayVersion
            ) {
                e.exit();
            }
            bail!("invalid: {}", e.to_string().trim());
        }
    };
    match cli.command {
        Action::Guide => {
            if cli.json {
                return Ok((None, json!({"guide": agent::GUIDE_TEXT}), 0));
            }
            return Ok((Some(agent::GUIDE_TEXT.to_string()), Value::Null, 0));
        }
        Action::Capabilities => {
            let reg = plugin::PluginRegistry::load(cli.plugin_dir.as_deref())?;
            return Ok((None, agent::capabilities(&reg), 0));
        }
        Action::Plugins { stale, human } if cli.home.is_none() => {
            ensure!(
                !stale,
                "invalid: --stale requires --home to inspect indexed plugin versions"
            );
            let reg = plugin::PluginRegistry::load(cli.plugin_dir.as_deref())?;
            let val = query::plugins(None, &reg, false)?;
            if human && !cli.json {
                return Ok((Some(query::format_plugins_human(&val)), Value::Null, 0));
            }
            return Ok((None, val, 0));
        }
        Action::Schema => return Ok((None, agent::schema()?, 0)),
        Action::Examples => return Ok((None, agent::examples(), 0)),
        Action::Doctor => {
            let mut w = Worker::start()?;
            w.call(json!({"probe":true,"ocr":false,"embed":false}))?;
            let ocr = w
                .call(json!({"probe":true,"ocr":true,"embed":false}))
                .is_ok();
            let visual = std::env::var_os("SIFT_MODELS").is_some()
                && w.call(json!({"probe":true,"ocr":false,"embed":true}))
                    .is_ok();
            return Ok((
                None,
                json!({"worker":true,"ocr":ocr,"visual":visual,"version":env!("CARGO_PKG_VERSION")}),
                0,
            ));
        }
        _ => {}
    }
    let home_raw = cli
        .home
        .or_else(|| {
            std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share/plomado/sift"))
        })
        .context("specify --home")?;
    let home = canonical_new(&home_raw)?;
    checkout_guard(&home)?;
    let registry = plugin::PluginRegistry::load(cli.plugin_dir.as_deref())?;
    if let Action::Index(opts) = cli.command {
        let want_human = opts.human && !cli.json;
        let (v, code) = ingest::index(
            &home_raw,
            &home,
            opts,
            cli.storage,
            cli.work_dir.as_deref(),
            &registry,
        )?;
        if want_human {
            return Ok((Some(query::format_index_human(&v)), Value::Null, code));
        }
        return Ok((None, v, code));
    }
    if let Action::Logs {
        run_id,
        level,
        after_id,
        limit,
        live,
        human,
    } = cli.command
    {
        let (logs_dir, source_db, active_lock) = storage::resolve_logs_db_dir(
            &home_raw,
            &home,
            cli.storage,
            cli.work_dir.as_deref(),
            live,
        )?;
        let c = open(&logs_dir, false)?;
        c.execute_batch("BEGIN")?;
        let v = query::logs(
            &c,
            run_id.as_deref(),
            level.as_deref(),
            after_id,
            limit,
            source_db,
            active_lock,
        )?;
        if human && !cli.json {
            return Ok((Some(query::format_logs_human(&v)), Value::Null, 0));
        }
        return Ok((None, v, 0));
    }
    let is_staged_read =
        cli.storage == storage::StorageMode::Staged || home.join(storage::MANIFEST_FILE).exists();
    let batch_source_db = if is_staged_read {
        "staged_published_cache"
    } else {
        "local_live"
    };
    let read_dir =
        storage::resolve_read_db_dir(&home_raw, &home, cli.storage, cli.work_dir.as_deref())?;
    let c = open(&read_dir, false)?;
    c.execute_batch("BEGIN")?;
    let mut worker: Option<Worker> = None;
    let mut human_out: Option<String> = None;
    let value = match cli.command {
        Action::Plugins { stale, human } => {
            let v = query::plugins_with_home(Some(&c), Some(&home), &registry, stale)?;
            if human && !cli.json {
                human_out = Some(query::format_plugins_human(&v));
            }
            v
        }
        Action::Status { human } => {
            let v = query::status(&c)?;
            if human && !cli.json {
                human_out = Some(query::format_status_human(&v));
            }
            v
        }
        Action::Stats { human } => {
            let v = agent::stats(&c)?;
            if human && !cli.json {
                human_out = Some(query::format_stats_human(&v));
            }
            v
        }
        Action::Duplicates => query::duplicates(&c)?,
        Action::Search(sc) => {
            let (mut res, matched_ids) = if let Some(spec) = &sc.fields {
                query::search_compact_with_ids_grouped(
                    &c,
                    &sc.query,
                    spec,
                    &mut worker,
                    sc.include_historical,
                    sc.group_by_file,
                )?
            } else {
                let v = query::search_with_opts_grouped(
                    &c,
                    &sc.query,
                    &mut worker,
                    sc.include_historical,
                    sc.group_by_file,
                )?;
                let ids: Vec<String> = v["hits"]
                    .as_array()
                    .map(|a| {
                        a.iter()
                            .filter_map(|h| h["hit_id"].as_str().map(str::to_string))
                            .collect()
                    })
                    .unwrap_or_default();
                (v, ids)
            };
            if let Some(sheet_out) = &sc.contact_sheet {
                let ids: Vec<String> = matched_ids.into_iter().take(36).collect();
                if ids.is_empty() {
                    res["contact_sheet"] = json!({"count": 0, "path": null, "skipped": "no_hits"});
                } else {
                    res["contact_sheet"] =
                        render_contact_sheet(&c, &ids, sheet_out, 6, 240, &mut worker)?;
                }
            }
            if sc.human && !cli.json {
                human_out = Some(query::format_hits_human(&res));
            }
            res
        }
        Action::Inspect { hit_id, human } => {
            let v = query::inspect_full(&c, &hit_id)?;
            if human && !cli.json {
                human_out = Some(query::format_inspect_human(&v));
            }
            v
        }
        Action::Asset { sha, human } => {
            let v = query::asset(&c, &sha)?;
            if human && !cli.json {
                human_out = Some(query::format_asset_human(&v));
            }
            v
        }
        Action::Why { hit_id, human } => {
            let v = query::inspect(&c, &hit_id, None)?;
            if human && !cli.json {
                human_out = Some(query::format_why_human(&v));
            }
            v
        }
        Action::Nearby { hit_id, seconds } => query::inspect(&c, &hit_id, Some(seconds))?,
        Action::Similar {
            hit_id,
            limit,
            media,
            fields,
        } => query::similar(&c, &hit_id, limit, media.as_deref(), fields.as_deref())?,
        Action::ContactSheet {
            ids,
            out,
            cols,
            thumb,
        } => {
            let list: Vec<String> = ids
                .split(',')
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect();
            render_contact_sheet(&c, &list, &out, cols, thumb, &mut worker)?
        }
        Action::Batch { input } => run_batch(&c, &input, &mut worker, batch_source_db, &registry)?,
        Action::Serve { port } => {
            drop(c);
            http::serve(&read_dir, port)?;
            Value::Null
        }
        _ => unreachable!(),
    };
    if let Some(text) = human_out {
        return Ok((Some(text), Value::Null, 0));
    }
    Ok((None, value, 0))
}
fn main() {
    // Limit all new state, SQLite side files, and child-created files to this account.
    unsafe {
        libc::umask(0o077);
    }
    let code = match run() {
        Ok((Some(raw), _, code)) => {
            print!("{raw}");
            code
        }
        Ok((None, value, code)) => {
            println!("{value}");
            code
        }
        Err(e) => {
            let (body, code) = agent::error_json(&e.to_string());
            eprintln!("{body}");
            code
        }
    };
    std::process::exit(code)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn source_state_boundary() {
        assert!(separate(Path::new("/archive"), Path::new("/archive/cache")).is_err());
        assert!(separate(Path::new("/archive/source"), Path::new("/archive")).is_err());
        assert!(separate(Path::new("/archive"), Path::new("/archive-2")).is_ok());
    }
    #[test]
    fn new_catalog_has_fts_and_revision() {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch(include_str!("schema.sql")).unwrap();
        assert_eq!(scalar(&c, "PRAGMA user_version").unwrap(), 4);
        assert_eq!(scalar(&c, "SELECT n FROM revision").unwrap(), 0);
        assert_eq!(scalar(&c, "SELECT count(*) FROM words").unwrap(), 0);
        assert_eq!(scalar(&c, "SELECT count(*) FROM observations").unwrap(), 0);
        assert_eq!(
            scalar(&c, "SELECT count(*) FROM asset_attributes").unwrap(),
            0
        );
        assert_eq!(
            scalar(&c, "SELECT count(*) FROM plugin_records").unwrap(),
            0
        );
        assert_eq!(scalar(&c, "SELECT count(*) FROM runtime_logs").unwrap(), 0);
    }
    #[test]
    fn migrates_v1_catalog_to_v2_and_v3() {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch(
            "CREATE TABLE sources(alias TEXT PRIMARY KEY,root TEXT UNIQUE NOT NULL,device TEXT NOT NULL,running INTEGER NOT NULL,last_complete TEXT,report TEXT);
             CREATE TABLE assets(hash TEXT PRIMARY KEY,media TEXT,policy TEXT,captured TEXT,lat REAL,lon REAL);
             CREATE TABLE files(alias TEXT REFERENCES sources,path TEXT,stamp TEXT,hash TEXT,error TEXT,generation INTEGER,present INTEGER,PRIMARY KEY(alias,path));
             CREATE TABLE segments(id INTEGER PRIMARY KEY,hash TEXT REFERENCES assets,hit TEXT UNIQUE,locator TEXT,kinds TEXT,method TEXT,evidence TEXT,vector BLOB);
             CREATE VIRTUAL TABLE words USING fts5(body);
             CREATE TABLE revision(n INTEGER); INSERT INTO revision VALUES (3);
             INSERT INTO sources VALUES('fam','/tmp/src','1:2',0,NULL,'{}');
             INSERT INTO assets VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','photo','extract-2:true:true:5000',NULL,NULL,NULL);
             INSERT INTO files VALUES('fam','a.jpg','s','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',NULL,1,1);
             INSERT INTO files VALUES('fam','old.jpg','s','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',NULL,1,0);
             PRAGMA user_version=1;",
        )
        .unwrap();
        migrate_v1_to_v2(&c).unwrap();
        assert_eq!(scalar(&c, "PRAGMA user_version").unwrap(), 2);
        assert_eq!(
            scalar(
                &c,
                "SELECT count(*) FROM observations WHERE status='current'"
            )
            .unwrap(),
            1
        );
        assert_eq!(
            scalar(
                &c,
                "SELECT count(*) FROM observations WHERE status='historical'"
            )
            .unwrap(),
            1
        );
        assert_eq!(
            scalar(
                &c,
                "SELECT count(*) FROM asset_attributes WHERE status='populated'"
            )
            .unwrap(),
            3
        );
        migrate_v2_to_v3(&c).unwrap();
        assert_eq!(scalar(&c, "PRAGMA user_version").unwrap(), 3);
        assert_eq!(scalar(&c, "SELECT count(*) FROM runtime_logs").unwrap(), 0);
        c.execute(
            "INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector) VALUES('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','h1','{\"type\":\"image\"}','[\"receipt\"]','ocr','[]',X'0000803F')",
            [],
        )
        .unwrap();
        c.execute(
            "INSERT INTO words(rowid,body) VALUES(1,'sample ocr text')",
            [],
        )
        .unwrap();
        migrate_v3_to_v4(&c).unwrap();
        assert_eq!(scalar(&c, "PRAGMA user_version").unwrap(), 4);
        let ocr_ver: String = c
            .query_row(
                "SELECT plugin_version FROM asset_attributes WHERE attribute='ocr'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(ocr_ver, "ocr/1.0.0");
        let seg_ver: (String, String, Option<String>) = c
            .query_row(
                "SELECT plugin_id, plugin_version, vector_plugin_version FROM segments WHERE hit='h1'",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .unwrap();
        assert_eq!(
            seg_ver,
            (
                "ocr".into(),
                "ocr/1.0.0".into(),
                Some("visual_embed/1.0.0".into())
            )
        );
        assert_eq!(
            scalar(&c, "SELECT count(*) FROM plugin_records WHERE plugin_id='ocr' AND plugin_version='ocr/1.0.0'").unwrap(),
            1
        );
    }
}
