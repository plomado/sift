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
import time
from pathlib import Path

PLUGIN_ID = "audio_transcript"
PLUGIN_VERSION = "0.1.0-probation"
TOTAL_DEADLINE_S = 26.0  # Strictly below Rust host RUN_TIMEOUT (30s).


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


def _resolve_bin(env_name: str, fallback_name: str) -> tuple[str | None, str | None]:
    raw = os.environ.get(env_name, "").strip()
    if raw:
        p = Path(raw)
        if p.is_symlink() or not p.is_file() or not os.access(p, os.X_OK):
            return None, f"{fallback_name}_override_invalid"
        return str(p), None
    found = shutil.which(fallback_name)
    if not found:
        return None, f"{fallback_name.replace('-', '_')}_not_found"
    return found, None


def _run_once(req: dict) -> dict:
    deadline = time.monotonic() + TOTAL_DEADLINE_S
    model_raw = os.environ.get("SIFT_WHISPER_MODEL", "").strip()
    if not model_raw:
        return {"error": "whisper_model_env_missing"}
    model_path = Path(model_raw)
    if model_path.is_symlink() or not model_path.is_file():
        return {"error": "whisper_model_invalid_or_symlink"}

    whisper_bin, w_err = _resolve_bin("SIFT_WHISPER_BIN", "whisper-cli")
    if w_err:
        return {"error": w_err}
    ffmpeg_bin, f_err = _resolve_bin("SIFT_FFMPEG_BIN", "ffmpeg")
    if f_err:
        return {"error": f_err}

    src_raw = req.get("path", "")
    if not isinstance(src_raw, str) or not src_raw:
        return {"error": "source_invalid_or_symlink"}
    src = Path(src_raw)
    if src.is_symlink() or not src.is_file():
        return {"error": "source_invalid_or_symlink"}

    with tempfile.TemporaryDirectory(prefix="sift-whisper-") as td:
        tmp = Path(td)
        wav = tmp / "audio.wav"
        out_prefix = tmp / "tx"
        rem_ff = max(1.0, min(10.0, deadline - time.monotonic()))
        try:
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
                timeout=rem_ff,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"error": "audio_extract_timeout"}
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

        rem_wh = deadline - time.monotonic()
        if rem_wh <= 0.5:
            return {"error": "whisper_timeout"}
        try:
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
                timeout=rem_wh,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"error": "whisper_timeout"}
        json_out = Path(f"{out_prefix}.json")
        if wh.returncode != 0 or not json_out.is_file():
            return {"error": "whisper_transcribe_failed"}

        try:
            payload = json.loads(json_out.read_text(encoding="utf-8", errors="replace"))
        except (ValueError, json.JSONDecodeError):
            return {"error": "whisper_output_invalid_json"}
        if not isinstance(payload, dict):
            return {"error": "whisper_output_invalid_json"}
        raw_segs = payload.get("transcription") or []
        if not isinstance(raw_segs, list):
            return {"error": "whisper_output_invalid_json"}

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
        if not isinstance(seg, dict):
            continue
        offsets = seg.get("offsets") or {}
        if not isinstance(offsets, dict):
            continue
        try:
            s_ms = int(offsets.get("from", 0))
            e_ms = int(offsets.get("to", s_ms))
        except (ValueError, TypeError):
            continue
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
    try:
        req = json.loads(line)
    except (ValueError, json.JSONDecodeError):
        _emit({"error": "invalid_request_json"})
        return
    if not isinstance(req, dict):
        _emit({"error": "invalid_request_json"})
        return
    _emit(_run_once(req))


if __name__ == "__main__":
    main()
