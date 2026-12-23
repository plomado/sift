"""CLI entry point for the reusable Sift 350-file benchmark harness (v2.0.0, non-content output only)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import HARNESS_VERSION
from .compare import compare_runs, run_loop
from .corpus import SPLIT_COUNTS, audit_leakage, generate_corpus
from .runner import (
    GENERALIZATION_DISCLAIMER,
    SPLIT_ROLES,
    SUBJECTIVE_DIMENSIONS,
    SUPPORTED_MODES,
    SUPPORTED_SPLITS,
    UNSUPPORTED_CAPABILITIES,
    run_benchmark,
)


def _print_json(payload: dict) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/benchmark.py",
        description="Reusable, local-only, content-isolated 350-file Sift benchmark harness (v2.0.0).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Generate the 350-file corpus (175 dev / 75 validation / 100 frozen_eval) outside Git")
    p_gen.add_argument("--work-dir", required=True, type=Path)
    p_gen.add_argument("--dev-seed", default="sift-bench-v2-dev")
    p_gen.add_argument("--validation-salt", default=None, help="Optional salt for independent validation split")
    p_gen.add_argument("--eval-salt", default=None, help="Optional salt for independent frozen_eval split")
    p_gen.add_argument("--overwrite", action="store_true", help="Regenerate dev/validation (preserves frozen_eval unless --force-unfreeze-eval)")
    p_gen.add_argument("--force-unfreeze-eval", action="store_true", help="Explicitly regenerate and re-lock frozen_eval (requires --overwrite)")

    p_aud = sub.add_parser("audit-leakage", help="Verify 3-way split counts, SHA uniqueness, freeze lock, and structural separation")
    p_aud.add_argument("--work-dir", required=True, type=Path)

    p_run = sub.add_parser("run", help="Run a lock-coordinated benchmark split/mode locally and emit only non-content metrics")
    p_run.add_argument("--work-dir", required=True, type=Path)
    p_run.add_argument("--split", choices=SUPPORTED_SPLITS, default="dev")
    p_run.add_argument("--mode", choices=SUPPORTED_MODES, default="all-modes")
    p_run.add_argument("--label", default=None)
    p_run.add_argument("--sift-bin", type=Path, default=None)
    p_run.add_argument("--sift-python", type=Path, default=None)
    p_run.add_argument("--models-dir", type=Path, default=None)
    p_run.add_argument("--lock-file", type=Path, default=None, help="Optional path for exclusive timing coordination flock file")
    p_run.add_argument("--no-wait-lock", action="store_true", help="Fail immediately if another benchmark holds the timing lock")
    p_run.add_argument("--lock-timeout", type=float, default=300.0, help="Seconds to wait for the timing lock (default: 300)")

    p_cmp = sub.add_parser("compare", help="Compare two compatible benchmark runs (run_id, latest, latest-1, or JSON path)")
    p_cmp.add_argument("--work-dir", required=True, type=Path)
    p_cmp.add_argument("--baseline", required=True)
    p_cmp.add_argument("--candidate", required=True)

    p_loop = sub.add_parser("loop", help="Run N repeatable benchmark iterations under one exclusive timing lock")
    p_loop.add_argument("--work-dir", required=True, type=Path)
    p_loop.add_argument("--split", choices=SUPPORTED_SPLITS, default="dev")
    p_loop.add_argument("--mode", choices=SUPPORTED_MODES, default="sha-only")
    p_loop.add_argument("--iterations", type=int, default=2)
    p_loop.add_argument("--label", default=None)
    p_loop.add_argument("--sift-bin", type=Path, default=None)
    p_loop.add_argument("--sift-python", type=Path, default=None)
    p_loop.add_argument("--models-dir", type=Path, default=None)
    p_loop.add_argument("--lock-file", type=Path, default=None)
    p_loop.add_argument("--no-wait-lock", action="store_true")
    p_loop.add_argument("--lock-timeout", type=float, default=300.0)

    sub.add_parser("inspect-capabilities", help="List scored, unsupported, and subjective dimensions without touching files")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "generate":
            _print_json(
                generate_corpus(
                    args.work_dir,
                    dev_seed=args.dev_seed,
                    validation_salt=args.validation_salt,
                    eval_salt=args.eval_salt,
                    overwrite=args.overwrite,
                    force_unfreeze_eval=args.force_unfreeze_eval,
                )
            )
        elif args.cmd == "audit-leakage":
            rep = audit_leakage(args.work_dir)
            _print_json(rep)
            return 0 if rep["passed"] else 1
        elif args.cmd == "run":
            _print_json(
                run_benchmark(
                    args.work_dir,
                    split=args.split,
                    mode=args.mode,
                    label=args.label,
                    sift_bin=args.sift_bin,
                    sift_python=args.sift_python,
                    models_dir=args.models_dir,
                    lock_path=args.lock_file,
                    wait_lock=not args.no_wait_lock,
                    lock_timeout_s=args.lock_timeout,
                )
            )
        elif args.cmd == "compare":
            _print_json(compare_runs(args.work_dir, args.baseline, args.candidate))
        elif args.cmd == "loop":
            _print_json(
                run_loop(
                    args.work_dir,
                    split=args.split,
                    mode=args.mode,
                    iterations=args.iterations,
                    label=args.label,
                    sift_bin=args.sift_bin,
                    sift_python=args.sift_python,
                    models_dir=args.models_dir,
                    lock_path=args.lock_file,
                    wait_lock=not args.no_wait_lock,
                    lock_timeout_s=args.lock_timeout,
                )
            )
        elif args.cmd == "inspect-capabilities":
            _print_json({
                "harness_version": HARNESS_VERSION,
                "supported_modes": list(SUPPORTED_MODES),
                "split_roles": SPLIT_ROLES,
                "generalization_disclaimer": GENERALIZATION_DISCLAIMER,
                "category_counts": {k: {"dev": v[0], "validation": v[1], "frozen_eval": v[2], "total": sum(v)} for k, v in SPLIT_COUNTS.items()},
                "unsupported_capabilities": UNSUPPORTED_CAPABILITIES,
                "subjective_dimensions": SUBJECTIVE_DIMENSIONS,
            })
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error_type": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1
