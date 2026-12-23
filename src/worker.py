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


def _prepare_ocr_image(im, *, invert=False, enhance=False):
    if invert or enhance:
        gray = ImageOps.grayscale(im)
        if invert:
            gray = ImageOps.invert(gray)
        gray = ImageOps.autocontrast(gray, cutoff=1)
        w, h = gray.size
        longest = max(w, h)
        if 0 < longest < 1200:
            scale = min(2.0, 2200.0 / longest)
            gray = gray.resize((int(w * scale), int(h * scale)), Image.Resampling.BICUBIC)
        elif longest > 2200:
            gray.thumbnail((2200, 2200))
        return gray
    copy = im.convert("RGB")
    copy.thumbnail((2200, 2200))
    return copy


def ocr_pass(im, layout, *, invert=False, enhance=False):
    buf = io.BytesIO()
    copy = _prepare_ocr_image(im, invert=invert, enhance=enhance)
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


def _has_dark_ink(im):
    gray = ImageOps.grayscale(im)
    lo, hi = gray.getextrema()
    if hi - lo < 40 or lo > 170:
        return False
    # Use NEAREST so thin scanned text strokes aren't antialiased above threshold.
    thumb = gray.resize((64, 64), Image.Resampling.NEAREST)
    dark = sum(1 for p in thumb.getdata() if p <= 200)
    return dark >= 4


def _looks_like_light_document(im):
    gray = ImageOps.grayscale(im)
    lo, hi = gray.getextrema()
    if hi - lo < 40 or lo > 170:
        return False
    thumb = gray.resize((64, 64), Image.Resampling.NEAREST)
    pixels = list(thumb.getdata())
    n = len(pixels)
    light = sum(1 for p in pixels if p >= 210)
    dark = sum(1 for p in pixels if p <= 200)
    return (light / n) >= 0.65 and 0.001 <= (dark / n) <= 0.45


def _ocr_word_score(text):
    return len(re.findall(r"\b[A-Za-z]{3,}\b", text))


def _ocr_clean_word_score(text):
    # Count ASCII alpha words with natural casing (all-lower, ALL-UPPER, or Title) to reject upside-down gibberish.
    count = 0
    for w in re.findall(r"\b[A-Za-z]{3,}\b", text):
        if w.islower() or w.isupper() or (w[0].isupper() and w[1:].islower()):
            count += 1
    return count


def _ocr_signal_score(text):
    kinds, ev = classify(text)
    has_kind = 1 if any(k != "unknown" for k in kinds) else 0
    has_total = 1 if any(e.get("field") == "total_candidate" for e in ev) else 0
    alnum = sum(ch.isalnum() for ch in text)
    return (has_kind, has_total, min(alnum, 2000))


def _is_financial_text(text):
    return bool(
        re.search(
            r"\b(cash|total|invoice|receipt|subtotal|sub-total|tendered|amount|rounding|charged|balance|statement|levy|paid)\b",
            text,
            re.I,
        )
    )


def _deskew_light_doc(im):
    """Estimate small document skew (-10..+10 deg) via horizontal ink-row projection variance."""
    gray = ImageOps.grayscale(im)
    w, h = gray.size
    if w < 120 or h < 80:
        return None, 0.0
    scale = min(1.0, 420.0 / float(w))
    small = gray.resize((max(32, int(w * scale)), max(32, int(h * scale))), Image.Resampling.BILINEAR)
    px_sorted = sorted(small.getdata())
    if not px_sorted:
        return None, 0.0
    bg = px_sorted[int(len(px_sorted) * 0.90)]
    thresh = max(40, bg - 25)
    sw, sh = small.size
    ink = [1 if p < thresh else 0 for p in small.getdata()]
    ink_ratio = sum(ink) / float(len(ink))
    if not (0.002 <= ink_ratio <= 0.45):
        return None, 0.0
    mask = Image.new("L", (sw, sh))
    mask.putdata([255 if v else 0 for v in ink])

    def row_var(angle):
        rot = mask.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0)
        data = list(rot.getdata())
        row_sums = [sum(data[r * sw : (r + 1) * sw]) for r in range(sh)]
        mean = sum(row_sums) / float(sh)
        return sum((x - mean) ** 2 for x in row_sums) / float(sh)

    zero_v = row_var(0)
    if zero_v <= 0.0:
        return None, 0.0
    best_a, best_v = 0, zero_v
    for deg in (-10, -8, -6, -4, -2, 2, 4, 6, 8, 10):
        v = row_var(deg)
        if v > best_v:
            best_a, best_v = deg, v
    if abs(best_a) < 2 or best_v <= zero_v * 1.30:
        return None, 0.0
    # Fine 1-degree refinement clamped strictly to +-10 deg and >= 2 deg (matches recognize() gate)
    fin_a, fin_v = best_a, best_v
    for deg in (best_a - 1, best_a + 1):
        if -10 <= deg <= 10 and abs(deg) >= 2:
            v = row_var(deg)
            if v > fin_v:
                fin_a, fin_v = deg, v
    rot_src = im.convert("RGB") if im.mode not in ("RGB", "L") else im
    fill_rgb = (bg, bg, bg) if rot_src.mode == "RGB" else bg
    return rot_src.rotate(fin_a, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=fill_rgb), float(fin_a)


