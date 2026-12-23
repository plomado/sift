"""Reusable, local-only, content-isolated Sift benchmark harness."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

HARNESS_VERSION = "2.0.0"
REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC100_MANIFEST = REPO_ROOT / "tools" / "public100.json"
DEFAULT_RUNTIME = Path.home() / "Library" / "Application Support" / "Plomado" / "Sift" / "0.1-2"
DEFAULT_SIFT_BIN = Path.home() / ".local" / "bin" / "sift"
DEFAULT_TIMING_LOCK = Path.home() / "Library" / "Application Support" / "Plomado" / "Sift" / ".bench-timing.lock"
FORBIDDEN_ROOTS = (
    REPO_ROOT,
    Path("/Volumes/share"),
)


class BenchmarkLockContentionError(RuntimeError):
    """Raised when another benchmark run holds the exclusive timing coordination lock."""


def _is_within(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def guard_work_dir(raw: Path | str) -> Path:
    """Refuse symlinks, Git checkout paths, and /Volumes/share paths."""
    p = Path(raw).expanduser()
    # Check symlink status on the raw path and any existing ancestors before resolving.
    probe = p if p.is_absolute() else Path.cwd() / p
    for anc in (probe, *probe.parents):
        if anc.exists() or anc.is_symlink():
            if anc.is_symlink():
                # Permit macOS system top-level symlinks like /var -> /private/var or /tmp -> /private/tmp.
                if anc not in (Path("/var"), Path("/tmp"), Path("/etc")):
                    raise ValueError(f"Refusing symlink path in benchmark work dir: {anc}")
    resolved = probe.resolve()
    for forbidden in FORBIDDEN_ROOTS:
        fres = forbidden.resolve() if forbidden.exists() else forbidden
        if _is_within(resolved, fres) or _is_within(resolved, forbidden):
            raise ValueError(f"Benchmark work dir must stay outside forbidden path: {forbidden}")
    return resolved


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private_json(path: Path, payload: Any) -> Path:
    """Atomically write JSON with 0600 permissions."""
    ensure_private_dir(path.parent)
    data = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
        os.chmod(path, 0o600)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


def append_private_jsonl(path: Path, payload: Any) -> Path:
    """Append one compact JSON record to a 0600 JSONL file."""
    ensure_private_dir(path.parent)
    line = json.dumps(payload, sort_keys=True) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(path), flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)
    return path


def _validate_no_symlinks(raw: Path) -> Path:
    probe = raw.expanduser()
    if not probe.is_absolute():
        probe = Path.cwd() / probe
    for anc in (probe, *probe.parents):
        if anc.exists() or anc.is_symlink():
            if anc.is_symlink() and anc not in (Path("/var"), Path("/tmp"), Path("/etc")):
                raise ValueError(f"Refusing symlink path in benchmark timing lock: {anc}")
    return probe.resolve()


@contextmanager
def timing_coordination_lock(
    lock_path: Path | None = None,
    *,
    wait: bool = True,
    timeout_s: float = 300.0,
) -> Iterator[dict[str, Any]]:
    """Serialize benchmark timing runs across processes via an exclusive 0600 flock file."""
    env_lock = os.environ.get("SIFT_BENCH_LOCK")
    target = Path(lock_path) if lock_path is not None else (Path(env_lock) if env_lock else DEFAULT_TIMING_LOCK)
    resolved = _validate_no_symlinks(target)
    ensure_private_dir(resolved.parent)
    open_flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(resolved), open_flags, 0o600)
    os.fchmod(fd, 0o600)
    t0 = time.monotonic()
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                elapsed = time.monotonic() - t0
                if not wait:
                    raise BenchmarkLockContentionError(
                        f"Benchmark timing lock is busy: {resolved} (re-run without --no-wait-lock or wait for active run)"
                    )
                if elapsed >= timeout_s:
                    raise BenchmarkLockContentionError(
                        f"Timed out after {timeout_s:.1f}s waiting for benchmark timing lock: {resolved}"
                    )
                time.sleep(0.05)
        wait_ms = (time.monotonic() - t0) * 1000.0
        meta = json.dumps({"pid": os.getpid(), "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n"
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, meta.encode("utf-8"))
        yield {
            "lock_coordinated": True,
            "lock_path": str(resolved),
            "lock_wait_ms": round(wait_ms, 2),
        }
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
