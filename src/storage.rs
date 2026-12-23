//! Storage backend selection: default local WAL catalog, or staged DELETE-mode snapshot catalog.
use super::*;
use std::os::unix::fs::OpenOptionsExt;

pub const MANIFEST_FILE: &str = "sift-staged.json";
pub const LOCK_FILE: &str = "sift.lock";
pub const DB_FILE: &str = "catalog.sqlite3";

pub fn now_iso() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    chrono::DateTime::from_timestamp(secs, 0)
        .map(|dt| dt.format("%Y-%m-%dT%H:%M:%SZ").to_string())
        .unwrap_or_else(|| secs.to_string())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, clap::ValueEnum)]
pub enum StorageMode {
    Local,
    Staged,
}

pub struct StagedLock {
    path: PathBuf,
}

impl Drop for StagedLock {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

pub struct StagedWriteSession {
    pub home: PathBuf,
    pub work_dir: PathBuf,
    pub non_0700_warning: bool,
    pub _lock: StagedLock,
}

fn is_symlink_path(p: &Path) -> bool {
    p.symlink_metadata().is_ok_and(|m| m.is_symlink())
}

fn sha256_file(path: &Path) -> Result<(String, u64)> {
    let mut f = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW)
        .open(path)
        .with_context(|| format!("cannot open {} for hashing", path.display()))?;
    let mut hasher = Sha256::new();
    let len = io::copy(&mut f, &mut hasher)?;
    Ok((format!("{:x}", hasher.finalize()), len))
}

fn is_allowed_staged_entry(name: &str) -> bool {
    name == MANIFEST_FILE
        || name == DB_FILE
        || name == LOCK_FILE
        || (name.starts_with(&format!(".{DB_FILE}.")) && name.ends_with(".tmp"))
        || (name.starts_with(&format!(".{MANIFEST_FILE}.")) && name.ends_with(".tmp"))
}

fn write_file_atomic(target: &Path, bytes: &[u8]) -> Result<()> {
    let parent = target.parent().context("invalid target path")?;
    ensure!(parent.is_dir(), "target directory does not exist");
    ensure!(
        !is_symlink_path(target),
        "invalid: refusing symlink target {}",
        target.display()
    );
    let name = target
        .file_name()
        .and_then(|n| n.to_str())
        .context("invalid target filename")?;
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
                if let Err(e) = f.write_all(bytes).and_then(|()| f.sync_all()) {
                    let _ = fs::remove_file(&candidate);
                    return Err(e.into());
                }
                break candidate;
            }
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists && attempt < 32 => {
                attempt += 1;
            }
            Err(e) => return Err(e.into()),
        }
    };
    if let Err(e) = fs::rename(&tmp, target) {
        let _ = fs::remove_file(&tmp);
        return Err(e.into());
    }
    Ok(())
}

fn copy_file_atomic(src: &Path, dst: &Path) -> Result<()> {
    let parent = dst.parent().context("invalid destination path")?;
    ensure!(parent.is_dir(), "destination directory does not exist");
    ensure!(
        !is_symlink_path(dst),
        "invalid: refusing symlink destination {}",
        dst.display()
    );
    let name = dst
        .file_name()
        .and_then(|n| n.to_str())
        .context("invalid destination filename")?;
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
            Ok(mut out) => {
                let res = (|| -> Result<()> {
                    let mut input = fs::OpenOptions::new()
                        .read(true)
                        .custom_flags(libc::O_NOFOLLOW)
                        .open(src)?;
                    io::copy(&mut input, &mut out)?;
                    out.sync_all()?;
                    Ok(())
                })();
                if let Err(e) = res {
                    let _ = fs::remove_file(&candidate);
                    return Err(e);
                }
                break candidate;
            }
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists && attempt < 32 => {
                attempt += 1;
            }
            Err(e) => return Err(e.into()),
        }
    };
    if let Err(e) = fs::rename(&tmp, dst) {
        let _ = fs::remove_file(&tmp);
        return Err(e.into());
    }
    Ok(())
}