def _ocr_date_count(text):
    return len(re.findall(r"\b(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:\d{2}|\d{4})\b", text))


def _ocr_noise_count(text):
    # Count isolated single letters unlikely to be English words (excludes A/I and single digits).
    return len(re.findall(r"\b[b-hj-zB-HJ-Z]\b", text))


def recognize(im):
    # Detect dark-background slates/frames and invert + autocontrast for Tesseract.
    probe = ImageOps.grayscale(im)
    probe.thumbnail((64, 64))
    pixels = list(probe.getdata())
    mean_luma = (sum(pixels) / len(pixels)) if pixels else 255.0
    if mean_luma < 115.0:
        best_txt = ocr_pass(im, "6", invert=True, enhance=True)
        alt_txt = ocr_pass(im, "11", invert=True, enhance=True)
        return alt_txt if _ocr_signal_score(alt_txt) > _ocr_signal_score(best_txt) else best_txt

    # Preserve fast baseline selection on light backgrounds: sparse mode first, then raw block mode on financial scans.
    work_im = im
    sparse = ocr_pass(work_im, "11")
    # Small-angle deskew recovery: only on light document-like pages when row projection clearly peaks off-axis.
    if _looks_like_light_document(work_im):
        deskew_im, skew_deg = _deskew_light_doc(work_im)
        if deskew_im is not None and abs(skew_deg) >= 2.0:
            ds_txt = ocr_pass(deskew_im, "11")
            b_sig = _ocr_signal_score(sparse)[:2]
            d_sig = _ocr_signal_score(ds_txt)[:2]
            b_dates = _ocr_date_count(sparse)
            d_dates = _ocr_date_count(ds_txt)
            b_noise = _ocr_noise_count(sparse)
            d_noise = _ocr_noise_count(ds_txt)
            b_words = _ocr_word_score(sparse)
            d_words = _ocr_word_score(ds_txt)
            # Accept deskewed read when it never regresses financial signals, dates, or noise
            # and preserves >=85% of words (handles split-word fixes like "termin ate" -> "terminate").
            if (
                d_sig >= b_sig
                and d_dates >= b_dates
                and d_noise <= b_noise
                and d_words >= max(3, int(b_words * 0.85))
            ):
                sparse = ds_txt
                work_im = deskew_im
    # Rotated-scan recovery: only on light document-like pages when baseline OCR is sparse/garbled.
    base_words = _ocr_word_score(sparse)
    base_clean = _ocr_clean_word_score(sparse)
    base_alnum = sum(ch.isalnum() for ch in sparse)
    if (base_alnum < 15 or base_words < 3 or base_clean < 3) and _looks_like_light_document(work_im):
        best_rot = ((base_clean, base_words), sparse, work_im)
        for deg in (90, 180, 270):
            rot_im = im.rotate(deg, expand=True)
            rot_txt = ocr_pass(rot_im, "11")
            rot_words = _ocr_word_score(rot_txt)
            rot_clean = _ocr_clean_word_score(rot_txt)
            rot_key = (rot_clean, rot_words)
            if rot_words >= 4 and rot_clean >= 3 and (
                rot_clean > best_rot[0][0] + 2
                or (best_rot[0][0] == 0 and rot_clean >= 3)
                or (rot_key > best_rot[0] and rot_words >= max(4, best_rot[0][1] * 2))
            ):
                best_rot = (rot_key, rot_txt, rot_im)
        if best_rot[2] is not work_im:
            sparse = best_rot[1]
            work_im = best_rot[2]

    financial = _is_financial_text(sparse)
    chosen = sparse
    if financial:
        block = ocr_pass(work_im, "6")
        b_kinds, _ = classify(block)
        s_kinds, _ = classify(sparse)
        if "receipt" in b_kinds or ("receipt" not in s_kinds and "invoice" in b_kinds):
            chosen = block
    # Only try enhanced fallback when a financial scan still lacks a total candidate.
    c_score = _ocr_signal_score(chosen)
    if financial and c_score[1] == 0:
        for layout in ("6", "4"):
            cand = ocr_pass(work_im, layout, enhance=True)
            sc = _ocr_signal_score(cand)
            if sc[:2] > c_score[:2]:
                chosen = cand
                c_score = sc
                if c_score[1] > 0:
                    break
    return chosen


