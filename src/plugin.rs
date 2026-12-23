//! Modular, versioned plugin registry and secure external subprocess runner.
//!
//! Built-in core plugins (`metadata`, `native_text`, `ocr`, `visual_embed`) run
//! via Sift's isolated offline worker; `audio_transcript` is registered as an
//! optional probationary plugin (disabled by default, zero bundled downloads).
//! External plugins are discovered only from an explicit `--plugin-dir` (or
//! `SIFT_PLUGIN_DIR`), must be non-symlink, non-group/world-writable
//! executables, and never receive `SIFT_TOKEN`.

use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs;
use std::io::{Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

pub const PLUGIN_METADATA_VER: &str = "metadata/1.0.0";
pub const PLUGIN_NATIVE_TEXT_VER: &str = "native_text/3.1.0";
pub const PLUGIN_OCR_VER: &str = "ocr/1.4.0";
pub const PLUGIN_VISUAL_EMBED_VER: &str = "visual_embed/1.0.0";
pub const PLUGIN_AUDIO_TRANSCRIPT_ID: &str = "audio_transcript";
pub const PLUGIN_AUDIO_TRANSCRIPT_VER: &str = "audio_transcript/0.1.0-probation";

pub const CORE_BUILTIN_IDS: &[&str] = &["metadata", "native_text", "ocr", "visual_embed"];
pub const REFUSED_UNPROVEN_IDS: &[&str] = &["objects", "summary_plain", "summary_deep"];

const MANIFEST_TIMEOUT: Duration = Duration::from_secs(5);
const MANIFEST_MAX_BYTES: usize = 64 * 1024;
const RUN_TIMEOUT: Duration = Duration::from_secs(30);
const RUN_MAX_BYTES: usize = 4 * 1024 * 1024;
const MAX_RECORDS_PER_ASSET: usize = 2_000;
const MAX_RECORD_TEXT_CHARS: usize = 450_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PluginKind {
    Builtin,
    External,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PluginStatus {
    Core,
    OptionalProbationary,
}

#[derive(Clone, Debug, Serialize)]
pub struct PluginSpec {
    pub id: String,
    pub version: String,
    pub kind: PluginKind,
    pub status: PluginStatus,
    pub enabled_by_default: bool,
    pub attribute: String,
    pub media: Vec<String>,
    pub subtypes: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub command: Option<PathBuf>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub probation_rule: Option<String>,
    pub description: String,
    pub provider_available: bool,
}

impl PluginSpec {
    pub fn applies_to(&self, media: &str, subtype: &str) -> bool {
        if media == "other" {
            return false;
        }
        if !self.subtypes.is_empty() {
            return self.subtypes.iter().any(|s| s == subtype);
        }
        if !self.media.is_empty() {
            return self.media.iter().any(|m| m == media);
        }
        false
    }
}

#[derive(Clone, Debug)]
pub struct PluginRegistry {
    plugins: BTreeMap<String, PluginSpec>,
    plugin_dir: Option<PathBuf>,
}

impl PluginRegistry {
    pub fn with_builtins() -> Self {
        let mut plugins = BTreeMap::new();
        plugins.insert(
            "metadata".to_string(),
            PluginSpec {
                id: "metadata".to_string(),
                version: PLUGIN_METADATA_VER.to_string(),
                kind: PluginKind::Builtin,
                status: PluginStatus::Core,
                enabled_by_default: true,
                attribute: "metadata".to_string(),
                media: vec![
                    "photo".into(),
                    "video".into(),
                    "document".into(),
                    "email".into(),
                    "archive".into(),
                ],
                subtypes: vec![],
                command: None,
                probation_rule: None,
                description: "Read-only file timestamps, EXIF capture date, and GPS coordinates."
                    .into(),
                provider_available: true,
            },
        );
        plugins.insert(
            "native_text".to_string(),
            PluginSpec {
                id: "native_text".to_string(),
                version: PLUGIN_NATIVE_TEXT_VER.to_string(),
                kind: PluginKind::Builtin,
                status: PluginStatus::Core,
                enabled_by_default: true,
                attribute: "native_text".to_string(),
                media: vec!["document".into(), "email".into(), "archive".into()],
                subtypes: vec![
                    "pdf".into(),
                    "docx".into(),
                    "txt".into(),
                    "md".into(),
                    "csv".into(),
                    "json".into(),
                    "html".into(),
                    "xml".into(),
                    "xlsx".into(),
                    "eml".into(),
                    "mbox".into(),
                    "zip".into(),
                    "tar".into(),
                ],
                command: None,
                probation_rule: None,
                description: "Zero-dependency offline text, email, structured, spreadsheet, and read-only archive extraction.".into(),
                provider_available: true,
            },
        );
        plugins.insert(
            "ocr".to_string(),
            PluginSpec {
                id: "ocr".to_string(),
                version: PLUGIN_OCR_VER.to_string(),
                kind: PluginKind::Builtin,
                status: PluginStatus::Core,
                enabled_by_default: true,
                attribute: "ocr".to_string(),
                media: vec!["photo".into(), "video".into(), "document".into()],
                subtypes: vec!["photo".into(), "video".into(), "pdf".into()],
                command: None,
                probation_rule: None,
                description: "Offline Tesseract OCR with dark-slate auto-inversion, small-angle deskew, and targeted financial fallback.".into(),
                provider_available: true,
            },
        );
        plugins.insert(
            "visual_embed".to_string(),
            PluginSpec {
                id: "visual_embed".to_string(),
                version: PLUGIN_VISUAL_EMBED_VER.to_string(),
                kind: PluginKind::Builtin,
                status: PluginStatus::Core,
                enabled_by_default: true,
                attribute: "visual_embed".to_string(),
                media: vec!["photo".into(), "video".into()],
                subtypes: vec!["photo".into(), "video".into()],
                command: None,
                probation_rule: None,
                description: "Offline CLIP visual embeddings for photo and video-frame search."
                    .into(),
                provider_available: true,
            },
        );
        plugins.insert(
            PLUGIN_AUDIO_TRANSCRIPT_ID.to_string(),
            PluginSpec {
                id: PLUGIN_AUDIO_TRANSCRIPT_ID.to_string(),
                version: PLUGIN_AUDIO_TRANSCRIPT_VER.to_string(),
                kind: PluginKind::Builtin,
                status: PluginStatus::OptionalProbationary,
                enabled_by_default: false,
                attribute: PLUGIN_AUDIO_TRANSCRIPT_ID.to_string(),
                media: vec!["video".into(), "audio".into()],
                subtypes: vec![],
                command: None,
                probation_rule: Some(
                    "Optional probationary plugin: disabled by default with zero bundled downloads. Must prove retrieval value on a real footage search via an explicit local external provider before graduating."
                        .into(),
                ),
                description: "Optional spoken-audio transcription plugin (no bundled model)."
                    .into(),
                provider_available: false,
            },
        );
        Self {
            plugins,
            plugin_dir: None,
        }
    }

    pub fn load(plugin_dir: Option<&Path>) -> Result<Self> {
        let mut reg = Self::with_builtins();
        if let Some(dir) = plugin_dir {
            reg.load_external_dir(dir)?;
        }
        Ok(reg)
    }

    pub fn plugin_dir(&self) -> Option<&Path> {
        self.plugin_dir.as_deref()
    }

    pub fn get(&self, id: &str) -> Option<&PluginSpec> {
        self.plugins.get(id)
    }

    pub fn list(&self) -> Vec<&PluginSpec> {
        self.plugins.values().collect()
    }

    pub fn active_version(&self, id: &str) -> Option<&str> {
        self.plugins.get(id).map(|p| p.version.as_str())
    }

    pub fn is_core_builtin(id: &str) -> bool {
        CORE_BUILTIN_IDS.contains(&id)
    }

    pub fn is_external(&self, id: &str) -> bool {
        self.plugins
            .get(id)
            .is_some_and(|p| p.kind == PluginKind::External)
    }

    pub fn has_audio_transcript_provider(&self) -> bool {
        self.plugins
            .get(PLUGIN_AUDIO_TRANSCRIPT_ID)
            .is_some_and(|p| p.provider_available && p.command.is_some())
    }

    fn load_external_dir(&mut self, dir_raw: &Path) -> Result<()> {
        validate_plugin_dir_path(dir_raw)?;
        let dir = dir_raw
            .canonicalize()
            .with_context(|| format!("invalid plugin_dir: {}", dir_raw.display()))?;
        let mut entries: Vec<PathBuf> = Vec::new();
        for ent in fs::read_dir(&dir)
            .with_context(|| format!("invalid plugin_dir unreadable: {}", dir.display()))?
        {
            let ent = ent?;
            let name = ent.file_name();
            if name.to_string_lossy().starts_with('.') {
                continue;
            }
            entries.push(ent.path());
        }
        entries.sort();
        for path in entries {
            let meta = fs::symlink_metadata(&path)
                .with_context(|| format!("invalid plugin entry: {}", path.display()))?;
            ensure!(
                !meta.file_type().is_symlink(),
                "invalid: refusing symlink plugin executable '{}'",
                path.display()
            );
            if meta.file_type().is_dir() {
                continue;
            }
            ensure!(
                meta.file_type().is_file(),
                "invalid: plugin entry '{}' is not a regular file",
                path.display()
            );
            let mode = meta.mode();
            ensure!(
                (mode & 0o022) == 0,
                "invalid: refusing group/world-writable plugin '{}'",
                path.display()
            );
            ensure!(
                (mode & 0o111) != 0,
                "invalid: plugin '{}' is not executable",
                path.display()
            );
            let spec = probe_external_plugin(&path)?;
            if Self::is_core_builtin(&spec.id) {
                bail!(
                    "invalid: external plugin '{}' cannot override core built-in plugin",
                    spec.id
                );
            }
            if REFUSED_UNPROVEN_IDS.contains(&spec.id.as_str()) {
                bail!(
                    "capability_unavailable: plugin '{}' is unproven and blocked unless a real usage loop proves it helps find a file",
                    spec.id
                );
            }
            self.plugins.insert(spec.id.clone(), spec);
        }
        self.plugin_dir = Some(dir);
        Ok(())
    }
}

pub fn validate_plugin_dir_path(dir_raw: &Path) -> Result<()> {
    for comp in dir_raw.components() {
        ensure!(
            comp != Component::ParentDir,
            "invalid: avoid '..' in plugin_dir"
        );
    }
    let meta = fs::symlink_metadata(dir_raw)
        .with_context(|| format!("invalid plugin_dir: {}", dir_raw.display()))?;
    ensure!(
        !meta.file_type().is_symlink(),
        "invalid: refusing symlink plugin_dir '{}'",
        dir_raw.display()
    );
    ensure!(
        meta.file_type().is_dir(),
        "invalid: plugin_dir '{}' is not a directory",
        dir_raw.display()
    );
    ensure!(
        (meta.mode() & 0o022) == 0,
        "invalid: refusing group/world-writable plugin_dir '{}'",
        dir_raw.display()
    );
    Ok(())
}

pub fn validate_plugin_dir_separate(plugin_dir: &Path, roots: &[PathBuf]) -> Result<()> {
    let p = plugin_dir.canonicalize()?;
    for r in roots {
        if let Ok(rc) = r.canonicalize() {
            ensure!(
                !p.starts_with(&rc) && !rc.starts_with(&p),
                "invalid: plugin_dir overlaps source root"
            );
        }
    }
    Ok(())
}

pub fn valid_plugin_id(id: &str) -> bool {
    let bytes = id.as_bytes();
    if !(2..=64).contains(&bytes.len()) {
        return false;
    }
    if !bytes[0].is_ascii_lowercase() && !bytes[0].is_ascii_digit() {
        return false;
    }
    bytes
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'_' || *b == b'-')
}

pub fn normalize_plugin_version(id: &str, raw_ver: &str) -> Result<String> {
    let v = raw_ver.trim();
    ensure!(
        !v.is_empty() && v.len() <= 96 && !v.contains('\0') && !v.chars().any(char::is_whitespace),
        "invalid: malformed plugin version '{raw_ver}'"
    );
    let prefix = format!("{id}/");
    if v.starts_with(&prefix) {
        ensure!(
            v.len() > prefix.len(),
            "invalid: empty version suffix for plugin '{id}'"
        );
        Ok(v.to_string())
    } else {
        Ok(format!("{prefix}{v}"))
    }
}

pub fn legacy_extractor_to_plugin(extractor: &str, attribute: &str) -> (String, String) {
    let version = match extractor {
        "metadata-1" => PLUGIN_METADATA_VER.to_string(),
        "extract-2" => "native_text/2.0.0".to_string(),
        "extract-3" => "native_text/3.0.0".to_string(),
        "tesseract-eng-1" => "ocr/1.0.0".to_string(),
        "clip-vit-base-patch32-int8-6b7c523-pre1" => PLUGIN_VISUAL_EMBED_VER.to_string(),
        other if other.contains('/') => other.to_string(),
        other => format!("{attribute}/{other}"),
    };
    (attribute.to_string(), version)
}

#[derive(Deserialize)]
struct ManifestPayload {
    id: String,
    version: String,
    #[serde(default)]
    media: Vec<String>,
    #[serde(default)]
    subtypes: Vec<String>,
    #[serde(default)]
    description: String,
    #[serde(default)]
    enabled_by_default: Option<bool>,
}

fn read_bounded_with_timeout(
    mut cmd: Command,
    stdin_payload: Option<&[u8]>,
    timeout: Duration,
    max_bytes: usize,
) -> Result<Vec<u8>> {
    cmd.env_remove("SIFT_TOKEN")
        .stdin(if stdin_payload.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let mut child = cmd
        .spawn()
        .context("capability_unavailable: failed to launch plugin process")?;
    if let Some(payload) = stdin_payload {
        if let Some(mut si) = child.stdin.take() {
            let _ = si.write_all(payload);
        }
    }
    let stdout = child
        .stdout
        .take()
        .context("capability_unavailable: plugin stdout unavailable")?;
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let mut buf = Vec::new();
        let mut limited = stdout.take((max_bytes as u64) + 1);
        let res = limited.read_to_end(&mut buf).map(|_| buf);
        let _ = tx.send(res);
    });
    let deadline = Instant::now() + timeout;
    let buf = loop {
        match rx.try_recv() {
            Ok(Ok(data)) => break data,
            Ok(Err(e)) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(e.into());
            }
            Err(mpsc::TryRecvError::Disconnected) => {
                let _ = child.kill();
                let _ = child.wait();
                bail!("capability_unavailable: plugin stdout closed unexpectedly");
            }
            Err(mpsc::TryRecvError::Empty) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    bail!("plugin_timeout");
                }
                thread::sleep(Duration::from_millis(10));
            }
        }
    };
    if buf.len() > max_bytes {
        let _ = child.kill();
        let _ = child.wait();
        bail!("plugin_output_limit: plugin stdout exceeded {max_bytes} bytes");
    }
    let status = loop {
        if let Some(st) = child.try_wait()? {
            break st;
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            bail!("plugin_timeout");
        }
        thread::sleep(Duration::from_millis(10));
    };
    ensure!(
        status.success(),
        "plugin_failed: exited with status {:?}",
        status.code()
    );
    Ok(buf)
}

