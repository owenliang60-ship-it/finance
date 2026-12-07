"""Tests for Vol + RVOL Volume-Impact Fusion indicator (Python twin of vol_impact_v1.pine)."""
from __future__ import annotations

import ast
import inspect
import math
import re
from pathlib import Path

import numpy as np
import pytest

from src.indicators import compute_vol_impact as top_level_compute_vol_impact
from src.indicators.vol_impact import (
    BODY_SMALL_SIGMA,
    CMP_EPS,
    GAP_SIGMA,
    INET_MIN,
    MIN_PCT_BARS,
    RV_FLOOR,
    STD_EPS,
    VOL_FLOOR,
    compute_vol_impact,
)

FLOAT_KEYS = (
    "sigma", "sigma_base", "dv", "dv_base", "rv",
    "amp_sigma", "ber", "body_sigma", "gap_sigma",
    "i_gross", "i_net", "inet_pct",
)
INT_KEYS = ("profile",)
BOOL_KEYS = (
    "warm", "live", "is_up", "high_vol", "overnight_gap", "gap_turnover",
    "profile_1", "profile_2", "profile_3", "profile_4",
)
ALL_KEYS = FLOAT_KEYS + INT_KEYS + BOOL_KEYS
WARM_GATED_FLOATS = (
    "dv_base", "rv", "amp_sigma", "ber", "body_sigma", "gap_sigma",
    "i_gross", "i_net", "inet_pct",
)
WARM_GATED_BOOLS = (
    "live", "high_vol", "overnight_gap", "gap_turnover",
    "profile_1", "profile_2", "profile_3", "profile_4",
)


def _random_ohlcv(n: int, seed: int = 17, vol: float = 0.015):
    rng = np.random.default_rng(seed)
    closes = 100.0 * np.exp(np.cumsum(rng.normal(0.0, vol, n)))
    prev = np.concatenate(([closes[0]], closes[:-1]))
    opens = prev * np.exp(rng.normal(0.0, vol / 3.0, n))
    wick = np.abs(rng.normal(0.0, vol / 2.0, (2, n)))
    highs = np.maximum(opens, closes) * np.exp(wick[0])
    lows = np.minimum(opens, closes) * np.exp(-wick[1])
    volumes = np.exp(rng.normal(math.log(1_000_000.0), 0.35, n))
    return opens, highs, lows, closes, volumes


def _profile_showcase_ohlcv(n: int = 240, seed: int = 20261207):
    """Deterministic series engineered to hit profiles 1, 2, 3 (narrow & gap), 4, and 0 (high & low vol)."""
    o, h, l, c, v = _random_ohlcv(n, seed=seed, vol=0.015)
    o, h, l, c, v = (arr.copy() for arr in (o, h, l, c, v))
    base_vol = float(np.median(v[:120]))

    # Bar 160: Profile 1 (high vol, wide clean body, high i_net >= 0.70)
    prev_c = c[159]
    o[160] = prev_c
    c[160] = prev_c * math.exp(0.060)
    h[160] = c[160] * math.exp(0.002)
    l[160] = o[160] * math.exp(-0.002)
    v[160] = base_vol * 2.2

    # Bar 165: Profile 2 (high vol, wide range, long wicks / low BER -> divergence)
    prev_c = c[164]
    o[165] = prev_c
    c[165] = prev_c * math.exp(0.004)
    h[165] = prev_c * math.exp(0.040)
    l[165] = prev_c * math.exp(-0.040)
    v[165] = base_vol * 2.5

    # Bar 170: Profile 3 narrow (high vol, small range and small body <= 0.50 sigma, no gap)
    prev_c = c[169]
    o[170] = prev_c
    c[170] = prev_c * math.exp(0.001)
    h[170] = prev_c * math.exp(0.004)
    l[170] = prev_c * math.exp(-0.003)
    v[170] = base_vol * 2.4

    # Bar 175: Profile 3 upward gap turnover (equity +6 sigma gap, high vol, modest body)
    prev_c = c[174]
    o[175] = prev_c * math.exp(0.12)
    c[175] = o[175] * math.exp(0.010)
    h[175] = c[175] * math.exp(0.005)
    l[175] = o[175] * math.exp(-0.004)
    v[175] = base_vol * 2.6

    # Bar 180: Profile 3 downward gap turnover (equity -6 sigma gap, high vol, modest body)
    prev_c = c[179]
    o[180] = prev_c * math.exp(-0.12)
    c[180] = o[180] * math.exp(-0.010)
    h[180] = o[180] * math.exp(0.004)
    l[180] = c[180] * math.exp(-0.005)
    v[180] = base_vol * 2.8

    # Bar 185: Profile 4 (low vol, strong clean body >= amp_wide * ber_high and ber >= ber_high)
    prev_c = c[184]
    o[185] = prev_c
    c[185] = prev_c * math.exp(0.055)
    h[185] = c[185] * math.exp(0.002)
    l[185] = o[185] * math.exp(-0.002)
    v[185] = base_vol * 0.7

    # Bar 190: Profile 0 with high_vol=True (high vol, medium range < amp_wide, body > 0.50 sigma, no gap)
    prev_c = c[189]
    o[190] = prev_c
    c[190] = prev_c * math.exp(0.024)
    h[190] = c[190] * math.exp(0.005)
    l[190] = o[190] * math.exp(-0.004)
    v[190] = base_vol * 2.3

    return o, h, l, c, v


