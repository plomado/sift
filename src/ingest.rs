use super::*;
use fs2::FileExt;
use std::collections::BTreeSet;
use std::os::unix::fs::OpenOptionsExt;
use walkdir::WalkDir;

pub const IMPLEMENTED_ATTRS: &[&str] = &["metadata", "native_text", "ocr", "visual_embed"];
pub const UNSUPPORTED_ATTRS: &[&str] = &["objects", "summary_plain", "summary_deep", "transcript"];

#[derive(Clone, Copy, Debug, PartialEq, Eq, clap::ValueEnum)]
pub enum SortOrder {
    Name,
    SizeDesc,
    SizeAsc,
}

impl SortOrder {
    fn as_str(self) -> &'static str {
        match self {
            SortOrder::Name => "name",
            SortOrder::SizeDesc => "size-desc",
            SortOrder::SizeAsc => "size-asc",
        }
    }
}

#[derive(clap::Args)]
pub struct Index {
    #[arg(long, default_value = "archive")]
    source: String,
    #[arg(long)]
    root: Option<PathBuf>,
    /// Shorthand for --root (or one specific regular file)
    folder: Option<PathBuf>,
    /// Specific regular file to index (repeatable; sets partial non-pruning scan)
    #[arg(long = "file")]
    files: Vec<PathBuf>,
    #[arg(long)]
    dry_run: bool,
    #[arg(long)]
    verify: bool,
    #[arg(long)]
    ocr: bool,
    #[arg(long)]
    embed: bool,
    /// Selectable attributes CSV (implemented: metadata,native_text,ocr,visual_embed)
    #[arg(long)]
    attributes: Option<String>,
    /// Minimum file size (bytes or K/M/G/KiB/MiB/GiB/KB/MB/GB; sets partial non-pruning scan)
    #[arg(long)]
    min_size: Option<String>,
    /// Traversal order for eligible files
    #[arg(long, value_enum, default_value_t = SortOrder::Name)]
    sort: SortOrder,
    /// Maximum new or changed files to process in this pass (sets partial non-pruning scan)
    #[arg(long, value_parser = clap::value_parser!(u64).range(1..=1_000_000))]
    max_files: Option<u64>,
    /// Preserve previously indexed entries not visited in this pass (sets partial scan)
    #[arg(long)]
    no_prune: bool,
    /// Allow --home to be a dedicated proper subdirectory strictly inside --root (requires --storage staged)
    #[arg(long)]
    allow_home_in_root: bool,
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

pub fn parse_min_size(raw: &str) -> Result<u64> {
    let s = raw.trim();
    ensure!(
        !s.is_empty() && !s.starts_with('-'),
        "invalid min_size: expected positive integer with optional K/M/G/KB/MB/GB/KiB/MiB/GiB suffix"
    );
    let split = s.find(|c: char| !c.is_ascii_digit()).unwrap_or(s.len());
    let (num_part, unit_part) = s.split_at(split);
    ensure!(
        !num_part.is_empty(),
        "invalid min_size: missing numeric value"
    );
    let n: u64 = num_part
        .parse()
        .context("invalid min_size: integer overflow or malformed number")?;
    let mult: u64 = match unit_part.trim().to_ascii_lowercase().as_str() {
        "" | "b" => 1,
        "k" | "kib" => 1024,
        "m" | "mib" => 1024 * 1024,
        "g" | "gib" => 1024 * 1024 * 1024,
        "kb" => 1_000,
        "mb" => 1_000_000,
        "gb" => 1_000_000_000,
        other => bail!("invalid min_size unit: '{other}'"),
    };
    let bytes = n
        .checked_mul(mult)
        .context("invalid min_size: byte size overflow")?;
    ensure!(bytes > 0, "invalid min_size: must be greater than 0");
    Ok(bytes)
}

pub fn parse_attributes(opts: &Index) -> Result<BTreeSet<String>> {
    let mut attrs = BTreeSet::new();
    if let Some(spec) = &opts.attributes {
        for raw in spec.split(',') {
            let name = raw.trim().to_ascii_lowercase();
            ensure!(!name.is_empty(), "invalid attribute: empty name");
            let normalized = match name.as_str() {
                "visual" | "embed" => "visual_embed",
                other => other,
            };
            if UNSUPPORTED_ATTRS.contains(&normalized) {
                bail!(
                    "capability_unavailable: attribute '{normalized}' is not implemented in this local preview (implemented: {}; planned/unsupported: {})",
                    IMPLEMENTED_ATTRS.join(","),
                    UNSUPPORTED_ATTRS.join(",")
                );
            }
            ensure!(
                IMPLEMENTED_ATTRS.contains(&normalized),
                "invalid attribute: '{name}' (implemented: {}; planned/unsupported: {})",
                IMPLEMENTED_ATTRS.join(","),
                UNSUPPORTED_ATTRS.join(",")
            );
            attrs.insert(normalized.to_string());
        }
        attrs.insert("metadata".to_string());
    } else {
        attrs.insert("metadata".to_string());
        attrs.insert("native_text".to_string());
    }
    if opts.ocr {
        attrs.insert("ocr".to_string());
    }
    if opts.embed {
        attrs.insert("visual_embed".to_string());
    }
    Ok(attrs)
}

fn check_no_photoslibrary(path: &Path) -> Result<()> {
    ensure!(
        !path.ancestors().any(|p| p
            .to_string_lossy()
            .to_lowercase()
            .ends_with(".photoslibrary")),
        "refusing Photos library"
    );
    Ok(())
}

fn common_ancestor(paths: &[PathBuf]) -> Result<PathBuf> {
    let first = paths[0]
        .parent()
        .context("invalid: file has no parent directory")?;
    let mut acc: Vec<_> = first.components().collect();
    for p in &paths[1..] {
        let parent = p
            .parent()
            .context("invalid: file has no parent directory")?;
        let comps: Vec<_> = parent.components().collect();
        let n = acc
            .iter()
            .zip(comps.iter())
            .take_while(|(a, b)| a == b)
            .count();
        acc.truncate(n);
    }
    let out: PathBuf = acc.into_iter().collect();
    ensure!(
        out.is_dir(),
        "invalid: could not determine common root directory for --file inputs"
    );
    Ok(out)
}

fn save(
    c: &Connection,
    hash: &str,
    media: &str,
    policy: &str,
    data: &Value,
    attrs: &BTreeSet<String>,
) -> Result<()> {
    c.execute(
        "DELETE FROM words WHERE rowid IN (SELECT id FROM segments WHERE hash=?)",
        [hash],
    )?;
    c.execute("DELETE FROM segments WHERE hash=?", [hash])?;
    c.execute(
        "INSERT INTO assets VALUES(?,?,?,?,?,?) ON CONFLICT(hash) DO UPDATE SET
        policy=excluded.policy,captured=excluded.captured,lat=excluded.lat,lon=excluded.lon,media=excluded.media",
        params![
            hash,
            media,
            policy,
            data["captured"].as_str(),
            data["gps"][0].as_f64(),
            data["gps"][1].as_f64()
        ],
    )?;
    for part in data["parts"].as_array().context("worker output")? {
        let loc = part["locator"].to_string();
        let id = format!("{:x}", Sha256::digest(format!("{hash}/{loc}")));
        let vector = part["vector"].as_array().map(|v| {
            v.iter()
                .flat_map(|x| (x.as_f64().unwrap() as f32).to_le_bytes())
                .collect::<Vec<_>>()
        });
        c.execute(
            "INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector) VALUES(?,?,?,?,?,?,?)",
            params![
                hash,
                id,
                loc,
                part["kinds"].to_string(),
                part["method"].as_str(),
                part["evidence"].to_string(),
                vector
            ],
        )?;
        c.execute(
            "INSERT INTO words(rowid,body) VALUES(?,?)",
            params![c.last_insert_rowid(), part["text"].as_str()],
        )?;
    }
    let now = storage::now_iso();
    for attr in attrs {
        let (status, extractor): (&str, &str) = match attr.as_str() {
            "metadata" => ("populated", "metadata-1"),
            "native_text" => {
                if media == "document" {
                    ("populated", "extract-2")
                } else {
                    ("not_applicable", "extract-2")
                }
            }
            "ocr" => ("populated", "tesseract-eng-1"),
            "visual_embed" => {
                if media == "photo" || media == "video" {
                    ("populated", "clip-vit-base-patch32-int8-6b7c523-pre1")
                } else {
                    ("not_applicable", "clip-vit-base-patch32-int8-6b7c523-pre1")
                }
            }
            _ => continue,
        };
        c.execute(
            "INSERT INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail)
             VALUES(?,?,?,?,?,NULL)
             ON CONFLICT(hash,attribute) DO UPDATE SET
             status=excluded.status,extractor=excluded.extractor,updated_at=excluded.updated_at,detail=excluded.detail",
            params![hash, attr, status, extractor, now],
        )?;
    }
    Ok(())
}

fn load_asset_attrs(c: &Connection, hash: &str) -> Result<BTreeSet<String>> {
    let mut st = c.prepare(
        "SELECT attribute FROM asset_attributes WHERE hash=?1 AND status IN ('populated','not_applicable')",
    )?;
    let rows = st.query_map([hash], |r| r.get::<_, String>(0))?;
    let mut out = BTreeSet::new();
    for row in rows {
        out.insert(row?);
    }
    Ok(out)
}

fn record_observation(
    c: &Connection,
    hash: &str,
    alias: &str,
    rel: &str,
    generation: i64,
    now: &str,
) -> Result<()> {
    // Any other SHA previously observed as current at this exact path becomes historical.
    c.execute(
        "UPDATE observations SET status='historical' WHERE alias=?1 AND path=?2 AND hash!=?3 AND status='current'",
        params![alias, rel, hash],
    )?;
    c.execute(
        "INSERT INTO observations(hash,alias,path,status,first_seen,last_seen,last_generation)
         VALUES(?1,?2,?3,'current',?4,?4,?5)
         ON CONFLICT(hash,alias,path) DO UPDATE SET
         status='current',last_seen=excluded.last_seen,last_generation=excluded.last_generation",
        params![hash, alias, rel, now, generation],
    )?;
    Ok(())
}

pub fn index(
    home_raw: &Path,
    home: &Path,
    opts: Index,
    storage_mode: storage::StorageMode,
    work_dir_opt: Option<&Path>,
) -> Result<(Value, i32)> {
    let start = std::time::Instant::now();
    let requested_attrs = parse_attributes(&opts)?;
    let min_size_bytes = match opts.min_size.as_deref() {
        Some(spec) => Some(parse_min_size(spec)?),
        None => None,
    };

    ensure!(
        opts.root.is_none() || opts.folder.is_none(),
        "invalid: specify one root"
    );

    // Support both folder mode and specific-file (--file or single positional file) mode.
    let mut explicit_files = opts.files.clone();
    let explicit_root = if let Some(r) = opts.root.clone() {
        Some(r)
    } else if let Some(f) = opts.folder.clone() {
        if !f.is_symlink() && f.is_file() {
            explicit_files.push(f);
            None
        } else {
            Some(f)
        }
    } else {
        None
    };

    let file_mode = !explicit_files.is_empty();
    let mut deduped_files: Vec<PathBuf> = Vec::new();
    let root = if file_mode {
        let mut seen = BTreeSet::new();
        for f in &explicit_files {
            ensure!(
                !f.is_symlink() && f.is_file(),
                "invalid: --file must be an existing regular file: {}",
                f.display()
            );
            let fc = f.canonicalize()?;
            check_no_photoslibrary(&fc)?;
            checkout_guard(&fc)?;
            if seen.insert(fc.clone()) {
                deduped_files.push(fc);
            }
        }
        let r = if let Some(er) = explicit_root {
            ensure!(
                !er.is_symlink() && er.is_dir(),
                "invalid: root must be an explicit directory"
            );
            let rc = er.canonicalize()?;
            for fc in &deduped_files {
                ensure!(
                    fc.starts_with(&rc),
                    "invalid: --file {} is outside --root {}",
                    fc.display(),
                    rc.display()
                );
            }
            rc
        } else {
            common_ancestor(&deduped_files)?
        };
        r
    } else {
        let raw = explicit_root.context("invalid: supply a root directory or --file")?;
        ensure!(
            !raw.is_symlink() && raw.is_dir(),
            "invalid: root must be an explicit directory"
        );
        raw.canonicalize()?
    };

    check_no_photoslibrary(&root)?;
    checkout_guard(&root)?;
    storage::validate_home_for_index(home_raw, home, &root, storage_mode, opts.allow_home_in_root)?;
    if opts.allow_home_in_root {
        for fc in &deduped_files {
            ensure!(
                !fc.starts_with(home),
                "invalid: --file cannot point inside catalog home"
            );
        }
    }

    let alias = opts.source;
    ensure!(
        !alias.is_empty()
            && alias.len() <= 128
            && alias
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_'),
        "invalid source alias"
    );

    let is_partial =
        min_size_bytes.is_some() || opts.max_files.is_some() || opts.no_prune || file_mode;
    let device = identity(&root)?;
    let mut counts = json!({
        "visited": 0,
        "supported": 0,
        "excluded": 0,
        "unsupported": 0,
        "indexed": 0,
        "unchanged": 0,
        "duplicate": 0,
        "failed": 0
    });
    let mut filtered_out: i64 = 0;
    let mut paths: Vec<(PathBuf, &'static str, u64)> = Vec::new();

    if file_mode {
        for fc in deduped_files {
            inc(&mut counts, "visited");
            if let Some(kind) = media(&fc) {
                let sz = fc.metadata()?.len();
                inc(&mut counts, "supported");
                if min_size_bytes.is_some_and(|m| sz < m) {
                    filtered_out += 1;
                } else {
                    paths.push((fc, kind, sz));
                }
            } else {
                inc(&mut counts, "unsupported");
            }
        }
    } else {
        let mut walker = WalkDir::new(&root)
            .min_depth(1)
            .sort_by_file_name()
            .into_iter();
        while let Some(entry) = walker.next() {
            let entry = entry?;
            let name = entry.file_name().to_string_lossy();
            let ty = entry.file_type();
            if (opts.allow_home_in_root && entry.path() == home)
                || name.starts_with('.')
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
                let sz = entry.metadata()?.len();
                inc(&mut counts, "supported");
                if min_size_bytes.is_some_and(|m| sz < m) {
                    filtered_out += 1;
                } else {
                    paths.push((entry.into_path(), kind, sz));
                }
            } else {
                inc(&mut counts, "unsupported");
            }
        }
    }

    match opts.sort {
        SortOrder::Name => {
            paths.sort_by(|a, b| a.0.cmp(&b.0));
        }
        SortOrder::SizeDesc => {
            paths.sort_by(|a, b| b.2.cmp(&a.2).then_with(|| a.0.cmp(&b.0)));
        }
        SortOrder::SizeAsc => {
            paths.sort_by(|a, b| a.2.cmp(&b.2).then_with(|| a.0.cmp(&b.0)));
        }
    }

    let attr_list: Vec<String> = requested_attrs.iter().cloned().collect();
    if opts.dry_run {
        let selected_count = opts
            .max_files
            .map(|m| paths.len().min(m as usize))
            .unwrap_or(paths.len());
        let deferred = paths.len().saturating_sub(selected_count);
        if is_partial {
            counts["filtered_out"] = json!(filtered_out);
            counts["deferred"] = json!(deferred);
            counts["partial"] = json!(1);
        }
        let preview: Vec<Value> = paths
            .iter()
            .take(selected_count.min(50))
            .filter_map(|(p, kind, sz)| {
                p.strip_prefix(&root)
                    .ok()
                    .and_then(|rel| rel.to_str())
                    .map(|rel| json!({"path": rel, "bytes": sz, "media": kind}))
            })
            .collect();
        return Ok((
            json!({
                "dry_run": true,
                "counts": counts,
                "partial": is_partial,
                "sort": opts.sort.as_str(),
                "min_size_bytes": min_size_bytes,
                "max_files": opts.max_files,
                "attributes": attr_list,
                "storage": if storage_mode == storage::StorageMode::Staged { "staged" } else { "local" },
                "selected_preview": preview
            }),
            0,
        ));
    }

    ensure!(
        !paths.is_empty() || filtered_out > 0,
        "empty or unavailable source, previous state preserved"
    );
    if requested_attrs.contains("visual_embed") {
        ensure!(
            std::env::var_os("SIFT_MODELS").is_some(),
            "capability_unavailable: set SIFT_MODELS"
        );
    }

    let mut warnings: Vec<&'static str> = Vec::new();
    let mut _local_lock = None;
    let mut staged_session = None;
    let db_dir = if storage_mode == storage::StorageMode::Staged {
        let work_dir = storage::resolve_work_dir(home, work_dir_opt, Some(&root))?;
        let sess = storage::prepare_staged_write(home, &work_dir)?;
        if sess.non_0700_warning {
            warnings.push("shared_home_non_0700_rely_on_share_acls");
        }
        let dir = sess.work_dir.clone();
        staged_session = Some(sess);
        dir
    } else {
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
        _local_lock = Some(lock);
        home.to_path_buf()
    };

    let mut c = open(&db_dir, true)?;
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

    let policy = format!(
        "extract-2:{}:{}:{}",
        requested_attrs.contains("ocr"),
        requested_attrs.contains("visual_embed"),
        opts.stride_ms
    );

    let tx = c.transaction()?;
    tx.execute(
        "INSERT INTO sources(alias,root,device,running) VALUES(?,?,?,1) ON CONFLICT(alias) DO UPDATE SET running=1",
        params![alias, root_str, device],
    )?;
    tx.execute("UPDATE revision SET n=n+1", [])?;
    let generation = scalar(&tx, "SELECT n FROM revision")?;
    tx.commit()?;

    let mut worker: Option<Worker> = None;
    let mut errors = vec![];
    let mut processed_new: u64 = 0;
    let mut deferred: i64 = 0;
    let now = storage::now_iso();

    for (path, kind, _sz) in paths {
        let rel = path
            .strip_prefix(&root)?
            .to_str()
            .context("non-UTF8 filename")?;
        let signature = stamp(&path)?;
        let prev: Option<(String, Option<String>, Option<String>)> = c
            .query_row(
                "SELECT stamp,error,hash FROM files WHERE alias=? AND path=? AND present=1",
                params![alias, rel],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .optional()?;

        if !opts.verify {
            if let Some((prev_stamp, prev_err, prev_hash)) = prev.as_ref() {
                if prev_stamp == &signature {
                    let attrs_complete = match prev_hash {
                        Some(h) if prev_err.is_none() => {
                            let existing = load_asset_attrs(&c, h)?;
                            requested_attrs.is_subset(&existing)
                        }
                        _ => true,
                    };
                    if attrs_complete {
                        let tx = c.transaction()?;
                        tx.execute(
                            "UPDATE files SET generation=? WHERE alias=? AND path=?",
                            params![generation, alias, rel],
                        )?;
                        if let Some(h) = prev_hash {
                            record_observation(&tx, h, &alias, rel, generation, &now)?;
                        }
                        tx.commit()?;
                        if let Some(err) = prev_err {
                            if errors.len() < 100 {
                                errors.push(json!({"path":rel,"reason":err,"cached":true}));
                            }
                            inc(&mut counts, "failed");
                        } else {
                            inc(&mut counts, "unchanged");
                        }
                        continue;
                    }
                }
            }
        }

        if opts.max_files.is_some_and(|cap| processed_new >= cap) {
            deferred += 1;
            continue;
        }
        processed_new += 1;

        let hash = digest(&path)?;
        let existing_asset: Option<String> = c
            .query_row("SELECT policy FROM assets WHERE hash=?", [&hash], |r| {
                r.get(0)
            })
            .optional()?;
        let existing_attrs = if existing_asset.is_some() {
            load_asset_attrs(&c, &hash)?
        } else {
            BTreeSet::new()
        };
        let needs_extract = existing_asset.is_none() || !requested_attrs.is_subset(&existing_attrs);

        let mut reason = None;
        let mut data = None;
        let mut eff_attrs = existing_attrs.clone();
        if !needs_extract {
            inc(&mut counts, "duplicate");
        } else {
            for a in &requested_attrs {
                eff_attrs.insert(a.clone());
            }
            let use_ocr = eff_attrs.contains("ocr");
            let use_embed = eff_attrs.contains("visual_embed");
            let use_native = eff_attrs.contains("native_text");
            if let Some(w) = &mut worker {
                w.call(json!({"probe":true,"embed":use_embed,"ocr":use_ocr}))?;
            } else {
                let mut w = Worker::start()?;
                w.call(json!({"probe":true,"embed":use_embed,"ocr":use_ocr}))?;
                worker = Some(w);
            }
            let mut r = worker.as_mut().unwrap().call(json!({
                "path": path,
                "media": kind,
                "ocr": use_ocr,
                "embed": use_embed,
                "native_text": use_native,
                "stride": opts.stride_ms
            }))?;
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
        let eff_policy = format!(
            "extract-2:{}:{}:{}",
            eff_attrs.contains("ocr"),
            eff_attrs.contains("visual_embed"),
            opts.stride_ms
        );
        let tx = c.transaction()?;
        let is_enrichment_failure = existing_asset.is_some() && reason.is_some();
        if let Some(data) = data {
            save(&tx, &hash, kind, &eff_policy, &data, &eff_attrs)?;
        }
        if is_enrichment_failure {
            // Preserve existing valid search visibility when adding optional attributes fails.
            let err_msg = reason.as_deref().unwrap_or("enrichment_failed");
            for attr in &requested_attrs {
                if !existing_attrs.contains(attr) {
                    tx.execute(
                        "INSERT INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail)
                         VALUES(?,?,'failed','extract-2',?,?)
                         ON CONFLICT(hash,attribute) DO UPDATE SET
                         status='failed',updated_at=excluded.updated_at,detail=excluded.detail",
                        params![hash, attr, now, err_msg],
                    )?;
                }
            }
            tx.execute(
                "INSERT OR REPLACE INTO files VALUES(?,?,?,?,NULL,?,1)",
                params![alias, rel, signature, hash, generation],
            )?;
        } else {
            tx.execute(
                "INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,1)",
                params![alias, rel, signature, hash, reason, generation],
            )?;
        }
        record_observation(&tx, &hash, &alias, rel, generation, &now)?;
        tx.execute("UPDATE revision SET n=n+1", [])?;
        tx.commit()?;
    }

    ensure!(device == identity(&root)?, "mount changed during scan");
    if is_partial {
        counts["filtered_out"] = json!(filtered_out);
        counts["deferred"] = json!(deferred);
        counts["partial"] = json!(1);
    }
    let tx = c.transaction()?;
    if !is_partial {
        tx.execute(
            "UPDATE files SET present=0 WHERE alias=? AND generation!=?",
            params![alias, generation],
        )?;
        tx.execute(
            "UPDATE observations SET status='historical' WHERE alias=? AND last_generation!=? AND status='current'",
            params![alias, generation],
        )?;
        tx.execute(
            "UPDATE sources SET running=0,last_complete=datetime('now'),report=? WHERE alias=?",
            params![counts.to_string(), alias],
        )?;
    } else {
        tx.execute(
            "UPDATE sources SET running=0,report=? WHERE alias=?",
            params![counts.to_string(), alias],
        )?;
    }
    tx.execute("UPDATE revision SET n=n+1", [])?;
    tx.commit()?;

    let mut out = json!({
        "counts": counts,
        "errors": errors,
        "elapsed_ms": start.elapsed().as_millis(),
        "policy": policy
    });
    if let Some(sess) = staged_session {
        let manifest = storage::publish_staged_write(sess, c)?;
        out["storage"] = json!("staged");
        out["manifest"] = manifest;
        out["warnings"] = json!(warnings);
        out["attributes"] = json!(attr_list);
        out["partial"] = json!(is_partial);
    } else if is_partial || opts.attributes.is_some() {
        out["storage"] = json!("local");
        out["attributes"] = json!(attr_list);
        out["partial"] = json!(is_partial);
        if !warnings.is_empty() {
            out["warnings"] = json!(warnings);
        }
    }

    let code = if counts["failed"] != 0 { 4 } else { 0 };
    Ok((out, code))
}

fn inc(report: &mut Value, key: &str) {
    report[key] = json!(report[key].as_i64().unwrap() + 1)
}
