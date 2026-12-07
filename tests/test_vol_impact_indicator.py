"""Tests for Vol + RVOL Volume-Impact Fusion indicator v1.1 (OWE-44)."""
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
    CMP_EPS,
    CRYPTO_PCT_LOOKBACK,
    EQUITY_PCT_LOOKBACK,
    MIN_PCT_BARS,
    RV_FLOOR,
    STD_EPS,
    VOL_FLOOR,
    compute_vol_impact,
)

FLOAT_KEYS = (
    "vol_mean", "vol_std", "rvol", "z_score", "thresh_vol",
    "sigma", "sigma_base", "dv", "dv_base", "rv_dv",
    "amp_sigma", "body_sigma", "ber", "i_gross", "i_net", "inet_pct",
)
BOOL_KEYS = ("warm", "live", "is_up", "is_spike")
ALL_KEYS = FLOAT_KEYS + BOOL_KEYS

PKG_DIR = Path(__file__).resolve().parents[1] / "src" / "indicators" / "vol_impact"
SRC_PATH = PKG_DIR / "__init__.py"
PINE_PATH = PKG_DIR / "vol_impact_v1.pine"
README_PATH = PKG_DIR / "README.md"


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


def _showcase_ohlcv(n: int = 860, seed: int = 20261207):
    """Deterministic series covering spikes, consensus drives, wide wicks, and low-vol bars."""
    o, h, l, c, v = _random_ohlcv(n, seed=seed, vol=0.015)
    o, h, l, c, v = (arr.copy() for arr in (o, h, l, c, v))
    if n >= 200:
        i1, i2 = n - 55, n - 50
        base_vol = float(np.mean(v[i1 - 50:i1]))

        # Massive spike + clean consensus body
        prev_c = c[i1 - 1]
        o[i1] = prev_c
        c[i1] = prev_c * math.exp(-0.11)
        h[i1] = o[i1] * math.exp(0.01)
        l[i1] = c[i1] * math.exp(-0.02)
        v[i1] = base_vol * 6.5

        # Massive spike + long wicks / low BER disagreement
        prev_c = c[i2 - 1]
        o[i2] = prev_c
        c[i2] = prev_c * math.exp(-0.004)
        h[i2] = prev_c * math.exp(0.045)
        l[i2] = prev_c * math.exp(-0.045)
        v[i2] = base_vol * 5.8

    return o, h, l, c, v


def test_constants_and_reexport():
    assert top_level_compute_vol_impact is compute_vol_impact
    assert STD_EPS == 1e-9
    assert VOL_FLOOR == 1e-12
    assert RV_FLOOR == 0.25
    assert MIN_PCT_BARS == 20
    assert CMP_EPS == 1e-12
    assert EQUITY_PCT_LOOKBACK == 504
    assert CRYPTO_PCT_LOOKBACK == 730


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
    {"rvol_len": True},
    {"rvol_len": 4},
    {"rvol_len": 50.0},
    {"rvol_mode": "zscore"},
    {"rvol_mode": None},
    {"thresh_val": True},
    {"thresh_val": 0.0},
    {"thresh_val": -1.0},
    {"thresh_val": float("nan")},
    {"thresh_val": float("inf")},
    {"dv_lookback": True},
    {"dv_lookback": 19},
    {"dv_lookback": 120.0},
    {"pct_lookback": True},
    {"pct_lookback": 19},
    {"pct_lookback": 504.0},
    {"half_life": True},
    {"half_life": 0.0},
    {"half_life": -1.0},
    {"half_life": float("nan")},
    {"half_life": float("inf")},
    {"half_life": 1e20},
])
def test_bad_parameters_are_rejected(kwargs):
    with pytest.raises(ValueError):
        compute_vol_impact(*_random_ohlcv(10), market="equity", **kwargs)


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_output_contract_has_no_discrete_profiles(market):
    n = 200
    out = compute_vol_impact(*_random_ohlcv(n), market=market)
    assert set(out) == set(ALL_KEYS)
    assert len(out) == 20
    assert "profile" not in out
    for key in FLOAT_KEYS:
        assert out[key].dtype == np.float64 and out[key].shape == (n,), key
    for key in BOOL_KEYS:
        assert out[key].dtype == np.bool_ and out[key].shape == (n,), key


