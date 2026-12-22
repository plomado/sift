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
            assert con.execute("PRAGMA user_version").fetchone()[0] == 2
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

    print(f"Passed staged_partial.py (models={models_available})")


if __name__ == "__main__":
    main()
