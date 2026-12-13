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
