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


def extract(path, media, ocr, embed, stride, native_text=True):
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
    elif not native_text and path.suffix.lower() != ".pdf":
        # Respect native_text=False for non-PDF documents even when ocr=True.
        parts.append(segment(dict(type="document"), "", "metadata"))
    elif not native_text and not ocr:
        # Metadata-only pass for PDFs: skip text/OCR extraction cleanly.
        parts.append(segment(dict(type="document"), "", "metadata"))
    elif path.suffix.lower() == ".pdf":
        import pypdfium2 as pdf

        with pdf.PdfDocument(str(path)) as doc:
            if len(doc) > 300:
                raise ValueError("page_limit")
            for n in range(len(doc)):
                page = doc[n]
                text = page.get_textpage().get_text_range() if native_text else ""
                method = "native_text" if native_text else "metadata"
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


def load_font(size):
    from PIL import ImageFont

    for name in (
        "DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_tile(item, thumb):
    from PIL import ImageDraw

    media = item.get("media", "document")
    path = Path(item.get("path", ""))
    loc = item.get("locator") or {}
    excerpt = item.get("excerpt") or ""
    im = None
    if item.get("available") and path.is_file():
        if media == "photo":
            with Image.open(path) as raw:
                raw.load()
                im = ImageOps.fit(
                    ImageOps.exif_transpose(raw).convert("RGB"),
                    (thumb, thumb),
                    method=Image.Resampling.BICUBIC,
                )
        elif media == "video":
            import av

            at_ms = int(loc.get("at_ms") or 0)
            with (
                open(path, "rb") as src,
                av.open(
                    src, format="mov", options={"protocol_whitelist": "pipe"}
                ) as movie,
            ):
                stream = movie.streams.video[0]
                if at_ms > 0:
                    try:
                        target = int(at_ms / 1000 / float(stream.time_base))
                        movie.seek(target, stream=stream, backward=True)
                    except Exception:  # noqa: BLE001 - fall back to sequential decode from frame 0
                        pass
                chosen = None
                for f in movie.decode(stream):
                    chosen = f
                    if f.pts is None or at_ms <= 0:
                        break
                    cur_ms = round(float(f.pts * f.time_base) * 1000)
                    if cur_ms >= at_ms:
                        break
                if chosen is not None:
                    frame_im = chosen.to_image()
                    rotation = getattr(chosen, "rotation", 0)
                    if rotation:
                        frame_im = frame_im.rotate(rotation, expand=True)
                    im = ImageOps.fit(
                        frame_im.convert("RGB"),
                        (thumb, thumb),
                        method=Image.Resampling.BICUBIC,
                    )
        elif path.suffix.lower() == ".pdf":
            import pypdfium2 as pdf

            page_idx = max(0, int(loc.get("page") or 1) - 1)
            with pdf.PdfDocument(str(path)) as doc:
                if page_idx < len(doc):
                    page = doc[page_idx]
                    scale = min(1.5, max(0.5, thumb / max(page.get_size())))
                    rendered = page.render(scale=scale).to_pil().convert("RGB")
                    page.close()
                    im = ImageOps.fit(
                        rendered, (thumb, thumb), method=Image.Resampling.BICUBIC
                    )
    missing = im is None
    if im is None:
        im = Image.new("RGB", (thumb, thumb), (242, 242, 245))
        draw = ImageDraw.Draw(im)
        font = load_font(max(11, thumb // 18))
        msg = excerpt if excerpt else ("missing file" if not path.is_file() else media)
        line_chars = max(12, thumb // 9)
        lines = [msg[i : i + line_chars] for i in range(0, min(len(msg), line_chars * 5), line_chars)]
        y = max(28, thumb // 4)
        for ln in lines:
            draw.text((8, y), ln, fill=(40, 40, 50), font=font)
            y += max(14, thumb // 14)
    return im, missing


def render_contact_sheet(spec):
    import base64
    from PIL import ImageDraw

    items = spec.get("items") or []
    if not items or len(items) > 36:
        raise ValueError("invalid contact_sheet count")
    cols = max(1, min(12, int(spec.get("cols", 6))))
    thumb = max(64, min(512, int(spec.get("thumb", 240))))
    pad = 8
    bar = max(24, thumb // 8)
    rows = (len(items) + cols - 1) // cols
    actual_cols = min(cols, len(items))
    width = pad + actual_cols * (thumb + pad)
    height = pad + rows * (thumb + bar + pad)
    sheet = Image.new("RGB", (width, height), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    badge_font = load_font(max(12, thumb // 14))
    label_font = load_font(max(10, thumb // 20))
    missing = []
    for idx, item in enumerate(items):
        r = idx // cols
        c = idx % cols
        x = pad + c * (thumb + pad)
        y = pad + r * (thumb + bar + pad)
        try:
            tile, is_missing = render_tile(item, thumb)
        except Exception:  # noqa: BLE001 - show missing tile instead of failing sheet
            tile, is_missing = Image.new("RGB", (thumb, thumb), (220, 210, 210)), True
        if is_missing:
            missing.append(item.get("hit_id", ""))
        sheet.paste(tile, (x, y))
        badge = f"#{item.get('index', idx + 1)}"
        bw = max(28, len(badge) * max(8, thumb // 24) + 10)
        bh = max(18, thumb // 10)
        draw.rectangle([x + 4, y + 4, x + 4 + bw, y + 4 + bh], fill=(0, 0, 0))
        draw.text((x + 8, y + 6), badge, fill=(255, 255, 255), font=badge_font)
        label = str(item.get("label", badge))
        max_chars = max(10, thumb // 7)
        if len(label) > max_chars:
            label = label[: max_chars - 1] + "…"
        draw.text((x + 2, y + thumb + 4), label, fill=(235, 235, 240), font=label_font)
    buf = io.BytesIO()
    sheet.save(buf, format="PNG")
    return dict(
        png_b64=base64.b64encode(buf.getvalue()).decode("ascii"),
        width=width,
        height=height,
        count=len(items),
        cols=actual_cols,
        rows=rows,
        missing=missing,
    )


def dispatch(r):
    if "query" in r:
        return encode(r["query"])
    if "contact_sheet" in r:
        return render_contact_sheet(r["contact_sheet"])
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
    return extract(
        Path(r["path"]),
        r["media"],
        r["ocr"],
        r["embed"],
        r["stride"],
        bool(r.get("native_text", True)),
    )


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
