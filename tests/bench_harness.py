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

from tools.bench import guard_work_dir
from tools.bench.corpus import audit_leakage, generate_corpus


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
        work = Path(td) / "bench_work"

        # 2. Generate 250 distinct files and verify leakage audit + 0600 manifests.
        gen = generate_corpus(work, holdout_salt="unit-test-salt-2026")
        assert gen["ok"] is True
        aud = audit_leakage(work)
        assert aud["passed"] is True and aud["dev_count"] == 175 and aud["holdout_count"] == 75
        assert aud["unique_sha256_total"] == 250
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

        # 5. Loop determinism + compare deltas.
        lp = _run_cli(["loop", "--work-dir", str(work), "--split", "dev", "--mode", "sha-only", "--iterations", "2", "--label", "t-loop"], env)
        assert lp["accuracy_deterministic"] is True and lp["originals_unchanged_all"] is True
        assert len(lp["run_ids"]) == 2
        cmp_rep = _run_cli(["compare", "--work-dir", str(work), "--baseline", lp["run_ids"][0], "--candidate", lp["run_ids"][1]], env)
        assert cmp_rep["summary_counts"]["regressed"] >= 0
        assert Path(cmp_rep["comparison_path"]).is_file()

        # 6. Incompatible compare fails non-zero.
        bad_cmp = subprocess.run(
            [sys.executable, str(REPO / "tools" / "benchmark.py"), "compare", "--work-dir", str(work), "--baseline", r_dev["run_id"], "--candidate", r_hld["run_id"]],
            text=True, capture_output=True, env=env, check=False,
        )
        assert bad_cmp.returncode != 0

        # 7. inspect-capabilities works without touching corpus.
        caps = _run_cli(["inspect-capabilities"], env)
        assert "unsupported_capabilities" in caps and "subjective_dimensions" in caps

    print("Passed tests/bench_harness.py")


if __name__ == "__main__":
    main()
