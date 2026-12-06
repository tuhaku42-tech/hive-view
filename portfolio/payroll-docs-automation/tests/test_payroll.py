import json, sys, email
from decimal import Decimal
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import payroll as p

XML = """<?xml version="1.0"?><gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<Cube><Cube time="2026-12-04"><Cube currency="USD" rate="1.10"/><Cube currency="GBP" rate="0.85"/><Cube currency="ZAR" rate="20.00"/></Cube></Cube></gesmes:Envelope>"""


def test_parse_and_convert():
    day, rates = p.parse_ecb(XML)
    assert day == "2026-12-04" and rates["EUR"] == 1
    amt, rate = p.convert(Decimal("100"), "USD", "GBP", rates)
    assert amt == Decimal("77.27") and rate == Decimal("0.772727")


def test_validation_catches_bad_rows():
    _, rates = p.parse_ecb(XML)
    errs = p.validate({"contractor_id": "X", "pay_currency": "XXX", "units": "-1"}, rates)
    assert any("unknown currency" in e for e in errs) and "negative units" in errs and "missing email" in errs


def test_end_to_end(tmp_path):
    xml = tmp_path / "ecb.xml"; xml.write_text(XML)
    log = p.run(ROOT / "sample_pay_cycle.csv", tmp_path / "o", str(xml))
    assert len(log["generated"]) == 4 and len(log["skipped"]) == 1 and len(log["invoices"]) == 2
    c1 = next(g for g in log["generated"] if g["contractor_id"] == "C-001")
    assert c1["gross"] == "5760.00" and c1["net"] == "5610.00"  # EUR->EUR
    for g in log["generated"]:
        for f in g["files"]:
            assert (tmp_path / "o" / f).stat().st_size > 500
    msg = email.message_from_bytes((tmp_path / "o" / log["generated"][0]["files"][2]).read_bytes())
    assert msg["X-Unsent"] == "1" and len([pt for pt in msg.walk() if pt.get_filename()]) == 2
    assert json.loads((tmp_path / "o" / "slack_summary.json").read_text())["needs_attention"]
