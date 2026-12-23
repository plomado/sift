"""Content-isolated local runner and transparent scorer for Sift benchmarks."""

from __future__ import annotations

import json
import math
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from . import (
    DEFAULT_RUNTIME,
    DEFAULT_SIFT_BIN,
    HARNESS_VERSION,
    append_private_jsonl,
    ensure_private_dir,
    guard_work_dir,
    sha256_file,
    timing_coordination_lock,
    write_private_json,
)
from .corpus import SPLITS, audit_leakage

UNSUPPORTED_CAPABILITIES = {
    "audio_transcription": {"status": "unsupported", "score": None, "reason": "No offline speech-to-text/transcript model installed (user-approval gated)."},
    "object_detection": {"status": "unsupported", "score": None, "reason": "Planned attribute 'objects' is unsupported (exit 3; user-approval gated)."},
    "ai_summaries": {"status": "unsupported", "score": None, "reason": "Planned attributes 'summary_plain'/'summary_deep' are unsupported (exit 3; user-approval gated)."},
}

SUBJECTIVE_DIMENSIONS = {
    "usefulness_ranking": {
        "status": "unscored_subjective",
        "score": None,
        "note": "Usefulness is subjective and intentionally not scored numerically; usefulness_tier counts are for coverage stratification only.",
    }
}

SUPPORTED_MODES = ("sha-only", "staged-sha-only", "full", "all-modes")
SUPPORTED_SPLITS = ("dev", "validation", "frozen_eval", "all")
SPLIT_ROLES = {
    "dev": "development",
    "validation": "validation_same_template",
    "frozen_eval": "frozen_evaluation_disjoint_templates",
}
GENERALIZATION_DISCLAIMER = (
    "Synthetic template/layout/scenario evaluation only; does not claim or prove real-world generalization."
)


def _ratio(num: int, den: int) -> dict[str, Any]:
    return {
        "numerator": num,
        "denominator": den,
        "rate": round(num / den, 6) if den > 0 else None,
    }


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    prec = tp / (tp + fp) if (tp + fp) > 0 else None
    rec = tp / (tp + fn) if (tp + fn) > 0 else None
    f1 = (2 * prec * rec / (prec + rec)) if (prec is not None and rec is not None and (prec + rec) > 0) else None
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 6) if prec is not None else None,
        "recall": round(rec, 6) if rec is not None else None,
        "f1": round(f1, 6) if f1 is not None else None,
    }


def _latency_stats(samples_ms: list[float]) -> dict[str, Any]:
    if not samples_ms:
        return {"count": 0, "min_ms": None, "p50_ms": None, "p95_ms": None, "mean_ms": None, "max_ms": None}
    vals = sorted(samples_ms)
    n = len(vals)
    p50 = vals[min(n - 1, int(math.floor(0.50 * (n - 1))))]
    p95 = vals[min(n - 1, int(math.ceil(0.95 * (n - 1))))]
    return {
        "count": n,
        "min_ms": round(vals[0], 3),
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "mean_ms": round(sum(vals) / n, 3),
        "max_ms": round(vals[-1], 3),
    }


def _resolve_env(sift_bin: Path | None, sift_python: Path | None, models_dir: Path | None) -> tuple[str, dict[str, str], bool]:
    binary = str((sift_bin or DEFAULT_SIFT_BIN).expanduser())
    if not Path(binary).is_file():
        raise FileNotFoundError(f"Sift binary not found: {binary}")
    env = os.environ.copy()
    py = sift_python or (DEFAULT_RUNTIME / "env" / "bin" / "python")
    if py.is_file():
        env["SIFT_PYTHON"] = str(py)
    else:
        env["SIFT_PYTHON"] = sys.executable
    md = models_dir or (DEFAULT_RUNTIME / "models")
    models_ok = False
    if md.is_dir() and all((md / fn).is_file() for fn in ("vision_model_quantized.onnx", "text_model_quantized.onnx", "tokenizer.json")):
        env["SIFT_MODELS"] = str(md)
        models_ok = True
    else:
        env.pop("SIFT_MODELS", None)
    return binary, env, models_ok


