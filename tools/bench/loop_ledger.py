"""Append-only, non-content improvement-loop ledger (0o600, strictly outside Git)."""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

from . import HARNESS_VERSION, append_private_jsonl, guard_work_dir

VALID_DECISIONS = ("keep", "revert", "pivot", "baseline", "checkpoint")
LEDGER_FILENAME = "improvement_loops.jsonl"


def _ledger_path(work_dir: Path | str) -> Path:
    work = guard_work_dir(work_dir)
    return work / LEDGER_FILENAME


def record_loop(
    work_dir: Path | str,
    *,
    loop_num: int,
    phase: int,
    rattleproject_task: str,
    hypothesis: str,
    decision: str,
    commit_sha: str | None = None,
    dev_run_id: str | None = None,
    validation_run_id: str | None = None,
    frozen_eval_checkpoint_id: str | None = None,
    public100_metrics: dict[str, Any] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Append one strictly non-content improvement loop record to <work_dir>/improvement_loops.jsonl."""
    if isinstance(loop_num, bool) or not isinstance(loop_num, int) or not (1 <= loop_num <= 200):
        raise ValueError(f"loop_num must be an integer between 1 and 200, got {loop_num!r}")
    if isinstance(phase, bool) or not isinstance(phase, int) or not (1 <= phase <= 10):
        raise ValueError(f"phase must be an integer between 1 and 10, got {phase!r}")
    if decision not in VALID_DECISIONS:
        raise ValueError(f"Invalid decision '{decision}'; expected one of {VALID_DECISIONS}")
    if not rattleproject_task.strip() or not hypothesis.strip():
        raise ValueError("rattleproject_task and hypothesis must be non-empty")
    if public100_metrics is not None:
        if not isinstance(public100_metrics, dict) or not all(
            isinstance(k, str) and (v is None or isinstance(v, (bool, int, float)))
            for k, v in public100_metrics.items()
        ):
            raise ValueError("public100_metrics must be a JSON object of non-content scalar counts/rates")

    entry: dict[str, Any] = {
        "harness_version": HARNESS_VERSION,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "loop_num": int(loop_num),
        "phase": int(phase),
        "rattleproject_task": rattleproject_task.strip(),
        "hypothesis": hypothesis.strip()[:280],
        "decision": decision,
        "commit_sha": commit_sha.strip() if commit_sha else None,
        "dev_run_id": dev_run_id,
        "validation_run_id": validation_run_id,
        "frozen_eval_checkpoint_id": frozen_eval_checkpoint_id,
        "public100_metrics": public100_metrics,
        "notes": notes.strip()[:280] if notes else None,
    }
    path = _ledger_path(work_dir)
    append_private_jsonl(path, entry)
    return {"ok": True, "ledger_path": str(path), "entry": entry}


def summarize_loops(work_dir: Path | str) -> dict[str, Any]:
    """Return aggregate progress counts across the 200-loop ledger without emitting any content."""
    path = _ledger_path(work_dir)
    if not path.is_file():
        return {
            "ledger_path": str(path),
            "total_entries": 0,
            "unique_loops_logged": 0,
            "target_loops": 200,
            "phases_seen": [],
            "decisions": {},
            "frozen_eval_checkpoints": 0,
            "latest": None,
        }
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    decisions = dict(sorted(Counter(e.get("decision", "unknown") for e in entries).items()))
    phases = sorted({int(e["phase"]) for e in entries if isinstance(e.get("phase"), int)})
    loops = {int(e["loop_num"]) for e in entries if isinstance(e.get("loop_num"), int)}
    checkpoints = sum(1 for e in entries if e.get("frozen_eval_checkpoint_id"))
    return {
        "ledger_path": str(path),
        "total_entries": len(entries),
        "unique_loops_logged": len(loops),
        "target_loops": 200,
        "phases_seen": phases,
        "decisions": decisions,
        "frozen_eval_checkpoints": checkpoints,
        "latest": entries[-1] if entries else None,
    }
