"""TDD tests for OWE-35 single-bucket turning-point study & strategy matrix (`sb_study.py`)."""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pytest

from backtest.theme_crowding.bt_strategies import simulate_portfolio
from backtest.theme_crowding.sb_study import (
    ALL_STRATEGIES,
    SELL_REENTRY_STRATEGIES,
    TURNING_POINT_KEYS,
    bh_fdr,
    build_earn_mask,
    build_fwd_valid_mask,
    build_strategy_target_series,
    detect_turning_points,
    evaluate_rule_card_gate,
    find_major_drawdowns,
    run_sync_shift_placebo,
    select_best_strategy_is,
    simulate_admitted_segments,
)


def _weekdays(start: date, n: int) -> list[str]:
    out = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


def test_detect_turning_points_e1_to_e8_born_lit_and_missing_gap() -> None:
    # Index 0..1: pre-signal
    # Index 2: first_signal_idx, already CROWDED (born_lit=True, ep1 starts with k_in=1)
    # 3: WARM (E3, k_out=1, born_lit)
    # 4: CROWDED (E4, k_in=2, born_lit)
    # 5: WARM (E5, k_out=2, born_lit)
    # 6: CROWDED (E4_ge2 only, k_in=3, born_lit)
    # 7: WARM (E5_ge2 & E5_ge3 only, k_out=3, born_lit)
    # 8: NEUTRAL (E6, born_lit)
    # 9: WARM (E1, fresh ep2)
    # 10: CROWDED (E2, k_in=1)
    # 11: WARM (E3, k_out=1)
    # 12: "" (missing score day -> must preserve state WARM, zero transitions!)
    # 13: CROWDED (E4, k_in=2)
    # 14: WARM (E5, k_out=2)
    # 15: NEUTRAL (E6)
    # 16: PULLBACK_HIGHVOL (E7)
    # 17: PULLBACK_HIGHVOL (no duplicate E7)
    # 18: COLD (E8)
    states = [
        "", "",
        "CROWDED", "WARM", "CROWDED", "WARM", "CROWDED", "WARM", "NEUTRAL",
        "WARM", "CROWDED", "WARM", "", "CROWDED", "WARM", "NEUTRAL",
        "PULLBACK_HIGHVOL", "PULLBACK_HIGHVOL", "COLD",
    ]
    tp = detect_turning_points(states, first_signal_idx=2)
    assert tp["events"]["E1"] == [9]
    assert tp["events"]["E2"] == [10]
    assert tp["events"]["E3"] == [3, 11]
    assert tp["events"]["E4"] == [4, 13]
    assert tp["events"]["E5"] == [5, 14]
    assert tp["events"]["E6"] == [8, 15]
    assert tp["events"]["E7"] == [16]
    assert tp["events"]["E8"] == [18]

    assert tp["extended"]["E4_ge2"] == [4, 6, 13]
    assert tp["extended"]["E5_ge2"] == [5, 7, 14]
    assert tp["extended"]["E5_ge3"] == [7]

    # Exclude born_lit removes indices 3..8 from E3/E4/E5/E6
    assert tp["events_excl_born_lit"]["E3"] == [11]
    assert tp["events_excl_born_lit"]["E4"] == [13]
    assert tp["events_excl_born_lit"]["E5"] == [14]
    assert tp["events_excl_born_lit"]["E6"] == [15]

    assert tp["summary"]["n_episodes"] == 2
    assert tp["summary"]["n_born_lit_episodes"] == 1
    assert tp["summary"]["n_red_in_total"] == 5  # born_lit start(1)+4+6 + 10+13
    assert tp["summary"]["n_red_out_total"] == 5  # 3+5+7 + 11+14


def test_find_major_drawdowns_15pct_dual_state_machine() -> None:
    nav = np.array([
        1.0, 1.0, 1.1, 1.2, 1.25, 1.0,   # idx 4 peak=1.25, idx 5=-20% (triggers seek trough)
        0.95, 0.90, 1.00, 1.05,          # idx 7 trough=0.90, idx 8=+11.1% >= 10% -> closes ep1 (p=4, v=7)
        1.10, 1.00, 1.12,                # shallow -9.1% dip -> ignored
        1.20, 1.30, 1.10, 1.00, 1.05,    # idx 14 peak=1.30, idx 16 trough=1.00 (-23.1%), tail un-rebounded -> closes ep2 (p=14, v=16)
    ], dtype=float)
    dds = find_major_drawdowns(nav, start_idx=0, dd_thresh=0.15, rebound_thresh=0.10)
    assert len(dds) == 2
    assert dds[0]["peak_idx"] == 4 and dds[0]["trough_idx"] == 7
    assert dds[0]["drawdown"] == pytest.approx(0.90 / 1.25 - 1.0, abs=1e-12)
    assert dds[1]["peak_idx"] == 14 and dds[1]["trough_idx"] == 16
    assert dds[1]["drawdown"] == pytest.approx(1.00 / 1.30 - 1.0, abs=1e-12)


