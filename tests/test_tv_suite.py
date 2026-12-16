"""Unit, causality, and edge-case tests for ``src/indicators/tv_suite.py``."""

from __future__ import annotations

import math

import numpy as np
import pytest

from src.indicators.tv_suite import (
    EXTREMITY_STATE_LABELS,
    _pine_atr,
    _pine_ema,
    _pine_rma,
    _pine_sma,
    _pine_stdev_pop,
    compute_extremity_v6_1,
    compute_supertrend_cow,
    compute_vol_rvol,
    summarize_latest_bar,
)


def _synthetic_ohlcv(n: int = 400, seed: int = 42, drift: float = 0.0005, vol: float = 0.015):
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, vol, size=n)
    closes = 100.0 * np.exp(np.cumsum(rets))
    opens = np.empty(n)
    opens[0] = 100.0
    opens[1:] = closes[:-1] * np.exp(rng.normal(0.0, vol * 0.3, size=n - 1))
    spread = np.abs(rng.normal(0.0, vol * 0.8, size=n)) + 0.002
    highs = np.maximum(opens, closes) * (1.0 + spread)
    lows = np.minimum(opens, closes) * (1.0 - spread)
    volumes = rng.lognormal(mean=15.0, sigma=0.35, size=n)
    ts = np.arange(n, dtype=np.float64) * 86400.0 + 1_600_000_000.0
    return opens, highs, lows, closes, volumes, ts


def test_pine_primitives_match_definitions():
    vals = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    sma3 = _pine_sma(vals, 3)
    assert np.isnan(sma3[0]) and np.isnan(sma3[1])
    np.testing.assert_allclose(sma3[2:], [2.0, 3.0, 4.0, 5.0])

    # Pine ta.stdev uses population std (ddof=0)
    std3 = _pine_stdev_pop(vals, 3)
    expected_std = math.sqrt(((1 - 2) ** 2 + (2 - 2) ** 2 + (3 - 2) ** 2) / 3.0)
    assert np.isnan(std3[1])
    np.testing.assert_allclose(std3[2:], expected_std)

    # Pine ta.ema is SMA-seeded at index length-1
    ema3 = _pine_ema(vals, 3)
    assert np.isnan(ema3[1])
    assert ema3[2] == pytest.approx(2.0)
    alpha = 2.0 / 4.0
    assert ema3[3] == pytest.approx(alpha * 4.0 + (1.0 - alpha) * 2.0)

    # Pine ta.rma is SMA-seeded at index length-1 with alpha=1/length
    rma3 = _pine_rma(vals, 3)
    assert np.isnan(rma3[1])
    assert rma3[2] == pytest.approx(2.0)
    assert rma3[3] == pytest.approx((2.0 * 2.0 + 4.0) / 3.0)

    # ta.atr bar 0 TR = high - low
    h = np.array([12.0, 14.0, 15.0])
    l = np.array([10.0, 11.0, 12.0])
    c = np.array([11.0, 13.0, 14.0])
    atr2 = _pine_atr(h, l, c, 2)
    assert np.isnan(atr2[0])
    assert atr2[1] == pytest.approx((2.0 + 3.0) / 2.0)


