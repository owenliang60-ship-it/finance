import pytest
import requests

from src.data import sec_reconcile as sec

DAY = "2026-12-12"
FIELDS = dict(revenue=100, cost_of_revenue=40, operating_cash_flow=12, capital_expenditure=-2)


def fixture():
    rows, tags = [], {}
    for year in (2025, 2024):
        rows.append(dict(symbol="ABC", cik="0000000001", date=f"{year}-12-31", reported_currency="USD",
                         period="Q4", **FIELDS))
        for field, val in FIELDS.items():
            facts = tags.setdefault(sec.TAGS[field][0], {"units": {"USD": []}})["units"]["USD"]
            for i, (start, end) in enumerate([("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30"),
                                                 ("01-01", "12-31")], 1):
                cumulative = i == 4 or field in ("operating_cash_flow", "capital_expenditure")
                facts.append(dict(start=f"{year}-" + ("01-01" if cumulative else start), end=f"{year}-{end}",
                                  val=abs(val)*(i if cumulative else 1), filed=f"{year+1}-02-01",
                                  form="10-K" if i == 4 else "10-Q", accn="0000000001-26-000001"))
    return rows, {"cik": 1, "facts": {"us-gaap": tags}}


def check(rows, facts, overrides=None):
    return sec.reconcile_symbol(rows, facts, as_of=DAY, overrides=overrides or {})["status"]


def test_annual_less_three_quarters_and_cumulative_cash_flow():
    rows, facts = fixture()
    assert check(rows, facts) == "verified"
    assert check(rows[:1], facts) == "unverified"
    rows[0]["revenue"] = 100.5
    assert check(rows, facts) == "verified"
    rows[0]["revenue"] = 100.51
    assert check(rows, facts) == "mismatch"
    assert check(rows, facts, {"reviewed": rows.copy()}) == "verified"
    rows[0] = dict(rows[0], revenue=200)
    assert check(rows, facts, {"reviewed": [rows[1]]}) == "mismatch"


def test_missing_wrong_currency_and_late_facts_never_verify():
    rows, facts = fixture()
    tags = facts["facts"]["us-gaap"]
    units = tags[sec.TAGS["cost_of_revenue"][0]]["units"]
    units["USD"][-1]["filed"] = "2026-12-13"
    assert check(rows, facts) == "unverified"
    units["EUR"] = units.pop("USD")
    assert check(rows, facts) == "unverified"
    assert check(rows, {"facts": {"ifrs-full": {}}}) == "unverified"
    assert check(rows, None) == "unverified"


def test_mrna_mismatch_wins_over_missing():
    rows = [dict(symbol="MRNA", cik="0001682852", reported_currency="USD", date="2025-09-30",
                 cost_of_revenue=1008000000)]
    report = dict(start="2025-07-01", end="2025-09-30", filed="2025-11-06", form="10-Q",
                  val=207000000, accn="0001682852-25-000075")
    facts = {"cik": 1682852, "facts": {"us-gaap": {"CostOfRevenue": {"units": {"USD": [report]}}}}}
    result = sec.reconcile_symbol(rows, facts, as_of=DAY, overrides={})
    assert result["status"] == "mismatch"
    assert result["differences"][0]["actual"] == 1008000000
    assert result["differences"][0]["expected"] == 207000000


def test_fetch_cache_and_failure(tmp_path, monkeypatch):
    calls = []

    def get(*args, **kw):
        calls.append(args)
        if len(calls) > 1:
            raise requests.Timeout()
        return type("Response", (), {"status_code": 200, "json": lambda self: {"cik": 1}})()
    monkeypatch.setattr(requests, "get", get)
    for cik, expected in [(1, {"cik": 1}), (1, {"cik": 1}), (2, None)]:
        assert sec.fetch_companyfacts(cik, user_agent="test", cache_dir=tmp_path) == expected
    assert sec.fetch_companyfacts(1, user_agent="", cache_dir=tmp_path) is None
    assert len(calls) == 2


def test_no_agent_budget_and_403(monkeypatch, tmp_path):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    assert sec.run_reconcile(["ASML", "TSM"], None, as_of=DAY) == {
        x: {"status": "unverified"} for x in ("ASML", "TSM")}
    monkeypatch.setenv("SEC_USER_AGENT", "test")
    assert sec.run_reconcile(["X"], None, as_of=DAY, budget_seconds=0)["X"]["status"] == "unverified"
    monkeypatch.setattr(requests, "get", lambda *a, **k: type("Response", (), {"status_code": 403})())
    assert sec.fetch_companyfacts(1, user_agent="test", cache_dir=tmp_path) is None


def test_exemptions_apply_only_to_revenue():
    import json
    rows, facts = fixture()
    overrides = json.loads(sec.CONFIG.read_text())
    for symbol in ("GS", "XOM"):
        series = [dict(r, symbol=symbol, revenue=999) for r in rows]
        assert check(series, facts, overrides) == "verified"
        series[0]["cost_of_revenue"] = 1
        assert check(series, facts, overrides) == "mismatch"


def test_review_requires_complete_exact_values_and_prior_year():
    rows, facts = fixture()
    rows[0]["operating_cash_flow"] = None
    assert check(rows, facts, {"reviewed": list(rows)}) == "unverified"
    rows[0]["operating_cash_flow"] = 50
    prior = [dict(r) for r in rows]
    assert check(rows, facts, {"reviewed": prior}) == "verified"
    rows[0]["operating_cash_flow"] += 1
    assert check(rows, facts, {"reviewed": prior}) == "mismatch"


@pytest.mark.parametrize("field,part", [("revenue", 1), ("operating_cash_flow", 2)])
def test_derived_quarter_uses_latest_filed_amendment(field, part):
    rows, facts = fixture()
    records = facts["facts"]["us-gaap"][sec.TAGS[field][0]]["units"]["USD"]
    records.append(dict(records[part], val=records[part]["val"] + 1, filed="2026-04-10",
                        form="10-Q/A", accn="0000000001-26-000099"))
    assert sec.reconcile_symbol(rows, facts, as_of="2026-04-09", overrides={})["status"] == "verified"
    issue, = sec.reconcile_symbol(rows, facts, as_of=DAY, overrides={})["differences"]
    assert issue["expected"] == FIELDS[field] - 1
    assert issue["disclosed_at"] == "2026-04-10"
    assert issue["source"].endswith("0000000001-26-000099-index.htm")
