use super::*;
use fs2::FileExt;
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::os::unix::fs::OpenOptionsExt;
use std::time::{Duration, Instant};

pub const IMPLEMENTED_ATTRS: &[&str] = &["metadata", "native_text", "ocr", "visual_embed"];
pub const UNSUPPORTED_ATTRS: &[&str] = &["objects", "summary_plain", "summary_deep"];
pub const OPTIONAL_PROBATIONARY_ATTRS: &[&str] = &["audio_transcript"];
pub const ATTR_SCOPES: &[&str] = &[
    "photo", "video", "document", "email", "archive", "pdf", "docx", "txt", "md", "csv", "json",
    "html", "xml", "xlsx", "eml", "mbox", "zip", "tar",
];
const MAX_ENUM_ERRORS: usize = 100;
const WALK_RETRY_DELAYS_MS: [u64; 2] = [25, 50];

pub fn file_subtype(path: &Path, media: &str) -> &'static str {
    if media == "photo" {
        return "photo";
    }
    if media == "video" {
        return "video";
    }
    if media == "other" {
        return "other";
    }
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase());
    if media == "email" {
        return match ext.as_deref() {
            Some("mbox") => "mbox",
            _ => "eml",
        };
    }
    if media == "archive" {
        return match ext.as_deref() {
            Some("tar" | "tgz") => "tar",
            _ => "zip",
        };
    }
    match ext.as_deref() {
        Some("pdf") => "pdf",
        Some("docx") => "docx",
        Some("md") => "md",
        Some("csv") => "csv",
        Some("json") => "json",
        Some("html" | "htm") => "html",
        Some("xml") => "xml",
        Some("xlsx") => "xlsx",
        _ => "txt",
    }
}

pub fn is_applicable(attr: &str, media: &str, subtype: &str) -> bool {
    if media == "other" {
        return false;
    }
    match attr {
        "metadata" => true,
        "native_text" => matches!(media, "document" | "email" | "archive"),
        "ocr" => matches!(subtype, "photo" | "video" | "pdf"),
        "visual_embed" => matches!(media, "photo" | "video"),
        _ => false,
    }
}

fn classify_file(path: &Path, include_all_files: bool) -> Option<&'static str> {
    media(path).or(if include_all_files {
        Some("other")
    } else {
        None
    })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum EntryKind {
    Dir,
    File,
    Symlink,
    Other,
}

#[derive(Clone, Debug)]
struct RawEntry {
    path: PathBuf,
    name: OsString,
    kind: EntryKind,
    size: Option<u64>,
}

#[derive(Clone, Debug, serde::Serialize)]
struct EnumerationError {
    path: String,
    stage: &'static str,
    error_kind: String,
    os_error: Option<i32>,
    attempts: u32,
}

struct ReadDirBatch {
    entries: Vec<RawEntry>,
    errors: Vec<(String, &'static str, io::Error)>,
}

trait TreeFs: Sync {
    fn read_dir(&self, dir: &Path) -> io::Result<ReadDirBatch>;
    fn file_len(&self, path: &Path) -> io::Result<Option<u64>>;
}

fn read_dir_fallback(dir: &Path) -> io::Result<ReadDirBatch> {
    let mut entries = Vec::new();
    let mut errors = Vec::new();
    for ent in fs::read_dir(dir)? {
        let ent = match ent {
            Ok(e) => e,
            Err(e) => {
                errors.push(("<entry>".to_string(), "dir_entry", e));
                continue;
            }
        };
        let path = ent.path();
        let name = ent.file_name();
        let ft = match ent.file_type() {
            Ok(t) => t,
            Err(e) => {
                errors.push((name.to_string_lossy().into_owned(), "file_type", e));
                continue;
            }
        };
        let kind = if ft.is_symlink() {
            EntryKind::Symlink
        } else if ft.is_dir() {
            EntryKind::Dir
        } else if ft.is_file() {
            EntryKind::File
        } else {
            EntryKind::Other
        };
        entries.push(RawEntry {
            path,
            name,
            kind,
            size: None,
        });
    }
    Ok(ReadDirBatch { entries, errors })
}

#[cfg(target_os = "macos")]
fn read_dir_bulk_macos(dir: &Path) -> io::Result<ReadDirBatch> {
    use std::ffi::CString;
    use std::os::unix::ffi::{OsStrExt, OsStringExt};

    #[repr(C)]
    struct AttrList {
        bitmapcount: u16,
        reserved: u16,
        commonattr: u32,
        volattr: u32,
        dirattr: u32,
        fileattr: u32,
        forkattr: u32,
    }
    extern "C" {
        fn getattrlistbulk(
            dirfd: libc::c_int,
            alist: *mut AttrList,
            attribute_buffer: *mut libc::c_void,
            buffer_size: libc::size_t,
            options: u64,
        ) -> libc::c_int;
    }
    struct FdGuard(libc::c_int);
    impl Drop for FdGuard {
        fn drop(&mut self) {
            unsafe {
                libc::close(self.0);
            }
        }
    }

    const ATTR_BIT_MAP_COUNT: u16 = 5;
    const ATTR_CMN_NAME: u32 = 0x0000_0001;
    const ATTR_CMN_OBJTYPE: u32 = 0x0000_0008;
    const ATTR_CMN_ERROR: u32 = 0x2000_0000;
    const ATTR_CMN_RETURNED_ATTRS: u32 = 0x8000_0000;
    const ATTR_FILE_DATALENGTH: u32 = 0x0000_0200;

    let cdir = CString::new(dir.as_os_str().as_bytes())
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "NUL in path"))?;
    let fd = unsafe {
        libc::open(
            cdir.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let _guard = FdGuard(fd);

    let mut al = AttrList {
        bitmapcount: ATTR_BIT_MAP_COUNT,
        reserved: 0,
        commonattr: ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_ERROR | ATTR_CMN_NAME | ATTR_CMN_OBJTYPE,
        volattr: 0,
        dirattr: 0,
        fileattr: ATTR_FILE_DATALENGTH,
        forkattr: 0,
    };
    let mut buf = vec![0u8; 65536];
    let mut entries = Vec::new();
    let mut errors = Vec::new();
    let mut saw_any = false;

    loop {
        let count = unsafe {
            getattrlistbulk(
                fd,
                &mut al,
                buf.as_mut_ptr().cast::<libc::c_void>(),
                buf.len(),
                0,
            )
        };
        if count == 0 {
            break;
        }
        if count < 0 {
            let err = io::Error::last_os_error();
            if !saw_any
                && matches!(
                    err.raw_os_error(),
                    Some(libc::ENOTSUP | libc::ENOSYS | libc::EINVAL)
                )
            {
                drop(_guard);
                return read_dir_fallback(dir);
            }
            return Err(err);
        }
        saw_any = true;
        let mut off: usize = 0;
        for _ in 0..count {
            if off.checked_add(24).is_none_or(|e| e > buf.len()) {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "truncated getattrlistbulk record header",
                ));
            }
            let rec_len = u32::from_ne_bytes(buf[off..off + 4].try_into().unwrap()) as usize;
            let rec_end = off.checked_add(rec_len).ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::InvalidData,
                    "getattrlistbulk length overflow",
                )
            })?;
            if rec_len < 24 || rec_end > buf.len() {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "invalid getattrlistbulk record length",
                ));
            }
            let mut cur = off + 4;
            let c_ret = u32::from_ne_bytes(buf[cur..cur + 4].try_into().unwrap());
            let f_ret = u32::from_ne_bytes(buf[cur + 12..cur + 16].try_into().unwrap());
            cur += 20;

            let mut entry_err: u32 = 0;
            if (c_ret & ATTR_CMN_ERROR) != 0 {
                if cur + 4 > rec_end {
                    off = rec_end;
                    continue;
                }
                entry_err = u32::from_ne_bytes(buf[cur..cur + 4].try_into().unwrap());
                cur += 4;
            }
            let mut name_opt: Option<OsString> = None;
            if (c_ret & ATTR_CMN_NAME) != 0 {
                if cur + 8 > rec_end {
                    off = rec_end;
                    continue;
                }
                let name_off = i32::from_ne_bytes(buf[cur..cur + 4].try_into().unwrap());
                let name_len = u32::from_ne_bytes(buf[cur + 4..cur + 8].try_into().unwrap());
                let start = (cur as isize).checked_add(name_off as isize);
                let end = start.and_then(|s| s.checked_add(name_len as isize));
                if let (Some(s), Some(e)) = (start, end) {
                    if s >= off as isize && e <= rec_end as isize && s <= e {
                        let mut bytes = buf[s as usize..e as usize].to_vec();
                        while bytes.last() == Some(&0) {
                            bytes.pop();
                        }
                        name_opt = Some(OsString::from_vec(bytes));
                    }
                }
                cur += 8;
            }
            if entry_err != 0 {
                let label = name_opt
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_else(|| "<entry>".to_string());
                errors.push((
                    label,
                    "bulk_entry",
                    io::Error::from_raw_os_error(entry_err as i32),
                ));
                off = rec_end;
                continue;
            }
            let Some(name) = name_opt else {
                off = rec_end;
                continue;
            };
            if name == "." || name == ".." {
                off = rec_end;
                continue;
            }
            let mut objtype: Option<u32> = None;
            if (c_ret & ATTR_CMN_OBJTYPE) != 0 && cur + 4 <= rec_end {
                objtype = Some(u32::from_ne_bytes(buf[cur..cur + 4].try_into().unwrap()));
                cur += 4;
            }
            let mut size: Option<u64> = None;
            if (f_ret & ATTR_FILE_DATALENGTH) != 0 && cur + 8 <= rec_end {
                let dl = i64::from_ne_bytes(buf[cur..cur + 8].try_into().unwrap());
                size = u64::try_from(dl).ok();
            }
            let path = dir.join(&name);
            let kind = match objtype {
                Some(1) => EntryKind::File,    // VREG
                Some(2) => EntryKind::Dir,     // VDIR
                Some(5) => EntryKind::Symlink, // VLNK
                Some(_) => EntryKind::Other,   // VBLK, VCHR, VSOCK, VFIFO, etc.
                None => match path.symlink_metadata() {
                    Ok(md) => {
                        let ft = md.file_type();
                        if ft.is_symlink() {
                            EntryKind::Symlink
                        } else if ft.is_dir() {
                            EntryKind::Dir
                        } else if ft.is_file() {
                            size = size.or(Some(md.len()));
                            EntryKind::File
                        } else {
                            EntryKind::Other
                        }
                    }
                    Err(e) => {
                        errors.push((name.to_string_lossy().into_owned(), "file_type", e));
                        off = rec_end;
                        continue;
                    }
                },
            };
            entries.push(RawEntry {
                path,
                name,
                kind,
                size: if kind == EntryKind::File { size } else { None },
            });
            off = rec_end;
        }
    }
    Ok(ReadDirBatch { entries, errors })
}

struct RealFs;

impl TreeFs for RealFs {
    fn read_dir(&self, dir: &Path) -> io::Result<ReadDirBatch> {
        #[cfg(target_os = "macos")]
        {
            read_dir_bulk_macos(dir)
        }
        #[cfg(not(target_os = "macos"))]
        {
            read_dir_fallback(dir)
        }
    }

    fn file_len(&self, path: &Path) -> io::Result<Option<u64>> {
        let md = path.symlink_metadata()?;
        let ft = md.file_type();
        if ft.is_symlink() || !ft.is_file() {
            return Ok(None);
        }
        Ok(Some(md.len()))
    }
}