def test_earn_mask_causality_and_fwd_valid_truncation() -> None:
    cal = _weekdays(date(2024, 1, 2), 180)
    n = len(cal)
    # Admit 2024Q1 and 2024Q3, reject 2024Q2
    adm = {
        "2024Q1": {"admitted": True},
        "2024Q2": {"admitted": False},
        "2024Q3": {"admitted": True},
        "2024Q4": {"admitted": False},
    }
    b_ret = np.full(n, 0.001, dtype=float)
    b_ret[0] = np.nan
    b_on = np.zeros(n, dtype=float)
    first_sig = 5
    em = build_earn_mask(cal, adm, first_signal_idx=first_sig, b_ret=b_ret)
    # Index 5 is first_signal_idx -> earn_mask[5] MUST be False, earn_mask[6] MUST be True
    assert not em[5]
    assert em[6]
    # Find last day of 2024Q1
    q1_end = max(i for i, d in enumerate(cal) if d < "2024-04-01")
    assert em[q1_end] and not em[q1_end + 1]

    # Forward valid mask for h=10, t1open: last_bar(t) = t + 10 must be <= q1_end
    fv_open, _ = build_fwd_valid_mask(cal, adm, em, b_ret, b_on, first_signal_idx=first_sig, horizon=10, entry="t1open")
    assert fv_open[q1_end - 10] is np.True_
    assert fv_open[q1_end - 9] is np.False_  # would spill into unadmitted 2024Q2!

    # For t1close: last_bar(t) = t + 11 must be <= q1_end
    fv_close, _ = build_fwd_valid_mask(cal, adm, em, b_ret, b_on, first_signal_idx=first_sig, horizon=10, entry="t1close")
    assert fv_close[q1_end - 11] is np.True_
    assert fv_close[q1_end - 10] is np.False_

    # Hard fail-closed if b_ret has NaN inside earn_mask
    b_ret_bad = b_ret.copy()
    b_ret_bad[10] = np.nan
    with pytest.raises(RuntimeError, match="earn_mask"):
        build_earn_mask(cal, adm, first_signal_idx=first_sig, b_ret=b_ret_bad)


def test_sync_shift_placebo_identity_and_bh_fdr() -> None:
    # Hand-check BH-FDR
    q = bh_fdr([0.005, 0.02, 0.04, 0.50])
    assert q[0] == pytest.approx(0.02, abs=1e-12)
    assert q[1] == pytest.approx(0.04, abs=1e-12)
    assert q[2] == pytest.approx(0.04 * 4 / 3, abs=1e-12)
    assert q[3] == pytest.approx(0.50, abs=1e-12)

    # Sync shift placebo: stat(0) must equal observed clustered mean
    n = 300
    g0 = 20
    rng = np.random.default_rng(123)
    ev_bool = {"B1": np.zeros(n, dtype=bool), "B2": np.zeros(n, dtype=bool)}
    ev_bool["B1"][[40, 41, 100, 180, 220]] = True
    ev_bool["B2"][[42, 101, 182, 221]] = True
    fv = {"B1": np.ones(n, dtype=bool), "B2": np.ones(n, dtype=bool)}
    fv["B1"][:g0] = False
    fv["B2"][:g0] = False
    fv["B1"][-15:] = False
    fv["B2"][-15:] = False
    ex = {"B1": rng.normal(0.0, 0.05, size=n), "B2": rng.normal(0.0, 0.05, size=n)}
    ex["B1"][[40, 100, 180, 220]] = -0.08
    ex["B2"][[42, 101, 182, 221]] = -0.09

    res = run_sync_shift_placebo(ev_bool, fv, ex, g0=g0, horizon=10, cluster_days=5)
    assert abs(res["stat0"] - res["obs_cluster_mean"]) < 1e-12
    assert res["n_shifts"] > 100
    assert 0.0 <= res["placebo_p"] <= 1.0