fn ensure_private_local_dir(dir: &Path) -> Result<()> {
    ensure!(!is_symlink_path(dir), "invalid: refusing symlink work-dir");
    if !dir.exists() {
        fs::create_dir_all(dir)?;
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(dir, fs::Permissions::from_mode(0o700))?;
    }
    let md = dir.symlink_metadata()?;
    ensure!(
        md.file_type().is_dir() && !md.file_type().is_symlink(),
        "invalid: work-dir must be a regular directory"
    );
    ensure!(
        md.mode() & 0o077 == 0 && md.uid() == unsafe { libc::geteuid() },
        "invalid: local work-dir must be owner-only (0700)"
    );
    Ok(())
}

fn resolve_work_dir_inner(
    home: &Path,
    explicit_work_dir: Option<&Path>,
    root_for_write: Option<&Path>,
    create_if_missing: bool,
) -> Result<PathBuf> {
    let raw = if let Some(w) = explicit_work_dir {
        w.to_path_buf()
    } else {
        let home_env = std::env::var_os("HOME").context("specify --work-dir or set HOME")?;
        let digest = format!("{:x}", Sha256::digest(home.to_string_lossy().as_bytes()));
        PathBuf::from(home_env)
            .join(".local/share/plomado/sift-stage")
            .join(&digest[..16])
    };
    ensure!(!is_symlink_path(&raw), "invalid: refusing symlink work-dir");
    let work = canonical_new(&raw)?;
    checkout_guard(&work)?;
    separate(&work, home)?;
    if let Some(root) = root_for_write {
        separate(&work, root)?;
    }
    if create_if_missing {
        ensure_private_local_dir(&work)?;
    } else if work.exists() {
        let md = work.symlink_metadata()?;
        ensure!(
            md.file_type().is_dir() && !md.file_type().is_symlink(),
            "invalid: work-dir must be a regular directory"
        );
        ensure!(
            md.mode() & 0o077 == 0 && md.uid() == unsafe { libc::geteuid() },
            "invalid: local work-dir must be owner-only (0700)"
        );
    }
    Ok(work)
}

pub fn resolve_work_dir(
    home: &Path,
    explicit_work_dir: Option<&Path>,
    root_for_write: Option<&Path>,
) -> Result<PathBuf> {
    resolve_work_dir_inner(home, explicit_work_dir, root_for_write, true)
}

pub fn validate_home_for_index(
    home_raw: &Path,
    home: &Path,
    root: &Path,
    storage_mode: StorageMode,
    allow_home_in_root: bool,
) -> Result<()> {
    ensure!(
        !is_symlink_path(home_raw),
        "invalid: refusing symlink catalog home"
    );
    checkout_guard(home)?;
    let manifest_path = home.join(MANIFEST_FILE);
    ensure!(
        !is_symlink_path(&manifest_path),
        "invalid: refusing symlink manifest"
    );
    if storage_mode == StorageMode::Local {
        ensure!(
            !allow_home_in_root,
            "invalid: --allow-home-in-root requires --storage staged"
        );
        separate(home, root)?;
        ensure!(
            !manifest_path.exists(),
            "invalid: staged catalog requires --storage staged"
        );
        return Ok(());
    }
    // Staged mode
    if allow_home_in_root {
        ensure!(
            home.starts_with(root) && home != root,
            "invalid: --allow-home-in-root requires --home to be a proper subdirectory strictly inside --root"
        );
        if home.exists() {
            let md = home.symlink_metadata()?;
            ensure!(
                md.file_type().is_dir() && !md.file_type().is_symlink(),
                "invalid: catalog home must be a regular directory"
            );
            for ent in fs::read_dir(home)? {
                let ent = ent?;
                let name = ent.file_name().to_string_lossy().into_owned();
                ensure!(
                    is_allowed_staged_entry(&name),
                    "invalid: --allow-home-in-root directory contains non-Sift entry '{name}'; use an empty dedicated subfolder"
                );
            }
        }
    } else {
        separate(home, root)?;
    }
    let db_path = home.join(DB_FILE);
    let manifest_path = home.join(MANIFEST_FILE);
    ensure!(
        !is_symlink_path(&db_path) && !is_symlink_path(&manifest_path),
        "invalid: refusing symlink catalog or manifest"
    );
    ensure!(
        !db_path.exists() || manifest_path.exists(),
        "invalid: existing local catalog cannot be used with --storage staged; use a fresh --home"
    );
    Ok(())
}