fn probe_external_plugin(path: &Path) -> Result<PluginSpec> {
    let mut cmd = Command::new(path);
    cmd.arg("--manifest");
    let raw = read_bounded_with_timeout(cmd, None, MANIFEST_TIMEOUT, MANIFEST_MAX_BYTES).map_err(
        |e| {
            let msg = e.to_string();
            if msg.starts_with("capability_unavailable:") {
                anyhow::anyhow!("{msg} (plugin: '{}')", path.display())
            } else {
                anyhow::anyhow!("invalid plugin manifest for '{}': {msg}", path.display())
            }
        },
    )?;
    let manifest: ManifestPayload = serde_json::from_slice(&raw)
        .with_context(|| format!("invalid plugin manifest JSON for '{}'", path.display()))?;
    let id = manifest.id.trim().to_ascii_lowercase();
    ensure!(
        valid_plugin_id(&id),
        "invalid: bad plugin id '{}' (expected [a-z0-9][a-z0-9_-]{{1,63}})",
        manifest.id
    );
    let version = normalize_plugin_version(&id, &manifest.version)?;
    let media: Vec<String> = manifest
        .media
        .into_iter()
        .map(|m| m.trim().to_ascii_lowercase())
        .filter(|m| !m.is_empty())
        .collect();
    let subtypes: Vec<String> = manifest
        .subtypes
        .into_iter()
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .collect();
    ensure!(
        !media.is_empty() || !subtypes.is_empty(),
        "invalid: plugin '{id}' manifest must declare at least one media or subtype"
    );
    let is_prob = id == PLUGIN_AUDIO_TRANSCRIPT_ID;
    Ok(PluginSpec {
        id: id.clone(),
        version,
        kind: PluginKind::External,
        status: if is_prob {
            PluginStatus::OptionalProbationary
        } else {
            PluginStatus::Core
        },
        enabled_by_default: if is_prob {
            false
        } else {
            manifest.enabled_by_default.unwrap_or(true)
        },
        attribute: id,
        media,
        subtypes,
        command: Some(path.to_path_buf()),
        probation_rule: if is_prob {
            Some(
                "Optional probationary plugin: must prove retrieval value on a real footage search before graduating."
                    .into(),
            )
        } else {
            None
        },
        description: if manifest.description.trim().is_empty() {
            format!("External local plugin ({})", path.display())
        } else {
            manifest.description.trim().to_string()
        },
        provider_available: true,
    })
}