_CURRENCY_MAP = {
    "USD": "USD",
    "EUR": "EUR",
    "GBP": "GBP",
    "CAD": "CAD",
    "AUD": "AUD",
    "MYR": "MYR",
    "RM": "MYR",
    "CHF": "CHF",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
}
_MONEY_NUM_PAT = r"(?:\d{1,3}(?:,\d{3})+|\d{1,8})[.,]\s?\d\d"
_CUR_TOK_PAT = r"(?:USD|EUR|GBP|CAD|AUD|MYR|CHF|RM|[$€£¥])"
_STANDALONE_AMOUNT_RE = re.compile(
    rf"^\s*(?P<pre>{_CUR_TOK_PAT})?\s*(?P<num>{_MONEY_NUM_PAT})(?!\d)\s*(?P<post>USD|EUR|GBP|CAD|AUD|MYR|CHF|RM)?\s*[\W_]*$",
    re.I,
)
_TOTAL_LABEL_EXCLUDE_RE = re.compile(
    r"\b(sub|sub-total|subtotal|quantity|qty|items?|tax\b|gst\s+summary|excl\w*|discount|change|cash|tendered|tip|gratuity|savings|levy|due\s+date|past\s+due|previous\s+balance\s+due|balance\s+forward)\b",
    re.I,
)
_QUAL_CURRENCY_RE = re.compile(r"\b(USD|EUR|GBP|CAD|AUD|MYR|CHF|RM)\b", re.I)
_TOTAL_SAME_LINE_RE = re.compile(
    rf"^\s*(?P<label>grand\s+total|rounded\s+total|round\s+total|total\s+after\s+rounding|net\s+total|total\s+amount|total\s+sales|total\s+paid|total\s+due|amount\s+charged|amount\s+paid|amount\s+due|balance\s+paid|balance\s+due|net\s+payable|card\s+paid|total)\b(?P<qual>.{{0,42}}?)(?:(?<![A-Za-z0-9#.,])(?P<pre>{_CUR_TOK_PAT})\s*|(?<![A-Za-z0-9#.,]))(?P<num>{_MONEY_NUM_PAT})(?!\d)(?:\s*(?P<post>USD|EUR|GBP|CAD|AUD|MYR|CHF|RM))?\s*[\W_]*$",
    re.I,
)
_TOTAL_LABEL_ONLY_RE = re.compile(
    r"^\s*(?P<label>grand\s+total|rounded\s+total|round\s+total|total\s+after\s+rounding|net\s+total|total\s+amount|total\s+paid|total\s+due|balance\s+paid|balance\s+due|amount\s+charged|amount\s+paid|amount\s+due|net\s+payable|total)(?:\s*(?:\([^)]{1,20}\)|incl\.?\s*(?:gst|vat|tax)|after\s+rounding|payable))?\s*[:=-]?\s*$",
    re.I,
)
_RULE_LINE_RE = re.compile(r"^[\s\-_=*~.]{2,}$")


def _normalize_money(raw_num, pre, post, qual_hint=""):
    cleaned = raw_num.replace(" ", "")
    # Strip thousands commas while preserving decimal separator.
    if re.search(r",\d{3}(?:[.,]|$)", cleaned):
        parts = re.split(r"[.,](?=\d\d$)", cleaned)
        if len(parts) == 2:
            cleaned = parts[0].replace(",", "").replace(".", "") + "." + parts[1]
        else:
            cleaned = cleaned.replace(",", "")
    else:
        cleaned = cleaned.replace(",", ".")
    raw_cur = (post or pre or "").upper()
    if not raw_cur and qual_hint:
        cm = _QUAL_CURRENCY_RE.search(qual_hint)
        if cm:
            raw_cur = cm.group(1).upper()
    currency = _CURRENCY_MAP.get(raw_cur)
    return cleaned, currency


def _label_rank(label, qualifier=""):
    both = (label + " " + qualifier).casefold()
    if re.search(r"\b(?:total|amount|balance)(?:\s+amount)?\s+due\b", both):
        return 0
    if re.search(r"\b(?:grand|round(?:ed)?)\b|amount\s+charged", both):
        return 3
    if re.search(r"net\s+total|total\s+amount|total\s+sales|balance\s+paid|amount\s+paid|net\s+payable", both):
        return 2
    return 1


