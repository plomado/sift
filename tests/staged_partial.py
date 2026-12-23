"""Synthetic-only end-to-end verification of staged share-home catalogs, partial size-ordered indexing,
SHA-first observations (current vs historical), specific-file indexing, and selectable attributes.
Uses only stdlib + Pillow from the Sift runtime env; zero pip installs and zero network access.
"""

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw


def run_sift(binary, args, env=None):
    return subprocess.run(
        [str(binary), *args],
        text=True,
        capture_output=True,
        env=env,
        timeout=120,
        check=False,
    )


def tree_hashes(root: Path, skip_dir: Path | None = None):
    out = {}
    for p in sorted(root.rglob("*")):
        if skip_dir and (p == skip_dir or skip_dir in p.parents):
            continue
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


import random


def make_sized_png(path: Path, seed: int, target_min_bytes: int):
    # Random RGB bytes compress poorly in PNG so the resulting image stays well under 40 MP while exceeding target_min_bytes.
    rng = random.Random(seed)
    side = 600
    while True:
        raw = rng.randbytes(side * side * 3)
        im = Image.frombytes("RGB", (side, side), raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        im.save(path, format="PNG", compress_level=1)
        if path.stat().st_size >= target_min_bytes:
            return path.stat().st_size
        side += 45


def make_sized_txt(path: Path, header: str, target_bytes: int):
    body = (header + "\n" + ("alpha beta gamma delta\n" * 64)).encode("utf-8")
    repeats = (target_bytes // len(body)) + 1
    data = (body * repeats)[:target_bytes]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def make_receipt_png(path: Path, label: str, target_size=(640, 420)):
    im = Image.new("RGB", target_size, "white")
    draw = ImageDraw.Draw(im)
    for i, line in enumerate(["RECEIPT", label, "Coffee 4.50", "Cash 10.00", "TOTAL USD 4.50"]):
        draw.text((24, 24 + 54 * i), line, fill="black")
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG")


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: staged_partial.py /path/to/sift")
    binary = Path(sys.argv[1]).resolve()
    env = os.environ.copy()
    models_available = bool(env.get("SIFT_MODELS"))

    with tempfile.TemporaryDirectory(prefix="sift-staged-partial-") as td:
        base = Path(td).resolve()
        share = base / "fake_share"
        share.mkdir(mode=0o755)
        work_dir = base / "local_work"
        work_dir.mkdir(mode=0o700)
        staged_home = share / ".sift-catalog"
        local_home = base / "local_home"
        local_home.mkdir(mode=0o700)

        # Create 12 >1 MB valid PNG photos (deterministic distinct sizes >1.05 MB) + 2 small <=1 MB txt files + 1 receipt PNG.
        expected_big = []
        for idx in range(12):
            target = 1_100_000 + idx * 90_000
            name = f"big_{idx:02d}.png"
            actual_sz = make_sized_png(share / "docs" / name, seed=1000 + idx, target_min_bytes=target)
            expected_big.append((f"docs/{name}", actual_sz))
        expected_big.sort(key=lambda t: (-t[1], t[0]))

        make_sized_txt(share / "small" / "tiny_a.txt", "TINY_ALPHA unique_small_term", 40_000)
        make_sized_txt(share / "small" / "tiny_b.txt", "TINY_BETA", 80_000)
        make_receipt_png(share / "photos" / "holiday_receipt.png", "Holiday Cafe 2024")
        before_hashes = tree_hashes(share)

        # 1. Default local overlap refusal must still fail without creating the dir.
        forbidden = share / "forbidden_local"
        r_ov = run_sift(
            binary,
            ["--home", str(forbidden), "index", "--source", "share", "--root", str(share)],
            env=env,
        )
        assert r_ov.returncode == 1, r_ov.stderr
        assert json.loads(r_ov.stderr)["code"] == "BOUNDARY_VIOLATION"
        assert not forbidden.exists()

        # 2. --allow-home-in-root guards:
        #    (a) refused with --storage local
        r_loc_in = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "local",
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
            ],
            env=env,
        )
        assert r_loc_in.returncode == 2, r_loc_in.stderr
        assert json.loads(r_loc_in.stderr)["code"] == "INVALID_ARGS"

        #    (b) refused when home == root
        r_eq = run_sift(
            binary,
            [
                "--home", str(share), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
            ],
            env=env,
        )
        assert r_eq.returncode == 2, r_eq.stderr

        #    (c) refused when target subdir contains user file
        dirty_home = share / "user_docs"
        dirty_home.mkdir()
        (dirty_home / "notes.txt").write_text("do not touch")
        r_dirty = run_sift(
            binary,
            [
                "--home", str(dirty_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
            ],
            env=env,
        )
        assert r_dirty.returncode == 2, r_dirty.stderr
        assert "non-Sift entry" in json.loads(r_dirty.stderr)["error"]
        (dirty_home / "notes.txt").unlink()
        dirty_home.rmdir()

        # 3. Unsupported attribute refusal (exit 3, ATTRIBUTE_UNSUPPORTED, zero cloud calls).
        for unsup in ("objects", "summary_plain", "summary_deep", "transcript"):
            ru = run_sift(
                binary,
                [
                    "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                    "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                    "--attributes", unsup, "--dry-run",
                ],
                env=env,
            )
            assert ru.returncode == 3, (unsup, ru.stderr)
            assert json.loads(ru.stderr)["code"] == "ATTRIBUTE_UNSUPPORTED"

        # 4. Dry-run of 5 largest >1 MB files.
        r_dry = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--dry-run",
            ],
            env=env,
        )
        assert r_dry.returncode == 0, r_dry.stderr
        dry = json.loads(r_dry.stdout)
        assert dry["partial"] is True
        assert dry["sort"] == "size-desc"
        assert dry["min_size_bytes"] == 1024 * 1024
        assert dry["counts"]["supported"] == 15
        assert dry["counts"]["filtered_out"] == 3
        assert dry["counts"]["deferred"] == 7
        assert [x["path"] for x in dry["selected_preview"]] == [t[0] for t in expected_big[:5]]
        assert not staged_home.exists()

        # 5. Live 5-file >1 MB staged index directly against synthetic originals (0755 existing share dir -> warning).
        staged_home.mkdir(mode=0o755)
        os.chmod(staged_home, 0o755)
        r_b1 = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--min-size", "1M", "--sort", "size-desc", "--max-files", "5",
                "--attributes", "metadata,native_text",
            ],
            env=env,
        )
        assert r_b1.returncode == 0, r_b1.stderr
        b1 = json.loads(r_b1.stdout)
        assert b1["storage"] == "staged" and b1["partial"] is True
        assert b1["counts"]["indexed"] == 5 and b1["counts"]["deferred"] == 7
        assert "shared_home_non_0700_rely_on_share_acls" in b1["warnings"]

        # Verify zero -wal / -shm / -journal / sift.lock left in staged_home and journal_mode == DELETE.
        staged_entries = {p.name for p in staged_home.iterdir()}
        assert staged_entries == {"catalog.sqlite3", "sift-staged.json"}, staged_entries
        manifest = json.loads((staged_home / "sift-staged.json").read_text())
        assert manifest["sqlite_journal"] == "DELETE" and manifest["single_writer_only"] is True
        with sqlite3.connect((staged_home / "catalog.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True) as con:
            assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
            assert con.execute("PRAGMA user_version").fetchone()[0] == 3
            assert con.execute("SELECT last_complete FROM sources WHERE alias='share'").fetchone()[0] is None
            assert con.execute("SELECT count(*) FROM files WHERE present=1").fetchone()[0] == 5

        # Auto-staged read-cache status shows partial coverage; local WAL index refused on staged catalog.
        r_st1 = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "status"], env=env)
        assert r_st1.returncode == 0, r_st1.stderr
        assert json.loads(r_st1.stdout)["coverage"] == "partial"

        r_bad_mode = run_sift(
            binary,
            ["--home", str(staged_home), "--storage", "local", "index", "--source", "share", "--root", str(share)],
            env=env,
        )
        assert r_bad_mode.returncode in (1, 2), r_bad_mode.stderr

        # 6. Incremental 2nd batch advances to next 5 largest files without pruning first 5.
        r_b2 = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--min-size", "1M", "--sort", "size-desc", "--max-files", "5",
                "--attributes", "metadata,native_text",
            ],
            env=env,
        )
        assert r_b2.returncode == 0, r_b2.stderr
        b2 = json.loads(r_b2.stdout)
        assert b2["counts"]["unchanged"] == 5 and b2["counts"]["indexed"] == 5 and b2["counts"]["deferred"] == 2

        # 7. Specific-file indexing (--file) deduplicates duplicates, adds receipt PNG with metadata only,
        #    verifies failed enrichment preserves search visibility, then enriches with ocr(+visual_embed).
        rc_path = share / "photos" / "holiday_receipt.png"
        r_f1_dry = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--file", str(rc_path), "--file", str(rc_path), "--attributes", "metadata", "--dry-run",
            ],
            env=env,
        )
        assert r_f1_dry.returncode == 0, r_f1_dry.stderr
        assert json.loads(r_f1_dry.stdout)["counts"]["visited"] == 1
        assert json.loads(r_f1_dry.stdout)["counts"]["supported"] == 1

        r_f1 = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--file", str(rc_path), "--file", str(rc_path), "--attributes", "metadata",
            ],
            env=env,
        )
        assert r_f1.returncode == 0, r_f1.stderr
        assert json.loads(r_f1.stdout)["counts"]["indexed"] == 1
        rc_sha = hashlib.sha256(rc_path.read_bytes()).hexdigest()

        # Simulate failing tesseract on enrichment: existing valid asset must remain visible in default search.
        fake_bin = base / "fake_bin"
        fake_bin.mkdir()
        fake_tess = fake_bin / "tesseract"
        fake_tess.write_text("#!/bin/sh\nif [ \"$1\" = \"--list-langs\" ]; then echo eng; exit 0; fi\nexit 1\n")
        fake_tess.chmod(0o755)
        fail_env = dict(env, PATH=f"{fake_bin}:{env.get('PATH', '')}")
        r_enr_fail = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--file", str(rc_path), "--attributes", "ocr",
            ],
            env=fail_env,
        )
        assert r_enr_fail.returncode == 4, r_enr_fail.stderr
        a_fail = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "asset", rc_sha], env=env).stdout)
        assert a_fail["attributes"]["details"]["ocr"]["status"] == "failed"
        s_still = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "search", "--media", "photo", "--limit", "50"], env=env).stdout)
        assert any(h["asset_id"] == rc_sha for h in s_still["hits"])

        r_a1 = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "asset", rc_sha[:12]], env=env)
        assert r_a1.returncode == 0, r_a1.stderr
        a1 = json.loads(r_a1.stdout)
        assert a1["asset_id"] == rc_sha
        assert a1["attributes"]["populated"] == ["metadata"]
        assert len(a1["locations"]["current"]) == 1 and len(a1["locations"]["historical"]) == 0

        # Enrich same SHA with ocr (and visual_embed when SIFT_MODELS set).
        enrich_attrs = "ocr,visual_embed" if models_available else "ocr"
        r_f2 = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--file", str(rc_path), "--attributes", enrich_attrs,
            ],
            env=env,
        )
        assert r_f2.returncode == 0, r_f2.stderr
        r_a2 = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "asset", rc_sha], env=env)
        assert r_a2.returncode == 0, r_a2.stderr
        a2 = json.loads(r_a2.stdout)
        assert "metadata" in a2["attributes"]["populated"] and "ocr" in a2["attributes"]["populated"]
        assert a2["attributes"]["details"]["ocr"]["detail"] is None
        if models_available:
            assert "visual_embed" in a2["attributes"]["populated"]

        # Verify originals still 100% untouched (excluding .sift-catalog).
        assert tree_hashes(share, skip_dir=staged_home) == before_hashes

        # 8. Full pass indexes remaining files and transitions coverage to complete.
        r_full = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--attributes", "metadata,native_text",
            ],
            env=env,
        )
        assert r_full.returncode == 0, r_full.stderr
        r_st_full = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "status"], env=env)
        assert json.loads(r_st_full.stdout)["coverage"] == "complete"
        assert json.loads(r_st_full.stdout)["sources"][0]["last_complete"] is not None

        # 9. SHA-first observations: copy shares SHA (2 current); move -> old historical, new current; edit -> new SHA + old SHA historical.
        tiny_a = share / "small" / "tiny_a.txt"
        old_sha = hashlib.sha256(tiny_a.read_bytes()).hexdigest()
        tiny_copy = share / "small" / "tiny_a_copy.txt"
        tiny_copy.write_bytes(tiny_a.read_bytes())
        r_cp = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--attributes", "metadata,native_text",
            ],
            env=env,
        )
        assert r_cp.returncode == 0, r_cp.stderr
        a_cp = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "asset", old_sha], env=env).stdout)
        assert len(a_cp["locations"]["current"]) == 2

        # Move tiny_a_copy -> tiny_a_moved and edit tiny_a in place.
        tiny_moved = share / "small" / "tiny_a_moved.txt"
        tiny_copy.rename(tiny_moved)
        tiny_a.write_text("TINY_ALPHA_EDITED brand_new_term\n")
        new_sha = hashlib.sha256(tiny_a.read_bytes()).hexdigest()
        assert new_sha != old_sha
        r_mv = run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--attributes", "metadata,native_text",
            ],
            env=env,
        )
        assert r_mv.returncode == 0, r_mv.stderr
        a_old = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "asset", old_sha], env=env).stdout)
        assert {x["path"] for x in a_old["locations"]["current"]} == {"small/tiny_a_moved.txt"}
        assert {x["path"] for x in a_old["locations"]["historical"]} == {"small/tiny_a.txt", "small/tiny_a_copy.txt"}
        a_new = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "asset", new_sha], env=env).stdout)
        assert {x["path"] for x in a_new["locations"]["current"]} == {"small/tiny_a.txt"}

        # Remove tiny_moved and run full scan -> old_sha is now historical only; visible via --include-historical.
        tiny_moved.unlink()
        run_sift(
            binary,
            [
                "--home", str(staged_home), "--storage", "staged", "--work-dir", str(work_dir),
                "index", "--source", "share", "--root", str(share), "--allow-home-in-root",
                "--attributes", "metadata,native_text",
            ],
            env=env,
        )
        s_cur = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "search", "--text", "unique_small_term"], env=env).stdout)
        assert len(s_cur["hits"]) == 0
        s_hist = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "search", "--text", "unique_small_term", "--include-historical"], env=env).stdout)
        assert len(s_hist["hits"]) == 1
        assert all(s["observation_status"] == "historical" for s in s_hist["hits"][0]["sources"])

        # Cursor generated with --include-historical must be rejected as STALE_CURSOR without it.
        cur_p1 = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "search", "--limit", "1", "--include-historical"], env=env).stdout)
        assert cur_p1["next_cursor"]
        r_stale = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "search", "--limit", "1", "--cursor", cur_p1["next_cursor"]], env=env)
        assert r_stale.returncode == 1 and json.loads(r_stale.stderr)["code"] == "STALE_CURSOR"

        # Dangling symlink sift-staged.json must be refused on read and local index.
        dang_dir = base / "dangling_home"
        dang_dir.mkdir(mode=0o700)
        (dang_dir / "sift-staged.json").symlink_to(base / "does_not_exist.json")
        r_dang = run_sift(binary, ["--home", str(dang_dir), "status"], env=env)
        assert r_dang.returncode == 2 and json.loads(r_dang.stderr)["code"] == "INVALID_ARGS"
        r_dang_i = run_sift(binary, ["--home", str(dang_dir), "index", "--source", "d", "--root", str(share)], env=env)
        assert r_dang_i.returncode == 2 and json.loads(r_dang_i.stderr)["code"] == "INVALID_ARGS"

        # Stats reports by_attribute and observations counts.
        st_v = json.loads(run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "stats"], env=env).stdout)
        assert st_v["observations"]["historical"] >= 3 and st_v["by_attribute"]["metadata"] >= 15

        # 10. Lockfile detection -> CATALOG_LOCKED; tampered SHA -> CATALOG_CORRUPT.
        lock_file = staged_home / "sift.lock"
        lock_file.write_text('{"pid":99999,"mode":"staged"}\n')
        r_lk = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "status"], env=env)
        assert r_lk.returncode == 1, r_lk.stderr
        assert json.loads(r_lk.stderr)["code"] == "CATALOG_LOCKED"
        lock_file.unlink()

        manifest_p = staged_home / "sift-staged.json"
        orig_manifest = manifest_p.read_text()
        bad_manifest = json.loads(orig_manifest)
        bad_manifest["catalog_sha256"] = "0" * 64
        manifest_p.write_text(json.dumps(bad_manifest))
        r_bad = run_sift(binary, ["--home", str(staged_home), "--work-dir", str(work_dir), "status"], env=env)
        assert r_bad.returncode == 1, r_bad.stderr
        assert json.loads(r_bad.stderr)["code"] == "CATALOG_CORRUPT"
        manifest_p.write_text(orig_manifest)

        # 11. Guide token budget check (<1,000 tokens).
        guide_txt = run_sift(binary, ["guide"], env=env).stdout
        assert len(guide_txt.split()) < 650, f"guide too long: {len(guide_txt.split())} words"

        # 12. True SHA-and-location-only mode (--attributes none) with broken SIFT_PYTHON (zero worker startup).
        sha_env = env.copy()
        sha_env["SIFT_PYTHON"] = "/nonexistent/python3"
        sha_env.pop("SIFT_MODELS", None)
        sha_src = base / "sha_src"
        sha_src.mkdir()
        sha_home = base / "sha_home"
        sha_home.mkdir(mode=0o700)
        sha_expected = []
        for idx in range(7):
            sz = make_sized_png(sha_src / f"big_{idx:02d}.png", seed=2000 + idx, target_min_bytes=1_060_000 + idx * 60_000)
            sha_expected.append((f"big_{idx:02d}.png", sz))
        sha_expected.sort(key=lambda t: (-t[1], t[0]))

        # JPEG with EXIF DateTimeOriginal + GPS + sentinel phrase in txt.
        exif_jpg = sha_src / "exif_gps.jpg"
        exif = Image.Exif()
        exif[0x9003] = "2024:12:25 08:15:00"
        exif[0x0132] = "2024:12:25 08:15:00"
        exif[0x8825] = {1: "N", 2: (35.0, 0.0, 0.0), 3: "W", 4: (80.0, 0.0, 0.0)}
        Image.new("RGB", (320, 240), (120, 160, 200)).save(exif_jpg, format="JPEG", exif=exif.tobytes())
        secret_sentinel = "SECRET_NEVER_LOG_THIS_BODY_99182"
        txt_doc = sha_src / "note.txt"
        txt_doc.write_text(f"{secret_sentinel}\nPlain text body.\n")
        md_doc = sha_src / "readme.md"
        md_doc.write_text("# Heading\nMarkdown sentinel MD_NEVER_LOG_7731\n")

        # Invalid combinations with none -> exit 2.
        for bad_args in (
            ["--attributes", "none,ocr"],
            ["--attributes", "none", "--ocr"],
            ["--attributes", "none", "--embed"],
            ["--attributes", "photo:none"],
        ):
            r_inv = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), *bad_args], env=sha_env)
            assert r_inv.returncode == 2, f"{bad_args}: {r_inv.returncode} {r_inv.stderr}"
            assert json.loads(r_inv.stderr)["code"] == "INVALID_ARGS"

        # 5-file >1 MB size-desc dry-run + live with broken Python.
        r_sdry = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--attributes", "none", "--debug", "--dry-run"], env=sha_env)
        assert r_sdry.returncode == 0, r_sdry.stderr
        sdry = json.loads(r_sdry.stdout)
        assert sdry["sha_only"] is True and sdry["attributes_spec"] == ["none"]
        assert [p["path"] for p in sdry["selected_preview"]] == [t[0] for t in sha_expected[:5]]
        assert all(p["sha_only"] is True for p in sdry["selected_preview"])

        r_s1 = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--attributes", "none", "--debug"], env=sha_env)
        assert r_s1.returncode == 0, r_s1.stderr
        s1 = json.loads(r_s1.stdout)
        assert s1["counts"]["indexed"] == 5 and s1["counts"]["deferred"] == 2 and s1["run_id"].startswith("run_")
        # Second --max-files 5 pass skips the 5 unchanged files (emitting debug/file_skip) and advances to the remaining 2.
        r_srep = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--attributes", "none", "--debug"], env=sha_env)
        assert r_srep.returncode == 0, r_srep.stderr
        srep = json.loads(r_srep.stdout)
        assert srep["counts"]["unchanged"] == 5 and srep["counts"]["indexed"] == 2 and srep["counts"]["deferred"] == 0, srep
        # Third pass confirms all 7 >1 MB files are unchanged with zero new indexing.
        r_s2 = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--attributes", "none"], env=sha_env)
        assert r_s2.returncode == 0, r_s2.stderr
        s2 = json.loads(r_s2.stdout)
        assert s2["counts"]["unchanged"] == 7 and s2["counts"]["indexed"] == 0, s2

        # Index EXIF/GPS jpeg + copy + move + edit in SHA-only mode.
        r_ex = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--file", str(exif_jpg), "--file", str(txt_doc), "--file", str(md_doc), "--attributes", "none", "--debug"], env=sha_env)
        assert r_ex.returncode == 0, r_ex.stderr
        exif_sha = hashlib.sha256(exif_jpg.read_bytes()).hexdigest()
        conn_sha = sqlite3.connect(sha_home / "catalog.sqlite3")
        assert conn_sha.execute("PRAGMA user_version").fetchone()[0] == 3
        row_ex = conn_sha.execute("SELECT policy, captured, lat, lon FROM assets WHERE hash=?", (exif_sha,)).fetchone()
        assert row_ex == ("sha-only", None, None, None), row_ex
        assert conn_sha.execute("SELECT count(*) FROM segments").fetchone()[0] == 0
        assert conn_sha.execute("SELECT count(*) FROM asset_attributes").fetchone()[0] == 0
        # Verify zero separate log files anywhere in sha_home.
        log_files = [p.name for p in sha_home.iterdir() if p.suffix in (".log", ".jsonl", ".txt")]
        assert not log_files, f"unexpected separate log files: {log_files}"
        # Verify status reports sha_only.
        st_sha = json.loads(run_sift(binary, ["--home", str(sha_home), "status"], env=sha_env).stdout)
        assert st_sha["capabilities"] == ["sha_only"], st_sha["capabilities"]

        # Copy, move, edit in SHA-only mode -> historical observation tracking.
        exif_copy = sha_src / "exif_copy.jpg"
        exif_copy.write_bytes(exif_jpg.read_bytes())
        r_cp = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--file", str(exif_copy), "--attributes", "none"], env=sha_env)
        assert r_cp.returncode == 0 and json.loads(r_cp.stdout)["counts"]["duplicate"] == 1
        exif_moved = sha_src / "exif_moved.jpg"
        exif_copy.rename(exif_moved)
        # Full SHA-only scan marks exif_copy.jpg historical, exif_moved.jpg current.
        r_full_sha = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--attributes", "none"], env=sha_env)
        assert r_full_sha.returncode == 0, r_full_sha.stderr
        asset_ex = json.loads(run_sift(binary, ["--home", str(sha_home), "asset", exif_sha], env=sha_env).stdout)
        cur_p = {l["path"] for l in asset_ex["locations"]["current"]}
        hist_p = {l["path"] for l in asset_ex["locations"]["historical"]}
        assert {"exif_gps.jpg", "exif_moved.jpg"}.issubset(cur_p) and "exif_copy.jpg" in hist_p

        # Later enrich ONLY exif_gps.jpg to metadata (using real Python), then confirm --attributes none never downgrades it!
        r_enr = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--file", str(exif_jpg), "--attributes", "metadata"], env=env)
        assert r_enr.returncode == 0, r_enr.stderr
        row_enr = conn_sha.execute("SELECT policy, captured, lat, lon FROM assets WHERE hash=?", (exif_sha,)).fetchone()
        assert row_enr[0].startswith("extract-3:") and row_enr[1] and row_enr[2] is not None and row_enr[3] is not None, row_enr
        r_nodown = run_sift(binary, ["--home", str(sha_home), "index", "--source", "sha", "--root", str(sha_src), "--file", str(exif_jpg), "--attributes", "none", "--verify"], env=sha_env)
        assert r_nodown.returncode == 0, r_nodown.stderr
        nodown_run = json.loads(r_nodown.stdout)["run_id"]
        nd_logs = json.loads(run_sift(binary, ["--home", str(sha_home), "logs", "--run-id", nodown_run], env=sha_env).stdout)
        assert any(e["stage"] == "file_updated" and e["detail"].get("sha_only") is False for e in nd_logs["entries"]), nd_logs
        row_after = conn_sha.execute("SELECT policy, captured, lat, lon FROM assets WHERE hash=?", (exif_sha,)).fetchone()
        assert row_after == row_enr, (row_after, row_enr)
        conn_sha.close()

        # Verify zero file-content, EXIF date, or GPS leaked into runtime_logs.
        all_logs_raw = run_sift(binary, ["--home", str(sha_home), "logs", "--limit", "500"], env=sha_env).stdout
        for forbidden_tok in (secret_sentinel, "MD_NEVER_LOG_7731", "2024:12:25", "2024-12-25", "35.0", "-80.0"):
            assert forbidden_tok not in all_logs_raw, f"privacy leak in runtime_logs: {forbidden_tok}"
        rep_logs = json.loads(run_sift(binary, ["--home", str(sha_home), "logs", "--run-id", srep["run_id"], "--level", "debug", "--limit", "50"], env=sha_env).stdout)
        assert rep_logs["source_db"] == "local_live" and rep_logs["active_lock"] is False
        assert any(e["stage"] == "file_skip" for e in rep_logs["entries"])
        assert not any(e["stage"] == "worker_probe" for e in rep_logs["entries"])
        # Verify --after-id pagination.
        if rep_logs["entries"]:
            first_id = rep_logs["entries"][0]["id"]
            page2 = json.loads(run_sift(binary, ["--home", str(sha_home), "logs", "--run-id", srep["run_id"], "--level", "debug", "--after-id", str(first_id)], env=sha_env).stdout)
            assert all(e["id"] > first_id for e in page2["entries"])

        # 13. Smart file-type-aware attribute applicability.
        app_home = base / "app_home"
        app_home.mkdir(mode=0o700)
        app_env = env.copy()
        app_env.pop("SIFT_MODELS", None)
        # Document-only visual_embed must NOT require SIFT_MODELS.
        r_doc_only = run_sift(binary, ["--home", str(app_home), "index", "--source", "app", "--root", str(sha_src), "--file", str(txt_doc), "--attributes", "native_text,visual_embed"], env=app_env)
        assert r_doc_only.returncode == 0, r_doc_only.stderr
        txt_sha = hashlib.sha256(txt_doc.read_bytes()).hexdigest()
        txt_asset = json.loads(run_sift(binary, ["--home", str(app_home), "asset", txt_sha], env=app_env).stdout)
        assert txt_asset["attributes"]["details"]["native_text"]["status"] == "populated"
        assert txt_asset["attributes"]["details"]["visual_embed"]["status"] == "not_applicable"
        # Scoped selection leaving .md SHA-only while enriching photo metadata.
        r_sc = run_sift(binary, ["--home", str(app_home), "index", "--source", "app", "--root", str(sha_src), "--file", str(exif_jpg), "--file", str(md_doc), "--attributes", "photo:metadata,txt:native_text", "--debug"], env=app_env)
        assert r_sc.returncode == 0, r_sc.stderr
        md_sha = hashlib.sha256(md_doc.read_bytes()).hexdigest()
        md_asset = json.loads(run_sift(binary, ["--home", str(app_home), "asset", md_sha], env=app_env).stdout)
        assert md_asset["policy"] == "sha-only" and md_asset["attributes"]["populated"] == []
        # Deferred visual_embed photo must not block a doc-only --max-files 1 run without SIFT_MODELS.
        def_src = base / "def_src"
        def_src.mkdir()
        def_home = base / "def_home"
        def_home.mkdir(mode=0o700)
        make_sized_txt(def_src / "aaa_big.txt", "LARGE_TXT_FIRST", 50_000)
        Image.new("RGB", (64, 64), (10, 20, 30)).save(def_src / "zzz_small.jpg", format="JPEG")
        r_def = run_sift(binary, ["--home", str(def_home), "index", "--source", "df", "--root", str(def_src), "--sort", "size-desc", "--max-files", "1", "--attributes", "native_text,visual_embed"], env=app_env)
        assert r_def.returncode == 0 and json.loads(r_def.stdout)["counts"]["indexed"] == 1, r_def.stderr
        # Dry-run matrix for global native_text,ocr,visual_embed across photo + txt.
        r_gdry = run_sift(binary, ["--home", str(app_home), "index", "--source", "app", "--root", str(sha_src), "--file", str(exif_jpg), "--file", str(txt_doc), "--attributes", "native_text,ocr,visual_embed", "--dry-run"], env=app_env)
        assert r_gdry.returncode == 0, r_gdry.stderr
        by_p = {e["path"]: e for e in json.loads(r_gdry.stdout)["selected_preview"]}
        assert "native_text" in by_p["exif_gps.jpg"]["not_applicable_attributes"]
        assert "ocr" in by_p["exif_gps.jpg"]["applicable_attributes"] and "visual_embed" in by_p["exif_gps.jpg"]["applicable_attributes"]
        assert "ocr" in by_p["note.txt"]["not_applicable_attributes"] and "visual_embed" in by_p["note.txt"]["not_applicable_attributes"]
        assert "native_text" in by_p["note.txt"]["applicable_attributes"]

        # 14. Batch op "logs".
        r_blog = subprocess.run(
            [str(binary), "--home", str(sha_home), "batch", "--input", "-"],
            input='{"id":"L1","op":"logs","level":"info","limit":5}\n',
            text=True, capture_output=True, env=sha_env, timeout=30, check=False,
        )
        assert r_blog.returncode == 0, r_blog.stderr
        bl = json.loads(r_blog.stdout.splitlines()[0])
        assert bl["ok"] is True and bl["id"] == "L1" and bl["result"]["source_db"] == "local_live" and len(bl["result"]["entries"]) == 5

        # 15. Staged --live visibility while sift.lock is held, crash/resume preserving logs, and zero WAL on share.
        live_share = base / "live_share"
        live_share.mkdir(mode=0o755)
        live_work = base / "live_work"
        live_work.mkdir(mode=0o700)
        live_home = live_share / ".sift-catalog"
        for i in range(6):
            make_sized_png(live_share / f"f_{i}.png", seed=3000 + i, target_min_bytes=1_050_000 + i * 20_000)
        r_lv1 = run_sift(binary, ["--home", str(live_home), "--storage", "staged", "--work-dir", str(live_work), "index", "--source", "lv", "--root", str(live_share), "--allow-home-in-root", "--min-size", "1M", "--sort", "size-desc", "--max-files", "3", "--attributes", "none", "--debug"], env=sha_env)
        assert r_lv1.returncode == 0, r_lv1.stderr
        lv1_run = json.loads(r_lv1.stdout)["run_id"]
        # Simulate an active writer or crashed writer holding sift.lock.
        lv_lock = live_home / "sift.lock"
        lv_lock.write_text('{"pid":99998,"mode":"staged"}\n')
        r_lv_blk = run_sift(binary, ["--home", str(live_home), "--work-dir", str(live_work), "logs"], env=sha_env)
        assert r_lv_blk.returncode == 1 and json.loads(r_lv_blk.stderr)["code"] == "CATALOG_LOCKED"
        r_lv_live = run_sift(binary, ["--home", str(live_home), "--work-dir", str(live_work), "logs", "--live", "--run-id", lv1_run, "--limit", "50"], env=sha_env)
        assert r_lv_live.returncode == 0, r_lv_live.stderr
        lv_live = json.loads(r_lv_live.stdout)
        assert lv_live["source_db"] == "staged_live_workdir" and lv_live["active_lock"] is True
        assert any(e["stage"] == "staged_ready" for e in lv_live["entries"])
        # Initial-run lock WITHOUT sift-staged.json -> sift logs returns CATALOG_LOCKED; --live does not create missing work_dir.
        init_share = base / "init_lock_share"
        init_share.mkdir(mode=0o755)
        (init_share / "sift.lock").write_text('{"pid":99997,"mode":"staged"}\n')
        missing_wd = base / "never_created_workdir"
        r_il = run_sift(binary, ["--home", str(init_share), "logs"], env=sha_env)
        assert r_il.returncode == 1 and json.loads(r_il.stderr)["code"] == "CATALOG_LOCKED", r_il.stderr
        r_il_live = run_sift(binary, ["--home", str(init_share), "--work-dir", str(missing_wd), "logs", "--live"], env=sha_env)
        assert r_il_live.returncode == 1 and json.loads(r_il_live.stderr)["code"] == "CATALOG_LOCKED", r_il_live.stderr
        assert not missing_wd.exists(), "read-only logs --live must not create missing work-dir"
        # Remove stale lock and resume -> prior run logs are preserved and published to share.
        lv_lock.unlink()
        r_lv2 = run_sift(binary, ["--home", str(live_home), "--storage", "staged", "--work-dir", str(live_work), "index", "--source", "lv", "--root", str(live_share), "--allow-home-in-root", "--min-size", "1M", "--sort", "size-desc", "--max-files", "3", "--attributes", "none", "--debug"], env=sha_env)
        assert r_lv2.returncode == 0, r_lv2.stderr
        lv2_run = json.loads(r_lv2.stdout)["run_id"]
        lv_pub = json.loads(run_sift(binary, ["--home", str(live_home), "--work-dir", str(live_work), "logs", "--limit", "200"], env=sha_env).stdout)
        assert lv_pub["source_db"] == "staged_published_cache" and lv_pub["active_lock"] is False
        run_ids_seen = {e["run_id"] for e in lv_pub["entries"]}
        assert {lv1_run, lv2_run}.issubset(run_ids_seen), run_ids_seen
        assert not [p for p in live_home.iterdir() if p.name.endswith(("-wal", "-shm", "-journal", ".log", ".jsonl"))]

        # 16. Concurrent live local-WAL read during an active index run (zero SQLITE_BUSY).
        conc_home = base / "conc_home"
        conc_home.mkdir(mode=0o700)
        conc_src = base / "conc_src"
        conc_src.mkdir()
        for i in range(10):
            make_sized_png(conc_src / f"c_{i:02d}.png", seed=4000 + i, target_min_bytes=1_200_000)
        idx_proc = subprocess.Popen(
            [str(binary), "--home", str(conc_home), "index", "--source", "cc", "--root", str(conc_src), "--attributes", "none", "--debug"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=sha_env,
        )
        poll_ok = 0
        poll_errors = []
        while idx_proc.poll() is None:
            pr = run_sift(binary, ["--home", str(conc_home), "logs", "--limit", "50"], env=sha_env)
            if pr.returncode == 0:
                poll_ok += 1
            else:
                msg = pr.stderr
                if "CATALOG_MISSING" not in msg:
                    poll_errors.append(msg)
        idx_out, idx_err = idx_proc.communicate(timeout=30)
        assert idx_proc.returncode == 0, idx_err
        assert not poll_errors, f"concurrent WAL read errors: {poll_errors}"
        final_conc = json.loads(run_sift(binary, ["--home", str(conc_home), "logs", "--limit", "100"], env=sha_env).stdout)
        assert final_conc["total"] >= 12 and final_conc["source_db"] == "local_live"

        # 17. Arbitrary regular-file SHA-only hashing (--attributes none and --all-files),
        #     exclusions (symlink, FIFO), size-desc across media + other, and media-only prune preservation.
        arb_src = base / "arb_src"
        arb_src.mkdir()
        arb_home = base / "arb_home"
        arb_home.mkdir(mode=0o700)
        (arb_src / "archive.7z").write_bytes(b"Z" * 1_400_000)
        (arb_src / "design.psd").write_bytes(b"P" * 1_200_000)
        (arb_src / "blob.bin").write_bytes(b"B" * 1_100_000)
        (arb_src / "noextfile").write_bytes(b"B" * 1_100_000)  # duplicate of blob.bin
        (arb_src / "empty.dat").write_bytes(b"")
        (arb_src / "note.txt").write_text("Small text file for mixed --all-files test.\n")
        (arb_src / "link_to_7z.7z").symlink_to(arb_src / "archive.7z")
        os.mkfifo(arb_src / "named_pipe")

        r_arb_dry = run_sift(
            binary,
            ["--home", str(arb_home), "index", "--source", "arb", "--root", str(arb_src), "--min-size", "1M", "--sort", "size-desc", "--attributes", "none", "--dry-run"],
            env=sha_env,
        )
        assert r_arb_dry.returncode == 0, r_arb_dry.stderr
        arb_dry = json.loads(r_arb_dry.stdout)
        assert arb_dry["include_all_files"] is True and arb_dry["enumeration_complete"] is True
        assert arb_dry["selection_scope"] == "complete_tree"
        assert [p["path"] for p in arb_dry["selected_preview"]] == ["archive.7z", "design.psd", "blob.bin", "noextfile"], arb_dry["selected_preview"]
        assert all(p["media"] == "other" for p in arb_dry["selected_preview"])

        # Full SHA-only run (must NOT hang on FIFO or follow symlink).
        r_arb = run_sift(
            binary,
            ["--home", str(arb_home), "index", "--source", "arb", "--root", str(arb_src), "--attributes", "none", "--debug"],
            env=sha_env,
        )
        assert r_arb.returncode == 0, r_arb.stderr
        arb_res = json.loads(r_arb.stdout)
        assert arb_res["counts"]["other_files"] == 5 and arb_res["counts"]["duplicate"] == 1 and arb_res["counts"]["excluded"] >= 2, arb_res
        arb_stats = json.loads(run_sift(binary, ["--home", str(arb_home), "stats"], env=sha_env).stdout)
        assert arb_stats["by_media"]["other"] == 4, arb_stats  # 5 files, 2 share same SHA
        arb_dups = json.loads(run_sift(binary, ["--home", str(arb_home), "duplicates"], env=sha_env).stdout)
        assert len(arb_dups["groups"]) == 1

        # Mixed --all-files run: extracts native_text from note.txt AND SHA-hashes archive.zip as media='other' in one pass.
        mix_home = base / "arb_mix_home"
        mix_home.mkdir(mode=0o700)
        r_mix = run_sift(
            binary,
            ["--home", str(mix_home), "index", "--source", "mx", "--root", str(arb_src), "--attributes", "native_text", "--all-files"],
            env=env,
        )
        assert r_mix.returncode == 0, r_mix.stderr
        mix_res = json.loads(r_mix.stdout)
        assert mix_res["include_all_files"] is True and mix_res["counts"]["other_files"] == 5, mix_res
        mix_stats = json.loads(run_sift(binary, ["--home", str(mix_home), "stats"], env=env).stdout)
        assert mix_stats["by_media"]["other"] == 4 and mix_stats["by_media"]["document"] == 1, mix_stats

        # Later media-only full scan must NOT prune media='other' files.
        r_mo = run_sift(
            binary,
            ["--home", str(arb_home), "index", "--source", "arb", "--root", str(arb_src), "--attributes", "native_text"],
            env=env,
        )
        assert r_mo.returncode == 0, r_mo.stderr
        with sqlite3.connect(arb_home / "catalog.sqlite3") as con:
            other_present = con.execute(
                "SELECT count(*) FROM files f JOIN assets a ON a.hash=f.hash WHERE a.media='other' AND f.present=1"
            ).fetchone()[0]
            assert other_present == 5, f"media-only scan pruned other files: {other_present}"
            other_hist = con.execute(
                "SELECT count(*) FROM observations o JOIN assets a ON a.hash=o.hash WHERE a.media='other' AND o.status='historical'"
            ).fetchone()[0]
            assert other_hist == 0, f"media-only scan marked other obs historical: {other_hist}"

        # 18. Unreadable subdirectory (chmod 0o000): exit 4, incomplete_enumeration,
        #     selection_not_globally_complete, live walk_error log, and ZERO pruning of prior entries.
        unr_src = base / "unr_src"
        unr_sub = unr_src / "locked_sub"
        unr_sub.mkdir(parents=True)
        unr_home = base / "unr_home"
        unr_home.mkdir(mode=0o700)
        (unr_src / "visible.bin").write_bytes(b"V" * 1_100_000)
        (unr_sub / "hidden_inside.bin").write_bytes(b"H" * 2_000_000)

        r_pre = run_sift(
            binary,
            ["--home", str(unr_home), "index", "--source", "unr", "--root", str(unr_src), "--attributes", "none"],
            env=sha_env,
        )
        assert r_pre.returncode == 0, r_pre.stderr
        hidden_sha = hashlib.sha256((unr_sub / "hidden_inside.bin").read_bytes()).hexdigest()

        try:
            unr_sub.chmod(0o000)
            # Only enforce chmod test if not running as root.
            if not os.access(unr_sub, os.R_OK):
                r_udry = run_sift(
                    binary,
                    ["--home", str(unr_home), "index", "--source", "unr", "--root", str(unr_src), "--min-size", "1M", "--sort", "size-desc", "--max-files", "5", "--attributes", "none", "--dry-run"],
                    env=sha_env,
                )
                assert r_udry.returncode == 4, (r_udry.returncode, r_udry.stdout, r_udry.stderr)
                ud = json.loads(r_udry.stdout)
                assert ud["enumeration_complete"] is False and ud["counts"]["walk_errors"] == 1, ud
                assert ud["selection_scope"] == "partial_readable_subtrees_only", ud
                assert "incomplete_enumeration" in ud["warnings"] and "selection_not_globally_complete" in ud["warnings"], ud

                r_ulive = run_sift(
                    binary,
                    ["--home", str(unr_home), "index", "--source", "unr", "--root", str(unr_src), "--attributes", "none", "--debug"],
                    env=sha_env,
                )
                assert r_ulive.returncode == 4, (r_ulive.returncode, r_ulive.stdout, r_ulive.stderr)
                ul = json.loads(r_ulive.stdout)
                assert ul["enumeration_complete"] is False and ul["partial"] is True, ul
                u_st = json.loads(run_sift(binary, ["--home", str(unr_home), "status"], env=sha_env).stdout)
                assert u_st["coverage"] == "partial", u_st
                u_asset = json.loads(run_sift(binary, ["--home", str(unr_home), "asset", hidden_sha], env=sha_env).stdout)
                assert any(l["path"] == "locked_sub/hidden_inside.bin" for l in u_asset["locations"]["current"]), u_asset
                u_logs = json.loads(run_sift(binary, ["--home", str(unr_home), "logs", "--run-id", ul["run_id"], "--limit", "100"], env=sha_env).stdout)
                stages = {e["stage"] for e in u_logs["entries"]}
                assert "walk_error" in stages and "incomplete_enumeration" in stages, stages
        finally:
            unr_sub.chmod(0o755)

        # 19. Repeatable --subdir and --exclude: canonical root-relative paths, partial non-pruning, skipped entries.
        sd_src = base / "sd_src"
        (sd_src / "sub_a").mkdir(parents=True)
        (sd_src / "sub_b").mkdir(parents=True)
        (sd_src / "sub_a" / "skip_dir").mkdir(parents=True)
        sd_home = base / "sd_home"
        sd_home.mkdir(mode=0o700)
        (sd_src / "sub_a" / "keep.bin").write_bytes(b"K" * 1_100_000)
        (sd_src / "sub_a" / "skip_dir" / "ignored.bin").write_bytes(b"I" * 2_000_000)
        (sd_src / "sub_b" / "sibling.bin").write_bytes(b"S" * 1_500_000)
        sib_sha = hashlib.sha256((sd_src / "sub_b" / "sibling.bin").read_bytes()).hexdigest()

        r_sd_init = run_sift(
            binary,
            ["--home", str(sd_home), "index", "--source", "sd", "--root", str(sd_src), "--attributes", "none"],
            env=sha_env,
        )
        assert r_sd_init.returncode == 0, r_sd_init.stderr

        r_sd_sub = run_sift(
            binary,
            [
                "--home", str(sd_home), "index", "--source", "sd", "--root", str(sd_src),
                "--subdir", "sub_a", "--exclude", "skip_dir", "--attributes", "none", "--debug",
            ],
            env=sha_env,
        )
        assert r_sd_sub.returncode == 0, r_sd_sub.stderr
        sd_res = json.loads(r_sd_sub.stdout)
        assert sd_res["partial"] is True and sd_res["counts"]["excluded"] >= 1, sd_res
        assert sd_res["counts"]["unchanged"] == 1 and sd_res["counts"]["indexed"] == 0, sd_res
        assert sd_res["subdirs"] == ["sub_a"] and sd_res["excludes"] == ["skip_dir"], sd_res
        sib_asset = json.loads(run_sift(binary, ["--home", str(sd_home), "asset", sib_sha], env=sha_env).stdout)
        assert any(l["path"] == "sub_b/sibling.bin" for l in sib_asset["locations"]["current"]), sib_asset
        # Verify --subdir + --file is rejected with exit 2.
        r_sd_bad = run_sift(
            binary,
            [
                "--home", str(sd_home), "index", "--source", "sd", "--root", str(sd_src),
                "--subdir", "sub_a", "--file", str(sd_src / "sub_a" / "keep.bin"), "--attributes", "none",
            ],
            env=sha_env,
        )
        assert r_sd_bad.returncode == 2 and json.loads(r_sd_bad.stderr)["code"] == "INVALID_ARGS"
        # Nested --subdir collapses without double-counting; trailing-slash symlink refused; --subdir matching --exclude refused.
        (sd_src / "sub_a" / "child").mkdir()
        (sd_src / "sub_a" / "child" / "c.bin").write_bytes(b"C" * 1_100_000)
        (sd_src / "sym_dir").symlink_to(sd_src / "sub_a")
        r_sd_nest = run_sift(
            binary,
            [
                "--home", str(sd_home), "index", "--source", "sd", "--root", str(sd_src),
                "--subdir", "sub_a", "--subdir", "sub_a/child", "--exclude", "skip_dir",
                "--attributes", "none", "--dry-run",
            ],
            env=sha_env,
        )
        assert r_sd_nest.returncode == 0, r_sd_nest.stderr
        sdn = json.loads(r_sd_nest.stdout)
        assert sdn["subdirs"] == ["sub_a"] and sdn["counts"]["visited"] == 2, sdn
        r_sd_sym = run_sift(
            binary,
            ["--home", str(sd_home), "index", "--source", "sd", "--root", str(sd_src), "--subdir", "sym_dir/", "--attributes", "none", "--dry-run"],
            env=sha_env,
        )
        assert r_sd_sym.returncode == 2 and json.loads(r_sd_sym.stderr)["code"] == "INVALID_ARGS", r_sd_sym.stderr
        r_sd_ex = run_sift(
            binary,
            ["--home", str(sd_home), "index", "--source", "sd", "--root", str(sd_src), "--subdir", "sub_a/skip_dir", "--exclude", "skip_dir", "--attributes", "none", "--dry-run"],
            env=sha_env,
        )
        assert r_sd_ex.returncode == 2 and json.loads(r_sd_ex.stderr)["code"] == "INVALID_ARGS", r_sd_ex.stderr

        # 20. Week 2 formats: scoped email, structured_web, and read-only archive extraction + --attributes none fast path.
        import zipfile as _zf
        w2_src = base / "w2_src"
        w2_src.mkdir()
        w2_home = base / "w2_home"
        w2_home.mkdir(mode=0o700)
        (w2_src / "msg.eml").write_text("From: a@example.invalid\nTo: b@example.invalid\nSubject: W2MAILTOK\n\nBody W2MAILTOK\n")
        (w2_src / "data.csv").write_text("id;label\nW2CSVTOK;ok\n")
        with _zf.ZipFile(w2_src / "pack.zip", "w") as zfh:
            zfh.writestr("inner/W2ZIPTOK.dat", b"abc")
        r_w2 = run_sift(
            binary,
            ["--home", str(w2_home), "index", "--source", "w2", "--root", str(w2_src), "--attributes", "email:native_text,archive:native_text,csv:native_text"],
            env=env,
        )
        assert r_w2.returncode == 0, r_w2.stderr
        for tok, med, knd in (("W2MAILTOK", "email", "email"), ("W2CSVTOK", "document", "spreadsheet"), ("W2ZIPTOK", "archive", "archive")):
            sr = json.loads(run_sift(binary, ["--home", str(w2_home), "search", "--text", tok, "--media", med, "--kind", knd], env=env).stdout)
            assert sr["hits"], f"missing {tok} ({med}/{knd}): {sr}"
        w2_sha_home = base / "w2_sha_home"
        w2_sha_home.mkdir(mode=0o700)
        r_w2_sha = run_sift(binary, ["--home", str(w2_sha_home), "index", "--source", "w2", "--root", str(w2_src), "--attributes", "none"], env=sha_env)
        assert r_w2_sha.returncode == 0, r_w2_sha.stderr

    print(f"Passed staged_partial.py (models={models_available})")


if __name__ == "__main__":
    main()