def test_simulate_admitted_segments_bt_parity_and_half_zero_fee() -> None:
    rng = np.random.default_rng(42)
    n = 120
    ret = rng.normal(0.0005, 0.015, size=n)
    on = rng.normal(0.0001, 0.006, size=n)
    ret[0] = np.nan
    on[0] = np.nan

    target_w = np.full(n, 1.0, dtype=float)
    target_w[25:45] = 0.5
    target_w[60:80] = 0.0

    # Single contiguous segment [11..119] -> anchor = 10; compare exact parity with bt_strategies.simulate_portfolio
    em = np.zeros(n, dtype=bool)
    em[11:] = True
    for entry in ("t1open", "t1close"):
        for init_w, init_mode in ((1.0, "invested"), (0.0, "cash")):
            sb = simulate_admitted_segments(
                ret, on, target_w, em, entry=entry, cost_bps=10.0, cash_rate_annual=0.04, init_w=init_w
            )
            bt = simulate_portfolio(
                ret[None, :],
                on[None, :],
                [[float(x)] for x in target_w],
                start_idx=10,
                entry=entry,
                cost_bps=10.0,
                cash_rate_annual=0.04,
                init_mode=init_mode,
            )
            assert np.allclose(sb["eq_comp"], bt["equity"][10:], atol=1e-12)
            assert sb["metrics"]["cagr"] == pytest.approx(bt["metrics"]["cagr"], abs=1e-12)
            assert sb["metrics"]["sharpe"] == pytest.approx(bt["metrics"]["sharpe"], abs=1e-12)
            assert sb["metrics"]["max_dd"] == pytest.approx(bt["metrics"]["max_dd"], abs=1e-12)
            assert sb["metrics"]["n_trades"] == bt["metrics"]["n_trades"]

    # BH50 (init_w=0.5, target always 0.5) -> ZERO fee, ZERO trades, ZERO timing_alpha!
    em_split = np.zeros(n, dtype=bool)
    em_split[11:50] = True
    em_split[70:115] = True
    bh = simulate_admitted_segments(ret, on, np.ones(n), em_split, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=1.0)
    bh50 = simulate_admitted_segments(
        ret, on, np.full(n, 0.5), em_split, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=0.5, bh_step_ret=bh["step_ret"]
    )
    assert bh50["metrics"]["total_cost"] == pytest.approx(0.0, abs=1e-15)
    assert bh50["metrics"]["n_trades"] == 0
    assert bh50["metrics"]["n_catchup_trades"] == 0
    assert len(bh50["eq_comp"]) - 1 == int(np.sum(em_split))
    bh_self = simulate_admitted_segments(
        ret, on, np.ones(n), em_split, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=1.0, bh_step_ret=bh["step_ret"]
    )
    assert abs(bh_self["metrics"]["timing_alpha"]) < 1e-12
    r_cash_d = (1.0 + 0.04) ** (1.0 / 252.0) - 1.0
    w_bar_50 = bh50["metrics"]["time_in_market"]
    exp_ta_50 = 252.0 * float(np.mean((bh50["step_w_before"] - w_bar_50) * (bh["step_ret"] - r_cash_d)))
    assert bh50["metrics"]["timing_alpha"] == pytest.approx(exp_ta_50, abs=1e-12)

    # Catch-up trade check: init_w=0.5, but target at anchor (idx 10) is already 1.0 -> real 10bp catch-up on idx 11!
    t_catch = np.full(n, 0.5)
    t_catch[10:20] = 1.0
    sb_catch = simulate_admitted_segments(
        ret, on, t_catch, em_split, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=0.5, bh_step_ret=bh["step_ret"]
    )
    assert sb_catch["metrics"]["n_catchup_trades"] == 1
    assert sb_catch["metrics"]["total_cost"] > 0.0