# --------------------------------------------------------------------------- #
# Task 1: input validation, output contract, edge cases, causality, identities
# --------------------------------------------------------------------------- #


def test_constants_and_reexport():
    assert top_level_compute_vol_impact is compute_vol_impact
    assert STD_EPS == 1e-9
    assert VOL_FLOOR == 1e-12
    assert RV_FLOOR == 0.25
    assert BODY_SMALL_SIGMA == 0.50
    assert INET_MIN == 0.70
    assert GAP_SIGMA == 2.0
    assert MIN_PCT_BARS == 20


def _bad_ohlcv_cases():
    o, h, l, c, v = _random_ohlcv(10)
    cases = {
        "two_dimensional_ohlc": (o.reshape(2, 5), h.reshape(2, 5), l.reshape(2, 5), c.reshape(2, 5), v),
        "two_dimensional_vol": (o, h, l, c, v.reshape(2, 5)),
        "ohlc_length_mismatch": (o, h, l, c[:-1], v),
        "vol_length_mismatch": (o, h, l, c, v[:-1]),
        "empty": ([], [], [], [], []),
        "nan_close": (o, h, l, np.where(np.arange(10) == 3, np.nan, c), v),
        "inf_high": (o, np.where(np.arange(10) == 4, np.inf, h), l, c, v),
        "zero_low": (o, h, np.where(np.arange(10) == 5, 0.0, l), c, v),
        "negative_open": (np.where(np.arange(10) == 6, -1.0, o), h, l, c, v),
        "high_below_low": (o, l * 0.99, l, c, v),
        "non_numeric_open": (["a"] * 10, h, l, c, v),
        "non_numeric_vol": (o, h, l, c, ["a"] * 10),
        "negative_vol": (o, h, l, c, np.where(np.arange(10) == 2, -0.01, v)),
        "nan_vol": (o, h, l, c, np.where(np.arange(10) == 2, np.nan, v)),
        "inf_vol": (o, h, l, c, np.where(np.arange(10) == 2, np.inf, v)),
        "bool_vol": (o, h, l, c, [True] * 10),
        "bool_close": (o, h, l, [True] * 10, v),
        "mixed_bool_vol": (o, h, l, c, [1000.0] * 9 + [False]),
        "complex_close": (o, h, l, np.ones(10, dtype=np.complex128), v),
        "datetime_close": (o, h, l, np.arange("2026-01-01", "2026-01-11", dtype="datetime64[D]"), v),
    }
    return list(cases.items())


@pytest.mark.parametrize("name, ohlcv", _bad_ohlcv_cases(), ids=[k for k, _ in _bad_ohlcv_cases()])
def test_bad_ohlcv_is_rejected(name, ohlcv):
    with pytest.raises(ValueError):
        compute_vol_impact(*ohlcv, market="equity")


@pytest.mark.parametrize("market", ["stock", "EQUITY", "", None, 1, b"equity", True])
def test_bad_market_is_rejected(market):
    with pytest.raises(ValueError):
        compute_vol_impact(*_random_ohlcv(10), market=market)


@pytest.mark.parametrize("kwargs", [
    # bool masquerading as a number
    {"lookback": True},
    {"half_life": True},
    {"rv_high": True},
    {"amp_wide": True},
    {"ber_high": True},
    {"ber_high": False},
    # wrong types
    {"lookback": 120.0},
    {"lookback": "120"},
    {"half_life": "25"},
    {"half_life": None},
    {"rv_high": "1.8"},
    {"amp_wide": None},
    {"ber_high": "0.6"},
    # out of range / non-finite
    {"lookback": 19},
    {"lookback": 0},
    {"lookback": -5},
    {"half_life": 0.0},
    {"half_life": -1.0},
    {"half_life": float("nan")},
    {"half_life": float("inf")},
    {"half_life": 1e20},  # alpha underflows to 0.0
    {"rv_high": 1.0},
    {"rv_high": 0.9},
    {"rv_high": float("nan")},
    {"rv_high": float("inf")},
    {"amp_wide": BODY_SMALL_SIGMA},
    {"amp_wide": 0.4},
    {"amp_wide": float("nan")},
    {"amp_wide": float("inf")},
    {"ber_high": 0.0},
    {"ber_high": -0.1},
    {"ber_high": 1.01},
    {"ber_high": float("nan")},
    {"ber_high": float("inf")},
    # amp_wide * ber_high <= BODY_SMALL_SIGMA
    {"amp_wide": 1.0, "ber_high": 0.50},
    {"amp_wide": 1.0, "ber_high": 0.49},
])
def test_bad_parameters_are_rejected(kwargs):
    with pytest.raises(ValueError):
        compute_vol_impact(*_random_ohlcv(10), market="equity", **kwargs)


