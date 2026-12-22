"""Run only the digest-pinned public benchmark. All working data stays outside Git."""

import argparse
import hashlib
import json
import os
import platform
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen

HERE = Path(__file__).resolve().parent
MODELS = {
    "vision_model_quantized.onnx": "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299",
    "text_model_quantized.onnx": "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a",
    "tokenizer.json": "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd",
}
BASE = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def obtain(path, url, digest, fetch):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("refusing symlink")
    if path.exists():
        if sha(path) != digest:
            raise ValueError("digest mismatch: " + path.name)
        return
    if not fetch:
        raise FileNotFoundError(path.name)
    u = urlparse(url)
    if u.scheme != "https" or u.hostname not in (
        "raw.githubusercontent.com",
        "huggingface.co",
        "www.rfc-editor.org",
    ):
        raise ValueError("unexpected download origin")
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    for attempt in range(4):
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
                with urlopen(
                    Request(url, headers={"User-Agent": "Sift-Research/0.1"}),
                    timeout=60,
                ) as response:
                    while chunk := response.read(262144):
                        if f.tell() + len(chunk) > 100_000_000:
                            raise ValueError("download too large")
                        f.write(chunk)
            if sha(tmp) != digest:
                raise ValueError("digest mismatch: " + path.name)
            tmp.replace(path)
            return
        except (OSError, URLError):
            if attempt == 3:
                raise
            time.sleep(2**attempt)
        finally:
            if "tmp" in locals():
                tmp.unlink(missing_ok=True)


def models(folder, fetch):
    folder = folder.resolve()
    guard(folder)
    for name, digest in MODELS.items():
        obtain(
            folder / name,
            BASE + ("onnx/" if name.endswith("onnx") else "") + name,
            digest,
            fetch,
        )


def guard(folder):
    if folder == HERE.parent or HERE.parent in folder.parents:
        raise ValueError("use a data directory outside the checkout")


def assess(db, root, manifest):
    report = {}
    all_names = {x["name"]: x["group"] for x in manifest if x["group"] != "answer"}
    groups = {
        k: {n for n, v in all_names.items() if v == k} for k in set(all_names.values())
    }
    labels = {"legal": set(), "receipt": set(), "invoice": set()}
    totals = {}
    found = set()
    timestamps = set()
    with sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True) as c:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("integrity")
        for name, kinds, ev, loc in c.execute(
            "SELECT path,kinds,evidence,locator FROM files JOIN segments USING(hash) WHERE present=1"
        ):
            found.add(name)
            for k in json.loads(kinds):
                if k in labels:
                    labels[k].add(name)
            if json.loads(loc).get("at_ms", 0) > 0:
                timestamps.add(name)
            for e in json.loads(ev):
                if e["field"] == "total_candidate":
                    totals.setdefault(name, set()).add(Decimal(e["value"]["decimal"]))
    report["indexed_by_group"] = {k: len(v & found) for k, v in groups.items()}
    report["videos_with_nonzero_timestamp"] = len(timestamps)
    for k, g in [("receipt", "receipt"), ("legal", "contract")]:
        report[k] = {
            "in_group": len(labels[k] & groups[g]),
            "out_of_group": len(labels[k] - groups[g]),
            "expected": len(groups[g]),
        }
    correct = 0
    for n in groups["receipt"]:
        target = json.loads(
            (root / "answers" / Path(n).with_suffix(".json")).read_text()
        )["total"]
        if totals.get(n) == {Decimal(str(target))}:
            correct += 1
    report["amounts"] = {
        "sole_exact": correct,
        "with_candidates": len(set(totals) & groups["receipt"]),
        "expected": len(groups["receipt"]),
    }
    return report


def visual(binary, env, manifest):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_hex(32)
    api = subprocess.Popen(
        [binary, "serve", "--port", str(port)], env=dict(env, SIFT_TOKEN=token)
    )
    client = build_opener(ProxyHandler({}))

    def query(data):
        req = Request(
            f"http://127.0.0.1:{port}/v1/search",
            data=json.dumps(data).encode(),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        with client.open(req, timeout=60) as res:
            return json.load(res)["hits"]

    try:
        for _ in range(100):
            try:
                query({"limit": 1})
                break
            except URLError:
                time.sleep(0.05)
        else:
            raise RuntimeError("API startup failed")
        ranks = []
        for row in manifest:
            if row["group"] != "photo":
                continue
            hits = query(
                {"visual": "a photo of a " + row["label"], "media": "photo", "limit": 5}
            )
            ranks.append(
                next(
                    (
                        n
                        for n, h in enumerate(hits, 1)
                        if any(s["path"] == row["name"] for s in h["sources"])
                    ),
                    99,
                )
            )
        return {
            "queries": len(ranks),
            "top1": ranks.count(1),
            "top5": sum(r <= 5 for r in ranks),
        }
    finally:
        api.terminate()
        api.wait(10)


def run(binary, root, fetch):
    root = root.resolve()
    guard(root)
    manifest = json.loads((HERE / "public100.json").read_text())
    files = {r["name"]: r["sha256"] for r in manifest if r["group"] != "answer"}
    if len(files) != 100 or len(set(files.values())) != 100:
        raise ValueError("100 distinct files required")
    weights = Path(os.environ.get("SIFT_MODELS", root / "models")).resolve()
    models(weights, fetch)

    def get(row):
        if Path(row["name"]).name != row["name"]:
            raise ValueError("invalid manifest name")
        folder = root / ("answers" if row["group"] == "answer" else "samples")
        obtain(folder / row["name"], row["url"], row["sha256"], fetch)

    with ThreadPoolExecutor(5) as pool:
        list(pool.map(get, manifest))
    samples = root / "samples"
    if set(p.name for p in samples.iterdir()) != set(files):
        raise ValueError("unexpected sample directory contents")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        state = Path(tmp)
        env = dict(
            os.environ,
            SIFT_HOME=str(state),
            SIFT_PYTHON=sys.executable,
            SIFT_MODELS=str(weights),
        )

        def index():
            p = subprocess.run(
                [binary, "index", samples, "--ocr", "--embed"],
                env=env,
                text=True,
                capture_output=True,
                timeout=900,
            )
            if p.returncode not in (0, 4):
                raise RuntimeError(p.stderr[:500])
            return json.loads(p.stdout)

        start = index()
        again = index()
        result = assess(state / "catalog.sqlite3", root, manifest)
        result.update(
            os=platform.system(),
            arch=platform.machine(),
            initial=start["counts"],
            index_ms=start["elapsed_ms"],
            repeat_ms=again["elapsed_ms"],
            unchanged=again["counts"]["unchanged"],
        )
        result["image_retrieval"] = visual(binary, env, manifest)
        if any(sha(samples / n) != v for n, v in files.items()):
            raise RuntimeError("input changed")
        print("SIFT_PUBLIC_100", json.dumps(result, sort_keys=True), flush=True)
        if start["counts"]["indexed"] != 100 or again["counts"]["unchanged"] != 100:
            raise RuntimeError("incomplete indexing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument(
        "--fetch", action="store_true", help="Permit public file and model downloads"
    )
    args = parser.parse_args()
    run(args.binary.resolve(), args.work, args.fetch)
