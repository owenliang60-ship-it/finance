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
