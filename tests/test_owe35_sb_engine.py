"""TDD tests for OWE-35 single-bucket 12%-capped engine (`sb_engine.py`)."""
from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from backtest.theme_crowding.sb_engine import (
    ADMISSION_QUARTERS,
    CAP_WEIGHT,
    DEFAULT_MANIFEST_PATH,
    HYST_MAIN,
    HYST_ZERO,
    build_basket_capped_series,
    compute_quarterly_admission,
    load_pool,
    project_capped,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MARKET_DB = REPO_ROOT / "data" / "market.db"


def _make_weekdays(start: date, n_days: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < n_days:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


def _make_synth_shared(
    calendar: list[str],
    syms: list[str],
    closes: dict[str, np.ndarray],
    mcaps: dict[str, np.ndarray],
    raw_mcap_dates: dict[str, list[str]],
    *,
    opens_on: dict[str, np.ndarray] | None = None,
    dvs: dict[str, np.ndarray] | None = None,
    revs: dict[str, np.ndarray] | None = None,
    cum_bars: dict[str, np.ndarray] | None = None,
    spy_ret: np.ndarray | None = None,
    mkt_tot_dv: np.ndarray | None = None,
) -> dict:
    n = len(calendar)
    cal_idx = {d: i for i, d in enumerate(calendar)}
    if cum_bars is None:
        cum_bars = {s: np.arange(1, n + 1, dtype=int) + 50 for s in syms}
    if opens_on is None:
        opens_on = {s: np.zeros(n, dtype=float) for s in syms}
    if dvs is None:
        dvs = {s: np.full(n, 1e8, dtype=float) for s in syms}
    if revs is None:
        revs = {s: np.full(n, 1e9, dtype=float) for s in syms}
    if spy_ret is None:
        spy_ret = np.zeros(n, dtype=float)
        spy_ret[0] = np.nan
    if mkt_tot_dv is None:
        mkt_tot_dv = np.full(n, 1e11, dtype=float)

    return {
        "all_syms": set(syms) | {"SPY", "QQQ"},
        "calendar": calendar,
        "n_days": n,
        "cal_idx": cal_idx,
        "causal_adj_close_matrix": closes,
        "causal_cum_bars_matrix": cum_bars,
        "causal_mcap_matrix": mcaps,
        "raw_mcap_dates": raw_mcap_dates,
        "on_ret_matrix": opens_on,
        "dv_matrix": dvs,
        "rev_matrix": revs,
        "mkt_tot_dv": mkt_tot_dv,
        "spy_ret": spy_ret,
    }


def test_project_capped_waterfilling_invariants() -> None:
    # 1 giant among 10 -> giant capped at 0.12, remaining 9 share 0.88 proportionally
    mc = np.array([1000.0] + [10.0] * 9, dtype=float)
    w = project_capped(mc, cap=0.12)
    assert abs(float(np.sum(w)) - 1.0) < 1e-12
    assert float(np.max(w)) <= 0.12 + 1e-12
    assert w[0] == pytest.approx(0.12, abs=1e-12)
    assert np.allclose(w[1:], 0.88 / 9.0, atol=1e-12)

    # 2 giants cascading cap (second only exceeds 0.12 after first is capped)
    mc2 = np.array([500.0, 120.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0], dtype=float)
    w2 = project_capped(mc2, cap=0.12)
    assert abs(float(np.sum(w2)) - 1.0) < 1e-12
    assert w2[0] == pytest.approx(0.12, abs=1e-12)
    assert w2[1] == pytest.approx(0.12, abs=1e-12)
    assert np.allclose(w2[2:], 0.76 / 8.0, atol=1e-12)

    # Small N < 1/cap -> effective cap is 1/N (equal weight)
    mc_small = np.array([500.0, 50.0, 10.0, 10.0, 10.0], dtype=float)
    w_small = project_capped(mc_small, cap=0.12)
    assert abs(float(np.sum(w_small)) - 1.0) < 1e-12
    assert np.allclose(w_small, 0.20, atol=1e-12)

    # N = 1 -> weight = 1.0
    w1 = project_capped(np.array([42.0]), cap=0.12)
    assert w1.tolist() == pytest.approx([1.0], abs=1e-12)


def test_lossless_drift_halt_recovery_and_causal_rebalance() -> None:
    # Span across 2023Q1 into 2023Q2
    cal = _make_weekdays(date(2023, 3, 20), 20)
    n = len(cal)
    # Find quarter boundary (first April trading day)
    q2_idx = next(i for i, d in enumerate(cal) if d.startswith("2023-04-"))
    assert q2_idx >= 5

    # Two stocks: A and B (cap = max(0.12, 0.5) = 0.50 -> equal weight 0.5/0.5)
    c_a = np.full(n, 100.0, dtype=float)
    c_b = np.full(n, 100.0, dtype=float)
    # Day 1: A stays 100, B stays 100
    # Day 2: A halts (NaN close, NaN overnight) -> v_A stays 0.5; B stays 100 -> cov_ret = 0.5 < 0.70 -> b_ret=NaN
    # Day 3: A resumes at 120 -> lossless v_A = 0.5 * (120/100) = 0.60, V_prev = 1.0, V_cur = 1.10 -> b_ret = +10%!
    c_a[2] = np.nan
    c_a[3:] = 120.0
    # After q2_idx: B jumps to 110
    c_b[q2_idx:] = 110.0

    on_a = np.zeros(n, dtype=float)
    on_a[2] = np.nan
    on_b = np.full(n, 0.01, dtype=float)

    mc_a = np.full(n, 100e9, dtype=float)
    mc_b = np.full(n, 50e9, dtype=float)
    raw_dates = {"A": list(cal), "B": list(cal)}

    shared = _make_synth_shared(
        cal,
        ["A", "B"],
        {"A": c_a, "B": c_b},
        {"A": mc_a, "B": mc_b},
        raw_dates,
        opens_on={"A": on_a, "B": on_b},
    )
    res = build_basket_capped_series(
        shared,
        basket_id="SYNTH_2",
        members=["A", "B"],
        dual_map={},
        snapshots=None,
        cap=CAP_WEIGHT,
        require_full=False,
    )
    # Day 1 is first active day (t_r = 1 using t_r - 1 = 0)
    assert res["first_active_idx"] == 1
    # Day 2: A halted -> cov_ret = 0.5 < 0.70 -> b_ret[2] is NaN, b_on[2] is NaN
    assert np.isnan(res["b_ret"][2])
    assert np.isnan(res["b_on"][2])
    # Day 3: A resumes at 120 -> lossless recovery! V_prev = 0.5+0.5=1.0, V_cur = 0.6+0.5=1.1 -> b_ret[3] == 0.10
    assert res["b_ret"][3] == pytest.approx(0.10, abs=1e-12)
    # Day 4: Wo_A = 0.6/1.1, Wo_B = 0.5/1.1, b_on[4] = Wo_A*0 + Wo_B*0.01
    assert res["b_on"][4] == pytest.approx((0.5 / 1.1) * 0.01, abs=1e-12)
    # On q2_idx: re-capped back to 0.5/0.5 at q2_idx-1 close (P0_A=120, P0_B=100);
    # at q2_idx close: A=120 (1.0x), B=110 (1.1x) -> b_ret[q2_idx] = 0.5*0 + 0.5*0.10 = 0.05!
    assert res["b_ret"][q2_idx] == pytest.approx(0.05, abs=1e-12)

    # Causality check: mutating prices/mcaps AFTER q2_idx must NOT change q2_idx rebalance weights or b_ret[q2_idx]
    c_a_mut = c_a.copy()
    mc_a_mut = mc_a.copy()
    c_a_mut[q2_idx + 1 :] = 999.0
    mc_a_mut[q2_idx:] = 1e15
    shared_mut = _make_synth_shared(
        cal,
        ["A", "B"],
        {"A": c_a_mut, "B": c_b},
        {"A": mc_a_mut, "B": mc_b},
        raw_dates,
        opens_on={"A": on_a, "B": on_b},
    )
    res_mut = build_basket_capped_series(
        shared_mut,
        basket_id="SYNTH_2",
        members=["A", "B"],
        dual_map={},
        snapshots=None,
        cap=CAP_WEIGHT,
        require_full=False,
    )
    assert res_mut["b_ret"][q2_idx] == pytest.approx(res["b_ret"][q2_idx], abs=1e-12)


def test_raw_mcap_15d_freshness_gate_and_empty_period_no_crash() -> None:
    cal = _make_weekdays(date(2023, 3, 1), 30)
    n = len(cal)
    q2_idx = next(i for i, d in enumerate(cal) if d.startswith("2023-04-"))

    # Stock STALE: raw mcap only on cal[0] (>20 calendar days before cal[q2_idx-1]),
    # even though bridged causal_mcap is still finite at q2_idx-3
    # Stock FRESH: raw mcap 10 calendar days before cal[q2_idx-1] and finite causal_mcap at q2_idx-2
    c = {"STALE": np.full(n, 100.0), "FRESH": np.full(n, 100.0)}
    mc_stale = np.full(n, np.nan)
    mc_stale[: q2_idx - 2] = 50e9  # within [q2_idx-5, q2_idx-1], yet raw_mcap_date is cal[0] (>15d stale!)
    mc_fresh = np.full(n, np.nan)
    mc_fresh[: q2_idx - 1] = 50e9
    raw_dates = {
        "STALE": [cal[0]],
        "FRESH": [cal[q2_idx - 6]],  # ~8 calendar days before cal[q2_idx-1] (<= 15d)
    }
    shared = _make_synth_shared(
        cal,
        ["STALE", "FRESH"],
        c,
        {"STALE": mc_stale, "FRESH": mc_fresh},
        raw_dates,
    )
    res = build_basket_capped_series(
        shared,
        basket_id="SYNTH_FRESH",
        members=["STALE", "FRESH"],
        dual_map={},
        snapshots=None,
        require_full=False,
    )
    # At q2_idx rebalance, ONLY FRESH should be eligible (STALE rejected by raw_mcap > 15d)
    assert res["rebal_n_elig"][cal[q2_idx]] == 1
    assert res["rebal_members"][cal[q2_idx]] == ["FRESH"]

    # Empty period: cum_bars < 30 everywhere -> zero eligible, must NOT raise ZeroDivisionError
    cum_zero = {"STALE": np.zeros(n, dtype=int), "FRESH": np.zeros(n, dtype=int)}
    shared_empty = _make_synth_shared(
        cal,
        ["STALE", "FRESH"],
        c,
        {"STALE": mc_stale, "FRESH": mc_fresh},
        raw_dates,
        cum_bars=cum_zero,
    )
    res_empty = build_basket_capped_series(
        shared_empty,
        basket_id="SYNTH_EMPTY",
        members=["STALE", "FRESH"],
        dual_map={},
        snapshots=None,
        require_full=False,
    )
    assert res_empty["first_active_idx"] is None
    assert np.all(np.isnan(res_empty["b_ret"]))


def test_pit_etf_disclosure_next_day_effective_and_pre_first_empty() -> None:
    cal = _make_weekdays(date(2021, 11, 15), 20)
    n = len(cal)
    disc1 = cal[5]   # disclosure date 1
    disc2 = cal[12]  # disclosure date 2 adds B
    c_a = np.linspace(100.0, 119.0, n)
    c_b = np.linspace(50.0, 69.0, n)
    mc_a = np.full(n, 100e9)
    mc_b = np.full(n, 100e9)
    shared = _make_synth_shared(
        cal,
        ["A", "B"],
        {"A": c_a, "B": c_b},
        {"A": mc_a, "B": mc_b},
        {"A": list(cal), "B": list(cal)},
    )
    snaps = [
        (disc1, ["A"], []),
        (disc2, ["A", "B"], []),
    ]
    res = build_basket_capped_series(
        shared,
        basket_id="SOX_SYNTH",
        members=["A", "B"],
        dual_map={},
        snapshots=snaps,
        require_full=False,
    )
    # Before disc1 AND on disc1 itself (index 0..5), strictly empty (no early return!)
    assert np.all(np.isnan(res["b_ret"][:6]))
    assert res["first_active_idx"] == 6
    # On index 6 (first trading day with calendar[i-1] >= disc1), active with ["A"] only
    assert res["rebal_members"][cal[6]] == ["A"]
    assert res["b_ret"][6] == pytest.approx(c_a[6] / c_a[5] - 1.0, abs=1e-12)
    # On disc2 (index 12), still ["A"] only; on index 13, ["A", "B"] enters!
    assert res["b_ret"][12] == pytest.approx(c_a[12] / c_a[11] - 1.0, abs=1e-12)
    assert res["rebal_members"][cal[13]] == ["A", "B"]
    exp_ret_13 = 0.5 * (c_a[13] / c_a[12] - 1.0) + 0.5 * (c_b[13] / c_b[12] - 1.0)
    assert res["b_ret"][13] == pytest.approx(exp_ret_13, abs=1e-12)


def test_subindicators_dual_class_and_70pct_gate() -> None:
    cal = _make_weekdays(date(2023, 1, 2), 15)
    n = len(cal)
    c = {"GOOG": np.full(n, 100.0), "GOOGL": np.full(n, 100.0), "MSFT": np.full(n, 100.0)}
    mc = {"GOOG": np.full(n, 200e9), "GOOGL": np.full(n, 200e9), "MSFT": np.full(n, 200e9)}
    dv = {"GOOG": np.full(n, 3e9), "GOOGL": np.full(n, 2e9), "MSFT": np.full(n, 4e9)}
    rev = {"GOOG": np.full(n, 40e9), "GOOGL": np.full(n, 40e9), "MSFT": np.full(n, 60e9)}
    # On day 5, MSFT rev is NaN -> W_val = 0.50 < 0.70 -> sp_1d[5] must be NaN
    rev["MSFT"][5] = np.nan
    # On day 6, MSFT dv is NaN -> W_trn = 0.50 < 0.70 -> trn_1d[6], dvs_1d[6], dvs_cap_1d[6] must be NaN
    dv["MSFT"][6] = np.nan

    shared = _make_synth_shared(
        cal,
        ["GOOG", "GOOGL", "MSFT"],
        c,
        mc,
        {"GOOG": list(cal), "GOOGL": list(cal), "MSFT": list(cal)},
        dvs=dv,
        revs=rev,
        mkt_tot_dv=np.full(n, 100e9),
    )
    res = build_basket_capped_series(
        shared,
        basket_id="DUAL_TEST",
        members=["GOOG", "MSFT"],
        dual_map={"GOOG": ["GOOGL"]},
        snapshots=None,
        require_full=False,
    )
    # Day 1: equal weight 0.5/0.5; GOOG DV* = 3B + 2B = 5B, MSFT DV* = 4B
    # trn_1d = 0.5*(5/200) + 0.5*(4/200) = 4.5/200 = 0.0225
    assert res["trn_1d"][1] == pytest.approx(0.0225, abs=1e-12)
    # sp_1d = 0.5*(40/200) + 0.5*(60/200) = 0.25
    assert res["sp_1d"][1] == pytest.approx(0.25, abs=1e-12)
    # dvs_1d = (5B + 4B) / 100B = 0.09
    assert res["dvs_1d"][1] == pytest.approx(0.09, abs=1e-12)
    # dvs_cap_1d = 0.0225 * (200B + 200B) / 100B = 0.09 (exact equality under equal mcap)
    assert res["dvs_cap_1d"][1] == pytest.approx(0.09, abs=1e-12)
    # Day 5: < 70% val coverage -> NaN
    assert np.isnan(res["sp_1d"][5])
    # Day 6: < 70% trn coverage -> NaN
    assert np.isnan(res["trn_1d"][6])
    assert np.isnan(res["dvs_1d"][6])
    assert np.isnan(res["dvs_cap_1d"][6])


def test_quarterly_admission_ex_ante_unknown_and_vol_floor() -> None:
    # Build synthetic calendar from 2022-10-03 to 2025-04-15 (covers 2024Q1..2025Q2 with >252 prior bars)
    cal = _make_weekdays(date(2022, 10, 3), 660)
    n = len(cal)
    rng = np.random.default_rng(7)
    # QQQ annualized vol ~ 16% (below 20% floor!)
    qqq_ret = rng.normal(0.0, 0.16 / math.sqrt(252.0), size=n)
    qqq_ret[0] = np.nan
    # Basket A: annualized vol ~ 18% (above QQQ 16%, BELOW 20% absolute floor -> MUST BE REJECTED!)
    b_low_vol = rng.normal(0.0, 0.18 / math.sqrt(252.0), size=n)
    b_low_vol[0] = np.nan
    # Basket B: annualized vol ~ 30% (above max(QQQ, 20%) -> ADMITTED if N_elig >= 8)
    b_hi_vol = rng.normal(0.0, 0.30 / math.sqrt(252.0), size=n)
    b_hi_vol[0] = np.nan

    q_starts = {}
    for i in range(1, n):
        ym_prev = (int(cal[i - 1][:4]), (int(cal[i - 1][5:7]) - 1) // 3 + 1)
        ym_cur = (int(cal[i][:4]), (int(cal[i][5:7]) - 1) // 3 + 1)
        if ym_cur != ym_prev:
            q_starts[f"{ym_cur[0]}Q{ym_cur[1]}"] = i

    rebal_n_10 = {cal[idx]: 10 for idx in q_starts.values()}
    rebal_n_5 = {cal[idx]: 5 for idx in q_starts.values()}

    adm_low = compute_quarterly_admission(cal, b_low_vol, qqq_ret, rebal_n_10, quarters=("2024Q1", "2024Q2"))
    assert adm_low["2024Q1"]["status"] == "REJECTED"
    assert adm_low["2024Q1"]["admitted"] is False

    adm_hi = compute_quarterly_admission(cal, b_hi_vol, qqq_ret, rebal_n_10, quarters=("2024Q1", "2024Q2"))
    assert adm_hi["2024Q1"]["status"] == "ADMITTED"
    assert adm_hi["2024Q1"]["admitted"] is True

    # Narrow bucket (N_elig = 5 < 8): formal rejected, vol_only_ref admitted!
    adm_narrow = compute_quarterly_admission(cal, b_hi_vol, qqq_ret, rebal_n_5, quarters=("2024Q1",))
    assert adm_narrow["2024Q1"]["admitted"] is False
    assert adm_narrow["2024Q1"]["vol_only_ref"] is True

    # Ex-ante causality: mutating returns >= t_q must NOT change 2024Q1 decision
    b_hi_mut = b_hi_vol.copy()
    b_hi_mut[q_starts["2024Q1"] :] = 0.0
    adm_hi_mut = compute_quarterly_admission(cal, b_hi_mut, qqq_ret, rebal_n_10, quarters=("2024Q1",))
    assert adm_hi_mut["2024Q1"] == adm_hi["2024Q1"]

    # Up to 12 NaNs in QQQ return window (240/252 finite) -> still ADMITTED using the 240 finite bars
    t_q1 = q_starts["2024Q1"]
    qqq_240 = qqq_ret.copy()
    qqq_240[t_q1 - 12 : t_q1] = np.nan
    adm_240 = compute_quarterly_admission(cal, b_hi_vol, qqq_240, rebal_n_10, quarters=("2024Q1",))
    expected_q240 = float(np.std(qqq_ret[t_q1 - 252 : t_q1 - 12], ddof=1) * math.sqrt(252.0))
    assert adm_240["2024Q1"]["status"] == "ADMITTED"
    assert adm_240["2024Q1"]["admitted"] is True
    assert adm_240["2024Q1"]["qqq_vol_252"] == pytest.approx(expected_q240, abs=1e-12)
    assert adm_240["2024Q1"]["vol_threshold"] == pytest.approx(max(expected_q240, 0.20), abs=1e-12)

    # 13 NaNs in QQQ return window (239/252 finite < 240) -> UNKNOWN & fail-closed
    qqq_bad = qqq_ret.copy()
    qqq_bad[t_q1 - 13 : t_q1] = np.nan
    adm_unk = compute_quarterly_admission(cal, b_hi_vol, qqq_bad, rebal_n_10, quarters=("2024Q1",))
    assert adm_unk["2024Q1"]["status"] == "UNKNOWN"
    assert adm_unk["2024Q1"]["reason"] == "qqq_missing"
    assert adm_unk["2024Q1"]["admitted"] is False
    assert adm_unk["2024Q1"]["vol_only_ref"] is False

    # < 240 finite b_ret bars in [t_q-252:t_q] -> UNKNOWN & fail-closed
    b_sparse = b_hi_vol.copy()
    b_sparse[q_starts["2024Q1"] - 20 : q_starts["2024Q1"] - 5] = np.nan  # 15 NaNs -> 237 finite < 240
    adm_sp = compute_quarterly_admission(cal, b_sparse, qqq_ret, rebal_n_10, quarters=("2024Q1",))
    assert adm_sp["2024Q1"]["status"] == "UNKNOWN"
    assert adm_sp["2024Q1"]["admitted"] is False


def test_load_pool_real_db_and_tamper_rejection(tmp_path: Path) -> None:
    pool = load_pool(MARKET_DB)
    assert len(pool["groups"]["MAIN_20"]) == 20
    assert len(pool["groups"]["NARROW_11"]) == 11
    assert len(pool["groups"]["SEMI_5"]) == 5
    assert pool["groups"]["PIT_ANCHORS"] == ["SOX", "QQQ"]

    # Zero overlap checks
    main_sets = [set(pool["baskets"][bid]["members"]) for bid in pool["groups"]["MAIN_20"]]
    assert sum(len(s) for s in main_sets) == len(set().union(*main_sets))
    narrow_sets = [set(pool["baskets"][bid]["members"]) for bid in pool["groups"]["NARROW_11"]]
    assert sum(len(s) for s in narrow_sets) == len(set().union(*narrow_sets))
    assert set().union(*main_sets).isdisjoint(set().union(*narrow_sets))

    semi_parent = set(pool["baskets"]["l1_semiconductor"]["members"])
    for bid in pool["groups"]["SEMI_5"]:
        assert set(pool["baskets"][bid]["members"]).issubset(semi_parent)

    for anchor in ("SOX", "QQQ"):
        assert pool["pit_anchors"][anchor]["fdh_period_count"] >= 19
        assert pool["pit_anchors"][anchor]["first_disclosure_date"] < "2022-01-01"

    # Tampered manifest must fail loudly
    tampered = json.loads(DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    tampered["baskets"]["gold_precious_metals"]["members"].pop()
    bad_path = tmp_path / "bad_manifest.json"
    bad_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest|mismatch|sha256"):
        load_pool(MARKET_DB, manifest_path=bad_path)


def test_unit_break_repair_and_corrupt_vintage_fail_closed() -> None:
    import sqlite3
    from backtest.theme_crowding.sb_engine import _collect_ttm_audit_counts, repair_unit_breaks_causal

    cal = ["2026-08-25", "2026-08-26", "2026-08-27", "2026-08-28", "2026-08-31"]
    # Case A: 2-for-1 unaligned split on day 2 (raw close 100->50, raw mcap stays 100B, ok[2]=False)
    rc_split = np.array([100.0, 100.0, 50.0, 51.0, 52.0])
    ok_split = np.array([True, True, False, True, True])
    cac_split = np.array([100.0, 100.0, np.nan, 51.0, 52.0])
    mc_split = {0: 100e9, 1: 100e9, 2: 100e9, 3: 102e9, 4: 104e9}
    star_s, breaks_s, true_s = repair_unit_breaks_causal(rc_split, ok_split, cac_split, mc_split)
    assert breaks_s == [2] and true_s == []
    # Break day flat-carries at 100.0; next day 51/50 = +2% -> 102.0!
    assert star_s[2] == pytest.approx(100.0, abs=1e-12)
    assert star_s[3] == pytest.approx(102.0, abs=1e-12)
    assert star_s[4] == pytest.approx(104.0, abs=1e-12)

    # Case B: True 2.5x jump (raw close 100->250 AND raw mcap 10B->25B, ok[2]=False) -> filled continuously!
    rc_true = np.array([100.0, 100.0, 250.0, 260.0, 260.0])
    ok_true = np.array([True, True, False, True, True])
    cac_true = np.array([100.0, 100.0, np.nan, 260.0, 260.0])
    mc_true = {0: 10e9, 1: 10e9, 2: 25e9, 3: 26e9, 4: 26e9}
    star_t, breaks_t, true_t = repair_unit_breaks_causal(rc_true, ok_true, cac_true, mc_true)
    assert breaks_t == [] and true_t == [2]
    assert star_t[2] == pytest.approx(250.0, abs=1e-12)
    assert star_t[3] == pytest.approx(260.0, abs=1e-12)

    # Case C: Halt 100 -> NaN -> 120 -> NOT a unit break, preserves exact 1.20x recovery!
    rc_halt = np.array([100.0, 100.0, np.nan, 120.0, 120.0])
    ok_halt = np.array([True, True, False, True, True])
    cac_halt = np.array([100.0, 100.0, np.nan, 120.0, 120.0])
    star_h, breaks_h, true_h = repair_unit_breaks_causal(rc_halt, ok_halt, cac_halt, {0: 10e9, 1: 10e9, 3: 12e9})
    assert breaks_h == [] and true_h == []
    assert np.isnan(star_h[2])
    assert star_h[3] == pytest.approx(120.0, abs=1e-12)

    # Live-DB check: PCVX true -45.64% drop on 2025-03-31 must stay finite & retained in 2025-04-01 biotech rebal
    if MARKET_DB.is_file():
        from backtest.theme_crowding.sb_engine import load_sb_shared_market

        pool = load_pool(MARKET_DB)
        shared = load_sb_shared_market(MARKET_DB, pool)
        ci = shared["cal_idx"]
        t_drop = ci["2025-03-31"]
        assert math.isfinite(float(shared["causal_adj_close_matrix"]["PCVX"][t_drop]))
        assert math.isfinite(float(shared["dv_matrix"]["PCVX"][t_drop]))
        ret_pcvx = float(shared["causal_adj_close_matrix"]["PCVX"][t_drop] / shared["causal_adj_close_matrix"]["PCVX"][t_drop - 1] - 1.0)
        assert ret_pcvx == pytest.approx(-0.4564, abs=0.01)
        bio = build_basket_capped_series(
            shared,
            basket_id="innovative_biotech",
            members=pool["baskets"]["innovative_biotech"]["members"],
            dual_map=pool["dual_map"],
            snapshots=None,
            require_full=False,
        )
        w_q2 = bio["rebal_weights"]["2025-04-01"]
        # Pre-drop ~2.16% * (1 - 0.4564) -> ~1.174% post-drop weight retained on 2025-04-01!
        assert "PCVX" in w_q2 and w_q2["PCVX"] == pytest.approx(0.01174, abs=0.002)

    # Corrupt fundamental_vintage JSON must raise ValueError (fail-closed)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE fundamental_current_archive (symbol TEXT, original_date TEXT, source_table TEXT, reason TEXT)")
    conn.execute("CREATE TABLE fmp_earnings (symbol TEXT, fiscal_date TEXT, announce_date TEXT)")
    conn.execute("CREATE TABLE fundamental_vintage (symbol TEXT, fiscal_date TEXT, observed_at TEXT, filing_date TEXT, accepted_date TEXT, statement TEXT, payload TEXT)")
    conn.execute("CREATE TABLE income_quarterly (symbol TEXT, date TEXT, filing_date TEXT, accepted_date TEXT, revenue REAL)")
    conn.execute("INSERT INTO fundamental_vintage VALUES ('AAPL', '2025-03-31', '2025-05-01', '2025-05-01', '2025-05-01', 'income', '{corrupt json')")
    with pytest.raises(ValueError, match="Corrupt fundamental_vintage"):
        _collect_ttm_audit_counts(conn, ["AAPL"], "2026-11-27")
    conn.close()


def test_dedup_ohlcv_after_filters_duplicate_rows_across_gaps_and_tracks_last_price_date(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    import sqlite3
    from backtest.theme_crowding import sb_engine

    dates = _make_weekdays(date(2026, 11, 23), 10)
    cutoff = dates[4]
    db_path = tmp_path / "dedup_market.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE daily_price (
            symbol TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL,
            close REAL, volume REAL, change REAL, change_pct REAL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE income_quarterly (
            date TEXT NOT NULL, symbol TEXT NOT NULL, reported_currency TEXT, cik TEXT,
            filing_date TEXT, accepted_date TEXT, fiscal_year TEXT, period TEXT,
            revenue REAL, net_income REAL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE historical_market_cap (
            symbol TEXT NOT NULL, date TEXT NOT NULL, market_cap REAL NOT NULL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE fmp_earnings (
            symbol TEXT NOT NULL, announce_date TEXT NOT NULL, fiscal_date TEXT,
            PRIMARY KEY (symbol, announce_date)
        );
        CREATE TABLE security_master (
            symbol TEXT PRIMARY KEY, cik TEXT, company_name TEXT, exchange TEXT,
            is_etf INTEGER NOT NULL DEFAULT 0, is_fund INTEGER NOT NULL DEFAULT 0,
            is_adr INTEGER NOT NULL DEFAULT 0, share_class_of TEXT,
            eligible INTEGER NOT NULL, reason TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE fundamental_vintage (
            symbol TEXT NOT NULL, statement TEXT NOT NULL, fiscal_date TEXT NOT NULL,
            observed_at TEXT NOT NULL, filing_date TEXT, accepted_date TEXT,
            content_hash TEXT NOT NULL, vintage_quality TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY (symbol, statement, fiscal_date, observed_at)
        );
        CREATE TABLE fundamental_current_archive (
            archive_id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL, archived_at TEXT NOT NULL,
            source_table TEXT NOT NULL, symbol TEXT NOT NULL, original_date TEXT NOT NULL,
            reason TEXT NOT NULL, context TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE fx_daily (
            currency TEXT NOT NULL, date TEXT NOT NULL, usd_per_unit REAL NOT NULL,
            source_symbol TEXT NOT NULL, source TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY (currency, date)
        );
        CREATE TABLE fmp_stock_splits (
            symbol TEXT NOT NULL, date TEXT NOT NULL, numerator REAL NOT NULL,
            denominator REAL NOT NULL, split_type TEXT NOT NULL, source TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (symbol, date)
        );
        """
    )

    syms = ["SPY", "QQQ", "DUP", "DIFF", "ZERO"]
    for s in syms:
        is_etf = 1 if s in {"SPY", "QQQ"} else 0
        conn.execute(
            "INSERT INTO security_master(symbol, company_name, exchange, is_etf, is_fund, is_adr, share_class_of, eligible, reason, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (s, s, "NASDAQ", is_etf, 0, 0, None, 1, "ok", "2026-01-01"),
        )

    dp_rows = []
    close_by_sym: dict[str, np.ndarray] = {s: np.full(len(dates), np.nan) for s in syms}
    for idx, d in enumerate(dates):
        p = 100.0 + idx
        dp_rows.append(("SPY", d, p, p + 1, p - 1, p, 1e6, 0.0, 0.0))
        dp_rows.append(("QQQ", d, p, p + 1, p - 1, p, 1e6, 0.0, 0.0))
        close_by_sym["SPY"][idx] = p
        close_by_sym["QQQ"][idx] = p
        # Pre-cutoff identical OHLCV on dates[2] and dates[3] (must NOT be filtered)
        if idx in (0, 1):
            dp_rows.append(("DUP", d, 10.0 + idx, 11.0, 9.0, 10.0 + idx, 1000.0, 0.0, 0.0))
            close_by_sym["DUP"][idx] = 10.0 + idx
        elif idx in (2, 3):
            dp_rows.append(("DUP", d, 12.0, 13.0, 11.0, 12.5, 1500.0, 0.0, 0.0))
            close_by_sym["DUP"][idx] = 12.5
        elif idx == 4:
            dp_rows.append(("DUP", d, 14.0, 15.0, 13.0, 14.5, 1600.0, 0.0, 0.0))
            close_by_sym["DUP"][idx] = 14.5
        elif idx == 5:
            dp_rows.append(("DUP", d, 20.0, 21.0, 19.0, 20.5, 2000.0, 0.0, 0.0))
            close_by_sym["DUP"][idx] = 20.5
        elif idx == 6:
            pass  # gap day (missing row)
        elif idx == 7:
            # Across-gap exact duplicate of dates[5] after cutoff
            dp_rows.append(("DUP", d, 20.0, 21.0, 19.0, 20.5, 2000.0, 0.0, 0.0))
            close_by_sym["DUP"][idx] = 20.5

        # DIFF: identical close & vol on dates[6], but high differs -> must NOT be filtered
        if idx <= 5:
            dp_rows.append(("DIFF", d, 20.0 + 0.1 * idx, 21.0, 19.0, 20.5, 2000.0, 0.0, 0.0))
            close_by_sym["DIFF"][idx] = 20.5
        elif idx == 6:
            dp_rows.append(("DIFF", d, 20.5, 22.0, 19.0, 20.5, 2000.0, 0.0, 0.0))
            close_by_sym["DIFF"][idx] = 20.5

        # ZERO: positive volume through dates[5], zero volume on dates[6]
        if idx <= 5:
            dp_rows.append(("ZERO", d, 30.0 + 0.1 * idx, 31.0, 29.0, 30.5, 5000.0, 0.0, 0.0))
            close_by_sym["ZERO"][idx] = 30.5
        elif idx == 6:
            dp_rows.append(("ZERO", d, 30.5, 30.5, 30.5, 30.5, 0.0, 0.0, 0.0))
            close_by_sym["ZERO"][idx] = 30.5

    conn.executemany("INSERT INTO daily_price VALUES (?,?,?,?,?,?,?,?,?)", dp_rows)
    conn.commit()
    conn.close()

    def _fake_load_shared(*_args, **_kwargs):
        return {
            "all_syms": set(syms),
            "calendar": list(dates),
            "n_days": len(dates),
            "cal_idx": {d: i for i, d in enumerate(dates)},
            "causal_prev_close_ok": {s: np.isfinite(close_by_sym[s]) for s in syms},
            "causal_adj_close_matrix": {s: close_by_sym[s].copy() for s in syms},
            "on_ret_matrix": {s: np.full(len(dates), 0.002, dtype=float) for s in syms},
        }

    monkeypatch.setattr(sb_engine, "load_shared_market", _fake_load_shared)

    pool = {"dual_map": {}, "wanted_syms": set(syms)}
    shared_off = sb_engine.load_sb_shared_market(db_path, pool)
    shared_on = sb_engine.load_sb_shared_market(db_path, pool, dedup_ohlcv_after=cutoff)

    # Default (dedup_ohlcv_after=None): DUP dates[7] is NOT filtered
    assert math.isfinite(float(shared_off["dv_matrix"]["DUP"][7]))
    assert math.isfinite(float(shared_off["causal_adj_close_matrix"]["DUP"][7]))
    assert shared_off["last_price_date"]["DUP"] == dates[7]

    # Enabled (dedup_ohlcv_after=cutoff):
    # 1. Pre-cutoff identical row dates[3] is NOT filtered
    assert math.isfinite(float(shared_on["dv_matrix"]["DUP"][3]))
    # 2. Across-gap post-cutoff duplicate dates[7] IS filtered completely
    assert np.isnan(shared_on["dv_matrix"]["DUP"][7])
    assert np.isnan(shared_on["causal_adj_close_matrix"]["DUP"][7])
    assert np.isnan(shared_on["on_ret_matrix"]["DUP"][7])
    assert dates[7] in shared_on["causal_suspect_dates"].get("DUP", set())
    assert shared_off["mkt_tot_dv"][7] - shared_on["mkt_tot_dv"][7] == pytest.approx(20.5 * 2000.0, abs=1e-6)
    assert shared_on["last_price_date"]["DUP"] == dates[5]

    # 3. DIFF (O/H/L differs) is NOT filtered
    assert math.isfinite(float(shared_on["dv_matrix"]["DIFF"][6]))
    assert dates[6] not in shared_on["causal_suspect_dates"].get("DIFF", set())
    assert shared_on["last_price_date"]["DIFF"] == dates[6]

    # 4. ZERO (volume=0 on dates[6]) does NOT advance last_price_date past dates[5]
    assert shared_on["last_price_date"]["ZERO"] == dates[5]
