import json
import subprocess
import sys

import pytest

from src.data.prosperity_review import write_review, validate_ledger


def test_ticket_validates_and_can_be_explicitly_added(tmp_path):
    diff = dict(field="cost_of_revenue", actual=1008000000, expected=207000000, fiscal_date="2025-09-30",
                currency="USD", cik="0001682852", disclosed_at="2025-11-06",
                source="https://www.sec.gov/Archives/edgar/data/1682852/000168285225000075/mrna-20250930.htm")
    day = "2026-12-12"
    write_review(tmp_path, day, {"MRNA": {"status": "mismatch", "differences": [diff]}})
    ticket = tmp_path / f"review-{day}.json"
    candidate, = json.loads(ticket.read_text())["candidates"]
    cmd = [sys.executable, "scripts/calibration_ledger.py"]
    subprocess.run(cmd + ["validate", str(ticket)], check=True)
    ledger = tmp_path / "ledger.json"
    ledger.write_text("[]")
    subprocess.run(cmd + ["add", "--ticket", str(ticket), "--id", candidate["id"], "--ledger", str(ledger)], check=True)
    assert json.loads(ledger.read_text()) == [candidate]
    assert candidate["after"] == {"cost_of_revenue": 207000000}
    with pytest.raises(ValueError):
        validate_ledger([dict(candidate, disclosed_at="2025-09-30")])
    with pytest.raises(ValueError):
        validate_ledger([candidate, candidate])


def test_confirmed_correction_keeps_accounting_identity(tmp_path):
    from src.data.sec_reconcile import reconcile_symbol
    from tests.test_sec_reconcile import fixture, DAY
    rows, facts = fixture()
    rows[0].update(cost_of_revenue=80, gross_profit=20)
    result = reconcile_symbol(rows, facts, as_of=DAY, overrides={})
    write_review(tmp_path, DAY, {"ABC": result})
    candidate, = json.loads((tmp_path / f"review-{DAY}.json").read_text())["candidates"]
    assert candidate["before"] == {"revenue": 100, "cost_of_revenue": 80, "gross_profit": 20}
    assert candidate["after"] == {"revenue": 100, "cost_of_revenue": 40, "gross_profit": 60}


@pytest.mark.parametrize("old_fcf", [15, None])
def test_same_quarter_multiple_differences_yield_one_entry_per_table(tmp_path, old_fcf):
    from src.data.sec_reconcile import reconcile_symbol, TAGS
    from tests.test_sec_reconcile import fixture, DAY
    rows, facts = fixture()
    rows[0].update(revenue=110, cost_of_revenue=60, gross_profit=50,
                   operating_cash_flow=20, capital_expenditure=-5, free_cash_flow=old_fcf)
    rows[1].update(revenue=120, gross_profit=80)
    facts["facts"]["us-gaap"][TAGS["revenue"][0]]["units"]["USD"][3]["filed"] = "2026-03-01"
    result = reconcile_symbol(rows, facts, as_of=DAY, overrides={})
    assert len(result["differences"]) == 5
    write_review(tmp_path, DAY, {"ABC": result})
    entries = json.loads((tmp_path / f"review-{DAY}.json").read_text())["candidates"]
    assert len(validate_ledger(entries)) == 3
    current = {e["table"]: e for e in entries if e["fiscal_date"] == "2025-12-31"}
    assert current["income"]["disclosed_at"] == "2026-03-01"
    assert current["income"]["before"] == dict(revenue=110, cost_of_revenue=60, gross_profit=50)
    assert current["income"]["after"] == dict(revenue=100, cost_of_revenue=40, gross_profit=60)
    assert current["cashflow"]["before"] == dict(operating_cash_flow=20, capital_expenditure=-5, free_cash_flow=old_fcf)
    assert current["cashflow"]["after"] == dict(operating_cash_flow=12, capital_expenditure=-2, free_cash_flow=10)