def test_vol_rvol_excludes_current_bar_from_baseline_and_modes():
    n = 140
    o = np.full(n, 100.0)
    h = np.full(n, 101.0)
    l = np.full(n, 99.0)
    c = np.full(n, 100.5)
    v = np.linspace(1_000_000.0, 1_100_000.0, n)
    v[-1] = 5_000_000.0  # huge spike on last bar
    c[-1] = 100.8  # up bar

    res_std = compute_vol_rvol(o, h, l, c, v, vol_ma_len=20, rvol_len=120, thresh_val=2.0, mode="std")
    prev_win = v[-121:-1]
    exp_mean = float(np.mean(prev_win))
    exp_std = float(np.std(prev_win, ddof=0))
    assert res_std["base_mean"][-1] == pytest.approx(exp_mean)
    assert res_std["base_std"][-1] == pytest.approx(exp_std)
    assert res_std["rvol"][-1] == pytest.approx(5_000_000.0 / exp_mean)
    assert res_std["z_score"][-1] == pytest.approx((5_000_000.0 - exp_mean) / exp_std)
    assert bool(res_std["is_spike"][-1]) is True
    assert bool(res_std["spike_up"][-1]) is True
    assert bool(res_std["spike_down"][-1]) is False

    res_rvol = compute_vol_rvol(o, h, l, c, v, vol_ma_len=20, rvol_len=120, thresh_val=2.0, mode="rvol")
    assert res_rvol["thresh_line"][-1] == pytest.approx(2.0 * exp_mean)
    assert bool(res_rvol["is_spike"][-1]) is True


def test_supertrend_cow_detects_flips_resonance_and_causal_d_percentile():
    # Uptrend then sharp downtrend to force both bull and bear flips + dual resonance
    n = 320
    t = np.arange(n, dtype=np.float64) * 86400.0 + 1_700_000_000.0
    c = np.concatenate([
        np.linspace(100.0, 180.0, 180),
        np.linspace(179.0, 90.0, 140),
    ])
    o = c * 0.999
    h = c * 1.01
    l = c * 0.99

    res = compute_supertrend_cow(o, h, l, c, timestamps_sec=t)
    assert bool(np.any(res["cow_flip_long"]))
    assert bool(np.any(res["cow_flip_short"]))
    assert bool(np.any(res["st_flip_short"]))
    assert bool(np.any(res["sync_flip_short"]))
    assert bool(res["both_bear"][-1])
    assert math.isfinite(float(res["d_val"][-1]))
    # On the bottom of a sharp decline, D percentile should be near 0%
    assert 0.0 <= float(res["d_pct"][-1]) <= 5.0
    assert float(res["d_low_th"][-1]) < float(res["d_high_th"][-1])


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_extremity_v6_1_causality_and_regimes(market):
    o, h, l, c, v, ts = _synthetic_ohlcv(n=450, seed=7)
    # Inject a sharp panic drop near the end so non-zero regimes are exercised
    c_mod = c.copy()
    o_mod, h_mod, l_mod = o.copy(), h.copy(), l.copy()
    for k in range(380, 390):
        factor = 0.94 ** (k - 379)
        o_mod[k] = c_mod[k - 1] * 0.985
        c_mod[k] = c[379] * factor
        h_mod[k] = max(o_mod[k], c_mod[k]) * 1.005
        l_mod[k] = min(o_mod[k], c_mod[k]) * 0.995

    full = compute_extremity_v6_1(o_mod, h_mod, l_mod, c_mod, market=market)
    assert set(np.unique(full["state_code"]).tolist()).issubset(set(EXTREMITY_STATE_LABELS.keys()))
    assert bool(np.any(full["state_code"] < 0))
    # Verify fake_dip never overlaps climax/slow/warn_oversold
    overlap = full["fake_dip"] & (full["climax_top"] | full["slow_grind"] | full["warn_oversold"])
    assert not bool(np.any(overlap))

    # Strict causality: mutating bars > cut must leave all bars <= cut identical
    cut = 350
    o2, h2, l2, c2 = o_mod.copy(), h_mod.copy(), l_mod.copy(), c_mod.copy()
    o2[cut + 1 :] *= 3.0
    h2[cut + 1 :] *= 3.5
    l2[cut + 1 :] *= 2.5
    c2[cut + 1 :] *= 3.0
    mut = compute_extremity_v6_1(o2, h2, l2, c2, market=market)

    for key in ("z", "s", "mean_z", "z_up_ext", "z_dn_ext", "z_sigma_signed", "z_rank", "s_rank"):
        np.testing.assert_array_equal(full[key][: cut + 1], mut[key][: cut + 1])
    np.testing.assert_array_equal(full["state_code"][: cut + 1], mut["state_code"][: cut + 1])


