"""Build the 100-file benchmark in a new, caller-selected directory outside Git."""

import argparse
import shutil
from pathlib import Path

import av
import piexif
from docx import Document
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


def load_font(size):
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


def card(lines):
    im = Image.new("RGB", (1000, 650), "white")
    d = ImageDraw.Draw(im)
    font = load_font(40)
    for j, line in enumerate(lines):
        d.text((35, 35 + 65 * j), line, "black", font)
    return im


def scene(i):
    """Simple synthetic visual controls. No text hints in the pixels."""
    im = Image.new(
        "RGB", (640, 480), ("#f5efdf", "#c2edff", "#a8d2ff", "#fafafa")[i % 4]
    )
    d = ImageDraw.Draw(im)
    x = 270 + i * 3
    if i % 4 == 0:
        d.rectangle((x - 18, 365, x + 18, 449), "saddlebrown")
        for j in (2, 1, 0):
            h = 50 + j * 71
            w = 115 + 34 * j
            d.polygon([(x, h), (x - w, h + 180), (x + w, h + 180)], "#09552c")
            for a in range(-2, 3):
                y = h + 144 - 5 * a * a
                d.ellipse(
                    (x + a * 35 - 10, y - 10, x + a * 35 + 10, y + 10),
                    ["gold", "red"][a % 2],
                )
        d.polygon(
            [
                (x, 6),
                (x + 12, 36),
                (x + 45, 36),
                (x + 20, 55),
                (x + 26, 85),
                (x, 65),
                (x - 29, 85),
                (x - 20, 55),
                (x - 45, 36),
                (x - 12, 36),
            ],
            "gold",
        )
        for dx, c in [(-135, "red"), (60, "blue")]:
            d.rectangle((x + dx, 380, x + dx + 80, 453), c)
            d.rectangle((x + dx + 35, 380, x + dx + 47, 453), "gold")
    elif i % 4 == 1:
        d.rectangle((0, 290, 640, 480), "#1261ad")
        d.ellipse((40, 25, 132, 117), "gold")
        d.polygon(
            [(x - 140, 285), (x + 140, 285), (x + 95, 338), (x - 103, 338)],
            "saddlebrown",
        )
        d.line((x, 40, x, 290), "black", 5)
        d.polygon([(x + 7, 50), (x + 7, 268), (x + 140, 268)], "white")
        d.polygon([(x - 6, 83), (x - 6, 268), (x - 126, 268)], "red")
    elif i % 4 == 2:
        d.rectangle((0, 370, 640, 480), "green")
        d.rectangle((x - 160, 190, x + 160, 390), "ivory")
        d.polygon([(x - 200, 190), (x + 200, 190), (x, 30)], "brown")
        d.rectangle((x - 30, 260, x + 30, 390), "brown")
        for a in [-130, 70]:
            d.rectangle((x + a, 245, x + a + 60, 310), "steelblue", "black", 5)
    else:
        d.ellipse((x - 176, 65, x + 176, 417), "#fa7314", "black", 8)
        d.line((x, 66, x, 416), "black", 7)
        d.line((x - 175, 240, x + 175, 240), "black", 7)
        for a in [-290, 100]:
            d.ellipse((x + a, 113, x + a + 190, 366), outline="black", width=6)
    return im


def movie(path, i):
    with av.open(str(path), "w") as c:
        stream = c.add_stream("mpeg4", rate=2)
        stream.cctx.width, stream.cctx.height, stream.cctx.pix_fmt = 640, 480, "yuv420p"
        for j in range(24):
            image = scene(i % 4 + 4 * (j // 10))
            if 8 <= j < 14:
                image = card([f"Checkpoint {100 + i}"]).resize((640, 480))
            for p in stream.encode(av.VideoFrame.from_image(image)):
                c.mux(p)
        for p in stream.encode():
            c.mux(p)


def make(root):
    repo = Path(__file__).resolve().parents[1]
    root = root.resolve()
    if root == repo or repo in root.parents:
        raise ValueError("Choose a directory outside the checkout")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ("stills", "clips", "paper", "copies", "broken"):
        (root / name).mkdir()
    for i in range(40):
        exif = {
            "Exif": {
                piexif.ExifIFD.DateTimeOriginal: f"{2018 + i // 10}:12:25 08:10:{i:02}".encode()
            }
        }
        if i % 3 == 0:
            exif["GPS"] = {
                1: b"N",
                2: ((35, 1), (0, 1), (0, 1)),
                3: b"W",
                4: ((80, 1), (0, 1), (0, 1)),
            }
        scene(i).save(
            root / "stills" / f"{i:02}.jpg", quality=91, exif=piexif.dump(exif)
        )
    for i in range(15):
        movie(root / "clips" / f"{i:02}.mp4", i)
    paper = root / "paper"
    for i in range(15):
        lines = [
            "Northline Market",
            f"Receipt {800 + i}",
            "2020-12-19",
            "Subtotal USD 38.00",
            "Tax USD 4.18",
            "Total USD 42.18",
            "Paid by card",
            "Change USD 7.82",
        ]
        if i < 8:
            card(lines).save(paper / f"{i:02}.png")
        else:
            pdf = Canvas(str(paper / f"{i:02}.pdf"), invariant=1)
            pdf.drawString(50, 740, "Purchase records cover sheet")
            pdf.showPage()
            pdf.drawImage(ImageReader(card(lines)), 30, 280, 540, 351)
            pdf.save()
    for i in range(10):
        lines = [
            "Commercial lease agreement",
            f"Parties: Example Unit {i} and Blue Sky",
            "Governing law. Section 8. Automatic renewal requires written consent.",
        ]
        if i < 5:
            pdf = Canvas(str(paper / f"{20 + i}.pdf"), invariant=1)
            for j in range(6):
                pdf.drawString(50, 730, f"Schedule {j + 1} for unit {i}")
                pdf.showPage()
            for j, line in enumerate(lines):
                pdf.drawString(50, 760 - 20 * j, line)
            pdf.save()
        else:
            doc = Document()
            for line in lines:
                doc.add_paragraph(line)
            doc.save(paper / f"{20 + i}.docx")
    for i in range(10):
        content = (
            f"Invoice number {i}\nBill to Blue Sky\nAmount due USD 42.18"
            if i < 4
            else f"Newsletter {i}. Ask a lawyer. Total eclipse. Save your receipt."
        )
        (paper / f"notes{i}.txt").write_text(content)
    for i, p in enumerate(
        [
            "stills/00.jpg",
            "stills/01.jpg",
            "clips/02.mp4",
            "paper/00.png",
            "paper/20.pdf",
        ]
    ):
        shutil.copyfile(root / p, root / "copies" / f"{i}{Path(p).suffix}")
    for i, ext in enumerate(["jpg", "pdf", "mp4", "docx", "png"]):
        (root / "broken" / f"{i}.{ext}").write_bytes(b"\xff\x00bad" + bytes([i]))
    assert sum(p.is_file() for p in root.rglob("*")) == 100


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("directory", type=Path)
    make(ap.parse_args().directory)
