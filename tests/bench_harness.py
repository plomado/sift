"""Self-tests for the v2.1.0 350-file Sift benchmark harness (3-way splits, freeze lock, leakage, lock contention, isolation)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import wave
import zipfile
from email import message_from_bytes
from pathlib import Path

import av
import pypdfium2 as pdfium
from docx import Document
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.bench import (
    BenchmarkLockContentionError,
    HARNESS_VERSION,
    PUBLIC100_MANIFEST,
    guard_work_dir,
    timing_coordination_lock,
    write_private_json,
)
from tools.bench.compare import compare_runs
from tools.bench.corpus import SPLITS, audit_leakage, generate_corpus
from tools.bench.runner import _compute_unexpected_failures, _score_visual_prompts, run_benchmark


def _run_cli(args: list[str], env: dict[str, str]) -> dict:
    proc = subprocess.run(
        [sys.executable, str(REPO / "tools" / "benchmark.py"), *args],
        text=True,
        capture_output=True,
        env=env,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, f"cmd={args} rc={proc.returncode} stderr={proc.stderr}"
    return json.loads(proc.stdout)


def _assert_no_content_leak(stdout_text: str, gt_files: list[dict]) -> None:
    forbidden: list[str] = []
    for rec in gt_files:
        forbidden.extend(rec.get("query_phrases", []))
        forbidden.extend(rec.get("decoy_phrases", []))
        forbidden.extend(rec.get("expected_ocr_phrases", []))
        if rec.get("visual_prompt"):
            forbidden.append(rec["visual_prompt"])
    for tok in forbidden:
        assert tok not in stdout_text, f"content token leaked to stdout: {tok}"


def _spawn_lock_holder(lock_file: Path, hold_seconds: float) -> subprocess.Popen:
    code = (
        "import fcntl, os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(float(sys.argv[2]))\n"
        "fcntl.flock(fd, fcntl.LOCK_UN)\n"
        "os.close(fd)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(lock_file), str(hold_seconds)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None and proc.stdout.readline().strip() == "LOCKED"
    return proc


def main() -> None:
    # 1. guard_work_dir refuses repo checkout and /Volumes/share.
    for bad in (REPO, REPO / "tmp_bad", Path("/Volumes/share"), Path("/Volumes/share/.sift-catalog")):
        try:
            guard_work_dir(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"guard_work_dir failed to reject {bad}")

    with tempfile.TemporaryDirectory(prefix="sift-bench-v2-test-") as td:
        td_path = Path(td)
        lock_file = td_path / "bench_test.lock"
        env = dict(os.environ, SIFT_BENCH_LOCK=str(lock_file))
        sift_bin_override = os.environ.get("SIFT_BIN")
        bin_args = ["--sift-bin", sift_bin_override] if sift_bin_override else []
        bin_path = Path(sift_bin_override) if sift_bin_override else None

        # 1b. guard_work_dir rejects symlink paths.
        real_target = td_path / "real_target"
        real_target.mkdir()
        sym_path = td_path / "sym_work"
        sym_path.symlink_to(real_target)
        try:
            guard_work_dir(sym_path)
        except ValueError:
            pass
        else:
            raise AssertionError("guard_work_dir failed to reject symlink")

        work = td_path / "bench_work"

        # 2. Generate 350 distinct files across dev (175), validation (75), frozen_eval (100).
        gen = generate_corpus(
            work,
            validation_salt="unit-val-salt-2026",
            eval_salt="unit-eval-salt-2026",
        )
        assert gen["ok"] is True and gen["harness_version"] == HARNESS_VERSION
        assert gen["frozen_eval_preserved"] is False
        aud = audit_leakage(work)
        assert aud["passed"] is True
        assert aud["dev_count"] == 175 and aud["validation_count"] == 75 and aud["frozen_eval_count"] == 100
        assert aud["unique_sha256_total"] == 350
        assert aud["hash_mismatches"] == 0 and aud["symlinks_found"] == 0
        assert aud["frozen_eval_lock_valid"] is True
        assert all(v == 0 for v in aud["overlaps"].values()), aud["overlaps"]
        # Validation honestly reports shared templates with dev.
        assert aud["validation_shared_with_dev"]["layout_family"] > 0
        assert aud["validation_shared_with_dev"]["scenario_family"] > 0
        assert aud["validation_shared_with_dev"]["boilerplate_signature"] > 0
        for mf in (
            "provenance.json",
            "ground_truth_dev.json",
            "ground_truth_validation.json",
            "ground_truth_frozen_eval.json",
            "frozen_eval_lock.json",
        ):
            assert ((work / mf).stat().st_mode & 0o777) == 0o600

        # 2b. Freeze-lock protection: overwrite preserves frozen_eval; partial lock fails closed; force_unfreeze requires overwrite.
        orig_lock_sha = aud["frozen_eval_lock_sha256"]
        gen2 = generate_corpus(work, validation_salt="unit-val-salt-2026-b", overwrite=True)
        assert gen2["ok"] is True and gen2["frozen_eval_preserved"] is True
        assert gen2["leakage_audit"]["frozen_eval_lock_sha256"] == orig_lock_sha

        try:
            generate_corpus(work, force_unfreeze_eval=True, overwrite=False)
        except ValueError:
            pass
        else:
            raise AssertionError("force_unfreeze_eval must require overwrite=True")

        ev_gt_path = work / "ground_truth_frozen_eval.json"
        ev_gt_backup = ev_gt_path.read_text(encoding="utf-8")
        ev_gt_path.unlink()
        try:
            try:
                generate_corpus(work, overwrite=True)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Partial frozen_eval state must fail closed without force_unfreeze_eval")
        finally:
            write_private_json(ev_gt_path, json.loads(ev_gt_backup))

        # Re-lock explicitly with overwrite=True + force_unfreeze_eval=True and verify unfrozen_regenerated flag.
        gen_re = generate_corpus(work, validation_salt="unit-val-salt-2026-b", eval_salt="unit-eval-salt-relock", overwrite=True, force_unfreeze_eval=True)
        assert gen_re["ok"] is True and gen_re["frozen_eval_preserved"] is False
        assert json.loads((work / "frozen_eval_lock.json").read_text(encoding="utf-8"))["unfrozen_regenerated"] is True
        orig_lock_sha = gen_re["leakage_audit"]["frozen_eval_lock_sha256"]

        # Verify frozen_eval corrupt files omit the synthetic SIFT_CORRUPT_ marker.
        ev_recs = json.loads(ev_gt_path.read_text(encoding="utf-8"))["files"]
        for rec in ev_recs:
            if rec["expect_corrupt"]:
                assert b"SIFT_CORRUPT_" not in (work / "corpus" / "frozen_eval" / rec["file_id"]).read_bytes()

        # 2c. Validate non-corrupt sample formats across all 3 splits.
        gts = {sp: json.loads((work / f"ground_truth_{sp}.json").read_text(encoding="utf-8")) for sp in SPLITS}
        for sp, gt in gts.items():
            cdir = work / "corpus" / sp
            assert len(gt["size_desc_1m_top5"]) == 5
            for rec in gt["files"]:
                if rec["expect_corrupt"]:
                    continue
                p = cdir / rec["file_id"]
                ext = rec["ext"]
                if ext in (".jpg", ".png", ".webp"):
                    with Image.open(p) as im:
                        im.verify()
                elif ext == ".pdf":
                    doc = pdfium.PdfDocument(str(p))
                    assert len(doc) >= 1
                    doc.close()
                elif ext == ".docx":
                    d = Document(p)
                    assert len(d.paragraphs) >= 1
                elif ext in (".zip", ".xlsx"):
                    with zipfile.ZipFile(p) as zf:
                        assert zf.namelist()
                elif ext == ".wav":
                    with wave.open(str(p), "rb") as wf:
                        assert wf.getnframes() > 0
                elif ext in (".m4a", ".mp4", ".mov"):
                    with av.open(str(p)) as c:
                        assert len(c.streams) >= 1
                elif ext == ".eml":
                    msg = message_from_bytes(p.read_bytes())
                    assert msg["From"] and msg["Subject"]

        # 3. Legacy --split holdout is rejected cleanly.
        bad_sp = subprocess.run(
            [sys.executable, str(REPO / "tools" / "benchmark.py"), "run", "--work-dir", str(work), "--split", "holdout", "--mode", "sha-only"],
            text=True, capture_output=True, env=env, check=False,
        )
        assert bad_sp.returncode != 0
        try:
            run_benchmark(work, split="holdout", mode="sha-only", lock_path=lock_file)
        except ValueError as exc:
            assert "validation" in str(exc) and "frozen_eval" in str(exc)
        else:
            raise AssertionError("run_benchmark failed to reject legacy holdout split")

        # 4. Run dev sha-only, validation staged-sha-only, and frozen_eval sha-only; verify zero content leak.
        r_dev = _run_cli(["run", "--work-dir", str(work), "--split", "dev", "--mode", "sha-only", "--label", "t-dev", *bin_args], env)
        _assert_no_content_leak(json.dumps(r_dev), gts["dev"]["files"])
        assert r_dev["originals_unchanged"] is True
        assert r_dev["timing_coordination"]["lock_coordinated"] is True
        assert "load_avg_start" in r_dev["timing_coordination"] and "load_avg_end" in r_dev["timing_coordination"]
        assert "generalization_disclaimer" in r_dev
        d_mode = r_dev["splits"]["dev"]["modes"]["sha-only"]
        assert r_dev["splits"]["dev"]["split_role"] == "development"
        assert d_mode["integrity_ok"] is True and d_mode["zero_segments_and_attrs"] is True
        assert d_mode["coverage"]["sha_only_indexed_rate"]["rate"] == 1.0
        assert d_mode["coverage"]["media_classification_rate"]["rate"] == 1.0
        assert d_mode["coverage"]["size_desc_1m_top5_exact"] is True
        assert d_mode["coverage"]["repeat_unchanged_rate"]["rate"] == 1.0
        assert set(r_dev["unsupported_capabilities"].keys()) == {"audio_transcription", "object_detection", "ai_summaries"}
        for v in r_dev["unsupported_capabilities"].values():
            assert v["status"] == "unsupported" and v["score"] is None
        assert r_dev["subjective_dimensions"]["usefulness_ranking"]["status"] == "unscored_subjective"
        assert r_dev["subjective_dimensions"]["usefulness_ranking"]["score"] is None

        r_val = _run_cli(["run", "--work-dir", str(work), "--split", "validation", "--mode", "staged-sha-only", "--label", "t-val", *bin_args], env)
        _assert_no_content_leak(json.dumps(r_val), gts["validation"]["files"])
        assert r_val["splits"]["validation"]["split_role"] == "validation_same_template"
        assert r_val["splits"]["validation"]["modes"]["staged-sha-only"]["sidecars_clean"] is True
        assert r_val["splits"]["validation"]["modes"]["staged-sha-only"]["in_db_logs_verified"] is True

        r_ev = _run_cli(["run", "--work-dir", str(work), "--split", "frozen_eval", "--mode", "sha-only", "--label", "t-ev", *bin_args], env)
        _assert_no_content_leak(json.dumps(r_ev), gts["frozen_eval"]["files"])
        assert r_ev["splits"]["frozen_eval"]["split_role"] == "frozen_evaluation_disjoint_templates"
        assert r_ev["frozen_eval_lock_sha256"] == orig_lock_sha
        assert r_ev["splits"]["frozen_eval"]["modes"]["sha-only"]["coverage"]["sha_only_indexed_rate"]["rate"] == 1.0
        assert r_ev["splits"]["frozen_eval"]["modes"]["sha-only"]["coverage"]["size_desc_1m_top5_exact"] is True

        # 5. Cross-process timing lock contention: fail-fast and wait modes.
        holder = _spawn_lock_holder(lock_file, hold_seconds=2.5)
        try:
            try:
                run_benchmark(work, split="dev", mode="sha-only", sift_bin=bin_path, lock_path=lock_file, wait_lock=False)
            except BenchmarkLockContentionError:
                pass
            else:
                raise AssertionError("Expected BenchmarkLockContentionError with wait_lock=False")
            busy_cli = subprocess.run(
                [sys.executable, str(REPO / "tools" / "benchmark.py"), "run", "--work-dir", str(work), "--split", "dev", "--mode", "sha-only", "--no-wait-lock", *bin_args],
                text=True, capture_output=True, env=env, check=False,
            )
            assert busy_cli.returncode != 0 and "BenchmarkLockContentionError" in busy_cli.stderr
        finally:
            holder.terminate()
            holder.wait(timeout=5)

        holder2 = _spawn_lock_holder(lock_file, hold_seconds=0.45)
        try:
            r_wait = _run_cli(["run", "--work-dir", str(work), "--split", "dev", "--mode", "sha-only", "--lock-timeout", "5", "--label", "t-wait", *bin_args], env)
            assert r_wait["timing_coordination"]["lock_wait_ms"] >= 200.0, r_wait["timing_coordination"]
        finally:
            holder2.wait(timeout=5)

        holder3 = _spawn_lock_holder(lock_file, hold_seconds=1.5)
        try:
            try:
                run_benchmark(work, split="dev", mode="sha-only", sift_bin=bin_path, lock_path=lock_file, wait_lock=True, lock_timeout_s=0.15)
            except BenchmarkLockContentionError:
                pass
            else:
                raise AssertionError("Expected BenchmarkLockContentionError on lock timeout expiry")
        finally:
            holder3.terminate()
            holder3.wait(timeout=5)

        sym_lock = td_path / "sym_bench.lock"
        sym_lock.symlink_to(lock_file)
        try:
            with timing_coordination_lock(sym_lock):
                raise AssertionError("timing_coordination_lock failed to reject symlink")
        except ValueError:
            pass

        # 6. Loop determinism + compare deltas + 0o600 artifact checks.
        lp = _run_cli(["loop", "--work-dir", str(work), "--split", "validation", "--mode", "sha-only", "--iterations", "2", "--label", "t-loop", *bin_args], env)
        assert lp["accuracy_deterministic"] is True and lp["originals_unchanged_all"] is True
        assert lp["timing_coordination"]["lock_coordinated"] is True
        assert "load_avg_start" in lp["timing_coordination"] and "load_avg_end" in lp["timing_coordination"]
        assert len(lp["run_ids"]) == 2
        cmp_rep = _run_cli(["compare", "--work-dir", str(work), "--baseline", lp["run_ids"][0], "--candidate", lp["run_ids"][1]], env)
        non_speed = {k: v for k, v in cmp_rep["deltas"].items() if ".speed." not in k}
        assert non_speed and all(v["status"] == "unchanged" for v in non_speed.values()), non_speed
        for art in (
            work / "history.jsonl",
            lock_file,
            Path(r_dev["artifacts"]["summary"]),
            Path(r_dev["artifacts"]["details"]["dev"]),
            Path(r_val["artifacts"]["details"]["validation"]),
            Path(r_ev["artifacts"]["details"]["frozen_eval"]),
            Path(lp["loop_report_path"]),
            Path(cmp_rep["comparison_path"]),
        ):
            assert art.is_file() and (art.stat().st_mode & 0o777) == 0o600, f"bad mode on {art}"
        assert Path(r_dev["artifacts"]["details"]["dev"]).name == "dev_detail_local.json"
        assert Path(r_val["artifacts"]["details"]["validation"]).name == "validation_detail_local.json"
        assert Path(r_ev["artifacts"]["details"]["frozen_eval"]).name == "frozen_eval_private.json"

        # 7. Incompatible compare guards (split/mode + models_available + harness_version + frozen_eval_lock_sha256).
        bad_cmp = subprocess.run(
            [sys.executable, str(REPO / "tools" / "benchmark.py"), "compare", "--work-dir", str(work), "--baseline", r_dev["run_id"], "--candidate", r_val["run_id"]],
            text=True, capture_output=True, env=env, check=False,
        )
        assert bad_cmp.returncode != 0

        assert _compute_unexpected_failures(total_failed=5, cor_ok=3) == 2
        assert _compute_unexpected_failures(total_failed=3, cor_ok=3) == 0
        assert _compute_unexpected_failures(total_failed=1, cor_ok=2) == 0

        mock_recs = [
            {"file_id": "d_001.jpg", "expect_corrupt": False, "visual_prompt": "a photo of a lighthouse"},
            {"file_id": "d_002.jpg", "expect_corrupt": False, "visual_prompt": "a photo of a lighthouse"},
            {"file_id": "d_003.jpg", "expect_corrupt": False, "visual_prompt": "a photo of a bridge"},
        ]
        fres: dict[str, dict] = {}
        vis, vlat = _score_visual_prompts(
            mock_recs,
            lambda p: ([{"sources": [{"path": "d_001.jpg"}]}, {"sources": [{"path": "d_002.jpg"}]}], 1.5)
            if "lighthouse" in p["visual"]
            else ([{"sources": [{"path": "d_003.jpg"}]}], 1.0),
            lambda hs: [h["sources"][0]["path"] for h in hs],
            fres,
        )
        assert vis["status"] == "scored" and vis["top1"]["rate"] == 1.0 and vis["top5"]["rate"] == 1.0 and vis["photo_top5"]["rate"] == 1.0
        assert len(vlat) == 2 and fres["d_002.jpg"]["visual_class_hit_top1"] is True

        base_doc = {
            "harness_version": HARNESS_VERSION, "run_id": "s1", "split": "frozen_eval", "mode": "full",
            "models_available": True, "frozen_eval_lock_sha256": orig_lock_sha,
            "splits": {"frozen_eval": {"modes": {"full": {"integrity_ok": True, "accuracy": {"visual_retrieval": {"status": "scored"}}}}}},
        }
        cand_doc = {
            "harness_version": HARNESS_VERSION, "run_id": "s2", "split": "frozen_eval", "mode": "full",
            "models_available": True, "frozen_eval_lock_sha256": orig_lock_sha,
            "splits": {"frozen_eval": {"modes": {"full": {"integrity_ok": False, "accuracy": {"visual_retrieval": {"status": "skipped_no_models"}}}}}},
        }
        syn_base, syn_cand = work / "syn_base.json", work / "syn_cand.json"
        write_private_json(syn_base, base_doc)
        write_private_json(syn_cand, cand_doc)
        scmp = compare_runs(work, str(syn_base), str(syn_cand))
        assert scmp["summary_counts"]["regressed"] == 1 and scmp["summary_counts"]["changed"] == 1

        for field, val in (("models_available", False), ("harness_version", "1.0.0"), ("frozen_eval_lock_sha256", "deadbeef"), ("mode", "sha-only")):
            mm_path = work / f"syn_mm_{field}.json"
            write_private_json(mm_path, dict(base_doc, run_id=f"mm_{field}", **{field: val}))
            try:
                compare_runs(work, str(syn_base), str(mm_path))
            except ValueError:
                pass
            else:
                raise AssertionError(f"compare_runs failed to reject mismatched {field}")

        # corrupt_observed_failures increase is improved (not regressed); total_failed is neutral/changed.
        f_base = dict(base_doc, run_id="fb1", splits={"frozen_eval": {"modes": {"full": {"failures": {"corrupt_observed_failures": 3, "total_failed": 3, "unexpected_failures": 0}}}}})
        f_cand = dict(base_doc, run_id="fb2", splits={"frozen_eval": {"modes": {"full": {"failures": {"corrupt_observed_failures": 4, "total_failed": 4, "unexpected_failures": 0}}}}})
        fb1, fb2 = work / "fb1.json", work / "fb2.json"
        write_private_json(fb1, f_base)
        write_private_json(fb2, f_cand)
        fcmp = compare_runs(work, str(fb1), str(fb2))
        assert fcmp["deltas"]["frozen_eval.modes.full.failures.corrupt_observed_failures"]["status"] == "improved"
        assert fcmp["deltas"]["frozen_eval.modes.full.failures.total_failed"]["status"] == "changed"
        assert fcmp["deltas"]["frozen_eval.modes.full.failures.unexpected_failures"]["status"] == "unchanged"

        # 8. audit_leakage catches disk hash mismatch, decoy overlap, and frozen_eval_lock tampering.
        tamper = work / "corpus" / "dev" / gts["dev"]["files"][0]["file_id"]
        orig_bytes = tamper.read_bytes()
        tamper.write_bytes(orig_bytes + b"X")
        bad_aud = audit_leakage(work)
        tamper.write_bytes(orig_bytes)
        assert bad_aud["passed"] is False and bad_aud["hash_mismatches"] == 1

        val_gt_path = work / "ground_truth_validation.json"
        orig_val_text = val_gt_path.read_text(encoding="utf-8")
        dev_decoy = next(ph for r in gts["dev"]["files"] for ph in r.get("decoy_phrases", []))
        tampered_val = json.loads(orig_val_text)
        tampered_val["files"][0]["decoy_phrases"] = [dev_decoy]
        write_private_json(val_gt_path, tampered_val)
        try:
            decoy_aud = audit_leakage(work)
        finally:
            write_private_json(val_gt_path, json.loads(orig_val_text))
        assert decoy_aud["passed"] is False and decoy_aud["overlaps"]["decoy_phrases_all_pairs"] == 1

        lock_path = work / "frozen_eval_lock.json"
        orig_lock_text = lock_path.read_text(encoding="utf-8")
        tampered_lock = json.loads(orig_lock_text)
        tampered_lock["corpus_tree_sha256"] = "0" * 64
        write_private_json(lock_path, tampered_lock)
        try:
            lock_aud = audit_leakage(work)
        finally:
            write_private_json(lock_path, json.loads(orig_lock_text))
        assert lock_aud["passed"] is False and lock_aud["frozen_eval_lock_valid"] is False

        # Stray subdirectory inside split dir fails audit_leakage.
        stray_dir = work / "corpus" / "validation" / "stray_subdir"
        stray_dir.mkdir()
        try:
            dir_aud = audit_leakage(work)
        finally:
            stray_dir.rmdir()
        assert dir_aud["passed"] is False and dir_aud["unexpected_entries_found"] == 1

        # Child symlink inside split dir fails audit_leakage.
        stray_sym = work / "corpus" / "dev" / "stray_link"
        stray_sym.symlink_to(tamper)
        try:
            sym_aud = audit_leakage(work)
        finally:
            stray_sym.unlink()
        assert sym_aud["passed"] is False and sym_aud["symlinks_found"] == 1

        # public100.json SHA overlap & layout_family overlap fail audit_leakage.
        pub_sample = next(r["sha256"] for r in json.loads(PUBLIC100_MANIFEST.read_text(encoding="utf-8")) if r.get("sha256"))
        dev_lay = gts["dev"]["files"][0]["layout_family"]
        orig_ev_text = ev_gt_path.read_text(encoding="utf-8")
        ev_tampered = json.loads(orig_ev_text)
        ev_tampered["files"][0]["sha256"] = pub_sample
        ev_tampered["files"][0]["layout_family"] = dev_lay
        write_private_json(ev_gt_path, ev_tampered)
        try:
            ov_aud = audit_leakage(work)
        finally:
            write_private_json(ev_gt_path, json.loads(orig_ev_text))
        assert ov_aud["passed"] is False
        assert ov_aud["overlaps"]["sha_public100"] == 1
        assert ov_aud["overlaps"]["frozen_eval_vs_dev_val_layout_family"] == 1

        # 9. inspect-capabilities reports 3-way counts, roles, and generalization disclaimer.
        caps = _run_cli(["inspect-capabilities"], env)
        assert "split_roles" in caps and "generalization_disclaimer" in caps
        assert sum(v["total"] for v in caps["category_counts"].values()) == 350

    print("Passed tests/bench_harness.py")


if __name__ == "__main__":
    main()