def test_numpy_integer_and_float_parameters_are_accepted():
    out = compute_vol_impact(
        *_random_ohlcv(60),
        market="crypto",
        lookback=np.int64(20),
        half_life=np.float32(15.0),
        rv_high=np.float64(1.6),
    )
    assert out["warm"][20:].all()


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_output_contract(market):
    n = 180
    out = compute_vol_impact(*_random_ohlcv(n), market=market)
    assert set(out) == set(ALL_KEYS)
    assert len(out) == 23
    for key in FLOAT_KEYS:
        assert out[key].dtype == np.float64 and out[key].shape == (n,), key
    for key in INT_KEYS:
        assert out[key].dtype == np.int64 and out[key].shape == (n,), key
    for key in BOOL_KEYS:
        assert out[key].dtype == np.bool_ and out[key].shape == (n,), key


@pytest.mark.parametrize("market", ["equity", "crypto"])
@pytest.mark.parametrize("n", [1, 2, 20, 120])
def test_short_series_is_all_warmup(market, n):
    o, h, l, c, v = _random_ohlcv(n)
    out = compute_vol_impact(o, h, l, c, v, market=market, lookback=120)
    assert not out["warm"].any()
    for key in WARM_GATED_FLOATS:
        assert np.isnan(out[key]).all(), key
    for key in WARM_GATED_BOOLS:
        assert not out[key].any(), key
    assert (out["profile"] == 0).all()

    # dv and is_up are defined across the entire series
    np.testing.assert_allclose(out["dv"], c * v, rtol=0, atol=1e-12)
    np.testing.assert_array_equal(out["is_up"], c >= o)

    # sigma and sigma_base contract
    if market == "equity":
        assert np.isnan(out["sigma"][0])
        assert np.isfinite(out["sigma"][1:]).all()
        assert np.isnan(out["sigma_base"][:min(n, 2)]).all()
        if n > 2:
            np.testing.assert_array_equal(out["sigma_base"][2:], out["sigma"][1:-1])
    else:
        assert np.isfinite(out["sigma"]).all()
        assert np.isnan(out["sigma_base"][0])
        if n > 1:
            np.testing.assert_array_equal(out["sigma_base"][1:], out["sigma"][:-1])