def total_candidates(text):
    # Require a line-item label and one explicit amount. Never compute missing digits.
    lines = text.splitlines()
    best = -1
    results = {}

    def record(rank, amount, currency, excerpt):
        nonlocal best
        if rank < best:
            return
        if rank > best:
            results.clear()
            best = rank
        results[(amount, currency)] = excerpt

    for idx, line in enumerate(lines):
        match = _TOTAL_SAME_LINE_RE.match(line)
        if match:
            label = match.group("label")
            qual = match.group("qual") or ""
            if _TOTAL_LABEL_EXCLUDE_RE.search(f"{label} {qual}"):
                continue
            if label.casefold() == "total" and re.search(r"^\s*rounding\b", qual, re.I):
                continue
            if re.search(r"^\s*\(?\s*(?:gst|vat)\b", qual, re.I):
                continue
            if re.search(r"\d[.,]\d\d|[-−]", qual):
                continue
            amount, currency = _normalize_money(match.group("num"), match.group("pre"), match.group("post"), qual_hint=qual)
            record(_label_rank(label, qual), amount, currency, line.strip())
            continue

        # Conservative adjacent-line lookahead for split-column OCR (e.g., TOTAL \n 42.50).
        lbl_only = _TOTAL_LABEL_ONLY_RE.match(line)
        if lbl_only:
            label = lbl_only.group("label")
            skipped = 0
            for j in range(idx + 1, len(lines)):
                nxt = lines[j].strip()
                if not nxt or _RULE_LINE_RE.match(nxt):
                    skipped += 1
                    if skipped > 2:
                        break
                    continue
                amt_m = _STANDALONE_AMOUNT_RE.match(nxt)
                if amt_m:
                    amount, currency = _normalize_money(amt_m.group("num"), amt_m.group("pre"), amt_m.group("post"), qual_hint=line)
                    record(_label_rank(label), amount, currency, f"{line.strip()} {nxt}")
                break

    for (amount, currency), line in results.items():
        yield dict(
            method="rule",
            field="total_candidate",
            version="amount-3",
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
            dict(method="rule", version="doc-3", field="kind", value=kind, excerpt=why)
        )

    non_receipt = bool(re.search(r"\bnon[\s-]?receipt\b", norm))
    invoice_heading = bool(
        re.search(
            r"(?im)^\s*(?:tax\s+)?invoice(?:\s*(?:#|no\b|number|:|\d)|\s*$)|^\s*bill to\b|^\s*(?:statement of charges|billing statement|remittance advice|account statement|pro[\s-]?forma(?:\s+invoice)?)\b",
            text,
        )
    )
    invoice_terms = bool(
        re.search(
            r"\b(amount due|balance due|balance payable|due date|payment terms|payable within \d+ days|net \d+|remittance ref)\b",
            norm,
        )
    )
    pos_completed = (
        not non_receipt
        and bool(re.search(r"\b(change|thank you for visiting|tendered|cash bill|cash sales)\b", norm))
        and bool(re.search(r"(?im)^\s*(?:receipt|check\s*#|store slip)\b", text))
    )
    is_invoice = invoice_heading and invoice_terms and not pos_completed
    totals_added = False
    if is_invoice:
        rule("invoice", "invoice/statement heading and billing terms")
        evidence.extend(total_candidates(text))
        totals_added = True

    price = bool(re.search(_MONEY_NUM_PAT, norm))
    fin_line_re = re.compile(
        rf"(?im)^\s*(?:(?:grand|sub|net)\s*)?(?:sub-?total|total|sales\s+tax|tax|gst|state\s+levy|levy|net\s+merchandise|amount\s+charged|balance\s+paid|amount\s+paid|change|rounding|tendered|paid\s+by|visa|mastercard|amex|debit|cash|sku-?\w*|.*{_CUR_TOK_PAT}\s*{_MONEY_NUM_PAT}|.*{_MONEY_NUM_PAT}\s*(?:USD|EUR|GBP|CAD|AUD|MYR|CHF|RM))\b",
    )
    fin_lines = sum(1 for ln in text.splitlines() if fin_line_re.search(ln))
    transaction = bool(
        re.search(
            r"\b(cash|change|paid by|payment received|tendered|loyalty card|thank you for visiting|visa\b.{0,24}\bpaid|mastercard\b.{0,24}\bpaid|amex\b.{0,24}\bpaid|debit\b.{0,24}\bpaid|balance paid|amount charged)\b",
            norm,
        )
    )
    ticket = bool(
        re.search(
            r"(?im)^.{0,22}\b(receipt|tax invoice|cash bill|cash sales|store slip|check\s*#)\b",
            text,
        )
    )
    summary = bool(
        re.search(
            r"(?im)^\W*(?:(?:grand|sub[\s-]?|net)\s*)?(total|change|rounding|amount|tax|balance\s+paid|amount\s+charged|state\s+levy)\b.{0,60}$",
            text,
        )
    )
    register = bool(
        re.search(r"\b(rounding|gst|sales tax|state levy)\b", norm)
        and re.search(r"\b(qty|subtotal|sub-total|sub total|total sales|net merchandise)\b", norm)
    )
    if price and summary and fin_lines >= 2 and not non_receipt and (ticket or transaction or register):
        rule("receipt", "structured purchase lines, monetary amount and POS cues")
        if not totals_added:
            evidence.extend(total_candidates(text))

    casual_narrative = bool(
        re.search(
            r"\b(courtroom drama|act\s+iii|drama synopsis|plot synopsis|movie synopsis|ask a lawyer|review blog|personal essay|closing monologue)\b",
            norm,
        )
    )
    instrument = bool(
        re.search(
            r"\b(agreement|contract|lease|non-disclosure agreement|nda|master services agreement|software license|covenant|affidavit|court order|memorandum of understanding)\b",
            norm,
        )
    )
    clause = bool(
        re.search(
            r"\b(governing law|hereby|witnesseth|jurisdiction|the parties|both parties|this agreement|this lease|this contract|this covenant|indemnification|binding arbitration|termination for cause|confidentiality|liability limitations|automatic renewal|written consent)\b",
            norm,
        )
    )
    obligation = bool(
        re.search(
            r"\b(shall|parties|hereby|whereas|governing law|witnesseth|jurisdiction|arbitration|indemnification|termination|liability)\b",
            norm,
        )
    )
    if instrument and clause and obligation and not casual_narrative:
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


def _strip_html(raw_html):
    from html.parser import HTMLParser

    class _TextExtractor(HTMLParser):
        def __init__(self):
            super().__init__()
            self._skip = 0
            self._in_title = False
            self.title_parts = []
            self.chunks = []

        def handle_starttag(self, tag, attrs):
            t = tag.lower()
            if t in ("script", "style", "noscript"):
                self._skip += 1
            elif t == "title":
                self._in_title = True

        def handle_endtag(self, tag):
            t = tag.lower()
            if t in ("script", "style", "noscript") and self._skip > 0:
                self._skip -= 1
            elif t == "title":
                self._in_title = False

        def handle_data(self, data):
            if self._skip > 0:
                return
            txt = " ".join(data.split())
            if not txt:
                return
            if self._in_title:
                self.title_parts.append(txt)
            else:
                self.chunks.append(txt)

    parser = _TextExtractor()
    parser.feed(raw_html)
    parser.close()
    return " ".join(parser.title_parts), "\n".join(parser.chunks)


