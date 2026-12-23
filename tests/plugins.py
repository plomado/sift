"""End-to-end tests for Sift's versioned plugin system (schema v4, selective upgrades, security, search UX)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tools.bench.pdf_writer import write_text_pdf


def _run(args: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    p = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    return p.returncode, p.stdout, p.stderr


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _font(sz: int):
    for cand in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        if Path(cand).is_file():
            return ImageFont.truetype(cand, sz)
    return ImageFont.load_default()


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: tests/plugins.py <sift_binary>")
    sift_bin = str(Path(sys.argv[1]).resolve())
    models_dir = os.environ.get("SIFT_MODELS")
    base_env = dict(os.environ)
    base_env["SIFT_PYTHON"] = sys.executable

    # 1. Registry discovery without --home
    rc, out, err = _run([sift_bin, "plugins"], env=base_env)
    assert rc == 0, f"plugins failed: {rc} {err}"
    pl = json.loads(out)
    by_id = {p["id"]: p for p in pl["plugins"]}
    for core_id in ("metadata", "native_text", "ocr", "visual_embed"):
        assert core_id in by_id and by_id[core_id]["status"] == "core"
    assert by_id["audio_transcript"]["status"] == "optional_probationary"
    assert by_id["audio_transcript"]["enabled_by_default"] is False
    assert by_id["audio_transcript"]["provider_available"] is False
    for refused in ("objects", "summary_plain", "summary_deep"):
        assert refused not in by_id and refused in pl["refused_unproven"]

    # --stale without --home rejected cleanly
    rc, _, err = _run([sift_bin, "plugins", "--stale"], env=base_env)
    assert rc == 2, f"expected exit 2 for --stale without --home, got {rc} {err}"

    with tempfile.TemporaryDirectory(prefix="sift-plugins-test-") as td:
        root = Path(td)
        src = root / "src"
        home = root / "home"
        pdir = root / "plugins"
        for d in (src, home, pdir):
            d.mkdir(mode=0o700)

        # Build mixed synthetic folder (jpg, pdf, txt, csv, eml, zip, mp4 if av available)
        img_p = src / "photo.jpg"
        im = Image.new("RGB", (600, 320), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        dr.text((30, 80), "MERIDIAN INVOICE", fill=(10, 10, 10), font=_font(36))
        dr.text((30, 160), "TOTAL USD 125.00", fill=(10, 10, 10), font=_font(36))
        im.save(img_p)

        pdf_p = src / "handbook.pdf"
        write_text_pdf(
            pdf_p,
            [
                ["Overview page one", "General alpha beta intro."],
                ["Second page details", "Vendor Meridian approval deadline December 19."],
                ["Scattered page three", "alpha filler words middle section beta"],
            ],
        )
        (src / "exact_note.txt").write_text("This note has alpha beta together right here.\n", encoding="utf-8")
        (src / "ledger.csv").write_text("item,cost\nwidget,12.50\n", encoding="utf-8")
        (src / "thread.eml").write_text(
            "From: a@example.invalid\nTo: b@example.invalid\nSubject: Notice\n"
            "Date: Tue, 22 Dec 2026 10:00:00 +0000\n\nBody text check.\n",
            encoding="utf-8",
        )
        with zipfile.ZipFile(src / "bundle.zip", "w") as zf:
            zf.writestr("dir/nested_item.txt", b"data")

        orig_hashes = {p.name: _sha256(p) for p in src.iterdir() if p.is_file()}

        # 2. Refused unproven & optional probationary without provider
        for bad_attr in ("objects", "summary_plain", "summary_deep", "audio_transcript", "transcript"):
            rc, _, err = _run(
                [sift_bin, "--home", str(home), "index", "--source", "t", "--root", str(src), "--plugins", bad_attr],
                env=base_env,
            )
            assert rc == 3, f"expected exit 3 for {bad_attr}, got {rc} {err}"

        # 3. Built-in 4 core plugins index (include visual_embed if SIFT_MODELS set)
        idx_flags = ["--ocr"]
        if models_dir:
            idx_flags.append("--embed")
            base_env["SIFT_MODELS"] = models_dir
        rc, out, err = _run(
            [sift_bin, "--home", str(home), "index", "--source", "t", "--root", str(src), *idx_flags],
            env=base_env,
        )
        assert rc == 0, f"index failed: {rc} {out} {err}"
        rep1 = json.loads(out)
        assert rep1["plugin_upgrades"] == 0
        assert rep1["plugins_run"]["metadata"] == 6
        assert rep1["plugins_run"]["native_text"] == 5
        assert rep1["plugins_run"]["ocr"] == 2
        if models_dir:
            assert rep1["plugins_run"]["visual_embed"] == 1

        db = home / "catalog.sqlite3"
        con = sqlite3.connect(db)
        assert con.execute("PRAGMA user_version").fetchone()[0] == 4
        assert con.execute("SELECT count(*) FROM plugin_records").fetchone()[0] >= 6
        photo_sha = con.execute("SELECT hash FROM files WHERE path='photo.jpg'").fetchone()[0]
        orig_vec = con.execute("SELECT vector, vector_plugin_version FROM segments WHERE hash=?", (photo_sha,)).fetchone()
        if models_dir:
            assert orig_vec[0] is not None and orig_vec[1] == "visual_embed/1.0.0"

        # 4. Selective built-in OCR upgrade (1.0.0 -> 1.1.0) WITHOUT SIFT_MODELS (proving zero CLIP recomputation!)
        con.execute("UPDATE asset_attributes SET plugin_version='ocr/1.0.0' WHERE attribute='ocr' AND status='populated'")
        con.execute("UPDATE segments SET plugin_version='ocr/1.0.0' WHERE plugin_id='ocr'")
        con.commit()
        con.close()

        rc, out, err = _run([sift_bin, "--home", str(home), "plugins", "--stale"], env=base_env)
        assert rc == 0, err
        stale = json.loads(out)
        assert [p["id"] for p in stale["plugins"]] == ["ocr"], stale
        assert stale["plugins"][0]["stale_assets"] == 2, stale

        no_models_env = {k: v for k, v in base_env.items() if k != "SIFT_MODELS"}
        rc, out, err = _run(
            [sift_bin, "--home", str(home), "index", "--source", "t", "--root", str(src), *idx_flags],
            env=no_models_env,
        )
        assert rc == 0, f"selective OCR upgrade failed (should NOT need SIFT_MODELS): {rc} {out} {err}"
        rep2 = json.loads(out)
        assert rep2["plugin_upgrades"] == 2, rep2
        assert rep2["plugins_run"] == {"ocr": 2}, rep2
        assert rep2["counts"]["unchanged"] == 4, rep2

        con = sqlite3.connect(db)
        new_vec = con.execute("SELECT vector, vector_plugin_version FROM segments WHERE hash=?", (photo_sha,)).fetchone()
        if models_dir:
            assert new_vec == orig_vec, "existing CLIP vector must be preserved byte-for-byte across OCR upgrade!"
        ocr_vers = {r[0] for r in con.execute("SELECT plugin_version FROM asset_attributes WHERE attribute='ocr' AND status='populated'")}
        assert ocr_vers == {"ocr/1.5.0"}, ocr_vers
        con.close()

        # 5. External process plugin lifecycle: v1.0.0 -> search --plugin -> v2.0.0 selective upgrade
        ext_py = pdir / "ext_tagger.py"
        ext_py.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "VER = '1.0.0'\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'ext_tagger','version':VER,'media':['document','email'],'description':'Test tagger'}))\n"
            "    raise SystemExit(0)\n"
            "req = json.loads(sys.stdin.readline())\n"
            "print(json.dumps({'ok':{'plugin_id':'ext_tagger','plugin_version':VER,'records':[{"
            "'locator':{'type':'plugin','plugin':'ext_tagger'},"
            "'text':'exttok_' + VER,"
            "'kinds':['ext_tag'],"
            "'metadata':{'ver':VER,'media':req['media']}"
            "}]}}))\n",
            encoding="utf-8",
        )
        os.chmod(ext_py, 0o700)

        rc, out, err = _run(
            [sift_bin, "--home", str(home), "--plugin-dir", str(pdir), "index", "--source", "t", "--root", str(src), *idx_flags],
            env=no_models_env,
        )
        assert rc == 0, f"ext v1 failed: {rc} {out} {err}"
        rep3 = json.loads(out)
        assert rep3["plugins_run"] == {"ext_tagger": 4}, rep3  # 3 docs + 1 email; photo + archive skipped!

        rc, out, err = _run(
            [sift_bin, "--home", str(home), "search", "--plugin", "ext_tagger", "--fields", "id,plugin,plugin_version,path", "--limit", "20"],
            env=no_models_env,
        )
        assert rc == 0, err
        sr3 = json.loads(out)
        assert sr3["total"] == 4 and all(r[1] == "ext_tagger" and r[2] == "ext_tagger/1.0.0" for r in sr3["results"])

        # Bump external plugin to 2.0.0 -> only ext_tagger stale -> only ext_tagger runs
        ext_py.write_text(ext_py.read_text(encoding="utf-8").replace("VER = '1.0.0'", "VER = '2.0.0'"), encoding="utf-8")
        rc, out, err = _run(
            [sift_bin, "--home", str(home), "--plugin-dir", str(pdir), "plugins", "--stale"],
            env=no_models_env,
        )
        assert rc == 0, err
        st2 = json.loads(out)
        assert [p["id"] for p in st2["plugins"]] == ["ext_tagger"] and st2["plugins"][0]["stale_assets"] == 4
        rc, out_sh, err_sh = _run(
            [sift_bin, "--home", str(home), "--plugin-dir", str(pdir), "plugins", "--stale", "--human"],
            env=no_models_env,
        )
        assert rc == 0 and "[stored: ext_tagger/1.0.0 (4)]" in out_sh and "--source 't'" in out_sh and "--plugin-dir" in out_sh, f"bad stale human: {out_sh} {err_sh}"

        rc, out, err = _run(
            [sift_bin, "--home", str(home), "--plugin-dir", str(pdir), "index", "--source", "t", "--root", str(src), *idx_flags],
            env=no_models_env,
        )
        assert rc == 0, f"ext v2 failed: {rc} {out} {err}"
        rep4 = json.loads(out)
        assert rep4["plugin_upgrades"] == 4 and rep4["plugins_run"] == {"ext_tagger": 4} and rep4["counts"]["unchanged"] == 2

        rc, out, err = _run(
            [sift_bin, "--home", str(home), "search", "--text", "exttok_2.0.0", "--plugin", "ext_tagger", "--fields", "id,plugin_version"],
            env=no_models_env,
        )
        assert rc == 0 and json.loads(out)["total"] == 4

        # 6. Human search UX checks: non-adjacent AND finds PDF page 2; exact phrase ranks above scattered; quoted enforces adjacency
        rc, out, err = _run(
            [sift_bin, "--home", str(home), "search", "--text", "meridian december 19", "--fields", "id,media,page,path"],
            env=no_models_env,
        )
        sr_h = json.loads(out)
        assert sr_h["total"] == 1 and sr_h["results"][0][2] == 2 and sr_h["results"][0][3] == "handbook.pdf", sr_h

        rc, out, err = _run(
            [sift_bin, "--home", str(home), "search", "--text", "alpha beta", "--fields", "id,page,path"],
            env=no_models_env,
        )
        sr_rank = json.loads(out)
        assert sr_rank["total"] == 3, sr_rank
        # Both exact-phrase hits (handbook.pdf page 1 and exact_note.txt) rank above scattered handbook.pdf page 3.
        assert (sr_rank["results"][2][1], sr_rank["results"][2][2]) == (3, "handbook.pdf"), sr_rank
        assert {sr_rank["results"][0][2], sr_rank["results"][1][2]} == {"handbook.pdf", "exact_note.txt"}, sr_rank

        rc, out, err = _run(
            [sift_bin, "--home", str(home), "search", "--text", '"alpha beta"', "--fields", "id,path"],
            env=no_models_env,
        )
        sr_q = json.loads(out)
        assert sr_q["total"] == 2 and {r[1] for r in sr_q["results"]} == {"exact_note.txt", "handbook.pdf"}, sr_q

        # Verify asset() exposes plugin_records
        rc, out, err = _run([sift_bin, "--home", str(home), "asset", photo_sha[:12]], env=no_models_env)
        assert rc == 0, err
        asset_j = json.loads(out)
        assert len(asset_j["plugin_records"]) >= 1
        assert asset_j["attributes"]["details"]["ocr"]["plugin_version"] == "ocr/1.5.0"
        # Phase 4: --group-by-file collapses multi-page PDF hits (CLI + --fields + batch) & --human on inspect/asset
        rc, g_out, g_err = _run(
            [sift_bin, "--home", str(home), "search", "--text", "alpha beta", "--group-by-file", "--fields", "id,path,matched_segments,other_matches"],
            env=no_models_env,
        )
        assert rc == 0, g_err
        g_j = json.loads(g_out)
        assert g_j["total"] == 2, g_j
        hb_row = [r for r in g_j["results"] if r[1] == "handbook.pdf"]
        assert len(hb_row) == 1 and hb_row[0][2] == 2 and "#page=" in str(hb_row[0][3]), hb_row
        rc, gh_out, _ = _run(
            [sift_bin, "--home", str(home), "search", "--text", "alpha beta", "--group-by-file", "--human"],
            env=no_models_env,
        )
        assert rc == 0 and "also matched:" in gh_out, gh_out
        rc, ah_out, _ = _run([sift_bin, "--home", str(home), "asset", photo_sha[:12], "--human"], env=no_models_env)
        assert rc == 0 and "Plugins on this asset:" in ah_out and "ocr/1.5.0" in ah_out, ah_out
        top_hit_id = g_j["results"][0][0]
        rc, ih_out, _ = _run([sift_bin, "--home", str(home), "inspect", top_hit_id, "--human"], env=no_models_env)
        assert rc == 0 and "Indexed records" in ih_out, ih_out
        # Batch group_by_file support
        batch_in = json.dumps({"id": "g1", "op": "search", "text": "alpha beta", "group_by_file": True, "fields": "id,path,matched_segments"}) + "\n"
        p_b = subprocess.run([sift_bin, "--home", str(home), "batch", "--input", "-"], input=batch_in, capture_output=True, text=True, env=no_models_env, timeout=30)
        assert p_b.returncode == 0, p_b.stderr
        b_res = json.loads(p_b.stdout.splitlines()[0])
        assert b_res["ok"] is True and b_res["result"]["total"] == 2, b_res
        # Phase 4: spelled-number, ordinal, and month-abbrev natural queries (+ literal quote check)
        rc, m_out, _ = _run([sift_bin, "--home", str(home), "search", "--text", "meridian dec 19", "--fields", "id,page,path"], env=no_models_env)
        assert rc == 0 and json.loads(m_out)["total"] == 1 and json.loads(m_out)["results"][0][1] == 2, m_out
        rc, n_out, _ = _run([sift_bin, "--home", str(home), "search", "--text", "meridian december nineteen", "--fields", "id,page,path"], env=no_models_env)
        assert rc == 0 and json.loads(n_out)["total"] == 1 and json.loads(n_out)["results"][0][1] == 2, n_out
        rc, q_lit, _ = _run([sift_bin, "--home", str(home), "search", "--text", '"dec nineteen"', "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and json.loads(q_lit)["total"] == 0, q_lit

        # 7. Security refusals: world-writable, symlink, overlapping source root
        bad_dir = root / "bad_plugins"
        bad_dir.mkdir(mode=0o700)
        bw = bad_dir / "w.py"
        bw.write_text("#!/usr/bin/env python3\nprint('{}')\n", encoding="utf-8")
        os.chmod(bw, 0o777)
        rc, _, _ = _run([sift_bin, "--plugin-dir", str(bad_dir), "plugins"], env=no_models_env)
        assert rc != 0
        bw.unlink()

        sym = bad_dir / "sym.py"
        sym.symlink_to(ext_py)
        rc, _, _ = _run([sift_bin, "--plugin-dir", str(bad_dir), "plugins"], env=no_models_env)
        assert rc != 0

        ov = src / "ov_plugins"
        ov.mkdir(mode=0o700)
        rc, _, _ = _run(
            [sift_bin, "--home", str(home), "--plugin-dir", str(ov), "index", "--source", "t", "--root", str(src)],
            env=no_models_env,
        )
        assert rc != 0
        ov.rmdir()

        # 8. Real SQLite schema v3 -> v4 migration via CLI (also test read-only `plugins --stale` on v3 DB first!)
        v3_home = root / "v3_home"
        v3_home.mkdir(mode=0o700)
        v3_db = v3_home / "catalog.sqlite3"
        v3c = sqlite3.connect(v3_db)
        src_st = src.resolve().stat()
        v3_dev = f"{src_st.st_dev}:{src_st.st_ino}"
        v3_root = str(src.resolve())
        v3c.executescript(
            "CREATE TABLE sources(alias TEXT PRIMARY KEY,root TEXT UNIQUE NOT NULL,device TEXT NOT NULL,running INTEGER NOT NULL,last_complete TEXT,report TEXT);"
            "CREATE TABLE assets(hash TEXT PRIMARY KEY,media TEXT,policy TEXT,captured TEXT,lat REAL,lon REAL);"
            "CREATE TABLE files(alias TEXT REFERENCES sources,path TEXT,stamp TEXT,hash TEXT,error TEXT,generation INTEGER,present INTEGER,PRIMARY KEY(alias,path));"
            "CREATE TABLE observations(hash TEXT NOT NULL,alias TEXT NOT NULL REFERENCES sources,path TEXT NOT NULL,status TEXT NOT NULL,first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,last_generation INTEGER NOT NULL,PRIMARY KEY(hash,alias,path));"
            "CREATE TABLE asset_attributes(hash TEXT NOT NULL REFERENCES assets,attribute TEXT NOT NULL,status TEXT NOT NULL,extractor TEXT NOT NULL,updated_at TEXT NOT NULL,detail TEXT,PRIMARY KEY(hash,attribute));"
            "CREATE TABLE segments(id INTEGER PRIMARY KEY,hash TEXT REFERENCES assets,hit TEXT UNIQUE,locator TEXT,kinds TEXT,method TEXT,evidence TEXT,vector BLOB);"
            "CREATE VIRTUAL TABLE words USING fts5(body);"
            "CREATE TABLE revision(n INTEGER); INSERT INTO revision VALUES (1);"
            "CREATE TABLE runtime_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL,at TEXT NOT NULL,level TEXT NOT NULL,stage TEXT NOT NULL,source TEXT,path TEXT,asset_id TEXT,message TEXT NOT NULL,detail TEXT);"
            "INSERT INTO sources VALUES('t','" + v3_root + "','" + v3_dev + "',0,NULL,'{}');"
            "INSERT INTO assets VALUES('" + photo_sha + "','photo','extract-3:true:false:5000',NULL,NULL,NULL);"
            "INSERT INTO asset_attributes VALUES('" + photo_sha + "','ocr','populated','tesseract-eng-1','2026-01-01T00:00:00Z',NULL);"
            "INSERT INTO segments(hash,hit,locator,kinds,method,evidence,vector) VALUES('" + photo_sha + "','h1','{\"type\":\"image\"}','[\"receipt\"]','ocr','[]',NULL);"
            "INSERT INTO words(rowid,body) VALUES(1,'legacy v3 text');"
            "PRAGMA user_version=3;"
        )
        v3c.commit()
        v3c.close()

        # Verify read-only `sift plugins --stale` works cleanly on an unmigrated v3 DB (#3).
        rc, out, err = _run([sift_bin, "--home", str(v3_home), "plugins", "--stale"], env=no_models_env)
        assert rc == 0, f"v3 read-only plugins --stale failed: {rc} {out} {err}"
        v3_st = json.loads(out)
        assert [p["id"] for p in v3_st["plugins"]] == ["ocr"] and v3_st["plugins"][0]["stale_assets"] == 1, v3_st

        # Multi-quoted FTS query (#11).
        rc, out, err = _run(
            [sift_bin, "--home", str(home), "search", "--text", '"alpha" "beta"', "--fields", "id,path"],
            env=no_models_env,
        )
        assert rc == 0 and json.loads(out)["total"] == 3, f"multi-quoted failed: {rc} {out} {err}"

        # External-only failing plugin on a brand-new asset must NOT FK-crash (#1),
        # zero-record plugin stores '' in text_body (#7), duplicate locators rejected (#8).
        edge_src = root / "edge_src"
        edge_home = root / "edge_home"
        edge_pdir = root / "edge_plugins"
        for d in (edge_src, edge_home, edge_pdir):
            d.mkdir(mode=0o700)
        (edge_src / "one.txt").write_text("edge test file\n", encoding="utf-8")

        fail_py = edge_pdir / "fail_ext.py"
        fail_py.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'fail_ext','version':'1.0.0','media':['document'],'enabled_by_default':False}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\nprint(json.dumps({'error':'boom'}))\n",
            encoding="utf-8",
        )
        os.chmod(fail_py, 0o700)
        rc, out, err = _run(
            [sift_bin, "--home", str(edge_home), "--plugin-dir", str(edge_pdir), "index", "--source", "e", "--root", str(edge_src), "--plugins", "fail_ext"],
            env=no_models_env,
        )
        assert rc == 4 and "FOREIGN KEY" not in err and "FOREIGN KEY" not in out, f"ext-only fail FK bug: {rc} {out} {err}"

        empty_py = edge_pdir / "empty_ext.py"
        empty_py.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'empty_ext','version':'1.0.0','media':['document'],'enabled_by_default':False}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\nprint(json.dumps({'ok':{'plugin_id':'empty_ext','plugin_version':'1.0.0','records':[]}}))\n",
            encoding="utf-8",
        )
        os.chmod(empty_py, 0o700)
        rc, out, err = _run(
            [sift_bin, "--home", str(edge_home), "--plugin-dir", str(edge_pdir), "index", "--source", "e", "--root", str(edge_src), "--plugins", "empty_ext", "--verify"],
            env=no_models_env,
        )
        assert rc == 0, f"empty_ext failed: {rc} {out} {err}"
        ec = sqlite3.connect(edge_home / "catalog.sqlite3")
        tb = ec.execute("SELECT text_body FROM plugin_records WHERE plugin_id='empty_ext'").fetchone()[0]
        assert tb == "", f"expected empty string text_body, got {tb!r}"
        ec.close()

        dup_py = edge_pdir / "dup_ext.py"
        dup_py.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'dup_ext','version':'1.0.0','media':['document'],'enabled_by_default':False}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\nprint(json.dumps({'ok':{'plugin_id':'dup_ext','plugin_version':'1.0.0','records':[{'text':'a'},{'text':'b'}]}}))\n",
            encoding="utf-8",
        )
        os.chmod(dup_py, 0o700)
        rc, out, err = _run(
            [sift_bin, "--home", str(edge_home), "--plugin-dir", str(edge_pdir), "index", "--source", "e", "--root", str(edge_src), "--plugins", "dup_ext", "--verify"],
            env=no_models_env,
        )
        assert rc == 4 and "duplicate locator" in out, f"dup locator not rejected cleanly: {rc} {out} {err}"

        rc, out, err = _run(
            [sift_bin, "--home", str(v3_home), "index", "--source", "t", "--root", str(src), "--attributes", "none"],
            env=no_models_env,
        )
        assert rc == 0, f"v3->v4 migration failed: {rc} {out} {err}"
        v3c = sqlite3.connect(v3_db)
        assert v3c.execute("PRAGMA user_version").fetchone()[0] == 4
        assert v3c.execute("SELECT plugin_version FROM asset_attributes WHERE hash=? AND attribute='ocr'", (photo_sha,)).fetchone()[0] == "ocr/1.0.0"
        assert v3c.execute("SELECT count(*) FROM plugin_records WHERE hash=? AND plugin_id='ocr' AND plugin_version='ocr/1.0.0'", (photo_sha,)).fetchone()[0] == 1
        v3c.close()

        # 9. Phase 3 human search UX, receipt TOTAL DUE ranking above CSV, and optional audio_transcript default-off.
        p3_src = root / "p3_src"
        p3_home = root / "p3_home"
        p3_pdir = root / "p3_plugins"
        for d in (p3_src, p3_home, p3_pdir):
            d.mkdir(mode=0o700)

        rec_im = Image.new("RGB", (680, 480), (255, 255, 255))
        rec_dr = ImageDraw.Draw(rec_im)
        ry = 32
        for ln in [
            "ACME HARDWARE SUPPLY",
            "Subtotal 240.50",
            "Sales Tax 44.00",
            "TOTAL DUE USD 284.50",
            "Thank you for shopping",
        ]:
            rec_dr.text((36, ry), ln, fill=(15, 15, 15), font=_font(26))
            ry += 52
        rec_im.save(p3_src / "receipt_hardware.png")
        (p3_src / "budget_q4.csv").write_text(
            "dept,vendor,amount\nshop,Acme Hardware,284.50\n",
            encoding="utf-8",
        )

        # Fake optional audio_transcript provider must stay DISABLED by default even when present in --plugin-dir.
        at_py = p3_pdir / "audio_tx.py"
        at_py.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'audio_transcript','version':'0.1.0-probation','media':['video','document'],'enabled_by_default':False}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\n"
            "print(json.dumps({'ok':{'plugin_id':'audio_transcript','plugin_version':'0.1.0-probation','records':["
            "{'locator':{'type':'transcript','at_ms':6500,'end_ms':11000},'text':'spoken circuit 14 panel','kinds':['transcript'],'metadata':{'engine':'stub'}}"
            "]}}))\n",
            encoding="utf-8",
        )
        os.chmod(at_py, 0o700)

        rc, out, err = _run(
            [sift_bin, "--home", str(p3_home), "--plugin-dir", str(p3_pdir), "index", "--source", "p3", "--root", str(p3_src), "--ocr"],
            env=no_models_env,
        )
        assert rc == 0, f"p3 default index failed: {rc} {out} {err}"
        assert "audio_transcript" not in json.loads(out)["plugins_run"], out

        # Receipt photo with verified total_candidate USD 284.50 must outrank plain CSV row!
        rc, out, err = _run(
            [sift_bin, "--home", str(p3_home), "search", "--text", "acme hardware 284.50", "--fields", "id,media,jump,score,score_type,total_candidate,match_reason,matched_excerpt"],
            env=no_models_env,
        )
        assert rc == 0, err
        sr_p3 = json.loads(out)
        assert sr_p3["total"] == 2 and sr_p3["results"][0][2] == "receipt_hardware.png", sr_p3
        assert sr_p3["results"][0][4] == "text_rank" and sr_p3["results"][0][3] is not None, sr_p3
        assert sr_p3["results"][0][5] == {"decimal": "284.50", "currency": "USD"}, sr_p3
        assert "total USD 284.50" in sr_p3["results"][0][6], sr_p3
        assert "[" in sr_p3["results"][0][7], sr_p3

        # --human formatting on search and plugins
        rc, hout, herr = _run([sift_bin, "--home", str(p3_home), "search", "--text", "acme hardware 284.50", "--human"], env=no_models_env)
        assert rc == 0 and "#1  receipt_hardware.png" in hout and "why:" in hout and "total: USD 284.50" in hout, f"bad human search: {hout} {herr}"
        rc, pout, perr = _run([sift_bin, "--home", str(p3_home), "--plugin-dir", str(p3_pdir), "plugins", "--human"], env=no_models_env)
        assert rc == 0 and "optional_probationary/opt-in" in pout, f"bad human plugins: {pout} {perr}"

        # Explicit opt-in runs audio_transcript and formats #t=6.5s jump target.
        rc, out, err = _run(
            [sift_bin, "--home", str(p3_home), "--plugin-dir", str(p3_pdir), "index", "--source", "p3", "--root", str(p3_src), "--plugins", "metadata,native_text,ocr,audio_transcript"],
            env=no_models_env,
        )
        assert rc == 0 and json.loads(out)["plugins_run"] == {"audio_transcript": 1}, f"opt-in tx failed: {rc} {out} {err}"
        rc, tx_h, _ = _run([sift_bin, "--home", str(p3_home), "search", "--text", "circuit 14", "--human"], env=no_models_env)
        assert rc == 0 and "budget_q4.csv#t=6.5s" in tx_h and "audio_transcript/0.1.0-probation" in tx_h, tx_h
        # Phase 4: spelled-number query matches spoken transcript digits!
        rc, tx_sp, _ = _run([sift_bin, "--home", str(p3_home), "search", "--text", "circuit fourteen", "--human"], env=no_models_env)
        assert rc == 0 and "budget_q4.csv#t=6.5s" in tx_sp and "audio_transcript/0.1.0-probation" in tx_sp, tx_sp

        # Phase 4 regression: scanned PDF indexed WITHOUT --ocr first, then re-indexed WITH --ocr must retain new OCR text;
        # comma-formatted currency ($1,840.00 <-> 1840.00) must match both ways without expanding bare 4-digit years (2025).
        p4_src = root / "p4_src"
        p4_home = root / "p4_home"
        p4_src.mkdir(mode=0o700)
        p4_home.mkdir(mode=0o700)
        scan_im = Image.new("RGB", (1275, 1650), (252, 250, 245))
        sdr = ImageDraw.Draw(scan_im)
        for idx, ln in enumerate(["FICTIONAL ELECTRIC", "INVOICE #4092", "Date: 2025", "TOTAL DUE: $1,840.00"]):
            sdr.text((90, 120 + idx * 60), ln, fill=(20, 20, 20), font=_font(32))
        scan_pdf = p4_src / "scanned_inv.pdf"
        scan_im.save(scan_pdf, "PDF", resolution=150.0)
        (p4_src / "ledger.csv").write_text("vendor,amount,year\nFictional Electric,1840.00,2025\n", encoding="utf-8")

        rc, out, err = _run([sift_bin, "--home", str(p4_home), "index", "--source", "p4", "--root", str(p4_src)], env=no_models_env)
        assert rc == 0, f"p4 no-ocr index failed: {rc} {out} {err}"
        rc, out, err = _run([sift_bin, "--home", str(p4_home), "index", "--source", "p4", "--root", str(p4_src), "--ocr"], env=no_models_env)
        assert rc == 0, f"p4 ocr upgrade failed: {rc} {out} {err}"
        rc, m1, _ = _run([sift_bin, "--home", str(p4_home), "search", "--text", "1840.00", "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and {r[1] for r in json.loads(m1)["results"]} == {"scanned_inv.pdf", "ledger.csv"}, m1
        rc, m2, _ = _run([sift_bin, "--home", str(p4_home), "search", "--text", "$1,840.00", "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and {r[1] for r in json.loads(m2)["results"]} == {"scanned_inv.pdf", "ledger.csv"}, m2
        rc, m3, _ = _run([sift_bin, "--home", str(p4_home), "search", "--text", "2025", "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and {r[1] for r in json.loads(m3)["results"]} == {"scanned_inv.pdf", "ledger.csv"}, m3

        # Q-T4 (docs/INTENT.md): multi-drive same-SHA copies, rename, unplugged drive [offline], lost file hint & --include-historical
        q4_lap = root / "q4_laptop"
        q4_usb = root / "q4_usb"
        q4_home = root / "q4_home"
        q4_lap.mkdir(mode=0o700)
        q4_usb.mkdir(mode=0o700)
        q4_home.mkdir(mode=0o700)
        (q4_lap / "house_warranty.txt").write_text("roof warranty certificate 420 industrial\n", encoding="utf-8")
        (q4_usb / "scan_0042.txt").write_bytes((q4_lap / "house_warranty.txt").read_bytes())
        (q4_lap / "lost_tax_note.txt").write_text("charitable receipt 7741 harbor food bank\n", encoding="utf-8")

        rc, out, err = _run([sift_bin, "--home", str(q4_home), "index", "--source", "laptop", "--root", str(q4_lap)], env=no_models_env)
        assert rc == 0, f"q4 lap index failed: {rc} {out} {err}"
        rc, out, err = _run([sift_bin, "--home", str(q4_home), "index", "--source", "usb", "--root", str(q4_usb)], env=no_models_env)
        assert rc == 0, f"q4 usb index failed: {rc} {out} {err}"

        # Rename on laptop, delete lost_tax_note.txt, unplug usb
        (q4_lap / "house_warranty.txt").rename(q4_lap / "roof_warranty_2025.txt")
        (q4_lap / "lost_tax_note.txt").unlink()
        rc, out, err = _run([sift_bin, "--home", str(q4_home), "index", "--source", "laptop", "--root", str(q4_lap)], env=no_models_env)
        assert rc == 0, f"q4 lap reindex failed: {rc} {out} {err}"
        q4_usb.rename(root / "q4_usb_unplugged")

        rc, w_h, _ = _run([sift_bin, "--home", str(q4_home), "search", "--text", "warranty", "--human"], env=no_models_env)
        assert rc == 0 and "[laptop] roof_warranty_2025.txt" in w_h and "[usb (offline)] scan_0042.txt" in w_h and "formerly:" in w_h and "house_warranty.txt" in w_h, w_h
        rc, w_j, _ = _run([sift_bin, "--home", str(q4_home), "search", "--text", "warranty", "--fields", "id,asset_state,locations_count"], env=no_models_env)
        assert rc == 0 and json.loads(w_j)["results"][0][1:] == ["available", 2], w_j

        # Lost file warns on default search, shows [lost · last seen ...] with --include-historical
        rc, l_h, _ = _run([sift_bin, "--home", str(q4_home), "search", "--text", "charitable receipt", "--human"], env=no_models_env)
        assert rc == 0 and "1 lost/historical match(es) exist in the index" in l_h and "--include-historical" in l_h, l_h
        rc, l_j, _ = _run([sift_bin, "--home", str(q4_home), "search", "--text", "charitable receipt"], env=no_models_env)
        assert rc == 0 and json.loads(l_j)["historical_only_matches"] == 1, l_j
        rc, lh_h, _ = _run([sift_bin, "--home", str(q4_home), "search", "--text", "charitable receipt", "--include-historical", "--human"], env=no_models_env)
        assert rc == 0 and "[lost · last seen " in lh_h and "[laptop (lost, last seen " in lh_h, lh_h
        l_hid = json.loads(_run([sift_bin, "--home", str(q4_home), "search", "--text", "charitable receipt", "--include-historical"], env=no_models_env)[1])["hits"][0]["hit_id"]
        rc, li_h, _ = _run([sift_bin, "--home", str(q4_home), "inspect", l_hid, "--human"], env=no_models_env)
        assert rc == 0 and "Historical locations (lost or moved):" in li_h and "[laptop | lost]" in li_h, li_h
        w_sha = json.loads(_run([sift_bin, "--home", str(q4_home), "search", "--text", "warranty"], env=no_models_env)[1])["hits"][0]["asset_id"]
        rc, wa_h, _ = _run([sift_bin, "--home", str(q4_home), "asset", w_sha[:12], "--human"], env=no_models_env)
        assert rc == 0 and "[laptop | available]" in wa_h and "[usb | offline]" in wa_h and "[laptop | lost]" in wa_h, wa_h

        # Remove laptop warranty too (keep unrelated file so source is non-empty) -> [offline]
        (q4_lap / "other.txt").write_text("unrelated note\n", encoding="utf-8")
        (q4_lap / "roof_warranty_2025.txt").unlink()
        rc, out, err = _run([sift_bin, "--home", str(q4_home), "index", "--source", "laptop", "--root", str(q4_lap)], env=no_models_env)
        assert rc == 0, f"q4 lap remove failed: {rc} {out} {err}"
        rc, off_h, _ = _run([sift_bin, "--home", str(q4_home), "search", "--text", "warranty", "--human"], env=no_models_env)
        assert rc == 0 and "[offline]" in off_h and "[usb (offline)] scan_0042.txt" in off_h, off_h

        # Q-T5: human index/why views, [hit: sha:] jump tags, 8-char hit_id prefix resolution,
        # natural month+day date matching ("october 8"/"oct 8" -> "10/08/2025"), literal quotes,
        # standalone "may" non-expansion, and stale default+opt-in external plugin IDs in --plugins hint.
        q5_src = root / "q5_src"
        q5_home = root / "q5_home"
        q5_pdir = root / "q5_plugins"
        for d in (q5_src, q5_home, q5_pdir):
            d.mkdir(mode=0o700)
        (q5_src / "auto_receipt.txt").write_text("Bayside Auto receipt Date: 10/08/2025 total 142.80\n", encoding="utf-8")
        (q5_src / "flight_note.txt").write_text("Delta flight Depart: Oct 8, 2025 total 389.40\n", encoding="utf-8")
        (q5_src / "may_note.txt").write_text("You may reschedule at any time\n", encoding="utf-8")
        (q5_src / "numeric_may.txt").write_text("Invoice date 05/03/2025 balance 50.00\n", encoding="utf-8")

        for pid, default_on in (("def_tag", True), ("opt_tag", False)):
            ep = q5_pdir / f"{pid}.py"
            ep.write_text(
                "#!/usr/bin/env python3\nimport json, sys\n"
                "VER = '1.0.0'\n"
                "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
                f"    print(json.dumps({{'id':'{pid}','version':VER,'media':['document'],'enabled_by_default':{default_on}}}))\n"
                "    raise SystemExit(0)\n"
                "sys.stdin.readline()\n"
                f"print(json.dumps({{'ok':{{'plugin_id':'{pid}','plugin_version':VER,'records':[{{'locator':{{'type':'tag','key':'k'}},'text':'{pid}_'+VER,'kinds':['unknown']}}]}}}}))\n",
                encoding="utf-8",
            )
            os.chmod(ep, 0o700)

        rc, q5_dry_h, _ = _run(
            [sift_bin, "--home", str(q5_home), "--plugin-dir", str(q5_pdir), "index", "--source", "q5", "--root", str(q5_src), "--dry-run", "--human"],
            env=no_models_env,
        )
        assert rc == 0 and q5_dry_h.startswith("Dry run: 4 selected") and "0 would index" not in q5_dry_h, q5_dry_h
        rc, q5_idx_h, q5_idx_e = _run(
            [sift_bin, "--home", str(q5_home), "--plugin-dir", str(q5_pdir), "index", "--source", "q5", "--root", str(q5_src), "--plugins", "metadata,native_text,def_tag,opt_tag", "--human"],
            env=no_models_env,
        )
        assert rc == 0 and q5_idx_h.startswith("Indexed:") and "plugins run:" in q5_idx_h, f"bad index --human: {q5_idx_h} {q5_idx_e}"
        rc, q5_idx_ov, _ = _run(
            [sift_bin, "--home", str(q5_home), "--json", "--plugin-dir", str(q5_pdir), "index", "--source", "q5", "--root", str(q5_src), "--plugins", "metadata,native_text,def_tag,opt_tag", "--human"],
            env=no_models_env,
        )
        assert rc == 0 and json.loads(q5_idx_ov)["counts"]["unchanged"] == 4, q5_idx_ov

        # Natural month+day matches numeric 10/08/2025 & 05/03/2025; quoted '"oct 8"' stays literal; standalone "may" does not expand to 05/.
        for qtxt in ("october 8", "oct 8", "october 08"):
            rc, q5_dh, _ = _run([sift_bin, "--home", str(q5_home), "search", "--text", qtxt, "--human"], env=no_models_env)
            assert rc == 0 and "auto_receipt.txt" in q5_dh and "flight_note.txt" in q5_dh and "[hit:" in q5_dh and "sha:" in q5_dh, q5_dh
        rc, q5_ql, _ = _run([sift_bin, "--home", str(q5_home), "search", "--text", '"oct 8"', "--human"], env=no_models_env)
        assert rc == 0 and "flight_note.txt" in q5_ql and "auto_receipt.txt" not in q5_ql, q5_ql
        rc, q5_may, _ = _run([sift_bin, "--home", str(q5_home), "search", "--text", "may", "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and {r[1] for r in json.loads(q5_may)["results"]} == {"may_note.txt"}, q5_may
        rc, q5_may3, _ = _run([sift_bin, "--home", str(q5_home), "search", "--text", "may 3", "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and {r[1] for r in json.loads(q5_may3)["results"]} == {"numeric_may.txt"}, q5_may3

        # 8-char hit_id prefix works directly on why --human, inspect --human, nearby, and similar (--json overrides --human)
        hit_match = [ln for ln in q5_dh.splitlines() if "[hit:" in ln][0]
        hit8 = hit_match.split("[hit:", 1)[1].split()[0]
        assert len(hit8) == 8, hit_match
        rc, q5_why_h, _ = _run([sift_bin, "--home", str(q5_home), "why", hit8, "--human"], env=no_models_env)
        assert rc == 0 and q5_why_h.startswith("Why:") and "why:" in q5_why_h and "Evidence:" in q5_why_h, q5_why_h
        rc, q5_why_ov, _ = _run([sift_bin, "--home", str(q5_home), "--json", "why", hit8, "--human"], env=no_models_env)
        assert rc == 0 and json.loads(q5_why_ov)["hit"]["hit_id"].startswith(hit8), q5_why_ov
        rc, q5_ins_h, _ = _run([sift_bin, "--home", str(q5_home), "inspect", hit8, "--human"], env=no_models_env)
        assert rc == 0 and q5_ins_h.startswith("Hit:") and "Indexed records" in q5_ins_h, q5_ins_h
        for sub_cmd, sub_args in (("nearby", ["--seconds", "60"]), ("similar", ["--limit", "5"])):
            rc, sub_out, sub_err = _run([sift_bin, "--home", str(q5_home), sub_cmd, hit8, *sub_args], env=no_models_env)
            assert "NOT_FOUND" not in sub_err and "NOT_FOUND" not in sub_out, f"prefix rejected on {sub_cmd}: {rc} {sub_out} {sub_err}"

        # Delete one file so historical/lost stale count is disclosed, then bump both def_tag and opt_tag
        (q5_src / "may_note.txt").unlink()
        rc, _, _ = _run(
            [sift_bin, "--home", str(q5_home), "--plugin-dir", str(q5_pdir), "index", "--source", "q5", "--root", str(q5_src), "--plugins", "metadata,native_text,def_tag,opt_tag"],
            env=no_models_env,
        )
        assert rc == 0
        for pid in ("def_tag", "opt_tag"):
            ep = q5_pdir / f"{pid}.py"
            ep.write_text(ep.read_text(encoding="utf-8").replace("VER = '1.0.0'", "VER = '2.0.0'"), encoding="utf-8")
        rc, q5_st_h, _ = _run(
            [sift_bin, "--home", str(q5_home), "--plugin-dir", str(q5_pdir), "plugins", "--stale", "--human"],
            env=no_models_env,
        )
        assert rc == 0 and "--plugins" in q5_st_h and "def_tag" in q5_st_h.split("--plugins", 1)[1] and "opt_tag" in q5_st_h.split("--plugins", 1)[1], q5_st_h
        assert "[incl. 1 historical/lost]" in q5_st_h and "6 active stale plugin record(s)" in q5_st_h and "2 stale record(s) belong to historical/lost assets" in q5_st_h, q5_st_h
        rc, q5_st_j, _ = _run(
            [sift_bin, "--home", str(q5_home), "--plugin-dir", str(q5_pdir), "plugins", "--stale"],
            env=no_models_env,
        )
        st_rows = {p["id"]: p for p in json.loads(q5_st_j)["plugins"]}
        assert st_rows["def_tag"]["active_stale_assets"] == 3 and st_rows["def_tag"]["historical_stale_assets"] == 1, st_rows

        # Q-T6: multi-message .mbox (no UNIQUE constraint crash, #msg=N jump, email: header in --human)
        # and multi-sheet .xlsx (per-sheet #sheet=NAME jump + --group-by-file collapse)
        q6_src = root / "q6_src"
        q6_home = root / "q6_home"
        q6_src.mkdir(mode=0o700)
        q6_home.mkdir(mode=0o700)
        (q6_src / "thread.mbox").write_text(
            "From a@roof.example Mon Oct 06 09:00:00 2025\n"
            "From: Alice <a@roof.example>\nSubject: Roof Start\nDate: Mon, 06 Oct 2025 09:00:00 +0000\n\n"
            "Shared roofkw inspection one.\n\n"
            "From b@roof.example Tue Oct 07 09:00:00 2025\n"
            "From: Bob <b@roof.example>\nSubject: Gutter Revision\nDate: Tue, 07 Oct 2025 09:00:00 +0000\n\n"
            "Shared roofkw adds copper flashing $1,920.00.\n",
            encoding="utf-8",
        )
        import zipfile as _zf6
        with _zf6.ZipFile(q6_src / "plan.xlsx", "w") as zf:
            zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Overview" sheetId="1"/><sheet name="Electrical" sheetId="2"/></sheets></workbook>')
            zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="inlineStr"><is><t>planitem general</t></is></c></row></sheetData></worksheet>')
            zf.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="inlineStr"><is><t>planitem EV charger 1650.00</t></is></c></row></sheetData></worksheet>')
        rc, q6_i, q6_ie = _run([sift_bin, "--home", str(q6_home), "index", "--source", "q6", "--root", str(q6_src), "--human"], env=no_models_env)
        assert rc == 0 and "2 processed" in q6_i, f"q6 index failed: {rc} {q6_i} {q6_ie}"
        rc, q6_mb, _ = _run([sift_bin, "--home", str(q6_home), "search", "--text", "copper flashing", "--human"], env=no_models_env)
        assert rc == 0 and "thread.mbox#msg=2" in q6_mb and "email: Bob <b@roof.example> · Gutter Revision" in q6_mb, q6_mb
        mb_hit8 = q6_mb.split("[hit:", 1)[1].split()[0]
        rc, q6_mbi, _ = _run([sift_bin, "--home", str(q6_home), "inspect", mb_hit8, "--human"], env=no_models_env)
        assert rc == 0 and "msg 2" in q6_mbi and "msg 1" in q6_mbi and "tag " not in q6_mbi, q6_mbi
        rc, q6_mbg, _ = _run([sift_bin, "--home", str(q6_home), "search", "--text", "roofkw", "--group-by-file", "--human"], env=no_models_env)
        assert rc == 0 and "also matched:" in q6_mbg and "#msg=" in q6_mbg, q6_mbg
        rc, q6_xl, _ = _run([sift_bin, "--home", str(q6_home), "search", "--text", "EV charger", "--human"], env=no_models_env)
        assert rc == 0 and "plan.xlsx#sheet=Electrical" in q6_xl and "native_text/3.1.0" in q6_xl, q6_xl
        xl_hit8 = q6_xl.split("[hit:", 1)[1].split()[0]
        rc, q6_xli, _ = _run([sift_bin, "--home", str(q6_home), "inspect", xl_hit8, "--human"], env=no_models_env)
        assert rc == 0 and "sheet 2 (Electrical)" in q6_xli and "tag Electrical" not in q6_xli, q6_xli
        rc, q6_xlg, _ = _run([sift_bin, "--home", str(q6_home), "search", "--text", "planitem", "--group-by-file", "--human"], env=no_models_env)
        assert rc == 0 and "also matched:" in q6_xlg and "#sheet=" in q6_xlg, q6_xlg

        # Q-T7: catalog-aware read-only --dry-run (before plugin upgrade), status/stats/logs --human (with --json override),
        # and bare non-year whole-dollar queries ("2450"/"12500" matching "$2,450.00"/"$12,500.00", "2025" untouched).
        q7_src = root / "q7_src"
        q7_home = root / "q7_home"
        q7_pdir = root / "q7_plugins"
        for d in (q7_src, q7_home, q7_pdir):
            d.mkdir(mode=0o700)
        (q7_src / "tax.txt").write_text("Form 1099-NEC 2024 payout $2,450.00\n", encoding="utf-8")
        (q7_src / "msa.txt").write_text("Contract fee $12,500.00 effective March 2025\n", encoding="utf-8")
        (q7_src / "bad.pdf").write_bytes(b"%PDF-1.4\n{{CORRUPT")
        dm7 = q7_pdir / "doc_marker.py"
        dm7.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "VER = '1.0.0'\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'doc_marker','version':VER,'media':['document'],'enabled_by_default':True}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\n"
            "print(json.dumps({'ok':{'plugin_id':'doc_marker','plugin_version':VER,'records':[{'locator':{'type':'tag','name':'m'},'text':'dm_'+VER,'kinds':['unknown']}]}}))\n",
            encoding="utf-8",
        )
        os.chmod(dm7, 0o700)
        rc, _, _ = _run([sift_bin, "--home", str(q7_home), "--plugin-dir", str(q7_pdir), "index", "--source", "q7", "--root", str(q7_src)], env=no_models_env)
        assert rc == 4

        # Whole-dollar queries match comma-formatted amounts; quoted literal stays strict.
        for qt, exp in (("2450", "tax.txt"), ("12500", "msa.txt")):
            rc, qo, _ = _run([sift_bin, "--home", str(q7_home), "search", "--text", qt, "--fields", "id,path"], env=no_models_env)
            assert rc == 0 and [r[1] for r in json.loads(qo)["results"]] == [exp], (qt, qo)
        rc, ql, _ = _run([sift_bin, "--home", str(q7_home), "search", "--text", '"2450"', "--fields", "id,path"], env=no_models_env)
        assert rc == 0 and json.loads(ql)["total"] == 0, ql

        # status/stats/logs --human + --json override
        rc, sth, _ = _run([sift_bin, "--home", str(q7_home), "status", "--human"], env=no_models_env)
        assert rc == 0 and "bad.pdf (PdfiumError)" in sth and "logs --level error --human" in sth, sth
        rc, st_ov, _ = _run([sift_bin, "--home", str(q7_home), "--json", "status", "--human"], env=no_models_env)
        assert rc == 0 and json.loads(st_ov)["failed_files"][0]["path"] == "bad.pdf", st_ov
        rc, stah, _ = _run([sift_bin, "--home", str(q7_home), "stats", "--human"], env=no_models_env)
        assert rc == 0 and "Catalog stats:" in stah and "by plugin:" in stah, stah
        rc, lh, _ = _run([sift_bin, "--home", str(q7_home), "logs", "--level", "error", "--human"], env=no_models_env)
        assert rc == 0 and "bad.pdf" in lh and "PdfiumError" in lh, lh

        # Bump doc_marker -> --dry-run reports exact would_upgrade, unchanged, and previous_failed read-only
        dm7.write_text(dm7.read_text(encoding="utf-8").replace("VER = '1.0.0'", "VER = '2.0.0'"), encoding="utf-8")
        db_sha_before = _sha256(q7_home / "catalog.sqlite3")
        rc, drh, _ = _run([sift_bin, "--home", str(q7_home), "--plugin-dir", str(q7_pdir), "index", "--source", "q7", "--root", str(q7_src), "--dry-run", "--human"], env=no_models_env)
        assert rc == 0 and "0 new · 2 would upgrade · 0 unchanged · 1 previously failed" in drh and "doc_marker=2" in drh and "bad.pdf (PdfiumError)" in drh, drh
        rc, drj, _ = _run([sift_bin, "--home", str(q7_home), "--plugin-dir", str(q7_pdir), "index", "--source", "q7", "--root", str(q7_src), "--dry-run"], env=no_models_env)
        cp = json.loads(drj)["catalog_preview"]
        assert cp["would_upgrade"] == 2 and cp["previous_failed"] == 1 and cp["upgrade_by_plugin"] == {"doc_marker": 2}, cp
        assert _sha256(q7_home / "catalog.sqlite3") == db_sha_before, "dry-run mutated catalog!"

        # Q-T8: text score in search --human, 'indexed record' label in why/inspect --human, partial reason in status --human,
        # and opt-in plugin preservation note in plugins --human.
        rc, q8_sh, _ = _run([sift_bin, "--home", str(q7_home), "search", "--text", "2450", "--human"], env=no_models_env)
        assert rc == 0 and "[score " in q8_sh, q8_sh
        q8_hit8 = q8_sh.split("[hit:", 1)[1].split()[0]
        rc, q8_wh, _ = _run([sift_bin, "--home", str(q7_home), "why", q8_hit8, "--human"], env=no_models_env)
        assert rc == 0 and "indexed record" in q8_wh and "filter match" not in q8_wh, q8_wh
        rc, q8_ih, _ = _run([sift_bin, "--home", str(q7_home), "inspect", q8_hit8, "--human"], env=no_models_env)
        assert rc == 0 and "indexed record" in q8_ih and "filter match" not in q8_ih, q8_ih
        rc, q8_st, _ = _run([sift_bin, "--home", str(q7_home), "status", "--human"], env=no_models_env)
        assert rc == 0 and "(partial: has failures)" in q8_st, q8_st
        rc, q8_ph, _ = _run([sift_bin, "--home", str(q5_home), "--plugin-dir", str(q5_pdir), "plugins", "--human"], env=no_models_env)
        assert rc == 0 and "omitting an opt-in plugin on later index runs preserves its already-indexed records" in q8_ph, q8_ph

        # Q-T9: external plugin failure isolation (file remains searchable via native_text),
        # surfaced in status/plugins/inspect --human, cached at same version, and auto-retried on version bump.
        q9_src = root / "q9_src"
        q9_home = root / "q9_home"
        q9_pdir = root / "q9_plugins"
        for d in (q9_src, q9_home, q9_pdir):
            d.mkdir(mode=0o700)
        (q9_src / "good_doc.txt").write_text("Alpha healthy doc\n", encoding="utf-8")
        (q9_src / "weird_doc.txt").write_text("Brightline Electric Priya Nair $1,375.00\n", encoding="utf-8")
        ip = q9_pdir / "inv_cls.py"
        ip.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "VER = '1.0.0'\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'inv_cls','version':VER,'media':['document'],'enabled_by_default':True}))\n"
            "    raise SystemExit(0)\n"
            "req = json.loads(sys.stdin.readline())\n"
            "if VER == '1.0.0' and 'weird_doc' in req.get('path', ''):\n"
            "    print(json.dumps({'error':'unsupported_layout'}))\n"
            "    raise SystemExit(0)\n"
            "print(json.dumps({'ok':{'plugin_id':'inv_cls','plugin_version':VER,'records':[{'locator':{'type':'tag','name':'cls'},'text':'ic_'+VER,'kinds':['unknown']}]}}))\n",
            encoding="utf-8",
        )
        os.chmod(ip, 0o700)
        rc, q9_i, _ = _run([sift_bin, "--home", str(q9_home), "--plugin-dir", str(q9_pdir), "index", "--source", "q9", "--root", str(q9_src), "--human"], env=no_models_env)
        assert rc == 4 and "2 processed" in q9_i and "0 failed" in q9_i, q9_i
        # weird_doc.txt MUST still be searchable via native_text!
        rc, q9_s, _ = _run([sift_bin, "--home", str(q9_home), "search", "--text", "priya 1375", "--human"], env=no_models_env)
        assert rc == 0 and "weird_doc.txt" in q9_s, q9_s
        q9_h8 = q9_s.split("[hit:", 1)[1].split()[0]
        rc, q9_ins, _ = _run([sift_bin, "--home", str(q9_home), "inspect", q9_h8, "--human"], env=no_models_env)
        assert rc == 0 and "inv_cls" in q9_ins and "failed" in q9_ins and "unsupported_layout" in q9_ins, q9_ins
        rc, q9_st, _ = _run([sift_bin, "--home", str(q9_home), "--plugin-dir", str(q9_pdir), "status", "--human"], env=no_models_env)
        assert rc == 0 and "Failed plugin records (1):" in q9_st and "weird_doc.txt" in q9_st and "inv_cls" in q9_st, q9_st
        rc, q9_pl, _ = _run([sift_bin, "--home", str(q9_home), "--plugin-dir", str(q9_pdir), "plugins", "--human"], env=no_models_env)
        assert rc == 0 and "failed=1" in q9_pl, q9_pl
        # Re-running at same v1.0.0 must NOT endlessly retry inv_cls
        rc, q9_re, _ = _run([sift_bin, "--home", str(q9_home), "--plugin-dir", str(q9_pdir), "index", "--source", "q9", "--root", str(q9_src), "--human"], env=no_models_env)
        assert rc == 0 and "2 unchanged" in q9_re, q9_re
        # Bumping inv_cls to v2.0.0 auto-retries BOTH good_doc and weird_doc and clears failed_plugins!
        ip.write_text(ip.read_text(encoding="utf-8").replace("VER = '1.0.0'", "VER = '2.0.0'"), encoding="utf-8")
        rc, q9_ps, _ = _run([sift_bin, "--home", str(q9_home), "--plugin-dir", str(q9_pdir), "plugins", "--stale", "--human"], env=no_models_env)
        assert rc == 0 and "stale=2" in q9_ps and "failed=1" in q9_ps, q9_ps
        rc, q9_up, _ = _run([sift_bin, "--home", str(q9_home), "--plugin-dir", str(q9_pdir), "index", "--source", "q9", "--root", str(q9_src), "--human"], env=no_models_env)
        assert rc == 0 and "inv_cls=2" in q9_up and "native_text" not in q9_up, q9_up
        rc, q9_st2, _ = _run([sift_bin, "--home", str(q9_home), "status", "--human"], env=no_models_env)
        assert rc == 0 and "Failed plugins" not in q9_st2 and "coverage=complete" in q9_st2, q9_st2

        # Q-T10: plugin-only repeat-failure preserves files.error + failed=1 + '(partial: has failures)',
        # and everyday queries match reverse numeric dates, plurals, and apostrophe stems (quoted stays literal).
        q10_src = root / "q10_src"
        q10_home = root / "q10_home"
        q10_pdir = root / "q10_plugins"
        q10_po_src = root / "q10_po_src"
        q10_po_home = root / "q10_po_home"
        for d in (q10_src, q10_home, q10_pdir, q10_po_src, q10_po_home):
            d.mkdir(mode=0o700)
        (q10_src / "policy.txt").write_text(
            "Oakridge Homeowner Policy Renewal\nEffective Date: May 3, 2025\nDeductible: $1,000\n",
            encoding="utf-8",
        )
        (q10_src / "hardware.txt").write_text(
            "Lowe's Home Improvement\nBreaker switch 20A\n06/11/2025\n",
            encoding="utf-8",
        )
        (q10_src / "notice.txt").write_text(
            "Austin Water Utility Notice\nDue by July 15, 2025\nTax renewal included\n",
            encoding="utf-8",
        )
        rc, _, err = _run([sift_bin, "--home", str(q10_home), "index", "--source", "q10", "--root", str(q10_src)], env=no_models_env)
        assert rc == 0, err
        for qt, exp in (
            ("05/03/2025", "policy.txt"),
            ("5/3/2025", "policy.txt"),
            ("2025-05-03", "policy.txt"),
            ("07/15/2025", "notice.txt"),
            ("2025-07-15", "notice.txt"),
            ("insurance policies", []),  # 'insurance' not in policy.txt
            ("homeowners policies", "policy.txt"),
            ("deductibles", "policy.txt"),
            ("breaker switches", "hardware.txt"),
            ("tax renewals", "notice.txt"),
            ("lowes", "hardware.txt"),
            ('"05/03/2025"', []),
            ('"breaker switches"', []),
        ):
            rc, qo, _ = _run([sift_bin, "--home", str(q10_home), "search", "--text", qt, "--fields", "id,path"], env=no_models_env)
            got = [r[1] for r in json.loads(qo)["results"]]
            expected = [exp] if isinstance(exp, str) else exp
            assert rc == 0 and got == expected, (qt, got, expected)
        # Repeat plugin-only failure: v1 fail -> v2 fail MUST keep files.error & failed=1; v3 success recovers.
        (q10_po_src / "only.txt").write_text("Plugin-only failure test\n", encoding="utf-8")
        po_p = q10_pdir / "tag_only.py"
        for ver, fail in (("1.0.0", True), ("2.0.0", True), ("3.0.0", False)):
            po_p.write_text(
                "#!/usr/bin/env python3\nimport json, sys\n"
                f"VER = {ver!r}\n"
                "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
                "    print(json.dumps({'id':'tag_only','version':VER,'media':['document'],'enabled_by_default':False}))\n"
                "    raise SystemExit(0)\n"
                "sys.stdin.readline()\n"
                + ("print(json.dumps({'error':'tagger_boom_' + VER}))\n" if fail else
                   "print(json.dumps({'ok':{'plugin_id':'tag_only','plugin_version':VER,'records':[{'locator':{'type':'tag','name':'t'},'text':'tag_ok_'+VER,'kinds':['unknown']}]}}))\n"),
                encoding="utf-8",
            )
            os.chmod(po_p, 0o700)
            rc, q10_out, _ = _run([sift_bin, "--home", str(q10_po_home), "--plugin-dir", str(q10_pdir), "index", "--source", "po", "--root", str(q10_po_src), "--plugins", "tag_only", "--human"], env=no_models_env)
            con = sqlite3.connect(q10_po_home / "catalog.sqlite3")
            ferr = con.execute("SELECT error FROM files WHERE path='only.txt'").fetchone()[0]
            con.close()
            rc_st, q10_st, _ = _run([sift_bin, "--home", str(q10_po_home), "--plugin-dir", str(q10_pdir), "status", "--human"], env=no_models_env)
            if fail:
                assert rc == 4 and "1 failed" in q10_out and ferr == f"plugin_error:tagger_boom_{ver}", (ver, rc, q10_out, ferr)
                assert rc_st == 0 and "(partial: has failures)" in q10_st and "Failed files (1):" in q10_st, (ver, q10_st)
            else:
                assert rc == 0 and "1 processed" in q10_out and ferr is None, (ver, rc, q10_out, ferr)
                assert rc_st == 0 and "coverage=complete" in q10_st and "Failed" not in q10_st, (ver, q10_st)

        # plugin-only v1-succeed -> v2-fail keeps v1 searchable, files.error=None, and surfaces Failed plugin records.
        q10_ok_home = root / "q10_ok_home"
        q10_ok_home.mkdir(mode=0o700)
        for ver, fail in (("1.0.0", False), ("2.0.0", True)):
            po_p.write_text(
                "#!/usr/bin/env python3\nimport json, sys\n"
                f"VER = {ver!r}\n"
                "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
                "    print(json.dumps({'id':'tag_only','version':VER,'media':['document'],'enabled_by_default':False}))\n"
                "    raise SystemExit(0)\n"
                "sys.stdin.readline()\n"
                + ("print(json.dumps({'error':'tagger_regressed_' + VER}))\n" if fail else
                   "print(json.dumps({'ok':{'plugin_id':'tag_only','plugin_version':VER,'records':[{'locator':{'type':'tag','name':'t'},'text':'tag_v1_kept','kinds':['unknown']}]}}))\n"),
                encoding="utf-8",
            )
            os.chmod(po_p, 0o700)
            rc, _, _ = _run([sift_bin, "--home", str(q10_ok_home), "--plugin-dir", str(q10_pdir), "index", "--source", "po", "--root", str(q10_po_src), "--plugins", "tag_only"], env=no_models_env)
            con = sqlite3.connect(q10_ok_home / "catalog.sqlite3")
            ferr = con.execute("SELECT error FROM files WHERE path='only.txt'").fetchone()[0]
            con.close()
            if not fail:
                assert rc == 0 and ferr is None, (ver, rc, ferr)
            else:
                assert rc == 4 and ferr is None, (ver, rc, ferr)
                rc_st, q10_ok_st, _ = _run([sift_bin, "--home", str(q10_ok_home), "--plugin-dir", str(q10_pdir), "status", "--human"], env=no_models_env)
                assert rc_st == 0 and "Failed plugin records (1):" in q10_ok_st and "Failed files" not in q10_ok_st, q10_ok_st
                rc_s, q10_ok_s, _ = _run([sift_bin, "--home", str(q10_ok_home), "search", "--text", "tag_v1_kept", "--fields", "id,path"], env=no_models_env)
                assert rc_s == 0 and json.loads(q10_ok_s)["total"] == 1, q10_ok_s

        # sha-only asset + external plugin fail -> retry fail keeps files.error populated and failed=1.
        q10_sha_home = root / "q10_sha_home"
        q10_sha_home.mkdir(mode=0o700)
        rc, _, err = _run([sift_bin, "--home", str(q10_sha_home), "index", "--source", "po", "--root", str(q10_po_src), "--attributes", "none"], env=no_models_env)
        assert rc == 0, err
        for ver in ("1.0.0", "2.0.0"):
            po_p.write_text(
                "#!/usr/bin/env python3\nimport json, sys\n"
                f"VER = {ver!r}\n"
                "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
                "    print(json.dumps({'id':'tag_only','version':VER,'media':['document'],'enabled_by_default':False}))\n"
                "    raise SystemExit(0)\n"
                "sys.stdin.readline()\n"
                "print(json.dumps({'error':'sha_boom_' + VER}))\n",
                encoding="utf-8",
            )
            os.chmod(po_p, 0o700)
            rc, _, _ = _run([sift_bin, "--home", str(q10_sha_home), "--plugin-dir", str(q10_pdir), "index", "--source", "po", "--root", str(q10_po_src), "--plugins", "tag_only"], env=no_models_env)
            con = sqlite3.connect(q10_sha_home / "catalog.sqlite3")
            ferr = con.execute("SELECT error FROM files WHERE path='only.txt'").fetchone()[0]
            con.close()
            assert rc == 4 and ferr == f"plugin_error:sha_boom_{ver}", (ver, rc, ferr)

        # Q-T11: --dry-run distinguishes new vs edited, treats bumped failed plugin-only files as would_upgrade
        # (never misreporting previously failed), surfaces removed count on delete, and marks replaced prior
        # versions as 'replaced' instead of 'lost' in search/inspect/asset --human.
        q11_src = root / "q11_src"
        q11_home = root / "q11_home"
        q11_pdir = root / "q11_plugins"
        for d in (q11_src, q11_home, q11_pdir):
            d.mkdir(mode=0o700)
        (q11_src / "note.md").write_text("Old roofing quote Cedar Ridge $8,400\n", encoding="utf-8")
        (q11_src / "keep.txt").write_text("Unchanged tax note\n", encoding="utf-8")
        tp11 = q11_pdir / "t11.py"
        tp11.write_text(
            "#!/usr/bin/env python3\nimport json, sys\nVER = '1.0.0'\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'t11','version':VER,'media':['document'],'enabled_by_default':True}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\n"
            "print(json.dumps({'ok':{'plugin_id':'t11','plugin_version':VER,'records':[{'locator':{'type':'tag','name':'t'},'text':'t11_'+VER,'kinds':['unknown']}]}}))\n",
            encoding="utf-8",
        )
        os.chmod(tp11, 0o700)
        rc, _, err = _run([sift_bin, "--home", str(q11_home), "--plugin-dir", str(q11_pdir), "index", "--source", "p", "--root", str(q11_src)], env=no_models_env)
        assert rc == 0, err
        # Edit note.md (change content + size), add added.txt, bump t11 to 2.0.0.
        (q11_src / "note.md").write_text("Revised roofing quote Summit Roofing $9,150 with flashing details\n", encoding="utf-8")
        (q11_src / "added.txt").write_text("New receipt line item\n", encoding="utf-8")
        tp11.write_text(tp11.read_text(encoding="utf-8").replace("VER = '1.0.0'", "VER = '2.0.0'"), encoding="utf-8")
        db11_before = _sha256(q11_home / "catalog.sqlite3")
        rc, d11h, _ = _run([sift_bin, "--home", str(q11_home), "--plugin-dir", str(q11_pdir), "index", "--source", "p", "--root", str(q11_src), "--dry-run", "--human"], env=no_models_env)
        assert rc == 0 and "1 new · 1 edited · 1 would upgrade · 0 unchanged · 0 previously failed" in d11h and "- added.txt" in d11h and "- note.md" in d11h and "- keep.txt [t11]" in d11h, d11h
        assert _sha256(q11_home / "catalog.sqlite3") == db11_before, "Q-T11 dry-run mutated catalog!"
        rc, d11j, _ = _run([sift_bin, "--home", str(q11_home), "--plugin-dir", str(q11_pdir), "index", "--source", "p", "--root", str(q11_src), "--dry-run"], env=no_models_env)
        cp11 = json.loads(d11j)["catalog_preview"]
        assert cp11["would_index"] == 2 and cp11["would_add"] == 1 and cp11["would_edit"] == 1 and cp11["would_upgrade"] == 1, cp11
        # Apply update, verify historical edited-away text shows 'replaced' (not 'lost').
        rc, _, err = _run([sift_bin, "--home", str(q11_home), "--plugin-dir", str(q11_pdir), "index", "--source", "p", "--root", str(q11_src)], env=no_models_env)
        assert rc == 0, err
        rc, r11_sh, _ = _run([sift_bin, "--home", str(q11_home), "search", "--text", "cedar ridge", "--include-historical", "--human"], env=no_models_env)
        assert rc == 0 and "[replaced · last seen " in r11_sh and "[p (replaced, last seen " in r11_sh, r11_sh
        r11_h8 = r11_sh.split("[hit:", 1)[1].split()[0]
        r11_s8 = r11_sh.split("sha:", 1)[1].split("]")[0]
        rc, r11_ins, _ = _run([sift_bin, "--home", str(q11_home), "inspect", r11_h8, "--human"], env=no_models_env)
        assert rc == 0 and "[p | replaced]" in r11_ins and "replaced, lost, or moved" in r11_ins, r11_ins
        rc, r11_as, _ = _run([sift_bin, "--home", str(q11_home), "asset", r11_s8, "--human"], env=no_models_env)
        assert rc == 0 and "[p | replaced]" in r11_as and "replaced, lost, or moved" in r11_as, r11_as
        # Removing added.txt surfaces '· 1 removed' once; repeat full scan does not recount it,
        # and deleted (non-replaced) historical hit keeps asset_state='lost' with no 'replaced' flag.
        (q11_src / "added.txt").unlink()
        rc, r11_rm, _ = _run([sift_bin, "--home", str(q11_home), "--plugin-dir", str(q11_pdir), "index", "--source", "p", "--root", str(q11_src), "--human"], env=no_models_env)
        assert rc == 0 and "· 1 removed" in r11_rm, r11_rm
        rc, r11_rm2, _ = _run([sift_bin, "--home", str(q11_home), "--plugin-dir", str(q11_pdir), "index", "--source", "p", "--root", str(q11_src), "--human"], env=no_models_env)
        assert rc == 0 and "removed" not in r11_rm2, r11_rm2
        rc, r11_del_j, _ = _run([sift_bin, "--home", str(q11_home), "search", "--text", "New receipt line item", "--include-historical"], env=no_models_env)
        dh = json.loads(r11_del_j)["hits"][0]
        assert rc == 0 and dh["asset_state"] == "lost" and "replaced" not in dh["sources"][0], dh
        # Bumping a failed plugin-only file previews as would_upgrade instead of previously failed.
        po_p.write_text(
            "#!/usr/bin/env python3\nimport json, sys\nVER = '3.0.0'\n"
            "if len(sys.argv) > 1 and sys.argv[1] == '--manifest':\n"
            "    print(json.dumps({'id':'tag_only','version':VER,'media':['document'],'enabled_by_default':False}))\n"
            "    raise SystemExit(0)\n"
            "sys.stdin.readline()\n"
            "print(json.dumps({'ok':{'plugin_id':'tag_only','plugin_version':VER,'records':[{'locator':{'type':'tag','name':'t'},'text':'ok','kinds':['unknown']}]}}))\n",
            encoding="utf-8",
        )
        os.chmod(po_p, 0o700)
        rc, p11_dry, _ = _run([sift_bin, "--home", str(q10_sha_home), "--plugin-dir", str(q10_pdir), "index", "--source", "po", "--root", str(q10_po_src), "--plugins", "tag_only", "--dry-run", "--human"], env=no_models_env)
        assert rc == 0 and "0 new · 1 would upgrade · 0 unchanged · 0 previously failed" in p11_dry and "only.txt [tag_only]" in p11_dry, p11_dry

        # 10. Originals untouched
        for name, old_sha in orig_hashes.items():
            assert _sha256(src / name) == old_sha, f"original modified: {name}"

    print(f"Passed tests/plugins.py (models={bool(models_dir)})")


if __name__ == "__main__":
    main()
