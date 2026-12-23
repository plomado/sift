"""Reusable, local-only, content-isolated Sift benchmark harness."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

HARNESS_VERSION = "1.1.0"
REPO_ROOT = Path(__file__).resolve().parents[2]
PUBLIC100_MANIFEST = REPO_ROOT / "tools" / "public100.json"
DEFAULT_RUNTIME = Path.home() / "Library" / "Application Support" / "Plomado" / "Sift" / "0.1-2"
DEFAULT_SIFT_BIN = Path.home() / ".local" / "bin" / "sift"
FORBIDDEN_ROOTS = (
    REPO_ROOT,
    Path("/Volumes/share"),
)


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
