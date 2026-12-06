#!/usr/bin/env python3
"""Pay-cycle document automation (payslips, payment advice, client invoices).

Reads one pay cycle from CSV (or a Google Sheets CSV export), locks FX rates from
the European Central Bank daily reference feed at run time, and generates:
  * a PDF payslip and a PDF payment advice per contractor (in pay currency)
  * a PDF invoice per client (in the client's billing currency)
  * an .eml DRAFT per contractor with both PDFs attached (never sent)
  * run_log.json with locked rates, totals, validation errors and outputs
  * slack_summary.json (posted only if SLACK_WEBHOOK_URL is set and --post-slack)
Records that fail validation are skipped and reported; nothing goes out unreviewed.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from email.message import EmailMessage
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
REQUIRED = ["contractor_id", "name", "email", "client", "client_billing_currency", "pay_currency",
            "unit", "units", "rate", "rate_currency", "deductions", "bill_rate", "pay_date", "reference"]
CENT = Decimal("0.01")
COMPANY = "Example Staffing Co."


def money(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_ecb(xml_text: str) -> tuple[str, dict[str, Decimal]]:
    root = ET.fromstring(xml_text)
    rates, day = {"EUR": Decimal(1)}, None
    for el in root.iter():
        if el.tag.endswith("Cube") and "time" in el.attrib:
            day = el.attrib["time"]
        if el.tag.endswith("Cube") and "currency" in el.attrib:
            rates[el.attrib["currency"]] = Decimal(el.attrib["rate"])
    if not day or len(rates) < 2:
        raise ValueError("ECB feed did not contain rates")
    return day, rates


def fetch_rates(source: str | None) -> tuple[str, dict[str, Decimal], str]:
    if source and Path(source).exists():
        return (*parse_ecb(Path(source).read_text()), source)
    import requests
    r = requests.get(ECB_URL, timeout=30)
    r.raise_for_status()
    return (*parse_ecb(r.text), ECB_URL)


def convert(amount: Decimal, frm: str, to: str, rates: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    """Convert via EUR cross rates. Returns (converted, rate_used)."""
    rate = rates[to] / rates[frm]
    return money(amount * rate), rate.quantize(Decimal("0.000001"))


def validate(row: dict, rates: dict) -> list[str]:
    errs = [f"missing {k}" for k in REQUIRED if not (row.get(k) or "").strip()]
    for k in ("pay_currency", "rate_currency", "client_billing_currency"):
        c = (row.get(k) or "").strip()
        if c and c not in rates:
            errs.append(f"unknown currency {k}={c}")
    for k in ("units", "rate", "deductions", "bill_rate"):
        v = (row.get(k) or "").strip()
        if v:
            try:
                if Decimal(v) < 0:
                    errs.append(f"negative {k}")
            except Exception:  # noqa: BLE001
                errs.append(f"not a number {k}={v}")
    if not errs:
        gross = Decimal(row["units"]) * Decimal(row["rate"])
        if Decimal(row["deductions"]) > gross:
            errs.append("deductions exceed gross pay")
    return errs


def compute(row: dict, rates: dict) -> dict:
    gross_rc = money(Decimal(row["units"]) * Decimal(row["rate"]))
    ded_rc = money(Decimal(row["deductions"]))
    net_rc = gross_rc - ded_rc
    gross, fx = convert(gross_rc, row["rate_currency"], row["pay_currency"], rates)
    ded, _ = convert(ded_rc, row["rate_currency"], row["pay_currency"], rates)
    net = gross - ded
    bill_rc = money(Decimal(row["units"]) * Decimal(row["bill_rate"]))
    bill, bill_fx = convert(bill_rc, row["rate_currency"], row["client_billing_currency"], rates)
    return {"gross_rate_ccy": str(gross_rc), "deductions_rate_ccy": str(ded_rc), "net_rate_ccy": str(net_rc),
            "gross": str(gross), "deductions": str(ded), "net": str(net), "fx_pay": str(fx),
            "bill_amount": str(bill), "fx_bill": str(bill_fx)}


def _pdf(path: Path, title: str, subtitle: str, rows: list[list[str]], footer: str) -> None:
    st = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(path), pagesize=A4, title=title, author=COMPANY)
    t = Table(rows, colWidths=[220, 220])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3a5f")),
                           ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                           ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")]))
    doc.build([Paragraph(COMPANY, st["Title"]), Paragraph(title, st["Heading2"]), Paragraph(subtitle, st["Normal"]),
               Spacer(1, 12), t, Spacer(1, 16), Paragraph(footer, st["Italic"])])


def run(csv_path: Path, out: Path, rates_source: str | None, post_slack: bool = False) -> dict:
    day, rates, src = fetch_rates(rates_source)
    locked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for sub in ("payslips", "payment-advice", "invoices", "email-drafts"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    log = {"run_at_utc": locked_at, "fx_source": src, "fx_reference_date": day,
           "fx_rates_eur_base": {k: str(v) for k, v in sorted(rates.items())},
           "generated": [], "skipped": [], "invoices": []}
    invoices: dict[tuple, list] = defaultdict(list)
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            row = {k: (v or "").strip() for k, v in row.items()}
            errs = validate(row, rates)
            if errs:
                log["skipped"].append({"contractor_id": row.get("contractor_id"), "errors": errs})
                continue
            c = compute(row, rates)
            cid, pc = row["contractor_id"], row["pay_currency"]
            fx_note = f"FX locked {day} (ECB reference) at run {locked_at}: 1 {row['rate_currency']} = {c['fx_pay']} {pc}"
            slip = out / "payslips" / f"{cid}_{row['reference']}.pdf"
            _pdf(slip, f"Payslip - {row['reference']}", f"{row['name']} ({cid}) - client {row['client']}",
                 [["Item", f"Amount ({pc})"], [f"{row['units']} {row['unit']}s x {row['rate']} {row['rate_currency']}", c["gross"]],
                  ["Deductions", "-" + c["deductions"]], ["Net pay", c["net"]]], fx_note)
            adv = out / "payment-advice" / f"{cid}_{row['reference']}.pdf"
            _pdf(adv, "Payment advice", f"Payee: {row['name']} ({cid})",
                 [["Field", "Value"], ["Amount", f"{c['net']} {pc}"], ["Payment date", row["pay_date"]],
                  ["Reference", f"{row['reference']}-{cid}"], ["Total", f"{c['net']} {pc}"]], fx_note)
            msg = EmailMessage()
            msg["To"], msg["From"] = row["email"], "payroll@example.com"
            msg["Subject"] = f"Your payslip and payment advice - {row['reference']}"
            msg["X-Unsent"] = "1"  # opens as a draft in most mail clients
            msg.set_content(f"Hi {row['name'].split()[0]},\n\nAttached are your payslip and payment advice for "
                            f"{row['reference']}. Net pay: {c['net']} {pc}, paid on {row['pay_date']}.\n\n{fx_note}\n")
            for p in (slip, adv):
                msg.add_attachment(p.read_bytes(), maintype="application", subtype="pdf", filename=p.name)
            draft = out / "email-drafts" / f"{cid}_{row['reference']}.eml"
            draft.write_bytes(bytes(msg))
            invoices[(row["client"], row["client_billing_currency"], row["reference"], row["pay_date"])].append((row, c))
            log["generated"].append({"contractor_id": cid, **c, "pay_currency": pc,
                                     "files": [str(p.relative_to(out)) for p in (slip, adv, draft)]})
    for n, ((client, ccy, ref, pay_date), items) in enumerate(sorted(invoices.items()), 1):
        total = sum(Decimal(c["bill_amount"]) for _, c in items)
        num = f"INV-{ref}-{n:03d}"
        rows = [["Line", f"Amount ({ccy})"]] + [[f"{r['name']}: {r['units']} {r['unit']}s", c["bill_amount"]] for r, c in items]
        rows.append(["Total due", str(money(total))])
        path = out / "invoices" / f"{num}.pdf"
        _pdf(path, f"Invoice {num}", f"Bill to: {client} - due 30 days after {pay_date}", rows,
             f"Amounts converted at ECB reference rates of {day}, locked at {locked_at}.")
        log["invoices"].append({"invoice": num, "client": client, "currency": ccy, "total": str(money(total)),
                                "file": str(path.relative_to(out))})
    summary = {"text": f"Pay cycle run {locked_at}: {len(log['generated'])} payslips, {len(log['invoices'])} invoices, "
                       f"{len(log['skipped'])} records need attention.",
               "invoices": log["invoices"], "needs_attention": log["skipped"]}
    (out / "slack_summary.json").write_text(json.dumps(summary, indent=2))
    hook = os.environ.get("SLACK_WEBHOOK_URL")
    if post_slack and hook:
        import requests
        requests.post(hook, json={"text": summary["text"]}, timeout=20).raise_for_status()
        log["slack_posted"] = True
    (out / "run_log.json").write_text(json.dumps(log, indent=2))
    return log


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", type=Path)
    ap.add_argument("--out", type=Path, default=Path("sample-output"))
    ap.add_argument("--rates", help="path to a saved ECB XML (default: fetch live)")
    ap.add_argument("--post-slack", action="store_true")
    a = ap.parse_args(argv)
    log = run(a.csv, a.out, a.rates, a.post_slack)
    print(json.dumps({"generated": len(log["generated"]), "invoices": len(log["invoices"]),
                      "skipped": log["skipped"], "fx_date": log["fx_reference_date"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
