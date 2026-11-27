"""Tests for Task 2 (bt_stats) and Task 3 (bt_strategies)."""
from __future__ import annotations

import numpy as np
import pytest

from backtest.theme_crowding import run_hysteresis_states
from backtest.theme_crowding.bt_stats import (
    episode_study,
    extract_entry_indices,
    forward_metrics,
    panel_effect,
    panel_placebo_test,
    shift_k_list,
    shift_labels,
)
from backtest.theme_crowding.bt_strategies import (
    SINGLE_STRATEGIES,
    XS_STRATEGIES,
    build_strategy_targets,
    compute_equity_metrics,
    equal_sleeve_composite,
    run_cross_basket_rotation,
    simulate_portfolio,
)


def test_forward_metrics_hand_calc_identities_and_causality() -> None:
    ret = np.array([np.nan, 0.10, -0.05, 0.20, -0.10, 0.05], dtype=float)
    on = np.array([np.nan, 0.02, -0.01, 0.05, -0.02, 0.01], dtype=float)

    r_tc, m_tc = forward_metrics(ret, on, horizon=2, entry="tclose")
    r_to, m_to = forward_metrics(ret, on, horizon=2, entry="t1open")
    r_t1c, m_t1c = forward_metrics(ret, on, horizon=2, entry="t1close")

    # At t=0: tclose uses ret[1]=0.10, ret[2]=-0.05 -> path [1.0, 1.10, 1.045]
    assert r_tc[0] == pytest.approx(1.10 * 0.95 - 1.0, abs=1e-12)
    assert m_tc[0] == pytest.approx(1.045 / 1.10 - 1.0, abs=1e-12)

    # At t=0: t1open enters at on[1]=0.02 -> P0=1.02, P=[1.0, 1.10/1.02, 1.045/1.02]
    assert r_to[0] == pytest.approx((1.10 * 0.95) / 1.02 - 1.0, abs=1e-12)
    assert m_to[0] == pytest.approx((1.045 / 1.02) / (1.10 / 1.02) - 1.0, abs=1e-12)

    # Exact identities on all jointly valid t
    both = np.isfinite(r_tc) & np.isfinite(r_to)
    assert np.allclose((1.0 + r_to[both]) * (1.0 + on[np.flatnonzero(both) + 1]), 1.0 + r_tc[both], atol=1e-12)

    valid_t1c = np.isfinite(r_t1c)
    idxs_t1c = np.flatnonzero(valid_t1c)
    assert np.allclose(r_t1c[idxs_t1c], r_tc[idxs_t1c + 1], atol=1e-12)
    assert np.allclose(m_t1c[idxs_t1c], m_tc[idxs_t1c + 1], atol=1e-12)

    # MDD <= min(0, ret)
    for r_arr, m_arr in ((r_tc, m_tc), (r_to, m_to), (r_t1c, m_t1c)):
        ok = np.isfinite(r_arr)
        assert np.all(m_arr[ok] <= np.minimum(0.0, r_arr[ok]) + 1e-15)

    # Window containing NaN must produce NaN; tail out-of-range must produce NaN
    ret_nan = ret.copy()
    ret_nan[2] = np.nan
    r_nan, m_nan = forward_metrics(ret_nan, on, horizon=2, entry="tclose")
    assert np.isnan(r_nan[0]) and np.isnan(m_nan[0])
    assert np.isnan(r_nan[1]) and np.isnan(m_nan[1])
    assert np.isfinite(r_nan[2])  # uses ret[3], ret[4]
    assert np.isnan(r_nan[4]) and np.isnan(r_nan[5])

    # Causality: mutating historical ret/on at <= t must NOT alter fwd[t]
    ret_mut = ret.copy()
    on_mut = on.copy()
    ret_mut[1] = -0.50
    on_mut[1] = -0.30
    r_mut_tc, m_mut_tc = forward_metrics(ret_mut, on_mut, horizon=2, entry="tclose")
    r_mut_to, m_mut_to = forward_metrics(ret_mut, on_mut, horizon=2, entry="t1open")
    r_mut_t1c, m_mut_t1c = forward_metrics(ret_mut, on_mut, horizon=2, entry="t1close")
    assert r_mut_tc[1] == pytest.approx(r_tc[1]) and m_mut_tc[1] == pytest.approx(m_tc[1])
    assert r_mut_to[1] == pytest.approx(r_to[1]) and m_mut_to[1] == pytest.approx(m_to[1])
    assert r_mut_t1c[1] == pytest.approx(r_t1c[1]) and m_mut_t1c[1] == pytest.approx(m_t1c[1])


