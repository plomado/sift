"""End-to-end regression on fresh synthetic data, with no real libraries."""

import argparse
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import jsonschema

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts/openapi.json").read_text())


def validate(obj, name):
    jsonschema.Draft202012Validator(
        {"components": SCHEMA["components"], "$ref": f"#/components/schemas/{name}"}
    ).validate(obj)


def hashes(root):
    return {
        p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


@contextmanager
def api(binary, env):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(32)
    p = subprocess.Popen(
        [binary, "serve", "--port", str(port)],
        env=dict(env, SIFT_TOKEN=token),
        stdout=subprocess.DEVNULL,
    )
    opener = build_opener(ProxyHandler({}))

    def call(path="search", data=None, expected=200, auth=True, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if auth:
            h["Authorization"] = "Bearer " + token
        r = Request(
            f"http://127.0.0.1:{port}/v1/" + path,
            headers=h,
            data=json.dumps(data).encode() if data is not None else None,
        )
        try:
            res = opener.open(r, timeout=30)
        except HTTPError as e:
            res = e
        with res:
            body = json.load(res)
            assert res.code == expected, (res.code, body)
            assert res.headers["Cache-Control"] == "no-store"
            if expected != 200:
                validate(body, "Error")
            return body

    try:
        for _ in range(80):
            try:
                call("status")
                break
            except URLError:
                time.sleep(0.05)
        else:
            raise RuntimeError("server unavailable")
        yield call
    finally:
        p.terminate()
        p.wait(5)


def main(binary, base):
    env = dict(os.environ, SIFT_PYTHON=sys.executable, SIFT_HOME=str(base / "state"))
    root = base / "samples"
    subprocess.run([sys.executable, ROOT / "tools/fixtures.py", root], check=True)
    before = hashes(root)

    def run(*args, code=0, overrides=None):
        p = subprocess.run(
            [binary, *map(str, args)],
            env={**env, **(overrides or {})},
            timeout=180,
            check=False,
            capture_output=True,
            text=True,
        )
        assert p.returncode == code, (args, p.returncode, p.stderr, p.stdout[:300])
        return json.loads(p.stdout) if p.stdout else None

    idx = ("index", root, "--ocr", "--embed")
    assert run("doctor")["visual"]
    assert run(*idx, "--dry-run")["counts"]["supported"] == 100
    assert not (base / "state").exists()
    run("--home", root / "forbidden", *idx, code=1)
    assert not (root / "forbidden").exists()
    first = run(*idx, code=4)
    assert [
        first["counts"][k] for k in ["visited", "indexed", "duplicate", "failed"]
    ] == [100, 90, 5, 5], first
    assert all(e["path"].startswith("broken/") for e in first["errors"])
    print("Index ms", first["elapsed_ms"], first["counts"], flush=True)
    again = run(*idx, code=4, overrides={"SIFT_PYTHON": "/absent"})
    assert again["counts"]["unchanged"] == 95 and all(
        e["cached"] for e in again["errors"]
    )
    assert hashes(root) == before
    print("Repeat ms", again["elapsed_ms"], flush=True)
    assert len(run("duplicates")["groups"]) == 5
    status = run("status")
    validate(status, "Status")
    assert status["coverage"] == "partial"

    def search(*args):
        return run("search", *args, "--json")["hits"]

    assert len(search("--near", "35,-80,1", "--media", "photo")) == 14
    assert len(search("--year", "2019")) == 10
    receipts = search("--kind", "receipt", "--text", "Northline")
    assert (
        len(receipts) == 15
        and sum(h["locator"].get("page") == 2 for h in receipts) == 7
    )
    assert all(
        any(
            e["field"] == "total_candidate"
            and e["value"] == dict(decimal="42.18", currency="USD")
            for e in h["evidence"]
        )
        for h in receipts
    )
    legal = search("--kind", "legal", "--text", "automatic renewal")
    assert len(legal) == 10 and sum(h["locator"].get("page") == 7 for h in legal) == 5
    assert len(search("--kind", "invoice")) == 4
    assert len(search("--kind", "unknown", "--text", "newsletter")) == 6
    assert not search("--kind", "receipt", "--text", "newsletter")
    frames = search("--media", "video", "--text", "Checkpoint")
    assert len(frames) == 15 and all(h["locator"]["at_ms"] == 5000 for h in frames)
    hit = frames[0]["hit_id"]
    assert [
        h["locator"]["at_ms"] for h in run("nearby", hit, "--seconds", "8")["hits"]
    ] == [0, 10000]
    assert run("why", hit)["hit"]["hit_id"] == hit
    assert run("search", "--limit", "0", code=2) is None
    run(
        "search",
        "--visual",
        "tree",
        overrides={"SIFT_MODELS": str(base / "absent")},
        code=3,
    )
    print(
        "Receipt totals 15/15, legal clauses 10/10, invoices 4/4, negatives 6/6, checkpoints 15/15"
    )
    with api(binary, env) as call:
        assert call("status") == status
        call("status", auth=False, expected=401)
        call("status", headers={"Origin": "https://example.org"}, expected=403)
        call(data={"limit": 101}, expected=400)
        call(data={"path": "/"}, expected=400)
        call(data={"visual": "x" * 20000}, expected=413)
        ex = call("hits/" + hit + "/why")
        validate(ex, "Explanation")
        assert ex == run("why", hit)
        assert call("hits/" + hit + "/nearby?seconds=8") == run(
            "nearby", hit, "--seconds", "8"
        )
        for q in [
            dict(kind="receipt", text="Northline"),
            dict(kind="legal"),
            dict(media="video", text="Checkpoint"),
            dict(visual="a decorated Christmas tree", media="photo", limit=10),
        ]:
            resp = call(data=q)
            validate(resp, "Results")
            args = [v for k, x in q.items() for v in ("--" + k, str(x))]
            assert resp == run("search", *args), (q, "CLI/HTTP mismatch")
        scores = []
        for i, prompt in enumerate(
            [
                "a decorated Christmas tree",
                "a sailboat on water",
                "a house with a roof",
                "a basketball",
            ]
        ):
            hits = call(data=dict(media="photo", visual=prompt, limit=10))["hits"]
            scores.append(
                sum(
                    any(
                        s["path"].startswith("stills/")
                        and int(Path(s["path"]).stem) % 4 == i
                        for s in h["sources"]
                    )
                    for h in hits
                )
            )
        print("Visual top ten per synthetic class", scores)
        assert scores[0] >= 8 and sum(scores) >= 30
        first_page = call(data={"limit": 8})
        next_page = call(data={"limit": 8, "cursor": first_page["next_cursor"]})
        assert not {h["hit_id"] for h in first_page["hits"]} & {
            h["hit_id"] for h in next_page["hits"]
        }
        call(data={"limit": 9, "cursor": first_page["next_cursor"]}, expected=409)
        for q in [
            dict(kind="legal"),
            dict(visual="a decorated Christmas tree", limit=10),
        ]:
            times = []
            for _ in range(20):
                t = time.perf_counter()
                call(data=q)
                times.append((time.perf_counter() - t) * 1000)
            print(
                "Warm loopback ms",
                q,
                "median",
                round(statistics.median(times), 2),
                "p95",
                round(sorted(times)[18], 2),
            )
        run(*idx, code=4)
        call(data={"limit": 8, "cursor": first_page["next_cursor"]}, expected=409)
    with sqlite3.connect(base / "state/catalog.sqlite3") as c:
        assert c.execute("pragma integrity_check").fetchone()[0] == "ok"
        print("Segments", c.execute("select count(*) from segments").fetchone()[0])
    assert hashes(root) == before
    isolated = {"SIFT_HOME": str(base / "second")}
    other = base / "other"
    other.mkdir()
    (other / "secret.txt").write_text("private test")
    (other / "leave.txt").write_text("stays")
    (other / "loop").symlink_to(other)
    (other / "escape.txt").symlink_to(root / "paper/notes0.txt")
    (other / ".hidden.txt").write_text("hidden")

    def second(*args, **kw):
        return run(*args, overrides=isolated, **kw)

    assert second("index", other)["counts"]["excluded"] == 3
    (other / "secret.txt").rename(other / "moved.txt")
    assert second("index", other)["counts"]["duplicate"] == 1
    assert (
        second("search", "--text", "private")["hits"][0]["sources"][0]["path"]
        == "moved.txt"
    )
    (other / "moved.txt").write_text("edited")
    assert second("index", other)["counts"]["indexed"] == 1
    assert not second("search", "--text", "private")["hits"]
    other.rename(base / "offline")
    assert not second("status")["sources"][0]["available"]
    assert second("search", "--text", "edited")["hits"]
    assert not search("--text", "edited")
    # Kill a separate scan after a committed clip, with a second clip in progress.
    import signal

    interrupted = dict(env, SIFT_HOME=str(base / "resume"))
    args = [binary, "index", root / "clips", "--ocr"]
    proc = subprocess.Popen(
        args, env=interrupted, start_new_session=True, stdout=subprocess.DEVNULL
    )
    db = base / "resume/catalog.sqlite3"
    committed = 0
    try:
        for _ in range(800):
            if db.is_file():
                try:
                    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as reader:
                        committed = reader.execute(
                            "select count(*) from assets"
                        ).fetchone()[0]
                except sqlite3.OperationalError:
                    pass
            if committed:
                break
            time.sleep(0.02)
        assert 0 < committed < 15
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(5)
    assert run("status", overrides=interrupted)["backlog"] == 1
    resumed = run(*args[1:], overrides=interrupted)
    assert resumed["counts"]["unchanged"] >= committed
    assert resumed["counts"]["indexed"] + resumed["counts"]["unchanged"] == 15
    assert (
        len(run("search", "--text", "Checkpoint", overrides=interrupted)["hits"]) == 15
    )
    assert hashes(root) == before
    print("Resumed after forced interruption", resumed["counts"])
    print(
        "Passed: CLI, HTTP, evidence, no source changes, read outage, move, edit and isolation"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    opts = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve()
        if ROOT in path.parents:
            raise RuntimeError("Set TMPDIR outside checkout")
        main(opts.binary.resolve(), path)
