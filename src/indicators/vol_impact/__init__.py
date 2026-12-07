"""Vol + RVOL Volume-Impact Fusion indicator (Python twin of ``vol_impact_v1.pine``).

Pure math: no I/O, no pandas, no timestamps.  Every bar ``t`` only reads bars
``<= t``; rolling dollar-volume median (``dv_base``), volatility baseline
(``sigma_base = sigma[t - 1]``), and ``i_net`` percentile rank (``inet_pct``)
read strictly from buffers filled *before* bar ``t`` (zero look-ahead).

Profiles (mutually exclusive, ``0`` when none applies):
    1  Consensus drive  — high volume, wide swing, high BER, high net impact
    2  Wide divergence  — high volume, wide swing, failing consensus criteria
    3  Narrow / gap     — high volume, non-wide swing, small body or >2σ gap
    4  Light push       — normal volume, strong directional body & high BER
"""

from __future__ import annotations

import math

import numpy as np

STD_EPS: float = 1e-9
VOL_FLOOR: float = 1e-12
RV_FLOOR: float = 0.25
BODY_SMALL_SIGMA: float = 0.50
INET_MIN: float = 0.70
GAP_SIGMA: float = 2.0
MIN_PCT_BARS: int = 20
CMP_EPS: float = 1e-12

_MARKETS = frozenset({"equity", "crypto"})
_GK_K = 2.0 * math.log(2.0) - 1.0


def _real(name: str, value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"{name} must be a real number")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite")
    return out