def test_rvol_zscore_and_multiple_modes_match_owe22_definition():
    o, h, l, c, v = _showcase_ohlcv(220)
    out_std = compute_vol_impact(o, h, l, c, v, market="equity", rvol_len=50, rvol_mode="std", thresh_val=2.0)
    out_mul = compute_vol_impact(o, h, l, c, v, market="equity", rvol_len=50, rvol_mode="multiple", thresh_val=2.0)

    assert np.isnan(out_std["z_score"][:50]).all()
    assert np.isnan(out_std["rvol"][:50]).all()
    assert np.isfinite(out_std["z_score"][50:]).all()
    assert np.isfinite(out_std["rvol"][50:]).all()

    # Verify exact causal population mean/std at bar 120 (prior bars 70..119)
    exp_mean = float(np.mean(v[70:120]))
    exp_std = float(np.std(v[70:120], ddof=0))
    assert math.isclose(out_std["vol_mean"][120], exp_mean, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(out_std["vol_std"][120], exp_std, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(out_std["z_score"][120], (v[120] - exp_mean) / exp_std, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(out_std["thresh_vol"][120], exp_mean + 2.0 * exp_std, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(out_mul["thresh_vol"][120], exp_mean * 2.0, rel_tol=0.0, abs_tol=1e-12)


def test_two_year_auto_pct_lookback_differs_between_equity_504_and_crypto_730():
    ohlcv = _showcase_ohlcv(860)
    eq_auto = compute_vol_impact(*ohlcv, market="equity")
    eq_504 = compute_vol_impact(*ohlcv, market="equity", pct_lookback=504)
    cr_auto = compute_vol_impact(*ohlcv, market="crypto")
    cr_730 = compute_vol_impact(*ohlcv, market="crypto", pct_lookback=730)
    cr_504 = compute_vol_impact(*ohlcv, market="crypto", pct_lookback=504)

    np.testing.assert_array_equal(eq_auto["inet_pct"], eq_504["inet_pct"])
    np.testing.assert_array_equal(cr_auto["inet_pct"], cr_730["inet_pct"])
    # At bar 855 (> 120 + 504), 730-bar vs 504-bar window produces distinct rolling denominators
    assert not np.array_equal(cr_auto["inet_pct"][700:], cr_504["inet_pct"][700:])

    # Showcase bar 805 (high consensus) vs bar 810 (wide wick disagreement)
    assert bool(cr_auto["is_spike"][805]) is True
    assert bool(cr_auto["is_spike"][810]) is True
    assert cr_auto["z_score"][805] > 4.0
    assert cr_auto["inet_pct"][805] > 95.0
    assert cr_auto["inet_pct"][810] < 20.0


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_zero_volume_halt_and_constant_volume_flat_std_fail_closed(market):
    o, h, l, c, v = _random_ohlcv(180, seed=31)
    v = v.copy()
    # Constant volume across 50 bars -> vol_std == 0 -> z_score & std thresh_vol become NaN, no ZeroDivision
    v[10:65] = 1000.0
    # Extended zero-volume halt -> live=False, then resumes
    v[90:120] = 0.0
    out = compute_vol_impact(o, h, l, c, v, market=market, rvol_len=50, dv_lookback=20, pct_lookback=40)

    assert out["vol_std"][62] == 0.0
    assert np.isnan(out["z_score"][62])
    assert np.isnan(out["thresh_vol"][62])
    assert bool(out["is_spike"][62]) is False
    assert math.isclose(out["rvol"][62], 1.0, rel_tol=0.0, abs_tol=1e-12)

    assert not out["live"][105:120].any()
    assert out["live"][135:].all()
    assert np.isfinite(out["inet_pct"][135:]).all()


@pytest.mark.parametrize("market", ["equity", "crypto"])
def test_causal_prefix_invariance_and_baseline_isolation(market):
    ohlcv = _showcase_ohlcv(300)
    full = compute_vol_impact(*ohlcv, market=market)
    for k in (1, 50, 51, 120, 141, 220, 299):
        part = compute_vol_impact(*(arr[:k] for arr in ohlcv), market=market)
        for key in ALL_KEYS:
            np.testing.assert_array_equal(part[key], full[key][:k], err_msg=f"{key} @ k={k}")

    bumped = [arr.copy() for arr in ohlcv]
    bumped[1][-1] *= 2.40
    bumped[3][-1] *= 2.30
    bumped[4][-1] *= 2.0
    moved = compute_vol_impact(*bumped, market=market)
    assert moved["vol_mean"][-1] == full["vol_mean"][-1]
    assert moved["vol_std"][-1] == full["vol_std"][-1]
    assert moved["sigma_base"][-1] == full["sigma_base"][-1]
    assert moved["dv_base"][-1] == full["dv_base"][-1]
    assert moved["inet_pct"][-1] == 100.0


def _pine_scalar_ref(
    opens,
    highs,
    lows,
    closes,
    volumes,
    *,
    market: str,
    rvol_len: int = 50,
    rvol_mode: str = "std",
    thresh_val: float = 2.0,
    dv_lookback: int = 120,
    pct_lookback: int | None = None,
    half_life: float = 25.0,
):
    """Bar-by-bar pure scalar transliteration of vol_impact_v1.pine v1.1."""
    nan = float("nan")
    alpha = 1.0 - math.pow(0.5, 1.0 / half_life)
    n_eff = 2.0 / alpha - 1.0
    k_yz = 0.34 / (1.34 + (n_eff + 1.0) / max(n_eff - 1.0, 1.0))
    use_gk = market == "crypto"
    pct_len = (CRYPTO_PCT_LOOKBACK if use_gk else EQUITY_PCT_LOOKBACK) if pct_lookback is None else pct_lookback
    is_std_mode = rvol_mode == "std"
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
    vol_buf: list[float] = []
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

        vol_safe = max(volumes[t], 0.0)
        dv = closes[t] * vol_safe
        is_up = closes[t] >= opens[t]

        b_mean = b_std = rvol = z_score = thresh_line = nan
        is_spike = False
        if len(vol_buf) == rvol_len:
            b_mean = sum(vol_buf) / float(rvol_len)
            var_sum = sum((vv - b_mean) * (vv - b_mean) for vv in vol_buf)
            b_std = math.sqrt(var_sum / float(rvol_len))
            rvol = (vol_safe / b_mean) if b_mean > STD_EPS else nan
            z_score = ((vol_safe - b_mean) / b_std) if b_std > STD_EPS else nan
            if is_std_mode:
                thresh_line = (b_mean + thresh_val * b_std) if b_std > STD_EPS else nan
            else:
                thresh_line = (b_mean * thresh_val) if b_mean > STD_EPS else nan
            is_spike = (vol_safe > VOL_FLOOR) and (not math.isnan(thresh_line)) and (vol_safe >= thresh_line)

        is_warm = (len(dv_buf) == dv_lookback) and (not math.isnan(sigma_base)) and (sigma_base > STD_EPS)
        is_live = has_trade = False
        dv_base = rv_dv = amp_sigma = body_sigma = ber = i_gross = i_net = inet_pct = nan

        if is_warm:
            s_dv = sorted(dv_buf)
            half_idx = dv_lookback // 2
            dv_base = s_dv[half_idx] if (dv_lookback % 2 == 1) else 0.5 * (s_dv[half_idx - 1] + s_dv[half_idx])
            amp_sigma = (h - l) / sigma_base
            body_sigma = min(amp_sigma, abs(x - o) / sigma_base)
            ber = (body_sigma / amp_sigma) if amp_sigma > 0.0 else 0.0
            is_live = dv_base > STD_EPS
            if is_live:
                rv_dv = dv / dv_base
                has_trade = rv_dv > VOL_FLOOR
                if has_trade:
                    rv_eff = max(rv_dv, RV_FLOOR)
                    i_gross = amp_sigma / math.sqrt(rv_eff)
                    i_net = i_gross * ber
                    n_buf = len(inet_buf)
                    if n_buf >= min(MIN_PCT_BARS, pct_len):
                        n_lt = sum(1 for v_h in inet_buf if v_h < i_net - CMP_EPS)
                        n_eq = sum(1 for v_h in inet_buf if abs(v_h - i_net) <= CMP_EPS)
                        inet_pct = 100.0 * (n_lt + 0.5 * n_eq) / n_buf

        vol_buf.append(vol_safe)
        while len(vol_buf) > rvol_len:
            vol_buf.pop(0)
        dv_buf.append(dv)
        while len(dv_buf) > dv_lookback:
            dv_buf.pop(0)
        if is_warm and is_live and has_trade:
            inet_buf.append(i_net)
            while len(inet_buf) > pct_len:
                inet_buf.pop(0)

        row = {
            "vol_mean": b_mean, "vol_std": b_std, "rvol": rvol, "z_score": z_score,
            "thresh_vol": thresh_line, "sigma": sigma_m, "sigma_base": sigma_base,
            "dv": dv, "dv_base": dv_base, "rv_dv": rv_dv, "amp_sigma": amp_sigma,
            "body_sigma": body_sigma, "ber": ber, "i_gross": i_gross, "i_net": i_net,
            "inet_pct": inet_pct, "warm": is_warm, "live": is_live, "is_up": is_up,
            "is_spike": is_spike,
        }
        for k in ALL_KEYS:
            out[k].append(row[k])

    return {
        k: np.array(out[k], dtype=np.bool_ if k in BOOL_KEYS else np.float64)
        for k in ALL_KEYS
    }


@pytest.mark.parametrize("cfg", [
    {"market": "equity"},
    {"market": "crypto"},
    {"market": "equity", "rvol_mode": "multiple", "dv_lookback": 21, "pct_lookback": 100},
    {"market": "crypto", "rvol_len": 25, "dv_lookback": 20, "pct_lookback": 80},
], ids=["equity-auto504", "crypto-auto730", "equity-mul-odd", "crypto-custom"])
def test_matches_pine_scalar_reference(cfg):
    ohlcv = _showcase_ohlcv(860)
    got = compute_vol_impact(*ohlcv, **cfg)
    ref = _pine_scalar_ref(*(arr.tolist() for arr in ohlcv), **cfg)
    for key in FLOAT_KEYS:
        np.testing.assert_allclose(got[key], ref[key], rtol=1e-12, atol=1e-12, equal_nan=True, err_msg=key)
    for key in BOOL_KEYS:
        np.testing.assert_array_equal(got[key], ref[key], err_msg=key)


def test_pine_v1_1_sync_owe22_preservation_and_two_year_percentile():
    pine = PINE_PATH.read_text(encoding="utf-8")
    assert pine.lstrip().startswith("//@version=6")
    assert 'indicator("Vol + RVOL 量价冲击融合版 v1.1"' in pine
    assert "overlay=true" in pine and "scale=scale.none" in pine and "format=format.volume" in pine

    # Verify OWE-22 defaults and Python parameter parity
    params = inspect.signature(compute_vol_impact).parameters
    for pine_name, py_name in (
        ("rvolLen", "rvol_len"),
        ("threshVal", "thresh_val"),
        ("dvLookback", "dv_lookback"),
        ("halfLife", "half_life"),
    ):
        m = re.search(rf"^{pine_name}\s*=\s*input\.(?:int|float)\(\s*([0-9.]+)", pine, re.MULTILINE)
        assert m and float(m.group(1)) == params[py_name].default, pine_name

    assert "EQUITY_PCT_LOOKBACK = 504" in pine
    assert "CRYPTO_PCT_LOOKBACK = 730" in pine
    assert 'mode          = input.string("标准差 (均值 + Nσ)"' in pine
    assert 'autoPctLen       = input.bool(true' in pine

    # Discrete profiles completely removed; OWE-22 colors + spike label (σ · Pxx) preserved
    for removed in ("①一致", "②分歧", "③窄幅", "③跳空", "④轻推", "profile1", "profile2"):
        assert removed not in pine
    assert "color.new(#26a69a, 72)" in pine and "color.new(#ef5350, 72)" in pine
    assert "#059669" in pine and "#dc2626" in pine
    assert r'rvolPart + "\n" + pctPart' in pine
    assert " · P" not in pine
    assert "textalign=text.align_center" in pine

    # Status line + data window decimal formatting
    status_rx = r"display\s*=\s*display\.status_line\s*\+\s*display\.data_window"
    for expr, prec in (
        ("rvol", 2),
        ("zScore", 2),
        ("inetPct", 1),
        ("iNet", 3),
        ("ampSigma", 2),
        ("ber", 3),
    ):
        m = re.search(rf"plot\(\s*{re.escape(expr)}\s*,([^\n]*)", pine)
        assert m, expr
        assert re.search(status_rx, m.group(1))
        assert re.search(r"format\s*=\s*format\.price\b", m.group(1))
        assert re.search(rf"precision\s*=\s*{prec}\b", m.group(1))


def test_readme_and_python_3_10_purity():
    text = README_PATH.read_text(encoding="utf-8")
    assert "504" in text and "730" in text and "compute_vol_impact" in text

    src = SRC_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, feature_version=(3, 10))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "math", "numpy"}