def test_panel_effect_noiseless_sparse_and_duplication_invariance() -> None:
    n = 400
    d1 = np.array([1.0 if (i % 7 < 2) else 0.0 for i in range(n)], dtype=float)
    d2 = np.array([1.0 if (i % 5 == 0) else 0.0 for i in range(n)], dtype=float)
    y1 = 0.05 + 0.03 * d1
    y2 = -0.02 + 0.03 * d2

    res = panel_effect({"B1": d1, "B2": d2}, {"B1": y1, "B2": y2}, horizon=20)
    assert res["beta"] == pytest.approx(0.03, abs=1e-12)
    assert res["se"] == pytest.approx(0.0, abs=1e-12)
    assert res["p_val"] == pytest.approx(0.0, abs=1e-12)

    # Constant response -> beta=0, p=1
    res_const = panel_effect({"B1": d1, "B2": d2}, {"B1": np.full(n, 0.04), "B2": np.full(n, -0.01)}, horizon=20)
    assert res_const["beta"] == pytest.approx(0.0, abs=1e-12)
    assert res_const["p_val"] == pytest.approx(1.0, abs=1e-12)

    # Sparse subset with large empty calendar gaps (like C5-C8): noiseless must still yield se == 0.0
    d_sparse = np.full(n, np.nan)
    y_sparse = np.full(n, np.nan)
    sparse_idx = [5, 6, 40, 41, 150, 151, 320, 321]
    for j, idx in enumerate(sparse_idx):
        d_sparse[idx] = float(j % 2)
        y_sparse[idx] = 0.01 + 0.03 * d_sparse[idx]
    res_sp = panel_effect({"B1": d_sparse}, {"B1": y_sparse}, horizon=20)
    assert res_sp["beta"] == pytest.approx(0.03, abs=1e-12)
    assert res_sp["se"] == pytest.approx(0.0, abs=1e-12)

    # Anti-fake-significance: cloning one basket 5 times keeps beta and SE invariant!
    rng = np.random.default_rng(42)
    d_noisy = np.array([1.0 if ((i // 12) % 3 == 0) else 0.0 for i in range(300)], dtype=float)
    y_noisy = 0.01 * d_noisy + rng.normal(0.0, 0.04, size=300)
    one = panel_effect({"B0": d_noisy}, {"B0": y_noisy}, horizon=20)
    five = panel_effect(
        {f"B{k}": d_noisy for k in range(5)},
        {f"B{k}": y_noisy for k in range(5)},
        horizon=20,
    )
    assert five["beta"] == pytest.approx(one["beta"], abs=1e-12)
    assert five["se"] == pytest.approx(one["se"], abs=1e-12)


def test_panel_effect_and_placebo_monte_carlo_size_under_persistent_states() -> None:
    rng = np.random.default_rng(20261127)
    n_trials = 200
    n_days = 260
    horizon = 20
    n_baskets = 5

    hac_reject = 0
    placebo_reject = 0
    for _ in range(n_trials):
        baskets = {}
        d_obs = {}
        y_obs = {}
        # Common factor + idiosyncratic noise -> cross-basket overlap & autocorrelation
        mkt_r = rng.normal(0.0, 0.01, size=n_days + horizon + 2)
        for b_idx in range(n_baskets):
            # Persistent binary state (avg streak ~14d)
            st = np.empty(n_days, dtype=object)
            cur_hot = rng.random() < 0.25
            for t in range(n_days):
                if rng.random() < 0.08:
                    cur_hot = not cur_hot
                st[t] = "WARM" if cur_hot else "NEUTRAL"
            baskets[f"B{b_idx}"] = {
                "states": st.tolist(),
                "valid": np.ones(n_days, dtype=bool),
            }
            d_obs[f"B{b_idx}"] = np.array([1.0 if s in {"WARM", "CROWDED"} else 0.0 for s in st], dtype=float)
            stock_r = 0.7 * mkt_r + rng.normal(0.0, 0.008, size=n_days + horizon + 2)
            # Overlapping H=20 forward sum
            cs = np.concatenate([[0.0], np.cumsum(stock_r)])
            y_obs[f"B{b_idx}"] = cs[horizon + 1 : horizon + 1 + n_days] - cs[1 : 1 + n_days]

        eff = panel_effect(d_obs, y_obs, horizon=horizon)
        if eff["p_val"] is not None and eff["p_val"] < 0.10:
            hac_reject += 1
        p_2s, _, _ = panel_placebo_test(
            eff["beta"],
            baskets,
            lambda st_map: {
                k: np.array([1.0 if s in {"WARM", "CROWDED"} else (0.0 if s else np.nan) for s in v], dtype=float)
                for k, v in st_map.items()
            },
            y_obs,
            horizon=horizon,
        )
        if p_2s is not None and p_2s < 0.10:
            placebo_reject += 1

    hac_rate = hac_reject / n_trials
    pl_rate = placebo_reject / n_trials
    assert hac_rate <= 0.20
    assert 0.03 <= pl_rate <= 0.20


def test_shift_labels_conserves_counts_and_respects_min_valid_length() -> None:
    ks_20 = shift_k_list(n_min=594, horizon=20)
    ks_60 = shift_k_list(n_min=594, horizon=60)
    assert len(ks_20) == 545 and ks_20[0] == 25 and ks_20[-1] == 569
    assert len(ks_60) == 473 and ks_60[0] == 61 and ks_60[-1] == 533

    baskets = {
        "SOX": {
            "valid": np.array([False] * 10 + [True] * 758, dtype=bool),
            "states": [""] * 10 + (["WARM"] * 100 + ["NEUTRAL"] * 500 + ["COLD"] * 158),
        },
        "SEMI_EQUIP": {
            "valid": np.array([False] * 174 + [True] * 594, dtype=bool),
            "states": [""] * 174 + (["CROWDED"] * 80 + ["NEUTRAL"] * 400 + ["PULLBACK_HIGHVOL"] * 114),
        },
    }
    for k in (ks_20[0], ks_20[-1]):
        shifted = shift_labels(baskets, k)
        for code, bf in baskets.items():
            orig_valid = [s for s, v in zip(bf["states"], bf["valid"]) if v]
            new_valid = [s for s, v in zip(shifted[code], bf["valid"]) if v]
            assert sorted(orig_valid) == sorted(new_valid)
            # Invalid prefix stays ""
            assert all(s == "" for s, v in zip(shifted[code], bf["valid"]) if not v)
            # No near-zero wraparound on either length
            n_b = len(orig_valid)
            eff_shift = k % n_b
            assert 25 <= eff_shift <= n_b - 25


def test_episode_study_deoverlap_clustering_and_insufficient_clusters() -> None:
    calendar = [f"2024-01-{i+1:02d}" for i in range(60)]
    # Check enter_lamp matches run_hysteresis_states entries identically
    crowd = np.full(60, 6.0)
    crowd[2:5] = 8.2
    crowd[15:18] = 9.1
    crowd[47:49] = 8.3
    dd_gate = np.ones(60)
    d_vol = np.full(60, 5.0)
    codes, _, hyst_entries = run_hysteresis_states(crowd, dd_gate, d_vol, start_idx=0)
    assert extract_entry_indices(codes, start_idx=0, kind="enter_lamp") == hyst_entries

    # Two baskets:
    # B1 enters WARM at idx 2, 15 (dropped: 15-2=13<=20), 47 (kept: 47-2=45>20)
    # B2 enters WARM at idx 6, 29 (kept: 29-6=23>20), 51 (kept: 51-29=22>20)
    codes_b2 = ["NEUTRAL"] * 60
    codes_b2[6] = "WARM"
    codes_b2[29] = "WARM"
    codes_b2[51] = "WARM"
    baskets = {
        "B1": {"states": codes, "first_i": 0, "valid": np.ones(60, dtype=bool)},
        "B2": {"states": codes_b2, "first_i": 0, "valid": np.ones(60, dtype=bool)},
    }
    y_by_basket = {
        "B1": np.full(60, -0.04),
        "B2": np.full(60, -0.06),
    }
    res = episode_study(baskets, y_by_basket, calendar=calendar, horizon=20, kind="enter_lamp")
    assert res["n_raw"] == 6
    assert res["n_dedup"] == 5
    assert res["n_dropped_overlap"] == 1
    assert res["n_raw"] == res["n_dedup"] + res["n_dropped_overlap"]
    assert res["n_clusters"] == 3
    # Cluster 1: [B1@2, B2@6] -> -0.05; Cluster 2: [B2@29] -> -0.06; Cluster 3: [B1@47, B2@51] -> -0.05
    assert res["cluster_means"] == pytest.approx([-0.05, -0.06, -0.05])
    assert res["t_stat"] is None and res["p_val"] is None
    assert res["note"] == "insufficient_clusters"

    # Non-chaining 5-day anchor clustering + n_clusters >= 8 returns valid t-test
    cal_long = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(120)]
    st1 = ["NEUTRAL"] * 120
    st2 = ["NEUTRAL"] * 120
    for idx in (0, 8, 20, 32, 44, 56, 68, 80, 92):
        st1[idx] = "COLD"
    st2[4] = "COLD"  # within 5 of 0 -> clusters with 0, NOT chaining to 8 (8 - 0 > 5)
    b_long = {
        "B1": {"states": st1, "first_i": 0, "valid": np.ones(120, dtype=bool)},
        "B2": {"states": st2, "first_i": 0, "valid": np.ones(120, dtype=bool)},
    }
    y_long = {
        "B1": np.linspace(0.01, 0.05, 120),
        "B2": np.full(120, 0.03),
    }
    res_ok = episode_study(b_long, y_long, calendar=cal_long, horizon=1, kind="enter_cold")
    assert res_ok["n_clusters"] == 9
    assert res_ok["note"] == "ok"
    assert res_ok["t_stat"] is not None and res_ok["p_val"] is not None
    assert res_ok["p_val"] < 0.001


def test_simulate_portfolio_bh_cash_step_identities_and_cost_monotonicity() -> None:
    n = 40
    ret = np.full(n, 0.01, dtype=float)
    ret[0] = np.nan
    ret[10:15] = -0.02
    on = np.full(n, 0.002, dtype=float)
    on[0] = np.nan

    b_nav = np.ones(n, dtype=float)
    for i in range(1, n):
        b_nav[i] = b_nav[i - 1] * (1.0 + ret[i])

    states = ["NEUTRAL"] * n
    states[8:16] = ["WARM"] * 8
    states[18:22] = ["PULLBACK_HIGHVOL"] * 4
    states[24:28] = ["COLD"] * 4

    # 1. BH matches b_nav / b_nav[start] across all 3 entries with zero cost & zero turnover
    bh_targets = build_strategy_targets("BH", states, start_idx=5)
    for entry in ("tclose", "t1open", "t1close"):
        sim = simulate_portfolio(
            ret[None, :], on[None, :], bh_targets, start_idx=5, entry=entry,
            cost_bps=25.0, cash_rate_annual=0.04, init_mode="invested",
        )
        assert np.allclose(sim["equity"][5:], b_nav[5:] / b_nav[5], atol=1e-14)
        assert sim["total_cost"] == pytest.approx(0.0, abs=1e-15)
        assert sim["n_trades"] == 0

    # 2. Pure cash compounds exactly at daily cash rate
    cash_targets = [[0.0]] * n
    sim_cash = simulate_portfolio(
        ret[None, :], on[None, :], cash_targets, start_idx=5, entry="t1open",
        cost_bps=10.0, cash_rate_annual=0.04, init_mode="cash",
    )
    r_cash = (1.04) ** (1.0 / 252.0) - 1.0
    expected_cash = (1.0 + r_cash) ** (n - 1 - 5)
    assert sim_cash["equity"][-1] == pytest.approx(expected_cash, rel=1e-12)
    assert sim_cash["metrics"]["sharpe"] == pytest.approx(0.0, abs=1e-12)

    # 3. on == 0 => t1open == tclose; on == ret and cash_rate == 0 => t1open == t1close
    exit_targets = build_strategy_targets("EXIT_LAMP", states, start_idx=5)
    zero_on = np.zeros(n, dtype=float)
    zero_on[0] = np.nan
    s_tc = simulate_portfolio(ret[None, :], zero_on[None, :], exit_targets, 5, "tclose", 10.0, 0.04)
    s_to = simulate_portfolio(ret[None, :], zero_on[None, :], exit_targets, 5, "t1open", 10.0, 0.04)
    assert np.allclose(s_tc["equity"][5:], s_to["equity"][5:], atol=1e-13)

    s_to_eq = simulate_portfolio(ret[None, :], ret[None, :], exit_targets, 5, "t1open", 10.0, 0.0)
    s_t1c_eq = simulate_portfolio(ret[None, :], ret[None, :], exit_targets, 5, "t1close", 10.0, 0.0)
    assert np.allclose(s_to_eq["equity"][5:], s_t1c_eq["equity"][5:], atol=1e-13)

    # 4. Pre/post trade fee identity & single-episode HALF_LAMP == (M_bh + 1) / 2
    half_targets = build_strategy_targets("HALF_LAMP", states, start_idx=5)
    s_half_0 = simulate_portfolio(ret[None, :], on[None, :], half_targets, 5, "tclose", 0.0, 0.0)
    # Hot episode runs t=8..15 (trades at tclose before bar 9..16 -> active segment i=8..16)
    m_bh_seg = b_nav[16] / b_nav[8]
    assert s_half_0["equity"][16] / s_half_0["equity"][8] == pytest.approx((m_bh_seg + 1.0) / 2.0, rel=1e-12)
    # With costs: E_after == E_before - fee on every trade step
    s_half_cost = simulate_portfolio(ret[None, :], on[None, :], half_targets, 5, "t1open", 25.0, 0.04)
    assert s_half_cost["n_trades"] == 2
    for tr in s_half_cost["trade_log"]:
        assert tr["equity_after"] == pytest.approx(tr["equity_before"] - tr["fee"], abs=1e-14)

    # 5. Cost monotonicity
    equities_end = [
        simulate_portfolio(ret[None, :], on[None, :], exit_targets, 5, "t1open", bps, 0.04)["equity"][-1]
        for bps in (0.0, 5.0, 10.0, 25.0, 50.0)
    ]
    assert all(equities_end[k] >= equities_end[k + 1] - 1e-15 for k in range(len(equities_end) - 1))

    # 6. Causality: mutating ret/on/states from index 25 onward does not change equity[:25]
    ret_mut = ret.copy()
    on_mut = on.copy()
    states_mut = list(states)
    ret_mut[25:] = -0.25
    on_mut[25:] = -0.10
    states_mut[25:] = ["CROWDED"] * (n - 25)
    t_mut = build_strategy_targets("TRIM_WAIT_LOW", states_mut, start_idx=5)
    t_orig = build_strategy_targets("TRIM_WAIT_LOW", states, start_idx=5)
    s_orig = simulate_portfolio(ret[None, :], on[None, :], t_orig, 5, "t1open", 10.0, 0.04)
    s_mut = simulate_portfolio(ret_mut[None, :], on_mut[None, :], t_mut, 5, "t1open", 10.0, 0.04)
    assert np.allclose(s_orig["equity"][5:25], s_mut["equity"][5:25], atol=1e-15)


def test_trim_wait_low_path_dependence_and_composite_and_xs_rotation() -> None:
    states = [
        "NEUTRAL",           # 0 -> 1.0
        "WARM",              # 1 -> 0.5
        "NEUTRAL",           # 2 -> stays 0.5
        "PULLBACK_HIGHVOL",  # 3 -> stays 0.5 (does NOT buy falling knife)
        "LOW_MILD",          # 4 -> restores 1.0
        "CROWDED",           # 5 -> 0.5
        "COLD",              # 6 -> restores 1.0
    ]
    targets = build_strategy_targets("TRIM_WAIT_LOW", states, start_idx=0)
    assert [w[0] for w in targets] == [1.0, 0.5, 0.5, 0.5, 1.0, 0.5, 1.0]

    # Cross-basket rotation: 4 baskets valid from idx 140; mom126 ties broken alphabetically;
    # XS_MOM_NOLAMP keeps cash when fewer than K=2 eligible non-lamp baskets exist
    n = 190
    cal = [f"d{i:03d}" for i in range(n)]
    baskets = {}
    for code, r_daily in [("ZETA", 0.002), ("ALPHA", 0.002), ("BETA", 0.001), ("GAMMA", 0.0005)]:
        ret = np.full(n, r_daily, dtype=float)
        ret[0] = np.nan
        on = np.full(n, 0.0, dtype=float)
        on[0] = np.nan
        nav = np.ones(n, dtype=float)
        for i in range(1, n):
            nav[i] = nav[i - 1] * (1.0 + ret[i])
        st = ["NEUTRAL"] * n
        valid = np.zeros(n, dtype=bool)
        valid[140:] = True
        st[:140] = [""] * 140
        if code in {"ZETA", "ALPHA", "BETA"}:
            # At xs_start=140, ZETA/ALPHA/BETA are WARM -> only GAMMA eligible for XS_MOM_NOLAMP!
            st[140:161] = ["WARM"] * 21
        baskets[code] = {
            "id": code,
            "first_i": 140,
            "valid": valid,
            "b_ret": ret,
            "b_on": on,
            "b_nav": nav,
            "crowd": np.full(n, 5.0 if code != "ALPHA" else 3.0),
            "states": st,
        }

    xs = run_cross_basket_rotation(
        baskets, calendar=cal, top_k=2, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04,
    )
    assert set(xs.keys()) == set(XS_STRATEGIES)
    # On rebalance day t=140:
    # - XS_MOM has tie between ALPHA and ZETA (+0.002 daily) -> alphabetical selects ALPHA & ZETA
    first_reb_mom = xs["XS_MOM"]["rebalance_log"][0]
    assert first_reb_mom["selected"] == ["ALPHA", "ZETA"]
    # - XS_MOM_NOLAMP has only GAMMA eligible (< K=2) -> allocates 0.5 to GAMMA and 0.5 cash
    first_reb_nl = xs["XS_MOM_NOLAMP"]["rebalance_log"][0]
    assert first_reb_nl["selected"] == ["GAMMA"]
    assert first_reb_nl["cash_weight"] == pytest.approx(0.5)
    # Non-rebalance days (141..160) produce zero trades!
    assert all(tr["idx"] in (140, 161, 182) for tr in xs["XS_MOM"]["trade_log"])

    # Equal sleeve composite test
    comp = equal_sleeve_composite(
        {c: simulate_portfolio(bf["b_ret"][None, :], bf["b_on"][None, :], build_strategy_targets("BH", bf["states"], bf["first_i"]), bf["first_i"], "t1open", 10.0, 0.04) for c, bf in baskets.items()},
        cash_rate_annual=0.04,
    )
    assert comp["start_idx"] == 140
    assert np.isfinite(comp["equity"][140:]).all()
    assert comp["metrics"]["cagr"] > 0.10


def test_panel_placebo_sync_and_baseline_mdd_episode_and_suspended_quote_deferral() -> None:
    from backtest.theme_crowding.bt_stats import panel_placebo_sync_test

    n = 150
    cal = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n)]
    rng = np.random.default_rng(99)
    baskets = {}
    y_map = {}
    for b_idx, c in enumerate(["B1", "B2", "B3"]):
        first_i = 0 if b_idx < 2 else 30
        valid = np.zeros(n, dtype=bool)
        valid[first_i:] = True
        states = [""] * n
        for i in range(first_i, n):
            states[i] = "WARM" if (i % 14 in (0, 1, 2)) else ("COLD" if (i % 11 == 3) else "NEUTRAL")
        baskets[c] = {"valid": valid, "states": states, "first_i": first_i}
        d_ind = np.array([1.0 if s == "WARM" else 0.0 for s in states], dtype=float)
        y_map[c] = np.where(valid, -0.08 * d_ind + rng.normal(0.0, 0.005, size=n), np.nan)

    sync_res = panel_placebo_sync_test(baskets, "hot_vs_rest", y_map, horizon=20)
    assert sync_res["n_common_days"] == 120
    assert sync_res["k_placebo_sync"] > 0
    assert sync_res["beta_common"] < -0.05
    assert sync_res["p_placebo_sync_2s"] is not None and sync_res["p_placebo_sync_2s"] < 0.05

    # Episode baseline-relative MDD t-test: when cluster MDD oscillates symmetrically around baseline (-0.05), p_val > 0.50
    st_ep = ["NEUTRAL"] * 120
    ep_idxs = (0, 8, 20, 32, 44, 56, 68, 80, 92)
    y_arr_ep = np.full(120, -0.05)
    for k_i, idx in enumerate(ep_idxs):
        st_ep[idx] = "WARM"
        if k_i % 2 == 0 and k_i < 8:
            y_arr_ep[idx] = -0.049
        elif k_i % 2 == 1:
            y_arr_ep[idx] = -0.051
    b_ep = {"B1": {"states": st_ep, "first_i": 0, "valid": np.ones(120, dtype=bool)}}
    ep_rel = episode_study(b_ep, {"B1": y_arr_ep}, calendar=cal[:120], horizon=1, kind="enter_lamp", null_mean=-0.05)
    assert ep_rel["n_clusters"] == 9
    assert abs(ep_rel["diff_mean_cluster"]) < 1e-6
    assert ep_rel["p_val"] > 0.50

    # Multi-asset suspended quote deferral (P2-4): asset 0 missing close on bar 2 -> defers trade until bar 3!
    ret_m = np.array(
        [
            [np.nan, 0.01, np.nan, 0.04, 0.01],
            [np.nan, 0.01, 0.02, 0.01, 0.01],
        ],
        dtype=float,
    )
    on_m = np.where(np.isfinite(ret_m), 0.0, np.nan)
    targets = [[0.0, 1.0], [1.0, 0.0], None, None, None]
    sim_def = simulate_portfolio(
        ret_m, on_m, targets, start_idx=1, entry="t1close", cost_bps=0.0, cash_rate_annual=0.0,
        init_mode="cash", always_rebalance=True,
    )
    # Bar 1 -> 2 has t=1 target=[1.0, 0.0] requesting asset 0, whose bar 2 ret is NaN -> MUST defer from bar 2 to bar 3!
    assert sim_def["n_trades"] == 1
    assert sim_def["trade_log"][0]["exec_idx"] == 3


def test_strategy_placebo_sync_uses_exact_valid_intersection_and_tclose_uses_day_t_tradability() -> None:
    """R2-P2-1 & R2-P2-2: sync placebo rolls across exact common valid days; tclose checks ret[:, t]."""
    from backtest.theme_crowding.bt_stats import panel_placebo_sync_test
    from backtest.theme_crowding.bt_strategies import strategy_placebo_test

    n = 120
    baskets = {}
    y_map = {}
    for idx, c in enumerate(["B1", "B2"]):
        first_i = 10 if idx == 0 else 20
        valid = np.zeros(n, dtype=bool)
        valid[first_i:] = True
        if idx == 0:
            valid[60] = False  # interior invalid day
        sts = [""] * n
        for d_i in range(first_i, n):
            if valid[d_i]:
                sts[d_i] = "WARM" if (d_i % 15 in (0, 1)) else "NEUTRAL"
        ret = np.full(n, 0.001, dtype=float)
        ret[0] = np.nan
        on = np.full(n, 0.0, dtype=float)
        on[0] = np.nan
        baskets[c] = {"valid": valid, "states": sts, "first_i": first_i, "b_ret": ret, "b_on": on}
        y_map[c] = np.where(valid, 0.01, np.nan)

    p_sync = panel_placebo_sync_test(baskets, "hot_vs_rest", y_map, horizon=20, guard=25)
    # 120 - 20 = 100 calendar span minus interior invalid idx=60 -> 99 common valid days!
    assert p_sync["n_common_days"] == 99

    sleeves = {
        rule: equal_sleeve_composite(
            {
                c: simulate_portfolio(
                    baskets[c]["b_ret"][None, :], baskets[c]["b_on"][None, :],
                    build_strategy_targets(rule, baskets[c]["states"], baskets[c]["first_i"]),
                    baskets[c]["first_i"], "t1open", 10.0, 0.04,
                )
                for c in baskets
            },
            cash_rate_annual=0.04,
        )
        for rule in ("BH", "EXIT_LAMP", "HALF_LAMP")
    }
    s_sync = strategy_placebo_test(baskets, sleeves, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, guard=25, rules=("EXIT_LAMP", "HALF_LAMP"))
    assert s_sync["EXIT_LAMP"]["n_shifts_sync"] == p_sync["k_placebo_sync"]

    # R2-P2-2: tclose checks ret[:, t], NOT ret[:, t + 1]
    ret_tc = np.array(
        [
            [np.nan, 0.01, np.nan, 0.02, 0.01],
            [np.nan, 0.01, 0.02, 0.01, 0.01],
        ],
        dtype=float,
    )
    on_tc = np.where(np.isfinite(ret_tc), 0.0, np.nan)
    targets_tc = [[0.0, 1.0], [1.0, 0.0], None, None, None]
    sim_tc = simulate_portfolio(
        ret_tc, on_tc, targets_tc, start_idx=1, entry="tclose", cost_bps=0.0, cash_rate_annual=0.0,
        init_mode="cash", always_rebalance=True,
    )
    # Day t=1 close is tradable (ret_tc[:, 1] both finite), even though ret_tc[0, 2] is NaN -> executes at t=1!
    assert sim_tc["n_trades"] == 1
    assert sim_tc["trade_log"][0]["idx"] == 1
    assert sim_tc["trade_log"][0]["exec_idx"] == 2

    # Conversely, when ret_tc[0, 1] itself is NaN, tclose MUST defer from t=1 until t=2!
    ret_tc_bad_t = ret_tc.copy()
    ret_tc_bad_t[0, 1] = np.nan
    ret_tc_bad_t[0, 2] = 0.02
    sim_tc_def = simulate_portfolio(
        ret_tc_bad_t, on_tc, targets_tc, start_idx=1, entry="tclose", cost_bps=0.0, cash_rate_annual=0.0,
        init_mode="cash", always_rebalance=True,
    )
    assert sim_tc_def["n_trades"] == 1
    assert sim_tc_def["trade_log"][0]["idx"] == 2
    assert sim_tc_def["trade_log"][0]["exec_idx"] == 3

