"""Deterministic, 3-way (dev / validation / frozen_eval) 350-file Sift benchmark corpus generator (v2.1.0)."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import random
import shutil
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

# (dev, validation, frozen_eval) = (175, 75, 100) -> 350 distinct SHA-256 digests.
SPLIT_COUNTS: dict[str, tuple[int, int, int]] = {
    "picture": (28, 12, 16),
    "scanned_receipt_invoice": (22, 10, 14),
    "native_pdf": (22, 10, 14),
    "office_text": (26, 10, 14),
    "video": (10, 4, 6),
    "email": (18, 8, 10),
    "audio": (14, 6, 8),
    "structured_web": (18, 8, 10),
    "archive_binary": (10, 4, 4),
    "corrupt_edge": (7, 3, 4),
}

SPLITS = ("dev", "validation", "frozen_eval")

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

# Disjoint visual scenes across all 3 splits (and disjoint from tools/fixtures.py).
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
VALIDATION_VISUAL_CLASSES = (
    "glacier",
    "volcano",
    "observatory",
    "cactus",
    "skyscraper",
    "submarine",
)
EVAL_VISUAL_CLASSES = (
    "igloo",
    "pyramid",
    "tent",
    "barn",
    "rocket",
    "waterfall",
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
VALIDATION_MERCHANTS = (
    "Cobalt Stationers",
    "Tidewater Provisions",
    "Redstone Florist",
    "Silverline Apparel",
    "Clearbrook Deli",
    "Meridian Electronics",
)
EVAL_MERCHANTS = (
    "Northstar Provisions",
    "Bramble Market",
    "Granite Hardware Co.",
    "Solstice Cafe",
    "Loom & Linen",
    "Crestview Apothecary",
)

DEV_VENDORS = ("Alder Logistics", "Brightpath Consulting", "Copperleaf IT", "Fieldstone Repair")
VALIDATION_VENDORS = ("Kestrel Freight", "Linden Analytics", "Mariner HVAC", "Quarryline Design")
EVAL_VENDORS = ("Boreal Systems Ltd", "Vanguard Engineering", "Helios Lab Services", "Fjord Marine Supply")

DEV_CITIES = (
    ("Austin", 30.2672, -97.7431),
    ("Denver", 39.7392, -104.9903),
    ("Seattle", 47.6062, -122.3321),
    ("Chicago", 41.8781, -87.6298),
)
VALIDATION_CITIES = (
    ("Sydney", -33.8688, 151.2093),
    ("Tokyo", 35.6762, 139.6503),
    ("CapeTown", -33.9249, 18.4241),
)
EVAL_CITIES = (
    ("Zurich", 47.3769, 8.5417),
    ("Reykjavik", 64.1466, -21.9426),
    ("BuenosAires", -34.6037, -58.3816),
    ("Lisbon", 38.7223, -9.1393),
)

USEFULNESS_TIERS = ("high_value", "routine", "low_value_noise", "near_empty")

_FONT_CANDIDATES = {
    "sans": (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "DejaVuSans.ttf",
    ),
    "serif": (
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
        "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
        "/System/Library/Fonts/Palatino.ttc",
        "/System/Library/Fonts/Times.ttc",
    ),
    "mono": (
        "/System/Library/Fonts/Supplemental/Courier New.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Courier.ttc",
    ),
}


def _load_font_family(family: str, size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in _FONT_CANDIDATES.get(family, _FONT_CANDIDATES["sans"]):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _derive_rng(label: str, salt: str) -> random.Random:
    digest = hashlib.sha256(f"sift-bench-v2|{label}|{salt}".encode("utf-8")).digest()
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
        "igloo": ((184, 218, 246), (236, 244, 252)),
        "pyramid": ((246, 210, 156), (218, 168, 96)),
        "tent": ((172, 214, 198), (74, 122, 68)),
        "barn": ((188, 222, 248), (104, 152, 76)),
        "rocket": ((24, 34, 72), (96, 98, 106)),
        "waterfall": ((176, 216, 240), (58, 108, 82)),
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
    cx = w // 2 + dx

    if visual_class == "lighthouse":
        d.rectangle((cx - 28, horizon - 190, cx + 28, horizon + 10), fill=(242, 242, 240))
        d.rectangle((cx - 26, horizon - 135, cx + 26, horizon - 95), fill=(196, 42, 42))
        d.rectangle((cx - 26, horizon - 55, cx + 26, horizon - 15), fill=(196, 42, 42))
        d.polygon([(cx - 36, horizon - 190), (cx, horizon - 235), (cx + 36, horizon - 190)], fill=(40, 40, 40))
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
        cy = horizon - 150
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
        d.rectangle((cx - 140, horizon - 110, cx + 140, horizon), fill=(166, 162, 156))
        for tx in (cx - 150, cx + 110):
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
        d.rectangle((cx - 80, horizon - 70, cx + 80, horizon + 10), fill=(220, 224, 230))
        d.pieslice((cx - 82, horizon - 152, cx + 82, horizon + 12), 180, 360, fill=(242, 244, 248))
        d.rectangle((cx - 14, horizon - 145, cx + 14, horizon - 82), fill=(36, 42, 58))
    elif visual_class == "cactus":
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
        cy = h // 2 + 20
        d.ellipse((cx - 190, cy - 52, cx + 190, cy + 52), fill=(52, 60, 68))
        d.rectangle((cx - 34, cy - 112, cx + 34, cy - 42), fill=(62, 70, 78))
        for px in (cx - 95, cx, cx + 95):
            d.ellipse((px - 14, cy - 14, px + 14, cy + 14), fill=(252, 224, 118))
    elif visual_class == "igloo":
        d.pieslice((cx - 150, horizon - 135, cx + 150, horizon + 135), 180, 360, fill=(246, 250, 255), outline=(170, 198, 224), width=3)
        d.pieslice((cx - 42, horizon - 54, cx + 42, horizon + 54), 180, 360, fill=(84, 118, 152))
        d.rectangle((cx - 115, horizon - 55, cx + 115, horizon - 52), fill=(190, 212, 232))
    elif visual_class == "pyramid":
        d.ellipse((w - 130 + dx, 40, w - 50 + dx, 120), fill=(255, 228, 108))
        d.polygon([(cx - 175, horizon + 18), (cx, horizon - 205), (cx + 175, horizon + 18)], fill=(208, 166, 98))
        d.polygon([(cx, horizon - 205), (cx + 175, horizon + 18), (cx + 35, horizon + 18)], fill=(166, 126, 68))
    elif visual_class == "tent":
        d.polygon([(cx - 135, horizon + 16), (cx, horizon - 145), (cx + 135, horizon + 16)], fill=(214, 78, 46))
        d.polygon([(cx - 28, horizon + 16), (cx, horizon - 62), (cx + 28, horizon + 16)], fill=(54, 48, 44))
        d.line((cx, horizon - 145, cx - 165, horizon + 16), fill=(90, 90, 90), width=2)
        d.line((cx, horizon - 145, cx + 165, horizon + 16), fill=(90, 90, 90), width=2)
    elif visual_class == "barn":
        d.rectangle((cx - 130, horizon - 125, cx + 130, horizon + 15), fill=(176, 42, 38))
        d.polygon([(cx - 146, horizon - 125), (cx - 86, horizon - 185), (cx + 86, horizon - 185), (cx + 146, horizon - 125)], fill=(96, 54, 44))
        d.rectangle((cx - 42, horizon - 78, cx + 42, horizon + 15), outline=(248, 248, 244), width=5)
        d.line((cx - 42, horizon - 78, cx + 42, horizon + 15), fill=(248, 248, 244), width=4)
        d.line((cx + 42, horizon - 78, cx - 42, horizon + 15), fill=(248, 248, 244), width=4)
    elif visual_class == "rocket":
        for _ in range(28):
            sx, sy = rng.randint(12, w - 12), rng.randint(12, horizon - 24)
            d.ellipse((sx, sy, sx + 2, sy + 2), fill=(248, 246, 224))
        d.rectangle((cx - 28, horizon - 205, cx + 28, horizon - 45), fill=(238, 240, 244))
        d.polygon([(cx - 28, horizon - 205), (cx, horizon - 265), (cx + 28, horizon - 205)], fill=(208, 48, 42))
        d.polygon([(cx - 28, horizon - 90), (cx - 64, horizon - 40), (cx - 28, horizon - 45)], fill=(208, 48, 42))
        d.polygon([(cx + 28, horizon - 90), (cx + 64, horizon - 40), (cx + 28, horizon - 45)], fill=(208, 48, 42))
        d.polygon([(cx - 18, horizon - 45), (cx, horizon + 15), (cx + 18, horizon - 45)], fill=(252, 162, 42))
    elif visual_class == "waterfall":
        d.rectangle((cx - 190, horizon - 210, cx - 65, horizon + 30), fill=(98, 92, 86))
        d.rectangle((cx + 65, horizon - 210, cx + 190, horizon + 30), fill=(88, 82, 76))
        d.rectangle((cx - 65, horizon - 195, cx + 65, horizon + 25), fill=(116, 194, 238))
        for lx in range(cx - 50, cx + 52, 22):
            d.line((lx, horizon - 190, lx + rng.randint(-6, 6), horizon + 22), fill=(236, 248, 255), width=4)
        d.ellipse((cx - 135, horizon + 4, cx + 135, horizon + 60), fill=(214, 240, 252))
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


def _render_card(
    lines: list[str],
    size: tuple[int, int] = (1080, 760),
    bg: str | tuple[int, int, int] = "white",
    fg: str | tuple[int, int, int] = "black",
    font_family: str = "sans",
    font_size: int = 34,
    leading: int = 54,
    margin: tuple[int, int] = (48, 42),
) -> Image.Image:
    im = Image.new("RGB", size, bg)
    d = ImageDraw.Draw(im)
    font = _load_font_family(font_family, font_size)
    mx, my = margin
    for idx, line in enumerate(lines):
        d.text((mx, my + idx * leading), line, fill=fg, font=font)
    return im


def _render_thermal_receipt(lines: list[str], rng: random.Random) -> Image.Image:
    """Narrow cream thermal-tape receipt with monospace font and light speckle noise."""
    w, h = 620, 1020
    bg = (248, 245, 236)
    im = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(im)
    font = _load_font_family("mono", 24)
    d.rectangle((18, 18, w - 18, h - 18), outline=(212, 206, 192), width=2)
    y = 48
    for line in lines:
        d.text((38, y), line, fill=(28, 28, 30), font=font)
        y += 40
    # Subtle paper grain without corrupting characters.
    arr = np.array(im, dtype=np.int16)
    grain = np.array([rng.randint(-4, 4) for _ in range(h * w)], dtype=np.int16).reshape(h, w, 1)
    arr = np.clip(arr + grain, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _render_boxed_slip(header: str, rows: list[tuple[str, str]], rng: random.Random) -> Image.Image:
    """Boxed tabular store slip with shaded header, Georgia serif, right-aligned prices, and mild tilt."""
    w, h = 960, 820
    bg = (245, 246, 248)
    im = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(im)
    hfont = _load_font_family("serif", 36)
    bfont = _load_font_family("serif", 28)
    d.rectangle((42, 38, w - 42, 120), fill=(46, 58, 74))
    d.text((66, 60), header, fill=(248, 248, 245), font=hfont)
    d.rectangle((42, 120, w - 42, h - 54), outline=(72, 82, 96), width=3)
    y = 152
    for label, val in rows:
        d.text((70, y), label, fill=(20, 22, 26), font=bfont)
        if val:
            bbox = d.textbbox((0, 0), val, font=bfont)
            tw = bbox[2] - bbox[0]
            d.text((w - 76 - tw, y), val, fill=(20, 22, 26), font=bfont)
        d.line((64, y + 44, w - 64, y + 44), fill=(214, 218, 224), width=1)
        y += 62
    angle = rng.choice((-1.5, 1.5))
    return im.rotate(angle, expand=True, fillcolor=bg)


def _render_letterhead_invoice(title: str, vendor: str, lines: list[str]) -> Image.Image:
    """Formal bordered letterhead billing statement in Georgia serif."""
    w, h = 980, 860
    im = Image.new("RGB", (w, h), (252, 251, 248))
    d = ImageDraw.Draw(im)
    tfont = _load_font_family("serif", 40)
    sfont = _load_font_family("serif", 28)
    d.rectangle((36, 36, w - 36, h - 36), outline=(62, 68, 78), width=4)
    d.rectangle((36, 36, w - 36, 150), fill=(232, 236, 242), outline=(62, 68, 78), width=2)
    d.text((64, 58), title, fill=(24, 30, 40), font=tfont)
    d.text((64, 108), vendor, fill=(64, 70, 82), font=sfont)
    y = 198
    for line in lines:
        d.text((68, y), line, fill=(24, 24, 28), font=sfont)
        y += 58
    d.rectangle((62, h - 135, w - 62, h - 68), outline=(140, 146, 158), width=2)
    d.text((84, h - 114), "Please quote reference number with electronic remittance.", fill=(68, 74, 84), font=_load_font_family("serif", 22))
    return im


def _deg_to_dms(val: float) -> tuple[float, float, float]:
    av_ = abs(val)
    deg = int(av_)
    rem = (av_ - deg) * 60.0
    mnt = int(rem)
    sec = round((rem - mnt) * 60.0, 2)
    return (float(deg), float(mnt), sec)


def _save_jpeg_with_exif(
    im: Image.Image,
    path: Path,
    year: int,
    month: int,
    day: int,
    lat: float | None,
    lon: float | None,
    rng: random.Random,
) -> None:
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


def _write_video(
    path: Path,
    visual_class: str,
    checkpoint_token: str,
    rng: random.Random,
    *,
    is_eval: bool = False,
) -> None:
    fmt = "mov" if path.suffix.lower() == ".mov" else "mp4"
    size = (640, 360) if is_eval else (480, 360)
    slate_frames = range(14, 19) if is_eval else range(10, 15)
    with av.open(str(path), "w", format=fmt) as container:
        stream = container.add_stream("mpeg4", rate=2)
        stream.width, stream.height = size
        stream.pix_fmt = "yuv420p"
        for frame_idx in range(24):  # 12 seconds @ 2 fps so stride_ms=5000 hits at_ms > 0
            if frame_idx in slate_frames:
                if is_eval:
                    img = _render_card(
                        ["CHAPTER MARKER", checkpoint_token],
                        size=size,
                        bg=(28, 34, 46),
                        fg=(244, 238, 220),
                        font_family="serif",
                        font_size=38,
                        leading=64,
                        margin=(60, 110),
                    )
                else:
                    img = _render_card([checkpoint_token, "VIDEO CHECKPOINT"], size=size)
            else:
                img = _draw_scene(visual_class, rng, size=size)
            for pkt in stream.encode(av.VideoFrame.from_image(img)):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)


def _write_wav(path: Path, freq_hz: float, duration_s: float = 1.5, sample_rate: int = 16000, channels: int = 1) -> None:
    n_samples = int(duration_s * sample_rate)
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    if channels == 1:
        pcm = (np.sin(2.0 * np.pi * freq_hz * t) * 12000.0).astype("<i2")
    else:
        left = np.sin(2.0 * np.pi * freq_hz * t)
        right = np.sin(2.0 * np.pi * (freq_hz * 1.25) * t)
        pcm = (np.column_stack([left, right]).ravel() * 11000.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def _write_m4a(path: Path, freq_hz: float, duration_s: float = 1.5, sample_rate: int = 16000, harmonic: bool = False) -> None:
    n_samples = int(duration_s * sample_rate)
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    sig = 0.6 * np.sin(2.0 * np.pi * freq_hz * t) + (0.4 * np.sin(2.0 * np.pi * freq_hz * 1.5 * t) if harmonic else 0.0)
    if not harmonic:
        sig = np.sin(2.0 * np.pi * freq_hz * t)
    pcm = (sig * 12000.0).astype(np.int16)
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


def _write_xlsx(path: Path, sheets: list[tuple[str, list[list[str]]]]) -> None:
    """Write a valid 1- or multi-sheet OOXML .xlsx workbook using stdlib zipfile."""
    sheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for idx in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        f"{sheet_overrides}"
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb_rel_items = "".join(
        f'<Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{idx}.xml"/>'
        for idx in range(1, len(sheets) + 1)
    )
    wb_rels = f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{wb_rel_items}</Relationships>'
    sheet_tags = "".join(
        f'<sheet name="{title}" sheetId="{idx}" r:id="rId{idx}"/>'
        for idx, (title, _) in enumerate(sheets, start=1)
    )
    wb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_tags}</sheets></workbook>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", wb)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        for idx, (_, rows) in enumerate(sheets, start=1):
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
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sheet)


def _generate_dev_or_val_split(
    split: str,
    out_dir: Path,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate dev (175) or validation (75); validation intentionally shares boilerplate/layout families with dev."""
    is_dev = split == "dev"
    prefix = "d" if is_dev else "v"
    idx_split = 0 if is_dev else 1
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    seq = 0
    records: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []

    vis_classes = DEV_VISUAL_CLASSES if is_dev else VALIDATION_VISUAL_CLASSES
    merchants = DEV_MERCHANTS if is_dev else VALIDATION_MERCHANTS
    vendors = DEV_VENDORS if is_dev else VALIDATION_VENDORS
    cities = DEV_CITIES if is_dev else VALIDATION_CITIES
    year_pool = [2017, 2018, 2019, 2020] if is_dev else [2021, 2022, 2023]
    phrase_tag = "DVTOK" if is_dev else "VLTOK"
    email_domain = "example-dev.invalid" if is_dev else "example-val.invalid"

    def next_name(ext: str) -> str:
        nonlocal seq
        seq += 1
        return f"{prefix}_{seq:03d}{ext}"

    def register(
        fname: str,
        category: str,
        template_family: str,
        layout_family: str,
        scenario_family: str,
        boilerplate_signature: str,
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
        records.append({
            "file_id": fname,
            "split": split,
            "category": category,
            "ext": fpath.suffix.lower(),
            "bytes": size,
            "sha256": digest,
            "template_family": template_family,
            "layout_family": layout_family,
            "scenario_family": scenario_family,
            "boilerplate_signature": boilerplate_signature,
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
        })
        provenance.append({
            "file_id": fname,
            "split": split,
            "category": category,
            "source_type": "procedural_offline_generated",
            "license": "CC0-1.0 (synthetic benchmark fixture)",
            "contains_user_data": False,
            "template_family": template_family,
            "layout_family": layout_family,
            "scenario_family": scenario_family,
            "boilerplate_signature": boilerplate_signature,
            "sha256": digest,
            "bytes": size,
        })

    # 1. picture
    for i in range(SPLIT_COUNTS["picture"][idx_split]):
        vclass = vis_classes[i % len(vis_classes)]
        if i < 3:
            fname = next_name(".png")
            _make_noisy_large_png(out_dir / fname, rng, (1_060_000 if is_dev else 1_090_000) + i * 90_000)
            year = gps = gps_region = prompt = None
            lay, scen, bp = "layout_noise_png_620sq", "scenario_large_raster", "bp_noise_png_v1"
        else:
            ext = (".jpg", ".png", ".webp")[i % 3]
            fname = next_name(ext)
            im = _draw_scene(vclass, rng, size=(640, 480))
            year = year_pool[i % len(year_pool)] if ext == ".jpg" else None
            gps = gps_region = None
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
            lay, scen, bp = "layout_scene_640x480_flat", "scenario_outdoor_silhouette_v1", "bp_scene_flat_v1"
        register(
            fname, "picture", f"{split}_scene_{vclass}", lay, scen, bp,
            "high_value" if i % 3 == 0 else "routine",
            expected_media="photo", visual_prompt=prompt, captured_year=year, gps=gps, gps_region=gps_region,
        )

    # 2. scanned_receipt_invoice
    for i in range(SPLIT_COUNTS["scanned_receipt_invoice"][idx_split]):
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
                merchant, f"Receipt {rec_id}", f"{year_pool[i % len(year_pool)]}-0{(i % 9) + 1}-15",
                f"Subtotal USD {sub}", f"Tax USD {tax}",
            ]
            if tip > 0:
                lines.append(f"Tip USD {tip}")
            lines.extend([f"Total USD {total}", f"Paid by card USD {paid}", f"Change USD {change}"])
            card = _render_card(lines)
            if ext == ".png":
                card.save(out_dir / fname, format="PNG")
            elif ext == ".jpg":
                card.save(out_dir / fname, format="JPEG", quality=92)
            else:
                write_scanned_pdf(out_dir / fname, [card], cover_lines=[f"Scan cover {rec_id}"])
            register(
                fname, "scanned_receipt_invoice", f"{split}_receipt_{i % 3}",
                "layout_card_sans_plain", "scenario_pos_usd_receipt", "bp_pos_usd_receipt_v1",
                "high_value",
                expected_media="document" if ext == ".pdf" else "photo",
                expected_kinds=["receipt"], expected_total=str(total), expected_ocr_phrases=[rec_id],
            )
        else:
            vendor = vendors[i % len(vendors)]
            inv_id = f"{phrase_tag}INV{i + 201}"
            due = Decimal(f"{rng.randint(150, 2400)}.{rng.randint(0, 99):02d}")
            lines = [
                vendor, f"Invoice number {inv_id}", f"Bill to {vendor} Client",
                f"Date {year_pool[i % len(year_pool)]}-05-20",
                f"Amount due USD {due}", "Payment terms net 30 days",
            ]
            card = _render_card(lines)
            if ext == ".png":
                card.save(out_dir / fname, format="PNG")
            elif ext == ".jpg":
                card.save(out_dir / fname, format="JPEG", quality=92)
            else:
                write_scanned_pdf(out_dir / fname, [card], cover_lines=None)
            register(
                fname, "scanned_receipt_invoice", f"{split}_invoice_{i % 3}",
                "layout_card_sans_plain", "scenario_net30_invoice", "bp_net30_invoice_v1",
                "high_value",
                expected_media="document" if ext == ".pdf" else "photo",
                expected_kinds=["invoice"], expected_ocr_phrases=[inv_id],
            )

    # 3. native_pdf
    for i in range(SPLIT_COUNTS["native_pdf"][idx_split]):
        fname = next_name(".pdf")
        tok = f"{phrase_tag}PDF{i + 301}"
        if i % 3 == 0:
            pages = [
                [f"Commercial lease agreement ref {tok}", f"Parties: Parcel {i} Holdings and {vendors[i % len(vendors)]}", "Effective term thirty six months."],
                ["Section 8. Governing law and jurisdiction.", "Automatic renewal requires written consent thirty days prior.", "Liability limitations apply to both parties."],
            ]
            write_text_pdf(out_dir / fname, pages)
            register(fname, "native_pdf", f"{split}_pdf_legal", "layout_pdf_helvetica_50m", "scenario_commercial_lease", "bp_lease_pdf_v1", "high_value", expected_media="document", expected_kinds=["legal"], query_phrases=[tok])
        elif i % 3 == 1:
            pages = [
                [f"Operations manual edition {tok}", "Routine maintenance checklist for equipment units.", "Inspect seals and calibration logs quarterly."],
                ["Escalation notes and safety reminders.", f"Reference identifier {tok} section two."],
            ]
            write_text_pdf(out_dir / fname, pages)
            register(fname, "native_pdf", f"{split}_pdf_report", "layout_pdf_helvetica_50m", "scenario_ops_manual", "bp_ops_manual_v1", "routine", expected_media="document", query_phrases=[tok])
        else:
            pages = [[f"Monthly bulletin {tok}", "Ask a lawyer about eclipse photography tips.", "Always keep a receipt stub when mailing postcards.", "Total visitors doubled this season."]]
            write_text_pdf(out_dir / fname, pages)
            register(fname, "native_pdf", f"{split}_pdf_decoy", "layout_pdf_helvetica_50m", "scenario_monthly_bulletin_decoy", "bp_bulletin_decoy_v1", "low_value_noise", expected_media="document", decoy_phrases=[f"{phrase_tag}ABSENT{i}"], query_phrases=[tok])

    # 4. office_text
    for i in range(SPLIT_COUNTS["office_text"][idx_split]):
        ext = (".docx", ".txt", ".md")[i % 3]
        fname = next_name(ext)
        tok = f"{phrase_tag}DOC{i + 401}"
        tier = USEFULNESS_TIERS[i % len(USEFULNESS_TIERS)]
        if tier == "near_empty":
            body, expected_kinds, scen, bp = f"stub {tok}", [], "scenario_stub_note", "bp_stub_v1"
        elif tier == "low_value_noise":
            body, expected_kinds, scen, bp = f"Daily note {tok}. Remember to check total rainfall and ask a lawyer friend about tennis rules.", [], "scenario_daily_note_decoy", "bp_daily_decoy_v1"
        elif i % 4 == 0:
            body, expected_kinds, scen, bp = f"Invoice number {tok}\nBill to {vendors[i % len(vendors)]}\nAmount due USD {rng.randint(80, 950)}.00\n", ["invoice"], "scenario_net30_invoice", "bp_net30_invoice_v1"
        else:
            body, expected_kinds, scen, bp = f"Project memo {tok}\nSummary of quarterly milestones and vendor handoff checklist.\nAction owners verified.", [], "scenario_project_memo", "bp_project_memo_v1"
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
            fname, "office_text", f"{split}_office_{ext.lstrip('.')}_{tier}",
            "layout_office_flat_2x2tbl", scen, bp, tier,
            expected_media="document", expected_kinds=expected_kinds, query_phrases=[tok],
            decoy_phrases=[f"{phrase_tag}NODECOY{i}"] if i % 5 == 0 else [],
        )

    # 5. video
    for i in range(SPLIT_COUNTS["video"][idx_split]):
        ext = ".mp4" if i % 2 == 0 else ".mov"
        fname = next_name(ext)
        tok = f"{phrase_tag}VID{i + 501}"
        _write_video(out_dir / fname, vis_classes[i % len(vis_classes)], tok, rng, is_eval=False)
        register(
            fname, "video", f"{split}_video_{ext.lstrip('.')}",
            "layout_video_480x360_white_slate", "scenario_checkpoint_clip_v1", "bp_video_checkpoint_v1",
            "high_value" if i % 2 == 0 else "routine",
            expected_media="video", expected_ocr_phrases=[tok], expect_nonzero_video_ts=True,
        )

    # 6. email
    for i in range(SPLIT_COUNTS["email"][idx_split]):
        fname = next_name(".eml")
        msg = EmailMessage()
        msg["From"] = f"sender{i}@{email_domain}"
        msg["To"] = f"recipient{i}@{email_domain}"
        msg["Subject"] = f"Synthetic notice {phrase_tag}EML{i + 601}"
        msg.set_content(f"Plain body {phrase_tag}EML{i + 601} generated strictly for offline SHA benchmarking.\n")
        if i % 3 == 0:
            msg.add_attachment(f"row,val\na,{i}\n".encode("utf-8"), maintype="text", subtype="csv", filename=f"att_{i}.csv")
        (out_dir / fname).write_bytes(msg.as_bytes())
        register(
            fname, "email", f"{split}_eml_{'mime' if i % 3 == 0 else 'plain'}",
            "layout_eml_plain_csv", "scenario_notice_email_v1", "bp_eml_notice_v1",
            USEFULNESS_TIERS[i % 3], expected_media="email", expected_kinds=["email"],
            query_phrases=[f"{phrase_tag}EML{i + 601}"],
        )

    # 7. audio
    for i in range(SPLIT_COUNTS["audio"][idx_split]):
        ext = ".wav" if i % 2 == 0 else ".m4a"
        fname = next_name(ext)
        freq = (260.0 if is_dev else 620.0) + i * 25.0
        if ext == ".wav":
            _write_wav(out_dir / fname, freq, duration_s=1.0 + 0.1 * (i % 4), sample_rate=16000, channels=1)
        else:
            _write_m4a(out_dir / fname, freq, duration_s=1.0 + 0.1 * (i % 4), sample_rate=16000, harmonic=False)
        register(fname, "audio", f"{split}_audio_{ext.lstrip('.')}", "layout_audio_mono_16k", "scenario_single_sine_tone", "bp_audio_sine_v1", "routine", expected_media="other")

    # 8. structured_web
    exts_str = (".csv", ".json", ".html", ".xml", ".xlsx")
    for i in range(SPLIT_COUNTS["structured_web"][idx_split]):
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
            _write_xlsx(p, [("Bench", [["id", "value"], [f"{phrase_tag}{i}", str(100 + i)]])])
        struct_kind = "spreadsheet" if ext in (".csv", ".xlsx") else ("webpage" if ext == ".html" else "structured")
        register(
            fname, "structured_web", f"{split}_struct_{ext.lstrip('.')}",
            "layout_struct_flat_v1", "scenario_flat_tabular_v1", "bp_struct_flat_v1",
            USEFULNESS_TIERS[i % 3], expected_media="document", expected_kinds=[struct_kind],
            query_phrases=[f"{phrase_tag}{i}"],
        )

    # 9. archive_binary
    n_arc = SPLIT_COUNTS["archive_binary"][idx_split]
    for i in range(n_arc):
        arc_member = None
        if i == n_arc - 1:
            fname = next_name(".bin")
            (out_dir / fname).write_bytes(b"" if is_dev else b"\x00")
            tpl = f"{split}_{'zero' if is_dev else 'tiny'}_byte"
            arc_media = "other"
        elif i < 3:
            ext = (".bin", ".zip", "")[i % 3]
            fname = next_name(ext)
            payload = rng.randbytes((1_400_000 if is_dev else 1_550_000) + i * 180_000)
            if ext == ".zip":
                arc_member = f"{prefix}_blob_{i}.dat"
                with zipfile.ZipFile(out_dir / fname, "w", compression=zipfile.ZIP_STORED) as zf:
                    zf.writestr(arc_member, payload)
                arc_media = "archive"
            else:
                (out_dir / fname).write_bytes(payload)
                arc_media = "other"
            tpl = f"{split}_large_{ext.lstrip('.') or 'noext'}"
        else:
            ext = (".zip", ".bin", "")[i % 3]
            fname = next_name(ext)
            payload = rng.randbytes(4096 + i * 512)
            if ext == ".zip":
                arc_member = f"{prefix}_item_{i}.txt"
                with zipfile.ZipFile(out_dir / fname, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr(arc_member, payload)
                arc_media = "archive"
            else:
                (out_dir / fname).write_bytes(payload)
                arc_media = "other"
            tpl = f"{split}_small_{ext.lstrip('.') or 'noext'}"
        register(
            fname, "archive_binary", tpl, "layout_archive_flat_blob",
            "scenario_binary_archive_v1", "bp_archive_blob_v1",
            "low_value_noise" if i == n_arc - 1 else "routine",
            expected_media=arc_media,
            expected_kinds=["archive"] if arc_media == "archive" else [],
            query_phrases=[arc_member] if arc_member else [],
        )

    # 10. corrupt_edge
    corrupt_exts = (".jpg", ".pdf", ".mp4", ".docx", ".png")
    for i in range(SPLIT_COUNTS["corrupt_edge"][idx_split]):
        ext = corrupt_exts[i % len(corrupt_exts)]
        fname = next_name(ext)
        (out_dir / fname).write_bytes(b"\xff\x00SIFT_CORRUPT_" + f"{split}_{i}_".encode("ascii") + rng.randbytes(12))
        register(fname, "corrupt_edge", f"{split}_corrupt_{ext.lstrip('.')}", "layout_corrupt_marker_v1", "scenario_corrupt_marker_v1", "bp_corrupt_marker_v1", "low_value_noise", expected_media=MEDIA_BY_EXT[ext], expect_corrupt=True)

    return records, provenance


def _generate_frozen_eval_split(
    out_dir: Path,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate frozen_eval (100 files) with strictly disjoint layouts, typography, scenarios, wording, and corrupt bytes."""
    split = "frozen_eval"
    prefix = "e"
    idx_split = 2
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    seq = 0
    records: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []

    phrase_tag = "EVTOK"
    email_domain = "example-eval.invalid"
    year_pool = [2024, 2025, 2026]

    def next_name(ext: str) -> str:
        nonlocal seq
        seq += 1
        return f"{prefix}_{seq:03d}{ext}"

    def register(
        fname: str,
        category: str,
        template_family: str,
        layout_family: str,
        scenario_family: str,
        boilerplate_signature: str,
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
        records.append({
            "file_id": fname,
            "split": split,
            "category": category,
            "ext": fpath.suffix.lower(),
            "bytes": size,
            "sha256": digest,
            "template_family": template_family,
            "layout_family": layout_family,
            "scenario_family": scenario_family,
            "boilerplate_signature": boilerplate_signature,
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
        })
        provenance.append({
            "file_id": fname,
            "split": split,
            "category": category,
            "source_type": "procedural_offline_generated",
            "license": "CC0-1.0 (synthetic frozen_eval fixture)",
            "contains_user_data": False,
            "template_family": template_family,
            "layout_family": layout_family,
            "scenario_family": scenario_family,
            "boilerplate_signature": boilerplate_signature,
            "sha256": digest,
            "bytes": size,
        })

    # 1. picture (16 files) — varied canvas geometry + distinct EVAL_VISUAL_CLASSES + Europe/South America GPS.
    for i in range(SPLIT_COUNTS["picture"][idx_split]):
        vclass = EVAL_VISUAL_CLASSES[i % len(EVAL_VISUAL_CLASSES)]
        if i < 3:
            fname = next_name(".png")
            _make_noisy_large_png(out_dir / fname, rng, 1_180_000 + i * 110_000)
            year = gps = gps_region = prompt = None
            lay, scen, bp = "eval_layout_noise_png_wide", "eval_scenario_large_entropy_png", "eval_bp_noise_png_v2"
        else:
            ext = (".jpg", ".png", ".webp")[i % 3]
            fname = next_name(ext)
            canvas = (720, 480) if i % 2 == 0 else (600, 600)
            im = _draw_scene(vclass, rng, size=canvas)
            year = year_pool[i % len(year_pool)] if ext == ".jpg" else None
            gps = gps_region = None
            if ext == ".jpg":
                if i % 2 == 0:
                    cname, lat, lon = EVAL_CITIES[i % len(EVAL_CITIES)]
                    gps = [round(lat + rng.uniform(-0.02, 0.02), 5), round(lon + rng.uniform(-0.02, 0.02), 5)]
                    gps_region = f"{split}:{cname}"
                _save_jpeg_with_exif(im, out_dir / fname, year, rng.randint(1, 12), rng.randint(1, 28), gps[0] if gps else None, gps[1] if gps else None, rng)
            elif ext == ".png":
                im.save(out_dir / fname, format="PNG")
            else:
                im.save(out_dir / fname, format="WEBP", quality=85)
            prompt = f"a photo of a {vclass}"
            lay = f"eval_layout_scene_{canvas[0]}x{canvas[1]}"
            scen = "eval_scenario_alt_geometry_scene"
            bp = "eval_bp_scene_v2"
        register(
            fname, "picture", f"eval_scene_{vclass}", lay, scen, bp,
            "high_value" if i % 3 == 0 else "routine",
            expected_media="photo", visual_prompt=prompt, captured_year=year, gps=gps, gps_region=gps_region,
        )

    # 2. scanned_receipt_invoice (14 files: 10 receipts alternating thermal tape & boxed serif slip, 4 letterhead statements)
    for i in range(SPLIT_COUNTS["scanned_receipt_invoice"][idx_split]):
        is_invoice = i >= 10
        ext = (".png", ".jpg", ".pdf")[i % 3]
        fname = next_name(ext)
        if not is_invoice:
            merchant = EVAL_MERCHANTS[i % len(EVAL_MERCHANTS)]
            item1 = Decimal(f"{rng.randint(8, 70)}.{rng.randint(0, 99):02d}")
            item2 = Decimal(f"{rng.randint(5, 55)}.{rng.randint(0, 99):02d}")
            sub = (item1 + item2).quantize(Decimal("0.01"))
            tax = (sub * Decimal("0.075")).quantize(Decimal("0.01"))
            total = (sub + tax).quantize(Decimal("0.01"))
            rec_id = f"{phrase_tag}CHK{i + 101}"
            if i % 2 == 0:
                # Thermal-tape narrow cream layout with Courier New monospace
                lines = [
                    merchant.upper(),
                    "--------------------------------",
                    f"CHECK #{rec_id}   {year_pool[i % len(year_pool)]}-11-0{i % 9 + 1}",
                    "--------------------------------",
                    f"SKU-104  ASSORTED GOODS  ${item1:>6}",
                    f"SKU-219  SUPPLY PACK     ${item2:>6}",
                    "--------------------------------",
                    f"SUB-TOTAL                ${sub:>6}",
                    f"SALES TAX (7.5%)         ${tax:>6}",
                    f"GRAND TOTAL              ${total:>6}",
                    "--------------------------------",
                    f"VISA ENDING 4242 PAID    ${total:>6}",
                    "THANK YOU FOR VISITING",
                ]
                img = _render_thermal_receipt(lines, rng)
                lay, scen, bp = "eval_layout_thermal_mono_cream", "eval_scenario_thermal_tape_purchase", "eval_bp_thermal_grand_total_v2"
            else:
                # Boxed tabular Georgia serif slip with mild rotation
                rows = [
                    (f"Store Slip {rec_id}", f"{year_pool[i % len(year_pool)]}-08-14"),
                    ("Goods Line A", f"{item1} USD"),
                    ("Goods Line B", f"{item2} USD"),
                    ("NET MERCHANDISE", f"{sub} USD"),
                    ("STATE LEVY", f"{tax} USD"),
                    ("AMOUNT CHARGED", f"{total} USD"),
                    ("TENDERED DEBIT", f"{total} USD"),
                ]
                img = _render_boxed_slip(merchant, rows, rng)
                lay, scen, bp = "eval_layout_boxed_serif_rotated", "eval_scenario_department_slip_purchase", "eval_bp_boxed_amount_charged_v2"
            if ext == ".png":
                img.save(out_dir / fname, format="PNG")
            elif ext == ".jpg":
                img.save(out_dir / fname, format="JPEG", quality=90)
            else:
                write_scanned_pdf(out_dir / fname, [img], cover_lines=[f"Archive scan index {rec_id}"], base_font="Courier")
            register(
                fname, "scanned_receipt_invoice", f"eval_receipt_style_{i % 2}", lay, scen, bp,
                "high_value",
                expected_media="document" if ext == ".pdf" else "photo",
                expected_kinds=["receipt"], expected_total=str(total), expected_ocr_phrases=[rec_id],
            )
        else:
            vendor = EVAL_VENDORS[i % len(EVAL_VENDORS)]
            inv_id = f"{phrase_tag}STM{i + 201}"
            bal = Decimal(f"{rng.randint(320, 4200)}.{rng.randint(0, 99):02d}")
            lines = [
                f"REF # {inv_id}",
                f"ACCOUNT HOLDER: {EVAL_MERCHANTS[i % len(EVAL_MERCHANTS)]}",
                f"ISSUED: {year_pool[i % len(year_pool)]}-09-02",
                "PAYABLE WITHIN 45 DAYS",
                f"BALANCE DUE: ${bal:,.2f}",
                "REMITTANCE ADVICE — NON-RECEIPT STATEMENT",
            ]
            img = _render_letterhead_invoice("STATEMENT OF CHARGES", vendor, lines)
            if ext == ".png":
                img.save(out_dir / fname, format="PNG")
            elif ext == ".jpg":
                img.save(out_dir / fname, format="JPEG", quality=91)
            else:
                write_scanned_pdf(out_dir / fname, [img], cover_lines=None, base_font="Times-Roman")
            register(
                fname, "scanned_receipt_invoice", f"eval_statement_{i % 2}",
                "eval_layout_letterhead_serif_box", "eval_scenario_net45_statement", "eval_bp_statement_of_charges_v2",
                "high_value",
                expected_media="document" if ext == ".pdf" else "photo",
                expected_kinds=["invoice"], expected_ocr_phrases=[inv_id],
            )

    # 3. native_pdf (14 files: Times-Roman / Courier, varied margins & sizes)
    for i in range(SPLIT_COUNTS["native_pdf"][idx_split]):
        fname = next_name(".pdf")
        tok = f"{phrase_tag}DOCPDF{i + 301}"
        if i % 3 == 0:
            # Legal instrument: Mutual NDA / MSA / Software License
            title = ("MUTUAL NON-DISCLOSURE AGREEMENT", "MASTER SERVICES AGREEMENT", "ENTERPRISE SOFTWARE LICENSE")[(i // 3) % 3]
            pages = [
                [
                    title,
                    f"Instrument Ref: {tok}",
                    f"WHEREAS {EVAL_VENDORS[i % len(EVAL_VENDORS)]} and {EVAL_MERCHANTS[i % len(EVAL_MERCHANTS)]} enter this covenant;",
                ],
                [
                    "ARTICLE IV - CONFIDENTIALITY & INDEMNIFICATION",
                    "Disputes shall be resolved by BINDING ARBITRATION under applicable statute.",
                    "TERMINATION FOR CAUSE requires fourteen days written notice to cure.",
                ],
            ]
            write_text_pdf(out_dir / fname, pages, font_size=11, base_font="Times-Roman", margin_x=64, start_y=724, leading=20)
            register(fname, "native_pdf", f"eval_pdf_legal_{(i // 3) % 3}", "eval_layout_pdf_times_64m", "eval_scenario_nda_msa_license", "eval_bp_nda_msa_v2", "high_value", expected_media="document", expected_kinds=["legal"], query_phrases=[tok])
        elif i % 3 == 1:
            # Field inspection log (Courier) or technical research abstract (Times-Roman)
            if (i // 3) % 2 == 0:
                pages = [
                    [f"FIELD INSPECTION TELEMETRY  [{tok}]", "SENSOR    READING   STATUS"],
                    ["VALVE-A1  42.8 PSI  NOMINAL", "VALVE-B2  39.1 PSI  NOMINAL", "NO FURTHER ACTION REQUIRED."],
                ]
                write_text_pdf(out_dir / fname, pages, font_size=10, base_font="Courier", margin_x=42, start_y=750, leading=16)
                lay, bp = "eval_layout_pdf_courier_42m", "eval_bp_field_telemetry_v2"
            else:
                pages = [
                    [f"Abstract: Acoustic Attenuation Studies ({tok})", "Methods: Dual-tone sine sweeps recorded across three chambers."],
                    ["Observations: Damping remained linear above 800 Hz.", "Conclusions: Enclosures met baseline tolerances."],
                ]
                write_text_pdf(out_dir / fname, pages, font_size=12, base_font="Times-Roman", margin_x=72, start_y=710, leading=22)
                lay, bp = "eval_layout_pdf_times_72m", "eval_bp_research_abstract_v2"
            register(fname, "native_pdf", f"eval_pdf_tech_{(i // 3) % 2}", lay, "eval_scenario_field_inspection_abstract", bp, "routine", expected_media="document", query_phrases=[tok])
        else:
            # Narrative hard decoys mentioning dollars/contract/lawyer casually
            variant = (i // 3) % 3
            if variant == 0:
                text = [f"Bistro Review Blog - {tok}", "We paid $48.50 for dinner and left delighted.", "The sourdough crust alone justified the evening."]
            elif variant == 1:
                text = [f"Courtroom Drama Synopsis - {tok}", "In Act III the judge dismissed the contract dispute.", "The attorney delivers a memorable closing monologue."]
            else:
                text = [f"Personal Budget Essay - {tok}", "Tracking every billing cycle reduced impulse spending.", "Small subscription audits add up over twelve months."]
            write_text_pdf(out_dir / fname, [text], font_size=11, base_font="Times-Roman", margin_x=58, start_y=730, leading=19)
            register(fname, "native_pdf", f"eval_pdf_decoy_{variant}", "eval_layout_pdf_times_58m", "eval_scenario_narrative_hard_decoy", "eval_bp_narrative_decoy_v2", "low_value_noise", expected_media="document", decoy_phrases=[f"{phrase_tag}ABSENT{i}"], query_phrases=[tok])

    # 4. office_text (14 files: YAML-frontmatter md, meeting minutes txt, 3-col docx report, billing notice)
    for i in range(SPLIT_COUNTS["office_text"][idx_split]):
        ext = (".md", ".txt", ".docx")[i % 3]
        fname = next_name(ext)
        tok = f"{phrase_tag}OFC{i + 401}"
        tier = USEFULNESS_TIERS[i % len(USEFULNESS_TIERS)]
        if tier == "near_empty":
            body, expected_kinds, scen, bp = f"---\nid: {tok}\n---\nempty\n", [], "eval_scenario_frontmatter_stub", "eval_bp_yaml_stub_v2"
        elif tier == "low_value_noise":
            body, expected_kinds, scen, bp = f"Weekend reflection {tok}. Paid $14.00 for coffee while reading about a court ruling on zoning.", [], "eval_scenario_journal_hard_decoy", "eval_bp_journal_decoy_v2"
        elif i % 4 == 0:
            amt = rng.randint(180, 1450)
            body = (
                f"BILLING STATEMENT\nREMITTANCE REF: {tok}\n"
                f"ISSUER: {EVAL_VENDORS[i % len(EVAL_VENDORS)]}\n"
                f"BALANCE PAYABLE: ${amt:,.2f}\nPAYABLE WITHIN 45 DAYS\n"
            )
            expected_kinds, scen, bp = ["invoice"], "eval_scenario_net45_statement", "eval_bp_billing_statement_v2"
        elif ext == ".md":
            body = f"---\nrunbook: {tok}\nstatus: draft\n---\n# Deployment Checklist\n- Verify backup checksums\n- Rotate temporary tokens\n"
            expected_kinds, scen, bp = [], "eval_scenario_yaml_runbook", "eval_bp_yaml_runbook_v2"
        else:
            body = f"MEETING MINUTES ({tok})\nAttendees: Ops Team, QA Lead\nAction Items:\n1. Audit calibration records by Friday.\n"
            expected_kinds, scen, bp = [], "eval_scenario_meeting_minutes", "eval_bp_meeting_minutes_v2"

        if ext == ".docx":
            doc = Document()
            doc.add_heading(f"Section Report {tok}", level=1)
            doc.add_paragraph(body)
            if tier != "near_empty":
                tbl = doc.add_table(rows=2, cols=3)
                for col_i, htxt in enumerate(("Code", "Owner", "State")):
                    tbl.cell(0, col_i).text = htxt
                for col_i, vtxt in enumerate((tok, "Ops", "Logged")):
                    tbl.cell(1, col_i).text = vtxt
            doc.save(out_dir / fname)
            lay = "eval_layout_docx_heading_only" if tier == "near_empty" else "eval_layout_docx_heading_3coltbl"
        elif ext == ".md":
            (out_dir / fname).write_text(body, encoding="utf-8")
            lay = "eval_layout_md_yaml_frontmatter"
        else:
            (out_dir / fname).write_text(body, encoding="utf-8")
            lay = "eval_layout_txt_minutes"

        register(
            fname, "office_text", f"eval_office_{ext.lstrip('.')}_{tier}", lay, scen, bp, tier,
            expected_media="document", expected_kinds=expected_kinds, query_phrases=[tok],
            decoy_phrases=[f"{phrase_tag}NODECOY{i}"] if i % 4 == 1 else [],
        )

    # 5. video (6 files: 640x360 dark slate cream text CHAPTER MARKER)
    for i in range(SPLIT_COUNTS["video"][idx_split]):
        ext = ".mp4" if i % 2 == 0 else ".mov"
        fname = next_name(ext)
        tok = f"{phrase_tag}CHM{i + 501}"
        _write_video(out_dir / fname, EVAL_VISUAL_CLASSES[i % len(EVAL_VISUAL_CLASSES)], tok, rng, is_eval=True)
        register(
            fname, "video", f"eval_video_{ext.lstrip('.')}",
            "eval_layout_video_640x360_dark_slate", "eval_scenario_chapter_marker_clip", "eval_bp_chapter_marker_v2",
            "high_value" if i % 2 == 0 else "routine",
            expected_media="video", expected_ocr_phrases=[tok], expect_nonzero_video_ts=True,
        )

    # 6. email (10 files: threaded headers, multipart/alternative HTML+plain, JSON/PDF-stub attachment)
    for i in range(SPLIT_COUNTS["email"][idx_split]):
        fname = next_name(".eml")
        msg = EmailMessage()
        msg["From"] = f"ops-{i}@{email_domain}"
        msg["To"] = f"team-{i}@{email_domain}"
        msg["Subject"] = f"Re: Thread digest {phrase_tag}THR{i + 601}"
        msg["In-Reply-To"] = f"<root-{i}@{email_domain}>"
        msg["References"] = f"<root-{i}@{email_domain}>"
        msg.set_content(f"Threaded plain text {phrase_tag}THR{i + 601}.\n")
        msg.add_alternative(f"<html><body><p>Threaded HTML <b>{phrase_tag}THR{i + 601}</b>.</p></body></html>", subtype="html")
        if i % 2 == 0:
            msg.add_attachment(json.dumps({"ref": f"{phrase_tag}{i}"}).encode("utf-8"), maintype="application", subtype="json", filename=f"meta_{i}.json")
        (out_dir / fname).write_bytes(msg.as_bytes())
        register(
            fname, "email", f"eval_eml_{'json_att' if i % 2 == 0 else 'alt'}",
            "eval_layout_eml_threaded_alt", "eval_scenario_threaded_reply_email", "eval_bp_eml_threaded_v2",
            USEFULNESS_TIERS[i % 3], expected_media="email", expected_kinds=["email"],
            query_phrases=[f"{phrase_tag}THR{i + 601}"],
        )

    # 7. audio (8 files: stereo 22.05 kHz WAV / dual-tone harmonic M4A, 820..995 Hz)
    for i in range(SPLIT_COUNTS["audio"][idx_split]):
        ext = ".wav" if i % 2 == 0 else ".m4a"
        fname = next_name(ext)
        freq = 820.0 + i * 25.0
        if ext == ".wav":
            _write_wav(out_dir / fname, freq, duration_s=1.2 + 0.1 * (i % 3), sample_rate=22050, channels=2)
        else:
            _write_m4a(out_dir / fname, freq, duration_s=1.2 + 0.1 * (i % 3), sample_rate=22050, harmonic=True)
        register(fname, "audio", f"eval_audio_{ext.lstrip('.')}", "eval_layout_audio_22k_stereo_harm", "eval_scenario_dual_harmonic_tone", "eval_bp_audio_harmonic_v2", "routine", expected_media="other")

    # 8. structured_web (10 files: semicolon csv, nested json, article html, namespaced xml, 2-sheet xlsx)
    exts_str = (".csv", ".json", ".html", ".xml", ".xlsx")
    for i in range(SPLIT_COUNTS["structured_web"][idx_split]):
        ext = exts_str[i % len(exts_str)]
        fname = next_name(ext)
        p = out_dir / fname
        if ext == ".csv":
            with p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(["code", "region", "metric"])
                w.writerow([f"{phrase_tag}{i}", "eu", f"{100 + i}.75"])
        elif ext == ".json":
            p.write_text(json.dumps({"meta": {"split": split, "seq": i}, "items": [{"id": f"{phrase_tag}{i}", "ok": True}]}), encoding="utf-8")
        elif ext == ".html":
            p.write_text(f"<!doctype html><html><body><article><h1>{phrase_tag}{i}</h1><section>Eval entry {i}</section></article></body></html>\n", encoding="utf-8")
        elif ext == ".xml":
            p.write_text(f'<?xml version="1.0"?><ev:bundle xmlns:ev="urn:eval:v2"><ev:entry id="{phrase_tag}{i}"/></ev:bundle>\n', encoding="utf-8")
        else:
            _write_xlsx(p, [
                ("Summary", [["k", "v"], [f"{phrase_tag}{i}", str(i)]]),
                ("Details", [["item", "qty"], [f"SKU-{i}", str(i + 1)]]),
            ])
        struct_kind = "spreadsheet" if ext in (".csv", ".xlsx") else ("webpage" if ext == ".html" else "structured")
        register(
            fname, "structured_web", f"eval_struct_{ext.lstrip('.')}",
            "eval_layout_struct_nested_v2", "eval_scenario_nested_structured_v2", "eval_bp_struct_nested_v2",
            USEFULNESS_TIERS[i % 3], expected_media="document", expected_kinds=[struct_kind],
            query_phrases=[f"{phrase_tag}{i}"],
        )

    # 9. archive_binary (4 files: 3 >1 MiB + 1 2-byte stub)
    for i in range(SPLIT_COUNTS["archive_binary"][idx_split]):
        arc_member = None
        if i == 3:
            fname = next_name(".bin")
            (out_dir / fname).write_bytes(b"\x00\x01")
            tpl = "eval_two_byte_stub"
            arc_media = "other"
        else:
            ext = (".bin", ".zip", "")[i]
            fname = next_name(ext)
            payload = rng.randbytes(1_700_000 + i * 210_000)
            if ext == ".zip":
                arc_member = f"e_arc_{i}.raw"
                with zipfile.ZipFile(out_dir / fname, "w", compression=zipfile.ZIP_STORED) as zf:
                    zf.writestr(f"nested/dir/{arc_member}", payload)
                arc_media = "archive"
            else:
                (out_dir / fname).write_bytes(payload)
                arc_media = "other"
            tpl = f"eval_large_{ext.lstrip('.') or 'noext'}"
        register(
            fname, "archive_binary", tpl, "eval_layout_archive_nested_dir",
            "eval_scenario_nested_binary_eval", "eval_bp_archive_nested_v2",
            "low_value_noise" if i == 3 else "routine",
            expected_media=arc_media,
            expected_kinds=["archive"] if arc_media == "archive" else [],
            query_phrases=[arc_member] if arc_member else [],
        )

    # 10. corrupt_edge (4 files: realistic truncated container headers, zero SIFT_CORRUPT_ marker)
    corrupt_specs = (
        (".jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00truncated_jpeg_scan"),
        (".pdf", b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n2 0 obj\n<< /Type /Broken"),
        (".mp4", b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2truncated_moov_box"),
        (".docx", b"PK\x03\x04\x14\x00\x00\x00\x08\x00broken_ooxml_central_directory"),
    )
    for i, (ext, header) in enumerate(corrupt_specs):
        fname = next_name(ext)
        (out_dir / fname).write_bytes(header + rng.randbytes(16))
        register(fname, "corrupt_edge", f"eval_corrupt_{ext.lstrip('.')}", "eval_layout_truncated_header", "eval_scenario_realistic_truncation", "eval_bp_truncated_hdr_v2", "low_value_noise", expected_media=MEDIA_BY_EXT[ext], expect_corrupt=True)

    return records, provenance


def _size_desc_top5(records: list[dict[str, Any]], min_bytes: int = 1_048_576) -> list[str]:
    eligible = [r for r in records if r["bytes"] >= min_bytes]
    eligible.sort(key=lambda r: (-r["bytes"], r["file_id"]))
    return [r["file_id"] for r in eligible[:5]]


def _corpus_tree_sha256(eval_recs: list[dict[str, Any]]) -> str:
    pairs = sorted([r["file_id"], r["sha256"]] for r in eval_recs)
    return hashlib.sha256(json.dumps(pairs, separators=(",", ":")).encode("utf-8")).hexdigest()


def _disk_tree_sha256(eval_dir: Path) -> str:
    pairs = sorted(
        [p.name, sha256_file(p)]
        for p in eval_dir.iterdir()
        if p.is_file() and not p.is_symlink()
    )
    return hashlib.sha256(json.dumps(pairs, separators=(",", ":")).encode("utf-8")).hexdigest()


def _field_set(recs: list[dict[str, Any]], key: str) -> set[str]:
    out: set[str] = set()
    for r in recs:
        v = r.get(key)
        if isinstance(v, list):
            out.update(str(x) for x in v if x is not None)
        elif v is not None:
            out.add(str(v))
    return out


def audit_leakage(work_dir: Path) -> dict[str, Any]:
    """Audit 3-way split counts, symlinks, on-disk SHA-256, freeze lock, structural separation, and validation sharing."""
    work = guard_work_dir(work_dir)
    corpus_root = work / "corpus"
    split_dirs = {sp: corpus_root / sp for sp in SPLITS}
    gt_paths = {sp: work / f"ground_truth_{sp}.json" for sp in SPLITS}
    lock_path = work / "frozen_eval_lock.json"

    check_paths = [corpus_root, *split_dirs.values(), *gt_paths.values(), lock_path]
    container_syms = [p.name for p in check_paths if p.is_symlink()]
    if container_syms:
        return {
            "passed": False,
            "dev_count": 0,
            "validation_count": 0,
            "frozen_eval_count": 0,
            "unique_sha256_total": 0,
            "overlaps": {},
            "validation_shared_with_dev": {},
            "frozen_eval_lock_valid": False,
            "hash_mismatches": 0,
            "symlinks_found": len(container_syms),
        }

    gts = {sp: json.loads(gt_paths[sp].read_text(encoding="utf-8")) for sp in SPLITS}
    recs = {sp: gts[sp]["files"] for sp in SPLITS}
    disks = {sp: {p.name for p in split_dirs[sp].iterdir() if p.is_file() and not p.is_symlink()} for sp in SPLITS}
    syms = {sp: [p.name for p in split_dirs[sp].iterdir() if p.is_symlink()] for sp in SPLITS}
    unexpected = {sp: [p.name for p in split_dirs[sp].iterdir() if not p.is_symlink() and not p.is_file()] for sp in SPLITS}
    symlinks_found = sum(len(v) for v in syms.values())
    unexpected_entries_found = sum(len(v) for v in unexpected.values())

    hash_mismatches = 0
    for sp in SPLITS:
        for r in recs[sp]:
            fp = split_dirs[sp] / r["file_id"]
            if not fp.is_file() or fp.is_symlink() or sha256_file(fp) != r["sha256"]:
                hash_mismatches += 1

    # Verify frozen_eval_lock.json integrity.
    lock_valid = False
    lock_tree_sha = None
    if lock_path.is_file():
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        actual_manifest_sha = sha256_file(gt_paths["frozen_eval"])
        actual_tree_sha = _disk_tree_sha256(split_dirs["frozen_eval"])
        lock_tree_sha = lock.get("corpus_tree_sha256")
        lock_valid = (
            lock.get("manifest_sha256") == actual_manifest_sha
            and lock.get("corpus_tree_sha256") == actual_tree_sha
            and lock.get("corpus_tree_sha256") == _corpus_tree_sha256(recs["frozen_eval"])
            and lock.get("file_count") == 100
        )

    shas = {sp: {r["sha256"] for r in recs[sp]} for sp in SPLITS}
    all_shas = shas["dev"] | shas["validation"] | shas["frozen_eval"]
    pub_manifest = json.loads(PUBLIC100_MANIFEST.read_text(encoding="utf-8"))
    pub_shas = {r["sha256"] for r in pub_manifest if r.get("sha256")}

    dev_val = recs["dev"] + recs["validation"]
    ev = recs["frozen_eval"]

    def all_pairs_overlap(key: str) -> int:
        s_d = _field_set(recs["dev"], key)
        s_v = _field_set(recs["validation"], key)
        s_e = _field_set(recs["frozen_eval"], key)
        return len(s_d & s_v) + len(s_d & s_e) + len(s_v & s_e)

    overlaps = {
        "sha_dev_validation": len(shas["dev"] & shas["validation"]),
        "sha_dev_frozen_eval": len(shas["dev"] & shas["frozen_eval"]),
        "sha_validation_frozen_eval": len(shas["validation"] & shas["frozen_eval"]),
        "sha_public100": len(all_shas & pub_shas),
        "template_family_all_pairs": all_pairs_overlap("template_family"),
        "frozen_eval_vs_dev_val_layout_family": len(_field_set(ev, "layout_family") & _field_set(dev_val, "layout_family")),
        "frozen_eval_vs_dev_val_scenario_family": len(_field_set(ev, "scenario_family") & _field_set(dev_val, "scenario_family")),
        "frozen_eval_vs_dev_val_boilerplate_signature": len(_field_set(ev, "boilerplate_signature") & _field_set(dev_val, "boilerplate_signature")),
        "query_phrases_all_pairs": all_pairs_overlap("query_phrases"),
        "decoy_phrases_all_pairs": all_pairs_overlap("decoy_phrases"),
        "expected_ocr_phrases_all_pairs": all_pairs_overlap("expected_ocr_phrases"),
        "visual_prompt_all_pairs": all_pairs_overlap("visual_prompt"),
        "captured_year_all_pairs": all_pairs_overlap("captured_year"),
        "gps_region_all_pairs": all_pairs_overlap("gps_region"),
    }

    # Informational honesty metric: validation intentionally shares boilerplate/layout templates with dev.
    validation_shared_with_dev = {
        "layout_family": len(_field_set(recs["dev"], "layout_family") & _field_set(recs["validation"], "layout_family")),
        "scenario_family": len(_field_set(recs["dev"], "scenario_family") & _field_set(recs["validation"], "scenario_family")),
        "boilerplate_signature": len(_field_set(recs["dev"], "boilerplate_signature") & _field_set(recs["validation"], "boilerplate_signature")),
    }

    passed = (
        len(recs["dev"]) == 175
        and len(recs["validation"]) == 75
        and len(recs["frozen_eval"]) == 100
        and len(shas["dev"]) == 175
        and len(shas["validation"]) == 75
        and len(shas["frozen_eval"]) == 100
        and len(all_shas) == 350
        and all(disks[sp] == {r["file_id"] for r in recs[sp]} for sp in SPLITS)
        and symlinks_found == 0
        and unexpected_entries_found == 0
        and hash_mismatches == 0
        and lock_valid
        and all(v == 0 for v in overlaps.values())
    )
    return {
        "passed": passed,
        "dev_count": len(recs["dev"]),
        "validation_count": len(recs["validation"]),
        "frozen_eval_count": len(recs["frozen_eval"]),
        "unique_sha256_total": len(all_shas),
        "frozen_eval_lock_valid": lock_valid,
        "frozen_eval_lock_sha256": lock_tree_sha,
        "overlaps": overlaps,
        "validation_shared_with_dev": validation_shared_with_dev,
        "hash_mismatches": hash_mismatches,
        "symlinks_found": symlinks_found,
        "unexpected_entries_found": unexpected_entries_found,
    }


def generate_corpus(
    work_dir: Path | str,
    dev_seed: str = "sift-bench-v2-dev",
    validation_salt: str | None = None,
    eval_salt: str | None = None,
    overwrite: bool = False,
    force_unfreeze_eval: bool = False,
) -> dict[str, Any]:
    """Generate the 350-file corpus (175 dev / 75 validation / 100 frozen_eval) with freeze-lock protection."""
    if force_unfreeze_eval and not overwrite:
        raise ValueError("--force-unfreeze-eval requires --overwrite")
    work = guard_work_dir(work_dir)
    corpus_dir = work / "corpus"
    lock_path = work / "frozen_eval_lock.json"
    eval_dir = corpus_dir / "frozen_eval"
    eval_gt_path = work / "ground_truth_frozen_eval.json"

    any_frozen = any(p.exists() or p.is_symlink() for p in (lock_path, eval_dir, eval_gt_path))
    has_frozen = lock_path.is_file() and eval_dir.is_dir() and eval_gt_path.is_file()
    if any_frozen and not has_frozen and not force_unfreeze_eval:
        raise RuntimeError(
            "Incomplete or damaged frozen_eval state detected; refusing to overwrite without --force-unfreeze-eval"
        )
    preserve_frozen = has_frozen and not force_unfreeze_eval

    if corpus_dir.exists() and not overwrite:
        raise FileExistsError(f"Corpus already exists at {corpus_dir}; pass --overwrite to regenerate")

    ensure_private_dir(work)
    ensure_private_dir(corpus_dir)

    # Clear dev and validation when overwriting; preserve frozen_eval unless explicitly unfrozen.
    for sp in ("dev", "validation"):
        sp_dir = corpus_dir / sp
        if sp_dir.exists():
            shutil.rmtree(sp_dir)

    val_salt_val = validation_salt if validation_salt is not None else os.urandom(16).hex()
    dev_rng = _derive_rng("dev", dev_seed)
    val_rng = _derive_rng("validation", val_salt_val)
    dev_recs, dev_prov = _generate_dev_or_val_split("dev", corpus_dir / "dev", dev_rng)
    val_recs, val_prov = _generate_dev_or_val_split("validation", corpus_dir / "validation", val_rng)

    old_prov_eval: list[dict[str, Any]] = []
    eval_salt_id = ""
    if preserve_frozen:
        existing_prov = json.loads((work / "provenance.json").read_text(encoding="utf-8")) if (work / "provenance.json").is_file() else {}
        old_prov_eval = [p for p in existing_prov.get("files", []) if p.get("split") == "frozen_eval"]
        eval_salt_id = existing_prov.get("eval_salt_id", "preserved")
        eval_preserved = True
    else:
        if eval_dir.exists():
            shutil.rmtree(eval_dir)
        eval_salt_val = eval_salt if eval_salt is not None else os.urandom(16).hex()
        eval_salt_id = hashlib.sha256(eval_salt_val.encode("utf-8")).hexdigest()[:16]
        eval_rng = _derive_rng("frozen_eval", eval_salt_val)
        eval_recs, eval_prov = _generate_frozen_eval_split(eval_dir, eval_rng)
        eval_gt = {
            "harness_version": HARNESS_VERSION,
            "split": "frozen_eval",
            "split_role": "frozen_evaluation_disjoint_templates",
            "file_count": len(eval_recs),
            "size_desc_1m_top5": _size_desc_top5(eval_recs),
            "files": eval_recs,
        }
        write_private_json(eval_gt_path, eval_gt)
        lock_payload = {
            "harness_version": HARNESS_VERSION,
            "split": "frozen_eval",
            "file_count": len(eval_recs),
            "eval_salt_id": eval_salt_id,
            "manifest_sha256": sha256_file(eval_gt_path),
            "corpus_tree_sha256": _corpus_tree_sha256(eval_recs),
            "unfrozen_regenerated": bool(force_unfreeze_eval and any_frozen),
        }
        write_private_json(lock_path, lock_payload)
        old_prov_eval = eval_prov
        eval_preserved = False

    dev_gt = {
        "harness_version": HARNESS_VERSION,
        "split": "dev",
        "split_role": "development",
        "file_count": len(dev_recs),
        "size_desc_1m_top5": _size_desc_top5(dev_recs),
        "files": dev_recs,
    }
    val_gt = {
        "harness_version": HARNESS_VERSION,
        "split": "validation",
        "split_role": "validation_same_template",
        "file_count": len(val_recs),
        "size_desc_1m_top5": _size_desc_top5(val_recs),
        "files": val_recs,
    }
    prov = {
        "harness_version": HARNESS_VERSION,
        "total_files": len(dev_prov) + len(val_prov) + len(old_prov_eval),
        "splits": {"dev": len(dev_prov), "validation": len(val_prov), "frozen_eval": len(old_prov_eval)},
        "dev_seed_id": hashlib.sha256(dev_seed.encode("utf-8")).hexdigest()[:16],
        "validation_salt_id": hashlib.sha256(val_salt_val.encode("utf-8")).hexdigest()[:16],
        "eval_salt_id": eval_salt_id,
        "contains_user_data": False,
        "files": dev_prov + val_prov + old_prov_eval,
    }

    write_private_json(work / "ground_truth_dev.json", dev_gt)
    write_private_json(work / "ground_truth_validation.json", val_gt)
    write_private_json(work / "provenance.json", prov)

    leakage = audit_leakage(work)
    cat_counts = {k: {"dev": v[0], "validation": v[1], "frozen_eval": v[2], "total": sum(v)} for k, v in SPLIT_COUNTS.items()}
    return {
        "ok": leakage["passed"],
        "harness_version": HARNESS_VERSION,
        "work_dir": str(work),
        "corpus_dir": str(corpus_dir),
        "frozen_eval_preserved": eval_preserved,
        "manifests": {
            "provenance": str(work / "provenance.json"),
            "ground_truth_dev": str(work / "ground_truth_dev.json"),
            "ground_truth_validation": str(work / "ground_truth_validation.json"),
            "ground_truth_frozen_eval": str(eval_gt_path),
            "frozen_eval_lock": str(lock_path),
        },
        "counts_by_category": cat_counts,
        "leakage_audit": leakage,
    }