def test_strategy_targets_sell_reentry_fallback_and_add_rules() -> None:
    # Build state sequence with ep1: WARM -> CROWDED -> WARM (E3) -> CROWDED (E4) -> WARM (E5) -> NEUTRAL (E6) -> WARM (E1 fallback!) -> LOW_MILD
    states = [
        "NEUTRAL",   # 0
        "WARM",      # 1 (E1)
        "CROWDED",   # 2 (E2)
        "WARM",      # 3 (E3 -> S1 cuts to 0.5; S2/S3 stay 1.0!)
        "CROWDED",   # 4 (E4)
        "WARM",      # 5 (E5 -> S2 cuts to 0.5, S3 cuts to 0.0!)
        "NEUTRAL",   # 6 (E6 -> S4 cuts to 0.5)
        "NEUTRAL",   # 7
        "WARM",      # 8 (new E1 -> fallback restores 1.0 for R_LOW/R_HV/R_COLD!)
        "NEUTRAL",   # 9
        "PULLBACK_HIGHVOL",  # 10 (E7 -> C_Y and C_R add 0.5 -> 1.0)
        "NEUTRAL",   # 11
        "WARM",      # 12 (C_Y trims 1.0 -> 0.5; C_R stays 1.0!)
        "CROWDED",   # 13 (C_R trims 1.0 -> 0.5!)
        "NEUTRAL",   # 14
    ]
    s1 = build_strategy_target_series("S1_R_LOW", states, first_signal_idx=0)
    assert s1["target_w"][3] == 0.5
    assert s1["target_w"][8] == 1.0  # fallback on new E1!
    assert s1["n_fallback_reentries"] == 1

    s2 = build_strategy_target_series("S2_R_LOW", states, first_signal_idx=0)
    assert s2["target_w"][3] == 1.0  # holds through first red exit!
    assert s2["target_w"][5] == 0.5  # cuts on 2nd red exit!
    assert s2["target_w"][8] == 1.0  # fallback on new E1!

    s3 = build_strategy_target_series("S3_R_LOW", states, first_signal_idx=0)
    assert s3["target_w"][3] == 1.0
    assert s3["target_w"][5] == 0.0

    s4 = build_strategy_target_series("S4_R_LOW", states, first_signal_idx=0)
    assert s4["target_w"][5] == 1.0
    assert s4["target_w"][6] == 0.5

    cy = build_strategy_target_series("C_Y", states, first_signal_idx=0)
    assert cy["target_w"][9] == 0.5
    assert cy["target_w"][10] == 1.0
    assert cy["target_w"][12] == 0.5

    cr = build_strategy_target_series("C_R", states, first_signal_idx=0)
    assert cr["target_w"][10] == 1.0
    assert cr["target_w"][12] == 1.0
    assert cr["target_w"][13] == 0.5

    # F20 fixed cooldown test: cut at idx 3 -> stays cut for 20 days (3..22), restores at idx 23
    st_f20 = ["NEUTRAL", "WARM", "CROWDED", "WARM"] + ["NEUTRAL"] * 25
    sf = build_strategy_target_series("S1_R_F20", st_f20, first_signal_idx=0)
    assert np.all(sf["target_w"][3:23] == 0.5)
    assert sf["target_w"][23] == 1.0


def test_is_selection_tiebreak_and_rule_card_gate() -> None:
    # Exact tie on timing_alpha & delta_sharpe -> simplicity tie-break picks S2_R_LOW over S1_R_LOW
    cand_metrics = {
        "S1_R_LOW": {"timing_alpha_med": 0.02, "delta_sharpe_med": 0.10},
        "S2_R_LOW": {"timing_alpha_med": 0.02, "delta_sharpe_med": 0.10},
        "S3_R_COLD": {"timing_alpha_med": 0.01, "delta_sharpe_med": 0.20},
    }
    best = select_best_strategy_is(cand_metrics, SELL_REENTRY_STRATEGIES)
    assert best == "S2_R_LOW"

    # Rule card gate: PASS
    g_pass = evaluate_rule_card_gate(
        oos_all_med=0.015,
        oos_trig_med=0.020,
        full_n_triggered=12,
        full_all_mean=0.012,
        full_trig_med=0.018,
        full_trig_win_rate=0.75,
        loo_fixed_all_pos=True,
        loo_reselect_all_pos=True,
    )
    assert g_pass["verdict"] == "RECOMMEND"

    # OOS negative -> INSUFFICIENT_EVIDENCE
    g_fail = evaluate_rule_card_gate(
        oos_all_med=-0.002,
        oos_trig_med=0.010,
        full_n_triggered=12,
        full_all_mean=0.012,
        full_trig_med=0.018,
        full_trig_win_rate=0.75,
        loo_fixed_all_pos=True,
        loo_reselect_all_pos=True,
    )
    assert g_fail["verdict"] == "INSUFFICIENT_EVIDENCE"

    # Consistently negative -> DO_NOT_DO
    g_bad = evaluate_rule_card_gate(
        oos_all_med=-0.03,
        oos_trig_med=-0.03,
        full_n_triggered=16,
        full_all_mean=-0.04,
        full_trig_med=-0.04,
        full_trig_win_rate=0.15,
        loo_fixed_all_pos=False,
        loo_reselect_all_pos=False,
    )
    assert g_bad["verdict"] == "DO_NOT_DO"