fn is_retryable_walk_error(e: &io::Error) -> bool {
    matches!(
        e.kind(),
        io::ErrorKind::NotFound | io::ErrorKind::Interrupted | io::ErrorKind::WouldBlock
    ) || matches!(
        e.raw_os_error(),
        Some(libc::ENOENT | libc::ESTALE | libc::EINTR | libc::EAGAIN)
    )
}

fn retry_op<T, F>(delays: &[Duration], mut f: F) -> std::result::Result<(T, u32), (io::Error, u32)>
where
    F: FnMut() -> io::Result<T>,
{
    let max_attempts = (delays.len() + 1) as u32;
    for attempt in 1..=max_attempts {
        match f() {
            Ok(v) => return Ok((v, attempt)),
            Err(e) => {
                if attempt < max_attempts && is_retryable_walk_error(&e) {
                    let d = delays[(attempt - 1) as usize];
                    if !d.is_zero() {
                        std::thread::sleep(d);
                    }
                    continue;
                }
                return Err((e, attempt));
            }
        }
    }
    unreachable!()
}

struct WalkResult {
    paths: Vec<(PathBuf, &'static str, u64)>,
    visited: i64,
    supported: i64,
    excluded: i64,
    unsupported: i64,
    filtered_out: i64,
    other_files: i64,
    walk_errors: i64,
    retried_recoveries: i64,
    enumeration_errors: Vec<EnumerationError>,
}

#[allow(clippy::too_many_arguments)]
fn walk_tree_resilient(
    fs_impl: &dyn TreeFs,
    root: &Path,
    start_dirs: &[PathBuf],
    home: &Path,
    allow_home_in_root: bool,
    excludes: &BTreeSet<String>,
    include_all_files: bool,
    min_size_bytes: Option<u64>,
    retry_delays: &[Duration],
    on_error: &mut dyn FnMut(&EnumerationError),
    on_progress: &mut dyn FnMut(i64, usize, i64),
) -> Result<WalkResult> {
    use std::collections::VecDeque;
    use std::sync::{mpsc, Condvar, Mutex};

    const WALK_WORKERS: usize = 8;

    let mut res = WalkResult {
        paths: Vec::new(),
        visited: 0,
        supported: 0,
        excluded: 0,
        unsupported: 0,
        filtered_out: 0,
        other_files: 0,
        walk_errors: 0,
        retried_recoveries: 0,
        enumeration_errors: Vec::new(),
    };
    let mut last_progress = Instant::now();
    let mut last_progress_seen: i64 = 0;

    let full_root_walk = start_dirs.len() == 1 && start_dirs[0] == root;
    let initial_queue: VecDeque<PathBuf> = start_dirs.iter().cloned().collect();
    let mut in_flight: usize = initial_queue.len();
    let queue_state = (Mutex::new((initial_queue, false)), Condvar::new());
    let mut root_err: Option<anyhow::Error> = None;

    std::thread::scope(|scope| {
        let (tx, rx) = mpsc::channel();
        for _ in 0..WALK_WORKERS {
            let tx = tx.clone();
            let q = &queue_state;
            scope.spawn(move || loop {
                let dir = {
                    let (lock, cv) = q;
                    let mut st = lock.lock().unwrap();
                    loop {
                        if let Some(d) = st.0.pop_front() {
                            break d;
                        }
                        if st.1 {
                            return;
                        }
                        st = cv.wait(st).unwrap();
                    }
                };
                let outcome = retry_op(retry_delays, || fs_impl.read_dir(&dir));
                let _ = tx.send((dir, outcome));
            });
        }
        drop(tx);

        while in_flight > 0 {
            let Ok((dir, outcome)) = rx.recv() else {
                break;
            };
            in_flight -= 1;
            let is_fatal_root = full_root_walk && dir == root;
            let (batch, attempts) = match outcome {
                Ok(v) => v,
                Err((e, attempts)) => {
                    if is_fatal_root {
                        root_err = Some(anyhow::anyhow!(
                            "source root unreadable: {} ({:?}, os_error={:?}, attempts={attempts})",
                            root.display(),
                            e.kind(),
                            e.raw_os_error()
                        ));
                        let (lock, cv) = &queue_state;
                        let mut st = lock.lock().unwrap();
                        st.0.clear();
                        st.1 = true;
                        cv.notify_all();
                        break;
                    }
                    let rel = dir
                        .strip_prefix(root)
                        .ok()
                        .map(|p| p.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "<dir>".to_string());
                    let ee = EnumerationError {
                        path: rel,
                        stage: "read_dir",
                        error_kind: format!("{:?}", e.kind()),
                        os_error: e.raw_os_error(),
                        attempts,
                    };
                    res.walk_errors += 1;
                    if res.enumeration_errors.len() < MAX_ENUM_ERRORS {
                        res.enumeration_errors.push(ee.clone());
                    }
                    on_error(&ee);
                    if in_flight == 0 {
                        let (lock, cv) = &queue_state;
                        lock.lock().unwrap().1 = true;
                        cv.notify_all();
                    }
                    continue;
                }
            };
            if attempts > 1 {
                res.retried_recoveries += 1;
            }
            for (entry_name, stage, e) in batch.errors {
                let rel_dir = dir
                    .strip_prefix(root)
                    .ok()
                    .map(|p| p.to_string_lossy().into_owned())
                    .unwrap_or_default();
                let rel = if rel_dir.is_empty() {
                    entry_name
                } else {
                    format!("{rel_dir}/{entry_name}")
                };
                let ee = EnumerationError {
                    path: rel,
                    stage,
                    error_kind: format!("{:?}", e.kind()),
                    os_error: e.raw_os_error(),
                    attempts: 1,
                };
                res.walk_errors += 1;
                if res.enumeration_errors.len() < MAX_ENUM_ERRORS {
                    res.enumeration_errors.push(ee.clone());
                }
                on_error(&ee);
            }
            let mut entries = batch.entries;
            entries.sort_by(|a, b| a.name.cmp(&b.name));
            let mut new_subdirs = Vec::new();
            for ent in entries {
                let seen_total = res.visited + res.excluded;
                if (seen_total - last_progress_seen) >= 1_000
                    || last_progress.elapsed() >= Duration::from_secs(5)
                {
                    on_progress(res.visited, res.paths.len(), res.walk_errors);
                    last_progress = Instant::now();
                    last_progress_seen = seen_total;
                }
                let name_lossy = ent.name.to_string_lossy();
                let rel_match = if !excludes.is_empty() {
                    ent.path
                        .strip_prefix(root)
                        .ok()
                        .and_then(|p| p.to_str())
                        .is_some_and(|rel| excludes.contains(rel))
                } else {
                    false
                };
                if (allow_home_in_root && ent.path == home)
                    || name_lossy.starts_with('.')
                    || name_lossy.to_lowercase().ends_with(".photoslibrary")
                    || excludes.contains(name_lossy.as_ref())
                    || rel_match
                    || matches!(ent.kind, EntryKind::Symlink | EntryKind::Other)
                {
                    res.excluded += 1;
                    continue;
                }
                let rel_ok = ent
                    .path
                    .strip_prefix(root)
                    .ok()
                    .and_then(|p| p.to_str())
                    .is_some();
                if !rel_ok {
                    let rel = ent
                        .path
                        .strip_prefix(root)
                        .ok()
                        .map(|p| p.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "<path>".to_string());
                    let ee = EnumerationError {
                        path: rel,
                        stage: "path_utf8",
                        error_kind: "InvalidData".to_string(),
                        os_error: None,
                        attempts: 1,
                    };
                    res.walk_errors += 1;
                    if res.enumeration_errors.len() < MAX_ENUM_ERRORS {
                        res.enumeration_errors.push(ee.clone());
                    }
                    on_error(&ee);
                    continue;
                }
                if ent.kind == EntryKind::Dir {
                    new_subdirs.push(ent.path);
                    continue;
                }
                res.visited += 1;
                let Some(kind) = classify_file(&ent.path, include_all_files) else {
                    res.unsupported += 1;
                    continue;
                };
                let sz = if let Some(bulk_sz) = ent.size {
                    bulk_sz
                } else {
                    let (sz_opt, s_attempts) =
                        match retry_op(retry_delays, || fs_impl.file_len(&ent.path)) {
                            Ok(v) => v,
                            Err((e, attempts)) => {
                                let rel = ent
                                    .path
                                    .strip_prefix(root)
                                    .ok()
                                    .map(|p| p.to_string_lossy().into_owned())
                                    .unwrap_or_else(|| "<file>".to_string());
                                let ee = EnumerationError {
                                    path: rel,
                                    stage: "stat",
                                    error_kind: format!("{:?}", e.kind()),
                                    os_error: e.raw_os_error(),
                                    attempts,
                                };
                                res.walk_errors += 1;
                                if res.enumeration_errors.len() < MAX_ENUM_ERRORS {
                                    res.enumeration_errors.push(ee.clone());
                                }
                                on_error(&ee);
                                continue;
                            }
                        };
                    if s_attempts > 1 {
                        res.retried_recoveries += 1;
                    }
                    let Some(len) = sz_opt else {
                        res.excluded += 1;
                        continue;
                    };
                    len
                };
                res.supported += 1;
                if kind == "other" {
                    res.other_files += 1;
                }
                if min_size_bytes.is_some_and(|m| sz < m) {
                    res.filtered_out += 1;
                } else {
                    res.paths.push((ent.path, kind, sz));
                }
            }
            if !new_subdirs.is_empty() {
                let (lock, cv) = &queue_state;
                let mut st = lock.lock().unwrap();
                for sd in new_subdirs {
                    in_flight += 1;
                    st.0.push_back(sd);
                }
                cv.notify_all();
            } else if in_flight == 0 {
                let (lock, cv) = &queue_state;
                lock.lock().unwrap().1 = true;
                cv.notify_all();
            }
        }
        let (lock, cv) = &queue_state;
        lock.lock().unwrap().1 = true;
        cv.notify_all();
    });

    if let Some(err) = root_err {
        return Err(err);
    }
    res.enumeration_errors
        .sort_by(|a, b| a.path.cmp(&b.path).then_with(|| a.stage.cmp(b.stage)));
    Ok(res)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AttributePlan {
    pub sha_only: bool,
    pub global: BTreeSet<String>,
    pub scoped: BTreeMap<String, BTreeSet<String>>,
}

impl AttributePlan {
    #[allow(dead_code)]
    pub fn resolve_for(&self, media: &str, subtype: &str) -> (BTreeSet<String>, BTreeSet<String>) {
        self.resolve_for_with_registry(media, subtype, &plugin::PluginRegistry::with_builtins())
    }

    pub fn resolve_for_with_registry(
        &self,
        media: &str,
        subtype: &str,
        registry: &plugin::PluginRegistry,
    ) -> (BTreeSet<String>, BTreeSet<String>) {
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
            let ok = if let Some(spec) = registry.get(&attr) {
                spec.provider_available && spec.applies_to(media, subtype)
            } else {
                is_applicable(&attr, media, subtype)
            };
            if ok {
                applicable.insert(attr);
            } else {
                not_applicable.insert(attr);
            }
        }
        if applicable
            .iter()
            .any(|a| plugin::PluginRegistry::is_core_builtin(a))
        {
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
    /// Versioned plugins CSV (alias for --attributes; supports built-in core plugins and external plugins from --plugin-dir)
    #[arg(long)]
    plugins: Option<String>,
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
    /// Subdirectory inside --root to traverse (repeatable; sets partial non-pruning scan)
    #[arg(long = "subdir")]
    subdirs: Vec<PathBuf>,
    /// Entry name or root-relative path to exclude before stat/descend (repeatable; sets partial non-pruning scan)
    #[arg(long = "exclude")]
    excludes: Vec<String>,
    /// Include arbitrary regular files (classified as media="other") for SHA+location-only hashing (automatic with --attributes none)
    #[arg(long)]
    all_files: bool,
    /// Record verbose debug events (skips, deferrals, worker probes) in the in-DB runtime_logs table
    #[arg(long)]
    debug: bool,
    #[arg(long,default_value_t=5000,value_parser=clap::value_parser!(u32).range(100..=3600000))]
    stride_ms: u32,
    /// Print readable summary of indexed/upgraded/unchanged files and plugins run instead of JSON
    #[arg(long)]
    pub human: bool,
}

fn media(p: &Path) -> Option<&'static str> {
    Some(match p.extension()?.to_str()?.to_lowercase().as_str() {
        "png" | "jpg" | "jpeg" | "heic" | "heif" | "webp" => "photo",
        "mp4" | "mov" => "video",
        "pdf" | "docx" | "md" | "txt" | "csv" | "json" | "html" | "htm" | "xml" | "xlsx" => {
            "document"
        }
        "eml" | "mbox" => "email",
        "zip" | "tar" | "tgz" => "archive",
        _ => return None,
    })
}

fn stamp(p: &Path) -> Result<String> {
    let m = p.symlink_metadata()?;
    let ft = m.file_type();
    ensure!(
        !ft.is_symlink() && ft.is_file(),
        "non_regular_file: source changed or is not a regular file"
    );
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
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    ensure!(
        f.metadata()?.file_type().is_file(),
        "non_regular_file: refusing non-regular file"
    );
    let mut hash = Sha256::new();
    io::copy(&mut f, &mut hash)?;
    Ok(format!("{:x}", hash.finalize()))
}

fn classify_file_io_err(e: &anyhow::Error) -> String {
    let msg = e.to_string();
    if msg.contains("non_regular_file") {
        return "non_regular_file".to_string();
    }
    if let Some(ioe) = e.downcast_ref::<io::Error>() {
        if ioe.kind() == io::ErrorKind::NotFound || ioe.raw_os_error() == Some(libc::ENOENT) {
            return "file_vanished_enoent".to_string();
        }
        return format!("file_unreadable_{:?}", ioe.kind()).to_lowercase();
    }
    "file_unreadable".to_string()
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

#[allow(dead_code)]
pub fn parse_attribute_plan(opts: &Index) -> Result<AttributePlan> {
    parse_attribute_plan_with_registry(opts, &plugin::PluginRegistry::with_builtins())
}

pub fn parse_attribute_plan_with_registry(
    opts: &Index,
    registry: &plugin::PluginRegistry,
) -> Result<AttributePlan> {
    ensure!(
        opts.attributes.is_none() || opts.plugins.is_none(),
        "invalid: specify either --plugins or --attributes, not both"
    );
    let mut global = BTreeSet::new();
    let mut scoped: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut saw_none = false;
    let raw_spec = opts.plugins.as_deref().or(opts.attributes.as_deref());
    if let Some(spec) = raw_spec {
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
                "transcript" => plugin::PLUGIN_AUDIO_TRANSCRIPT_ID,
                other => other,
            };
            if UNSUPPORTED_ATTRS.contains(&normalized) {
                bail!(
                    "capability_unavailable: plugin/attribute '{normalized}' is unproven and intentionally not added unless a real usage loop proves it helps find a file (core: {}; optional probationary: audio_transcript)",
                    IMPLEMENTED_ATTRS.join(",")
                );
            }
            if normalized == plugin::PLUGIN_AUDIO_TRANSCRIPT_ID
                && !registry.has_audio_transcript_provider()
            {
                bail!(
                    "capability_unavailable: plugin 'audio_transcript' is optional and probationary (disabled by default; zero bundled downloads). Provide a local external provider via --plugin-dir to test it on real footage."
                );
            }
            let known_external = registry.is_external(normalized);
            ensure!(
                IMPLEMENTED_ATTRS.contains(&normalized)
                    || known_external
                    || (normalized == plugin::PLUGIN_AUDIO_TRANSCRIPT_ID
                        && registry.has_audio_transcript_provider()),
                "invalid plugin/attribute: '{raw_attr}' (core: {}; optional probationary: audio_transcript)",
                IMPLEMENTED_ATTRS.join(",")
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
        for p in registry.list() {
            if p.kind == plugin::PluginKind::External && p.enabled_by_default {
                global.insert(p.id.clone());
            }
        }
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

struct PreservedBuiltinSeg {
    text: String,
    kinds: String,
    method: String,
    evidence: String,
    vector: Option<Vec<u8>>,
    plugin_id: String,
    plugin_version: String,
    vector_plugin_version: Option<String>,
}

fn load_preserved_builtin_segments(
    c: &Connection,
    hash: &str,
) -> Result<BTreeMap<String, PreservedBuiltinSeg>> {
    let mut out = BTreeMap::new();
    let mut st = c.prepare(
        "SELECT s.locator, COALESCE(w.body,''), s.kinds, s.method, s.evidence, s.vector, s.plugin_id, s.plugin_version, s.vector_plugin_version
         FROM segments s LEFT JOIN words w ON w.rowid=s.id
         WHERE s.hash=?1 AND (s.plugin_id='' OR s.plugin_id IN ('metadata','native_text','ocr','visual_embed'))",
    )?;
    let mut rr = st.query([hash])?;
    while let Some(r) = rr.next()? {
        let loc: String = r.get(0)?;
        out.insert(
            loc,
            PreservedBuiltinSeg {
                text: r.get(1)?,
                kinds: r.get(2)?,
                method: r.get(3)?,
                evidence: r.get(4)?,
                vector: r.get(5)?,
                plugin_id: r.get(6)?,
                plugin_version: r.get(7)?,
                vector_plugin_version: r.get(8)?,
            },
        );
    }
    Ok(out)
}

fn builtin_legacy_extractor(attr: &str) -> &'static str {
    match attr {
        "metadata" => "metadata-1",
        "native_text" => "extract-3",
        "ocr" => "tesseract-eng-1",
        "visual_embed" => "clip-vit-base-patch32-int8-6b7c523-pre1",
        _ => "plugin-1",
    }
}

#[allow(clippy::too_many_arguments)]
fn save_builtin_with_preservation(
    c: &Connection,
    hash: &str,
    media: &str,
    policy: &str,
    data: &Value,
    attrs_written: &BTreeSet<String>,
    ran_ocr: bool,
    ran_embed: bool,
    ran_native: bool,
    preserved: &BTreeMap<String, PreservedBuiltinSeg>,
    registry: &plugin::PluginRegistry,
) -> Result<()> {
    c.execute(
        "DELETE FROM words WHERE rowid IN (SELECT id FROM segments WHERE hash=?1 AND (plugin_id='' OR plugin_id IN ('metadata','native_text','ocr','visual_embed')))",
        [hash],
    )?;
    c.execute(
        "DELETE FROM segments WHERE hash=?1 AND (plugin_id='' OR plugin_id IN ('metadata','native_text','ocr','visual_embed'))",
        [hash],
    )?;
    c.execute(
        "INSERT INTO assets VALUES(?,?,?,?,?,?) ON CONFLICT(hash) DO UPDATE SET
        policy=excluded.policy,captured=COALESCE(excluded.captured,assets.captured),
        lat=COALESCE(excluded.lat,assets.lat),lon=COALESCE(excluded.lon,assets.lon),media=excluded.media",
        params![
            hash,
            media,
            policy,
            data["captured"].as_str(),
            data["gps"][0].as_f64(),
            data["gps"][1].as_f64()
        ],
    )?;
    let now = storage::now_iso();
    let mut seen_locs: BTreeSet<String> = BTreeSet::new();
    for part in data["parts"].as_array().context("worker output")? {
        let loc = part["locator"].to_string();
        seen_locs.insert(loc.clone());
        let id = format!("{:x}", Sha256::digest(format!("{hash}/{loc}")));
        let prev_seg = preserved.get(&loc);
        let new_method = part["method"].as_str().unwrap_or("metadata");
        let new_text = part["text"].as_str().unwrap_or("");
        // Preserve sibling text unless this segment was just upgraded by OCR over an empty/hybrid native_text page.
        let keep_prev_text = match prev_seg {
            Some(ps) if ps.method == "ocr" && !ran_ocr => true,
            Some(ps) if ps.method == "native_text" && !ran_native && new_method != "ocr" => true,
            _ => false,
        };
        let merged_hybrid_text: Option<String> = if !keep_prev_text
            && ran_ocr
            && new_method == "ocr"
            && prev_seg.is_some_and(|ps| {
                ps.method == "native_text"
                    && !ps.text.trim().is_empty()
                    && !new_text.contains(ps.text.trim())
            }) {
            let ps_txt = prev_seg.unwrap().text.trim();
            Some(format!("{ps_txt}\n{new_text}"))
        } else {
            None
        };
        let (final_text, final_kinds, final_method, final_evidence, seg_pid, seg_pver) =
            if keep_prev_text {
                let ps = prev_seg.unwrap();
                let pid = if ps.plugin_id.is_empty() {
                    ps.method.clone()
                } else {
                    ps.plugin_id.clone()
                };
                let pver = if ps.plugin_version.is_empty() {
                    registry
                        .active_version(&pid)
                        .unwrap_or("unknown")
                        .to_string()
                } else {
                    ps.plugin_version.clone()
                };
                // If a selective OCR upgrade discovered doc-level legal/invoice kind, union it onto kept pages.
                let merged_kinds = if ran_ocr {
                    let mut ks: Vec<String> = serde_json::from_str::<Vec<String>>(&ps.kinds)
                        .unwrap_or_default()
                        .into_iter()
                        .filter(|k| k != "unknown")
                        .collect();
                    if let Some(new_ks) = part["kinds"].as_array() {
                        let has_new_legal = new_ks
                            .iter()
                            .filter_map(Value::as_str)
                            .any(|k| k == "legal");
                        if has_new_legal {
                            ks.retain(|k| k != "invoice");
                        }
                        for nk in new_ks.iter().filter_map(Value::as_str) {
                            if (nk == "legal"
                                || (nk == "invoice"
                                    && !has_new_legal
                                    && !ks.iter().any(|x| x == "legal")))
                                && !ks.iter().any(|x| x == nk)
                            {
                                ks.push(nk.to_string());
                            }
                        }
                    }
                    if ks.is_empty() {
                        ps.kinds.clone()
                    } else {
                        serde_json::to_string(&ks).unwrap_or_else(|_| ps.kinds.clone())
                    }
                } else {
                    ps.kinds.clone()
                };
                (
                    ps.text.as_str(),
                    merged_kinds,
                    ps.method.clone(),
                    ps.evidence.clone(),
                    pid,
                    pver,
                )
            } else {
                let pid = match new_method {
                    "ocr" => "ocr",
                    "native_text" => "native_text",
                    _ => "metadata",
                }
                .to_string();
                let pver = registry
                    .active_version(&pid)
                    .unwrap_or("unknown")
                    .to_string();
                let txt = merged_hybrid_text.as_deref().unwrap_or(new_text);
                (
                    txt,
                    part["kinds"].to_string(),
                    new_method.to_string(),
                    part["evidence"].to_string(),
                    pid,
                    pver,
                )
            };
        let new_vector = part["vector"].as_array().map(|v| {
            v.iter()
                .flat_map(|x| (x.as_f64().unwrap() as f32).to_le_bytes())
                .collect::<Vec<_>>()
        });
        let (final_vector, vec_pver) = if let Some(nv) = new_vector {
            (
                Some(nv),
                Some(
                    registry
                        .active_version("visual_embed")
                        .unwrap_or(plugin::PLUGIN_VISUAL_EMBED_VER)
                        .to_string(),
                ),
            )
        } else if !ran_embed {
            if let Some(ps) = prev_seg {
                (
                    ps.vector.clone(),
                    ps.vector_plugin_version.clone().or_else(|| {
                        ps.vector
                            .as_ref()
                            .map(|_| plugin::PLUGIN_VISUAL_EMBED_VER.to_string())
                    }),
                )
            } else {
                (None, None)
            }
        } else {
            (None, None)
        };
        c.execute(
            "INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector,plugin_id,plugin_version,vector_plugin_version)
             VALUES(?,?,?,?,?,?,?,?,?,?)",
            params![
                hash,
                id,
                loc,
                final_kinds,
                final_method,
                final_evidence,
                final_vector,
                seg_pid,
                seg_pver,
                vec_pver
            ],
        )?;
        c.execute(
            "INSERT INTO words(rowid,body) VALUES(?,?)",
            params![c.last_insert_rowid(), final_text],
        )?;
        let status_rec = if final_text.trim().is_empty() && final_vector.is_none() {
            "empty"
        } else {
            "ok"
        };
        let meta_json = json!({
            "method": final_method,
            "has_vector": final_vector.is_some(),
            "vector_plugin_version": vec_pver,
            "media": media
        })
        .to_string();
        if !keep_prev_text
            && new_method == "ocr"
            && prev_seg.is_some_and(|ps| ps.method == "native_text")
        {
            c.execute(
                "DELETE FROM plugin_records WHERE hash=?1 AND plugin_id='native_text' AND locator=?2",
                params![hash, loc],
            )?;
        }
        c.execute(
            "INSERT INTO plugin_records(hash,plugin_id,plugin_version,locator,status,metadata_json,text_body,kinds,evidence,produced_at)
             VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)
             ON CONFLICT(hash,plugin_id,locator) DO UPDATE SET
             plugin_version=excluded.plugin_version,status=excluded.status,metadata_json=excluded.metadata_json,
             text_body=excluded.text_body,kinds=excluded.kinds,evidence=excluded.evidence,produced_at=excluded.produced_at",
            params![hash, seg_pid, seg_pver, loc, status_rec, meta_json, final_text, final_kinds, final_evidence, now],
        )?;
    }
    // Preserve unmatched sibling segments whose owning plugin was not re-run (or that still carry vectors).
    for (loc, ps) in preserved {
        if seen_locs.contains(loc) {
            continue;
        }
        let keep_text = (ps.method == "ocr" && !ran_ocr)
            || (ps.method == "native_text" && !ran_native)
            || (ps.method == "metadata");
        let keep_vec = ps.vector.is_some() && !ran_embed;
        if !keep_text && !keep_vec {
            c.execute(
                "DELETE FROM plugin_records WHERE hash=?1 AND locator=?2 AND plugin_id IN ('metadata','native_text','ocr','visual_embed')",
                params![hash, loc],
            )?;
            continue;
        }
        let id = format!("{:x}", Sha256::digest(format!("{hash}/{loc}")));
        let pid = if ps.plugin_id.is_empty() {
            ps.method.clone()
        } else {
            ps.plugin_id.clone()
        };
        let pver = if ps.plugin_version.is_empty() {
            registry
                .active_version(&pid)
                .unwrap_or("unknown")
                .to_string()
        } else {
            ps.plugin_version.clone()
        };
        let (final_vec, vec_pver) = if keep_vec {
            (
                ps.vector.clone(),
                ps.vector_plugin_version
                    .clone()
                    .or_else(|| Some(plugin::PLUGIN_VISUAL_EMBED_VER.to_string())),
            )
        } else {
            (None, None)
        };
        c.execute(
            "INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector,plugin_id,plugin_version,vector_plugin_version)
             VALUES(?,?,?,?,?,?,?,?,?,?)",
            params![hash, id, loc, ps.kinds, ps.method, ps.evidence, final_vec, pid, pver, vec_pver],
        )?;
        c.execute(
            "INSERT INTO words(rowid,body) VALUES(?,?)",
            params![c.last_insert_rowid(), ps.text],
        )?;
    }
    for attr in attrs_written {
        let pver = registry
            .active_version(attr)
            .unwrap_or("unknown")
            .to_string();
        let status = match attr.as_str() {
            "native_text" if !matches!(media, "document" | "email" | "archive") => "not_applicable",
            "visual_embed" if !matches!(media, "photo" | "video") => "not_applicable",
            _ => "populated",
        };
        let extractor = builtin_legacy_extractor(attr);
        c.execute(
            "INSERT INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail,plugin_id,plugin_version)
             VALUES(?,?,?,?,?,NULL,?,?)
             ON CONFLICT(hash,attribute) DO UPDATE SET
             status=excluded.status,extractor=excluded.extractor,updated_at=excluded.updated_at,
             detail=excluded.detail,plugin_id=excluded.plugin_id,plugin_version=excluded.plugin_version",
            params![hash, attr, status, extractor, now, attr, pver],
        )?;
    }
    Ok(())
}

fn save_external_plugin_output(
    c: &Connection,
    hash: &str,
    media: &str,
    out: &plugin::ExternalRunOutput,
    now: &str,
) -> Result<()> {
    c.execute(
        "DELETE FROM words WHERE rowid IN (SELECT id FROM segments WHERE hash=?1 AND plugin_id=?2)",
        params![hash, out.plugin_id],
    )?;
    c.execute(
        "DELETE FROM segments WHERE hash=?1 AND plugin_id=?2",
        params![hash, out.plugin_id],
    )?;
    c.execute(
        "DELETE FROM plugin_records WHERE hash=?1 AND plugin_id=?2",
        params![hash, out.plugin_id],
    )?;
    if out.records.is_empty() {
        c.execute(
            "INSERT INTO plugin_records(hash,plugin_id,plugin_version,locator,status,metadata_json,text_body,kinds,evidence,produced_at)
             VALUES(?1,?2,?3,'{\"type\":\"plugin\"}','empty','{}','','[]','[]',?4)",
            params![hash, out.plugin_id, out.plugin_version, now],
        )?;
    } else {
        for rec in &out.records {
            let loc = rec.locator.to_string();
            let hit = format!(
                "{:x}",
                Sha256::digest(format!("{hash}/{}/{loc}", out.plugin_id))
            );
            let kinds_s = serde_json::to_string(&rec.kinds)?;
            let mut ev = rec.evidence.clone();
            ev.push(json!({
                "method": "plugin",
                "field": "plugin_metadata",
                "plugin_id": out.plugin_id,
                "version": out.plugin_version,
                "value": rec.metadata
            }));
            let ev_s = serde_json::to_string(&ev)?;
            let meta_s = serde_json::to_string(&rec.metadata)?;
            let status_rec = if rec.text.trim().is_empty() && rec.metadata == json!({}) {
                "empty"
            } else {
                "ok"
            };
            c.execute(
                "INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector,plugin_id,plugin_version,vector_plugin_version)
                 VALUES(?,?,?,?,?,?,NULL,?,?,NULL)",
                params![hash, hit, loc, kinds_s, out.plugin_id, ev_s, out.plugin_id, out.plugin_version],
            )?;
            let mut fts_text = rec.text.clone();
            if fts_text.trim().is_empty() && rec.metadata != json!({}) {
                fts_text = format!("{media} {meta_s}");
            }
            c.execute(
                "INSERT INTO words(rowid,body) VALUES(?,?)",
                params![c.last_insert_rowid(), fts_text],
            )?;
            c.execute(
                "INSERT INTO plugin_records(hash,plugin_id,plugin_version,locator,status,metadata_json,text_body,kinds,evidence,produced_at)
                 VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)",
                params![hash, out.plugin_id, out.plugin_version, loc, status_rec, meta_s, rec.text, kinds_s, ev_s, now],
            )?;
        }
    }
    c.execute(
        "INSERT INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail,plugin_id,plugin_version)
         VALUES(?1,?2,'populated',?3,?4,NULL,?2,?3)
         ON CONFLICT(hash,attribute) DO UPDATE SET
         status='populated',extractor=excluded.extractor,updated_at=excluded.updated_at,
         detail=NULL,plugin_id=excluded.plugin_id,plugin_version=excluded.plugin_version",
        params![hash, out.plugin_id, out.plugin_version, now],
    )?;
    Ok(())
}

fn load_asset_plugin_versions(
    c: &Connection,
    hash: &str,
) -> Result<BTreeMap<String, (String, String)>> {
    let mut out = BTreeMap::new();
    let mut st = c.prepare(
        "SELECT attribute, status, plugin_id, plugin_version, extractor FROM asset_attributes WHERE hash=?1",
    )?;
    let mut rr = st.query([hash])?;
    while let Some(r) = rr.next()? {
        let attr: String = r.get(0)?;
        let status: String = r.get(1)?;
        let pid: String = r.get(2)?;
        let pver: String = r.get(3)?;
        let ext: String = r.get(4)?;
        let key = if pid.is_empty() { attr.clone() } else { pid };
        let ver = if pver.is_empty() {
            plugin::legacy_extractor_to_plugin(&ext, &key).1
        } else {
            pver
        };
        out.insert(key, (status, ver));
    }
    Ok(out)
}

fn is_plugin_up_to_date(
    versions: &BTreeMap<String, (String, String)>,
    plugin_id: &str,
    registry: &plugin::PluginRegistry,
) -> bool {
    let Some(expected) = registry.active_version(plugin_id) else {
        return false;
    };
    versions.get(plugin_id).is_some_and(|(st, ver)| {
        ver == expected
            && (st == "populated" || (registry.is_external(plugin_id) && st == "failed"))
    })
}

fn record_na_attrs(
    c: &Connection,
    hash: &str,
    na_attrs: &BTreeSet<String>,
    subtype: &str,
    now: &str,
    registry: &plugin::PluginRegistry,
) -> Result<()> {
    let detail = format!("not applicable to {subtype}");
    for attr in na_attrs {
        let extractor = builtin_legacy_extractor(attr);
        let pver = registry.active_version(attr).unwrap_or(extractor);
        c.execute(
            "INSERT OR IGNORE INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail,plugin_id,plugin_version)
             VALUES(?,?,'not_applicable',?,?,?,?,?)",
            params![hash, attr, extractor, now, detail, attr, pver],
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
    registry: &plugin::PluginRegistry,
) -> Result<(Value, i32)> {
    let start = std::time::Instant::now();
    let plan = parse_attribute_plan_with_registry(&opts, registry)?;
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
    if let Some(pdir) = registry.plugin_dir() {
        plugin::validate_plugin_dir_separate(pdir, std::slice::from_ref(&root))?;
    }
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

    let include_all_files = plan.sha_only || opts.all_files;
    ensure!(
        opts.subdirs.is_empty() || !file_mode,
        "invalid: cannot combine --subdir with --file"
    );
    let mut exclude_set: BTreeSet<String> = BTreeSet::new();
    for raw_ex in &opts.excludes {
        let ex = raw_ex.trim().trim_matches('/');
        ensure!(
            !ex.is_empty() && !ex.contains('\0'),
            "invalid: --exclude must be a non-empty name or relative path"
        );
        exclude_set.insert(ex.to_string());
    }
    let exclude_labels: Vec<String> = exclude_set.iter().cloned().collect();

    let mut start_dirs: Vec<PathBuf> = Vec::new();
    let mut subdir_labels: Vec<String> = Vec::new();
    if !opts.subdirs.is_empty() {
        let mut raw_starts: Vec<PathBuf> = Vec::new();
        for sd in &opts.subdirs {
            let trimmed_str = sd.to_string_lossy();
            let no_trailing = if trimmed_str == "/" {
                "/".to_string()
            } else {
                trimmed_str.trim_end_matches('/').to_string()
            };
            let sd_norm = PathBuf::from(if no_trailing.is_empty() {
                "/"
            } else {
                &no_trailing
            });
            let candidate = if sd_norm.is_absolute() {
                sd_norm
            } else {
                root.join(&sd_norm)
            };
            let md = candidate
                .symlink_metadata()
                .with_context(|| format!("invalid: --subdir does not exist: {}", sd.display()))?;
            ensure!(
                !md.file_type().is_symlink() && md.file_type().is_dir(),
                "invalid: --subdir must be an existing regular directory: {}",
                sd.display()
            );
            let sc = candidate.canonicalize()?;
            ensure!(
                sc.starts_with(&root),
                "invalid: --subdir {} is outside --root {}",
                sd.display(),
                root.display()
            );
            check_no_photoslibrary(&sc)?;
            checkout_guard(&sc)?;
            if opts.allow_home_in_root {
                ensure!(
                    !sc.starts_with(home),
                    "invalid: --subdir cannot point inside catalog home"
                );
            }
            let rel_path = sc
                .strip_prefix(&root)
                .ok()
                .and_then(|p| p.to_str())
                .context("invalid: non-UTF8 --subdir path")?
                .to_string();
            if !exclude_set.is_empty() && !rel_path.is_empty() {
                let mut excluded_hit = exclude_set.contains(&rel_path);
                let mut anc = PathBuf::new();
                for comp in Path::new(&rel_path).components() {
                    let cstr = comp.as_os_str().to_string_lossy();
                    if exclude_set.contains(cstr.as_ref()) {
                        excluded_hit = true;
                        break;
                    }
                    anc.push(comp);
                    if exclude_set.contains(anc.to_string_lossy().as_ref()) {
                        excluded_hit = true;
                        break;
                    }
                }
                ensure!(
                    !excluded_hit,
                    "invalid: --subdir '{rel_path}' matches --exclude"
                );
            }
            raw_starts.push(sc);
        }
        // Collapse exact duplicates and nested subtrees (e.g. a + a/b -> a) so files are never double-walked.
        raw_starts.sort_by(|a, b| {
            a.components()
                .count()
                .cmp(&b.components().count())
                .then_with(|| a.cmp(b))
        });
        for sc in raw_starts {
            if start_dirs.iter().any(|anc| sc.starts_with(anc)) {
                continue;
            }
            let rel = sc
                .strip_prefix(&root)
                .ok()
                .and_then(|p| p.to_str())
                .context("invalid: non-UTF8 --subdir path")?
                .to_string();
            subdir_labels.push(rel);
            start_dirs.push(sc);
        }
    } else {
        start_dirs.push(root.clone());
    }
    let start_dirs_is_full_root = start_dirs.len() == 1 && start_dirs[0] == root;

    let base_partial = min_size_bytes.is_some()
        || opts.max_files.is_some()
        || opts.no_prune
        || file_mode
        || !start_dirs_is_full_root
        || !exclude_set.is_empty();
    let device = identity(&root)?;
    let root_str = root.to_str().context("non-UTF8 root")?.to_string();
    let run_id = new_run_id();
    let storage_label = if storage_mode == storage::StorageMode::Staged {
        "staged"
    } else {
        "local"
    };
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

    // For live runs, open DB/lock/staged session BEFORE walking so walk_progress and walk_error stream live.
    let mut warnings: Vec<&'static str> = Vec::new();
    let mut _local_lock = None;
    let mut staged_session = None;
    let mut conn_opt: Option<Connection> = None;
    if !opts.dry_run {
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
        let tx = c.transaction()?;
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
                "partial": base_partial,
                "sha_only": plan.sha_only,
                "include_all_files": include_all_files,
                "debug": opts.debug,
                "sort": opts.sort.as_str(),
                "min_size_bytes": min_size_bytes,
                "max_files": opts.max_files,
                "subdirs": subdir_labels,
                "excludes": exclude_labels,
                "attributes_spec": attr_spec_list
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
        tx.commit()?;
        conn_opt = Some(c);
    }

    let retry_delays: [Duration; 2] = WALK_RETRY_DELAYS_MS.map(Duration::from_millis);
    let mut walk_res = if file_mode {
        let mut wr = WalkResult {
            paths: Vec::new(),
            visited: 0,
            supported: 0,
            excluded: 0,
            unsupported: 0,
            filtered_out: 0,
            other_files: 0,
            walk_errors: 0,
            retried_recoveries: 0,
            enumeration_errors: Vec::new(),
        };
        for fc in deduped_files {
            wr.visited += 1;
            if let Some(kind) = classify_file(&fc, include_all_files) {
                let md = fc.symlink_metadata()?;
                if md.file_type().is_symlink() || !md.file_type().is_file() {
                    wr.excluded += 1;
                    continue;
                }
                let sz = md.len();
                wr.supported += 1;
                if kind == "other" {
                    wr.other_files += 1;
                }
                if min_size_bytes.is_some_and(|m| sz < m) {
                    wr.filtered_out += 1;
                } else {
                    wr.paths.push((fc, kind, sz));
                }
            } else {
                wr.unsupported += 1;
            }
        }
        wr
    } else {
        let mut logged_walk_errs = 0usize;
        let mut on_error = |ee: &EnumerationError| {
            if let Some(c) = conn_opt.as_ref() {
                if logged_walk_errs < MAX_ENUM_ERRORS {
                    logged_walk_errs += 1;
                    let _ = log_event(
                        c,
                        &run_id,
                        "warn",
                        "walk_error",
                        Some(&alias),
                        Some(&ee.path),
                        None,
                        "enumeration entry unreadable; skipped",
                        Some(json!({
                            "stage": ee.stage,
                            "error_kind": ee.error_kind,
                            "os_error": ee.os_error,
                            "attempts": ee.attempts
                        })),
                    );
                }
            }
        };
        let mut on_progress = |visited: i64, selected: usize, walk_errors: i64| {
            if let Some(c) = conn_opt.as_ref() {
                let _ = log_event(
                    c,
                    &run_id,
                    "info",
                    "walk_progress",
                    Some(&alias),
                    None,
                    None,
                    "enumeration in progress",
                    Some(json!({
                        "visited": visited,
                        "selected": selected,
                        "walk_errors": walk_errors
                    })),
                );
            }
        };
        walk_tree_resilient(
            &RealFs,
            &root,
            &start_dirs,
            home,
            opts.allow_home_in_root,
            &exclude_set,
            include_all_files,
            min_size_bytes,
            &retry_delays,
            &mut on_error,
            &mut on_progress,
        )?
    };

    let enumeration_complete = walk_res.walk_errors == 0;
    let mut is_partial = base_partial || !enumeration_complete;
    if !enumeration_complete {
        warnings.push("incomplete_enumeration");
        if opts.max_files.is_some() || opts.sort != SortOrder::Name {
            warnings.push("selection_not_globally_complete");
        }
    }
    let selection_scope = if enumeration_complete {
        "complete_tree"
    } else {
        "partial_readable_subtrees_only"
    };

    let mut counts = json!({
        "visited": walk_res.visited,
        "supported": walk_res.supported,
        "excluded": walk_res.excluded,
        "unsupported": walk_res.unsupported,
        "indexed": 0,
        "unchanged": 0,
        "duplicate": 0,
        "failed": 0
    });
    if walk_res.walk_errors > 0 {
        counts["walk_errors"] = json!(walk_res.walk_errors);
    }
    if walk_res.other_files > 0 {
        counts["other_files"] = json!(walk_res.other_files);
    }
    let filtered_out = walk_res.filtered_out;

    match opts.sort {
        SortOrder::Name => {
            walk_res.paths.sort_by(|a, b| a.0.cmp(&b.0));
        }
        SortOrder::SizeDesc => {
            walk_res
                .paths
                .sort_by(|a, b| b.2.cmp(&a.2).then_with(|| a.0.cmp(&b.0)));
        }
        SortOrder::SizeAsc => {
            walk_res
                .paths
                .sort_by(|a, b| a.2.cmp(&b.2).then_with(|| a.0.cmp(&b.0)));
        }
    }
    let paths = walk_res.paths;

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
        let selected_slice = &paths[..selected_count];
        // Strictly zero-write read-only inspection of any existing catalog (or already-synced local
        // staged read-cache) so --dry-run shows new vs selective upgrade vs unchanged without creating
        // dirs/DB files, taking locks, syncing caches, or hashing files on disk.
        let ro_cat: Option<Connection> = if opts.verify {
            None
        } else {
            (|| {
                let rd = storage::peek_read_db_dir(home_raw, home, storage_mode, work_dir_opt)?;
                let conn = open(&rd, false).ok()?;
                conn.execute_batch("BEGIN").ok()?;
                Some(conn)
            })()
        };
        let mut catalog_preview: Option<Value> = None;
        let mut per_path_action: BTreeMap<String, (String, Vec<String>, Option<String>)> =
            BTreeMap::new();
        if let Some(rc) = ro_cat.as_ref() {
            let has_sources = rc
                .query_row(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'",
                    [],
                    |_| Ok(()),
                )
                .optional()
                .ok()
                .flatten()
                .is_some();
            let has_files = rc
                .query_row(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='files'",
                    [],
                    |_| Ok(()),
                )
                .optional()
                .ok()
                .flatten()
                .is_some();
            let has_attrs = rc
                .query_row(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset_attributes'",
                    [],
                    |_| Ok(()),
                )
                .optional()
                .ok()
                .flatten()
                .is_some();
            let has_plugin_cols = has_attrs
                && rc
                    .prepare("SELECT plugin_id, plugin_version FROM asset_attributes LIMIT 0")
                    .is_ok();
            let source_exists = has_sources
                && rc
                    .query_row("SELECT 1 FROM sources WHERE alias=?1", [&alias], |_| Ok(()))
                    .optional()
                    .ok()
                    .flatten()
                    .is_some();
            if source_exists && has_files && has_attrs {
                let mut would_add: u64 = 0;
                let mut would_edit: u64 = 0;
                let mut would_upgrade: u64 = 0;
                let mut unchanged_cnt: u64 = 0;
                let mut prev_failed: u64 = 0;
                let mut upg_by_plugin: BTreeMap<String, u64> = BTreeMap::new();
                let mut new_paths: Vec<Value> = Vec::new();
                let mut edited_paths: Vec<Value> = Vec::new();
                let mut upg_paths: Vec<Value> = Vec::new();
                let mut fail_paths: Vec<Value> = Vec::new();
                let mut seen_hashes_upgrade: BTreeSet<String> = BTreeSet::new();
                let load_evs = |h: &str| -> BTreeMap<String, (String, String)> {
                    if has_plugin_cols {
                        load_asset_plugin_versions(rc, h).unwrap_or_default()
                    } else {
                        let mut legacy_map = BTreeMap::new();
                        if let Ok(mut st) = rc.prepare(
                            "SELECT attribute, status, extractor FROM asset_attributes WHERE hash=?1",
                        ) {
                            if let Ok(mut rr) = st.query([h]) {
                                while let Ok(Some(r)) = rr.next() {
                                    if let (Ok(attr), Ok(status), Ok(ext)) = (
                                        r.get::<_, String>(0),
                                        r.get::<_, String>(1),
                                        r.get::<_, String>(2),
                                    ) {
                                        let (pid, pver) =
                                            plugin::legacy_extractor_to_plugin(&ext, &attr);
                                        legacy_map.insert(pid, (status, pver));
                                    }
                                }
                            }
                        }
                        legacy_map
                    }
                };
                for (p, kind, _sz) in selected_slice {
                    let Some(rel) = p.strip_prefix(&root).ok().and_then(|r| r.to_str()) else {
                        continue;
                    };
                    let subtype = file_subtype(p, kind);
                    let (req_app, _) = plan.resolve_for_with_registry(kind, subtype, registry);
                    let cur_stamp = stamp(p).ok();
                    let prev_row: Option<(String, Option<String>, Option<String>)> = rc
                        .query_row(
                            "SELECT stamp, error, hash FROM files WHERE alias=?1 AND path=?2 AND present=1",
                            params![alias, rel],
                            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                        )
                        .optional()
                        .ok()
                        .flatten();
                    match (prev_row, cur_stamp) {
                        (Some((old_s, Some(err), prev_h)), Some(cs)) if old_s == cs => {
                            let bumped_failed: Vec<String> =
                                if let Some(h) = prev_h.as_deref().filter(|h| !h.is_empty()) {
                                    let evs = load_evs(h);
                                    req_app
                                        .iter()
                                        .filter(|pid| {
                                            registry.is_external(pid)
                                                && evs.get(*pid).is_some_and(|(st, old_ver)| {
                                                    st == "failed"
                                                        && registry
                                                            .active_version(pid)
                                                            .is_some_and(|nv| nv != old_ver)
                                                })
                                        })
                                        .cloned()
                                        .collect()
                                } else {
                                    Vec::new()
                                };
                            if !bumped_failed.is_empty() {
                                if seen_hashes_upgrade.insert(prev_h.unwrap_or_default()) {
                                    would_upgrade += 1;
                                    for pid in &bumped_failed {
                                        *upg_by_plugin.entry(pid.clone()).or_insert(0) += 1;
                                    }
                                    if upg_paths.len() < 20 {
                                        upg_paths
                                            .push(json!({"path": rel, "plugins": bumped_failed}));
                                    }
                                    per_path_action.insert(
                                        rel.to_string(),
                                        ("upgrade".into(), bumped_failed, None),
                                    );
                                } else {
                                    unchanged_cnt += 1;
                                    per_path_action.insert(
                                        rel.to_string(),
                                        ("unchanged".into(), vec![], None),
                                    );
                                }
                            } else {
                                prev_failed += 1;
                                if fail_paths.len() < 20 {
                                    fail_paths.push(json!({"path": rel, "reason": err}));
                                }
                                per_path_action.insert(
                                    rel.to_string(),
                                    ("previous_failed".into(), vec![], Some(err)),
                                );
                            }
                        }
                        (Some((old_s, None, Some(h))), Some(cs))
                            if old_s == cs && !h.is_empty() =>
                        {
                            let evs = load_evs(&h);
                            let stale: Vec<String> = req_app
                                .iter()
                                .filter(|pid| !is_plugin_up_to_date(&evs, pid, registry))
                                .cloned()
                                .collect();
                            if stale.is_empty() {
                                unchanged_cnt += 1;
                                per_path_action
                                    .insert(rel.to_string(), ("unchanged".into(), vec![], None));
                            } else if seen_hashes_upgrade.insert(h.clone()) {
                                would_upgrade += 1;
                                for pid in &stale {
                                    *upg_by_plugin.entry(pid.clone()).or_insert(0) += 1;
                                }
                                if upg_paths.len() < 20 {
                                    upg_paths.push(json!({"path": rel, "plugins": stale}));
                                }
                                per_path_action
                                    .insert(rel.to_string(), ("upgrade".into(), stale, None));
                            } else {
                                // Identical byte copy of an asset already counted in would_upgrade
                                unchanged_cnt += 1;
                                per_path_action
                                    .insert(rel.to_string(), ("unchanged".into(), vec![], None));
                            }
                        }
                        (Some((old_s, _, _)), Some(cs)) if old_s != cs => {
                            would_edit += 1;
                            if edited_paths.len() < 20 {
                                edited_paths.push(json!({"path": rel}));
                            }
                            per_path_action.insert(rel.to_string(), ("edit".into(), vec![], None));
                        }
                        (_, _) => {
                            would_add += 1;
                            if new_paths.len() < 20 {
                                new_paths.push(json!({"path": rel}));
                            }
                            per_path_action.insert(rel.to_string(), ("index".into(), vec![], None));
                        }
                    }
                }
                let would_index = would_add + would_edit;
                catalog_preview = Some(json!({
                    "source_exists": true,
                    "would_index": would_index,
                    "would_add": would_add,
                    "would_edit": would_edit,
                    "would_upgrade": would_upgrade,
                    "unchanged": unchanged_cnt,
                    "previous_failed": prev_failed,
                    "new_paths": new_paths,
                    "edited_paths": edited_paths,
                    "upgrade_by_plugin": upg_by_plugin,
                    "upgrade_paths": upg_paths,
                    "failed_paths": fail_paths
                }));
            }
        }
        let preview: Vec<Value> = selected_slice
            .iter()
            .take(50)
            .filter_map(|(p, kind, sz)| {
                let subtype = file_subtype(p, kind);
                let (app, na) = plan.resolve_for_with_registry(kind, subtype, registry);
                p.strip_prefix(&root)
                    .ok()
                    .and_then(|rel| rel.to_str())
                    .map(|rel| {
                        let mut row = json!({
                            "path": rel,
                            "bytes": sz,
                            "media": kind,
                            "subtype": subtype,
                            "sha_only": app.is_empty(),
                            "applicable_attributes": app.into_iter().collect::<Vec<_>>(),
                            "not_applicable_attributes": na.into_iter().collect::<Vec<_>>()
                        });
                        if let Some((act, st_p, prev_e)) = per_path_action.get(rel) {
                            row["action"] = json!(act);
                            if !st_p.is_empty() {
                                row["stale_plugins"] = json!(st_p);
                            }
                            if let Some(pe) = prev_e {
                                row["previous_error"] = json!(pe);
                            }
                        }
                        row
                    })
            })
            .collect();
        let code = if !enumeration_complete { 4 } else { 0 };
        let mut dry_out = json!({
            "dry_run": true,
            "counts": counts,
            "selected_count": selected_count,
            "elapsed_ms": start.elapsed().as_millis(),
            "partial": is_partial,
            "sha_only": plan.sha_only,
            "include_all_files": include_all_files,
            "enumeration_complete": enumeration_complete,
            "enumeration_errors": walk_res.enumeration_errors,
            "retried_recoveries": walk_res.retried_recoveries,
            "selection_scope": selection_scope,
            "warnings": warnings,
            "sort": opts.sort.as_str(),
            "min_size_bytes": min_size_bytes,
            "max_files": opts.max_files,
            "attributes": attr_list,
            "attributes_spec": attr_spec_list,
            "storage": storage_label,
            "selected_preview": preview
        });
        if let Some(cp) = catalog_preview {
            dry_out["catalog_preview"] = cp;
        }
        if !subdir_labels.is_empty() {
            dry_out["subdirs"] = json!(subdir_labels);
        }
        if !exclude_labels.is_empty() {
            dry_out["excludes"] = json!(exclude_labels);
        }
        return Ok((dry_out, code));
    }

    let mut c = conn_opt.unwrap();
    if paths.is_empty() && filtered_out == 0 && walk_res.walk_errors == 0 {
        let _ = log_event(
            &c,
            &run_id,
            "warn",
            "empty_source",
            Some(&alias),
            None,
            None,
            "empty or unavailable source, previous state preserved",
            None,
        );
        bail!("empty or unavailable source, previous state preserved");
    }

    let policy = if plan.sha_only {
        "sha-only".to_string()
    } else {
        format!(
            "extract-3:{}:{}:{}",
            plan.global.contains("ocr") || plan.scoped.values().any(|s| s.contains("ocr")),
            plan.global.contains("visual_embed")
                || plan.scoped.values().any(|s| s.contains("visual_embed")),
            opts.stride_ms
        )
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
            "selected": paths.len(),
            "other_files": walk_res.other_files,
            "include_all_files": include_all_files,
            "enumeration_complete": enumeration_complete,
            "walk_errors": walk_res.walk_errors,
            "retried_recoveries": walk_res.retried_recoveries,
            "generation": generation
        })),
    )?;
    if !enumeration_complete {
        log_event(
            &tx,
            &run_id,
            "warn",
            "incomplete_enumeration",
            Some(&alias),
            None,
            None,
            "one or more entries could not be enumerated; pruning disabled",
            Some(json!({
                "walk_errors": walk_res.walk_errors,
                "selection_scope": selection_scope
            })),
        )?;
    }
    tx.commit()?;

