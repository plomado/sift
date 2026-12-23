"""Self-tests for the reusable 250-file Sift benchmark harness (format validity, isolation, leakage, loop, compare)."""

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

from tools.bench import HARNESS_VERSION, guard_work_dir, write_private_json
from tools.bench.compare import compare_runs
from tools.bench.corpus import audit_leakage, generate_corpus
from tools.bench.runner import _compute_unexpected_failures, _score_visual_prompts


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
        forbidden.extend(rec.get("expected_ocr_phrases", []))
        if rec.get("visual_prompt"):
            forbidden.append(rec["visual_prompt"])
    for tok in forbidden:
        assert tok not in stdout_text, f"content token leaked to stdout: {tok}"


def main() -> None:
    # 1. guard_work_dir refuses repo checkout and /Volumes/share.
    for bad in (REPO, REPO / "tmp_bad", Path("/Volumes/share"), Path("/Volumes/share/.sift-catalog")):
        try:
            guard_work_dir(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"guard_work_dir failed to reject {bad}")

    env = os.environ.copy()
    with tempfile.TemporaryDirectory(prefix="sift-bench-test-") as td:
        # 1b. guard_work_dir rejects symlink paths.
        real_target = Path(td) / "real_target"
        real_target.mkdir()
        sym_path = Path(td) / "sym_work"
        sym_path.symlink_to(real_target)
        try:
            guard_work_dir(sym_path)
        except ValueError:
            pass
        else:
            raise AssertionError("guard_work_dir failed to reject symlink")

        work = Path(td) / "bench_work"

        # 2. Generate 250 distinct files and verify leakage audit + 0600 manifests.
        gen = generate_corpus(work, holdout_salt="unit-test-salt-2026")
        assert gen["ok"] is True
        aud = audit_leakage(work)
        assert aud["passed"] is True and aud["dev_count"] == 175 and aud["holdout_count"] == 75
        assert aud["unique_sha256_total"] == 250 and aud["hash_mismatches"] == 0
        assert "decoy_phrases" in aud["overlaps"]
        assert all(v == 0 for v in aud["overlaps"].values()), aud
        for mf in ("provenance.json", "ground_truth_dev.json", "ground_truth_holdout.json"):
            assert ((work / mf).stat().st_mode & 0o777) == 0o600

        # 3. Validate non-corrupt sample formats across every category.
        dev_gt = json.loads((work / "ground_truth_dev.json").read_text(encoding="utf-8"))
        hld_gt = json.loads((work / "ground_truth_holdout.json").read_text(encoding="utf-8"))
        for sp, gt in (("dev", dev_gt), ("holdout", hld_gt)):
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

        # 4. Run dev sha-only and holdout staged-sha-only; verify zero content leak to stdout.
        r_dev = _run_cli(["run", "--work-dir", str(work), "--split", "dev", "--mode", "sha-only", "--label", "t-dev"], env)
        _assert_no_content_leak(json.dumps(r_dev), dev_gt["files"])
        assert r_dev["originals_unchanged"] is True
        d_mode = r_dev["splits"]["dev"]["modes"]["sha-only"]
        assert d_mode["integrity_ok"] is True
        assert d_mode["zero_segments_and_attrs"] is True
        assert d_mode["coverage"]["sha_only_indexed_rate"]["rate"] == 1.0
        assert d_mode["coverage"]["media_classification_rate"]["rate"] == 1.0
        assert d_mode["coverage"]["size_desc_1m_top5_exact"] is True
        assert d_mode["coverage"]["repeat_unchanged_rate"]["rate"] == 1.0
        for v in r_dev["unsupported_capabilities"].values():
            assert v["status"] == "unsupported" and v["score"] is None
        assert r_dev["subjective_dimensions"]["usefulness_ranking"]["status"] == "unscored_subjective"
        assert r_dev["subjective_dimensions"]["usefulness_ranking"]["score"] is None

        r_hld = _run_cli(["run", "--work-dir", str(work), "--split", "holdout", "--mode", "staged-sha-only", "--label", "t-hld"], env)
        _assert_no_content_leak(json.dumps(r_hld), hld_gt["files"])
        assert r_hld["originals_unchanged"] is True
        h_mode = r_hld["splits"]["holdout"]["modes"]["staged-sha-only"]
        assert h_mode["sidecars_clean"] is True and h_mode["in_db_logs_verified"] is True
        assert h_mode["coverage"]["size_desc_1m_top5_exact"] is True

        # 5. Loop determinism + compare deltas + 0o600 artifact checks.
        lp = _run_cli(["loop", "--work-dir", str(work), "--split", "dev", "--mode", "sha-only", "--iterations", "2", "--label", "t-loop"], env)
        assert lp["accuracy_deterministic"] is True and lp["originals_unchanged_all"] is True
        assert len(lp["run_ids"]) == 2
        cmp_rep = _run_cli(["compare", "--work-dir", str(work), "--baseline", lp["run_ids"][0], "--candidate", lp["run_ids"][1]], env)
        non_speed = {k: v for k, v in cmp_rep["deltas"].items() if ".speed." not in k}
        assert non_speed and all(v["status"] == "unchanged" for v in non_speed.values()), non_speed
        for art in (
            work / "history.jsonl",
            Path(r_dev["artifacts"]["summary"]),
            Path(r_dev["artifacts"]["details"]["dev"]),
            Path(r_hld["artifacts"]["details"]["holdout"]),
            Path(lp["loop_report_path"]),
            Path(cmp_rep["comparison_path"]),
        ):
            assert art.is_file() and (art.stat().st_mode & 0o777) == 0o600, f"bad mode on {art}"
        assert Path(r_dev["artifacts"]["details"]["dev"]).name == "dev_detail_local.json"
        assert Path(r_hld["artifacts"]["details"]["holdout"]).name == "holdout_private.json"

        # 6. Incompatible compare fails non-zero (split/mode + models_available + harness_version).
        bad_cmp = subprocess.run(
            [sys.executable, str(REPO / "tools" / "benchmark.py"), "compare", "--work-dir", str(work), "--baseline", r_dev["run_id"], "--candidate", r_hld["run_id"]],
            text=True, capture_output=True, env=env, check=False,
        )
        assert bad_cmp.returncode != 0

        # 6b. Pure unit tests for scoring edge cases & boolean/status comparisons.
        assert _compute_unexpected_failures(total_failed=5, cor_ok=3) == 2
        assert _compute_unexpected_failures(total_failed=3, cor_ok=3) == 0
        assert _compute_unexpected_failures(total_failed=1, cor_ok=2) == 0

        mock_recs = [
            {"file_id": "d_001.jpg", "expect_corrupt": False, "visual_prompt": "a photo of a lighthouse"},
            {"file_id": "d_002.jpg", "expect_corrupt": False, "visual_prompt": "a photo of a lighthouse"},
            {"file_id": "d_003.jpg", "expect_corrupt": False, "visual_prompt": "a photo of a bridge"},
        ]

        def mock_call(payload: dict) -> tuple[list[dict], float]:
            if "lighthouse" in payload["visual"]:
                return [{"sources": [{"path": "d_001.jpg"}]}, {"sources": [{"path": "d_002.jpg"}]}], 1.5
            return [{"sources": [{"path": "d_003.jpg"}]}], 1.0

        fres: dict[str, dict] = {}
        vis, vlat = _score_visual_prompts(mock_recs, mock_call, lambda hs: [h["sources"][0]["path"] for h in hs], fres)
        assert vis["status"] == "scored" and vis["top1"]["rate"] == 1.0 and vis["top5"]["rate"] == 1.0 and vis["photo_top5"]["rate"] == 1.0
        assert len(vlat) == 2 and fres["d_002.jpg"]["visual_class_hit_top1"] is True

        # Boolean regression + status change detection + models_available/harness_version guard.
        syn_base = work / "syn_base.json"
        syn_cand = work / "syn_cand.json"
        syn_mm = work / "syn_mm.json"
        base_doc = {
            "harness_version": HARNESS_VERSION, "run_id": "s1", "split": "dev", "mode": "full", "models_available": True,
            "splits": {"dev": {"modes": {"full": {"integrity_ok": True, "accuracy": {"visual_retrieval": {"status": "scored"}}}}}},
        }
        cand_doc = {
            "harness_version": HARNESS_VERSION, "run_id": "s2", "split": "dev", "mode": "full", "models_available": True,
            "splits": {"dev": {"modes": {"full": {"integrity_ok": False, "accuracy": {"visual_retrieval": {"status": "skipped_no_models"}}}}}},
        }
        mm_doc = dict(base_doc, run_id="s3", models_available=False)
        write_private_json(syn_base, base_doc)
        write_private_json(syn_cand, cand_doc)
        write_private_json(syn_mm, mm_doc)
        scmp = compare_runs(work, str(syn_base), str(syn_cand))
        assert scmp["summary_counts"]["regressed"] == 1 and scmp["summary_counts"]["changed"] == 1
        assert scmp["deltas"]["dev.modes.full.integrity_ok"]["status"] == "regressed"
        assert scmp["deltas"]["dev.modes.full.accuracy.visual_retrieval.status"]["status"] == "changed"
        try:
            compare_runs(work, str(syn_base), str(syn_mm))
        except ValueError:
            pass
        else:
            raise AssertionError("compare_runs failed to reject mismatched models_available")
        ver_doc = dict(base_doc, run_id="s4", harness_version="0.0.0-mismatch")
        syn_ver = work / "syn_ver.json"
        write_private_json(syn_ver, ver_doc)
        try:
            compare_runs(work, str(syn_base), str(syn_ver))
        except ValueError:
            pass
        else:
            raise AssertionError("compare_runs failed to reject mismatched harness_version")

        # 6c. audit_leakage catches disk hash mismatch and decoy_phrases overlap.
        tamper = work / "corpus" / "dev" / dev_gt["files"][0]["file_id"]
        orig_bytes = tamper.read_bytes()
        tamper.write_bytes(orig_bytes + b"X")
        bad_aud = audit_leakage(work)
        tamper.write_bytes(orig_bytes)
        assert bad_aud["passed"] is False and bad_aud["hash_mismatches"] == 1

        hld_gt_path = work / "ground_truth_holdout.json"
        orig_hld_text = hld_gt_path.read_text(encoding="utf-8")
        dev_decoy = next(ph for r in dev_gt["files"] for ph in r.get("decoy_phrases", []))
        tampered_hld = json.loads(orig_hld_text)
        tampered_hld["files"][0]["decoy_phrases"] = [dev_decoy]
        write_private_json(hld_gt_path, tampered_hld)
        try:
            decoy_aud = audit_leakage(work)
        finally:
            write_private_json(hld_gt_path, json.loads(orig_hld_text))
        assert decoy_aud["passed"] is False and decoy_aud["overlaps"]["decoy_phrases"] == 1

        # 7. inspect-capabilities works without touching corpus.
        caps = _run_cli(["inspect-capabilities"], env)
        assert "unsupported_capabilities" in caps and "subjective_dimensions" in caps

    print("Passed tests/bench_harness.py")


if __name__ == "__main__":
    main()
