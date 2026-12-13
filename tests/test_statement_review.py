import json

import pytest

from src.data.fundamental_collector import collect_fundamentals_for_symbol
from src.data.market_store import MarketStore
from tests.test_fiscal_repair import Client, row, seed, store


def collect(db, sym, rows, dataset="income"):
    return collect_fundamentals_for_symbol(sym, client=Client(rows), store=db,
        observed_at="2026-12-13", dataset_keys=[dataset])[dataset]


# 2026-12-13 FMP window, in EUR millions. Retain the dates and one metric per table.
DATES = ["2026-09-30", "2026-06-28", "2026-03-29", "2025-12-31",
         "2025-09-28", "2025-06-29", "2025-03-30", "2024-12-31"]


def window():
    return [dict(date=d, fiscalYear=d[:4], period=f"Q{int(d[5:7])//3}",
                 cik="0000000000", reportedCurrency="EUR") for d in DATES]


def established():
    return [dict(r, date=r["date"][:8]+"30" if r["period"] == "Q2" else r["date"],
                 cik="0000937966") for r in window()[1:]]


def test_asml_zero_cik_before_reviewed_date(store):
    for ds, field, values in [
        ("income", "revenue", [11662, 9326.5, 8766.9, 9718.1, 7516, 7691.7, 7741.5, 9262.8]),
        ("balance", "totalAssets", [58981.2, 50214.8, 48060.5, 50566.6, 45097.1, 44849.1, 45478.8, 48589.6]),
        ("cashflow", "operatingCashFlow", [11797.6, 1703.1, -2185.6, 11410.3, 559.1, 1346, -58.6, 9544.8]),
    ]:
        table = MarketStore._VINTAGE_STATEMENT_TABLES[ds]
        seed(store, table, established(), "ASML")
        rows = [dict(r, **{field: round(v*1e6)}) for r, v in zip(window(), values)]
        assert collect(store, "ASML", rows, ds) == "ok"
        saved = store._get_rows(table, "ASML", limit=0)
        assert len(saved) == 8 and saved[0]["date"] == "2026-09-27"
        assert {r["cik"] for r in saved} == {"0000937966"}
        assert rows[0]["cik"] == "0000000000"


@pytest.mark.parametrize("defect", ["multi", "master", "few", "currency", "gap"])
def test_no_blind_cik_inheritance(store, defect):
    old = established()
    if defect == "multi":
        old[-1]["cik"] = "123"
    if defect == "master":
        store._get_conn().execute("INSERT INTO security_master(symbol,cik,eligible,reason,updated_at) "
                                  "VALUES('ASML','123',1,'test','2026-12-12')")
        store._get_conn().commit()
    seed(store, "income_quarterly", old, "ASML")
    incoming = window()
    if defect == "currency":
        incoming[0]["reportedCurrency"] = "USD"
    if defect == "gap":
        incoming[1]["date"] = "2026-06-09"
    assert collect(store, "ASML", incoming[:4] if defect == "few" else incoming) == "fetch_failed"


@pytest.mark.parametrize("sym,rows", [
    ("SONY", [dict(row(), fiscalYear="2025")]),
    ("NTSK", [dict(row(), fiscalYear="2027")]),
    ("BNY", [row(revenue=1), row(revenue=2)]),
    ("FUT", [row("2026-12-31")]),
    ("SPOT", [dict(row(), reportedCurrency="EUR")]),
    ("COST", [row("2025-10-02", revenue=100, costOfRevenue=48)]),
])
def test_rejected_windows_quarantined(store, tmp_path, sym, rows):
    store.upsert_income(sym, [row(revenue=100, costOfRevenue=40)])
    assert collect(store, sym, rows) == "fetch_failed"
    path, = (tmp_path / "statement-quarantine").glob("*.json")
    assert len(path.stem) == 64 and json.loads(path.read_text())["rows"] == rows
    assert store.get_income(sym)[0]["cost_of_revenue"] == 40


def test_zero_in_history_does_not_conflict_with_single_positive_cik(store):
    old = established()
    old[1]["cik"] = "0000000000"
    seed(store, "income_quarterly", old, "ASML")
    assert collect(store, "ASML", window()) == "ok"
    assert {r["cik"] for r in store.get_income("ASML")} == {"0000937966"}
