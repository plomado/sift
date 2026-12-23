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
        ("Total Due 100.00", []),
        ("Total rounding 0.02", []),
    ):
        got = [(e["value"]["decimal"], e["value"]["currency"]) for e in w["total_candidates"](line)]
        check(f"tc:{line!r}", got == expected, f"got={got} expected={expected}")

    paid_vs_tot = _totals(w, "Total 42.18\nTotal Paid 50.00\nChange 7.82")
    check("total_paid_does_not_drop_total", Decimal("42.18") in paid_vs_tot, f"got={paid_vs_tot}")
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

    if failures:
        print(f"worker_extract FAILED ({len(failures)}):")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("Passed tests/worker_extract.py")


if __name__ == "__main__":
    main()