def _xml_safe_parse(raw_bytes):
    import xml.etree.ElementTree as ET
    from xml.parsers import expat

    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def _reject(*_args):
        raise ValueError("xml_unsafe")

    parser.StartDoctypeDeclHandler = _reject
    parser.EntityDeclHandler = _reject
    parser.UnparsedEntityDeclHandler = _reject
    parser.NotationDeclHandler = _reject

    builder = ET.TreeBuilder()
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    parser.Parse(raw_bytes, True)
    return builder.close()


def _read_zip_member_bounded(zf, name, max_member_bytes=16_000_000, budget=None):
    chunks = []
    read_total = 0
    with zf.open(name, "r") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            read_total += len(chunk)
            if read_total > max_member_bytes:
                raise ValueError("zip_limit")
            if budget is not None:
                budget[0] += len(chunk)
                if budget[0] > 64_000_000:
                    raise ValueError("zip_limit")
            chunks.append(chunk)
    return b"".join(chunks)


def _strip_ns(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _make_typed_segment(locator, text, kind, meta_field, meta_value, method="native_text"):
    clipped = text[:450000]
    kinds, ev = classify(clipped)
    out_kinds = [k for k in kinds if k != "unknown"]
    if kind not in out_kinds:
        out_kinds.insert(0, kind)
    ev.append(
        dict(
            method="rule",
            version="extract-3",
            field=meta_field,
            value=meta_value,
            excerpt=f"{meta_field}:{kind}",
        )
    )
    return dict(
        locator=locator,
        text=clipped,
        method=method,
        kinds=out_kinds or [kind],
        evidence=ev,
        vector=None,
    )


def _extract_email_message(msg):
    from email.utils import parsedate_to_datetime

    captured = None
    raw_date = msg.get("Date")
    if raw_date:
        try:
            captured = parsedate_to_datetime(raw_date).isoformat()
        except (TypeError, ValueError, IndexError, OverflowError):
            captured = None

    headers = []
    for h in ("From", "To", "Cc", "Subject", "Date", "Message-ID", "In-Reply-To", "References"):
        val = msg.get(h)
        if val:
            headers.append(f"{h}: {val}")
    threaded = bool(msg.get("In-Reply-To") or msg.get("References"))

    plain_parts = []
    html_parts = []
    attachments = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        disp = (part.get_content_disposition() or "").lower()
        fname = part.get_filename()
        ctype = (part.get_content_type() or "").lower()
        if disp == "attachment" or fname:
            payload = part.get_payload(decode=True) or b""
            attachments.append((str(fname or "unnamed"), ctype, len(payload)))
            continue
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            body_text = part.get_content()
        except Exception:  # noqa: BLE001 - fall back to decoded bytes
            raw = part.get_payload(decode=True) or b""
            body_text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        if not isinstance(body_text, str):
            body_text = str(body_text)
        if ctype == "text/plain":
            plain_parts.append(body_text)
        elif ctype == "text/html":
            title_t, vis_t = _strip_html(body_text)
            html_parts.append(f"{title_t}\n{vis_t}".strip() if title_t else vis_t)

    body = "\n".join(plain_parts).strip() or "\n".join(html_parts).strip()
    lines = list(headers)
    if body:
        lines.append("")
        lines.append(body)
    if attachments:
        lines.append("")
        for fname, ctype, sz in attachments:
            lines.append(f"Attachment: {fname} ({ctype}, {sz} bytes)")
    meta_val = {
        "has_attachments": bool(attachments),
        "attachment_count": len(attachments),
        "threaded": threaded,
    }
    raw_from = msg.get("From")
    if raw_from:
        meta_val["from"] = " ".join(str(raw_from).split())[:160]
    raw_subj = msg.get("Subject")
    if raw_subj:
        meta_val["subject"] = " ".join(str(raw_subj).split())[:160]
    return captured, "\n".join(lines), meta_val


def _extract_email(path, native_text):
    from email import policy
    from email.parser import BytesParser

    if not native_text:
        return None, [segment(dict(type="document"), "", "metadata")]
    ext = path.suffix.lower()
    if ext == ".mbox":
        if path.stat().st_size > 32_000_000:
            raise ValueError("text_limit")
        # Strictly read-only open (never mailbox.mbox which tries 'rb+' first).
        with open(path, "rb") as fh:
            raw_mbox = fh.read(32_000_001)
        if len(raw_mbox) > 32_000_000:
            raise ValueError("text_limit")
        parts = []
        captured = None
        total_chars = 0
        msg_count = 0
        chunk_lines = []

        def _flush(lines_buf):
            nonlocal captured, total_chars, msg_count
            if not lines_buf or msg_count >= 500 or total_chars >= 480000:
                return
            msg_count += 1
            parsed = BytesParser(policy=policy.default).parsebytes(b"".join(lines_buf))
            cap, txt, emeta = _extract_email_message(parsed)
            if captured is None and cap:
                captured = cap
            if total_chars + len(txt) > 480000:
                return
            total_chars += len(txt)
            parts.append(
                _make_typed_segment(
                    dict(type="message", message=msg_count), txt, "email", "email_meta", emeta
                )
            )

        for raw_line in raw_mbox.splitlines(keepends=True):
            if raw_line.startswith(b"From "):
                _flush(chunk_lines)
                chunk_lines = []
                if msg_count >= 500 or total_chars >= 480000:
                    break
                continue
            chunk_lines.append(raw_line)
        _flush(chunk_lines)
        return captured, parts or [segment(dict(type="document"), "", "metadata")]

    if path.stat().st_size > 16_000_000:
        raise ValueError("text_limit")
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    captured, txt, emeta = _extract_email_message(msg)
    return captured, [
        _make_typed_segment(dict(type="document"), txt, "email", "email_meta", emeta)
    ]


def _extract_structured(path):
    import csv

    ext = path.suffix.lower()
    if ext == ".xlsx":
        with ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > 500 or sum(x.file_size for x in infos) > 64_000_000:
                raise ValueError("zip_limit")
            budget = [0]
            names = set(zf.namelist())
            sheet_titles = []
            if "xl/workbook.xml" in names:
                wb_root = _xml_safe_parse(
                    _read_zip_member_bounded(zf, "xl/workbook.xml", budget=budget)
                )
                for elem in wb_root.iter():
                    if _strip_ns(elem.tag) == "sheet":
                        sheet_titles.append(elem.attrib.get("name", "Sheet"))
            shared = []
            if "xl/sharedStrings.xml" in names:
                ss_root = _xml_safe_parse(
                    _read_zip_member_bounded(zf, "xl/sharedStrings.xml", budget=budget)
                )
                for si in ss_root.iter():
                    if _strip_ns(si.tag) == "si":
                        shared.append(
                            "".join(t.text or "" for t in si.iter() if _strip_ns(t.tag) == "t")
                        )

            def _sheet_key(n):
                m = re.search(r"sheet(\d+)\.xml$", n)
                return (int(m.group(1)) if m else 10**9, n)

            ws_names = sorted(
                (n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                key=_sheet_key,
            )
            sheet_parts = []
            for idx, ws in enumerate(ws_names):
                title = sheet_titles[idx] if idx < len(sheet_titles) else f"Sheet{idx + 1}"
                clean_title = " ".join(str(title).split())[:64]
                out_lines = [f"Sheet: {title}"]
                ws_root = _xml_safe_parse(_read_zip_member_bounded(zf, ws, budget=budget))
                for row in ws_root.iter():
                    if _strip_ns(row.tag) != "row":
                        continue
                    cells = []
                    for c in row:
                        if _strip_ns(c.tag) != "c":
                            continue
                        ctype = c.attrib.get("t", "")
                        if ctype == "inlineStr":
                            val = "".join(
                                t.text or "" for t in c.iter() if _strip_ns(t.tag) == "t"
                            )
                        else:
                            v_el = next((ch for ch in c if _strip_ns(ch.tag) == "v"), None)
                            val = v_el.text or "" if v_el is not None else ""
                            if ctype == "s" and val.isdigit():
                                s_idx = int(val)
                                if 0 <= s_idx < len(shared):
                                    val = shared[s_idx]
                        if val:
                            cells.append(val)
                    if cells:
                        out_lines.append(" | ".join(cells))
                sheet_parts.append(
                    _make_typed_segment(
                        dict(type="sheet", sheet=idx + 1, name=clean_title),
                        "\n".join(out_lines),
                        "spreadsheet",
                        "structured_meta",
                        {
                            "format": "xlsx",
                            "sheets": len(ws_names),
                            "sheet": idx + 1,
                            "name": clean_title,
                        },
                    )
                )
            if not sheet_parts:
                return _make_typed_segment(
                    dict(type="document"),
                    "",
                    "spreadsheet",
                    "structured_meta",
                    {"format": "xlsx", "sheets": 0},
                )
            return sheet_parts

    if path.stat().st_size > 10_000_000:
        raise ValueError("text_limit")
    raw_bytes = path.read_bytes()
    if ext == ".xml":
        root = _xml_safe_parse(raw_bytes)
        lines = []
        for elem in root.iter():
            tag = _strip_ns(elem.tag)
            attrs = " ".join(f"{k}={v}" for k, v in elem.attrib.items())
            txt = (elem.text or "").strip()
            if attrs or txt:
                lines.append(f"{tag} {attrs} {txt}".strip())
            tail = (elem.tail or "").strip()
            if tail:
                lines.append(tail)
        return _make_typed_segment(
            dict(type="document"),
            "\n".join(lines),
            "structured",
            "structured_meta",
            {"format": "xml"},
        )

    text_data = raw_bytes.decode("utf-8", errors="replace")
    if ext == ".csv":
        sample = text_data[:4096]
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        delim = max(counts, key=counts.get) if any(counts.values()) else ","
        reader = csv.reader(io.StringIO(text_data), delimiter=delim)
        lines = []
        cols = 0
        row_count = 0
        csv_total_len = 0
        for row in reader:
            row_count += 1
            cols = max(cols, len(row))
            if csv_total_len < 440000:
                joined = " | ".join(row)
                lines.append(joined)
                csv_total_len += len(joined) + 1
        return _make_typed_segment(
            dict(type="document"),
            "\n".join(lines),
            "spreadsheet",
            "structured_meta",
            {"format": "csv", "columns": cols, "rows": row_count},
        )
    if ext == ".json":
        obj = json.loads(text_data)
        lines = []
        top_keys = sorted(str(k) for k in obj.keys())[:50] if isinstance(obj, dict) else []
        stack = [(obj, "", 0)]
        total_len = 0
        while stack and total_len < 440000:
            cur, prefix, depth = stack.pop()
            if depth > 16:
                continue
            rem = max(0, 440000 - total_len)
            if isinstance(cur, dict):
                cap = max(0, rem - len(stack))
                if cap:
                    items = list(cur.items())[:cap]
                    for k, v in reversed(items):
                        kp = f"{prefix}.{k}" if prefix else str(k)
                        stack.append((v, kp, depth + 1))
            elif isinstance(cur, list):
                cap = max(0, rem - len(stack))
                if cap:
                    items = list(enumerate(cur))[:cap]
                    for i, v in reversed(items):
                        stack.append((v, f"{prefix}[{i}]", depth + 1))
            elif cur is not None:
                ln = f"{prefix}: {cur}" if prefix else str(cur)
                lines.append(ln)
                total_len += len(ln) + 1
        return _make_typed_segment(
            dict(type="document"),
            "\n".join(lines),
            "structured",
            "structured_meta",
            {"format": "json", "top_keys": len(top_keys)},
        )
    # .html / .htm
    title, visible = _strip_html(text_data)
    combined = f"{title}\n{visible}".strip() if title else visible
    return _make_typed_segment(
        dict(type="document"),
        combined,
        "webpage",
        "structured_meta",
        {"format": "html"},
    )


def _is_unsafe_archive_path(name):
    if name.startswith("/") or name.startswith("\\"):
        return True
    parts = re.split(r"[/\\]", name)
    return ".." in parts


def _extract_archive(path, native_text):
    if not native_text:
        return [segment(dict(type="document"), "", "metadata")]
    ext = path.suffix.lower()
    lines = []
    member_count = 0
    total_bytes = 0
    nested_dirs = 0
    unsafe_paths = 0
    symlink_members = 0

    if ext == ".zip":
        with ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > 10000:
                raise ValueError("archive_limit")
            for info in infos:
                member_count += 1
                total_bytes += max(0, int(info.file_size))
                name = info.filename
                if "/" in name.rstrip("/"):
                    nested_dirs += 1
                if _is_unsafe_archive_path(name):
                    unsafe_paths += 1
                if len(lines) < 5000:
                    lines.append(f"{name} ({info.file_size} bytes)")
        fmt = "zip"
    else:
        import gzip
        import tarfile

        class _BoundedReader:
            def __init__(self, stream, limit):
                self._s = stream
                self._limit = limit
                self._n = 0

            def read(self, size=-1):
                data = self._s.read(size)
                self._n += len(data)
                if self._n > self._limit:
                    raise ValueError("archive_limit")
                return data

        def _scan_tar(tf):
            nonlocal member_count, total_bytes, nested_dirs, unsafe_paths, symlink_members
            while True:
                member = tf.next()
                if member is None:
                    break
                member_count += 1
                if member_count > 10000:
                    raise ValueError("archive_limit")
                total_bytes += max(0, int(member.size))
                name = member.name
                if "/" in name.rstrip("/"):
                    nested_dirs += 1
                if _is_unsafe_archive_path(name):
                    unsafe_paths += 1
                if member.issym() or member.islnk():
                    symlink_members += 1
                if len(lines) < 5000:
                    lines.append(f"{name} ({member.size} bytes)")

        is_gz = ext == ".tgz" or str(path).lower().endswith(".tar.gz")
        if is_gz:
            with open(path, "rb") as raw_fh:
                with gzip.GzipFile(fileobj=raw_fh, mode="rb") as gz_fh:
                    bounded = _BoundedReader(gz_fh, 256_000_000)
                    with tarfile.open(fileobj=bounded, mode="r|") as tf:
                        _scan_tar(tf)
        else:
            with tarfile.open(str(path), mode="r:") as tf:
                _scan_tar(tf)
        fmt = "tar"

    meta_val = {
        "format": fmt,
        "member_count": member_count,
        "total_uncompressed_bytes": total_bytes,
        "nested_dirs": nested_dirs,
        "unsafe_path_count": unsafe_paths,
        "symlink_members": symlink_members,
        "zip_bomb_suspect": total_bytes > 2_000_000_000,
    }
    return [
        _make_typed_segment(
            dict(type="document"),
            "\n".join(lines),
            "archive",
            "archive_meta",
            meta_val,
        )
    ]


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
    elif media == "email":
        captured, email_parts = _extract_email(path, native_text)
        parts.extend(email_parts)
    elif media == "archive":
        parts.extend(_extract_archive(path, native_text))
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

        doc = pdf.PdfDocument(str(path))
        try:
            if len(doc) > 300:
                raise ValueError("page_limit")
            combined_texts = []
            for n in range(len(doc)):
                page = doc[n]
                raw_text = page.get_textpage().get_text_range() if (native_text or ocr) else ""
                raw_stripped = raw_text.strip()
                text = raw_text if native_text else ""
                method = "native_text" if native_text else "metadata"
                # OCR empty scanned pages AND hybrid Bates-stamped pages (tiny native header/footer < 80 chars).
                if ocr and len(raw_stripped) < 80:
                    scale = min(2.5, 2200 / max(page.get_size()))
                    rendered = page.render(scale=scale).to_pil()
                    if _has_dark_ink(rendered):
                        ocr_text = recognize(rendered)
                        ocr_stripped = ocr_text.strip()
                        if not raw_stripped and ocr_stripped:
                            text = ocr_text
                            method = "ocr"
                        elif raw_stripped and len(ocr_stripped) > len(raw_stripped) + 20:
                            text = f"{raw_stripped}\n{ocr_stripped}" if native_text else ocr_text
                            method = "ocr"
                if raw_stripped and text.strip() and method == "ocr" and not native_text and raw_stripped not in text:
                    combined_for_cls = f"{raw_stripped}\n{text}"
                else:
                    combined_for_cls = text or raw_text
                combined_texts.append(combined_for_cls)
                parts.append(segment(dict(type="page", page=n + 1), text, method))
                page.close()
        finally:
            doc.close()
        if len(parts) > 1:
            combined = "\n\n".join(t for t in combined_texts if t.strip())
            if combined.strip():
                doc_kinds, doc_ev = classify(combined)
                existing_kinds = {k for p in parts for k in p["kinds"] if k != "unknown"}
                allowed_doc_kinds = {"legal"}
                if len(parts) <= 4 and "legal" not in doc_kinds and "legal" not in existing_kinds:
                    allowed_doc_kinds.add("invoice")
                new_kinds = [k for k in doc_kinds if k in allowed_doc_kinds and k not in existing_kinds]
                # Propagate doc-level legal/invoice kind to all non-empty pages (even if one page already had it; never receipt).
                prop_kinds = [k for k in ("legal", "invoice") if k in allowed_doc_kinds and (k in doc_kinds or k in existing_kinds)]
                if prop_kinds:
                    targets = [p for p, ct in zip(parts, combined_texts) if ct.strip()] or [parts[0]]
                    for p in targets:
                        cur = [k for k in p["kinds"] if k != "unknown"]
                        for nk in prop_kinds:
                            if nk not in cur:
                                cur.append(nk)
                        p["kinds"] = cur or ["unknown"]
                existing_ev = {(e.get("field"), json.dumps(e.get("value"), sort_keys=True)) for p in parts for e in p["evidence"]}
                for e in doc_ev:
                    if e.get("field") != "kind" or e.get("value") not in new_kinds:
                        continue
                    sig = (e.get("field"), json.dumps(e.get("value"), sort_keys=True))
                    if sig not in existing_ev:
                        parts[0]["evidence"].append(e)
                        existing_ev.add(sig)
                # For multi-page invoices (<=4 pages, non-legal), propagate doc-level total_candidate to the page containing it.
                has_any_total = any(
                    e.get("field") == "total_candidate" for p in parts for e in p["evidence"]
                )
                is_mp_invoice = (
                    len(parts) <= 4
                    and "legal" not in doc_kinds
                    and "legal" not in existing_kinds
                    and ("invoice" in doc_kinds or "invoice" in existing_kinds)
                )
                if is_mp_invoice and not has_any_total:
                    for e in doc_ev:
                        if e.get("field") != "total_candidate":
                            continue
                        dec = (e.get("value") or {}).get("decimal", "")
                        target_page = parts[0]
                        if dec:
                            dec_clean = dec.replace(",", "")
                            for p, ct in zip(parts, combined_texts):
                                if dec_clean in ct.replace(",", ""):
                                    target_page = p
                                    break
                        sig = (e.get("field"), json.dumps(e.get("value"), sort_keys=True))
                        if sig not in existing_ev:
                            target_page["evidence"].append(e)
                            existing_ev.add(sig)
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
    elif path.suffix.lower() in (".csv", ".json", ".html", ".htm", ".xml", ".xlsx"):
        s_res = _extract_structured(path)
        if isinstance(s_res, list):
            parts.extend(s_res)
        else:
            parts.append(s_res)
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
            doc = pdf.PdfDocument(str(path))
            try:
                if page_idx < len(doc):
                    page = doc[page_idx]
                    scale = min(1.5, max(0.5, thumb / max(page.get_size())))
                    rendered = page.render(scale=scale).to_pil().convert("RGB")
                    page.close()
                    im = ImageOps.fit(
                        rendered, (thumb, thumb), method=Image.Resampling.BICUBIC
                    )
            finally:
                doc.close()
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
            in (
                "text_limit",
                "page_limit",
                "sample_limit",
                "zip_limit",
                "archive_limit",
                "xml_unsafe",
                "ocr_failed",
            )
            else type(e).__name__
        )
        result = {"error": reason}
    finally:
        signal.alarm(0)
    print(json.dumps(result, allow_nan=False), flush=True)