fn acquire_staged_lock(home: &Path) -> Result<StagedLock> {
    let lock_path = home.join(LOCK_FILE);
    ensure!(
        !is_symlink_path(&lock_path),
        "invalid: refusing symlink lock file"
    );
    let payload = json!({
        "pid": std::process::id(),
        "started_at": now_iso(),
        "mode": "staged"
    });
    match fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(&lock_path)
    {
        Ok(mut f) => {
            writeln!(f, "{payload}")?;
            f.sync_all()?;
            Ok(StagedLock { path: lock_path })
        }
        Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {
            let info = fs::read_to_string(&lock_path).unwrap_or_default();
            bail!(
                "catalog_locked: shared catalog write lock held at {} ({}); confirm no other writer is active before removing stale lock",
                lock_path.display(),
                info.trim()
            );
        }
        Err(e) => Err(e.into()),
    }
}

fn verify_staged_manifest(home: &Path) -> Result<(String, u64)> {
    let manifest_path = home.join(MANIFEST_FILE);
    let db_path = home.join(DB_FILE);
    ensure!(
        !is_symlink_path(&manifest_path) && !is_symlink_path(&db_path),
        "invalid: refusing symlink catalog or manifest"
    );
    let text = fs::read_to_string(&manifest_path)
        .context("catalog unavailable: missing staged manifest")?;
    let manifest: Value =
        serde_json::from_str(&text).context("catalog_corrupt: invalid staged manifest JSON")?;
    ensure!(
        manifest["version"].as_u64() == Some(1) && manifest["mode"].as_str() == Some("staged"),
        "catalog_corrupt: unsupported staged manifest version or mode"
    );
    let expected_sha = manifest["catalog_sha256"]
        .as_str()
        .context("catalog_corrupt: missing catalog_sha256 in staged manifest")?;
    let expected_bytes = manifest["catalog_bytes"]
        .as_u64()
        .context("catalog_corrupt: missing catalog_bytes in staged manifest")?;
    ensure!(
        db_path.is_file(),
        "catalog_corrupt: staged catalog.sqlite3 missing"
    );
    let (actual_sha, actual_bytes) = sha256_file(&db_path)?;
    ensure!(
        actual_sha == expected_sha && actual_bytes == expected_bytes,
        "catalog_corrupt: staged catalog SHA-256 or byte length mismatch"
    );
    Ok((actual_sha, actual_bytes))
}

fn remove_sqlite_sidecars(dir: &Path, stem: &str) {
    for suffix in ["-wal", "-shm", "-journal"] {
        let p = dir.join(format!("{stem}{suffix}"));
        let _ = fs::remove_file(p);
    }
}

pub fn prepare_staged_write(home: &Path, work_dir: &Path) -> Result<StagedWriteSession> {
    if !home.exists() {
        fs::create_dir_all(home)?;
    }
    let home_md = home.symlink_metadata()?;
    ensure!(
        home_md.file_type().is_dir() && !home_md.file_type().is_symlink(),
        "invalid: catalog home must be a regular directory"
    );
    let non_0700_warning =
        home_md.mode() & 0o077 != 0 || home_md.uid() != unsafe { libc::geteuid() };

    let lock = acquire_staged_lock(home)?;
    let manifest_path = home.join(MANIFEST_FILE);
    let remote_db = home.join(DB_FILE);
    ensure!(
        !is_symlink_path(&manifest_path) && !is_symlink_path(&remote_db),
        "invalid: refusing symlink catalog or manifest"
    );
    let local_db = work_dir.join(DB_FILE);
    let base_sha_file = work_dir.join("base.sha256");

    if manifest_path.exists() {
        let (remote_sha, _) = verify_staged_manifest(home)?;
        let resume_ok = local_db.is_file()
            && fs::read_to_string(&base_sha_file)
                .map(|s| s.trim() == remote_sha)
                .unwrap_or(false);
        if !resume_ok {
            remove_sqlite_sidecars(work_dir, DB_FILE);
            copy_file_atomic(&remote_db, &local_db)?;
            write_file_atomic(&base_sha_file, remote_sha.as_bytes())?;
        }
    } else if remote_db.exists() {
        bail!("invalid: existing local catalog cannot be used with --storage staged; use a fresh --home");
    } else if !local_db.exists() {
        remove_sqlite_sidecars(work_dir, DB_FILE);
    }

    Ok(StagedWriteSession {
        home: home.to_path_buf(),
        work_dir: work_dir.to_path_buf(),
        non_0700_warning,
        _lock: lock,
    })
}

