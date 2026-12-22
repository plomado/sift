use super::*;
use fs2::FileExt;
use std::collections::{BTreeMap, BTreeSet};
use std::os::unix::fs::OpenOptionsExt;
use walkdir::WalkDir;

pub const IMPLEMENTED_ATTRS: &[&str] = &["metadata", "native_text", "ocr", "visual_embed"];
pub const UNSUPPORTED_ATTRS: &[&str] = &["objects", "summary_plain", "summary_deep", "transcript"];
pub const ATTR_SCOPES: &[&str] = &["photo", "video", "document", "pdf", "docx", "txt", "md"];

pub fn file_subtype(path: &Path, media: &str) -> &'static str {
    if media == "photo" {
        return "photo";
    }
    if media == "video" {
        return "video";
    }
    match path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .as_deref()
    {
        Some("pdf") => "pdf",
        Some("docx") => "docx",
        Some("md") => "md",
        _ => "txt",
    }
}

pub fn is_applicable(attr: &str, media: &str, subtype: &str) -> bool {
    match attr {
        "metadata" => true,
        "native_text" => media == "document",
        "ocr" => matches!(subtype, "photo" | "video" | "pdf"),
        "visual_embed" => matches!(media, "photo" | "video"),
        _ => false,
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AttributePlan {
    pub sha_only: bool,
    pub global: BTreeSet<String>,
    pub scoped: BTreeMap<String, BTreeSet<String>>,
}

impl AttributePlan {
    pub fn resolve_for(&self, media: &str, subtype: &str) -> (BTreeSet<String>, BTreeSet<String>) {
        if self.sha_only {
            return (BTreeSet::new(), BTreeSet::new());
        }
        let mut selected = self.global.clone();
        if let Some(s) = self.scoped.get(media) {
            selected.extend(s.iter().cloned());
        }
        if subtype != media {
            if let Some(s) = self.scoped.get(subtype) {
                selected.extend(s.iter().cloned());
            }
        }
        let mut applicable = BTreeSet::new();
        let mut not_applicable = BTreeSet::new();
        for attr in selected {
            if is_applicable(&attr, media, subtype) {
                applicable.insert(attr);
            } else {
                not_applicable.insert(attr);
            }
        }
        if !applicable.is_empty() {
            applicable.insert("metadata".to_string());
        }
        (applicable, not_applicable)
    }

    pub fn spec_summary(&self) -> Vec<String> {
        if self.sha_only {
            return vec!["none".to_string()];
        }
        let mut out: Vec<String> = self.global.iter().cloned().collect();
        for (scope, attrs) in &self.scoped {
            for attr in attrs {
                out.push(format!("{scope}:{attr}"));
            }
        }
        out
    }
}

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
    /// Selectable attributes CSV (none for SHA+location only; or metadata,native_text,ocr,visual_embed; optional <type>:<attr>)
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
    /// Record verbose debug events (skips, deferrals, worker probes) in the in-DB runtime_logs table
    #[arg(long)]
    debug: bool,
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

pub fn parse_attribute_plan(opts: &Index) -> Result<AttributePlan> {
    let mut global = BTreeSet::new();
    let mut scoped: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut saw_none = false;
    if let Some(spec) = &opts.attributes {
        let tokens: Vec<&str> = spec.split(',').collect();
        for raw in &tokens {
            let entry = raw.trim().to_ascii_lowercase();
            ensure!(!entry.is_empty(), "invalid attribute: empty name");
            if entry == "none" {
                saw_none = true;
                continue;
            }
            let (scope_opt, raw_attr) = match entry.split_once(':') {
                Some((s, a)) => (Some(s.trim()), a.trim()),
                None => (None, entry.as_str()),
            };
            ensure!(!raw_attr.is_empty(), "invalid attribute: empty name");
            ensure!(
                raw_attr != "none",
                "invalid attribute: 'none' cannot be scoped or combined with other attributes"
            );
            if let Some(scope) = scope_opt {
                ensure!(
                    ATTR_SCOPES.contains(&scope),
                    "invalid attribute scope: '{scope}' (allowed: {})",
                    ATTR_SCOPES.join(",")
                );
            }
            let normalized = match raw_attr {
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
                "invalid attribute: '{raw_attr}' (implemented: {}; planned/unsupported: {})",
                IMPLEMENTED_ATTRS.join(","),
                UNSUPPORTED_ATTRS.join(",")
            );
            if let Some(scope) = scope_opt {
                scoped
                    .entry(scope.to_string())
                    .or_default()
                    .insert(normalized.to_string());
            } else {
                global.insert(normalized.to_string());
            }
        }
        if saw_none {
            ensure!(
                global.is_empty() && scoped.is_empty() && !opts.ocr && !opts.embed,
                "invalid attribute: 'none' cannot be combined with other attributes, --ocr, or --embed"
            );
            return Ok(AttributePlan {
                sha_only: true,
                global,
                scoped,
            });
        }
    } else {
        global.insert("metadata".to_string());
        global.insert("native_text".to_string());
    }
    if opts.ocr {
        global.insert("ocr".to_string());
    }
    if opts.embed {
        global.insert("visual_embed".to_string());
    }
    Ok(AttributePlan {
        sha_only: false,
        global,
        scoped,
    })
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

fn load_asset_populated_attrs(c: &Connection, hash: &str) -> Result<BTreeSet<String>> {
    let mut st =
        c.prepare("SELECT attribute FROM asset_attributes WHERE hash=?1 AND status='populated'")?;
    let rows = st.query_map([hash], |r| r.get::<_, String>(0))?;
    let mut out = BTreeSet::new();
    for row in rows {
        out.insert(row?);
    }
    Ok(out)
}

fn record_na_attrs(
    c: &Connection,
    hash: &str,
    na_attrs: &BTreeSet<String>,
    subtype: &str,
    now: &str,
) -> Result<()> {
    let detail = format!("not applicable to {subtype}");
    for attr in na_attrs {
        let extractor = match attr.as_str() {
            "native_text" => "extract-2",
            "ocr" => "tesseract-eng-1",
            "visual_embed" => "clip-vit-base-patch32-int8-6b7c523-pre1",
            _ => "metadata-1",
        };
        c.execute(
            "INSERT OR IGNORE INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail)
             VALUES(?,?,'not_applicable',?,?,?)",
            params![hash, attr, extractor, now, detail],
        )?;
    }
    Ok(())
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
    let plan = parse_attribute_plan(&opts)?;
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

    let attr_spec_list = plan.spec_summary();
    let attr_list: Vec<String> = if plan.sha_only {
        Vec::new()
    } else {
        let mut s = plan.global.clone();
        for v in plan.scoped.values() {
            s.extend(v.iter().cloned());
        }
        s.into_iter().collect()
    };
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
                let subtype = file_subtype(p, kind);
                let (app, na) = plan.resolve_for(kind, subtype);
                p.strip_prefix(&root)
                    .ok()
                    .and_then(|rel| rel.to_str())
                    .map(|rel| {
                        json!({
                            "path": rel,
                            "bytes": sz,
                            "media": kind,
                            "subtype": subtype,
                            "sha_only": app.is_empty(),
                            "applicable_attributes": app.into_iter().collect::<Vec<_>>(),
                            "not_applicable_attributes": na.into_iter().collect::<Vec<_>>()
                        })
                    })
            })
            .collect();
        return Ok((
            json!({
                "dry_run": true,
                "counts": counts,
                "partial": is_partial,
                "sha_only": plan.sha_only,
                "sort": opts.sort.as_str(),
                "min_size_bytes": min_size_bytes,
                "max_files": opts.max_files,
                "attributes": attr_list,
                "attributes_spec": attr_spec_list,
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

    let policy = if plan.sha_only {
        "sha-only".to_string()
    } else {
        format!(
            "extract-2:{}:{}:{}",
            plan.global.contains("ocr") || plan.scoped.values().any(|s| s.contains("ocr")),
            plan.global.contains("visual_embed")
                || plan.scoped.values().any(|s| s.contains("visual_embed")),
            opts.stride_ms
        )
    };

    let run_id = new_run_id();
    let storage_label = if storage_mode == storage::StorageMode::Staged {
        "staged"
    } else {
        "local"
    };
    let tx = c.transaction()?;
    tx.execute(
        "INSERT INTO sources(alias,root,device,running) VALUES(?,?,?,1) ON CONFLICT(alias) DO UPDATE SET running=1",
        params![alias, root_str, device],
    )?;
    tx.execute("UPDATE revision SET n=n+1", [])?;
    let generation = scalar(&tx, "SELECT n FROM revision")?;
    log_event(
        &tx,
        &run_id,
        "info",
        "start",
        Some(&alias),
        None,
        None,
        "index run started",
        Some(json!({
            "storage": storage_label,
            "partial": is_partial,
            "sha_only": plan.sha_only,
            "debug": opts.debug,
            "sort": opts.sort.as_str(),
            "min_size_bytes": min_size_bytes,
            "max_files": opts.max_files,
            "attributes_spec": attr_spec_list,
            "generation": generation
        })),
    )?;
    if warnings.contains(&"shared_home_non_0700_rely_on_share_acls") {
        log_event(
            &tx,
            &run_id,
            "warn",
            "storage",
            Some(&alias),
            None,
            None,
            "shared_home_non_0700_rely_on_share_acls",
            Some(json!({"storage": storage_label})),
        )?;
    }
    log_event(
        &tx,
        &run_id,
        "info",
        "walk",
        Some(&alias),
        None,
        None,
        "source scan prepared",
        Some(json!({
            "visited": counts["visited"],
            "supported": counts["supported"],
            "excluded": counts["excluded"],
            "unsupported": counts["unsupported"],
            "filtered_out": filtered_out,
            "selected": paths.len()
        })),
    )?;
    tx.commit()?;

    let mut worker: Option<Worker> = None;
    let mut probed_ocr = false;
    let mut probed_embed = false;
    let mut errors = vec![];
    let mut processed_new: u64 = 0;
    let mut deferred: i64 = 0;
    let now = storage::now_iso();

    for (path, kind, sz) in paths {
        let subtype = file_subtype(&path, kind);
        let (req_applicable, req_na) = plan.resolve_for(kind, subtype);
        let mut req_all = req_applicable.clone();
        req_all.extend(req_na.iter().cloned());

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
                            req_all.is_subset(&existing)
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
                        if opts.debug {
                            let skip_reason = if prev_err.is_some() {
                                "cached_failure"
                            } else {
                                "unchanged"
                            };
                            log_event(
                                &tx,
                                &run_id,
                                "debug",
                                "file_skip",
                                Some(&alias),
                                Some(rel),
                                prev_hash.as_deref(),
                                "file skipped",
                                Some(json!({
                                    "reason": skip_reason,
                                    "bytes": sz,
                                    "media": kind,
                                    "subtype": subtype
                                })),
                            )?;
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
            if opts.debug {
                log_event(
                    &c,
                    &run_id,
                    "debug",
                    "file_deferred",
                    Some(&alias),
                    Some(rel),
                    None,
                    "file deferred by max_files",
                    Some(json!({
                        "bytes": sz,
                        "media": kind,
                        "subtype": subtype
                    })),
                )?;
            }
            continue;
        }
        processed_new += 1;

        let hash = digest(&path)?;
        let existing_asset: Option<String> = c
            .query_row("SELECT policy FROM assets WHERE hash=?", [&hash], |r| {
                r.get(0)
            })
            .optional()?;
        let existing_settled = if existing_asset.is_some() {
            load_asset_attrs(&c, &hash)?
        } else {
            BTreeSet::new()
        };
        let existing_populated = if existing_asset.is_some() {
            load_asset_populated_attrs(&c, &hash)?
        } else {
            BTreeSet::new()
        };
        let same_path_prev = prev
            .as_ref()
            .and_then(|(_, _, h)| h.as_deref())
            .is_some_and(|h| h == hash);
        let preserved_prev_err = if existing_asset.is_none() && req_applicable.is_empty() {
            prev.as_ref().and_then(|(_, e, _)| e.clone())
        } else {
            None
        };
        let incompatible_existing = existing_asset.is_some()
            && existing_populated
                .iter()
                .any(|a| !is_applicable(a, kind, subtype));
        let needs_extract = !req_applicable.is_empty()
            && !incompatible_existing
            && (existing_asset.is_none() || !req_applicable.is_subset(&existing_settled));

        let mut reason = None;
        let mut data = None;
        let mut eff_attrs = existing_populated.clone();
        if !needs_extract {
            if let Some(err) = &preserved_prev_err {
                if errors.len() < 100 {
                    errors.push(json!({"path":rel,"reason":err,"cached":true}));
                }
                inc(&mut counts, "failed");
            } else if existing_asset.is_none() {
                inc(&mut counts, "indexed");
            } else if same_path_prev {
                inc(&mut counts, "unchanged");
            } else {
                inc(&mut counts, "duplicate");
            }
        } else {
            for a in &req_applicable {
                eff_attrs.insert(a.clone());
            }
            let use_ocr = eff_attrs.contains("ocr") && is_applicable("ocr", kind, subtype);
            let use_embed =
                eff_attrs.contains("visual_embed") && is_applicable("visual_embed", kind, subtype);
            let use_native =
                eff_attrs.contains("native_text") && is_applicable("native_text", kind, subtype);
            if use_embed {
                ensure!(
                    std::env::var_os("SIFT_MODELS").is_some(),
                    "capability_unavailable: set SIFT_MODELS"
                );
            }
            if let Some(w) = &mut worker {
                if (use_ocr && !probed_ocr) || (use_embed && !probed_embed) {
                    w.call(json!({"probe":true,"embed":use_embed,"ocr":use_ocr}))?;
                    probed_ocr |= use_ocr;
                    probed_embed |= use_embed;
                    if opts.debug {
                        log_event(
                            &c,
                            &run_id,
                            "debug",
                            "worker_probe",
                            Some(&alias),
                            Some(rel),
                            Some(&hash),
                            "python worker capabilities probed",
                            Some(json!({"ocr": use_ocr, "embed": use_embed, "reused": true})),
                        )?;
                    }
                }
            } else {
                let mut w = Worker::start()?;
                w.call(json!({"probe":true,"embed":use_embed,"ocr":use_ocr}))?;
                probed_ocr = use_ocr;
                probed_embed = use_embed;
                if opts.debug {
                    log_event(
                        &c,
                        &run_id,
                        "debug",
                        "worker_probe",
                        Some(&alias),
                        Some(rel),
                        Some(&hash),
                        "python worker started and probed",
                        Some(json!({"ocr": use_ocr, "embed": use_embed, "reused": false})),
                    )?;
                }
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
        let eff_policy = if needs_extract {
            format!(
                "extract-2:{}:{}:{}",
                eff_attrs.contains("ocr"),
                eff_attrs.contains("visual_embed"),
                opts.stride_ms
            )
        } else {
            "sha-only".to_string()
        };
        let tx = c.transaction()?;
        let is_enrichment_failure = existing_asset.is_some() && reason.is_some();
        if let Some(data) = data {
            save(&tx, &hash, kind, &eff_policy, &data, &eff_attrs)?;
            record_na_attrs(&tx, &hash, &req_na, subtype, &now)?;
        } else if !needs_extract {
            if existing_asset.is_none() {
                tx.execute(
                    "INSERT INTO assets(hash,media,policy,captured,lat,lon) VALUES(?,?,'sha-only',NULL,NULL,NULL)",
                    params![hash, kind],
                )?;
            }
            record_na_attrs(&tx, &hash, &req_na, subtype, &now)?;
        }
        if is_enrichment_failure {
            // Preserve existing valid search visibility when adding optional attributes fails.
            let err_msg = reason.as_deref().unwrap_or("enrichment_failed");
            for attr in &req_applicable {
                if !existing_settled.contains(attr) {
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
                params![
                    alias,
                    rel,
                    signature,
                    hash,
                    reason.as_deref().or(preserved_prev_err.as_deref()),
                    generation
                ],
            )?;
        }
        record_observation(&tx, &hash, &alias, rel, generation, &now)?;
        if let Some(err) = reason.as_deref().or(preserved_prev_err.as_deref()) {
            log_event(
                &tx,
                &run_id,
                "error",
                "file_failed",
                Some(&alias),
                Some(rel),
                Some(&hash),
                if preserved_prev_err.is_some() {
                    "prior extraction error preserved (no extraction attempted)"
                } else {
                    "file processing failed"
                },
                Some(json!({
                    "reason": err,
                    "enrichment_failure": is_enrichment_failure,
                    "bytes": sz,
                    "media": kind,
                    "subtype": subtype
                })),
            )?;
        } else if !needs_extract && existing_asset.is_some() {
            let is_sha_only_asset = existing_asset.as_deref() == Some("sha-only");
            let na_vec: Vec<&String> = req_na.iter().collect();
            let (stage, msg) = if same_path_prev {
                ("file_updated", "existing asset re-checked or updated")
            } else {
                ("file_duplicate", "duplicate content observed")
            };
            let mut detail = json!({
                "bytes": sz,
                "media": kind,
                "subtype": subtype,
                "sha_only": is_sha_only_asset
            });
            if !na_vec.is_empty() {
                detail["not_applicable_attributes"] = json!(na_vec);
            }
            if incompatible_existing {
                detail["preserved_incompatible_attributes"] = json!(true);
            }
            log_event(
                &tx,
                &run_id,
                "info",
                stage,
                Some(&alias),
                Some(rel),
                Some(&hash),
                msg,
                Some(detail),
            )?;
        } else {
            let app_vec: Vec<&String> = req_applicable.iter().collect();
            let na_vec: Vec<&String> = req_na.iter().collect();
            log_event(
                &tx,
                &run_id,
                "info",
                "file_indexed",
                Some(&alias),
                Some(rel),
                Some(&hash),
                if needs_extract {
                    "file indexed"
                } else {
                    "file hashed (sha-only)"
                },
                Some(json!({
                    "bytes": sz,
                    "media": kind,
                    "subtype": subtype,
                    "sha_only": !needs_extract,
                    "applicable_attributes": app_vec,
                    "not_applicable_attributes": na_vec
                })),
            )?;
        }
        tx.execute("UPDATE revision SET n=n+1", [])?;
        tx.commit()?;
    }

    ensure!(device == identity(&root)?, "mount changed during scan");
    if is_partial {
        counts["filtered_out"] = json!(filtered_out);
        counts["deferred"] = json!(deferred);
        counts["partial"] = json!(1);
    }
    let elapsed_ms = start.elapsed().as_millis();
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
    let (end_stage, end_msg) = if staged_session.is_some() {
        (
            "staged_ready",
            "local index finished; publishing staged snapshot",
        )
    } else {
        ("complete", "index run completed")
    };
    log_event(
        &tx,
        &run_id,
        "info",
        end_stage,
        Some(&alias),
        None,
        None,
        end_msg,
        Some(json!({
            "counts": counts,
            "elapsed_ms": elapsed_ms,
            "partial": is_partial,
            "sha_only": plan.sha_only
        })),
    )?;
    tx.execute("UPDATE revision SET n=n+1", [])?;
    tx.commit()?;

    let mut out = json!({
        "run_id": run_id,
        "counts": counts,
        "errors": errors,
        "elapsed_ms": elapsed_ms,
        "policy": policy
    });
    if let Some(sess) = staged_session {
        let manifest = storage::publish_staged_write(sess, c, &run_id, &alias)?;
        out["storage"] = json!("staged");
        out["manifest"] = manifest;
        out["warnings"] = json!(warnings);
        out["attributes"] = json!(attr_list);
        out["attributes_spec"] = json!(attr_spec_list);
        out["sha_only"] = json!(plan.sha_only);
        out["partial"] = json!(is_partial);
    } else if is_partial || opts.attributes.is_some() {
        out["storage"] = json!("local");
        out["attributes"] = json!(attr_list);
        out["attributes_spec"] = json!(attr_spec_list);
        out["sha_only"] = json!(plan.sha_only);
        out["partial"] = json!(is_partial);
        if !warnings.is_empty() {
            out["warnings"] = json!(warnings);
        }
    }

    let code = if counts["failed"] != 0 { 4 } else { 0 };
    Ok((out, code))
}

fn new_run_id() -> String {
    let ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    format!("run_{ms}_{}", std::process::id())
}

#[allow(clippy::too_many_arguments)]
fn log_event(
    c: &Connection,
    run_id: &str,
    level: &str,
    stage: &str,
    source: Option<&str>,
    path: Option<&str>,
    asset_id: Option<&str>,
    message: &str,
    detail: Option<Value>,
) -> Result<()> {
    let detail_str = detail.map(|v| v.to_string());
    c.execute(
        "INSERT INTO runtime_logs(run_id,at,level,stage,source,path,asset_id,message,detail)
         VALUES(?,?,?,?,?,?,?,?,?)",
        params![
            run_id,
            storage::now_iso(),
            level,
            stage,
            source,
            path,
            asset_id,
            message,
            detail_str
        ],
    )?;
    Ok(())
}

fn inc(report: &mut Value, key: &str) {
    report[key] = json!(report[key].as_i64().unwrap() + 1)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn opts_with(attributes: Option<&str>, ocr: bool, embed: bool) -> Index {
        Index {
            source: "t".into(),
            root: None,
            folder: None,
            files: vec![],
            dry_run: false,
            verify: false,
            ocr,
            embed,
            attributes: attributes.map(str::to_string),
            min_size: None,
            sort: SortOrder::Name,
            max_files: None,
            no_prune: false,
            allow_home_in_root: false,
            debug: false,
            stride_ms: 5000,
        }
    }

    #[test]
    fn attribute_none_is_exclusive() {
        let p = parse_attribute_plan(&opts_with(Some("none"), false, false)).unwrap();
        assert!(p.sha_only);
        assert!(p.resolve_for("photo", "photo").0.is_empty());
        assert!(parse_attribute_plan(&opts_with(Some("none,ocr"), false, false)).is_err());
        assert!(parse_attribute_plan(&opts_with(Some("none"), true, false)).is_err());
        assert!(parse_attribute_plan(&opts_with(Some("none"), false, true)).is_err());
        assert!(parse_attribute_plan(&opts_with(Some("photo:none"), false, false)).is_err());
    }

    #[test]
    fn scoped_attribute_applicability_matrix() {
        let p = parse_attribute_plan(&opts_with(Some("photo:visual_embed,pdf:ocr"), false, false))
            .unwrap();
        assert!(!p.sha_only);
        let (ph_app, ph_na) = p.resolve_for("photo", "photo");
        assert!(ph_app.contains("metadata") && ph_app.contains("visual_embed"));
        assert!(ph_na.is_empty());
        let (pdf_app, pdf_na) = p.resolve_for("document", "pdf");
        assert!(pdf_app.contains("metadata") && pdf_app.contains("ocr"));
        assert!(pdf_na.is_empty());
        let (txt_app, txt_na) = p.resolve_for("document", "txt");
        assert!(txt_app.is_empty() && txt_na.is_empty());
        let (vid_app, vid_na) = p.resolve_for("video", "video");
        assert!(vid_app.is_empty() && vid_na.is_empty());

        let g = parse_attribute_plan(&opts_with(
            Some("native_text,ocr,visual_embed"),
            false,
            false,
        ))
        .unwrap();
        let (gp_app, gp_na) = g.resolve_for("photo", "photo");
        assert!(
            gp_app.contains("metadata")
                && gp_app.contains("ocr")
                && gp_app.contains("visual_embed")
        );
        assert!(gp_na.contains("native_text"));
        let (gt_app, gt_na) = g.resolve_for("document", "txt");
        assert!(gt_app.contains("metadata") && gt_app.contains("native_text"));
        assert!(gt_na.contains("ocr") && gt_na.contains("visual_embed"));
    }
}