def _integer(name: str, value, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


def _to_1d_float(name: str, seq) -> np.ndarray:
    if isinstance(seq, np.ndarray):
        if seq.ndim != 1 or seq.dtype.kind not in ("i", "u", "f"):
            raise ValueError(f"{name} must be a 1D real numeric array")
        return seq.astype(np.float64, copy=False)
    try:
        raw = np.asarray(seq, dtype=object)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a numeric sequence") from exc
    if raw.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    for item in raw.tolist():
        if isinstance(item, bool) or not isinstance(item, (int, float, np.integer, np.floating)):
            raise ValueError(f"{name} must contain only real numbers")
    return np.asarray(raw, dtype=np.float64)


def _ohlcv(opens, highs, lows, closes, volumes) -> tuple[np.ndarray, ...]:
    o_px = _to_1d_float("opens", opens)
    h_px = _to_1d_float("highs", highs)
    l_px = _to_1d_float("lows", lows)
    c_px = _to_1d_float("closes", closes)
    v_px = _to_1d_float("volumes", volumes)

    n = c_px.size
    if n < 1 or any(arr.size != n for arr in (o_px, h_px, l_px, v_px)):
        raise ValueError("opens/highs/lows/closes/volumes must be non-empty and equal-length")
    for arr in (o_px, h_px, l_px, c_px):
        if not np.all(np.isfinite(arr)) or np.any(arr <= 0.0):
            raise ValueError("prices must be finite and strictly positive")
    if np.any(h_px < l_px):
        raise ValueError("high must not be below low")
    if not np.all(np.isfinite(v_px)) or np.any(v_px < 0.0):
        raise ValueError("volumes must be finite and non-negative")
    return o_px, h_px, l_px, c_px, v_px


def _ewma(values: np.ndarray, alpha: float) -> np.ndarray:
    """Pine ``ewma()``: seeded with the first non-NaN value; NaN holds state."""
    out = np.empty(values.size, dtype=np.float64)
    acc = math.nan
    for i, v in enumerate(values.tolist()):
        if not math.isnan(v):
            acc = v if math.isnan(acc) else acc + alpha * (v - acc)
        out[i] = acc
    return out


def compute_vol_impact(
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
) -> dict[str, np.ndarray]:
    """Return the 23 per-bar Vol+Impact series (12 float64, 1 int64, 10 bool)."""
    o_px, h_px, l_px, c_px, v_px = _ohlcv(opens, highs, lows, closes, volumes)
    if not isinstance(market, str) or market not in _MARKETS:
        raise ValueError("market must be 'equity' or 'crypto'")
    lookback = _integer("lookback", lookback, 20)
    half_life = _real("half_life", half_life)
    rv_high = _real("rv_high", rv_high)
    amp_wide = _real("amp_wide", amp_wide)
    ber_high = _real("ber_high", ber_high)

    if not half_life > 0.0:
        raise ValueError("half_life must be > 0")
    alpha = 1.0 - math.pow(0.5, 1.0 / half_life)
    if not alpha > 0.0:
        raise ValueError("half_life is too large: EWMA alpha underflows to 0")
    if not rv_high > 1.0:
        raise ValueError("rv_high must be > 1.0")
    if not amp_wide > BODY_SMALL_SIGMA:
        raise ValueError(f"amp_wide must be > {BODY_SMALL_SIGMA}")
    if not (0.0 < ber_high <= 1.0):
        raise ValueError("ber_high must satisfy 0.0 < ber_high <= 1.0")
    body_drive = amp_wide * ber_high
    if not body_drive > BODY_SMALL_SIGMA:
        raise ValueError(f"amp_wide * ber_high must be > {BODY_SMALL_SIGMA}")

    n = c_px.size
    x = np.log(c_px)
    o = np.log(o_px)
    h = np.log(h_px)
    l = np.log(l_px)

    is_equity = market == "equity"
    if not is_equity:
        d_hl = h - l
        d_xo = x - o
        var_vol = _ewma(np.maximum(0.0, 0.5 * (d_hl * d_hl) - _GK_K * (d_xo * d_xo)), alpha)
    else:
        r_o = np.full(n, np.nan, dtype=np.float64)
        if n > 1:
            r_o[1:] = o[1:] - x[:-1]
        r_c = x - o
        d_o = r_o - _ewma(r_o, alpha)
        d_c = r_c - _ewma(r_c, alpha)
        var_o = _ewma(d_o * d_o, alpha)
        var_c = _ewma(d_c * d_c, alpha)
        var_rs = _ewma(np.maximum(0.0, (h - x) * (h - o) + (l - x) * (l - o)), alpha)
        n_eff = 2.0 / alpha - 1.0
        k_yz = 0.34 / (1.34 + (n_eff + 1.0) / max(n_eff - 1.0, 1.0))
        var_vol = var_o + k_yz * var_c + (1.0 - k_yz) * var_rs

    sigma = np.sqrt(np.maximum(var_vol, 1e-12))
    sigma_base = np.full(n, np.nan, dtype=np.float64)
    if n > 1:
        sigma_base[1:] = sigma[:-1]

    dv = (c_px * v_px).astype(np.float64, copy=False)
    is_up = (c_px >= o_px).astype(np.bool_, copy=False)

    dv_base = np.full(n, np.nan, dtype=np.float64)
    rv = np.full(n, np.nan, dtype=np.float64)
    amp_sigma = np.full(n, np.nan, dtype=np.float64)
    ber = np.full(n, np.nan, dtype=np.float64)
    body_sigma = np.full(n, np.nan, dtype=np.float64)
    gap_sigma = np.full(n, np.nan, dtype=np.float64)
    i_gross = np.full(n, np.nan, dtype=np.float64)
    i_net = np.full(n, np.nan, dtype=np.float64)
    inet_pct = np.full(n, np.nan, dtype=np.float64)

    profile = np.zeros(n, dtype=np.int64)

    warm = np.zeros(n, dtype=np.bool_)
    live = np.zeros(n, dtype=np.bool_)
    high_vol = np.zeros(n, dtype=np.bool_)
    overnight_gap = np.zeros(n, dtype=np.bool_)
    gap_turnover = np.zeros(n, dtype=np.bool_)
    profile_1 = np.zeros(n, dtype=np.bool_)
    profile_2 = np.zeros(n, dtype=np.bool_)
    profile_3 = np.zeros(n, dtype=np.bool_)
    profile_4 = np.zeros(n, dtype=np.bool_)

    x_list = x.tolist()
    o_list = o.tolist()
    h_list = h.tolist()
    l_list = l.tolist()
    dv_list = dv.tolist()
    sb_list = sigma_base.tolist()

    dv_buf: list[float] = []
    inet_buf: list[float] = []
    half_idx = lookback // 2
    is_odd_lb = (lookback % 2) == 1
    min_pct = min(MIN_PCT_BARS, lookback)

    for t in range(n):
        sb = sb_list[t]
        dv_t = dv_list[t]
        is_warm = (len(dv_buf) == lookback) and math.isfinite(sb) and (sb > STD_EPS)
        is_live = False
        has_trade = False
        inet_v = math.nan

        if is_warm:
            warm[t] = True
            s_dv = sorted(dv_buf)
            dv_b = s_dv[half_idx] if is_odd_lb else 0.5 * (s_dv[half_idx - 1] + s_dv[half_idx])
            amp_s = (h_list[t] - l_list[t]) / sb
            raw_body_s = abs(x_list[t] - o_list[t]) / sb
            body_s = min(amp_s, raw_body_s)
            ber_v = (body_s / amp_s) if (amp_s > 0.0) else 0.0
            gap_s = (abs(o_list[t] - x_list[t - 1]) / sb) if (is_equity and t >= 1) else 0.0

            dv_base[t] = dv_b
            amp_sigma[t] = amp_s
            body_sigma[t] = body_s
            ber[t] = ber_v
            gap_sigma[t] = gap_s

            is_live = dv_b > STD_EPS
            if is_live:
                live[t] = True
                rv_v = dv_t / dv_b
                rv[t] = rv_v
                og = is_equity and (gap_s > GAP_SIGMA)
                overnight_gap[t] = og
                has_trade = rv_v > VOL_FLOOR
                if has_trade:
                    rv_eff = max(rv_v, RV_FLOOR)
                    root_rv = math.sqrt(rv_eff)
                    ig_v = amp_s / root_rv
                    inet_v = ig_v * ber_v
                    i_gross[t] = ig_v
                    i_net[t] = inet_v

                    n_buf = len(inet_buf)
                    if n_buf >= min_pct:
                        n_lt = 0
                        n_eq = 0
                        for v_hist in inet_buf:
                            if v_hist < inet_v - CMP_EPS:
                                n_lt += 1
                            elif abs(v_hist - inet_v) <= CMP_EPS:
                                n_eq += 1
                        inet_pct[t] = 100.0 * (n_lt + 0.5 * n_eq) / n_buf

                    hv = rv_v >= rv_high
                    has_swing = (amp_s >= amp_wide) or (body_s >= body_drive)
                    p1 = hv and has_swing and (ber_v >= ber_high) and (inet_v >= INET_MIN)
                    p2 = hv and has_swing and (not p1)
                    p3 = hv and (not has_swing) and ((body_s <= BODY_SMALL_SIGMA) or og)
                    p4 = (not hv) and (body_s >= body_drive) and (ber_v >= ber_high)
                    gt = p3 and og

                    high_vol[t] = hv
                    gap_turnover[t] = gt
                    profile_1[t] = p1
                    profile_2[t] = p2
                    profile_3[t] = p3
                    profile_4[t] = p4
                    profile[t] = 1 if p1 else (2 if p2 else (3 if p3 else (4 if p4 else 0)))

        dv_buf.append(dv_t)
        while len(dv_buf) > lookback:
            dv_buf.pop(0)
        if is_warm and is_live and has_trade:
            inet_buf.append(inet_v)
            while len(inet_buf) > lookback:
                inet_buf.pop(0)

    return {
        "sigma": sigma,
        "sigma_base": sigma_base,
        "dv": dv,
        "dv_base": dv_base,
        "rv": rv,
        "amp_sigma": amp_sigma,
        "ber": ber,
        "body_sigma": body_sigma,
        "gap_sigma": gap_sigma,
        "i_gross": i_gross,
        "i_net": i_net,
        "inet_pct": inet_pct,
        "profile": profile,
        "warm": warm,
        "live": live,
        "is_up": is_up,
        "high_vol": high_vol,
        "overnight_gap": overnight_gap,
        "gap_turnover": gap_turnover,
        "profile_1": profile_1,
        "profile_2": profile_2,
        "profile_3": profile_3,
        "profile_4": profile_4,
    }