pub fn publish_staged_write(
    session: StagedWriteSession,
    conn: Connection,
    run_id: &str,
    alias: &str,
) -> Result<Value> {
    let preflight = (|| -> Result<()> {
        let busy: i64 = conn.query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |r| r.get(0))?;
        ensure!(
            busy == 0,
            "catalog_locked: WAL checkpoint blocked by another reader (busy={busy})"
        );
        let journal: String = conn.query_row("PRAGMA journal_mode=DELETE", [], |r| r.get(0))?;
        ensure!(
            journal.eq_ignore_ascii_case("delete"),
            "catalog_corrupt: expected journal_mode=DELETE before publish, got {journal}"
        );
        let integrity: String = conn.query_row("PRAGMA integrity_check", [], |r| r.get(0))?;
        ensure!(
            integrity == "ok",
            "catalog_corrupt: integrity_check failed before publish: {integrity}"
        );
        Ok(())
    })();
    if let Err(e) = preflight {
        let _ = conn.execute(
            "INSERT INTO runtime_logs(run_id,at,level,stage,source,path,asset_id,message,detail)
             VALUES(?,?,'error','staged_publish_failed',?,NULL,NULL,'staged publish preflight failed',?)",
            params![run_id, now_iso(), alias, json!({"reason": e.to_string()}).to_string()],
        );
        return Err(e);
    }
    drop(conn);

    let local_db = session.work_dir.join(DB_FILE);
    remove_sqlite_sidecars(&session.work_dir, DB_FILE);
    let (sha, bytes) = sha256_file(&local_db)?;

    let remote_db = session.home.join(DB_FILE);
    copy_file_atomic(&local_db, &remote_db)?;
    let manifest = json!({
        "version": 1,
        "mode": "staged",
        "sqlite_journal": "DELETE",
        "catalog_sha256": sha,
        "catalog_bytes": bytes,
        "single_writer_only": true,
        "updated_at": now_iso(),
        "network_safety_note": "Published as a single DELETE-mode SQLite snapshot with zero WAL/SHM sidecars. Multi-host SMB concurrent writers are unsupported; rely on share ACLs for access control."
    });
    let manifest_bytes = serde_json::to_vec_pretty(&manifest)?;
    write_file_atomic(&session.home.join(MANIFEST_FILE), &manifest_bytes)?;
    write_file_atomic(&session.work_dir.join("base.sha256"), sha.as_bytes())?;
    Ok(manifest)
}

pub fn peek_read_db_dir(
    home_raw: &Path,
    home: &Path,
    explicit_storage: StorageMode,
    explicit_work_dir: Option<&Path>,
) -> Option<PathBuf> {
    if is_symlink_path(home_raw) {
        return None;
    }
    let manifest_path = home.join(MANIFEST_FILE);
    if is_symlink_path(&manifest_path) {
        return None;
    }
    if !manifest_path.exists() && explicit_storage != StorageMode::Staged {
        return home.join(DB_FILE).is_file().then(|| home.to_path_buf());
    }
    if !manifest_path.exists() || home.join(LOCK_FILE).exists() {
        return None;
    }
    let (remote_sha, _) = verify_staged_manifest(home).ok()?;
    let work_dir = resolve_work_dir_inner(home, explicit_work_dir, None, false).ok()?;
    let cache_dir = work_dir.join("read-cache");
    let cache_db = cache_dir.join(DB_FILE);
    let cache_sha = fs::read_to_string(cache_dir.join("base.sha256")).ok()?;
    (cache_db.is_file() && cache_sha.trim() == remote_sha).then_some(cache_dir)
}

