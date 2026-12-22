"""Offline line-delimited JSON adapter embedded into the Rust binary. No catalog access."""

import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

import pillow_heif
from PIL import Image, ImageOps

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 40_000_000
VERSION = "clip-vit-base-patch32-int8-6b7c523-pre1"
HASHES = {
    "vision_model_quantized.onnx": "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299",
    "text_model_quantized.onnx": "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a",
    "tokenizer.json": "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd",
}


class Unavailable(Exception):
    pass


@lru_cache
def model_file(name):
    p = Path(os.environ["SIFT_MODELS"]) / name
    if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != HASHES[name]:
        raise Unavailable("model_missing_or_invalid")
    return str(p)


@lru_cache
def session(which):
    import onnxruntime as ort

    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 2
    return ort.InferenceSession(
        model_file(which + "_model_quantized.onnx"),
        cfg,
        providers=["CPUExecutionProvider"],
    )


@lru_cache
def tokenizer():
    from tokenizers import Tokenizer

    t = Tokenizer.from_file(model_file("tokenizer.json"))
    t.enable_truncation(max_length=77)
    return t


def encode(inp):
    import numpy as np

    if isinstance(inp, str):
        ids = np.asarray([tokenizer().encode(inp).ids], dtype=np.int64)
        vec = session("text").run(None, {"input_ids": ids})[0][0]
    else:
        crop = ImageOps.fit(
            inp.convert("RGB"), (224, 224), method=Image.Resampling.BICUBIC
        )
        x = (np.asarray(crop) / 255 - [0.48145466, 0.4578275, 0.40821073]) / [
            0.26862954,
            0.26130258,
            0.27577711,
        ]
        vec = session("vision").run(
            None, {"pixel_values": x.transpose(2, 0, 1)[None].astype("float32")}
        )[0][0]
    return (vec / np.linalg.norm(vec)).tolist()


def ocr_pass(im, layout):
    buf = io.BytesIO()
    copy = im.convert("RGB")
    copy.thumbnail((2200, 2200))
    copy.save(buf, "PNG")
    p = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", layout],
        input=buf.getvalue(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=False,
    )
    if p.returncode:
        raise ValueError("ocr_failed")
    return p.stdout.decode(errors="replace")


def recognize(im):
    # Sparse mode finds signs. On a financial scan reconstruct columns and rows.
    sparse = ocr_pass(im, "11")
    if re.search(
        r"\b(cash|total|invoice|receipt|subtotal|tendered|amount|rounding)\b",
        sparse,
        re.I,
    ):
        block = ocr_pass(im, "6")
        if "receipt" in classify(block)[0] or (
            "receipt" not in classify(sparse)[0] and "invoice" in classify(block)[0]
        ):
            return block
    return sparse


def total_candidates(text):
    # Require a line-item label and one explicit amount. Never compute missing digits.
    best = 0
    results = {}
    for line in text.splitlines():
        match = re.match(
            r"^\s*((?:grand\s+)?total)\b(.{0,42}?)\b(\d{1,8}[.,]\s?\d\d)\s*[\W_]*$",
            line,
            re.I,
        )
        if not match:
            continue
        label, qualifier, value = match.groups()
        if re.search(
            r"\b(sub|quantity|qty|items?|tax|gst summary|excl\w*|discount|change|cash|due|balance)\b",
            qualifier,
            re.I,
        ):
            continue
        if re.search(r"\d[.,]\d\d|[-−]", qualifier):
            continue
        # Prefer explicit rounded/grand totals over pre-rounding amounts.
        rank = 2 if re.search(r"grand|round(?:ed)?\b", label + qualifier, re.I) else 1
        if rank < best:
            continue
        if rank > best:
            results.clear()
        best = rank
        currency = re.search(r"\b(USD|MYR|EUR|CAD|GBP|AUD)\b", qualifier)
        amount = value.replace(",", ".").replace(" ", "")
        results[(amount, currency[1] if currency else None)] = line.strip()
    for (amount, currency), line in results.items():
        yield dict(
            method="rule",
            field="total_candidate",
            version="amount-2",
            value={"decimal": amount, "currency": currency},
            excerpt=line,
        )


def classify(text):
    norm = " ".join(text.casefold().split())
    labels = []
    evidence = []

    def rule(kind, why):
        labels.append(kind)
        evidence.append(
            dict(method="rule", version="doc-2", field="kind", value=kind, excerpt=why)
        )

    heading = re.search(
        r"(?im)^\s*(?:tax\s+)?invoice(?:\s*(?:#|no\b|number|:|\d)|\s*$)|^\s*bill to\b",
        text,
    )
    if heading and re.search(
        r"\b(amount due|balance due|due date|payment terms)\b", norm
    ):
        rule("invoice", "invoice heading and billing terms")
    price = bool(re.search(r"\b\d+[.,]\s?\d\d\b", norm))
    transaction = bool(
        re.search(
            r"\b(cash|change|paid by|payment received|tendered|loyalty card)\b", norm
        )
    )
    ticket = bool(
        re.search(r"(?im)^.{0,18}\b(receipt|tax invoice|cash bill|cash sales)\b", text)
    )
    summary = bool(
        re.search(
            r"(?im)^\W*(?:(?:grand|sub)\s*)?(total|change|rounding|amount|tax)\b.{0,55}$",
            text,
        )
    )
    register = bool(
        re.search(r"\b(rounding|gst)\b", norm)
        and re.search(r"\b(qty|subtotal|sub total|total sales)\b", norm)
    )
    if price and summary and (ticket or transaction or register):
        rule("receipt", "short summary line, monetary amount and purchase cues")
        evidence.extend(total_candidates(text))
    instrument = re.search(
        r"\b(agreement|contract|lease|affidavit|court order)\b", norm
    )
    clause = re.search(
        r"\b(governing law|hereby|witnesseth|jurisdiction|the parties|this agreement|this lease|this contract)\b",
        norm,
    )
    if (
        instrument
        and clause
        and re.search(
            r"\b(shall|parties|hereby|governing law|witnesseth|jurisdiction)\b", norm
        )
    ):
        rule("legal", "instrument and operative clause")
    return labels or ["unknown"], evidence