def test_rf20_strict_cooldown_is_oos_isolation_and_neg_rate_gate() -> None:
    # 1. R_F20 must NOT be interrupted by E1 on day 2 of cooldown, and resets on re-sell
    # idx 0: NEUTRAL, 1: WARM, 2: NEUTRAL (E6 -> S4 cuts at idx 2), 3: NEUTRAL, 4: WARM (E1! must NOT re-enter!)
    states = ["NEUTRAL", "WARM", "NEUTRAL", "NEUTRAL", "WARM"] + ["WARM"] * 22
    sf = build_strategy_target_series("S4_R_F20", states, first_signal_idx=0)
    assert sf["n_fallback_reentries"] == 0
    assert np.all(sf["target_w"][2:22] == 0.5)
    assert sf["target_w"][22] == 1.0

    # Repeated sell during R_F20 cooldown (day 5) is IGNORED; re-enters strictly at day 20 (idx 22)!
    states_re = ["NEUTRAL", "WARM", "NEUTRAL", "NEUTRAL", "WARM", "NEUTRAL", "WARM", "NEUTRAL"] + ["NEUTRAL"] * 25
    sf2 = build_strategy_target_series("S4_R_F20", states_re, first_signal_idx=0)
    assert sf2["n_fallback_reentries"] == 0
    assert np.all(sf2["target_w"][2:22] == 0.5)
    assert sf2["target_w"][22] == 1.0

    # LOO reselect_loo.all_positive requires EVERY held-out fold > 0 (not just positive mean/median)
    from backtest.theme_crowding.sb_study import _compute_dual_loo

    def _mk_row(ta: float, trig: bool, shp: float) -> dict:
        return {
            "timing_alpha": ta, "triggered": trig, "sharpe": shp, "cagr": 0.10, "max_dd": -0.15,
            "delta_cagr_vs_bh": 0.0, "delta_sharpe_vs_ref": shp - 0.7, "delta_sharpe_vs_bh": shp - 0.7,
            "delta_mdd_vs_bh": 0.0, "delta_cagr_vs_ref": 0.0, "delta_cagr_vs_static": 0.0,
            "delta_sharpe_vs_static": 0.0, "time_in_market": 0.6, "n_trades": 2 if trig else 0,
            "n_round_trips": 1 if trig else 0, "n_catchup_trades": 0, "total_cost": 0.002,
            "n_normal_reentries_adm": 1 if trig else 0, "n_fallback_reentries_adm": 0, "quarter_timing_alpha": {},
        }

    fake_full = {
        f"B{i}": {
            "C_Y": _mk_row(-0.01 if i == 0 else 0.03, True, 1.0),
            "C_R": _mk_row(0.01, True, 0.8),
            "BH50": _mk_row(0.0, False, 0.7),
            "BH": _mk_row(0.0, False, 0.7),
        }
        for i in range(5)
    }
    loo_res = _compute_dual_loo(fake_full, fake_full, fake_full, list(fake_full.keys()), ["C_Y", "C_R"], "C_Y")
    assert loo_res["reselect_loo"]["held_out_pos_count"] == 4
    assert loo_res["reselect_loo"]["held_full_mean"] > 0.0
    assert loo_res["reselect_loo"]["all_positive"] is False

    # 2. OOS fwd_valid min_start_idx strictly excludes split_idx - 1 (June 30)
    cal = _weekdays(date(2025, 6, 16), 30)
    n = len(cal)
    split_i = next(i for i, d in enumerate(cal) if d >= "2025-07-01")
    adm = {"2025Q2": {"admitted": True}, "2025Q3": {"admitted": True}}
    br = np.full(n, 0.001)
    br[0] = np.nan
    bo = np.zeros(n)
    em_oos = build_earn_mask(cal, adm, first_signal_idx=0, b_ret=br, date_lo="2025-07-01")
    fv_oos, _ = build_fwd_valid_mask(
        cal, adm, em_oos, br, bo, first_signal_idx=0, horizon=5, entry="t1open", min_start_idx=split_i
    )
    assert not fv_oos[split_i - 1]
    assert fv_oos[split_i]

    # 3. Negative gate uses strict neg_rate (ta < 0), NOT 1 - win_rate (so ta == 0 is NOT counted negative!)
    g_zero_not_neg = evaluate_rule_card_gate(
        oos_all_med=-0.01,
        oos_trig_med=-0.01,
        full_n_triggered=10,
        full_all_mean=-0.01,
        full_trig_med=-0.01,
        full_trig_win_rate=0.20,
        full_trig_neg_rate=0.50,  # 2 pos, 3 zero, 5 neg -> neg_rate=50% < 70%, must NOT be DO_NOT_DO!
        loo_fixed_all_pos=False,
        loo_reselect_all_pos=False,
    )
    assert g_zero_not_neg["verdict"] == "INSUFFICIENT_EVIDENCE"
