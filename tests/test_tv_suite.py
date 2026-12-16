"""Golden TradingView regression, boundary, causality, and fail-closed tests for ``tv_suite``."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from src.indicators.tv_suite import (
    EXTREMITY_STATE_LABELS,
    _hysteresis_signals,
    _pine_atr,
    _pine_ema,
    _pine_rma,
    _pine_sma,
    _pine_stdev_pop,
    compute_extremity_v6_1,
    compute_supertrend_cow,
    compute_vol_rvol,
    detect_first_red_diamond,
    summarize_latest_bar,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "tv_skhy_golden.json"


def _load_skhy() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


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


def _assert_series_close(actual: np.ndarray, expected_list: list, *, atol: float) -> None:
    expected = np.array([np.nan if x is None else float(x) for x in expected_list], dtype=np.float64)
    assert actual.shape == expected.shape
    nan_mask = np.isnan(expected)
    assert np.array_equal(np.isnan(actual), nan_mask), "NaN mask diverged from TradingView"
    valid = ~nan_mask
    assert np.any(valid), "Expected at least one finite comparison point"
    np.testing.assert_allclose(actual[valid], expected[valid], rtol=0.0, atol=atol)


def test_skhy_golden_parity_all_three_indicators():
    """Frozen 111-bar NASDAQ:SKHY regression against live TradingView server outputs."""
    fx = _load_skhy()
    o, h, l, c, v, t = (
        fx["ohlcv"]["o"], fx["ohlcv"]["h"], fx["ohlcv"]["l"],
        fx["ohlcv"]["c"], fx["ohlcv"]["v"], fx["ohlcv"]["t"],
    )

    # 1. Supertrend + Cow Channel (v16.0)
    tr = compute_supertrend_cow(o, h, l, c, t)
    for key in ("ema_mid", "cow_upper", "cow_lower", "st_lower", "st_upper"):
        _assert_series_close(tr[key], fx["trend"][key], atol=1e-11)
    for key in ("cow_flip_long", "cow_flip_short", "st_flip_long", "st_flip_short", "sync_flip_long", "sync_flip_short"):
        expected = [bool(x) for x in fx["trend"][key]]
        assert tr[key].tolist() == expected, f"Flip mismatch on {key}"

    # Verify Hazen percentile matches TradingView (linear would give -1.505 / -3.591 instead)
    assert tr["d_pct"][-1] == pytest.approx(10.0 / 27.0 * 100.0, abs=1e-12)
    assert tr["d_high_th"][-1] == pytest.approx(-1.466524, abs=1e-3)
    assert tr["d_low_th"][-1] == pytest.approx(-3.643528, abs=1e-3)
    assert bool(tr["d_has_full_win"][-1]) is False

    # 2. Vol + RVOL (v8.0, rvol_len=50 on SKHY)
    vr = compute_vol_rvol(o, h, l, c, v, vol_ma_len=20, rvol_len=50, thresh_val=2.0, mode="std")
    for key, atol in (("vol_ma", 1e-6), ("thresh_line", 1e-5), ("rvol", 1e-12), ("z_score", 1e-12)):
        _assert_series_close(vr[key], fx["vol_rvol_50"][key], atol=atol)
    assert vr["is_spike"].tolist() == [bool(x) for x in fx["vol_rvol_50"]["is_spike"]]

    # 3. Extremity v6.1 (Yang-Zhang equity mode + active prior_weight)
    ex = compute_extremity_v6_1(o, h, l, c, market="equity")
    for key in ("z", "mean_z", "z_up_ext", "z_up_warn", "z_dn_warn", "z_dn_ext", "z_sigma_signed", "s", "s_ext_pct"):
        _assert_series_close(ex[key], fx["extremity_v6_1"][key], atol=1e-11)
    assert ex["state_code"].tolist() == [int(x) for x in fx["extremity_v6_1"]["state_code"]]
    # Last 2 bars z_rank / s_rank exact match
    for key in ("z_rank", "s_rank"):
        for idx in (-2, -1):
            tv_val = fx["extremity_v6_1"][key][idx]
            assert tv_val is not None
            assert ex[key][idx] == pytest.approx(float(tv_val), abs=1e-11)

    # Mutation guards on real data: crypto GK vs equity YZ & prior_weight=0 must diverge
    ex_crypto = compute_extremity_v6_1(o, h, l, c, market="crypto")
    assert not np.allclose(ex["z"][89:], ex_crypto["z"][89:], atol=1e-3)
    ex_nopri = compute_extremity_v6_1(o, h, l, c, market="equity", prior_weight=0.0)
    assert not np.allclose(ex["z_up_ext"][95:], ex_nopri["z_up_ext"][95:], atol=1e-2)


def test_pine_primitives_and_sma_seeded_ema():
    vals = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    sma3 = _pine_sma(vals, 3)
    assert np.isnan(sma3[0]) and np.isnan(sma3[1])
    np.testing.assert_allclose(sma3[2:], [2.0, 3.0, 4.0, 5.0])

    # Pine ta.stdev uses population std (ddof=0)
    std3 = _pine_stdev_pop(vals, 3)
    expected_std = math.sqrt(((1 - 2) ** 2 + (2 - 2) ** 2 + (3 - 2) ** 2) / 3.0)
    assert np.isnan(std3[1])
    np.testing.assert_allclose(std3[2:], expected_std)

    # Pine ta.ema is SMA-seeded at index length-1 (distinct from first-value EWMA)
    ema3 = _pine_ema(vals, 3)
    assert np.isnan(ema3[1])
    assert ema3[2] == pytest.approx(2.0)
    alpha = 2.0 / 4.0
    assert ema3[3] == pytest.approx(alpha * 4.0 + (1.0 - alpha) * 2.0)

    rma3 = _pine_rma(vals, 3)
    assert np.isnan(rma3[1])
    assert rma3[2] == pytest.approx(2.0)
    assert rma3[3] == pytest.approx((2.0 * 2.0 + 4.0) / 3.0)

    h = np.array([12.0, 14.0, 15.0])
    l = np.array([10.0, 11.0, 12.0])
    c = np.array([11.0, 13.0, 14.0])
    atr2 = _pine_atr(h, l, c, 2)
    assert np.isnan(atr2[0])
    assert atr2[1] == pytest.approx((2.0 + 3.0) / 2.0)


def test_vol_rvol_exact_boundary_and_modes():
    n = 140
    o = np.full(n, 100.0)
    h = np.full(n, 101.0)
    l = np.full(n, 99.0)
    c = np.full(n, 100.5)
    v = np.linspace(1_000_000.0, 1_100_000.0, n)
    prev_win = v[-121:-1]
    exp_mean = float(np.mean(prev_win))
    exp_std = float(np.std(prev_win, ddof=0))
    exact_thresh = exp_mean + 2.0 * exp_std

    # Exact equality volume == thresh_line MUST trigger spike (>=)
    v_eq = v.copy()
    v_eq[-1] = exact_thresh
    res_eq = compute_vol_rvol(o, h, l, c, v_eq, vol_ma_len=20, rvol_len=120, thresh_val=2.0, mode="std")
    assert bool(res_eq["ready"][-1]) is True
    assert bool(res_eq["is_spike"][-1]) is True
    assert bool(res_eq["spike_up"][-1]) is True

    # Just below threshold MUST NOT trigger
    v_below = v.copy()
    v_below[-1] = exact_thresh - 1e-4
    res_below = compute_vol_rvol(o, h, l, c, v_below, vol_ma_len=20, rvol_len=120, thresh_val=2.0, mode="std")
    assert bool(res_below["is_spike"][-1]) is False

    # RVOL mode check
    v_rvol = v.copy()
    v_rvol[-1] = 2.0 * exp_mean
    res_rvol = compute_vol_rvol(o, h, l, c, v_rvol, vol_ma_len=20, rvol_len=120, thresh_val=2.0, mode="rvol")
    assert res_rvol["thresh_line"][-1] == pytest.approx(2.0 * exp_mean)
    assert bool(res_rvol["is_spike"][-1]) is True


def test_extremity_k_speed_ext_separation_and_hysteresis_boundaries():
    """Verify k_speed_ext=2.0 is decoupled from k_ext=2.5 and hyst_buf=0.25 works on exact edges."""
    # Exact hysteresis boundary: enter >= 2.5, stay armed at 2.2501, exit at <= 2.25
    u = np.array([1.0, 2.4999, 2.5, 2.3, 2.2501, 2.25, 2.24, 2.5, 2.2499])
    enter, exit_ = _hysteresis_signals(u, k_enter=2.5, hyst_buf=0.25)
    assert enter.tolist() == [False, False, True, False, False, False, False, True, False]
    assert exit_.tolist() == [False, False, False, False, False, True, False, False, True]

    # Verify k_speed_ext (2.0) vs k_ext (2.5) by contrasting default vs k_speed_ext=2.5
    o, h, l, c, _, _ = _synthetic_ohlcv(n=260, seed=19, drift=0.0, vol=0.01)
    # Construct a controlled decline reaching Z <= -2.5σ with speed between -2.0σ and -2.5σ
    for mult in (0.985, 0.980, 0.975, 0.970, 0.965):
        o2, h2, l2, c2 = o.copy(), h.copy(), l.copy(), c.copy()
        for k in range(245, 260):
            c2[k] = c2[k - 1] * mult
            o2[k] = c2[k - 1]
            h2[k] = max(o2[k], c2[k]) * 1.003
            l2[k] = min(o2[k], c2[k]) * 0.997
        ex_v6 = compute_extremity_v6_1(o2, h2, l2, c2, market="equity", k_ext=2.5, k_speed_ext=2.0)
        ex_old = compute_extremity_v6_1(o2, h2, l2, c2, market="equity", k_ext=2.5, k_speed_ext=2.5)
        diff_mask = (ex_v6["state_code"] == -3) & (ex_old["state_code"] == -2)
        if bool(np.any(diff_mask)):
            break
    assert bool(np.any(diff_mask)), "Expected bars where k_speed_ext=2.0 classifies -3 while 2.5 classifies -2"


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_strict_zero_lookahead_causality(market):
    o, h, l, c, v, ts = _synthetic_ohlcv(n=320, seed=7)
    cut = 240
    tr1 = compute_supertrend_cow(o, h, l, c, ts, d_pct_tail=None)
    vr1 = compute_vol_rvol(o, h, l, c, v)
    ex1 = compute_extremity_v6_1(o, h, l, c, market=market)

    o2, h2, l2, c2, v2 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy()
    o2[cut + 1 :] *= 0.35
    h2[cut + 1 :] *= 0.40
    l2[cut + 1 :] *= 0.30
    c2[cut + 1 :] *= 0.35
    v2[cut + 1 :] *= 20.0
    tr2 = compute_supertrend_cow(o2, h2, l2, c2, ts, d_pct_tail=None)
    vr2 = compute_vol_rvol(o2, h2, l2, c2, v2)
    ex2 = compute_extremity_v6_1(o2, h2, l2, c2, market=market)

    for key in ("st_val", "st_dir", "st_lower", "st_upper", "ema_mid", "mid_dir", "d_val", "d_pct", "d_high_th", "d_low_th"):
        np.testing.assert_array_equal(tr1[key][: cut + 1], tr2[key][: cut + 1])
    for key in ("vol_ma", "base_mean", "base_std", "rvol", "z_score", "is_spike"):
        np.testing.assert_array_equal(vr1[key][: cut + 1], vr2[key][: cut + 1])
    for key in ("z", "s", "mean_z", "z_up_ext", "z_dn_ext", "z_sigma_signed", "z_rank", "s_rank", "state_code"):
        np.testing.assert_array_equal(ex1[key][: cut + 1], ex2[key][: cut + 1])


def test_short_history_and_flat_series_fail_closed():
    # 18-bar newly listed stock (like ANT): st ready after bar 14, cow/ext/vol NOT ready -> None, never "常态区间"/False
    n = 18
    ts = np.arange(n, dtype=np.float64) * 86400.0 + 1_750_000_000.0
    px = np.linspace(20.0, 24.0, n)
    tr = compute_supertrend_cow(px, px * 1.02, px * 0.98, px, ts)
    ex = compute_extremity_v6_1(px, px * 1.02, px * 0.98, px, market="equity")
    vr = compute_vol_rvol(px, px * 1.02, px * 0.98, px, np.ones(n) * 1_000_000.0)
    s = summarize_latest_bar(tr, ex, vr, bar_date="2026-12-15")

    assert s["bar_date"] == "2026-12-15"
    assert s["st_ready"] is True
    assert s["cow_ready"] is False
    assert s["cow_dir"] is None
    assert s["sync_state"] is None
    assert s["ext_warm"] is False
    assert s["ext_live"] is False
    assert s["ext_state_code"] is None
    assert s["ext_state_label"] is None
    assert s["ext_is_active"] is False
    assert s["vol_ready"] is False
    assert s["vol_is_spike"] is None

    # Flat series with zero prior_weight: std == 0 -> warm=True, live=False, fail-closed
    m = 130
    ts_m = np.arange(m, dtype=np.float64) * 86400.0 + 1_750_000_000.0
    flat = np.full(m, 50.0)
    vol = np.full(m, 1000.0)
    tr_f = compute_supertrend_cow(flat, flat, flat, flat, ts_m)
    ex_f = compute_extremity_v6_1(flat, flat, flat, flat, market="equity", prior_weight=0.0)
    vr_f = compute_vol_rvol(flat, flat, flat, flat, vol, rvol_len=50)
    assert bool(ex_f["warm"][-1]) is True
    assert bool(ex_f["live"][-1]) is False
    assert bool(vr_f["ready"][-1]) is False
    s_f = summarize_latest_bar(tr_f, ex_f, vr_f)
    assert s_f["ext_state_code"] is None
    assert s_f["ext_state_label"] is None
    assert s_f["vol_is_spike"] is None


def test_detect_first_red_diamond_all_four_states():
    n = 40
    dates = [f"2026-11-{i + 1:02d}" for i in range(n)]
    base_live = np.ones(n, dtype=bool)

    # 1. none
    mid = np.ones(n, dtype=np.int8)
    panic = np.zeros(n, dtype=bool)
    r = detect_first_red_diamond({"mid_dir": mid}, {"panic_bottom": panic, "live": base_live}, dates=dates)
    assert r["status"] == "none" and r["count_in_wave"] == 0

    # 2. first_today: bull at bar 30, bear thereafter, panic ONLY on last bar 39
    mid = np.array([1] * 31 + [-1] * 9, dtype=np.int8)
    panic = np.zeros(n, dtype=bool)
    panic[39] = True
    r = detect_first_red_diamond({"mid_dir": mid}, {"panic_bottom": panic, "live": base_live}, dates=dates)
    assert r["status"] == "first_today"
    assert r["is_panic_today"] is True
    assert r["first_date"] == dates[39]
    assert r["last_bull_date"] == dates[30]

    # 3. subsequent: earlier panic at bar 35 after bull reset at bar 30
    panic[35] = True
    r = detect_first_red_diamond({"mid_dir": mid}, {"panic_bottom": panic, "live": base_live}, dates=dates)
    assert r["status"] == "subsequent"
    assert r["first_date"] == dates[35]
    assert r["count_in_wave"] == 2

    # 4. unconfirmed_first: no mid_dir==1 inside 30-bar window (mid_dir==0 must NOT count as bull!)
    mid_zero = np.array([1] * 5 + [0] * 25 + [-1] * 10, dtype=np.int8)
    panic_one = np.zeros(n, dtype=bool)
    panic_one[39] = True
    r = detect_first_red_diamond({"mid_dir": mid_zero}, {"panic_bottom": panic_one, "live": base_live}, dates=dates)
    assert r["status"] == "unconfirmed_first"
    assert r["last_bull_idx"] is None


def test_summary_z_cross_and_d_cross_and_fields():
    # Minimal mock arrays verifying z_cross detects crossing back into 0 and d_cross detects 90%/10%
    n = 3
    trend = {
        "st_dir": np.array([-1, -1, -1], dtype=np.int8),
        "st_ready": np.array([True, True, True]),
        "st_val": np.array([95.0, 96.0, 97.0]),
        "st_lower": np.array([95.0, 96.0, 97.0]),
        "st_upper": np.array([105.0, 106.0, 107.0]),
        "st_bull": np.array([True, True, True]),
        "st_flip_long": np.array([False, False, False]),
        "st_flip_short": np.array([False, False, False]),
        "cow_ready": np.array([True, True, True]),
        "cow_bull": np.array([True, True, True]),
        "cow_bear": np.array([False, False, False]),
        "cow_upper": np.array([102.0, 103.0, 104.0]),
        "cow_lower": np.array([98.0, 99.0, 100.0]),
        "ema_mid": np.array([100.0, 101.0, 102.0]),
        "cow_flip_long": np.array([False, False, False]),
        "cow_flip_short": np.array([False, False, False]),
        "sync_flip_long": np.array([False, False, False]),
        "sync_flip_short": np.array([False, False, False]),
        "d_val": np.array([0.5, 1.5, 2.5]),
        "d_pct": np.array([80.0, 88.0, 92.0]),
        "d_high_th": np.array([2.0, 2.0, 2.0]),
        "d_low_th": np.array([-2.0, -2.0, -2.0]),
        "d_has_full_win": np.array([True, True, True]),
        "high_pct": np.array([90.0]),
        "low_pct": np.array([10.0]),
    }
    ext = {
        "warm": np.array([True, True, True]),
        "live": np.array([True, True, True]),
        "state_code": np.array([-2, -1, 0], dtype=np.int8),
        "z": np.array([-2.6, -2.1, -1.8]),
        "z_up_ext": np.array([2.5, 2.5, 2.5]),
        "z_up_warn": np.array([2.0, 2.0, 2.0]),
        "z_dn_warn": np.array([-2.0, -2.0, -2.0]),
        "z_dn_ext": np.array([-2.5, -2.5, -2.5]),
        "z_sigma_signed": np.array([-2.6, -2.1, -1.8]),
        "z_rank": np.array([1.0, 3.0, 6.0]),
        "s": np.array([-1.0, -0.5, 0.2]),
        "s_ext_pct": np.array([-50.0, -25.0, 10.0]),
        "s_rank": np.array([5.0, 20.0, 60.0]),
        "enter_dn_warn": np.array([False, False, False]),
        "exit_dn_warn": np.array([False, False, True]),
        "enter_dn_ext": np.array([False, False, False]),
        "exit_dn_ext": np.array([False, True, False]),
        "exit_up_ext": np.array([False, False, False]),
        "exit_up_warn": np.array([False, False, False]),
    }
    s = summarize_latest_bar(trend, ext, dates=["2026-12-11", "2026-12-14", "2026-12-15"])
    assert s["bar_date"] == "2026-12-15"
    assert s["ext_state_code"] == 0
    assert s["ext_state_label"] == EXTREMITY_STATE_LABELS[0]
    assert s["z_cross"] == [{"rail": "-2.0σ", "direction": "up"}]
    assert s["d_cross"] == [{"threshold": "90%", "direction": "up"}]
    assert s["st_lower"] == 97.0 and s["st_upper"] == 107.0
    assert s["d_has_full_win"] is True
    assert s["exit_dn_warn"] is True


def test_input_and_timestamp_validation():
    px = np.array([10.0, 11.0, 12.0])
    ts = np.array([1_700_000_000.0, 1_700_086_400.0, 1_700_172_800.0])

    # Millisecond timestamps rejected
    with pytest.raises(ValueError, match="seconds"):
        compute_supertrend_cow(px, px, px, px, ts * 1000.0)
    # Non-increasing timestamps rejected
    with pytest.raises(ValueError, match="strictly increasing"):
        compute_supertrend_cow(px, px, px, px, [ts[0], ts[2], ts[1]])
    with pytest.raises(ValueError, match="strictly increasing"):
        compute_supertrend_cow(px, px, px, px, [ts[0], ts[0], ts[2]])
    # Parameter validation (ValueError, never ZeroDivisionError)
    with pytest.raises(ValueError, match="half_life"):
        compute_extremity_v6_1(px, px, px, px, market="equity", half_life=0.0)
    with pytest.raises(ValueError, match="k_ext"):
        compute_extremity_v6_1(px, px, px, px, market="equity", k_warn=2.5, k_ext=2.0)
    with pytest.raises(ValueError, match="k_speed_ext"):
        compute_extremity_v6_1(px, px, px, px, market="equity", k_speed_ext=0.0)
    with pytest.raises(ValueError, match="hyst_buf"):
        compute_extremity_v6_1(px, px, px, px, market="equity", hyst_buf=2.0)
    with pytest.raises(ValueError, match="st_factor"):
        compute_supertrend_cow(px, px, px, px, ts, st_factor=0.0)
    with pytest.raises(ValueError, match="low_pct"):
        compute_supertrend_cow(px, px, px, px, ts, low_pct=90.0, high_pct=10.0)
    with pytest.raises(ValueError, match="thresh_val"):
        compute_vol_rvol(px, px, px, px, px, thresh_val=0.0)
    with pytest.raises(ValueError):
        compute_vol_rvol(px, px, px, px, np.array([1.0, -5.0, 2.0]))
