"""End-to-end verification of Sift's agent-native CLI on isolated synthetic fixtures."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import fixtures


def run_sift(binary, args, env=None, stdin_text=None):
    return subprocess.run(
        [str(binary), *args],
        input=stdin_text,
        text=True,
        capture_output=True,
        env=env,
        timeout=120,
        check=False,
    )


def tree_hashes(root: Path):
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def make_photo(path: Path, color, text):
    im = Image.new("RGB", (640, 480), color)
    draw = ImageDraw.Draw(im)
    draw.text((24, 24), text, fill="white", font=fixtures.load_font(36))
    im.save(path, format="JPEG", quality=92)


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: agent_cli.py /path/to/sift")
    binary = Path(sys.argv[1]).resolve()
    env = os.environ.copy()
    models_available = bool(env.get("SIFT_MODELS"))

    # 1. Discovery commands work with zero catalog or --home.
    g = run_sift(binary, ["guide"], env=env)
    assert g.returncode == 0, g.stderr
    words = len(g.stdout.split())
    assert 80 < words < 600, f"guide unexpectedly sized: {words} words"
    assert "contact-sheet" in g.stdout and "batch" in g.stdout

    gj = run_sift(binary, ["--json", "guide"], env=env)
    assert gj.returncode == 0, gj.stderr
    assert "guide" in json.loads(gj.stdout)

    cap = run_sift(binary, ["capabilities"], env=env)
    assert cap.returncode == 0, cap.stderr
    cap_data = json.loads(cap.stdout)
    assert cap_data["features"]["compact_fields"] is True
    assert cap_data["limits"]["max_contact_sheet_ids"] == 36

    sch = run_sift(binary, ["schema"], env=env)
    assert sch.returncode == 0, sch.stderr
    sch_data = json.loads(sch.stdout)
    assert len(sch_data["cli"]["commands"]) >= 16
    assert any(c["code"] == "MODEL_MISSING" for c in sch_data["errors"]["codes"])

    ex = run_sift(binary, ["examples"], env=env)
    assert ex.returncode == 0, ex.stderr
    assert len(json.loads(ex.stdout)["workflows"]) >= 4

    with tempfile.TemporaryDirectory(prefix="sift-agent-cli-") as td:
        base = Path(td)
        src = base / "sources"
        home = base / "state"
        out_dir = base / "out"
        src.mkdir()
        out_dir.mkdir()

        # Synthetic fixtures: 2 photos, 1 receipt PNG, 1 legal TXT, 1 duplicate TXT.
        make_photo(src / "holiday_tree.jpg", (20, 110, 40), "Christmas Tree")
        make_photo(src / "holiday_lights.jpg", (15, 95, 45), "Christmas Lights")
        fixtures.card([
            "RECEIPT",
            "Holiday Cafe",
            "Coffee 4.50",
            "Cash 10.00",
            "TOTAL USD 4.50",
        ]).save(src / "receipt_2024.png")
        legal = (
            "MASTER SERVICE AGREEMENT\n"
            "This agreement shall be governed by governing law of the jurisdiction.\n"
            "The parties hereby agree to all clauses.\n"
        )
        (src / "agreement.txt").write_text(legal)
        (src / "agreement_copy.txt").write_text(legal)

        before = tree_hashes(src)

        # 2. Index with optional OCR + embeddings if SIFT_MODELS is set.
        idx_args = ["--home", str(home), "index", "--source", "fam", "--root", str(src)]
        if shutil.which("tesseract"):
            idx_args.append("--ocr")
        if models_available:
            idx_args.append("--embed")
        idx = run_sift(binary, idx_args, env=env)
        assert idx.returncode == 0, idx.stderr

        # 3. Stats check.
        st = run_sift(binary, ["--home", str(home), "stats"], env=env)
        assert st.returncode == 0, st.stderr
        stats = json.loads(st.stdout)
        assert stats["sources"]["total"] == 1
        assert stats["sources"]["available"] == 1
        assert stats["assets"] == 4, stats
        assert stats["duplicate_groups"] == 1, stats
        assert stats["by_media"]["photo"] == 3, stats
        assert stats["by_media"]["document"] == 1, stats
        assert stats["by_kind"]["receipt"] == 1, stats
        assert stats["by_kind"]["legal"] == 1, stats

        # 4. Full search schema preserved when --fields is omitted.
        full = run_sift(binary, ["--home", str(home), "search", "--text", "governing law"], env=env)
        assert full.returncode == 0, full.stderr
        full_data = json.loads(full.stdout)
        assert "hits" in full_data and len(full_data["hits"]) == 1
        legal_hit_id = full_data["hits"][0]["hit_id"]

        # 5. Compact --fields search saves tokens and matches fields order.
        cmp_res = run_sift(
            binary,
            [
                "--home", str(home), "search",
                "--text", "governing law",
                "--fields", "id,media,kinds,path,excerpt",
                "--limit", "5",
            ],
            env=env,
        )
        assert cmp_res.returncode == 0, cmp_res.stderr
        cmp_data = json.loads(cmp_res.stdout)
        assert cmp_data["total"] == 1
        assert cmp_data["fields"] == ["id", "media", "kinds", "path", "excerpt"]
        assert "hits" not in cmp_data
        assert cmp_data["results"][0][0] == legal_hit_id
        assert cmp_data["results"][0][1] == "document"

        # Invalid field returns exit 2 with self-correcting INVALID_ARGS JSON.
        bad_f = run_sift(
            binary,
            ["--home", str(home), "search", "--fields", "bogus_col"],
            env=env,
        )
        assert bad_f.returncode == 2, bad_f.stderr
        bad_f_err = json.loads(bad_f.stderr)
        assert bad_f_err["ok"] is False and bad_f_err["code"] == "INVALID_ARGS"
        assert bad_f_err["suggested_command"] == "sift schema"

        # 6. Inspect returns resolved_paths and has_vector.
        insp = run_sift(binary, ["--home", str(home), "inspect", legal_hit_id], env=env)
        assert insp.returncode == 0, insp.stderr
        insp_data = json.loads(insp.stdout)
        assert insp_data["has_vector"] is False
        assert len(insp_data["resolved_paths"]) == 2
        assert all(Path(r["absolute_path"]).is_file() for r in insp_data["resolved_paths"])

        # 7. Missing hit returns NOT_FOUND with self-correcting command.
        nf = run_sift(binary, ["--home", str(home), "inspect", "does_not_exist"], env=env)
        assert nf.returncode == 1, nf.stderr
        nf_err = json.loads(nf.stderr)
        assert nf_err["ok"] is False and nf_err["code"] == "NOT_FOUND"

        # 8. Similar on doc without vector returns exit 3 NO_VECTOR.
        nv = run_sift(binary, ["--home", str(home), "similar", legal_hit_id], env=env)
        assert nv.returncode == 3, nv.stderr
        nv_err = json.loads(nv.stderr)
        assert nv_err["ok"] is False and nv_err["code"] == "NO_VECTOR"

        # 9. Similar on embedded photo (when SIFT_MODELS present) works without worker startup.
        photos_res = run_sift(
            binary,
            ["--home", str(home), "search", "--media", "photo", "--fields", "id,path,has_vector"],
            env=env,
        )
        assert photos_res.returncode == 0, photos_res.stderr
        photo_rows = json.loads(photos_res.stdout)["results"]
        photo_ids = [r[0] for r in photo_rows if r[1].endswith(".jpg")]
        assert len(photo_ids) == 2

        if models_available:
            no_py_env = env.copy()
            no_py_env["SIFT_PYTHON"] = "/nonexistent/python3"
            sim = run_sift(
                binary,
                ["--home", str(home), "similar", photo_ids[0], "--limit", "5", "--fields", "id,score,path"],
                env=no_py_env,
            )
            assert sim.returncode == 0, sim.stderr
            sim_data = json.loads(sim.stdout)
            assert len(sim_data["results"]) == 2
            assert sim_data["results"][0][0] == photo_ids[1]
            assert isinstance(sim_data["results"][0][1], float)

            # Visual search with missing SIFT_MODELS returns exit 3 MODEL_MISSING.
            no_mod_env = env.copy()
            no_mod_env.pop("SIFT_MODELS", None)
            mm = run_sift(
                binary,
                ["--home", str(home), "search", "--visual", "Christmas tree"],
                env=no_mod_env,
            )
            assert mm.returncode == 3, mm.stderr
            mm_err = json.loads(mm.stderr)
            assert mm_err["ok"] is False and mm_err["code"] == "MODEL_MISSING"

        # 10. Contact sheet boundary check: refuse writing inside source root.
        inside_sheet = src / "bad_sheet.png"
        bad_cs = run_sift(
            binary,
            [
                "--home", str(home), "contact-sheet",
                "--ids", ",".join(photo_ids),
                "--out", str(inside_sheet),
            ],
            env=env,
        )
        assert bad_cs.returncode == 1, bad_cs.stderr
        assert json.loads(bad_cs.stderr)["code"] == "BOUNDARY_VIOLATION"
        assert not inside_sheet.exists()

        # Contact sheet symlink output refused before canonicalizing (victim file preserved).
        victim = base / "victim.txt"
        victim.write_text("KEEP ME")
        link_out = out_dir / "link.png"
        link_out.symlink_to(victim)
        sym_cs = run_sift(
            binary,
            [
                "--home", str(home), "contact-sheet",
                "--ids", photo_ids[0],
                "--out", str(link_out),
            ],
            env=env,
        )
        assert sym_cs.returncode == 2, sym_cs.stderr
        assert json.loads(sym_cs.stderr)["code"] == "INVALID_ARGS"
        assert victim.read_text() == "KEEP ME"

        # Clap parse error returns JSON envelope with exit 2.
        bad_flag = run_sift(binary, ["--bogus"], env=env)
        assert bad_flag.returncode == 2, bad_flag.stderr
        assert json.loads(bad_flag.stderr)["code"] == "INVALID_ARGS"

        # Contact sheet >36 IDs rejected with exit 2.
        too_many = ",".join(photo_ids[0] for _ in range(37))
        over_cs = run_sift(
            binary,
            ["--home", str(home), "contact-sheet", "--ids", too_many, "--out", str(out_dir / "over.png")],
            env=env,
        )
        assert over_cs.returncode == 2, over_cs.stderr

        # Valid contact sheet renders readable PNG with expected count/dimensions.
        sheet_path = out_dir / "sheet.png"
        cs = run_sift(
            binary,
            [
                "--home", str(home), "contact-sheet",
                "--ids", ",".join([*photo_ids, legal_hit_id]),
                "--out", str(sheet_path),
                "--cols", "2",
                "--thumb", "160",
            ],
            env=env,
        )
        assert cs.returncode == 0, cs.stderr
        cs_meta = json.loads(cs.stdout)
        assert cs_meta["count"] == 3 and cs_meta["cols"] == 2 and cs_meta["rows"] == 2
        assert sheet_path.is_file()
        with Image.open(sheet_path) as sim_im:
            assert sim_im.size == (cs_meta["width"], cs_meta["height"])
            assert sim_im.format == "PNG"

        # Search --contact-sheet renders directly from matched hits.
        scs_path = out_dir / "search_sheet.png"
        scs = run_sift(
            binary,
            [
                "--home", str(home), "search",
                "--media", "photo",
                "--fields", "id,path",
                "--limit", "2",
                "--contact-sheet", str(scs_path),
            ],
            env=env,
        )
        assert scs.returncode == 0, scs.stderr
        scs_data = json.loads(scs.stdout)
        assert scs_data["contact_sheet"]["count"] == 2
        assert scs_path.is_file()

        # 11. Batch JSONL runs warm requests with per-line error isolation, strict typing, and bounded lines.
        reqs = [
            {"id": "b1", "op": "stats"},
            {"id": "b2", "op": "search", "text": "governing law", "fields": "id,media", "limit": 5},
            {"id": "b3", "op": "inspect", "hit_id": "missing_id"},
            {"id": "b4", "op": "unknown_op"},
            {"id": "b_bad_fields", "op": "search", "fields": 123},
            {"id": "b_bad_limit", "op": "similar", "hit_id": photo_ids[0], "limit": "abc"},
        ]
        if models_available:
            reqs.append({"id": "b5", "op": "search", "visual": "Christmas tree", "fields": "id,score", "limit": 2})
        batch = run_sift(
            binary,
            ["--home", str(home), "batch", "--input", "-"],
            env=env,
            stdin_text=(
                "\n".join(json.dumps(r) for r in reqs)
                + "\n"
                + ("x" * 17000)
                + "\n"
                + json.dumps({"id": "after_big", "op": "stats"})
                + "\n"
            ),
        )
        assert batch.returncode == 0, batch.stderr
        lines = [json.loads(line) for line in batch.stdout.strip().splitlines()]
        summary = lines[-1]
        assert summary["batch_complete"] is True
        assert summary["processed"] == len(reqs) + 2
        assert summary["failed"] == 5
        by_id = {x["id"]: x for x in lines[:-1] if x.get("id") is not None}
        assert by_id["b1"]["ok"] is True and by_id["b1"]["result"]["assets"] == 4
        assert by_id["b2"]["ok"] is True and by_id["b2"]["result"]["total"] == 1
        assert by_id["b3"]["ok"] is False and by_id["b3"]["code"] == "NOT_FOUND"
        assert by_id["b4"]["ok"] is False and by_id["b4"]["code"] == "INVALID_ARGS"
        assert by_id["b_bad_fields"]["ok"] is False and by_id["b_bad_fields"]["code"] == "INVALID_ARGS"
        assert by_id["b_bad_limit"]["ok"] is False and by_id["b_bad_limit"]["code"] == "INVALID_ARGS"
        assert by_id["after_big"]["ok"] is True and by_id["after_big"]["result"]["assets"] == 4
        if models_available:
            assert by_id["b5"]["ok"] is True and len(by_id["b5"]["result"]["results"]) == 2

        # 12. Originals untouched.
        assert tree_hashes(src) == before

    print(f"Passed agent_cli.py (models={models_available}, guide_words={words})")


if __name__ == "__main__":
    main()