def _run_cmd(cmd: list[str], env: dict[str, str], timeout: int = 900) -> tuple[int, dict[str, Any], float]:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=timeout, check=False)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    parsed: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            parsed = {"_non_json": True}
    return proc.returncode, parsed, elapsed_ms


def _check_originals(corpus_dir: Path, recs: list[dict[str, Any]]) -> bool:
    for r in recs:
        p = corpus_dir / r["file_id"]
        if not p.is_file() or sha256_file(p) != r["sha256"]:
            return False
    return True


def _db_integrity(db_path: Path) -> bool:
    with sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True) as con:
        return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def _serve_query_session(binary: str, home: Path, env: dict[str, str], extra_args: list[str] | None = None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(32)
    cmd = [binary, "--home", str(home), *(extra_args or []), "serve", "--port", str(port)]
    proc = subprocess.Popen(
        cmd,
        env=dict(env, SIFT_TOKEN=token),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    opener = build_opener(ProxyHandler({}))

    def call(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], float]:
        req = Request(
            f"http://127.0.0.1:{port}/v1/search",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        t0 = time.perf_counter()
        with opener.open(req, timeout=60) as resp:
            data = json.load(resp)
        dt = (time.perf_counter() - t0) * 1000.0
        return data.get("hits", []), dt

    for _ in range(100):
        try:
            call({"limit": 1})
            return proc, call
        except URLError:
            time.sleep(0.05)
    proc.terminate()
    proc.wait(timeout=10)
    raise RuntimeError("Sift HTTP server failed to start for benchmark query pass")


def _score_sha_mode(
    binary: str,
    env: dict[str, str],
    corpus_dir: Path,
    gt: dict[str, Any],
    work_tmp: Path,
    staged: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    recs = gt["files"]
    by_id = {r["file_id"]: r for r in recs}
    sidecars_clean: bool | None = None
    logs_present: bool | None = None

    if staged:
        src_dir = work_tmp / "staged_src"
        shutil.copytree(corpus_dir, src_dir)
        home = src_dir / ".sift-catalog"
        stage_wd = ensure_private_dir(work_tmp / "stage_work")
        common = ["--home", str(home), "--storage", "staged", "--work-dir", str(stage_wd)]
        idx_args = ["--source", "bench", "--root", str(src_dir), "--allow-home-in-root", "--attributes", "none", "--debug"]
    else:
        src_dir = corpus_dir
        home = ensure_private_dir(work_tmp / "local_home")
        common = ["--home", str(home)]
        idx_args = ["--source", "bench", "--root", str(src_dir), "--attributes", "none", "--debug"]

    rc1, res1, wall1 = _run_cmd([binary, *common, "index", *idx_args], env=env)
    rc2, res2, wall2 = _run_cmd([binary, *common, "index", *idx_args], env=env)
    db_path = home / "catalog.sqlite3"
    integrity_ok = db_path.is_file() and _db_integrity(db_path)

    if staged:
        entries = {p.name for p in home.iterdir()} if home.is_dir() else set()
        sidecars_clean = entries == {"catalog.sqlite3", "sift-staged.json"}
        lrc, lout, _ = _run_cmd([binary, "--home", str(home), "--work-dir", str(stage_wd), "logs", "--limit", "50"], env=env)
        logs_present = lrc == 0 and int(lout.get("total", 0)) >= len(recs)

    # Verify size-desc --min-size 1M --max-files 5 ranking via dry-run.
    dry_home = ensure_private_dir(work_tmp / "dry_home")
    drc, dout, _ = _run_cmd(
        [
            binary, "--home", str(dry_home), "index", "--source", "bench", "--root", str(src_dir),
            *(["--exclude", ".sift-catalog"] if staged else []),
            "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--attributes", "none", "--dry-run",
        ],
        env=env,
    )
    got_top5 = [Path(x["path"]).name for x in dout.get("selected_preview", [])] if drc == 0 else []
    exp_top5 = gt.get("size_desc_1m_top5", [])
    size_top5_ok = got_top5 == exp_top5

    sha_ok = 0
    media_ok = 0
    segments_zero = True
    file_results: dict[str, dict[str, Any]] = {}
    with sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True) as con:
        seg_count = con.execute("SELECT count(*) FROM segments").fetchone()[0]
        attr_count = con.execute("SELECT count(*) FROM asset_attributes").fetchone()[0]
        segments_zero = (seg_count == 0 and attr_count == 0)
        rows = {
            row[0]: (row[1], row[2], row[3], row[4])
            for row in con.execute(
                "SELECT f.path, f.hash, f.error, a.media, a.policy FROM files f LEFT JOIN assets a ON a.hash=f.hash WHERE f.present=1"
            )
        }
    for fid, rec in by_id.items():
        got = rows.get(fid)
        ok_hash = bool(got and got[0] == rec["sha256"] and got[1] is None and got[3] == "sha-only")
        expected_sha_media = rec["expected_media"]
        ok_media = bool(got and got[2] == expected_sha_media)
        if ok_hash:
            sha_ok += 1
        if ok_media:
            media_ok += 1
        file_results[fid] = {"sha_ok": ok_hash, "media_ok": ok_media, "category": rec["category"]}

    index_ms = float(res1.get("elapsed_ms", wall1))
    repeat_ms = float(res2.get("elapsed_ms", wall2))
    summary: dict[str, Any] = {
        "mode": "staged-sha-only" if staged else "sha-only",
        "exit_code": rc1,
        "repeat_exit_code": rc2,
        "integrity_ok": integrity_ok,
        "zero_segments_and_attrs": segments_zero,
        "sidecars_clean": sidecars_clean,
        "in_db_logs_verified": logs_present,
        "coverage": {
            "sha_only_indexed_rate": _ratio(sha_ok, len(recs)),
            "media_classification_rate": _ratio(media_ok, len(recs)),
            "size_desc_1m_top5_exact": size_top5_ok,
            "repeat_unchanged_rate": _ratio(int(res2.get("counts", {}).get("unchanged", 0)), len(recs)),
        },
        "failures": {
            "unexpected_failures": int(res1.get("counts", {}).get("failed", 0)),
            "walk_errors": int(res1.get("counts", {}).get("walk_errors", 0)),
        },
        "speed": {
            "index_ms": round(index_ms, 2),
            "wall_ms": round(wall1, 2),
            "files_per_sec": round(len(recs) / (index_ms / 1000.0), 3) if index_ms > 0 else None,
            "repeat_ms": round(repeat_ms, 2),
        },
    }
    return summary, file_results


def _compute_unexpected_failures(total_failed: int, cor_ok: int) -> int:
    """Count failures not explained by corrupt fixtures that actually failed."""
    return max(0, total_failed - cor_ok)


def _score_visual_prompts(
    recs: list[dict[str, Any]],
    call: Any,
    hit_fids: Any,
    file_results: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[float]]:
    """Score class-level top-1/top-5 per distinct visual prompt plus per-photo top-5 recall."""
    prompt_members: dict[str, list[str]] = {}
    for r in recs:
        if r.get("expect_corrupt"):
            continue
        prompt = r.get("visual_prompt")
        if prompt is not None:
            prompt_members.setdefault(prompt, []).append(r["file_id"])

    cls_top1 = cls_top5 = cls_den = 0
    photo_top5 = photo_den = 0
    latencies: list[float] = []
    for prompt in sorted(prompt_members):
        members = prompt_members[prompt]
        member_set = set(members)
        cls_den += 1
        hits, dt = call({"visual": prompt, "media": "photo", "limit": 5})
        latencies.append(dt)
        ranked = hit_fids(hits)
        hit1 = bool(ranked and ranked[0] in member_set)
        hit5 = any(fid in member_set for fid in ranked[:5])
        cls_top1 += int(hit1)
        cls_top5 += int(hit5)
        for fid in members:
            photo_den += 1
            rank = ranked.index(fid) + 1 if fid in ranked else 99
            if rank <= 5:
                photo_top5 += 1
            fr = file_results.setdefault(fid, {})
            fr["visual_class_hit_top1"] = hit1
            fr["visual_class_hit_top5"] = hit5
            fr["visual_photo_rank"] = rank

    return {
        "status": "scored",
        "top1": _ratio(cls_top1, cls_den),
        "top5": _ratio(cls_top5, cls_den),
        "photo_top5": _ratio(photo_top5, photo_den),
    }, latencies


def _score_full_mode(
    binary: str,
    env: dict[str, str],
    models_ok: bool,
    corpus_dir: Path,
    gt: dict[str, Any],
    work_tmp: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    recs = gt["files"]
    by_id = {r["file_id"]: r for r in recs}
    home = ensure_private_dir(work_tmp / "full_home")
    flags = ["--ocr", "--all-files"]
    if models_ok:
        flags.append("--embed")

    rc1, res1, wall1 = _run_cmd([binary, "--home", str(home), "index", "--source", "bench", "--root", str(corpus_dir), *flags], env=env)
    rc2, res2, wall2 = _run_cmd([binary, "--home", str(home), "index", "--source", "bench", "--root", str(corpus_dir), *flags], env=env)
    db_path = home / "catalog.sqlite3"
    integrity_ok = db_path.is_file() and _db_integrity(db_path)

    # Read DB strictly locally — never print text/evidence/excerpts.
    file_status: dict[str, tuple[str | None, str | None, str | None]] = {}
    kinds_by_file: dict[str, set[str]] = {}
    totals_by_file: dict[str, set[Decimal]] = {}
    video_ts_nonzero: set[str] = set()
    with sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True) as con:
        for path, h, err, med in con.execute(
            "SELECT f.path, f.hash, f.error, a.media FROM files f LEFT JOIN assets a ON a.hash=f.hash WHERE f.present=1"
        ):
            file_status[path] = (h, err, med)
        for path, kinds_s, ev_s, loc_s in con.execute(
            "SELECT f.path, s.kinds, s.evidence, s.locator FROM files f JOIN segments s USING(hash) WHERE f.present=1"
        ):
            ks = kinds_by_file.setdefault(path, set())
            for k in json.loads(kinds_s):
                ks.add(k)
            if json.loads(loc_s).get("at_ms", 0) > 0:
                video_ts_nonzero.add(path)
            for ev in json.loads(ev_s):
                if ev.get("field") == "total_candidate":
                    totals_by_file.setdefault(path, set()).add(Decimal(ev["value"]["decimal"]))

    extractable = [r for r in recs if not r["expect_corrupt"] and r["expected_media"] != "other"]
    corrupt_recs = [r for r in recs if r["expect_corrupt"]]
    other_recs = [r for r in recs if r["expected_media"] == "other"]

    ext_ok = sum(1 for r in extractable if (st := file_status.get(r["file_id"])) and st[0] == r["sha256"] and st[1] is None)
    cor_ok = sum(1 for r in corrupt_recs if (st := file_status.get(r["file_id"])) and st[1] is not None)
    oth_ok = sum(1 for r in other_recs if (st := file_status.get(r["file_id"])) and st[0] == r["sha256"] and st[1] is None and st[2] == "other")
    non_corrupt_db_errors = sum(
        1 for r in recs if not r["expect_corrupt"] and (st := file_status.get(r["file_id"])) and st[1] is not None
    )

    # Kind classification metrics (receipt, legal, invoice) over non-corrupt extractable files.
    kind_metrics: dict[str, Any] = {}
    for label in ("receipt", "legal", "invoice"):
        tp = fp = fn = 0
        for r in extractable:
            exp = label in r["expected_kinds"]
            got = label in kinds_by_file.get(r["file_id"], set())
            if exp and got:
                tp += 1
            elif not exp and got:
                fp += 1
            elif exp and not got:
                fn += 1
        kind_metrics[label] = _prf(tp, fp, fn)

    receipt_recs = [r for r in recs if r.get("expected_total") is not None]
    tot_exact = sum(1 for r in receipt_recs if totals_by_file.get(r["file_id"]) == {Decimal(r["expected_total"])})
    tot_cand = sum(1 for r in receipt_recs if Decimal(r["expected_total"]) in totals_by_file.get(r["file_id"], set()))

    vid_recs = [r for r in recs if r["expect_nonzero_video_ts"]]
    vid_ok = sum(1 for r in vid_recs if r["file_id"] in video_ts_nonzero)

    # Query accuracy & latency via localhost HTTP server (zero content printed).
    text_hit = text_den = 0
    email_hit = email_den = 0
    struct_hit = struct_den = 0
    arc_hit = arc_den = 0
    decoy_pass = decoy_den = 0
    ocr_hit = ocr_den = 0
    year_hit = year_den = 0
    gps_hit = gps_den = 0
    q_lat_text: list[float] = []
    q_lat_visual: list[float] = []
    q_lat_meta: list[float] = []
    file_results: dict[str, dict[str, Any]] = {}
    visual_block: dict[str, Any] = {"status": "skipped_no_models", "top1": None, "top5": None, "photo_top5": None}

    proc, call = _serve_query_session(binary, home, env)
    try:
        def hit_fids(hits: list[dict[str, Any]]) -> list[str]:
            out: list[str] = []
            for h in hits:
                paths = [s.get("path", "") for s in h.get("sources", [])]
                if paths:
                    out.append(paths[0])
            return out

        for r in recs:
            fid = r["file_id"]
            fr: dict[str, Any] = {"category": r["category"]}
            if r["expect_corrupt"]:
                fr["corrupt_graceful"] = bool((st := file_status.get(fid)) and st[1] is not None)
                file_results[fid] = fr
                continue
            for ph in r["query_phrases"]:
                hits, dt = call({"text": ph, "limit": 5})
                q_lat_text.append(dt)
                ok = fid in hit_fids(hits)
                cat = r["category"]
                if cat == "email":
                    email_den += 1
                    email_hit += int(ok)
                    fr["email_ok"] = fr.get("email_ok", True) and ok
                elif cat == "structured_web":
                    struct_den += 1
                    struct_hit += int(ok)
                    fr["structured_ok"] = fr.get("structured_ok", True) and ok
                elif cat == "archive_binary":
                    arc_den += 1
                    arc_hit += int(ok)
                    fr["archive_ok"] = fr.get("archive_ok", True) and ok
                else:
                    text_den += 1
                    text_hit += int(ok)
                    fr["text_ok"] = fr.get("text_ok", True) and ok
            for ph in r["decoy_phrases"]:
                decoy_den += 1
                hits, dt = call({"text": ph, "limit": 5})
                q_lat_text.append(dt)
                ok = len(hits) == 0
                decoy_pass += int(ok)
                fr["decoy_ok"] = fr.get("decoy_ok", True) and ok
            for ph in r["expected_ocr_phrases"]:
                ocr_den += 1
                hits, dt = call({"text": ph, "limit": 5})
                q_lat_text.append(dt)
                ok = fid in hit_fids(hits)
                ocr_hit += int(ok)
                fr["ocr_ok"] = fr.get("ocr_ok", True) and ok
            if r["captured_year"] is not None:
                year_den += 1
                hits, dt = call({"year": r["captured_year"], "media": "photo", "limit": 100})
                q_lat_meta.append(dt)
                ok = fid in hit_fids(hits)
                year_hit += int(ok)
                fr["year_ok"] = ok
            if r["gps"] is not None:
                gps_den += 1
                lat, lon = r["gps"]
                hits, dt = call({"near": {"lat": lat, "lon": lon, "km": 2.0}, "media": "photo", "limit": 50})
                q_lat_meta.append(dt)
                ok = fid in hit_fids(hits)
                gps_hit += int(ok)
                fr["gps_ok"] = ok
            file_results[fid] = fr
        if models_ok:
            visual_block, q_lat_visual = _score_visual_prompts(recs, call, hit_fids, file_results)
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    index_ms = float(res1.get("elapsed_ms", wall1))
    repeat_ms = float(res2.get("elapsed_ms", wall2))
    total_failed = int(res1.get("counts", {}).get("failed", 0))
    unexpected_fail = _compute_unexpected_failures(total_failed, cor_ok)

    summary = {
        "mode": "full",
        "exit_code": rc1,
        "repeat_exit_code": rc2,
        "models_available": models_ok,
        "integrity_ok": integrity_ok,
        "coverage": {
            "full_extract_success_rate": _ratio(ext_ok, len(extractable)),
            "corrupt_graceful_failure_rate": _ratio(cor_ok, len(corrupt_recs)),
            "arbitrary_other_sha_rate": _ratio(oth_ok, len(other_recs)),
            "repeat_unchanged_rate": _ratio(int(res2.get("counts", {}).get("unchanged", 0)), len(recs)),
        },
        "failures": {
            "total_failed": total_failed,
            "expected_corrupt_failures": len(corrupt_recs),
            "corrupt_observed_failures": cor_ok,
            "non_corrupt_db_errors": non_corrupt_db_errors,
            "unexpected_failures": unexpected_fail,
            "walk_errors": int(res1.get("counts", {}).get("walk_errors", 0)),
        },
        "accuracy": {
            "text_phrase_recall": _ratio(text_hit, text_den),
            "email_phrase_recall": _ratio(email_hit, email_den),
            "structured_web_recall": _ratio(struct_hit, struct_den),
            "archive_member_recall": _ratio(arc_hit, arc_den),
            "text_decoy_precision": _ratio(decoy_pass, decoy_den),
            "ocr_phrase_recall": _ratio(ocr_hit, ocr_den),
            "kinds": kind_metrics,
            "receipt_total_exact_rate": _ratio(tot_exact, len(receipt_recs)),
            "receipt_total_candidate_recall": _ratio(tot_cand, len(receipt_recs)),
            "year_filter_recall": _ratio(year_hit, year_den),
            "gps_near_recall": _ratio(gps_hit, gps_den),
            "video_nonzero_ts_rate": _ratio(vid_ok, len(vid_recs)),
            "visual_retrieval": visual_block,
        },
        "speed": {
            "index_ms": round(index_ms, 2),
            "wall_ms": round(wall1, 2),
            "files_per_sec": round(len(recs) / (index_ms / 1000.0), 3) if index_ms > 0 else None,
            "repeat_ms": round(repeat_ms, 2),
            "query_latency_ms": {
                "text": _latency_stats(q_lat_text),
                "metadata": _latency_stats(q_lat_meta),
                "visual": _latency_stats(q_lat_visual),
            },
        },
    }
    return summary, file_results


def _execute_benchmark_unlocked(
    work: Path,
    leakage: dict[str, Any],
    split: str,
    mode: str,
    label: str | None,
    sift_bin: Path | None,
    sift_python: Path | None,
    models_dir: Path | None,
    lock_info: dict[str, Any],
) -> dict[str, Any]:
    load_start = [round(x, 3) for x in os.getloadavg()]
    binary, env, models_ok = _resolve_env(sift_bin, sift_python, models_dir)
    splits = list(SPLITS) if split == "all" else [split]
    modes = ["sha-only", "staged-sha-only", "full"] if mode == "all-modes" else [mode]

    run_id = f"b_{int(time.time() * 1000)}_{os.getpid()}"
    run_dir = ensure_private_dir(work / "runs" / run_id)
    split_summaries: dict[str, Any] = {}
    detail_paths: dict[str, str] = {}
    all_originals_ok = True

    with tempfile.TemporaryDirectory(prefix="sift-bench-tmp-", dir=str(ensure_private_dir(work / "tmp"))) as td:
        tmp_root = Path(td)
        for sp in splits:
            gt = json.loads((work / f"ground_truth_{sp}.json").read_text(encoding="utf-8"))
            corpus_dir = work / "corpus" / sp
            tier_counts = dict(sorted(Counter(r["usefulness_tier"] for r in gt["files"]).items()))
            cat_counts = dict(sorted(Counter(r["category"] for r in gt["files"]).items()))
            mode_out: dict[str, Any] = {}
            mode_details: dict[str, Any] = {}

            for md_name in modes:
                m_tmp = ensure_private_dir(tmp_root / f"{sp}_{md_name}")
                if md_name == "sha-only":
                    msum, mdet = _score_sha_mode(binary, env, corpus_dir, gt, m_tmp, staged=False)
                elif md_name == "staged-sha-only":
                    msum, mdet = _score_sha_mode(binary, env, corpus_dir, gt, m_tmp, staged=True)
                else:
                    msum, mdet = _score_full_mode(binary, env, models_ok, corpus_dir, gt, m_tmp)
                mode_out[md_name] = msum
                mode_details[md_name] = mdet

            orig_ok = _check_originals(corpus_dir, gt["files"])
            all_originals_ok = all_originals_ok and orig_ok
            split_summaries[sp] = {
                "split_role": SPLIT_ROLES[sp],
                "file_count": len(gt["files"]),
                "counts_by_category": cat_counts,
                "counts_by_usefulness_tier": tier_counts,
                "originals_unchanged": orig_ok,
                "modes": mode_out,
            }
            det_name = "frozen_eval_private.json" if sp == "frozen_eval" else f"{sp}_detail_local.json"
            det_path = run_dir / det_name
            write_private_json(det_path, {"run_id": run_id, "split": sp, "modes": mode_details})
            detail_paths[sp] = str(det_path)

    load_end = [round(x, 3) for x in os.getloadavg()]
    eval_lock_sha = leakage.get("frozen_eval_lock_sha256") if "frozen_eval" in splits else None
    timing_coord = dict(lock_info, load_avg_start=load_start, load_avg_end=load_end)
    summary = {
        "harness_version": HARNESS_VERSION,
        "run_id": run_id,
        "label": label,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "split": split,
        "mode": mode,
        "models_available": models_ok,
        "originals_unchanged": all_originals_ok,
        "leakage_audit_passed": leakage["passed"],
        "frozen_eval_lock_sha256": eval_lock_sha,
        "timing_coordination": timing_coord,
        "generalization_disclaimer": GENERALIZATION_DISCLAIMER,
        "splits": split_summaries,
        "unsupported_capabilities": UNSUPPORTED_CAPABILITIES,
        "subjective_dimensions": SUBJECTIVE_DIMENSIONS,
        "content_isolation": "no_media_transcripts_or_excerpts_emitted",
        "artifacts": {
            "summary": str(run_dir / "summary.json"),
            "details": detail_paths,
        },
    }
    write_private_json(run_dir / "summary.json", summary)
    append_private_jsonl(work / "history.jsonl", {
        "run_id": run_id,
        "label": label,
        "timestamp_utc": summary["timestamp_utc"],
        "split": split,
        "mode": mode,
        "originals_unchanged": all_originals_ok,
        "frozen_eval_lock_sha256": eval_lock_sha,
        "summary_path": str(run_dir / "summary.json"),
    })
    return summary


def run_benchmark(
    work_dir: Path | str,
    split: str = "dev",
    mode: str = "all-modes",
    label: str | None = None,
    sift_bin: Path | None = None,
    sift_python: Path | None = None,
    models_dir: Path | None = None,
    *,
    lock_path: Path | None = None,
    wait_lock: bool = True,
    lock_timeout_s: float = 300.0,
    _lock_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a lock-coordinated, local content-isolated benchmark run emitting ONLY non-content data."""
    if split == "holdout":
        raise ValueError(
            "Split 'holdout' was relabeled in v2.0.0: use 'validation' (same-template split) "
            "or 'frozen_eval' (disjoint-template frozen evaluation split)"
        )
    if split not in SUPPORTED_SPLITS:
        raise ValueError(f"Unsupported split: {split}")
    if mode not in SUPPORTED_MODES:
        raise ValueError(f"Unsupported mode: {mode}")
    work = guard_work_dir(work_dir)
    leakage = audit_leakage(work)
    if not leakage["passed"]:
        raise RuntimeError("Leakage audit failed; refusing to run benchmark")

    if _lock_info is not None:
        return _execute_benchmark_unlocked(work, leakage, split, mode, label, sift_bin, sift_python, models_dir, _lock_info)

    with timing_coordination_lock(lock_path, wait=wait_lock, timeout_s=lock_timeout_s) as lock_info:
        return _execute_benchmark_unlocked(work, leakage, split, mode, label, sift_bin, sift_python, models_dir, lock_info)
