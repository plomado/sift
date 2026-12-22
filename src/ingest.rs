use super::*;
use fs2::FileExt;
use std::os::unix::fs::OpenOptionsExt;
use walkdir::WalkDir;
#[derive(clap::Args)]
pub struct Index {
    #[arg(long, default_value = "archive")]
    source: String,
    #[arg(long)]
    root: Option<PathBuf>,
    /// Shorthand for --root
    folder: Option<PathBuf>,
    #[arg(long)]
    dry_run: bool,
    #[arg(long)]
    verify: bool,
    #[arg(long)]
    ocr: bool,
    #[arg(long)]
    embed: bool,
    #[arg(long,default_value_t=5000,value_parser=clap::value_parser!(u32).range(100..=3600000))]
    stride_ms: u32,
}
fn media(p: &Path) -> Option<&'static str> {
    Some(match p.extension()?.to_str()?.to_lowercase().as_str() {
        "png" | "jpg" | "jpeg" | "heic" | "heif" | "webp" => "photo",
        "mp4" | "mov" => "video",
        "pdf" | "docx" | "md" | "txt" => "document",
        _ => return None,
    })
}
fn stamp(p: &Path) -> Result<String> {
    let m = p.symlink_metadata()?;
    ensure!(m.is_file(), "source changed during scan");
    Ok(format!(
        "{}:{}:{}:{}:{}:{}:{}",
        m.dev(),
        m.ino(),
        m.len(),
        m.mtime(),
        m.mtime_nsec(),
        m.ctime(),
        m.ctime_nsec()
    ))
}
fn identity(root: &Path) -> Result<String> {
    let m = root.metadata()?;
    Ok(format!("{}:{}", m.dev(), m.ino()))
}
fn digest(path: &Path) -> Result<String> {
    let mut f = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW)
        .open(path)?;
    let mut hash = Sha256::new();
    io::copy(&mut f, &mut hash)?;
    Ok(format!("{:x}", hash.finalize()))
}
fn save(c: &Connection, hash: &str, media: &str, policy: &str, data: &Value) -> Result<()> {
    c.execute(
        "DELETE FROM words WHERE rowid IN (SELECT id FROM segments WHERE hash=?)",
        [hash],
    )?;
    c.execute("DELETE FROM segments WHERE hash=?", [hash])?;
    c.execute("INSERT INTO assets VALUES(?,?,?,?,?,?) ON CONFLICT(hash) DO UPDATE SET
    policy=excluded.policy,captured=excluded.captured,lat=excluded.lat,lon=excluded.lon,media=excluded.media",
    params![hash,media,policy,data["captured"].as_str(),data["gps"][0].as_f64(),data["gps"][1].as_f64()])?;
    for part in data["parts"].as_array().context("worker output")? {
        let loc = part["locator"].to_string();
        let id = format!("{:x}", Sha256::digest(format!("{hash}/{loc}")));
        let vector = part["vector"].as_array().map(|v| {
            v.iter()
                .flat_map(|x| (x.as_f64().unwrap() as f32).to_le_bytes())
                .collect::<Vec<_>>()
        });
        c.execute("INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector) VALUES(?,?,?,?,?,?,?)",
            params![hash,id,loc,part["kinds"].to_string(),part["method"].as_str(),part["evidence"].to_string(),vector])?;
        c.execute(
            "INSERT INTO words(rowid,body) VALUES(?,?)",
            params![c.last_insert_rowid(), part["text"].as_str()],
        )?;
    }
    Ok(())
}
pub fn index(home: &Path, opts: Index) -> Result<(Value, i32)> {
    let start = std::time::Instant::now();
    ensure!(
        opts.root.is_none() || opts.folder.is_none(),
        "invalid: specify one root"
    );
    let raw = opts
        .root
        .or(opts.folder)
        .context("invalid: supply a root")?;
    ensure!(
        !raw.is_symlink() && raw.is_dir(),
        "invalid: root must be an explicit directory"
    );
    let root = raw.canonicalize()?;
    ensure!(
        !root.ancestors().any(|p| p
            .to_string_lossy()
            .to_lowercase()
            .ends_with(".photoslibrary")),
        "refusing Photos library"
    );
    separate(home, &root)?;
    checkout_guard(&root)?;
    let alias = opts.source;
    ensure!(
        !alias.is_empty()
            && alias.len() <= 128
            && alias
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_'),
        "invalid source alias"
    );
    let device = identity(&root)?;
    let mut counts = json!({"visited":0,"supported":0,"excluded":0,"unsupported":0,"indexed":0,"unchanged":0,"duplicate":0,"failed":0});
    let mut paths = Vec::new();
    let mut walker = WalkDir::new(&root)
        .min_depth(1)
        .sort_by_file_name()
        .into_iter();
    while let Some(entry) = walker.next() {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy();
        let ty = entry.file_type();
        if name.starts_with('.')
            || name.to_lowercase().ends_with(".photoslibrary")
            || ty.is_symlink()
        {
            if ty.is_dir() {
                walker.skip_current_dir();
            }
            inc(&mut counts, "excluded");
            continue;
        }
        if ty.is_dir() {
            continue;
        }
        inc(&mut counts, "visited");
        if let Some(kind) = media(entry.path()).filter(|_| ty.is_file()) {
            inc(&mut counts, "supported");
            paths.push((entry.into_path(), kind))
        } else {
            inc(&mut counts, "unsupported");
        }
    }
    if opts.dry_run {
        return Ok((json!({"dry_run":true,"counts":counts}), 0));
    }
    ensure!(
        !paths.is_empty(),
        "empty or unavailable source, previous state preserved"
    );
    fs::create_dir_all(home)?;
    let md = home.metadata()?;
    ensure!(
        md.mode() & 0o077 == 0 && md.uid() == unsafe { libc::geteuid() },
        "private home must be owner-only (0700)"
    );
    let lock = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .custom_flags(libc::O_NOFOLLOW)
        .open(home.join("writer.lock"))?;
    lock.try_lock_exclusive()
        .context("indexer already active")?;
    let mut c = open(home, true)?;
    let root_str = root.to_str().context("non-UTF8 root")?;
    for row in c
        .prepare("SELECT alias,root,device FROM sources")?
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
            ))
        })?
    {
        let (name, other, dev) = row?;
        if name == alias {
            ensure!(
                other == root_str && dev == device,
                "source identity changed"
            );
        } else {
            separate(&root, Path::new(&other))?;
        }
    }
    let policy = format!("extract-2:{}:{}:{}", opts.ocr, opts.embed, opts.stride_ms);
    ensure!(
        scalar(&c, "SELECT count(*) FROM assets")? == 0
            || c.query_row(
                "SELECT count(*) FROM assets WHERE policy!=?",
                [&policy],
                |r| r.get::<_, i64>(0)
            )? == 0,
        "policy changed: use matching flags or a fresh --home"
    );
    if opts.embed {
        ensure!(
            std::env::var_os("SIFT_MODELS").is_some(),
            "capability_unavailable: set SIFT_MODELS"
        );
    }
    let tx = c.transaction()?;
    tx.execute("INSERT INTO sources(alias,root,device,running) VALUES(?,?,?,1) ON CONFLICT(alias) DO UPDATE SET running=1",params![alias,root_str,device])?;
    tx.execute("UPDATE revision SET n=n+1", [])?;
    let generation = scalar(&tx, "SELECT n FROM revision")?;
    tx.commit()?;
    let mut worker = None;
    let mut errors = vec![];
    for (path, kind) in paths {
        let rel = path
            .strip_prefix(&root)?
            .to_str()
            .context("non-UTF8 filename")?;
        let signature = stamp(&path)?;
        let prev: Option<(String, Option<String>)> = c
            .query_row(
                "SELECT stamp,error FROM files WHERE alias=? AND path=? AND present=1",
                params![alias, rel],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?;
        if !opts.verify && prev.as_ref().is_some_and(|p| p.0 == signature) {
            c.execute(
                "UPDATE files SET generation=? WHERE alias=? AND path=?",
                params![generation, alias, rel],
            )?;
            if let Some((_, Some(err))) = prev {
                if errors.len() < 100 {
                    errors.push(json!({"path":rel,"reason":err,"cached":true}));
                }
                inc(&mut counts, "failed")
            } else {
                inc(&mut counts, "unchanged");
            }
            continue;
        }
        let hash = digest(&path)?;
        let known = c
            .query_row("SELECT 1 FROM assets WHERE hash=?", [&hash], |_| Ok(()))
            .optional()?
            .is_some();
        let mut reason = None;
        let mut data = None;
        if known {
            inc(&mut counts, "duplicate");
        } else {
            if worker.is_none() {
                let mut w = Worker::start()?;
                w.call(json!({"probe":true,"embed":opts.embed,"ocr":opts.ocr}))?;
                worker = Some(w)
            }
            let mut r=worker.as_mut().unwrap().call(json!({"path":path,"media":kind,"ocr":opts.ocr,"embed":opts.embed,"stride":opts.stride_ms}))?;
            if let Some(err) = r["error"].as_str() {
                reason = Some(err.to_owned());
                if errors.len() < 100 {
                    errors.push(json!({"path":rel,"reason":err}));
                }
                inc(&mut counts, "failed")
            } else {
                data = Some(r["ok"].take());
                inc(&mut counts, "indexed")
            }
        }
        ensure!(
            signature == stamp(&path)?,
            "source changed while reading, retry scan"
        );
        let tx = c.transaction()?;
        if let Some(data) = data {
            save(&tx, &hash, kind, &policy, &data)?;
        }
        tx.execute(
            "INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,1)",
            params![alias, rel, signature, hash, reason, generation],
        )?;
        tx.execute("UPDATE revision SET n=n+1", [])?;
        tx.commit()?;
    }
    ensure!(device == identity(&root)?, "mount changed during scan");
    let tx = c.transaction()?;
    tx.execute(
        "UPDATE files SET present=0 WHERE alias=? AND generation!=?",
        params![alias, generation],
    )?;
    tx.execute(
        "UPDATE sources SET running=0,last_complete=datetime('now'),report=? WHERE alias=?",
        params![counts.to_string(), alias],
    )?;
    tx.execute("UPDATE revision SET n=n+1", [])?;
    tx.commit()?;
    let code = if counts["failed"] != 0 { 4 } else { 0 };
    Ok((
        json!({"counts":counts,"errors":errors,"elapsed_ms":start.elapsed().as_millis(),"policy":policy}),
        code,
    ))
}
fn inc(report: &mut Value, key: &str) {
    report[key] = json!(report[key].as_i64().unwrap() + 1)
}
