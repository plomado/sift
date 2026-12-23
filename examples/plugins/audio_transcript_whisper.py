#!/usr/bin/env python3
"""Optional probationary external plugin: local whisper-cli spoken-audio transcription.

ZERO bundled downloads. Disabled by default. Only runs when a user explicitly
passes --plugin-dir, sets SIFT_WHISPER_MODEL to an existing non-symlink local
model file, and opts in with --plugins ...,audio_transcript.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN_ID = "audio_transcript"
PLUGIN_VERSION = "0.1.0-probation"


def _emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def _manifest() -> None:
    _emit(
        {
            "id": PLUGIN_ID,
            "version": PLUGIN_VERSION,
            "media": ["video"],
            "enabled_by_default": False,
            "description": (
                "Optional local whisper-cli spoken-audio transcript plugin "
                "(user-supplied SIFT_WHISPER_MODEL; zero bundled downloads)."
            ),
        }
    )


def _run_once(req: dict) -> dict:
    model_raw = os.environ.get("SIFT_WHISPER_MODEL", "").strip()
    if not model_raw:
        return {"error": "whisper_model_env_missing"}
    model_path = Path(model_raw)
    if model_path.is_symlink() or not model_path.is_file():
        return {"error": "whisper_model_invalid_or_symlink"}

    whisper_bin = os.environ.get("SIFT_WHISPER_BIN", "").strip() or shutil.which("whisper-cli")
    ffmpeg_bin = os.environ.get("SIFT_FFMPEG_BIN", "").strip() or shutil.which("ffmpeg")
    if not whisper_bin:
        return {"error": "whisper_cli_not_found"}
    if not ffmpeg_bin:
        return {"error": "ffmpeg_not_found"}

    src_raw = req.get("path", "")
    src = Path(src_raw)
    if not src_raw or src.is_symlink() or not src.is_file():
        return {"error": "source_invalid_or_symlink"}

    with tempfile.TemporaryDirectory(prefix="sift-whisper-") as td:
        tmp = Path(td)
        wav = tmp / "audio.wav"
        out_prefix = tmp / "tx"
        ff = subprocess.run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(src),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(wav),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if ff.returncode != 0 or not wav.is_file() or wav.stat().st_size == 0:
            stderr_low = (ff.stderr or "").lower()
            if "does not contain any stream" in stderr_low or "matches no streams" in stderr_low:
                return {
                    "ok": {
                        "plugin_id": PLUGIN_ID,
                        "plugin_version": PLUGIN_VERSION,
                        "records": [],
                    }
                }
            return {"error": "audio_extract_failed"}

        wh = subprocess.run(
            [
                whisper_bin,
                "-m",
                str(model_path),
                "-f",
                str(wav),
                "-oj",
                "-of",
                str(out_prefix),
                "--no-prints",
            ],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        json_out = Path(f"{out_prefix}.json")
        if wh.returncode != 0 or not json_out.is_file():
            return {"error": "whisper_transcribe_failed"}

        payload = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
        raw_segs = payload.get("transcription") or []

    # Group short whisper segments into clean ~5-10s searchable chunks.
    chunks: list[dict] = []
    cur_start: int | None = None
    cur_end: int = 0
    cur_texts: list[str] = []

    def _flush() -> None:
        nonlocal cur_start, cur_end, cur_texts
        joined = " ".join(cur_texts).strip()
        if cur_start is not None and joined:
            chunks.append(
                {
                    "locator": {"type": "transcript", "at_ms": cur_start, "end_ms": cur_end},
                    "text": joined,
                    "kinds": ["transcript"],
                    "metadata": {
                        "engine": "whisper-cli",
                        "start_s": round(cur_start / 1000.0, 2),
                        "end_s": round(cur_end / 1000.0, 2),
                    },
                    "evidence": [],
                }
            )
        cur_start = None
        cur_end = 0
        cur_texts = []

    for seg in raw_segs:
        offsets = seg.get("offsets") or {}
        s_ms = int(offsets.get("from", 0))
        e_ms = int(offsets.get("to", s_ms))
        txt = " ".join(str(seg.get("text", "")).split())
        if not txt:
            continue
        if cur_start is None:
            cur_start = s_ms
            cur_end = e_ms
            cur_texts = [txt]
        elif (e_ms - cur_start) <= 10_000:
            cur_end = max(cur_end, e_ms)
            cur_texts.append(txt)
        else:
            _flush()
            cur_start = s_ms
            cur_end = e_ms
            cur_texts = [txt]
    _flush()

    return {
        "ok": {
            "plugin_id": PLUGIN_ID,
            "plugin_version": PLUGIN_VERSION,
            "records": chunks,
        }
    }


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--manifest":
        _manifest()
        return
    line = sys.stdin.readline()
    if not line.strip():
        _emit({"error": "empty_request"})
        return
    req = json.loads(line)
    _emit(_run_once(req))


if __name__ == "__main__":
    main()