pub fn resolve_read_db_dir(
    home_raw: &Path,
    home: &Path,
    explicit_storage: StorageMode,
    explicit_work_dir: Option<&Path>,
) -> Result<PathBuf> {
    ensure!(
        !is_symlink_path(home_raw),
        "invalid: refusing symlink catalog home"
    );
    let manifest_path = home.join(MANIFEST_FILE);
    ensure!(
        !is_symlink_path(&manifest_path),
        "invalid: refusing symlink manifest"
    );
    if !manifest_path.exists() && explicit_storage != StorageMode::Staged {
        return Ok(home.to_path_buf());
    }
    ensure!(
        manifest_path.exists(),
        "catalog unavailable: staged manifest missing; run index with --storage staged first"
    );
    ensure!(
        !is_symlink_path(&home.join(LOCK_FILE)),
        "invalid: refusing symlink lock file"
    );
    if home.join(LOCK_FILE).exists() {
        bail!(
            "catalog_locked: shared catalog write in progress at {}",
            home.join(LOCK_FILE).display()
        );
    }
    let (remote_sha, _) = verify_staged_manifest(home)?;
    let work_dir = resolve_work_dir(home, explicit_work_dir, None)?;
    let cache_dir = work_dir.join("read-cache");
    ensure_private_local_dir(&cache_dir)?;
    let cache_db = cache_dir.join(DB_FILE);
    let cache_sha_file = cache_dir.join("base.sha256");
    let up_to_date = cache_db.is_file()
        && fs::read_to_string(&cache_sha_file)
            .map(|s| s.trim() == remote_sha)
            .unwrap_or(false);
    if !up_to_date {
        remove_sqlite_sidecars(&cache_dir, DB_FILE);
        copy_file_atomic(&home.join(DB_FILE), &cache_db)?;
        write_file_atomic(&cache_sha_file, remote_sha.as_bytes())?;
    }
    Ok(cache_dir)
}

pub fn resolve_logs_db_dir(
    home_raw: &Path,
    home: &Path,
    explicit_storage: StorageMode,
    explicit_work_dir: Option<&Path>,
    live: bool,
) -> Result<(PathBuf, &'static str, bool)> {
    ensure!(
        !is_symlink_path(home_raw),
        "invalid: refusing symlink catalog home"
    );
    let manifest_path = home.join(MANIFEST_FILE);
    let lock_path = home.join(LOCK_FILE);
    ensure!(
        !is_symlink_path(&manifest_path),
        "invalid: refusing symlink manifest"
    );
    ensure!(
        !is_symlink_path(&lock_path),
        "invalid: refusing symlink lock file"
    );
    let is_staged =
        manifest_path.exists() || lock_path.exists() || explicit_storage == StorageMode::Staged;
    let active_lock = is_staged && lock_path.exists();
    if live && is_staged {
        let work_dir = resolve_work_dir_inner(home, explicit_work_dir, None, false)?;
        let work_db = work_dir.join(DB_FILE);
        ensure!(
            !is_symlink_path(&work_db),
            "invalid: refusing symlink catalog"
        );
        if work_db.is_file() {
            return Ok((work_dir, "staged_live_workdir", active_lock));
        }
        ensure!(
            !active_lock,
            "catalog_locked: shared catalog write in progress at {} and no local work-dir catalog exists yet at {}",
            lock_path.display(),
            work_db.display()
        );
    }
    ensure!(
        !active_lock,
        "catalog_locked: shared catalog write in progress at {}",
        lock_path.display()
    );
    let dir = resolve_read_db_dir(home_raw, home, explicit_storage, explicit_work_dir)?;
    let source_db = if is_staged {
        "staged_published_cache"
    } else {
        "local_live"
    };
    Ok((dir, source_db, active_lock))
}
