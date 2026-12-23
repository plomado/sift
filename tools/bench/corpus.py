"""Deterministic, leakage-resistant 250-file out-of-sample benchmark corpus generator."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import random
import struct
import wave
import zipfile
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import av
import numpy as np
from docx import Document
from PIL import Image, ImageDraw, ImageFont

from . import HARNESS_VERSION, PUBLIC100_MANIFEST, ensure_private_dir, guard_work_dir, sha256_file, write_private_json
from .pdf_writer import write_scanned_pdf, write_text_pdf

SPLIT_COUNTS: dict[str, tuple[int, int]] = {
    "picture": (28, 12),
    "scanned_receipt_invoice": (22, 10),
    "native_pdf": (22, 10),
    "office_text": (26, 10),
    "video": (10, 4),
    "email": (18, 8),
    "audio": (14, 6),
    "structured_web": (18, 8),
    "archive_binary": (10, 4),
    "corrupt_edge": (7, 3),
}

MEDIA_BY_EXT = {
    ".jpg": "photo",
    ".png": "photo",
    ".webp": "photo",
    ".mp4": "video",
    ".mov": "video",
    ".pdf": "document",
    ".docx": "document",
    ".txt": "document",
    ".md": "document",
}

# Disjoint visual scenes between dev and holdout (and disjoint from tools/fixtures.py).
DEV_VISUAL_CLASSES = (
    "lighthouse",
    "bridge",
    "mountain",
    "windmill",
    "desert",
    "castle",
    "harbor",
    "forest",
)
HOLDOUT_VISUAL_CLASSES = (
    "glacier",
    "volcano",
    "observatory",
    "cactus",
    "skyscraper",
    "submarine",
)

DEV_MERCHANTS = (
    "Harborview Grocery",
    "Cedar Ridge Hardware",
    "Metro Bistro",
    "Valley Optics",
    "Summit Roasters",
    "Oakwood Bakery",
    "Riverside Pharmacy",
    "Pinecrest Books",
)
HOLDOUT_MERCHANTS = (
    "Cobalt Stationers",
    "Tidewater Provisions",
    "Redstone Florist",
    "Silverline Apparel",
    "Clearbrook Deli",
    "Meridian Electronics",
)

DEV_VENDORS = ("Alder Logistics", "Brightpath Consulting", "Copperleaf IT", "Fieldstone Repair")
HOLDOUT_VENDORS = ("Kestrel Freight", "Linden Analytics", "Mariner HVAC", "Quarryline Design")

DEV_CITIES = (
    ("Austin", 30.2672, -97.7431),
    ("Denver", 39.7392, -104.9903),
    ("Seattle", 47.6062, -122.3321),
    ("Chicago", 41.8781, -87.6298),
)
HOLDOUT_CITIES = (
    ("Sydney", -33.8688, 151.2093),
    ("Tokyo", 35.6762, 139.6503),
    ("CapeTown", -33.9249, 18.4241),
)

USEFULNESS_TIERS = ("high_value", "routine", "low_value_noise", "near_empty")


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _derive_rng(label: str, salt: str) -> random.Random:
    digest = hashlib.sha256(f"sift-bench250|{label}|{salt}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _draw_scene(visual_class: str, rng: random.Random, size: tuple[int, int] = (640, 480)) -> Image.Image:
    w, h = size
    palettes = {
        "lighthouse": ((170, 212, 245), (28, 86, 138)),
        "bridge": ((225, 200, 175), (45, 95, 130)),
        "mountain": ((195, 222, 248), (110, 130, 145)),
        "windmill": ((180, 225, 250), (92, 158, 74)),
        "desert": ((250, 216, 168), (208, 154, 88)),
        "castle": ((200, 208, 224), (86, 132, 76)),
        "harbor": ((178, 208, 232), (35, 90, 128)),
        "forest": ((192, 228, 200), (52, 98, 48)),
        "glacier": ((205, 232, 250), (42, 96, 140)),
        "volcano": ((214, 172, 148), (82, 74, 70)),
        "observatory": ((26, 34, 62), (48, 56, 78)),
        "cactus": ((248, 224, 172), (198, 138, 72)),
        "skyscraper": ((166, 200, 236), (72, 78, 88)),
        "submarine": ((18, 88, 128), (12, 54, 88)),
    }
    sky, ground = palettes[visual_class]
    jitter = lambda c: max(0, min(255, c + rng.randint(-12, 12)))
    sky = tuple(jitter(c) for c in sky)
    ground = tuple(jitter(c) for c in ground)
    im = Image.new("RGB", (w, h), sky)
    d = ImageDraw.Draw(im)
    horizon = int(h * rng.uniform(0.58, 0.68))
    d.rectangle((0, horizon, w, h), fill=ground)
    dx = rng.randint(-30, 30)

    if visual_class == "lighthouse":
        d.rectangle((w // 2 - 28 + dx, horizon - 190, w // 2 + 28 + dx, horizon + 10), fill=(242, 242, 240))
        d.rectangle((w // 2 - 26 + dx, horizon - 135, w // 2 + 26 + dx, horizon - 95), fill=(196, 42, 42))
        d.rectangle((w // 2 - 26 + dx, horizon - 55, w // 2 + 26 + dx, horizon - 15), fill=(196, 42, 42))
        d.polygon([(w // 2 - 36 + dx, horizon - 190), (w // 2 + dx, horizon - 235), (w // 2 + 36 + dx, horizon - 190)], fill=(40, 40, 40))
    elif visual_class == "bridge":
        d.rectangle((0, horizon - 25, w, horizon - 8), fill=(185, 62, 44))
        for tx in (w // 4 + dx, 3 * w // 4 + dx):
            d.rectangle((tx - 14, horizon - 165, tx + 14, horizon + 45), fill=(168, 48, 36))
        d.line((0, horizon - 45, w // 4 + dx, horizon - 155), fill=(120, 38, 28), width=5)
        d.line((w // 4 + dx, horizon - 155, 3 * w // 4 + dx, horizon - 155), fill=(120, 38, 28), width=5)
        d.line((3 * w // 4 + dx, horizon - 155, w, horizon - 45), fill=(120, 38, 28), width=5)
    elif visual_class == "mountain":
        d.polygon([(40 + dx, horizon), (220 + dx, horizon - 210), (420 + dx, horizon)], fill=(122, 126, 134))
        d.polygon([(170 + dx, horizon - 150), (220 + dx, horizon - 210), (275 + dx, horizon - 150)], fill=(248, 250, 255))
        d.polygon([(260 + dx, horizon), (460 + dx, horizon - 175), (620 + dx, horizon)], fill=(96, 102, 112))
    elif visual_class == "windmill":
        cx, cy = w // 2 + dx, horizon - 150
        d.polygon([(cx - 42, horizon), (cx - 16, cy), (cx + 16, cy), (cx + 42, horizon)], fill=(228, 224, 210))
        for ang in (25, 115, 205, 295):
            rad = math.radians(ang)
            ex, ey = cx + int(115 * math.cos(rad)), cy + int(115 * math.sin(rad))
            d.line((cx, cy, ex, ey), fill=(110, 72, 34), width=8)
    elif visual_class == "desert":
        d.ellipse((w - 150 + dx, 45, w - 50 + dx, 145), fill=(255, 232, 112))
        d.pieslice((-80, horizon - 50, 420, horizon + 120), 180, 360, fill=(214, 152, 76))
        d.pieslice((240, horizon - 40, 760, horizon + 120), 180, 360, fill=(196, 132, 62))
    elif visual_class == "castle":
        d.rectangle((w // 2 - 140 + dx, horizon - 110, w // 2 + 140 + dx, horizon), fill=(166, 162, 156))
        for tx in (w // 2 - 150 + dx, w // 2 + 110 + dx):
            d.rectangle((tx, horizon - 170, tx + 46, horizon), fill=(148, 144, 138))
            d.polygon([(tx - 6, horizon - 170), (tx + 23, horizon - 215), (tx + 52, horizon - 170)], fill=(76, 86, 128))
    elif visual_class == "harbor":
        for bx in (150 + dx, 360 + dx):
            d.polygon([(bx - 60, horizon + 20), (bx + 60, horizon + 20), (bx + 42, horizon + 55), (bx - 42, horizon + 55)], fill=(235, 235, 232))
            d.line((bx, horizon - 110, bx, horizon + 20), fill=(72, 54, 38), width=5)
            d.polygon([(bx + 4, horizon - 102), (bx + 4, horizon + 12), (bx + 76, horizon + 12)], fill=(250, 250, 248))
    elif visual_class == "forest":
        for tx in range(80, w - 40, 90):
            x = tx + rng.randint(-15, 15)
            d.rectangle((x - 9, horizon - 35, x + 9, horizon + 25), fill=(92, 58, 30))
            d.polygon([(x - 42, horizon - 25), (x, horizon - 175), (x + 42, horizon - 25)], fill=(24, 92, 42))
    elif visual_class == "glacier":
        d.polygon([(60 + dx, horizon + 15), (180 + dx, horizon - 155), (310 + dx, horizon - 95), (420 + dx, horizon - 195), (560 + dx, horizon + 15)], fill=(224, 242, 255))
        d.polygon([(200 + dx, horizon + 15), (310 + dx, horizon - 95), (420 + dx, horizon - 195), (465 + dx, horizon + 15)], fill=(158, 206, 238))
    elif visual_class == "volcano":
        d.polygon([(110 + dx, horizon + 15), (275 + dx, horizon - 190), (365 + dx, horizon - 190), (530 + dx, horizon + 15)], fill=(78, 66, 62))
        d.polygon([(285 + dx, horizon - 190), (320 + dx, horizon - 260), (355 + dx, horizon - 190)], fill=(238, 104, 42))
    elif visual_class == "observatory":
        for _ in range(32):
            sx, sy = rng.randint(15, w - 15), rng.randint(15, horizon - 20)
            d.ellipse((sx, sy, sx + 3, sy + 3), fill=(250, 248, 220))
        d.rectangle((w // 2 - 80 + dx, horizon - 70, w // 2 + 80 + dx, horizon + 10), fill=(220, 224, 230))
        d.pieslice((w // 2 - 82 + dx, horizon - 152, w // 2 + 82 + dx, horizon + 12), 180, 360, fill=(242, 244, 248))
        d.rectangle((w // 2 - 14 + dx, horizon - 145, w // 2 + 14 + dx, horizon - 82), fill=(36, 42, 58))
    elif visual_class == "cactus":
        cx = w // 2 + dx
        d.rounded_rectangle((cx - 22, horizon - 210, cx + 22, horizon + 20), radius=18, fill=(42, 134, 62))
        d.rounded_rectangle((cx - 88, horizon - 140, cx - 54, horizon - 60), radius=14, fill=(42, 134, 62))
        d.rectangle((cx - 72, horizon - 88, cx - 18, horizon - 60), fill=(42, 134, 62))
        d.rounded_rectangle((cx + 54, horizon - 168, cx + 88, horizon - 88), radius=14, fill=(42, 134, 62))
        d.rectangle((cx + 18, horizon - 116, cx + 72, horizon - 88), fill=(42, 134, 62))
    elif visual_class == "skyscraper":
        for bx, bh, bw in ((110, 260, 78), (215, 340, 92), (335, 290, 84), (445, 220, 76)):
            d.rectangle((bx + dx, horizon - bh, bx + bw + dx, horizon + 15), fill=(88, 108, 136))
            for wy in range(horizon - bh + 18, horizon - 10, 26):
                for wx in range(bx + dx + 12, bx + bw + dx - 16, 22):
                    d.rectangle((wx, wy, wx + 10, wy + 14), fill=(224, 240, 255))
    elif visual_class == "submarine":
        cx, cy = w // 2 + dx, h // 2 + 20
        d.ellipse((cx - 190, cy - 52, cx + 190, cy + 52), fill=(52, 60, 68))
        d.rectangle((cx - 34, cy - 112, cx + 34, cy - 42), fill=(62, 70, 78))
        for px in (cx - 95, cx, cx + 95):
            d.ellipse((px - 14, cy - 14, px + 14, cy + 14), fill=(252, 224, 118))
    return im


def _make_noisy_large_png(path: Path, rng: random.Random, min_bytes: int) -> int:
    side = 620
    while True:
        buf = rng.randbytes(side * side * 3)
        im = Image.frombytes("RGB", (side, side), buf)
        im.save(path, format="PNG", compress_level=1)
        sz = path.stat().st_size
        if sz >= min_bytes:
            return sz
        side += 48


def _render_card(lines: list[str], size: tuple[int, int] = (1080, 760), bg: str = "white") -> Image.Image:
    im = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(im)
    font = _load_font(34)
    for idx, line in enumerate(lines):
        d.text((48, 42 + idx * 54), line, fill="black", font=font)
    return im


def _deg_to_dms(val: float) -> tuple[float, float, float]:
    av_ = abs(val)
    deg = int(av_)
    rem = (av_ - deg) * 60.0
    mnt = int(rem)
    sec = round((rem - mnt) * 60.0, 2)
    return (float(deg), float(mnt), sec)


def _save_jpeg_with_exif(im: Image.Image, path: Path, year: int, month: int, day: int, lat: float | None, lon: float | None, rng: random.Random) -> None:
    exif = Image.Exif()
    ts = f"{year:04d}:{month:02d}:{day:02d} {rng.randint(7, 19):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}"
    exif[0x9003] = ts
    exif[0x0132] = ts
    if lat is not None and lon is not None:
        exif[0x8825] = {
            1: "N" if lat >= 0 else "S",
            2: _deg_to_dms(lat),
            3: "E" if lon >= 0 else "W",
            4: _deg_to_dms(lon),
        }
    im.save(path, format="JPEG", quality=90, exif=exif.tobytes())


def _write_video(path: Path, visual_class: str, checkpoint_token: str, rng: random.Random) -> None:
    fmt = "mov" if path.suffix.lower() == ".mov" else "mp4"
    with av.open(str(path), "w", format=fmt) as container:
        stream = container.add_stream("mpeg4", rate=2)
        stream.width = 480
        stream.height = 360
        stream.pix_fmt = "yuv420p"
        for frame_idx in range(24):  # 12 seconds @ 2 fps so stride_ms=5000 hits at_ms > 0
            if 10 <= frame_idx <= 14:
                img = _render_card([checkpoint_token, "VIDEO CHECKPOINT"], size=(480, 360))
            else:
                img = _draw_scene(visual_class, rng, size=(480, 360))
            for pkt in stream.encode(av.VideoFrame.from_image(img)):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)


def _write_wav(path: Path, freq_hz: float, duration_s: float = 1.5, sample_rate: int = 16000) -> None:
    n_samples = int(duration_s * sample_rate)
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    pcm = (np.sin(2.0 * np.pi * freq_hz * t) * 12000.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def _write_m4a(path: Path, freq_hz: float, duration_s: float = 1.5, sample_rate: int = 16000) -> None:
    n_samples = int(duration_s * sample_rate)
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    pcm = (np.sin(2.0 * np.pi * freq_hz * t) * 12000.0).astype(np.int16)
    with av.open(str(path), "w", format="ipod") as container:
        stream = container.add_stream("aac", rate=sample_rate)
        chunk = 1024
        for pos in range(0, len(pcm), chunk):
            part = pcm[pos : pos + chunk]
            if len(part) < chunk:
                part = np.pad(part, (0, chunk - len(part)))
            frame = av.AudioFrame.from_ndarray(part[None, :], format="s16", layout="mono")
            frame.sample_rate = sample_rate
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)


def _write_minimal_xlsx(path: Path, sheet_title: str, rows: list[list[str]]) -> None:
    """Write a valid minimal OOXML .xlsx workbook using stdlib zipfile."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    wb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{sheet_title}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    row_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            col = chr(ord("A") + c_idx)
            esc = val.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            cells.append(f'<c r="{col}{r_idx}" t="inlineStr"><is><t>{esc}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", wb)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)


def _generate_split(
    split: str,
    out_dir: Path,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    is_dev = split == "dev"
    prefix = "d" if is_dev else "h"
    idx_split = 0 if is_dev else 1
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    seq = 0
    records: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []

    vis_classes = DEV_VISUAL_CLASSES if is_dev else HOLDOUT_VISUAL_CLASSES
    merchants = DEV_MERCHANTS if is_dev else HOLDOUT_MERCHANTS
    vendors = DEV_VENDORS if is_dev else HOLDOUT_VENDORS
    cities = DEV_CITIES if is_dev else HOLDOUT_CITIES
    year_pool = [2017, 2018, 2019, 2020, 2021] if is_dev else [2022, 2023, 2024, 2025, 2026]
    phrase_tag = "DVTOK" if is_dev else "HLTOK"
    email_domain = "example-dev.invalid" if is_dev else "example-hld.invalid"

    def next_name(ext: str) -> str:
        nonlocal seq
        seq += 1
        return f"{prefix}_{seq:03d}{ext}"

    def register(
        fname: str,
        category: str,
        template_family: str,
        usefulness_tier: str,
        *,
        expected_media: str,
        expect_corrupt: bool = False,
        expected_kinds: list[str] | None = None,
        expected_total: str | None = None,
        query_phrases: list[str] | None = None,
        decoy_phrases: list[str] | None = None,
        visual_prompt: str | None = None,
        captured_year: int | None = None,
        gps: list[float] | None = None,
        gps_region: str | None = None,
        expect_nonzero_video_ts: bool = False,
        expected_ocr_phrases: list[str] | None = None,
    ) -> None:
        fpath = out_dir / fname
        size = fpath.stat().st_size
        digest = sha256_file(fpath)
        records.append(
            {
                "file_id": fname,
                "split": split,
                "category": category,
                "ext": fpath.suffix.lower(),
                "bytes": size,
                "sha256": digest,
                "template_family": template_family,
                "usefulness_tier": usefulness_tier,
                "expected_media": expected_media,
                "expect_corrupt": expect_corrupt,
                "expected_kinds": expected_kinds or [],
                "expected_total": expected_total,
                "query_phrases": query_phrases or [],
                "decoy_phrases": decoy_phrases or [],
                "expected_ocr_phrases": expected_ocr_phrases or [],
                "visual_prompt": visual_prompt,
                "captured_year": captured_year,
                "gps": gps,
                "gps_region": gps_region,
                "expect_nonzero_video_ts": expect_nonzero_video_ts,
            }
        )
        provenance.append(
            {
                "file_id": fname,
                "split": split,
                "category": category,
                "source_type": "procedural_offline_generated",
                "license": "CC0-1.0 (synthetic benchmark fixture)",
                "contains_user_data": False,
                "template_family": template_family,
                "sha256": digest,
                "bytes": size,
            }
        )

    # 1. picture (28 dev / 12 holdout) — include 3 >1 MiB noisy PNGs per split so both splits have >= 6 >1 MiB files.
    n_pic = SPLIT_COUNTS["picture"][idx_split]
    for i in range(n_pic):
        vclass = vis_classes[i % len(vis_classes)]
        if i < 3:
            fname = next_name(".png")
            _make_noisy_large_png(out_dir / fname, rng, (1_060_000 if is_dev else 1_090_000) + i * 90_000)
            year = None
            gps = None
            gps_region = None
            prompt = None
        else:
            ext = (".jpg", ".png", ".webp")[i % 3] if i >= 3 else ".jpg"
            fname = next_name(ext)
            im = _draw_scene(vclass, rng)
            year = year_pool[i % len(year_pool)] if ext == ".jpg" else None
            gps = None
            gps_region = None
            if ext == ".jpg":
                if i % 2 == 0:
                    cname, lat, lon = cities[i % len(cities)]
                    gps = [round(lat + rng.uniform(-0.02, 0.02), 5), round(lon + rng.uniform(-0.02, 0.02), 5)]
                    gps_region = f"{split}:{cname}"
                _save_jpeg_with_exif(im, out_dir / fname, year, rng.randint(1, 12), rng.randint(1, 28), gps[0] if gps else None, gps[1] if gps else None, rng)
            elif ext == ".png":
                im.save(out_dir / fname, format="PNG")
            else:
                im.save(out_dir / fname, format="WEBP", quality=88)
            prompt = f"a photo of a {vclass}"
        register(
            fname,
            "picture",
            f"{split}_scene_{vclass}",
            "high_value" if i % 3 == 0 else "routine",
            expected_media="photo",
            visual_prompt=prompt,
            captured_year=year,
            gps=gps,
            gps_region=gps_region,
        )

    # 2. scanned_receipt_invoice (22 dev / 10 holdout)
    n_scan = SPLIT_COUNTS["scanned_receipt_invoice"][idx_split]
    for i in range(n_scan):
        is_invoice = i % 4 == 3
        ext = (".png", ".jpg", ".pdf")[i % 3]
        fname = next_name(ext)
        if not is_invoice:
            merchant = merchants[i % len(merchants)]
            sub = Decimal(f"{rng.randint(12, 180)}.{rng.randint(0, 99):02d}")
            tax = (sub * Decimal("0.08")).quantize(Decimal("0.01"))
            tip = Decimal(f"{rng.randint(0, 12)}.00") if i % 2 == 0 else Decimal("0.00")
            total = (sub + tax + tip).quantize(Decimal("0.01"))
            paid = (total + Decimal("10.00")).quantize(Decimal("0.01"))
            change = (paid - total).quantize(Decimal("0.01"))
            rec_id = f"{phrase_tag}REC{i + 101}"
            lines = [
                merchant,
                f"Receipt {rec_id}",
                f"{year_pool[i % len(year_pool)]}-0{(i % 9) + 1}-15",
                f"Subtotal USD {sub}",
                f"Tax USD {tax}",
            ]
            if tip > 0:
                lines.append(f"Tip USD {tip}")
            lines.extend([
                f"Total USD {total}",
                f"Paid by card USD {paid}",
                f"Change USD {change}",
            ])
            card = _render_card(lines)
            if ext == ".png":
                card.save(out_dir / fname, format="PNG")
            elif ext == ".jpg":
                card.save(out_dir / fname, format="JPEG", quality=92)
            else:
                write_scanned_pdf(out_dir / fname, [card], cover_lines=[f"Scan cover {rec_id}"])
            register(
                fname,
                "scanned_receipt_invoice",
                f"{split}_receipt_{i % 3}",
                "high_value",
                expected_media="document" if ext == ".pdf" else "photo",
                expected_kinds=["receipt"],
                expected_total=str(total),
                expected_ocr_phrases=[rec_id],
            )
        else:
            vendor = vendors[i % len(vendors)]
            inv_id = f"{phrase_tag}INV{i + 201}"
            due = Decimal(f"{rng.randint(150, 2400)}.{rng.randint(0, 99):02d}")
            lines = [
                vendor,
                f"Invoice number {inv_id}",
                f"Bill to {vendor} Client",
                f"Date {year_pool[i % len(year_pool)]}-05-20",
                f"Amount due USD {due}",
                "Payment terms net 30 days",
            ]
            card = _render_card(lines)
            if ext == ".png":
                card.save(out_dir / fname, format="PNG")
            elif ext == ".jpg":
                card.save(out_dir / fname, format="JPEG", quality=92)
            else:
                write_scanned_pdf(out_dir / fname, [card], cover_lines=None)
            register(
                fname,
                "scanned_receipt_invoice",
                f"{split}_invoice_{i % 3}",
                "high_value",
                expected_media="document" if ext == ".pdf" else "photo",
                expected_kinds=["invoice"],
                expected_ocr_phrases=[inv_id],
            )

    # 3. native_pdf (22 dev / 10 holdout)
    n_pdf = SPLIT_COUNTS["native_pdf"][idx_split]
    for i in range(n_pdf):
        fname = next_name(".pdf")
        tok = f"{phrase_tag}PDF{i + 301}"
        if i % 3 == 0:
            # Legal contract
            pages = [
                [f"Commercial lease agreement ref {tok}", f"Parties: Parcel {i} Holdings and {vendors[i % len(vendors)]}", "Effective term thirty six months."],
                ["Section 8. Governing law and jurisdiction.", "Automatic renewal requires written consent thirty days prior.", "Liability limitations apply to both parties."],
            ]
            write_text_pdf(out_dir / fname, pages)
            register(
                fname,
                "native_pdf",
                f"{split}_pdf_legal",
                "high_value",
                expected_media="document",
                expected_kinds=["legal"],
                query_phrases=[tok],
            )
        elif i % 3 == 1:
            # Manual / report
            pages = [
                [f"Operations manual edition {tok}", "Routine maintenance checklist for equipment units.", "Inspect seals and calibration logs quarterly."],
                ["Escalation notes and safety reminders.", f"Reference identifier {tok} section two."],
            ]
            write_text_pdf(out_dir / fname, pages)
            register(
                fname,
                "native_pdf",
                f"{split}_pdf_report",
                "routine",
                expected_media="document",
                query_phrases=[tok],
            )
        else:
            # Decoy mentioning legal/receipt words casually
            pages = [[f"Monthly bulletin {tok}", "Ask a lawyer about eclipse photography tips.", "Always keep a receipt stub when mailing postcards.", "Total visitors doubled this season."]]
            write_text_pdf(out_dir / fname, pages)
            register(
                fname,
                "native_pdf",
                f"{split}_pdf_decoy",
                "low_value_noise",
                expected_media="document",
                decoy_phrases=[f"{phrase_tag}ABSENT{i}"],
                query_phrases=[tok],
            )

    # 4. office_text (26 dev / 10 holdout)
    n_off = SPLIT_COUNTS["office_text"][idx_split]
    for i in range(n_off):
        ext = (".docx", ".txt", ".md")[i % 3]
        fname = next_name(ext)
        tok = f"{phrase_tag}DOC{i + 401}"
        tier = USEFULNESS_TIERS[i % len(USEFULNESS_TIERS)]
        if tier == "near_empty":
            body = f"stub {tok}"
            expected_kinds = []
        elif tier == "low_value_noise":
            body = f"Daily note {tok}. Remember to check total rainfall and ask a lawyer friend about tennis rules."
            expected_kinds = []
        elif i % 4 == 0:
            body = f"Invoice number {tok}\nBill to {vendors[i % len(vendors)]}\nAmount due USD {rng.randint(80, 950)}.00\n"
            expected_kinds = ["invoice"]
        else:
            body = f"Project memo {tok}\nSummary of quarterly milestones and vendor handoff checklist.\nAction owners verified."
            expected_kinds = []
        if ext == ".docx":
            doc = Document()
            doc.add_paragraph(body)
            if tier != "near_empty":
                tbl = doc.add_table(rows=2, cols=2)
                tbl.cell(0, 0).text = "Key"
                tbl.cell(0, 1).text = "Value"
                tbl.cell(1, 0).text = "Ref"
                tbl.cell(1, 1).text = tok
            doc.save(out_dir / fname)
        else:
            (out_dir / fname).write_text(body + "\n", encoding="utf-8")
        register(
            fname,
            "office_text",
            f"{split}_office_{ext.lstrip('.')}_{tier}",
            tier,
            expected_media="document",
            expected_kinds=expected_kinds,
            query_phrases=[tok],
            decoy_phrases=[f"{phrase_tag}NODECOY{i}"] if i % 5 == 0 else [],
        )

    # 5. video (10 dev / 4 holdout)
    n_vid = SPLIT_COUNTS["video"][idx_split]
    for i in range(n_vid):
        ext = ".mp4" if i % 2 == 0 else ".mov"
        fname = next_name(ext)
        vclass = vis_classes[i % len(vis_classes)]
        tok = f"{phrase_tag}VID{i + 501}"
        _write_video(out_dir / fname, vclass, tok, rng)
        register(
            fname,
            "video",
            f"{split}_video_{ext.lstrip('.')}",
            "high_value" if i % 2 == 0 else "routine",
            expected_media="video",
            expected_ocr_phrases=[tok],
            expect_nonzero_video_ts=True,
        )

    # 6. email (.eml, SHA-only other; extraction unsupported)
    n_em = SPLIT_COUNTS["email"][idx_split]
    for i in range(n_em):
        fname = next_name(".eml")
        msg = EmailMessage()
        msg["From"] = f"sender{i}@{email_domain}"
        msg["To"] = f"recipient{i}@{email_domain}"
        msg["Subject"] = f"Synthetic notice {phrase_tag}EML{i + 601}"
        msg.set_content(f"Plain body {phrase_tag}EML{i + 601} generated strictly for offline SHA benchmarking.\n")
        if i % 3 == 0:
            msg.add_attachment(f"row,val\na,{i}\n".encode("utf-8"), maintype="text", subtype="csv", filename=f"att_{i}.csv")
        (out_dir / fname).write_bytes(msg.as_bytes())
        register(fname, "email", f"{split}_eml_{'mime' if i % 3 == 0 else 'plain'}", USEFULNESS_TIERS[i % 3], expected_media="other")

    # 7. audio (.wav / .m4a, SHA-only other; transcription unsupported)
    n_aud = SPLIT_COUNTS["audio"][idx_split]
    for i in range(n_aud):
        ext = ".wav" if i % 2 == 0 else ".m4a"
        fname = next_name(ext)
        freq = (260.0 if is_dev else 520.0) + i * 25.0
        if ext == ".wav":
            _write_wav(out_dir / fname, freq, duration_s=1.0 + 0.1 * (i % 4))
        else:
            _write_m4a(out_dir / fname, freq, duration_s=1.0 + 0.1 * (i % 4))
        register(fname, "audio", f"{split}_audio_{ext.lstrip('.')}", "routine", expected_media="other")

    # 8. structured_web (.csv, .json, .html, .xml, .xlsx)
    n_str = SPLIT_COUNTS["structured_web"][idx_split]
    exts_str = (".csv", ".json", ".html", ".xml", ".xlsx")
    for i in range(n_str):
        ext = exts_str[i % len(exts_str)]
        fname = next_name(ext)
        p = out_dir / fname
        if ext == ".csv":
            with p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["id", "label", "amount"])
                w.writerow([f"{phrase_tag}{i}", f"row_{i}", f"{10 + i}.25"])
        elif ext == ".json":
            p.write_text(json.dumps({"fixture": f"{phrase_tag}{i}", "count": i, "split": split}), encoding="utf-8")
        elif ext == ".html":
            p.write_text(f"<!doctype html><html><title>{phrase_tag}{i}</title><body><p>Synthetic record {i}</p></body></html>\n", encoding="utf-8")
        elif ext == ".xml":
            p.write_text(f'<?xml version="1.0"?><record id="{phrase_tag}{i}" split="{split}"><n>{i}</n></record>\n', encoding="utf-8")
        else:
            _write_minimal_xlsx(p, "Bench", [["id", "value"], [f"{phrase_tag}{i}", str(100 + i)]])
        register(fname, "structured_web", f"{split}_struct_{ext.lstrip('.')}", USEFULNESS_TIERS[i % 3], expected_media="other")

    # 9. archive_binary (.zip, .bin, extensionless) — includes >= 3 >1 MiB files per split + 1 zero-byte file.
    n_arc = SPLIT_COUNTS["archive_binary"][idx_split]
    for i in range(n_arc):
        if i == n_arc - 1:
            fname = next_name(".bin")
            # Zero-byte edge case in dev; 1-byte stub in holdout so all 250 SHA-256 digests stay distinct.
            (out_dir / fname).write_bytes(b"" if is_dev else b"\x00")
            tpl = f"{split}_{'zero' if is_dev else 'tiny'}_byte"
        elif i < 3:
            ext = (".bin", ".zip", "")[i % 3]
            fname = next_name(ext)
            sz = (1_400_000 if is_dev else 1_550_000) + i * 180_000
            payload = rng.randbytes(sz)
            if ext == ".zip":
                with zipfile.ZipFile(out_dir / fname, "w", compression=zipfile.ZIP_STORED) as zf:
                    zf.writestr("blob.dat", payload)
            else:
                (out_dir / fname).write_bytes(payload)
            tpl = f"{split}_large_{ext.lstrip('.') or 'noext'}"
        else:
            ext = (".zip", ".bin", "")[i % 3]
            fname = next_name(ext)
            payload = rng.randbytes(4096 + i * 512)
            if ext == ".zip":
                with zipfile.ZipFile(out_dir / fname, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr(f"item_{i}.txt", payload)
            else:
                (out_dir / fname).write_bytes(payload)
            tpl = f"{split}_small_{ext.lstrip('.') or 'noext'}"
        register(fname, "archive_binary", tpl, "low_value_noise" if i == n_arc - 1 else "routine", expected_media="other")

    # 10. corrupt_edge (malformed media/doc files)
    corrupt_exts = (".jpg", ".pdf", ".mp4", ".docx", ".png")
    n_cor = SPLIT_COUNTS["corrupt_edge"][idx_split]
    for i in range(n_cor):
        ext = corrupt_exts[i % len(corrupt_exts)]
        fname = next_name(ext)
        (out_dir / fname).write_bytes(b"\xff\x00SIFT_CORRUPT_" + f"{split}_{i}_".encode("ascii") + rng.randbytes(12))
        register(
            fname,
            "corrupt_edge",
            f"{split}_corrupt_{ext.lstrip('.')}",
            "low_value_noise",
            expected_media=MEDIA_BY_EXT[ext],
            expect_corrupt=True,
        )

    return records, provenance


def _size_desc_top5(records: list[dict[str, Any]], min_bytes: int = 1_048_576) -> list[str]:
    eligible = [r for r in records if r["bytes"] >= min_bytes]
    eligible.sort(key=lambda r: (-r["bytes"], r["file_id"]))
    return [r["file_id"] for r in eligible[:5]]


def audit_leakage(work_dir: Path) -> dict[str, Any]:
    """Audit split counts, container/child symlinks, on-disk SHA-256 integrity, public100 overlap, and feature separation."""
    work = guard_work_dir(work_dir)
    corpus_root = work / "corpus"
    dev_dir = corpus_root / "dev"
    hld_dir = corpus_root / "holdout"
    dev_gt_path = work / "ground_truth_dev.json"
    hld_gt_path = work / "ground_truth_holdout.json"
    container_syms = [
        p.name for p in (corpus_root, dev_dir, hld_dir, dev_gt_path, hld_gt_path) if p.is_symlink()
    ]
    if container_syms:
        return {
            "passed": False,
            "dev_count": 0,
            "holdout_count": 0,
            "unique_sha256_total": 0,
            "overlaps": {},
            "hash_mismatches": 0,
            "symlinks_found": len(container_syms),
        }

    dev_gt = json.loads(dev_gt_path.read_text(encoding="utf-8"))
    hld_gt = json.loads(hld_gt_path.read_text(encoding="utf-8"))
    dev_recs = dev_gt["files"]
    hld_recs = hld_gt["files"]

    dev_disk = {p.name for p in dev_dir.iterdir() if p.is_file() and not p.is_symlink()}
    hld_disk = {p.name for p in hld_dir.iterdir() if p.is_file() and not p.is_symlink()}
    dev_syms = [p.name for p in dev_dir.iterdir() if p.is_symlink()]
    hld_syms = [p.name for p in hld_dir.iterdir() if p.is_symlink()]

    hash_mismatches = 0
    for cdir, recs in ((dev_dir, dev_recs), (hld_dir, hld_recs)):
        for r in recs:
            fp = cdir / r["file_id"]
            if not fp.is_file() or fp.is_symlink() or sha256_file(fp) != r["sha256"]:
                hash_mismatches += 1

    dev_shas = {r["sha256"] for r in dev_recs}
    hld_shas = {r["sha256"] for r in hld_recs}
    pub_manifest = json.loads(PUBLIC100_MANIFEST.read_text(encoding="utf-8"))
    pub_shas = {r["sha256"] for r in pub_manifest if r.get("sha256")}

    def field_set(recs: list[dict[str, Any]], key: str) -> set[str]:
        out: set[str] = set()
        for r in recs:
            v = r.get(key)
            if isinstance(v, list):
                out.update(str(x) for x in v if x is not None)
            elif v is not None:
                out.add(str(v))
        return out

    overlaps = {
        "sha_dev_holdout": len(dev_shas & hld_shas),
        "sha_public100": len((dev_shas | hld_shas) & pub_shas),
        "template_family": len(field_set(dev_recs, "template_family") & field_set(hld_recs, "template_family")),
        "query_phrases": len(field_set(dev_recs, "query_phrases") & field_set(hld_recs, "query_phrases")),
        "decoy_phrases": len(field_set(dev_recs, "decoy_phrases") & field_set(hld_recs, "decoy_phrases")),
        "expected_ocr_phrases": len(field_set(dev_recs, "expected_ocr_phrases") & field_set(hld_recs, "expected_ocr_phrases")),
        "visual_prompt": len(field_set(dev_recs, "visual_prompt") & field_set(hld_recs, "visual_prompt")),
        "captured_year": len(field_set(dev_recs, "captured_year") & field_set(hld_recs, "captured_year")),
        "gps_region": len(field_set(dev_recs, "gps_region") & field_set(hld_recs, "gps_region")),
    }
    passed = (
        len(dev_recs) == 175
        and len(hld_recs) == 75
        and len(dev_shas) == 175
        and len(hld_shas) == 75
        and len(dev_shas | hld_shas) == 250
        and dev_disk == {r["file_id"] for r in dev_recs}
        and hld_disk == {r["file_id"] for r in hld_recs}
        and not dev_syms
        and not hld_syms
        and hash_mismatches == 0
        and all(v == 0 for v in overlaps.values())
    )
    return {
        "passed": passed,
        "dev_count": len(dev_recs),
        "holdout_count": len(hld_recs),
        "unique_sha256_total": len(dev_shas | hld_shas),
        "overlaps": overlaps,
        "hash_mismatches": hash_mismatches,
        "symlinks_found": len(dev_syms) + len(hld_syms),
    }


def generate_corpus(
    work_dir: Path | str,
    dev_seed: str = "sift-bench250-dev-v1",
    holdout_salt: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate the 250-file corpus (175 dev / 75 holdout) outside Git with 0600 manifests."""
    work = guard_work_dir(work_dir)
    corpus_dir = work / "corpus"
    if corpus_dir.exists():
        if not overwrite:
            raise FileExistsError(f"Corpus already exists at {corpus_dir}; pass --overwrite to regenerate")
        import shutil
        shutil.rmtree(corpus_dir)
    ensure_private_dir(work)
    ensure_private_dir(corpus_dir)

    salt_val = holdout_salt if holdout_salt is not None else os.urandom(16).hex()
    dev_rng = _derive_rng("dev", dev_seed)
    hld_rng = _derive_rng("holdout", salt_val)

    dev_recs, dev_prov = _generate_split("dev", corpus_dir / "dev", dev_rng)
    hld_recs, hld_prov = _generate_split("holdout", corpus_dir / "holdout", hld_rng)

    dev_gt = {
        "harness_version": HARNESS_VERSION,
        "split": "dev",
        "file_count": len(dev_recs),
        "size_desc_1m_top5": _size_desc_top5(dev_recs),
        "files": dev_recs,
    }
    hld_gt = {
        "harness_version": HARNESS_VERSION,
        "split": "holdout",
        "file_count": len(hld_recs),
        "size_desc_1m_top5": _size_desc_top5(hld_recs),
        "files": hld_recs,
    }
    prov = {
        "harness_version": HARNESS_VERSION,
        "total_files": len(dev_prov) + len(hld_prov),
        "splits": {"dev": len(dev_prov), "holdout": len(hld_prov)},
        "dev_seed_id": hashlib.sha256(dev_seed.encode("utf-8")).hexdigest()[:16],
        "holdout_salt_id": hashlib.sha256(salt_val.encode("utf-8")).hexdigest()[:16],
        "contains_user_data": False,
        "files": dev_prov + hld_prov,
    }

    write_private_json(work / "ground_truth_dev.json", dev_gt)
    write_private_json(work / "ground_truth_holdout.json", hld_gt)
    write_private_json(work / "provenance.json", prov)

    leakage = audit_leakage(work)
    cat_counts = {k: {"dev": v[0], "holdout": v[1], "total": v[0] + v[1]} for k, v in SPLIT_COUNTS.items()}
    return {
        "ok": leakage["passed"],
        "harness_version": HARNESS_VERSION,
        "work_dir": str(work),
        "corpus_dir": str(corpus_dir),
        "manifests": {
            "provenance": str(work / "provenance.json"),
            "ground_truth_dev": str(work / "ground_truth_dev.json"),
            "ground_truth_holdout": str(work / "ground_truth_holdout.json"),
        },
        "counts_by_category": cat_counts,
        "leakage_audit": leakage,
    }
