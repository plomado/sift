"""Repeatable benchmark loops and numeric run comparisons (non-content only)."""

from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

from . import HARNESS_VERSION, ensure_private_dir, guard_work_dir, timing_coordination_lock, write_private_json
from .runner import run_benchmark


def _load_history(work: Path) -> list[dict[str, Any]]:
    hist = work / "history.jsonl"
    if not hist.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in hist.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _resolve_run_summary(work: Path, ref: str) -> dict[str, Any]:
    if ref == "latest":
        hist = _load_history(work)
        if not hist:
            raise FileNotFoundError("No runs recorded in history.jsonl")
        return json.loads(Path(hist[-1]["summary_path"]).read_text(encoding="utf-8"))
    if ref == "latest-1":
        hist = _load_history(work)
        if len(hist) < 2:
            raise FileNotFoundError("Need at least two runs in history.jsonl for latest-1")
        return json.loads(Path(hist[-2]["summary_path"]).read_text(encoding="utf-8"))
    p = Path(ref)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    candidate = work / "runs" / ref / "summary.json"
    if candidate.is_file():
        return json.loads(candidate.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Cannot resolve benchmark run reference: {ref}")


def _flatten_comparable(obj: Any, prefix: str = "") -> dict[str, float | bool | str]:
    """Flatten numeric metrics, boolean invariants, and status fields for comparison and determinism checks."""
    out: dict[str, float | bool | str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, bool):
                out[key] = v
            elif isinstance(v, (int, float)):
                out[key] = float(v)
            elif isinstance(v, str) and k == "status":
                out[key] = v
            elif isinstance(v, dict):
                out.update(_flatten_comparable(v, key))
    return out


def _direction(metric: str) -> str:
    if metric.endswith(".corrupt_observed_failures"):
        return "higher_is_better"
    if metric.endswith(".expected_corrupt_failures") or metric.endswith(".total_failed"):
        return "informational"
    lower_better = (
        "latency",
        "_ms",
        "unexpected_failures",
        "non_corrupt_db_errors",
        "walk_errors",
        ".fp",
        ".fn",
        "exit_code",
    )
    if any(tok in metric for tok in lower_better):
        return "lower_is_better"
    return "higher_is_better"


def compare_runs(work_dir: Path | str, baseline_ref: str, candidate_ref: str) -> dict[str, Any]:
    """Compare two benchmark summary JSON files and write a 0600 comparison report."""
    work = guard_work_dir(work_dir)
    base = _resolve_run_summary(work, baseline_ref)
    cand = _resolve_run_summary(work, candidate_ref)
    if (
        base.get("split") != cand.get("split")
        or base.get("mode") != cand.get("mode")
        or base.get("harness_version") != cand.get("harness_version")
        or base.get("models_available") != cand.get("models_available")
        or base.get("frozen_eval_lock_sha256") != cand.get("frozen_eval_lock_sha256")
    ):
        raise ValueError(
            "Incompatible runs: "
            f"baseline=(v={base.get('harness_version')},split={base.get('split')},mode={base.get('mode')},models={base.get('models_available')},eval_lock={base.get('frozen_eval_lock_sha256')}) "
            f"vs candidate=(v={cand.get('harness_version')},split={cand.get('split')},mode={cand.get('mode')},models={cand.get('models_available')},eval_lock={cand.get('frozen_eval_lock_sha256')})"
        )

    b_vals = _flatten_comparable(base.get("splits", {}))
    c_vals = _flatten_comparable(cand.get("splits", {}))
    deltas: dict[str, Any] = {}
    improved = 0
    regressed = 0
    unchanged = 0
    changed = 0
    for key in sorted(set(b_vals) & set(c_vals)):
        if key.endswith(".numerator") or key.endswith(".denominator") or key.endswith(".file_count"):
            continue
        bv, cv = b_vals[key], c_vals[key]
        if isinstance(bv, bool) and isinstance(cv, bool):
            dir_ = _direction(key)
            if bv == cv:
                status = "unchanged"
                unchanged += 1
            elif (dir_ == "higher_is_better" and cv) or (dir_ == "lower_is_better" and not cv):
                status = "improved"
                improved += 1
            else:
                status = "regressed"
                regressed += 1
            deltas[key] = {"baseline": bv, "candidate": cv, "delta": None, "status": status}
        elif isinstance(bv, float) and isinstance(cv, float):
            diff = round(cv - bv, 6)
            dir_ = _direction(key)
            if abs(diff) < 1e-9:
                status = "unchanged"
                unchanged += 1
            elif dir_ == "informational":
                status = "changed"
                changed += 1
            elif (dir_ == "higher_is_better" and diff > 0) or (dir_ == "lower_is_better" and diff < 0):
                status = "improved"
                improved += 1
            else:
                status = "regressed"
                regressed += 1
            deltas[key] = {"baseline": bv, "candidate": cv, "delta": diff, "status": status}
        else:
            if bv == cv:
                status = "unchanged"
                unchanged += 1
            else:
                status = "changed"
                changed += 1
            deltas[key] = {"baseline": bv, "candidate": cv, "delta": None, "status": status}

    out_path = ensure_private_dir(work / "comparisons") / f"cmp_{base['run_id']}_vs_{cand['run_id']}.json"
    report = {
        "harness_version": HARNESS_VERSION,
        "baseline_run_id": base["run_id"],
        "candidate_run_id": cand["run_id"],
        "split": base["split"],
        "mode": base["mode"],
        "models_available": base["models_available"],
        "summary_counts": {
            "improved": improved,
            "regressed": regressed,
            "unchanged": unchanged,
            "changed": changed,
        },
        "deltas": deltas,
        "comparison_path": str(out_path),
    }
    write_private_json(out_path, report)
    return report


def run_loop(
    work_dir: Path | str,
    split: str,
    mode: str,
    iterations: int,
    label: str | None = None,
    sift_bin: Path | None = None,
    sift_python: Path | None = None,
    models_dir: Path | None = None,
    *,
    lock_path: Path | None = None,
    wait_lock: bool = True,
    lock_timeout_s: float = 300.0,
) -> dict[str, Any]:
    """Run N repeatable benchmark iterations under one exclusive timing lock and check determinism/variance."""
    if iterations < 1 or iterations > 20:
        raise ValueError("iterations must be between 1 and 20")
    work = guard_work_dir(work_dir)
    runs: list[dict[str, Any]] = []
    with timing_coordination_lock(lock_path, wait=wait_lock, timeout_s=lock_timeout_s) as lock_info:
        load_start = [round(x, 3) for x in os.getloadavg()]
        for idx in range(iterations):
            tag = f"{label}-iter{idx + 1}" if label else f"loop-iter{idx + 1}"
            runs.append(
                run_benchmark(
                    work,
                    split=split,
                    mode=mode,
                    label=tag,
                    sift_bin=sift_bin,
                    sift_python=sift_python,
                    models_dir=models_dir,
                    _lock_info=lock_info,
                )
            )
        load_end = [round(x, 3) for x in os.getloadavg()]
    timing_coord = dict(lock_info, load_avg_start=load_start, load_avg_end=load_end)

    # Extract index_ms series and non-speed snapshots (numbers, bools, status) to verify determinism.
    index_ms_by_key: dict[str, list[float]] = {}
    acc_snapshots: list[dict[str, float | bool | str]] = []
    for r in runs:
        flat = _flatten_comparable(r.get("splits", {}))
        acc_only = {k: v for k, v in flat.items() if ".speed." not in k}
        acc_snapshots.append(acc_only)
        for k, v in flat.items():
            if k.endswith(".speed.index_ms") and isinstance(v, float):
                index_ms_by_key.setdefault(k, []).append(v)

    timing = {
        k: {
            "min_ms": round(min(vs), 2),
            "median_ms": round(statistics.median(vs), 2),
            "max_ms": round(max(vs), 2),
        }
        for k, vs in sorted(index_ms_by_key.items())
    }
    models_consistent = len({r.get("models_available") for r in runs}) == 1
    deterministic = models_consistent and all(snap == acc_snapshots[0] for snap in acc_snapshots[1:])
    loop_id = f"loop_{int(time.time() * 1000)}"
    out_path = ensure_private_dir(work / "loops") / f"{loop_id}.json"
    report = {
        "harness_version": HARNESS_VERSION,
        "loop_id": loop_id,
        "split": split,
        "mode": mode,
        "iterations": iterations,
        "run_ids": [r["run_id"] for r in runs],
        "accuracy_deterministic": deterministic,
        "originals_unchanged_all": all(r["originals_unchanged"] for r in runs),
        "timing_coordination": timing_coord,
        "timing": timing,
        "loop_report_path": str(out_path),
    }
    write_private_json(out_path, report)
    return report
