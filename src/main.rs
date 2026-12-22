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
mod http;
mod ingest;
mod query;
use query::Search;

#[derive(Parser)]
#[command(version, about = "Local search for photos, footage and documents")]
struct Cli {
    /// Private catalog directory, disjoint from source roots and checkout
    #[arg(long, global = true, env = "SIFT_HOME")]
    home: Option<PathBuf>,
    /// Machine output (the default in this release)
    #[arg(long, global = true)]
    json: bool,
    #[command(subcommand)]
    command: Action,
}
#[derive(Subcommand)]
enum Action {
    /// Check offline worker dependencies without opening an archive
    Doctor,
    /// Index one explicit directory. Reuse the same flags to resume.
    Index(ingest::Index),
    Status,
    Duplicates,
    Search(Search),
    Why {
        hit_id: String,
    },
    Nearby {
        hit_id: String,
        #[arg(long, default_value_t = 30)]
        seconds: u32,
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
    ensure!(
        version == 1
            || (version == 0 && write && scalar(&conn, "SELECT count(*) FROM sqlite_master")? == 0),
        "unsupported catalog schema"
    );
    if write {
        conn.execute_batch("PRAGMA journal_mode=WAL;PRAGMA foreign_keys=ON;")?;
        if version == 0 {
            conn.execute_batch(include_str!("schema.sql"))?;
        }
    }
    Ok(conn)
}
fn scalar(c: &Connection, sql: &str) -> Result<i64> {
    Ok(c.query_row(sql, [], |r| r.get(0))?)
}
fn run() -> Result<(Value, i32)> {
    let cli = Cli::parse();
    if matches!(cli.command, Action::Doctor) {
        let mut w = Worker::start()?;
        w.call(json!({"probe":true,"ocr":false,"embed":false}))?;
        let ocr = w
            .call(json!({"probe":true,"ocr":true,"embed":false}))
            .is_ok();
        let visual = std::env::var_os("SIFT_MODELS").is_some()
            && w.call(json!({"probe":true,"ocr":false,"embed":true}))
                .is_ok();
        return Ok((
            json!({"worker":true,"ocr":ocr,"visual":visual,"version":env!("CARGO_PKG_VERSION")}),
            0,
        ));
    }
    let home = canonical_new(
        &cli.home
            .or_else(|| {
                std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share/plomado/sift"))
            })
            .context("specify --home")?,
    )?;
    checkout_guard(&home)?;
    if let Action::Index(opts) = cli.command {
        return ingest::index(&home, opts);
    }
    let c = open(&home, false)?;
    c.execute_batch("BEGIN")?;
    let value = match cli.command {
        Action::Status => query::status(&c)?,
        Action::Duplicates => query::duplicates(&c)?,
        Action::Search(q) => query::search(&c, &q, &mut None)?,
        Action::Why { hit_id } => query::inspect(&c, &hit_id, None)?,
        Action::Nearby { hit_id, seconds } => query::inspect(&c, &hit_id, Some(seconds))?,
        Action::Serve { port } => {
            drop(c);
            http::serve(&home, port)?;
            Value::Null
        }
        _ => unreachable!(),
    };
    Ok((value, 0))
}
fn main() {
    // Limit all new state, SQLite side files, and child-created files to this account.
    unsafe {
        libc::umask(0o077);
    }
    let code = match run() {
        Ok((value, code)) => {
            println!("{value}");
            code
        }
        Err(e) => {
            let msg = e.to_string();
            eprintln!("{}", json!({"error":msg}));
            if msg.starts_with("capability_unavailable") {
                3
            } else if msg.starts_with("invalid") {
                2
            } else {
                1
            }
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
        assert_eq!(scalar(&c, "PRAGMA user_version").unwrap(), 1);
        assert_eq!(scalar(&c, "SELECT n FROM revision").unwrap(), 0);
        assert_eq!(scalar(&c, "SELECT count(*) FROM words").unwrap(), 0);
    }
}