#[derive(Clone, Debug)]
pub struct ExternalPluginRecord {
    pub locator: Value,
    pub text: String,
    pub kinds: Vec<String>,
    pub metadata: Value,
    pub evidence: Vec<Value>,
}

#[derive(Clone, Debug)]
pub struct ExternalRunOutput {
    pub plugin_id: String,
    pub plugin_version: String,
    pub records: Vec<ExternalPluginRecord>,
}

pub fn run_external_plugin(
    spec: &PluginSpec,
    path: &Path,
    sha256: &str,
    media: &str,
    subtype: &str,
) -> Result<ExternalRunOutput> {
    let exe = spec
        .command
        .as_ref()
        .context("capability_unavailable: external plugin executable missing")?;
    let req = json!({
        "op": "run",
        "path": path,
        "sha256": sha256,
        "media": media,
        "subtype": subtype
    });
    let mut payload = serde_json::to_vec(&req)?;
    payload.push(b'\n');
    let raw = read_bounded_with_timeout(
        Command::new(exe),
        Some(&payload),
        RUN_TIMEOUT,
        RUN_MAX_BYTES,
    )?;
    let resp: Value = serde_json::from_slice(&raw).context("invalid external plugin JSON")?;
    if let Some(err) = resp["error"].as_str() {
        let clean: String = err.chars().take(120).collect();
        bail!("plugin_error:{clean}");
    }
    let ok = resp
        .get("ok")
        .context("invalid external plugin output: missing ok object")?;
    let pid = ok["plugin_id"]
        .as_str()
        .context("invalid external plugin output: missing plugin_id")?;
    ensure!(
        pid == spec.id,
        "invalid external plugin output: plugin_id mismatch ({pid} != {})",
        spec.id
    );
    let raw_ver = ok["plugin_version"]
        .as_str()
        .context("invalid external plugin output: missing plugin_version")?;
    let norm_ver = normalize_plugin_version(&spec.id, raw_ver)?;
    ensure!(
        norm_ver == spec.version,
        "invalid external plugin output: plugin_version mismatch ({norm_ver} != {})",
        spec.version
    );
    let raw_records = ok["records"]
        .as_array()
        .context("invalid external plugin output: missing records array")?;
    ensure!(
        raw_records.len() <= MAX_RECORDS_PER_ASSET,
        "invalid external plugin output: too many records"
    );
    let mut records = Vec::with_capacity(raw_records.len());
    let mut seen_locators = std::collections::BTreeSet::new();
    for rec in raw_records {
        let obj = rec
            .as_object()
            .context("invalid external plugin output: record must be object")?;
        let locator = match obj.get("locator") {
            Some(v) if v.is_object() => v.clone(),
            None | Some(Value::Null) => json!({"type": "plugin", "plugin": spec.id}),
            Some(_) => bail!("invalid external plugin output: locator must be object"),
        };
        let loc_key = locator.to_string();
        ensure!(
            seen_locators.insert(loc_key),
            "invalid external plugin output: duplicate locator"
        );
        let text_raw = obj.get("text").and_then(Value::as_str).unwrap_or("");
        let text: String = text_raw.chars().take(MAX_RECORD_TEXT_CHARS).collect();
        let kinds: Vec<String> = obj
            .get("kinds")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .take(16)
                    .filter_map(Value::as_str)
                    .map(|s| s.trim().to_ascii_lowercase())
                    .filter(|s| !s.is_empty() && s.len() <= 32)
                    .collect()
            })
            .unwrap_or_default();
        let metadata = match obj.get("metadata") {
            Some(v) if v.is_object() => v.clone(),
            None | Some(Value::Null) => json!({}),
            Some(_) => bail!("invalid external plugin output: metadata must be object"),
        };
        let evidence: Vec<Value> = obj
            .get("evidence")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .take(64)
                    .filter(|v| v.is_object())
                    .cloned()
                    .collect()
            })
            .unwrap_or_default();
        records.push(ExternalPluginRecord {
            locator,
            text,
            kinds,
            metadata,
            evidence,
        });
    }
    Ok(ExternalRunOutput {
        plugin_id: spec.id.clone(),
        plugin_version: norm_ver,
        records,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn builtins_and_probation_defaults() {
        let reg = PluginRegistry::with_builtins();
        assert_eq!(reg.active_version("metadata"), Some(PLUGIN_METADATA_VER));
        assert_eq!(
            reg.active_version("native_text"),
            Some(PLUGIN_NATIVE_TEXT_VER)
        );
        assert_eq!(
            legacy_extractor_to_plugin("extract-3", "native_text"),
            ("native_text".to_string(), "native_text/3.0.0".to_string())
        );
        assert_eq!(reg.active_version("ocr"), Some(PLUGIN_OCR_VER));
        assert_eq!(
            reg.active_version("visual_embed"),
            Some(PLUGIN_VISUAL_EMBED_VER)
        );
        let at = reg.get("audio_transcript").unwrap();
        assert_eq!(at.status, PluginStatus::OptionalProbationary);
        assert!(!at.enabled_by_default);
        assert!(!at.provider_available);
        assert!(reg.get("objects").is_none());
        assert!(reg.get("summary_plain").is_none());
        assert!(reg.get("summary_deep").is_none());
    }

    #[test]
    fn applies_to_respects_media_and_subtypes() {
        let reg = PluginRegistry::with_builtins();
        assert!(reg.get("ocr").unwrap().applies_to("photo", "photo"));
        assert!(reg.get("ocr").unwrap().applies_to("document", "pdf"));
        assert!(!reg.get("ocr").unwrap().applies_to("document", "txt"));
        assert!(!reg.get("metadata").unwrap().applies_to("other", "other"));
        assert!(reg.get("native_text").unwrap().applies_to("email", "eml"));
        assert!(reg.get("native_text").unwrap().applies_to("archive", "zip"));
        assert!(!reg
            .get("visual_embed")
            .unwrap()
            .applies_to("document", "pdf"));
    }

    #[test]
    fn validates_ids_and_normalizes_versions() {
        assert!(valid_plugin_id("tagger_v1"));
        assert!(valid_plugin_id("audio_transcript"));
        assert!(!valid_plugin_id("BadCap"));
        assert!(!valid_plugin_id("../evil"));
        assert_eq!(
            normalize_plugin_version("tagger", "1.2.0").unwrap(),
            "tagger/1.2.0"
        );
        assert_eq!(
            normalize_plugin_version("tagger", "tagger/1.2.0").unwrap(),
            "tagger/1.2.0"
        );
        assert!(normalize_plugin_version("tagger", "tagger/").is_err());
    }

    #[test]
    fn refuses_symlink_and_world_writable_plugin() {
        let base = std::env::temp_dir().join(format!("sift-plugin-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        fs::set_permissions(&base, fs::Permissions::from_mode(0o700)).unwrap();

        let bad = base.join("writable.sh");
        fs::write(&bad, "#!/bin/sh\necho '{}'\n").unwrap();
        fs::set_permissions(&bad, fs::Permissions::from_mode(0o777)).unwrap();
        assert!(PluginRegistry::load(Some(&base)).is_err());
        fs::remove_file(&bad).unwrap();

        let target = base.join("real.sh");
        fs::write(&target, "#!/bin/sh\necho '{}'\n").unwrap();
        fs::set_permissions(&target, fs::Permissions::from_mode(0o700)).unwrap();
        let link = base.join("sym.sh");
        std::os::unix::fs::symlink(&target, &link).unwrap();
        assert!(PluginRegistry::load(Some(&base)).is_err());

        let _ = fs::remove_dir_all(&base);
    }
}
