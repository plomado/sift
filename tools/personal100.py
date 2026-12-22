"""Explicit, local-only 100-file trial. No upload, discovery or persistent catalog."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def inventory(root):
    entries = {}
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        for name in list(dirs) + files:
            path = Path(folder) / name
            if path.is_symlink():
                raise ValueError("links are not supported")
            if name in dirs:
                if name.startswith(".") or name.lower().endswith(".photoslibrary"):
                    dirs.remove(name)
                continue
            if name.startswith("."):
                continue
            if not path.is_file():
                raise ValueError("not a regular file")
            entries[path] = path.stat().st_size
            if len(entries) > 100:
                raise ValueError("more than 100 files")
    if len(entries) != 100:
        raise ValueError("expected 100 non-hidden regular files")
    return entries


def fail(error):
    raise ValueError("folder unavailable")


def fingerprints(entries):
    result = {}
    for path in entries:
        with path.open("rb") as stream:
            result[path] = hashlib.file_digest(stream, "sha256").digest()
    return result


def main():
    if len(sys.argv) != 3:
        raise ValueError("expected Sift executable and a folder containing 100 files")
    src = Path(sys.argv[2])
    if src.is_symlink() or not src.is_dir():
        raise ValueError("select a local directory")
    root = src.resolve()
    if any(p.suffix.lower() == ".photoslibrary" for p in [root, *root.parents]):
        raise ValueError("use a folder of exported originals")
    repo = Path(__file__).resolve().parents[1]
    private = Path(tempfile.gettempdir()).resolve()
    if (
        private == root
        or root in private.parents
        or repo == private
        or repo in private.parents
    ):
        raise ValueError("select a separate temporary directory")
    with tempfile.TemporaryDirectory(prefix="sift-private-", dir=private) as home:
        env = dict(os.environ, SIFT_PYTHON=sys.executable, SIFT_HOME=home)

        def call(*args):
            p = subprocess.run(
                [sys.argv[1], *args],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            if p.returncode not in (0, 4):
                raise ValueError(
                    "Sift could not run. Check doctor, directory permissions and available storage."
                )
            return json.loads(p.stdout)

        args = ["index", str(root), "--ocr", "--embed"]
        counts = call(*args, "--dry-run")["counts"]
        if counts["supported"] != 100 or counts["unsupported"]:
            raise ValueError(
                "expected exactly 100 supported files and no unsupported files"
            )
        before = fingerprints(inventory(root))
        caps = call("doctor")
        if not all(caps.get(k) for k in ("ocr", "visual")):
            raise ValueError("OCR and visual support required")
        first = call(*args)
        repeat = call(*args)
        if before != fingerprints(inventory(root)):
            raise ValueError("source contents changed during test")
        print(
            json.dumps(
                dict(
                    counts=first["counts"],
                    first_ms=first["elapsed_ms"],
                    repeat_ms=repeat["elapsed_ms"],
                    unchanged=repeat["counts"]["unchanged"],
                    inputs_verified=True,
                )
            )
        )
        return 4 if first["counts"]["failed"] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as e:
        print(
            str(e)
            if type(e) is ValueError
            else "Private pilot failed. Check local files and runtime.",
            file=sys.stderr,
        )
        sys.exit(1)