def segment(locator, text="", method="native_text", im=None, embed=False):
    if len(text) > 500000:
        raise ValueError("text_limit")
    kinds, ev = classify(text)
    return dict(
        locator=locator,
        text=text,
        method=method,
        kinds=kinds,
        evidence=ev,
        vector=encode(im) if embed else None,
    )


def meta(im):
    ex = im.getexif()
    original = ex.get_ifd(34665)
    captured = gps = None
    try:
        captured = datetime.strptime(
            original.get(36867) or ex.get(36867), "%Y:%m:%d %H:%M:%S"
        ).isoformat()
        offset = original.get(36881, "")
        if re.fullmatch(r"[+-]\d{2}:\d{2}", offset):
            captured += offset
    except (TypeError, ValueError):
        pass
    try:
        g = ex.get_ifd(34853)

        def dms(k):
            a, b, c = map(float, g[k])
            return (a + b / 60 + c / 3600) * (-1 if g[k - 1] in ["S", "W"] else 1)

        lat, lon = dms(2), dms(4)
        if (
            g[1] in ("N", "S")
            and g[3] in ("E", "W")
            and abs(lat) <= 90
            and abs(lon) <= 180
        ):
            gps = [lat, lon]
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    return captured, gps


def extract(path, media, ocr, embed, stride):
    parts = []
    captured = gps = None

    def frame(im, loc):
        parts.append(
            segment(
                loc,
                recognize(im) if ocr else "",
                "ocr" if ocr else "metadata",
                im,
                embed,
            )
        )

    if media == "photo":
        with Image.open(path) as im:
            captured, gps = meta(im)
            im.load()
            frame(ImageOps.exif_transpose(im), dict(type="image"))
    elif media == "video":
        import av

        # Pass an open file, restrict to supported containers, deny nested URL protocols.
        with (
            open(path, "rb") as src,
            av.open(src, format="mov", options={"protocol_whitelist": "pipe"}) as movie,
        ):
            stream = movie.streams.video[0]
            captured = movie.metadata.get("creation_time")
            if captured:
                captured = datetime.fromisoformat(captured).isoformat()
            start = None
            due = 0
            for f in movie.decode(stream):
                if f.pts is None:
                    continue
                if start is None:
                    start = f.pts
                at = round((f.pts - start) * f.time_base * 1000)
                if at < due:
                    continue
                if len(parts) >= 500:
                    raise ValueError("sample_limit")
                im = f.to_image()
                rotation = getattr(f, "rotation", 0)
                if rotation:
                    im = im.rotate(rotation, expand=True)
                frame(im, dict(type="frame", at_ms=at, stride_ms=stride))
                due = (at // stride + 1) * stride
    elif path.suffix.lower() == ".pdf":
        import pypdfium2 as pdf

        with pdf.PdfDocument(str(path)) as doc:
            if len(doc) > 300:
                raise ValueError("page_limit")
            for n in range(len(doc)):
                page = doc[n]
                text = page.get_textpage().get_text_range()
                method = "native_text"
                if not text.strip() and ocr:
                    scale = min(2.5, 2200 / max(page.get_size()))
                    text = recognize(page.render(scale=scale).to_pil())
                    method = "ocr"
                parts.append(segment(dict(type="page", page=n + 1), text, method))
                page.close()
    elif path.suffix.lower() == ".docx":
        from docx import Document

        with ZipFile(path) as z:
            if sum(x.file_size for x in z.infolist()) > 64_000_000:
                raise ValueError("zip_limit")
        doc = Document(path)
        lines = [p.text for p in doc.paragraphs]
        lines.extend(
            " ".join(c.text for c in row.cells)
            for table in doc.tables
            for row in table.rows
        )
        parts.append(segment(dict(type="document"), "\n".join(lines)))
    else:
        if path.stat().st_size > 2_000_000:
            raise ValueError("text_limit")
        data = path.read_text(encoding="utf-8")
        parts.append(
            segment(
                dict(type="lines", first=1, last=max(1, len(data.splitlines()))), data
            )
        )
    if not parts:
        raise ValueError("empty")
    return dict(captured=captured, gps=gps, parts=parts)


def dispatch(r):
    if "query" in r:
        return encode(r["query"])
    if r.get("probe"):
        from importlib import import_module

        for package in ("av", "docx", "pypdfium2"):
            import_module(package)

        if r["ocr"]:
            if not shutil.which("tesseract"):
                raise Unavailable("missing_tesseract")
            p = subprocess.run(
                ["tesseract", "--list-langs"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if "eng" not in p.stdout.split():
                raise Unavailable("missing_english")
        if r["embed"]:
            session("vision")
            encode("probe")
            session("text")
        return VERSION
    return extract(Path(r["path"]), r["media"], r["ocr"], r["embed"], r["stride"])


for line in sys.stdin:
    try:
        signal.alarm(180)
        result = {"ok": dispatch(json.loads(line))}
    except (Unavailable, ImportError) as e:
        result = {"unavailable": str(e)}
    except Exception as e:  # noqa: BLE001 - return one failure per malformed input
        reason = (
            str(e)
            if str(e)
            in ("text_limit", "page_limit", "sample_limit", "zip_limit", "ocr_failed")
            else type(e).__name__
        )
        result = {"error": reason}
    finally:
        signal.alarm(0)
    print(json.dumps(result, allow_nan=False), flush=True)