def test_supertrend_and_vol_strict_causality():
    o, h, l, c, v, ts = _synthetic_ohlcv(n=260, seed=99)
    cut = 200
    tr1 = compute_supertrend_cow(o, h, l, c, timestamps_sec=ts)
    vr1 = compute_vol_rvol(o, h, l, c, v)

    o2, h2, l2, c2, v2 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy()
    o2[cut + 1 :] *= 0.4
    h2[cut + 1 :] *= 0.45
    l2[cut + 1 :] *= 0.35
    c2[cut + 1 :] *= 0.4
    v2[cut + 1 :] *= 25.0
    tr2 = compute_supertrend_cow(o2, h2, l2, c2, timestamps_sec=ts)
    vr2 = compute_vol_rvol(o2, h2, l2, c2, v2)

    for key in ("st_val", "st_dir", "st_lower", "st_upper", "ema_mid", "cow_upper", "cow_lower", "mid_dir", "d_val"):
        np.testing.assert_array_equal(tr1[key][: cut + 1], tr2[key][: cut + 1])
    for key in ("vol_ma", "base_mean", "base_std", "rvol", "z_score", "is_spike"):
        np.testing.assert_array_equal(vr1[key][: cut + 1], vr2[key][: cut + 1])


def test_flat_series_and_short_series_fail_safely():
    # Flat prices: no crash, extremity stays live=False, state_code=0
    n = 150
    flat = np.full(n, 50.0)
    vol = np.full(n, 1000.0)
    tr = compute_supertrend_cow(flat, flat, flat, flat)
    ex = compute_extremity_v6_1(flat, flat, flat, flat, market="equity")
    vr = compute_vol_rvol(flat, flat, flat, flat, vol)
    assert not bool(np.any(ex["state_code"] != 0))
    assert not bool(np.any(vr["is_spike"]))

    # Short series (n=1 and n=10)
    for m in (1, 10):
        px = np.linspace(10.0, 12.0, m)
        tr_s = compute_supertrend_cow(px, px * 1.01, px * 0.99, px)
        ex_s = compute_extremity_v6_1(px, px * 1.01, px * 0.99, px, market="equity")
        vr_s = compute_vol_rvol(px, px * 1.01, px * 0.99, px, np.ones(m) * 100.0)
        summary = summarize_latest_bar(tr_s, ex_s, vr_s)
        assert summary["ext_state_code"] == 0
        assert summary["has_trend_event"] is False


def test_invalid_inputs_raise():
    px = np.array([10.0, 11.0, 12.0])
    with pytest.raises(ValueError):
        compute_extremity_v6_1(px, px, px, px, market="forex")
    with pytest.raises(ValueError):
        compute_vol_rvol(px, px, px, px, np.array([1.0, -5.0, 2.0]))
    with pytest.raises(ValueError):
        compute_vol_rvol(px, px, px, px, px, mode="bad")
    with pytest.raises(ValueError):
        compute_supertrend_cow(px, np.array([9.0, 11.0, 12.0]), px, px)


def test_summarize_latest_bar_reports_events():
    o, h, l, c, v, ts = _synthetic_ohlcv(n=300, seed=13)
    tr = compute_supertrend_cow(o, h, l, c, timestamps_sec=ts)
    ex = compute_extremity_v6_1(o, h, l, c, market="equity")
    vr = compute_vol_rvol(o, h, l, c, v)
    s = summarize_latest_bar(tr, ex, vr)
    assert s["sync_state"] in ("双多共振", "双空共振", "信号分歧")
    assert s["st_dir"] in ("做多", "做空")
    assert s["ext_state_label"] == EXTREMITY_STATE_LABELS[s["ext_state_code"]]
    assert isinstance(s["vol_is_spike"], bool)
