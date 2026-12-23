"""Minimal pure-stdlib PDF 1.4 writer (zero external PDF dependencies)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Sequence

from PIL import Image


def _escape_pdf_text(text: str) -> bytes:
    cleaned = text.encode("ascii", errors="replace").decode("ascii")
    cleaned = cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return cleaned.encode("ascii")


def _assemble_pdf(objects: list[bytes]) -> bytes:
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        if not body.endswith(b"\n"):
            out.extend(b"\n")
        out.extend(b"endobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


ALLOWED_TYPE1_FONTS = ("Helvetica", "Times-Roman", "Courier")


def _text_stream_bytes(
    lines: Sequence[str],
    font_size: int = 12,
    margin_x: int = 50,
    start_y: int = 740,
    leading: int = 18,
) -> bytes:
    cmds = [
        b"BT",
        f"/F1 {font_size} Tf".encode("ascii"),
        f"{margin_x} {start_y} Td".encode("ascii"),
        f"{leading} TL".encode("ascii"),
    ]
    for i, line in enumerate(lines):
        prefix = b"" if i == 0 else b"T* "
        cmds.append(prefix + b"(" + _escape_pdf_text(line) + b") Tj")
    cmds.append(b"ET")
    return b"\n".join(cmds) + b"\n"


def _font_object(base_font: str) -> bytes:
    if base_font not in ALLOWED_TYPE1_FONTS:
        raise ValueError(f"Unsupported PDF Type1 font: {base_font}")
    return f"<< /Type /Font /Subtype /Type1 /BaseFont /{base_font} >>".encode("ascii")


def write_text_pdf(
    path: Path,
    pages: Sequence[Sequence[str]],
    font_size: int = 12,
    *,
    base_font: str = "Helvetica",
    page_size: tuple[int, int] = (612, 792),
    margin_x: int = 50,
    start_y: int = 740,
    leading: int = 18,
) -> None:
    """Write a multi-page searchable PDF using built-in Type1 Helvetica, Times-Roman, or Courier."""
    if not pages:
        raise ValueError("PDF requires at least one page")
    pw, ph = page_size
    # Objects: 1=Catalog, 2=Pages, 3=Type1 font, then pairs (content, page).
    objects: list[bytes] = [b"", b"", _font_object(base_font)]
    page_ids: list[int] = []
    for lines in pages:
        stream = _text_stream_bytes(lines, font_size=font_size, margin_x=margin_x, start_y=start_y, leading=leading)
        c_id = len(objects) + 1
        objects.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        )
        p_id = len(objects) + 1
        page_ids.append(p_id)
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pw} {ph}] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {c_id} 0 R >>"
            ).encode("ascii")
        )
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_assemble_pdf(objects))


def write_scanned_pdf(
    path: Path,
    images: Sequence[Image.Image],
    cover_lines: Sequence[str] | None = None,
    jpeg_quality: int = 88,
    *,
    base_font: str = "Helvetica",
) -> None:
    """Write a PDF containing JPEG image pages (for OCR testing) plus optional text cover page."""
    if not images:
        raise ValueError("Scanned PDF requires at least one image")
    objects: list[bytes] = [b"", b"", _font_object(base_font)]
    page_ids: list[int] = []
    if cover_lines:
        stream = _text_stream_bytes(cover_lines, font_size=13)
        c_id = len(objects) + 1
        objects.append(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"endstream"
        )
        p_id = len(objects) + 1
        page_ids.append(p_id)
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {c_id} 0 R >>"
            ).encode("ascii")
        )
    for img in images:
        rgb = img.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=jpeg_quality)
        jpg = buf.getvalue()
        w, h = rgb.size
        # Fit inside 540x700 preserving aspect ratio, centered horizontally.
        scale = min(540.0 / max(w, 1), 700.0 / max(h, 1))
        draw_w = w * scale
        draw_h = h * scale
        x0 = (612.0 - draw_w) / 2.0
        y0 = (792.0 - draw_h) / 2.0
        im_id = len(objects) + 1
        objects.append(
            (
                f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpg)} >>\nstream\n"
            ).encode("ascii")
            + jpg
            + b"\nendstream"
        )
        cmd = f"q\n{draw_w:.2f} 0 0 {draw_h:.2f} {x0:.2f} {y0:.2f} cm\n/Im0 Do\nQ\n".encode("ascii")
        c_id = len(objects) + 1
        objects.append(
            f"<< /Length {len(cmd)} >>\nstream\n".encode("ascii") + cmd + b"endstream"
        )
        p_id = len(objects) + 1
        page_ids.append(p_id)
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /XObject << /Im0 {im_id} 0 R >> >> /Contents {c_id} 0 R >>"
            ).encode("ascii")
        )
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_assemble_pdf(objects))
