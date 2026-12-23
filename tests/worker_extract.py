"""Generic fictional regression suite for src/worker.py (classify, total_candidates, extract, recognize) & loop_ledger."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.bench.loop_ledger import record_loop, summarize_loops
from tools.bench.pdf_writer import write_text_pdf


def _load_worker_module():
    """Load helper functions from src/worker.py without running the stdin daemon loop."""
    src = (REPO / "src" / "worker.py").read_text(encoding="utf-8")
    cut = src.index("\nfor line in sys.stdin:")
    ns: dict = {"__name__": "worker_under_test", "__file__": str(REPO / "src" / "worker.py")}
    exec(compile(src[:cut], str(REPO / "src" / "worker.py"), "exec"), ns)
    return ns


def _totals(worker, text: str) -> list[Decimal]:
    return [Decimal(e["value"]["decimal"]) for e in worker["total_candidates"](text)]


def _font(size: int):
    for cand in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(cand, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def main() -> None:
    w = _load_worker_module()
    classify = w["classify"]
    extract = w["extract"]
    recognize = w["recognize"]
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        if not cond:
            failures.append(f"{name}: {detail}")

    # 1. Generic receipts across currency/label/layout variations.
    r1 = (
        "CORNER GROCERY\n"
        "Receipt #A101\n"
        "Apples               $4.50\n"
        "SUB-TOTAL            $4.50\n"
        "SALES TAX            $0.36\n"
        "GRAND TOTAL          $4.86\n"
        "VISA 1234 PAID       $4.86\n"
        "Thank you for visiting\n"
    )
    k1, e1 = classify(r1)
    check("receipt_grand_total_dollar", "receipt" in k1 and "invoice" not in k1, f"kinds={k1}")
    check("total_grand_dollar", _totals(w, r1) == [Decimal("4.86")], f"got={_totals(w, r1)}")

    r2 = (
        "CITY BOOKSHOP\n"
        "Store Slip B202\n"
        "SUBTOTAL          18.00 USD\n"
        "STATE LEVY         1.80 USD\n"
        "AMOUNT CHARGED    19.80 USD\n"
        "TENDERED DEBIT    19.80 USD\n"
    )
    k2, _ = classify(r2)
    check("receipt_amount_charged_trailing_usd", "receipt" in k2 and "invoice" not in k2, f"kinds={k2}")
    check("total_amount_charged", _totals(w, r2) == [Decimal("19.80")], f"got={_totals(w, r2)}")

    r3 = (
        "ELECTRONICS OUTLET\n"
        "Receipt #C303\n"
        "Subtotal          $1,150.00\n"
        "Tax                  $84.56\n"
        "Total             $1,234.56\n"
        "Paid by card      $1,234.56\n"
        "Change                $0.00\n"
    )
    k3, _ = classify(r3)
    check("receipt_thousands_comma", "receipt" in k3, f"kinds={k3}")
    check("total_thousands_comma", _totals(w, r3) == [Decimal("1234.56")], f"got={_totals(w, r3)}")

    # Split-line OCR total (label on one line, amount on next).
    r4 = (
        "MARKET HALL SDN BHD\n"
        "TAX INVOICE #D404\n"
        "QTY  ITEM          AMOUNT\n"
        "1    TEA             8.00\n"
        "SUBTOTAL             8.00\n"
        "GST 6%               0.48\n"
        "TOTAL (RM)\n"
        "----\n"
        "8.48\n"
        "CASH                10.00\n"
        "CHANGE               1.52\n"
    )
    k4, e4 = classify(r4)
    check("receipt_split_line_ocr", "receipt" in k4, f"kinds={k4}")
    check(
        "total_split_line_ocr_exact_myr",
        [(e["value"]["decimal"], e["value"]["currency"]) for e in e4 if e["field"] == "total_candidate"] == [("8.48", "MYR")],
        f"ev={e4}",
    )

    # Verifier regression cases: qualifier currency, GST/VAT %, digit boundary, Total Paid/Due/rounding, Synopsis legal.
    for line, expected in (
        ("Total (USD) 42.18", [("42.18", "USD")]),
        ("Total USD: 42.18", [("42.18", "USD")]),
        ("Total amount (USD): 42.18", [("42.18", "USD")]),
        ("Total (EUR) 42,18", [("42.18", "EUR")]),
        ("Total (RM) 42.18", [("42.18", "MYR")]),
        ("Total (USD)\n42.18", [("42.18", "USD")]),
        ("Total GST 6% 0.48", []),
        ("Total GST (6%) 0.48", []),
        ("Total VAT 20% 10.00", []),
        ("Total (GST 6%) 0.60", []),
        ("Total 123456789.00", []),
        ("Total #123456789.00", []),
        ("Total $123456789.00", []),
        ("Total ref123456789.00", []),
        ("Total order12.34", []),
        ("Total Due 100.00", [("100.00", None)]),
        ("Total Due Date 12.00", []),
        ("Due Date 12/19/2026", []),
        ("Past Due 10.00", []),
        ("Previous Balance Due 15.00", []),
        ("Total rounding 0.02", []),
    ):
        got = [(e["value"]["decimal"], e["value"]["currency"]) for e in w["total_candidates"](line)]
        check(f"tc:{line!r}", got == expected, f"got={got} expected={expected}")

    paid_vs_tot = _totals(w, "Total 42.18\nTotal Paid 50.00\nChange 7.82")
    check("total_paid_does_not_drop_total", Decimal("42.18") in paid_vs_tot, f"got={paid_vs_tot}")
    due_vs_grand = _totals(w, "Total Due 50.00\nGrand Total 52.00")
    check("grand_total_beats_total_due", due_vs_grand == [Decimal("52.00")], f"got={due_vs_grand}")
    due_vs_paid = _totals(w, "Total Due 50.00\nAmount Paid 50.00")
    check("amount_paid_beats_total_due", due_vs_paid == [Decimal("50.00")], f"got={due_vs_paid}")
    amt_due_vs_tot = _totals(w, "Total Amount Due 50.00\nTotal 42.18")
    check("total_beats_total_amount_due", amt_due_vs_tot == [Decimal("42.18")], f"got={amt_due_vs_tot}")
    r_due_only = "ACME HARDWARE SUPPLY\nSubtotal 240.50\nSales Tax 44.00\nTOTAL DUE USD 284.50\nThank you for shopping\n"
    k_due, e_due = classify(r_due_only)
    check(
        "receipt_total_due_usd",
        "receipt" in k_due and any(ev["field"] == "total_candidate" and ev["value"] == {"decimal": "284.50", "currency": "USD"} for ev in e_due),
        f"k={k_due} ev={e_due}",
    )
    inv_due = "INVOICE #9001\nBill To: Example Corp\nPayment Terms: Net 30\nAmount Due: USD 1,250.00\n"
    k_inv, e_inv = classify(inv_due)
    check(
        "invoice_amount_due_usd",
        "invoice" in k_inv and any(ev["field"] == "total_candidate" and ev["value"] == {"decimal": "1250.00", "currency": "USD"} for ev in e_inv),
        f"k={k_inv} ev={e_inv}",
    )
    syn_legal = classify("MASTER SERVICES AGREEMENT\nSynopsis of Terms\nGoverning law applies and both parties shall indemnify each other.\n")[0]
    check("legal_synopsis_of_terms", "legal" in syn_legal, f"kinds={syn_legal}")

    # Explicit USD currency preserved (required by tests/accept.py).
    r5 = "SHOP\nReceipt 5\nSubtotal USD 39.00\nTax USD 3.18\nTotal USD 42.18\nPaid by card USD 50.00\nChange USD 7.82\n"
    _, e5 = classify(r5)
    check(
        "receipt_explicit_usd_preserved",
        any(ev["field"] == "total_candidate" and ev["value"] == {"decimal": "42.18", "currency": "USD"} for ev in e5),
        f"ev={e5}",
    )

    # 2. Invoices and billing statements (must be invoice, NOT receipt).
    i1 = (
        "STATEMENT OF CHARGES\n"
        "REF # ST-9001\n"
        "ACCOUNT HOLDER: Example Corp\n"
        "PAYABLE WITHIN 45 DAYS\n"
        "BALANCE DUE: $1,420.75\n"
        "REMITTANCE ADVICE - NON-RECEIPT STATEMENT\n"
    )
    ki1, _ = classify(i1)
    check("invoice_statement_of_charges", "invoice" in ki1 and "receipt" not in ki1, f"kinds={ki1}")

    i2 = (
        "BILLING STATEMENT\n"
        "REMITTANCE REF: BM-404\n"
        "ISSUER: Sample Services LLC\n"
        "BALANCE PAYABLE: $640.00\n"
        "PAYABLE WITHIN 30 DAYS\n"
    )
    ki2, _ = classify(i2)
    check("invoice_billing_statement", "invoice" in ki2 and "receipt" not in ki2, f"kinds={ki2}")

    # 3. Legal instruments (single-page + multi-page PDF) vs casual narrative decoys.
    l1 = (
        "MUTUAL NON-DISCLOSURE AGREEMENT\n"
        "WHEREAS Alpha Corp and Beta Inc enter this covenant;\n"
        "ARTICLE IV - CONFIDENTIALITY & INDEMNIFICATION\n"
        "Disputes resolved by BINDING ARBITRATION. TERMINATION FOR CAUSE applies.\n"
    )
    kl1, _ = classify(l1)
    check("legal_nda_single", "legal" in kl1, f"kinds={kl1}")

    with tempfile.TemporaryDirectory(prefix="sift-worker-ext-") as td:
        td_path = Path(td)
        # Multi-page PDF: title on page 1, operative clauses on page 2.
        mp_pdf = td_path / "lease.pdf"
        write_text_pdf(
            mp_pdf,
            [
                ["Commercial lease agreement ref L100", "Parties: North LLC and South Inc", "Effective term thirty six months."],
                ["Section 8. Governing law and jurisdiction.", "Automatic renewal requires written consent thirty days prior.", "Liability limitations apply to both parties."],
            ],
        )
        res_pdf = extract(mp_pdf, "document", ocr=False, embed=False, stride=5000, native_text=True)
        union_kinds = {k for p in res_pdf["parts"] for k in p["kinds"]}
        check("legal_multipage_pdf", "legal" in union_kinds, f"union_kinds={union_kinds}")

        # Multi-page contract mentioning cash/total/amount across separate pages must NOT gain "receipt".
        mp_nonrec = td_path / "contract_cash.pdf"
        write_text_pdf(
            mp_nonrec,
            [
                ["Master services agreement ref C99", "Parties: Alpha Corp and Beta LLC", "Receipt of notice required."],
                ["Payment schedule: total deposit $100.00 paid in cash."],
                ["Section 5. Governing law and jurisdiction apply to both parties."],
                ["Section 6. Termination requires written consent."],
                ["Section 7. Indemnification and liability limitations."],
            ],
        )
        res_nr = extract(mp_nonrec, "document", ocr=False, embed=False, stride=5000, native_text=True)
        nr_kinds = {k for p in res_nr["parts"] for k in p["kinds"]}
        check("multipage_contract_no_receipt_fp", "legal" in nr_kinds and "receipt" not in nr_kinds, f"nr_kinds={nr_kinds}")

        # Decoys must NOT trigger receipt, invoice, or legal.
        d1 = "Food Review Blog\nWe paid $48.50 for dinner and left delighted.\nThe crust alone justified the evening.\n"
        d2 = "Courtroom Drama Synopsis\nIn Act III the judge dismissed the contract dispute.\nThe attorney delivered a closing monologue.\n"
        d3 = "Personal Essay\nAsk a lawyer about eclipse photography tips. Keep a receipt stub when mailing postcards.\n"
        check("decoy_food_blog", classify(d1)[0] == ["unknown"], f"got={classify(d1)[0]}")
        check("decoy_drama_synopsis", classify(d2)[0] == ["unknown"], f"got={classify(d2)[0]}")
        check("decoy_casual_essay", classify(d3)[0] == ["unknown"], f"got={classify(d3)[0]}")

        # Dark-background OCR card (light cream text on dark slate).
        dark = Image.new("RGB", (640, 360), (28, 34, 46))
        dr = ImageDraw.Draw(dark)
        dr.text((60, 110), "CHAPTER MARKER", fill=(244, 238, 220), font=_font(38))
        dr.text((60, 180), "REF98765", fill=(244, 238, 220), font=_font(38))
        txt_dark = recognize(dark)
        check("ocr_dark_slate_token", "REF98765" in txt_dark, f"ocr_len={len(txt_dark)}")

        # Email (.eml multipart HTML + attachment + threading) and .mbox + metadata-only mode.
        eml_path = td_path / "thread.eml"
        eml_path.write_text(
            "From: sender@example.invalid\n"
            "To: team@example.invalid\n"
            "Subject: Re: Generic notice EMLKEY9\n"
            "Date: Tue, 22 Dec 2026 12:00:00 +0000\n"
            "In-Reply-To: <orig@example.invalid>\n"
            "MIME-Version: 1.0\n"
            "Content-Type: multipart/mixed; boundary=\"B1\"\n\n"
            "--B1\nContent-Type: text/html\n\n"
            "<html><script>SECRET_JS()</script><body><p>Hello HTMLBODY9</p></body></html>\n"
            "--B1\nContent-Type: text/csv; name=\"notes.csv\"\n"
            "Content-Disposition: attachment; filename=\"notes.csv\"\n\n"
            "a,b\n1,2\n--B1--\n",
            encoding="utf-8",
        )
        em_res = extract(eml_path, "email", ocr=False, embed=False, stride=5000, native_text=True)
        check("eml_captured", em_res["captured"] is not None, f"cap={em_res['captured']}")
        check("eml_kind_and_text", "email" in em_res["parts"][0]["kinds"] and "EMLKEY9" in em_res["parts"][0]["text"] and "HTMLBODY9" in em_res["parts"][0]["text"] and "SECRET_JS" not in em_res["parts"][0]["text"], f"em={em_res['parts'][0]['kinds']}")
        em_meta = [e["value"] for e in em_res["parts"][0]["evidence"] if e["field"] == "email_meta"]
        check("eml_meta_threaded_att", em_meta == [{"has_attachments": True, "attachment_count": 1, "threaded": True, "from": "sender@example.invalid", "subject": "Re: Generic notice EMLKEY9"}], f"meta={em_meta}")
        em_mo = extract(eml_path, "email", ocr=False, embed=False, stride=5000, native_text=False)
        check("eml_metadata_only", em_mo["parts"][0]["method"] == "metadata" and em_mo["parts"][0]["text"] == "", f"mo={em_mo}")

        # Structured web & spreadsheets: csv (semicolon), nested json, html (strip script), xml (ns + XXE refusal), xlsx (2 sheets).
        csv_p = td_path / "semi.csv"
        csv_p.write_text("k;v\nCSVTOK7;42\n", encoding="utf-8")
        csv_r = extract(csv_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
        check("csv_semi", "spreadsheet" in csv_r["parts"][0]["kinds"] and "CSVTOK7" in csv_r["parts"][0]["text"])

        json_p = td_path / "nested.json"
        json_p.write_text('{"a":{"b":[{"id":"JSONTOK7"}]}}', encoding="utf-8")
        json_r = extract(json_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
        check("json_nested", "structured" in json_r["parts"][0]["kinds"] and "JSONTOK7" in json_r["parts"][0]["text"])

        html_p = td_path / "page.html"
        html_p.write_text("<html><head><title>HTMTITLE7</title><style>HIDE_CSS{}</style></head><body><script>HIDE_JS()</script><p>VISBODY7</p></body></html>", encoding="utf-8")
        html_r = extract(html_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
        htxt = html_r["parts"][0]["text"]
        check("html_strip", "webpage" in html_r["parts"][0]["kinds"] and "HTMTITLE7" in htxt and "VISBODY7" in htxt and "HIDE_JS" not in htxt and "HIDE_CSS" not in htxt)

        xml_p = td_path / "ns.xml"
        xml_p.write_text('<?xml version="1.0"?><ns:root xmlns:ns="urn:test"><ns:item id="XMLTOK7">ok</ns:item></ns:root>', encoding="utf-8")
        xml_r = extract(xml_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
        check("xml_ns", "structured" in xml_r["parts"][0]["kinds"] and "XMLTOK7" in xml_r["parts"][0]["text"] and "ns:item" not in xml_r["parts"][0]["text"])

        xxe_p = td_path / "xxe.xml"
        xxe_p.write_text('<!DOCTYPE x [<!ENTITY foo "bar">]><x>&foo;</x>', encoding="utf-8")
        try:
            extract(xxe_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
            check("xml_xxe_rejected", False, "did not raise xml_unsafe")
        except ValueError as exc:
            check("xml_xxe_rejected", str(exc) == "xml_unsafe", f"exc={exc}")

        import zipfile as _zf
        xlsx_p = td_path / "two.xlsx"
        with _zf.ZipFile(xlsx_p, "w") as zfh:
            zfh.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="S1" sheetId="1"/><sheet name="S2" sheetId="2"/></sheets></workbook>')
            zfh.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>SHAREDTOK7</t></si></sst>')
            zfh.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>')
            zfh.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>INLINETOK7</t></is></c></row></sheetData></worksheet>')
        xr = extract(xlsx_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
        x_all = "\n".join(p["text"] for p in xr["parts"])
        x_locs = [(p["locator"].get("type"), p["locator"].get("sheet"), p["locator"].get("name")) for p in xr["parts"]]
        check("xlsx_2sheet", len(xr["parts"]) == 2 and x_locs == [("sheet", 1, "S1"), ("sheet", 2, "S2")] and "spreadsheet" in xr["parts"][1]["kinds"] and "SHAREDTOK7" in x_all and "INLINETOK7" in x_all, f"locs={x_locs}")

        # Safe read-only archives (.zip with traversal entry + .tar; never extracted to disk).
        zip_p = td_path / "safe.zip"
        with _zf.ZipFile(zip_p, "w") as zfh:
            zfh.writestr("nested/dir/ZIPMEM7.dat", b"payload")
            zfh.writestr("../escape.txt", b"bad")
        zr = extract(zip_p, "archive", ocr=False, embed=False, stride=5000, native_text=True)
        zmeta = [e["value"] for e in zr["parts"][0]["evidence"] if e["field"] == "archive_meta"]
        check("zip_readonly_inventory", "archive" in zr["parts"][0]["kinds"] and "ZIPMEM7.dat" in zr["parts"][0]["text"] and zmeta and zmeta[0]["unsafe_path_count"] == 1 and not (td_path.parent / "escape.txt").exists(), f"zmeta={zmeta}")
        zmo = extract(zip_p, "archive", ocr=False, embed=False, stride=5000, native_text=False)
        check("zip_metadata_only", zmo["parts"][0]["method"] == "metadata" and zmo["parts"][0]["text"] == "")

        import io as _io, tarfile as _tf
        tar_p = td_path / "safe.tar"
        with _tf.open(tar_p, "w") as tfh:
            data_b = b"hello"
            ti = _tf.TarInfo("dir/TARMEM7.txt")
            ti.size = len(data_b)
            tfh.addfile(ti, _io.BytesIO(data_b))
        tr = extract(tar_p, "archive", ocr=False, embed=False, stride=5000, native_text=True)
        check("tar_readonly_inventory", "archive" in tr["parts"][0]["kinds"] and "TARMEM7.txt" in tr["parts"][0]["text"])

        # Verifier R1 regression tests:
        # 1. Strictly read-only .mbox (0o444) with 2 messages (never rb+).
        import os as _os
        mbox_p = td_path / "thread.mbox"
        mbox_p.write_bytes(
            b"From sender1@example.invalid Tue Dec 22 12:00:00 2026\n"
            b"From: a@example.invalid\nSubject: First MBOXONE9\nDate: Tue, 22 Dec 2026 12:00:00 +0000\n\n"
            b"Body one MBOXBODY1\n\n"
            b"From sender2@example.invalid Tue Dec 22 13:00:00 2026\n"
            b"From: b@example.invalid\nSubject: Second MBOXTWO9\nDate: Tue, 22 Dec 2026 13:00:00 +0000\n\n"
            b"Body two MBOXBODY2\n"
        )
        _os.chmod(mbox_p, 0o444)
        mb_res = extract(mbox_p, "email", ocr=False, embed=False, stride=5000, native_text=True)
        mb_locs = [(p["locator"].get("type"), p["locator"].get("message")) for p in mb_res["parts"]]
        mb_meta2 = [e["value"] for e in mb_res["parts"][1]["evidence"] if e["field"] == "email_meta"][0]
        check("mbox_readonly_2msgs", len(mb_res["parts"]) == 2 and mb_locs == [("message", 1), ("message", 2)] and "MBOXONE9" in mb_res["parts"][0]["text"] and "MBOXTWO9" in mb_res["parts"][1]["text"] and mb_meta2.get("subject") == "Second MBOXTWO9" and "b@example.invalid" in mb_meta2.get("from", ""), f"locs={mb_locs} meta={mb_meta2}")

        # 2. Inline non-text email part (image/png) without filename skips decoding cleanly.
        inl_p = td_path / "inline_bin.eml"
        inl_p.write_bytes(
            b"From: a@example.invalid\nSubject: Inline IMG\nMIME-Version: 1.0\n"
            b"Content-Type: multipart/mixed; boundary=\"MB\"\n\n"
            b"--MB\nContent-Type: text/plain\n\nKeep INLINETEXT9\n"
            b"--MB\nContent-Type: image/png\nContent-Transfer-Encoding: base64\n\n"
            b"iVBORw0KGgo=\n--MB--\n"
        )
        inl_res = extract(inl_p, "email", ocr=False, embed=False, stride=5000, native_text=True)
        check("email_skips_inline_nontext", "INLINETEXT9" in inl_res["parts"][0]["text"])

        # 3. UTF-16 XML XXE/DTD refused (encoding-independent Expat guard).
        xxe16_p = td_path / "xxe16.xml"
        xxe16_p.write_bytes('<?xml version="1.0" encoding="utf-16"?><!DOCTYPE x [<!ENTITY foo "bar">]><x>&foo;</x>'.encode("utf-16"))
        try:
            extract(xxe16_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
            check("xml_utf16_xxe_rejected", False, "did not raise xml_unsafe")
        except ValueError as exc:
            check("xml_utf16_xxe_rejected", str(exc) == "xml_unsafe", f"exc={exc}")

        # 4. XML elem.tail preserved & HTML <title> not duplicated.
        tail_p = td_path / "tail.xml"
        tail_p.write_text("<root><a/>TAILTOK9</root>", encoding="utf-8")
        tail_r = extract(tail_p, "document", ocr=False, embed=False, stride=5000, native_text=True)
        check("xml_tail_preserved", "TAILTOK9" in tail_r["parts"][0]["text"])
        check("html_title_not_duplicated", htxt.count("HTMTITLE7") == 1, f"count={htxt.count('HTMTITLE7')}")

        # 5. XLSX numeric worksheet order (sheet2 before sheet10) + bounded member reader.
        xlsx_num = td_path / "num.xlsx"
        with _zf.ZipFile(xlsx_num, "w") as zfh:
            zfh.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="S1" sheetId="1"/><sheet name="S2" sheetId="2"/><sheet name="S10" sheetId="10"/></sheets></workbook>')
            zfh.writestr("xl/worksheets/sheet10.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="inlineStr"><is><t>LAST10</t></is></c></row></sheetData></worksheet>')
            zfh.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="inlineStr"><is><t>FIRST2</t></is></c></row></sheetData></worksheet>')
            zfh.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="inlineStr"><is><t>ZERO1</t></is></c></row></sheetData></worksheet>')
        xn_r = extract(xlsx_num, "document", ocr=False, embed=False, stride=5000, native_text=True)
        xn_txt = "\n".join(p["text"] for p in xn_r["parts"])
        check("xlsx_numeric_sheet_order", len(xn_r["parts"]) == 3 and xn_txt.find("ZERO1") < xn_txt.find("FIRST2") < xn_txt.find("LAST10"), f"txt={xn_txt!r}")

        xlsx_ns = td_path / "prefixed.xlsx"
        with _zf.ZipFile(xlsx_ns, "w") as zfh:
            zfh.writestr("xl/workbook.xml", '<x:workbook xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><x:sheets><x:sheet name="Prefixed" sheetId="1"/></x:sheets></x:workbook>')
            zfh.writestr("xl/worksheets/sheet1.xml", '<x:worksheet xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><x:sheetData><x:row><x:c t="inlineStr"><x:is><x:t>PREFTOK9</x:t></x:is></x:c></x:row></x:sheetData></x:worksheet>')
        xns_r = extract(xlsx_ns, "document", ocr=False, embed=False, stride=5000, native_text=True)
        check("xlsx_prefixed_ns", "PREFTOK9" in xns_r["parts"][0]["text"] and "Sheet: Prefixed" in xns_r["parts"][0]["text"], f"txt={xns_r['parts'][0]['text']!r}")

        _read_zip_member_bounded = w["_read_zip_member_bounded"]
        bomb_p = td_path / "cap.zip"
        with _zf.ZipFile(bomb_p, "w", compression=_zf.ZIP_DEFLATED) as zfh:
            zfh.writestr("big.xml", b"A" * 100000)
        with _zf.ZipFile(bomb_p, "r") as zfh:
            try:
                _read_zip_member_bounded(zfh, "big.xml", max_member_bytes=4096)
                check("zip_member_bounded_cap", False, "did not raise zip_limit")
            except ValueError as exc:
                check("zip_member_bounded_cap", str(exc) == "zip_limit", f"exc={exc}")

        # 6. .tgz streaming archive inventory with symlink counted and never extracted.
        tgz_p = td_path / "safe.tgz"
        with _tf.open(tgz_p, "w:gz") as tfh:
            b2 = b"tgzdata"
            ti1 = _tf.TarInfo("dir/TGZMEM7.txt")
            ti1.size = len(b2)
            tfh.addfile(ti1, _io.BytesIO(b2))
            ti2 = _tf.TarInfo("dir/link_out")
            ti2.type = _tf.SYMTYPE
            ti2.linkname = "/etc/passwd"
            tfh.addfile(ti2)
        tgz_r = extract(tgz_p, "archive", ocr=False, embed=False, stride=5000, native_text=True)
        tgz_meta = [e["value"] for e in tgz_r["parts"][0]["evidence"] if e["field"] == "archive_meta"]
        check("tgz_streaming_symlink_counted", "TGZMEM7.txt" in tgz_r["parts"][0]["text"] and tgz_meta and tgz_meta[0]["symlink_members"] == 1 and not (td_path / "dir" / "link_out").exists(), f"meta={tgz_meta}")

        # 7. Phase 4 messy PDFs: hybrid Bates-stamped scan, 90-deg rotated scan, multi-page legal/invoice propagation.
        def _build_pdf(pages_spec, out_path):
            import io as _pio
            objs = []
            def _add(b):
                objs.append(b)
                return len(objs)
            fid = _add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
            pp = _add(b"")
            pids = []
            esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            for spec in pages_spec:
                pw, ph = 612, 792
                res, cparts = [], []
                if spec.get("image") is not None:
                    im = spec["image"]
                    buf = _pio.BytesIO()
                    im.save(buf, format="JPEG", quality=88)
                    jpg = buf.getvalue()
                    iid = _add(
                        f"<< /Type /XObject /Subtype /Image /Width {im.size[0]} /Height {im.size[1]} "
                        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpg)} >>\nstream\n".encode("ascii")
                        + jpg + b"\nendstream"
                    )
                    res.append(f"/XObject << /Im0 {iid} 0 R >>")
                    cparts.append(f"q {pw} 0 0 {ph} 0 0 cm /Im0 Do Q\n")
                if spec.get("text_lines"):
                    res.append(f"/Font << /F1 {fid} 0 R >>")
                    y = spec.get("text_y", 720)
                    fsz = spec.get("font_size", 11)
                    tb = ["BT", f"/F1 {fsz} Tf", f"72 {y} Td"]
                    for idx, ln in enumerate(spec["text_lines"]):
                        if idx > 0:
                            tb.append("0 -16 Td")
                        tb.append(f"({esc(ln)}) Tj")
                    tb.append("ET\n")
                    cparts.append("\n".join(tb))
                cb = "".join(cparts).encode("latin-1", "replace")
                cid = _add(f"<< /Length {len(cb)} >>\nstream\n".encode("ascii") + cb + b"\nendstream")
                pids.append(_add(f"<< /Type /Page /Parent {pp} 0 R /MediaBox [0 0 {pw} {ph}] /Resources << {' '.join(res)} >> /Contents {cid} 0 R >>".encode("ascii")))
            objs[pp - 1] = f"<< /Type /Pages /Kids [ {' '.join(f'{p} 0 R' for p in pids)} ] /Count {len(pids)} >>".encode("ascii")
            cat = _add(f"<< /Type /Catalog /Pages {pp} 0 R >>".encode("ascii"))
            out = bytearray(b"%PDF-1.4\n")
            offs = [0]
            for i, b in enumerate(objs, 1):
                offs.append(len(out))
                out.extend(f"{i} 0 obj\n".encode("ascii") + b + b"\nendobj\n")
            xp = len(out)
            out.extend(f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode("ascii"))
            for o in offs[1:]:
                out.extend(f"{o:010d} 00000 n \n".encode("ascii"))
            out.extend(f"trailer\n<< /Size {len(objs)+1} /Root {cat} 0 R >>\nstartxref\n{xp}\n%%EOF\n".encode("ascii"))
            out_path.write_bytes(out)

        from PIL import Image as _PImg, ImageDraw as _PDraw, ImageFont as _PFont
        def _pfont(sz):
            for fn in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc"):
                if Path(fn).exists():
                    return _PFont.truetype(fn, sz)
            return _PFont.load_default(size=sz)
        def _scan_img(lines, rotate_cw=0):
            im = _PImg.new("RGB", (1275, 1650), (252, 250, 245))
            dr = _PDraw.Draw(im)
            fnt = _pfont(32)
            y = 120
            for ln in lines:
                dr.text((90, y), ln, fill=(25, 25, 25), font=fnt)
                y += 56
            return im.rotate(-rotate_cw, expand=True) if rotate_cw else im

        lease_pdf = td_path / "hybrid_lease.pdf"
        _build_pdf([
            {"text_lines": ["COMMERCIAL LEASE AGREEMENT", "Landlord: Fictional Properties LLC", "Tenant: Fictional Studio Inc."]},
            {"image": _scan_img([
                "SECTION 8. TERMINATION AND DEFAULT",
                "Tenant shall have a 14 day cure period and thirty days",
                "written notice prior to termination under governing law.",
            ]), "text_lines": ["Page 2 of 3 - Confidential"], "text_y": 24, "font_size": 9},
            {"image": _scan_img([
                "ADDENDUM A - PARKING ALLOCATION",
                "Tenant receives fourteen reserved parking spaces",
                "adjacent to Loading Dock 7.",
            ], rotate_cw=90)},
        ], lease_pdf)
        lr = extract(lease_pdf, "document", ocr=True, embed=False, stride=5000, native_text=True)
        check("hybrid_bates_pdf_ocr", "cure period" in lr["parts"][1]["text"].lower() and "Page 2 of 3 - Confidential" in lr["parts"][1]["text"], repr(lr["parts"][1]["text"][:120]))
        check("rotated_90_pdf_scan_ocr", "parking allocation" in lr["parts"][2]["text"].lower(), repr(lr["parts"][2]["text"][:120]))
        check("multipage_legal_kind_propagated", all("legal" in p["kinds"] for p in lr["parts"]), str([p["kinds"] for p in lr["parts"]]))

        inv2_pdf = td_path / "twopage_inv.pdf"
        _build_pdf([
            {"image": _scan_img(["FICTIONAL ELECTRIC CO", "INVOICE #9001", "Circuit 14 panel work $1,200.00"])},
            {"image": _scan_img(["INVOICE #9001 Page 2 of 2", "Subtotal: $1,840.00", "TOTAL DUE: $1,840.00", "Payment terms: Net thirty days"])},
        ], inv2_pdf)
        ir = extract(inv2_pdf, "document", ocr=True, embed=False, stride=5000, native_text=True)
        inv_totals = [e["value"]["decimal"] for p in ir["parts"] for e in p["evidence"] if e.get("field") == "total_candidate"]
        check("twopage_invoice_kind_propagated", all("invoice" in p["kinds"] for p in ir["parts"]), str([p["kinds"] for p in ir["parts"]]))
        check("twopage_invoice_total_extracted", "1840.00" in inv_totals, str(inv_totals))

        # Loop ledger checks (0o600, non-content, outside Git).
        work = td_path / "ledger_work"
        rec = record_loop(
            work,
            loop_num=1,
            phase=1,
            rattleproject_task="a27d40273c51",
            hypothesis="Baseline worker_extract regression suite",
            decision="baseline",
        )
        assert rec["ok"] is True
        lp = Path(rec["ledger_path"])
        assert lp.is_file() and (lp.stat().st_mode & 0o777) == 0o600
        st = summarize_loops(work)
        assert st["total_entries"] == 1 and st["unique_loops_logged"] == 1
        for bad_kwargs in (
            dict(loop_num=True, phase=1, rattleproject_task="x", hypothesis="y", decision="keep"),
            dict(loop_num=1, phase=False, rattleproject_task="x", hypothesis="y", decision="keep"),
            dict(loop_num=1, phase=1, rattleproject_task="x", hypothesis="y", decision="keep", public100_metrics={"text": "bad"}),
        ):
            try:
                record_loop(work, **bad_kwargs)
            except ValueError:
                pass
            else:
                raise AssertionError(f"record_loop failed to reject {bad_kwargs}")
        try:
            record_loop(REPO, loop_num=1, phase=1, rattleproject_task="x", hypothesis="y", decision="keep")
        except ValueError:
            pass
        else:
            raise AssertionError("record_loop failed to refuse repo checkout")

        # Q-T8: small-angle deskew recovers tilted receipt date cleanly without external dependencies
        sk_im = Image.new("RGB", (820, 600), (238, 235, 226))
        sk_dr = ImageDraw.Draw(sk_im)
        for idx, ln in enumerate([
            "GENERIC ROOFING",
            "Date: 04/12/2025",
            "Cap & flashing repair",
            "Materials & labor   $315.00",
            "TOTAL PAID          $315.00",
        ]):
            sk_dr.text((70, 80 + idx * 78), ln, fill=(125, 125, 120), font=_font(28))
        sk_tilted = sk_im.rotate(-5, resample=Image.BICUBIC, fillcolor=(238, 235, 226))
        ds_im, ds_deg = w["_deskew_light_doc"](sk_tilted)
        check("deskew_detects_tilt", ds_im is not None and 3.0 <= ds_deg <= 7.0, f"deg={ds_deg}")
        sk_txt = w["recognize"](sk_tilted)
        check("deskew_recovers_date", "04/12/2025" in sk_txt and "315.00" in sk_txt, f"txt={sk_txt!r}")
        for mode in ("RGBA", "P"):
            conv_im = sk_tilted.convert(mode)
            ds_m, deg_m = w["_deskew_light_doc"](conv_im)
            check(f"deskew_mode_{mode}", ds_m is not None and ds_m.mode == "RGB" and 2.0 <= abs(deg_m) <= 10.0, f"mode={ds_m.mode if ds_m else None} deg={deg_m}")

        # Q-T9: 90-deg rotated low-contrast scan chooses right-side-up text over upside-down gibberish
        r90_im = Image.new("RGB", (1275, 1650), (235, 234, 228))
        r90_dr = ImageDraw.Draw(r90_im)
        for idx, ln in enumerate([
            "SECTION 9 - CANCELLATION AND ARBITRATION",
            "Primary Contact: Maya Lin",
            "Cancellation penalty $950.00 if terminated within 15 days.",
            "All disputes resolved by arbitration in Travis County, Texas.",
        ]):
            r90_dr.text((90, 220 + idx * 105), ln, fill=(135, 135, 130), font=_font(32))
        r90_txt = w["recognize"](r90_im.rotate(90, expand=True))
        check("rot90_picks_upright", "Maya Lin" in r90_txt and "Travis County" in r90_txt, f"txt={r90_txt!r}")

    if failures:
        print(f"worker_extract FAILED ({len(failures)}):")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("Passed tests/worker_extract.py")


if __name__ == "__main__":
    main()