def test_open_and_close_slightly_outside_high_low_clamps_body_and_ber():
    o, h, l, c, v = _random_ohlcv(80)
    o, c = o.copy(), c.copy()
    o[40] = h[40] * 1.002
    c[40] = l[40] * 0.998
    out = compute_vol_impact(o, h, l, c, v, market="equity", lookback=20)
    assert out["warm"][40] and out["live"][40]
    assert math.isclose(out["body_sigma"][40], out["amp_sigma"][40], rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(out["ber"][40], 1.0, rel_tol=0.0, abs_tol=1e-12)
    assert np.isfinite(out["i_gross"][40]) and np.isfinite(out["i_net"][40])


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_flat_bar_and_doji_bar_behaviour(market):
    o, h, l, c, v = _random_ohlcv(80)
    o, h, l, c = o.copy(), h.copy(), l.copy(), c.copy()
    # Flat bar H == L == O == C
    o[40] = h[40] = l[40] = c[40] = c[39]
    # Pure doji C == O with H > L
    o[45] = c[45] = c[44]
    h[45] = c[44] * 1.02
    l[45] = c[44] * 0.98

    out = compute_vol_impact(o, h, l, c, v, market=market, lookback=20)
    assert out["amp_sigma"][40] == 0.0
    assert out["body_sigma"][40] == 0.0
    assert out["ber"][40] == 0.0
    assert out["i_gross"][40] == 0.0
    assert out["i_net"][40] == 0.0
    assert bool(out["is_up"][40]) is True

    assert out["amp_sigma"][45] > 0.0
    assert out["body_sigma"][45] == 0.0
    assert out["ber"][45] == 0.0
    assert out["i_gross"][45] > 0.0
    assert out["i_net"][45] == 0.0
    assert bool(out["is_up"][45]) is True


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_zero_volume_bar_halt_and_resume(market):
    o, h, l, c, v = _random_ohlcv(140, seed=31)
    v = v.copy()
    # Single zero-volume bar while live
    v[50] = 0.0
    # Extended halt: 30 bars of zero volume with lookback=20 -> median becomes 0
    v[60:90] = 0.0
    out = compute_vol_impact(o, h, l, c, v, market=market, lookback=20)

    # Bar 50: warm & live, but not has_trade
    assert bool(out["warm"][50]) is True
    assert bool(out["live"][50]) is True
    assert out["rv"][50] == 0.0
    assert np.isnan(out["i_gross"][50])
    assert np.isnan(out["i_net"][50])
    assert np.isnan(out["inet_pct"][50])
    for key in ("high_vol", "gap_turnover", "profile_1", "profile_2", "profile_3", "profile_4"):
        assert bool(out[key][50]) is False, key
    assert out["profile"][50] == 0

    # Deep inside halt (bar 75..89): median of last 20 dv is 0.0 -> live=False
    assert out["warm"][75:90].all()
    assert not out["live"][75:90].any()
    for key in ("rv", "i_gross", "i_net", "inet_pct"):
        assert np.isnan(out[key][75:90]).all(), key
    for key in ("high_vol", "overnight_gap", "gap_turnover", "profile_1", "profile_2", "profile_3", "profile_4"):
        assert not out[key][75:90].any(), key
    assert (out["profile"][75:90] == 0).all()

    # Resume: once >10 non-zero bars enter the 20-bar buffer (bars 90..99 have 10 non-zero + 10 zero -> median > 0 at bar 100)
    # Wait: at bar 100, dv_buf holds bars 80..99 (10 zeros, 10 positives): s[9]==0, s[10]>0 -> avg > 0 -> live recovers!
    assert out["live"][100:].all()
    assert np.isfinite(out["rv"][100:]).all()
    assert np.isfinite(out["i_gross"][100:]).all()
    assert np.isfinite(out["i_net"][100:]).all()
    assert np.isfinite(out["inet_pct"][100:]).all()


def test_downward_and_upward_overnight_gaps_equity_vs_crypto():
    o, h, l, c, v = _random_ohlcv(100, seed=41, vol=0.012)
    o, h, l, c, v = (arr.copy() for arr in (o, h, l, c, v))
    base_vol = float(np.median(v[:40]))

    # Bar 50: downward -6 sigma gap with high volume and moderate body (> 0.50 sigma, < body_drive)
    o[50] = c[49] * math.exp(-0.09)
    c[50] = o[50] * math.exp(-0.009)
    h[50] = o[50] * math.exp(0.002)
    l[50] = c[50] * math.exp(-0.002)
    v[50] = base_vol * 2.5

    # Bar 65: upward +6 sigma gap with zero volume (live=True, has_trade=False)
    o[65] = c[64] * math.exp(0.11)
    c[65] = o[65] * math.exp(0.005)
    h[65] = c[65] * math.exp(0.002)
    l[65] = o[65] * math.exp(-0.002)
    v[65] = 0.0

    eq = compute_vol_impact(o, h, l, c, v, market="equity", lookback=20)
    cr = compute_vol_impact(o, h, l, c, v, market="crypto", lookback=20)

    # Equity bar 50: downward gap triggers overnight_gap + profile_3 + gap_turnover
    assert eq["gap_sigma"][50] > 4.0
    assert bool(eq["overnight_gap"][50]) is True
    assert bool(eq["profile_3"][50]) is True
    assert bool(eq["gap_turnover"][50]) is True
    assert eq["profile"][50] == 3
    assert bool(eq["is_up"][50]) is False

    # Equity bar 65: overnight_gap is True when live, even with volume == 0, but gap_turnover & profiles stay False
    assert bool(eq["live"][65]) is True
    assert bool(eq["overnight_gap"][65]) is True
    assert bool(eq["gap_turnover"][65]) is False
    assert eq["profile"][65] == 0

    # Crypto never computes overnight gaps
    assert (cr["gap_sigma"][20:] == 0.0).all()
    assert not cr["overnight_gap"].any()
    assert not cr["gap_turnover"].any()


def test_showcase_hits_all_profiles_and_preserves_identities_and_exclusivity():
    ohlcv = _profile_showcase_ohlcv()
    out = compute_vol_impact(*ohlcv, market="equity", lookback=120)

    assert bool(out["profile_1"][160]) is True and out["profile"][160] == 1
    assert bool(out["profile_2"][165]) is True and out["profile"][165] == 2
    assert bool(out["profile_3"][170]) is True and bool(out["gap_turnover"][170]) is False and out["profile"][170] == 3
    assert bool(out["profile_3"][175]) is True and bool(out["gap_turnover"][175]) is True and out["profile"][175] == 3
    assert bool(out["profile_3"][180]) is True and bool(out["gap_turnover"][180]) is True and out["profile"][180] == 3
    assert bool(out["profile_4"][185]) is True and out["profile"][185] == 4
    assert bool(out["high_vol"][190]) is True and out["profile"][190] == 0

    # Mutual exclusivity & profile integer consistency across all bars
    p_sum = (
        out["profile_1"].astype(np.int64)
        + out["profile_2"].astype(np.int64)
        + out["profile_3"].astype(np.int64)
        + out["profile_4"].astype(np.int64)
    )
    assert (p_sum <= 1).all()
    expected_profile = (
        out["profile_1"].astype(np.int64) * 1
        + out["profile_2"].astype(np.int64) * 2
        + out["profile_3"].astype(np.int64) * 3
        + out["profile_4"].astype(np.int64) * 4
    )
    np.testing.assert_array_equal(out["profile"], expected_profile)
    assert np.all(out["gap_turnover"] <= (out["profile_3"] & out["overnight_gap"]))

    # Algebraic identities with atol=1e-12
    warm_mask = out["warm"]
    assert np.all(out["body_sigma"][warm_mask] >= 0.0)
    assert np.all(out["body_sigma"][warm_mask] <= out["amp_sigma"][warm_mask] + 1e-12)
    assert np.all((out["ber"][warm_mask] >= 0.0) & (out["ber"][warm_mask] <= 1.0 + 1e-12))
    np.testing.assert_allclose(
        out["body_sigma"][warm_mask],
        out["amp_sigma"][warm_mask] * out["ber"][warm_mask],
        rtol=0.0,
        atol=1e-12,
    )

    trade_mask = out["warm"] & out["live"] & (out["rv"] > VOL_FLOOR)
    rv_eff = np.maximum(out["rv"][trade_mask], RV_FLOOR)
    np.testing.assert_allclose(
        out["i_gross"][trade_mask],
        out["amp_sigma"][trade_mask] / np.sqrt(rv_eff),
        rtol=0.0,
        atol=1e-12,
    )
    np.testing.assert_allclose(
        out["i_net"][trade_mask],
        out["i_gross"][trade_mask] * out["ber"][trade_mask],
        rtol=0.0,
        atol=1e-12,
    )
    np.testing.assert_allclose(
        out["i_net"][trade_mask],
        out["body_sigma"][trade_mask] / np.sqrt(rv_eff),
        rtol=0.0,
        atol=1e-12,
    )

    # inet_pct NaN for first MIN_PCT_BARS warm/live/trade bars, then in [0, 100]
    pct_mask = np.isfinite(out["inet_pct"])
    assert not pct_mask[:120 + MIN_PCT_BARS].any()
    assert pct_mask[120 + MIN_PCT_BARS:].all()
    assert np.all((out["inet_pct"][pct_mask] >= 0.0) & (out["inet_pct"][pct_mask] <= 100.0))


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_causal_prefix_invariance(market):
    ohlcv = _profile_showcase_ohlcv()
    full = compute_vol_impact(*ohlcv, market=market, lookback=120)
    for k in (1, 2, 50, 120, 121, 140, 165, 200, 239):
        part = compute_vol_impact(*(arr[:k] for arr in ohlcv), market=market, lookback=120)
        for key in ALL_KEYS:
            np.testing.assert_array_equal(part[key], full[key][:k], err_msg=f"{key} @ k={k}")


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_last_bar_price_and_volume_cannot_move_its_own_baseline(market):
    ohlcv = _profile_showcase_ohlcv()
    base = compute_vol_impact(*ohlcv, market=market, lookback=120)
    bumped = [arr.copy() for arr in ohlcv]
    # Drastically change last bar's OHLC and volume
    bumped[0][-1] *= 0.85
    bumped[1][-1] *= 1.35
    bumped[2][-1] *= 0.70
    bumped[3][-1] *= 1.25
    bumped[4][-1] *= 15.0
    moved = compute_vol_impact(*bumped, market=market, lookback=120)

    assert moved["rv"][-1] != base["rv"][-1]
    assert moved["i_gross"][-1] != base["i_gross"][-1]
    assert moved["sigma_base"][-1] == base["sigma_base"][-1]
    assert moved["dv_base"][-1] == base["dv_base"][-1]
    # Because inet_buf excludes the current bar, an extreme current i_net reaches exactly 100.0
    assert moved["inet_pct"][-1] == 100.0


# --------------------------------------------------------------------------- #
# Task 2: Pine scalar parity, .pine sync & guardrails, AST purity, Py 3.10
# --------------------------------------------------------------------------- #

PKG_DIR = Path(__file__).resolve().parents[1] / "src" / "indicators" / "vol_impact"
SRC_PATH = PKG_DIR / "__init__.py"
PINE_PATH = PKG_DIR / "vol_impact_v1.pine"
README_PATH = PKG_DIR / "README.md"


def _pine_scalar_ref(
    opens,
    highs,
    lows,
    closes,
    volumes,
    *,
    market: str,
    lookback: int = 120,
    half_life: float = 25.0,
    rv_high: float = 1.8,
    amp_wide: float = 1.8,
    ber_high: float = 0.60,
):
    """Bar-by-bar transliteration of vol_impact_v1.pine using only ``math`` scalars."""
    nan = float("nan")
    alpha = 1.0 - math.pow(0.5, 1.0 / half_life)
    n_eff = 2.0 / alpha - 1.0
    k_yz = 0.34 / (1.34 + (n_eff + 1.0) / max(n_eff - 1.0, 1.0))
    use_gk = market == "crypto"
    is_equity = not use_gk
    state: dict[str, float] = {}

    def ewma(site: str, src: float, a: float) -> float:
        acc = state.get(site, nan)
        if not math.isnan(src):
            acc = src if math.isnan(acc) else acc + a * (src - acc)
        state[site] = acc
        return acc

    out = {k: [] for k in ALL_KEYS}
    xs: list[float] = []
    sigmas: list[float] = []
    dv_buf: list[float] = []
    inet_buf: list[float] = []

    for t in range(len(closes)):
        x = math.log(closes[t])
        o = math.log(opens[t])
        h = math.log(highs[t])
        l = math.log(lows[t])

        d_hl = h - l
        d_xo = x - o
        gk_raw = max(0.0, 0.5 * (d_hl * d_hl) - (2.0 * math.log(2.0) - 1.0) * (d_xo * d_xo))
        var_gk = ewma("gk", gk_raw, alpha)

        r_o = o - xs[t - 1] if t >= 1 else nan
        r_c = x - o
        mu_o = ewma("mu_o", r_o, alpha)
        mu_c = ewma("mu_c", r_c, alpha)
        d_o = r_o - mu_o
        d_c = r_c - mu_c
        var_o = ewma("var_o", d_o * d_o, alpha)
        var_c = ewma("var_c", d_c * d_c, alpha)
        rs_raw = max(0.0, (h - x) * (h - o) + (l - x) * (l - o))
        var_rs = ewma("rs", rs_raw, alpha)
        var_yz = var_o + k_yz * var_c + (1.0 - k_yz) * var_rs

        var_sel = var_gk if use_gk else var_yz
        sigma_m = nan if math.isnan(var_sel) else math.sqrt(max(var_sel, 1e-12))
        sigma_base = sigmas[t - 1] if t >= 1 else nan
        xs.append(x)
        sigmas.append(sigma_m)

        dv = closes[t] * volumes[t]
        is_up = closes[t] >= opens[t]

        is_warm = (len(dv_buf) == lookback) and (not math.isnan(sigma_base)) and (sigma_base > STD_EPS)
        dv_base = rv = amp_sigma = body_sigma = ber = gap_sigma = i_gross = i_net = inet_pct = nan
        is_live = overnight_gap = has_trade = high_vol = False
        p1 = p2 = p3 = p4 = gap_turnover = False
        prof = 0

        if is_warm:
            s_dv = sorted(dv_buf)
            half_idx = lookback // 2
            dv_base = s_dv[half_idx] if (lookback % 2 == 1) else 0.5 * (s_dv[half_idx - 1] + s_dv[half_idx])
            amp_sigma = (h - l) / sigma_base
            raw_body_sigma = abs(x - o) / sigma_base
            body_sigma = min(amp_sigma, raw_body_sigma)
            ber = (body_sigma / amp_sigma) if amp_sigma > 0.0 else 0.0
            gap_sigma = (abs(o - xs[t - 1]) / sigma_base) if (is_equity and t >= 1) else 0.0
            is_live = dv_base > STD_EPS

            if is_live:
                rv = dv / dv_base
                overnight_gap = is_equity and (gap_sigma > GAP_SIGMA)
                has_trade = rv > VOL_FLOOR
                if has_trade:
                    rv_eff = max(rv, RV_FLOOR)
                    root_rv = math.sqrt(rv_eff)
                    i_gross = amp_sigma / root_rv
                    i_net = i_gross * ber

                    n_buf = len(inet_buf)
                    if n_buf >= min(MIN_PCT_BARS, lookback):
                        n_lt = 0
                        n_eq = 0
                        for v_hist in inet_buf:
                            if v_hist < i_net - CMP_EPS:
                                n_lt += 1
                            elif abs(v_hist - i_net) <= CMP_EPS:
                                n_eq += 1
                        inet_pct = 100.0 * (n_lt + 0.5 * n_eq) / n_buf

                    body_drive = amp_wide * ber_high
                    high_vol = rv >= rv_high
                    has_swing = (amp_sigma >= amp_wide) or (body_sigma >= body_drive)
                    p1 = high_vol and has_swing and (ber >= ber_high) and (i_net >= INET_MIN)
                    p2 = high_vol and has_swing and (not p1)
                    p3 = high_vol and (not has_swing) and ((body_sigma <= BODY_SMALL_SIGMA) or overnight_gap)
                    p4 = (not high_vol) and (body_sigma >= body_drive) and (ber >= ber_high)
                    gap_turnover = p3 and overnight_gap
                    prof = 1 if p1 else (2 if p2 else (3 if p3 else (4 if p4 else 0)))

        dv_buf.append(dv)
        while len(dv_buf) > lookback:
            dv_buf.pop(0)
        if is_warm and is_live and has_trade:
            inet_buf.append(i_net)
            while len(inet_buf) > lookback:
                inet_buf.pop(0)

        row = {
            "sigma": sigma_m, "sigma_base": sigma_base, "dv": dv, "dv_base": dv_base,
            "rv": rv, "amp_sigma": amp_sigma, "ber": ber, "body_sigma": body_sigma,
            "gap_sigma": gap_sigma, "i_gross": i_gross, "i_net": i_net, "inet_pct": inet_pct,
            "profile": prof, "warm": is_warm, "live": is_live, "is_up": is_up,
            "high_vol": high_vol, "overnight_gap": overnight_gap, "gap_turnover": gap_turnover,
            "profile_1": p1, "profile_2": p2, "profile_3": p3, "profile_4": p4,
        }
        for k in ALL_KEYS:
            out[k].append(row[k])

    return {
        k: np.array(
            out[k],
            dtype=np.bool_ if k in BOOL_KEYS else (np.int64 if k in INT_KEYS else np.float64),
        )
        for k in ALL_KEYS
    }


@pytest.mark.parametrize("cfg", [
    {"market": "equity", "lookback": 120},
    {"market": "crypto", "lookback": 120},
    {"market": "equity", "lookback": 21},
    {"market": "crypto", "lookback": 20},
], ids=["equity-120", "crypto-120", "equity-21-odd", "crypto-20-even"])
def test_matches_pine_scalar_reference(cfg):
    ohlcv = _profile_showcase_ohlcv()
    got = compute_vol_impact(*ohlcv, **cfg)
    ref = _pine_scalar_ref(*(arr.tolist() for arr in ohlcv), **cfg)
    for key in FLOAT_KEYS:
        np.testing.assert_allclose(got[key], ref[key], rtol=1e-12, atol=1e-12, equal_nan=True, err_msg=key)
    for key in INT_KEYS + BOOL_KEYS:
        np.testing.assert_array_equal(got[key], ref[key], err_msg=key)


@pytest.mark.parametrize("market", ["equity", "crypto"])
@pytest.mark.parametrize("lookback", [20, 21])
def test_halt_resume_and_tied_inet_percentile_matches_pine_ref(market, lookback):
    """Covers zero-vol halt, resume, flat H==L ties (i_net == 0.0) in inet_pct."""
    o, h, l, c, v = _random_ohlcv(160, seed=77)
    o, h, l, c, v = (arr.copy() for arr in (o, h, l, c, v))
    # Create repeated flat bars (exact i_net == 0.0 ties) before and after a halt
    for idx in (30, 32, 34, 48, 50, 120, 125):
        o[idx] = h[idx] = l[idx] = c[idx] = c[idx - 1]
    # Halt for 25 bars then resume
    v[60:85] = 0.0

    got = compute_vol_impact(o, h, l, c, v, market=market, lookback=lookback)
    ref = _pine_scalar_ref(o.tolist(), h.tolist(), l.tolist(), c.tolist(), v.tolist(),
                           market=market, lookback=lookback)

    # Tied 0.0 values should produce strictly positive mid-rank percentile when multiple zeros exist
    assert np.isfinite(got["inet_pct"][50]) and got["inet_pct"][50] > 0.0
    assert not got["live"][75:85].any()
    assert got["live"][110:].all()

    for key in FLOAT_KEYS:
        np.testing.assert_allclose(got[key], ref[key], rtol=1e-12, atol=1e-12, equal_nan=True, err_msg=key)
    for key in INT_KEYS + BOOL_KEYS:
        np.testing.assert_array_equal(got[key], ref[key], err_msg=key)


def test_pine_sync_defaults_guards_and_display_rules():
    assert PINE_PATH.is_file(), f"Missing {PINE_PATH}"
    pine = PINE_PATH.read_text(encoding="utf-8")

    # Version & indicator declaration
    assert pine.lstrip().startswith("//@version=6")
    assert 'indicator("Vol + RVOL 量价冲击融合版 v1.0"' in pine
    assert 'shorttitle="Vol Impact v1.0"' in pine
    assert "overlay=true" in pine
    assert "scale=scale.none" in pine
    assert "format=format.volume" in pine
    assert "max_labels_count=500" in pine

    # Core numeric inputs match Python signature defaults 1:1
    def pine_num_default(name: str) -> float:
        m = re.search(rf"^{name}\s*=\s*input\.(?:int|float)\(\s*([0-9.]+)", pine, re.MULTILINE)
        assert m, f"{name} input not found in {PINE_PATH.name}"
        return float(m.group(1))

    params = inspect.signature(compute_vol_impact).parameters
    for pine_name, py_name in (
        ("lookback", "lookback"),
        ("halfLife", "half_life"),
        ("rvHigh", "rv_high"),
        ("ampWide", "amp_wide"),
        ("berHigh", "ber_high"),
    ):
        assert pine_num_default(pine_name) == params[py_name].default, pine_name

    # Required display & mode inputs
    assert pine_num_default("volMaLen") == 20.0
    assert pine_num_default("volHeightPct") == 22.0
    for bool_name in ("showVolMa", "showThresh", "showLabels", "showPanel"):
        assert re.search(rf"^{bool_name}\s*=\s*input\.bool\(\s*true\b", pine, re.MULTILINE), bool_name
    assert re.search(r'^volMode\s*=\s*input\.string\(\s*"Auto"', pine, re.MULTILINE)
    assert re.search(r'^panelPos\s*=\s*input\.string\(\s*"middle_right"', pine, re.MULTILINE)

    # Forbidden Pine functions & patterns
    assert "ta.ema(" not in pine
    assert "ta.median(" not in pine
    assert "math.pow(h" not in pine
    assert not re.search(r"math\.pow\([^,]+,\s*2(?:\.0)?\s*\)", pine)

    # Objective terminology only (no subjective accumulation/distribution or misleading Profile 4 wording)
    assert "吸筹" not in pine
    assert "派发" not in pine
    assert "缩量轻推" not in pine
    assert "轻推走强" not in pine
    assert "④ 非高量轻推" in pine

    # Parameter product conflict guard aligned with Python (ampWide * berHigh <= BODY_SMALL_SIGMA)
    assert "ampWide * berHigh <= BODY_SMALL_SIGMA" in pine
    assert "runtime.error(" in pine

    # CMP_EPS parity constant in Pine
    assert "CMP_EPS" in pine and "1e-12" in pine

    # Codex P1 Rule 1: conventional high-vol bars retain saturation + dot
    assert "profile == 0 and highVol" in pine
    assert "#059669" in pine and "#dc2626" in pine
    assert "color.new(#26a69a, 75)" in pine and "color.new(#ef5350, 75)" in pine
    assert "plot.style_circles" in pine

    # Codex P1 Rule 2: ceilBase excludes threshVol; threshPlot capped at ceilBase * 1.35 with linebr
    ceil_match = re.search(r"ceilBase\s*=\s*(.+)", pine)
    assert ceil_match, "ceilBase definition missing"
    assert "threshVol" not in ceil_match.group(1)
    assert "ceilBase * 1.35" in pine
    assert "plot.style_linebr" in pine

    # Status line + data window plots: threshVol stays format.volume; 8 dimensionless ratios use format.price + precision
    status_display_rx = r"display\s*=\s*display\.status_line\s*\+\s*display\.data_window"
    thresh_m = re.search(rf"plot\(\s*threshVol\s*,([^\n]*)", pine)
    assert thresh_m, "Missing status_line+data_window plot for threshVol"
    assert re.search(status_display_rx, thresh_m.group(1))
    assert "format=format.price" not in thresh_m.group(1)

    ratio_precisions = {
        "rv": 3,
        "ampSigma": 3,
        "ber": 3,
        "iGross": 3,
        "iNet": 3,
        "gapSigma": 3,
        "inetPct": 1,
        "float(profile)": 0,
    }
    for expr, prec in ratio_precisions.items():
        m = re.search(rf"plot\(\s*{re.escape(expr)}\s*,([^\n]*)", pine)
        assert m, f"Missing status_line+data_window plot for {expr}"
        line = m.group(1)
        assert re.search(status_display_rx, line), f"Missing display on {expr}"
        assert re.search(r"format\s*=\s*format\.price\b", line), f"Missing format=format.price on {expr}"
        assert re.search(rf"precision\s*=\s*{prec}\b", line), f"Missing precision={prec} on {expr}"

    # Compact 2x5 table
    assert re.search(r"table\.new\([^,]+,\s*2\s*,\s*5\b", pine)

    # Exactly 5 alertcondition calls, all gated by barstate.isconfirmed
    alerts = re.findall(r"alertcondition\(([^,\n]+),", pine)
    assert len(alerts) == 5, f"Expected 5 alertconditions, got {len(alerts)}"
    for cond in alerts:
        assert cond.strip().startswith("barstate.isconfirmed and "), f"Ungated alert: {cond}"


def test_readme_exists_and_documents_contract():
    assert README_PATH.is_file(), f"Missing {README_PATH}"
    text = README_PATH.read_text(encoding="utf-8")
    assert "compute_vol_impact" in text
    assert "vol_impact_v1.pine" in text
    assert "Once Per Bar Close" in text
    assert "吸筹" not in text and "派发" not in text
    assert "缩量轻推" not in text and "轻推走强" not in text


def test_python_ast_purity_and_py310_compatibility():
    src = SRC_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 10))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "math", "numpy"}, f"Unexpected imports: {imported}"
