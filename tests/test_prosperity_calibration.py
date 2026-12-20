from dataclasses import replace

from terminal.prosperity.calibration import LEDGER, calibrate
from terminal.prosperity.packet import build_packet, packet_leaks
from terminal.prosperity.statements import VisibleStatements
from terminal.prosperity.types import SymbolHistory
from tests.prosperity_fixtures import replay_cutoff


def test_cost_applies_from_source_date_and_only_to_exact_values():
    rule = next(r for r in LEDGER if r["symbol"] == "EXPD")
    row = dict(rule["before"], date=rule["fiscal_date"], cik=rule["cik"], symbol="EXPD",
               reported_currency="USD")
    v = VisibleStatements({"income": [row]}, "strict", None)
    assert calibrate("EXPD", v, "2026-11-02")[0] == v
    corrected, flags = calibrate("EXPD", v, "2026-11-03")
    assert corrected.rows["income"][0]["cost_of_revenue"] == 1939657000
    assert "calibrated" in flags and row["cost_of_revenue"] == 2430094000
    assert calibrate("EXPD", corrected, "2026-12-12") == (corrected, [])
    row["revenue"] += 1
    assert calibrate("EXPD", v, "2026-12-12") == (v, ["review_changed"])
    assert calibrate("OTHER", v, "2026-12-12") == (v, [])


def test_disclosure_requires_all_three_prior_rows_and_never_uses_late_observation(tmp_path):
    vintage = {}
    for rule in LEDGER:
        if rule["kind"] != "disclosure":
            continue
        common = dict(cik=rule["cik"], reported_currency="EUR", symbol="ASML")
        vintage[rule["table"]] = [
            dict(common, **rule["before"], _observed_at="2026-09-30T00:00:00Z"),
            dict(common, **rule["after"], date=rule["fiscal_date"], _observed_at="2026-12-14T00:00:00Z")]
    h = SymbolHistory("ASML", [], [], [], vintage, [], [], [], [], [], None, False)

    def packet(day):
        return build_packet(h, day, mode="replay", cutoff=replay_cutoff(day),
                            benchmark_closes=[], membership_basis="extended_membership")

    assert packet("2026-10-13").current_fiscal == "2026-06-28"
    p = packet("2026-12-12")
    q = p.quarters[-1]
    assert q.fiscal_date == "2026-09-27" and q.available_on == "2026-10-14"
    assert q.observed_on is None and q.availability_basis == "reviewed_disclosure"
    assert q.revenue == 11662000000 and q.capital_expenditure == -413300000
    assert not packet_leaks(p)
    assert packet_leaks(replace(p, quarters=(replace(q, observed_on="2026-12-14"),)))
    from src.data.prosperity_storage import prepare_board
    from src.data.prosperity_store import ProsperityStore
    from terminal.prosperity.factors import compute_factor_row
    from terminal.prosperity.kernel import score_board
    from terminal.prosperity.schemes import SCHEMES
    from tests.prosperity_fixtures import storage_inputs

    packets, factors, _, meta = storage_inputs(as_of=p.as_of)
    packets.append(p)
    factors.append(compute_factor_row(p))
    meta = replace(meta, mode="replay", members=meta.members + (p.symbol,),
                   source_evidence={**meta.source_evidence, "observed_at": None})
    scheme = SCHEMES["F2"]
    board = score_board(factors, scheme, as_of=p.as_of, code_version="test", frozen=None)
    stored = prepare_board(meta, board, scheme, packets, factors, names=dict.fromkeys(meta.members))
    with ProsperityStore(tmp_path / "prosperity.db", read_only=False) as store:
        key, = store.save_batch([stored])
        stock = next(s for s in store.get_board(key).stocks if s["symbol"] == "ASML")
        assert stock["quarters"][-1]["available_on"] == "2026-10-14"
        assert stock["quarters"][-1]["observed_on"] is None

    vintage["balance"][0]["total_assets"] += 1
    assert "review_changed" in packet("2026-12-12").flags
    assert packet("2026-12-12").current_fiscal == "2026-06-28"


def test_2026_12_20_sec_reconcile_calibrations_preserve_identities_and_pit():
    from datetime import date, timedelta

    targets = {
        "MU-cashflow-2026-12-03-ocf-capex": ("MU", "cashflow"),
        "MPC-income-2025-09-30-cost": ("MPC", "income"),
        "VRT-cashflow-2025-09-30-ocf-capex": ("VRT", "cashflow"),
        "CVX-income-2025-09-30-cost": ("CVX", "income"),
        "CRWD-cashflow-2025-10-31-capex": ("CRWD", "cashflow"),
    }
    by_id = {r["id"]: r for r in LEDGER}
    for entry_id, (symbol, table) in targets.items():
        rule = by_id[entry_id]
        row = dict(rule["before"], date=rule["fiscal_date"], cik=rule["cik"],
                   symbol=symbol, reported_currency=rule["currency"])
        v = VisibleStatements({table: [row]}, "strict", None)
        day_before = (date.fromisoformat(rule["disclosed_at"]) - timedelta(days=1)).isoformat()
        assert calibrate(symbol, v, day_before) == (v, [])
        corrected, flags = calibrate(symbol, v, rule["disclosed_at"])
        assert flags == ["calibrated"]
        out = corrected.rows[table][0]
        for k, val in rule["after"].items():
            assert out[k] == val
        if table == "income":
            assert out["revenue"] - out["cost_of_revenue"] == out["gross_profit"]
            assert (rule["before"]["gross_profit"] - rule["before"]["operating_expenses"]
                    == out["gross_profit"] - out["operating_expenses"])
        else:
            assert out["operating_cash_flow"] + out["capital_expenditure"] == out["free_cash_flow"]