    let mut worker: Option<Worker> = None;
    let mut probed_ocr = false;
    let mut probed_embed = false;
    let mut errors = vec![];
    let mut processed_new: u64 = 0;
    let mut deferred: i64 = 0;
    let mut had_file_io_error = false;
    let mut had_plugin_failure = false;
    let mut plugin_upgrades: i64 = 0;
    let mut plugins_run: BTreeMap<String, i64> = BTreeMap::new();
    let now = storage::now_iso();

    for (path, kind, sz) in paths {
        let subtype = file_subtype(&path, kind);
        let (req_applicable, req_na) = plan.resolve_for_with_registry(kind, subtype, registry);
        let mut req_all = req_applicable.clone();
        req_all.extend(req_na.iter().cloned());

        let rel = path
            .strip_prefix(&root)?
            .to_str()
            .context("non-UTF8 filename")?;
        let signature = match stamp(&path) {
            Ok(s) => s,
            Err(e) => {
                let err_code = classify_file_io_err(&e);
                had_file_io_error = true;
                is_partial = true;
                inc(&mut counts, "failed");
                if errors.len() < MAX_ENUM_ERRORS {
                    errors.push(json!({"path": rel, "reason": err_code}));
                }
                let _ = log_event(
                    &c,
                    &run_id,
                    "error",
                    "file_failed",
                    Some(&alias),
                    Some(rel),
                    None,
                    "file stat failed during processing",
                    Some(
                        json!({"reason": err_code, "stage": "pre_stat", "media": kind, "subtype": subtype}),
                    ),
                );
                continue;
            }
        };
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
                            let vers = load_asset_plugin_versions(&c, h)?;
                            let app_ok = req_applicable
                                .iter()
                                .all(|p| is_plugin_up_to_date(&vers, p, registry));
                            let na_ok = req_na
                                .iter()
                                .all(|p| vers.get(p).is_some_and(|(st, _)| st == "not_applicable"));
                            app_ok && na_ok
                        }
                        Some(h) => {
                            // If a non-isolated external plugin failed previously and its version has since
                            // bumped, retry automatically instead of staying permanently cached as failed.
                            let vers = load_asset_plugin_versions(&c, h)?;
                            let has_bumped_failed_ext = req_applicable.iter().any(|p| {
                                registry.is_external(p)
                                    && registry.active_version(p).is_some_and(|nv| {
                                        vers.get(p)
                                            .is_some_and(|(st, ov)| st == "failed" && ov != nv)
                                    })
                            });
                            !has_bumped_failed_ext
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

        let hash = match digest(&path) {
            Ok(h) => h,
            Err(e) => {
                let err_code = classify_file_io_err(&e);
                had_file_io_error = true;
                is_partial = true;
                inc(&mut counts, "failed");
                if errors.len() < MAX_ENUM_ERRORS {
                    errors.push(json!({"path": rel, "reason": err_code}));
                }
                let _ = log_event(
                    &c,
                    &run_id,
                    "error",
                    "file_failed",
                    Some(&alias),
                    Some(rel),
                    None,
                    "file hash failed during processing",
                    Some(
                        json!({"reason": err_code, "stage": "digest", "bytes": sz, "media": kind, "subtype": subtype}),
                    ),
                );
                continue;
            }
        };
        let existing_asset: Option<String> = c
            .query_row("SELECT policy FROM assets WHERE hash=?", [&hash], |r| {
                r.get(0)
            })
            .optional()?;
        let existing_versions = if existing_asset.is_some() {
            load_asset_plugin_versions(&c, &hash)?
        } else {
            BTreeMap::new()
        };
        let existing_settled: BTreeSet<String> = existing_versions
            .iter()
            .filter(|(_, (st, _))| st == "populated" || st == "not_applicable")
            .map(|(k, _)| k.clone())
            .collect();
        let existing_populated: BTreeSet<String> = existing_versions
            .iter()
            .filter(|(_, (st, _))| st == "populated")
            .map(|(k, _)| k.clone())
            .collect();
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
                .filter(|a| plugin::PluginRegistry::is_core_builtin(a))
                .any(|a| !is_applicable(a, kind, subtype));
        let mut stale_builtins: BTreeSet<String> = BTreeSet::new();
        let mut stale_externals: Vec<String> = Vec::new();
        let mut upgraded_from: BTreeMap<String, String> = BTreeMap::new();
        for p in &req_applicable {
            if is_plugin_up_to_date(&existing_versions, p, registry) {
                continue;
            }
            if let Some((st, old_ver)) = existing_versions.get(p) {
                if st == "populated" && registry.active_version(p).is_some_and(|nv| nv != old_ver) {
                    upgraded_from.insert(p.clone(), old_ver.clone());
                }
            }
            if plugin::PluginRegistry::is_core_builtin(p) {
                if !incompatible_existing {
                    stale_builtins.insert(p.clone());
                }
            } else if registry.is_external(p) {
                stale_externals.push(p.clone());
            }
        }
        stale_externals.sort();
        let needs_builtin = !stale_builtins.is_empty();
        let needs_external = !stale_externals.is_empty();
        let needs_extract = needs_builtin || needs_external;

        let mut reason: Option<String> = None;
        let mut data: Option<Value> = None;
        let mut external_outputs: Vec<plugin::ExternalRunOutput> = Vec::new();
        let mut external_failures: Vec<(String, String)> = Vec::new();
        let mut eff_attrs: BTreeSet<String> = existing_populated
            .iter()
            .filter(|a| plugin::PluginRegistry::is_core_builtin(a))
            .cloned()
            .collect();
        let mut run_ocr = false;
        let mut run_embed = false;
        let mut run_native = false;
        let (outcome_key, outcome_err): (&'static str, Option<(String, bool)>) = if !needs_extract {
            if let Some(err) = &preserved_prev_err {
                ("failed", Some((err.clone(), true)))
            } else if existing_asset.is_none() {
                ("indexed", None)
            } else if same_path_prev {
                ("unchanged", None)
            } else {
                ("duplicate", None)
            }
        } else {
            if needs_builtin {
                for a in &stale_builtins {
                    eff_attrs.insert(a.clone());
                }
                run_ocr = stale_builtins.contains("ocr") && is_applicable("ocr", kind, subtype);
                run_embed = stale_builtins.contains("visual_embed")
                    && is_applicable("visual_embed", kind, subtype);
                run_native = stale_builtins.contains("native_text")
                    && is_applicable("native_text", kind, subtype);
                if run_embed {
                    ensure!(
                        std::env::var_os("SIFT_MODELS").is_some(),
                        "capability_unavailable: set SIFT_MODELS"
                    );
                }
                if let Some(w) = &mut worker {
                    if (run_ocr && !probed_ocr) || (run_embed && !probed_embed) {
                        w.call(json!({"probe":true,"embed":run_embed,"ocr":run_ocr}))?;
                        probed_ocr |= run_ocr;
                        probed_embed |= run_embed;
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
                                Some(json!({"ocr": run_ocr, "embed": run_embed, "reused": true})),
                            )?;
                        }
                    }
                } else {
                    let mut w = Worker::start()?;
                    w.call(json!({"probe":true,"embed":run_embed,"ocr":run_ocr}))?;
                    probed_ocr = run_ocr;
                    probed_embed = run_embed;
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
                            Some(json!({"ocr": run_ocr, "embed": run_embed, "reused": false})),
                        )?;
                    }
                    worker = Some(w);
                }
                let mut r = worker.as_mut().unwrap().call(json!({
                    "path": path,
                    "media": kind,
                    "ocr": run_ocr,
                    "embed": run_embed,
                    "native_text": run_native,
                    "stride": opts.stride_ms
                }))?;
                if let Some(err) = r["error"].as_str() {
                    reason = Some(err.to_owned());
                } else {
                    data = Some(r["ok"].take());
                }
            }
            if needs_external && reason.is_none() {
                for ext_id in &stale_externals {
                    let spec = registry.get(ext_id).unwrap();
                    match plugin::run_external_plugin(spec, &path, &hash, kind, subtype) {
                        Ok(out) => external_outputs.push(out),
                        Err(e) => {
                            let msg: String = e.to_string().chars().take(160).collect();
                            external_failures.push((ext_id.clone(), msg));
                        }
                    }
                }
                // Isolate external plugin failures whenever core extraction, an already-populated
                // plugin record, or another external plugin succeeded — never discard a valid searchable file.
                let has_healthy_data = data.is_some()
                    || !existing_populated.is_empty()
                    || !external_outputs.is_empty();
                if !external_failures.is_empty() && !has_healthy_data {
                    reason = Some(external_failures[0].1.clone());
                }
            }
            if let Some(err) = &reason {
                ("failed", Some((err.clone(), false)))
            } else {
                ("indexed", None)
            }
        };
        match stamp(&path) {
            Ok(after_sig) if after_sig == signature => {}
            _ => {
                let err_code = "file_changed_during_read";
                had_file_io_error = true;
                is_partial = true;
                inc(&mut counts, "failed");
                if errors.len() < MAX_ENUM_ERRORS {
                    errors.push(json!({"path": rel, "reason": err_code}));
                }
                let _ = log_event(
                    &c,
                    &run_id,
                    "error",
                    "file_failed",
                    Some(&alias),
                    Some(rel),
                    Some(&hash),
                    "file changed during read; skipped",
                    Some(
                        json!({"reason": err_code, "stage": "post_stat", "bytes": sz, "media": kind, "subtype": subtype}),
                    ),
                );
                continue;
            }
        }
        inc(&mut counts, outcome_key);
        if let Some((err_msg, cached)) = outcome_err {
            if errors.len() < MAX_ENUM_ERRORS {
                if cached {
                    errors.push(json!({"path": rel, "reason": err_msg, "cached": true}));
                } else {
                    errors.push(json!({"path": rel, "reason": err_msg}));
                }
            }
        }
        let eff_policy = if needs_extract {
            format!(
                "extract-3:{}:{}:{}",
                eff_attrs.contains("ocr"),
                eff_attrs.contains("visual_embed"),
                opts.stride_ms
            )
        } else {
            "sha-only".to_string()
        };
        let is_enrichment_failure = !existing_populated.is_empty() && reason.is_some();
        let preserved_segs = if data.is_some() && existing_asset.is_some() {
            load_preserved_builtin_segments(&c, &hash)?
        } else {
            BTreeMap::new()
        };
        let tx = c.transaction()?;
        if let Some(data) = data {
            save_builtin_with_preservation(
                &tx,
                &hash,
                kind,
                &eff_policy,
                &data,
                &stale_builtins,
                run_ocr,
                run_embed,
                run_native,
                &preserved_segs,
                registry,
            )?;
            record_na_attrs(&tx, &hash, &req_na, subtype, &now, registry)?;
            for pid in &stale_builtins {
                *plugins_run.entry(pid.clone()).or_insert(0) += 1;
            }
        } else if !needs_extract {
            if existing_asset.is_none() {
                tx.execute(
                    "INSERT INTO assets(hash,media,policy,captured,lat,lon) VALUES(?,?,'sha-only',NULL,NULL,NULL)",
                    params![hash, kind],
                )?;
            }
            record_na_attrs(&tx, &hash, &req_na, subtype, &now, registry)?;
        } else if existing_asset.is_none()
            && (!external_outputs.is_empty() || !external_failures.is_empty())
        {
            tx.execute(
                "INSERT INTO assets(hash,media,policy,captured,lat,lon) VALUES(?,?,?,NULL,NULL,NULL)",
                params![hash, kind, "plugin-only"],
            )?;
            record_na_attrs(&tx, &hash, &req_na, subtype, &now, registry)?;
        }
        for ext_out in &external_outputs {
            save_external_plugin_output(&tx, &hash, kind, ext_out, &now)?;
            *plugins_run.entry(ext_out.plugin_id.clone()).or_insert(0) += 1;
        }
        if !external_failures.is_empty() {
            had_plugin_failure = true;
            for (ext_id, err_msg) in &external_failures {
                let pver = registry.active_version(ext_id).unwrap_or("unknown");
                tx.execute(
                    "INSERT INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail,plugin_id,plugin_version)
                     VALUES(?1,?2,'failed',?3,?4,?5,?2,?3)
                     ON CONFLICT(hash,attribute) DO UPDATE SET
                     status='failed',extractor=excluded.extractor,updated_at=excluded.updated_at,detail=excluded.detail,
                     plugin_id=excluded.plugin_id,plugin_version=excluded.plugin_version",
                    params![hash, ext_id, pver, now, err_msg],
                )?;
                if reason.is_none() {
                    if errors.len() < MAX_ENUM_ERRORS {
                        errors.push(json!({"path": rel, "plugin_id": ext_id, "reason": err_msg}));
                    }
                    log_event(
                        &tx,
                        &run_id,
                        "warn",
                        "plugin_failed",
                        Some(&alias),
                        Some(rel),
                        Some(&hash),
                        "external plugin failed; healthy core records preserved",
                        Some(
                            json!({"plugin_id": ext_id, "plugin_version": pver, "reason": err_msg}),
                        ),
                    )?;
                }
            }
        }
        if !upgraded_from.is_empty() && reason.is_none() {
            plugin_upgrades += 1;
            for (pid, old_ver) in &upgraded_from {
                let to_ver = registry.active_version(pid).unwrap_or("unknown");
                log_event(
                    &tx,
                    &run_id,
                    "info",
                    "plugin_upgrade",
                    Some(&alias),
                    Some(rel),
                    Some(&hash),
                    "plugin upgraded for affected asset",
                    Some(json!({
                        "plugin_id": pid,
                        "from_version": old_ver,
                        "to_version": to_ver,
                        "media": kind,
                        "subtype": subtype
                    })),
                )?;
            }
        }
        if is_enrichment_failure {
            // Preserve existing valid search visibility when adding optional attributes fails.
            let err_msg = reason.as_deref().unwrap_or("enrichment_failed");
            for attr in &req_applicable {
                if !existing_settled.contains(attr) {
                    let pver = registry.active_version(attr).unwrap_or("extract-3");
                    let extractor = builtin_legacy_extractor(attr);
                    tx.execute(
                        "INSERT INTO asset_attributes(hash,attribute,status,extractor,updated_at,detail,plugin_id,plugin_version)
                         VALUES(?,?,'failed',?,?,?,?,?)
                         ON CONFLICT(hash,attribute) DO UPDATE SET
                         status='failed',updated_at=excluded.updated_at,detail=excluded.detail,
                         plugin_id=excluded.plugin_id,plugin_version=excluded.plugin_version",
                        params![hash, attr, extractor, now, err_msg, attr, pver],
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
    if had_file_io_error {
        is_partial = true;
    }
    if is_partial {
        counts["filtered_out"] = json!(filtered_out);
        counts["deferred"] = json!(deferred);
        counts["partial"] = json!(1);
    }
    let elapsed_ms = start.elapsed().as_millis();
    let tx = c.transaction()?;
    if !is_partial {
        let removed = if include_all_files {
            let n = tx.execute(
                "UPDATE files SET present=0 WHERE alias=? AND generation!=? AND present=1",
                params![alias, generation],
            )?;
            tx.execute(
                "UPDATE observations SET status='historical' WHERE alias=? AND last_generation!=? AND status='current'",
                params![alias, generation],
            )?;
            n
        } else {
            let n = tx.execute(
                "UPDATE files SET present=0 WHERE alias=? AND generation!=? AND present=1 AND (hash IS NULL OR hash NOT IN (SELECT hash FROM assets WHERE media='other'))",
                params![alias, generation],
            )?;
            tx.execute(
                "UPDATE observations SET status='historical' WHERE alias=? AND last_generation!=? AND status='current' AND hash NOT IN (SELECT hash FROM assets WHERE media='other')",
                params![alias, generation],
            )?;
            n
        };
        if removed > 0 {
            counts["removed"] = json!(removed as u64);
        }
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
            "sha_only": plan.sha_only,
            "include_all_files": include_all_files,
            "enumeration_complete": enumeration_complete,
            "walk_errors": walk_res.walk_errors,
            "retried_recoveries": walk_res.retried_recoveries,
            "selection_scope": selection_scope
        })),
    )?;
    tx.execute("UPDATE revision SET n=n+1", [])?;
    tx.commit()?;

    let mut out = json!({
        "run_id": run_id,
        "counts": counts,
        "errors": errors,
        "elapsed_ms": elapsed_ms,
        "policy": policy,
        "plugin_upgrades": plugin_upgrades,
        "plugins_run": plugins_run,
        "enumeration_complete": enumeration_complete,
        "enumeration_errors": walk_res.enumeration_errors,
        "retried_recoveries": walk_res.retried_recoveries,
        "include_all_files": include_all_files,
        "selection_scope": selection_scope
    });
    if !subdir_labels.is_empty() {
        out["subdirs"] = json!(subdir_labels);
    }
    if !exclude_labels.is_empty() {
        out["excludes"] = json!(exclude_labels);
    }
    if let Some(sess) = staged_session {
        let manifest = storage::publish_staged_write(sess, c, &run_id, &alias)?;
        out["storage"] = json!("staged");
        out["manifest"] = manifest;
        out["warnings"] = json!(warnings);
        out["attributes"] = json!(attr_list);
        out["attributes_spec"] = json!(attr_spec_list);
        out["sha_only"] = json!(plan.sha_only);
        out["partial"] = json!(is_partial);
    } else if is_partial
        || opts.attributes.is_some()
        || opts.plugins.is_some()
        || !warnings.is_empty()
        || !enumeration_complete
        || include_all_files
    {
        out["storage"] = json!("local");
        out["attributes"] = json!(attr_list);
        out["attributes_spec"] = json!(attr_spec_list);
        out["sha_only"] = json!(plan.sha_only);
        out["partial"] = json!(is_partial);
        if !warnings.is_empty() {
            out["warnings"] = json!(warnings);
        }
    }

    let code = if counts["failed"] != 0 || had_plugin_failure || !enumeration_complete {
        4
    } else {
        0
    };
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
            plugins: None,
            min_size: None,
            sort: SortOrder::Name,
            max_files: None,
            no_prune: false,
            allow_home_in_root: false,
            subdirs: vec![],
            excludes: vec![],
            all_files: false,
            debug: false,
            stride_ms: 5000,
            human: false,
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

    #[test]
    fn arbitrary_file_other_never_applicable() {
        let g = parse_attribute_plan(&opts_with(
            Some("metadata,native_text,ocr,visual_embed"),
            false,
            false,
        ))
        .unwrap();
        let (app, na) = g.resolve_for("other", "other");
        assert!(app.is_empty());
        assert_eq!(na.len(), 4);
        assert!(!is_applicable("metadata", "other", "other"));
        assert_eq!(file_subtype(Path::new("archive.zip"), "other"), "other");
        assert_eq!(file_subtype(Path::new("archive.zip"), "archive"), "zip");
        assert_eq!(file_subtype(Path::new("bundle.tgz"), "archive"), "tar");
        assert_eq!(file_subtype(Path::new("mail.eml"), "email"), "eml");
        assert_eq!(file_subtype(Path::new("mail.mbox"), "email"), "mbox");
        assert_eq!(file_subtype(Path::new("sheet.xlsx"), "document"), "xlsx");
        assert_eq!(file_subtype(Path::new("data.csv"), "document"), "csv");
        assert_eq!(media(Path::new("mail.eml")), Some("email"));
        assert_eq!(media(Path::new("archive.zip")), Some("archive"));
        assert_eq!(media(Path::new("backup.7z")), None);
        assert!(is_applicable("native_text", "email", "eml"));
        assert!(is_applicable("native_text", "archive", "zip"));
        assert!(is_applicable("native_text", "document", "xlsx"));
        assert!(!is_applicable("ocr", "email", "eml"));
        assert!(!is_applicable("ocr", "archive", "zip"));
        assert_eq!(classify_file(Path::new("blob"), true), Some("other"));
        assert_eq!(classify_file(Path::new("blob"), false), None);
    }

    struct MockFs {
        dirs: BTreeMap<PathBuf, Vec<RawEntry>>,
        sizes: BTreeMap<PathBuf, u64>,
        fail_remaining: std::sync::Mutex<BTreeMap<PathBuf, (u32, i32)>>,
    }

    impl TreeFs for MockFs {
        fn read_dir(&self, dir: &Path) -> io::Result<ReadDirBatch> {
            let mut fr = self.fail_remaining.lock().unwrap();
            if let Some((rem, code)) = fr.get_mut(dir) {
                if *rem > 0 {
                    *rem -= 1;
                    return Err(io::Error::from_raw_os_error(*code));
                }
            }
            Ok(ReadDirBatch {
                entries: self.dirs.get(dir).cloned().unwrap_or_default(),
                errors: Vec::new(),
            })
        }
        fn file_len(&self, path: &Path) -> io::Result<Option<u64>> {
            Ok(self.sizes.get(path).copied())
        }
    }

    fn make_mock() -> MockFs {
        let root = PathBuf::from("/mock");
        let flacky = root.join("flaky_dir");
        let big = root.join("big.bin");
        let nested = flacky.join("nested.zip");
        let mut dirs = BTreeMap::new();
        dirs.insert(
            root.clone(),
            vec![
                RawEntry {
                    path: big.clone(),
                    name: "big.bin".into(),
                    kind: EntryKind::File,
                    size: None,
                },
                RawEntry {
                    path: flacky.clone(),
                    name: "flaky_dir".into(),
                    kind: EntryKind::Dir,
                    size: None,
                },
            ],
        );
        dirs.insert(
            flacky,
            vec![RawEntry {
                path: nested.clone(),
                name: "nested.zip".into(),
                kind: EntryKind::File,
                size: None,
            }],
        );
        let mut sizes = BTreeMap::new();
        sizes.insert(big, 2_000_000);
        sizes.insert(nested, 5_000_000);
        MockFs {
            dirs,
            sizes,
            fail_remaining: std::sync::Mutex::new(BTreeMap::new()),
        }
    }

    #[test]
    fn mock_statted_dir_enoent_transient_recovers() {
        let m = make_mock();
        m.fail_remaining
            .lock()
            .unwrap()
            .insert(PathBuf::from("/mock/flaky_dir"), (2, libc::ENOENT));
        let mut errs = 0;
        let wr = walk_tree_resilient(
            &m,
            Path::new("/mock"),
            &[PathBuf::from("/mock")],
            Path::new("/state"),
            false,
            &BTreeSet::new(),
            true,
            Some(1_000_000),
            &[Duration::ZERO, Duration::ZERO],
            &mut |_| errs += 1,
            &mut |_, _, _| {},
        )
        .unwrap();
        assert_eq!(errs, 0);
        assert_eq!(wr.walk_errors, 0);
        assert_eq!(wr.retried_recoveries, 1);
        assert_eq!(wr.paths.len(), 2);
        // big.bin is `other`; nested.zip is now a recognized `archive` media type.
        assert_eq!(wr.other_files, 1);
    }

    #[test]
    fn mock_statted_dir_enoent_persistent_reports_incomplete() {
        let m = make_mock();
        m.fail_remaining
            .lock()
            .unwrap()
            .insert(PathBuf::from("/mock/flaky_dir"), (5, libc::ENOENT));
        let mut seen_errs = Vec::new();
        let wr = walk_tree_resilient(
            &m,
            Path::new("/mock"),
            &[PathBuf::from("/mock")],
            Path::new("/state"),
            false,
            &BTreeSet::new(),
            true,
            Some(1_000_000),
            &[Duration::ZERO, Duration::ZERO],
            &mut |ee| seen_errs.push(ee.clone()),
            &mut |_, _, _| {},
        )
        .unwrap();
        assert_eq!(wr.walk_errors, 1);
        assert_eq!(wr.enumeration_errors.len(), 1);
        assert_eq!(wr.enumeration_errors[0].path, "flaky_dir");
        assert_eq!(wr.enumeration_errors[0].stage, "read_dir");
        assert_eq!(wr.enumeration_errors[0].os_error, Some(libc::ENOENT));
        assert_eq!(wr.enumeration_errors[0].attempts, 3);
        assert_eq!(seen_errs.len(), 1);
        assert_eq!(wr.paths.len(), 1);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn real_fs_bulk_reads_types_and_exact_sizes() {
        let dir = std::env::temp_dir().join(format!("sift-bulk-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("sub")).unwrap();
        let f_path = dir.join("sample.bin");
        fs::write(&f_path, vec![0x42u8; 12345]).unwrap();
        std::os::unix::fs::symlink(&f_path, dir.join("link.bin")).unwrap();
        let fifo_c = std::ffi::CString::new(dir.join("pipe").to_str().unwrap()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(fifo_c.as_ptr(), 0o600) }, 0);

        let batch = RealFs.read_dir(&dir).unwrap();
        let _ = fs::remove_dir_all(&dir);
        assert!(batch.errors.is_empty());
        let by_name: BTreeMap<String, &RawEntry> = batch
            .entries
            .iter()
            .map(|e| (e.name.to_string_lossy().into_owned(), e))
            .collect();
        assert_eq!(by_name["sub"].kind, EntryKind::Dir);
        assert_eq!(by_name["sub"].size, None);
        assert_eq!(by_name["sample.bin"].kind, EntryKind::File);
        assert_eq!(by_name["sample.bin"].size, Some(12345));
        assert_eq!(by_name["link.bin"].kind, EntryKind::Symlink);
        assert_eq!(by_name["link.bin"].size, None);
        assert_eq!(by_name["pipe"].kind, EntryKind::Other);
        assert_eq!(by_name["pipe"].size, None);
    }
}
