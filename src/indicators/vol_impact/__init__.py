"""Vol + RVOL Volume-Impact Fusion indicator v1.1 (Python twin of ``vol_impact_v1.pine``).

Pure math: no I/O, no pandas, no timestamps.  Preserves the exact causal
``rvol_len`` (default 50) volume mean / population standard-deviation RVOL
z-score engine from ``Vol + RVOL 放量融合版`` (``OWE-22``) and pairs it with a
causal two-year rolling percentile rank (``impact_pct``, default 504 equity
bars / 730 crypto bars) of normalized unit-move dollar cost:

    rel_dv      = dv / median(prior dv_lookback dv)
    rel_move    = (|close - open| / open) / sigma_base
    impact_cost = rel_dv / max(rel_move, BODY_FLOOR)

Higher ``impact_cost`` / ``impact_pct`` (e.g. P90..P99) = more dollars burned
per unit net price move = stronger **disagreement** (heavy absorption / battle).
Lower ``impact_cost`` / ``impact_pct`` (e.g. P01..P15) = fewer dollars needed
per unit net price move = stronger **consensus** (thin resistance / clean move).
"""

from __future__ import annotations

import math

import numpy as np

STD_EPS: float = 1e-9
VOL_FLOOR: float = 1e-12
BODY_FLOOR: float = 0.05
MIN_PCT_BARS: int = 20
CMP_EPS: float = 1e-12
EQUITY_PCT_LOOKBACK: int = 504
CRYPTO_PCT_LOOKBACK: int = 730

_MARKETS = frozenset({"equity", "crypto"})
_RVOL_MODES = frozenset({"std", "multiple"})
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
    rvol_len: int = 50,
    rvol_mode: str = "std",
    thresh_val: float = 2.0,
    dv_lookback: int = 120,
    pct_lookback: int | None = None,
    half_life: float = 25.0,
) -> dict[str, np.ndarray]:
    """Return the 19 per-bar RVOL + Unit-Move Dollar Cost series (15 float64, 4 bool)."""
    o_px, h_px, l_px, c_px, v_px = _ohlcv(opens, highs, lows, closes, volumes)
    if not isinstance(market, str) or market not in _MARKETS:
        raise ValueError("market must be 'equity' or 'crypto'")
    if not isinstance(rvol_mode, str) or rvol_mode not in _RVOL_MODES:
        raise ValueError("rvol_mode must be 'std' or 'multiple'")

    rvol_len = _integer("rvol_len", rvol_len, 5)
    thresh_val = _real("thresh_val", thresh_val)
    if not thresh_val > 0.0:
        raise ValueError("thresh_val must be > 0")
    dv_lookback = _integer("dv_lookback", dv_lookback, 20)
    if pct_lookback is None:
        pct_len = CRYPTO_PCT_LOOKBACK if market == "crypto" else EQUITY_PCT_LOOKBACK
    else:
        pct_len = _integer("pct_lookback", pct_lookback, 20)

    half_life = _real("half_life", half_life)
    if not half_life > 0.0:
        raise ValueError("half_life must be > 0")
    alpha = 1.0 - math.pow(0.5, 1.0 / half_life)
    if not alpha > 0.0:
        raise ValueError("half_life is too large: EWMA alpha underflows to 0")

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

    vol_mean = np.full(n, np.nan, dtype=np.float64)
    vol_std = np.full(n, np.nan, dtype=np.float64)
    rvol = np.full(n, np.nan, dtype=np.float64)
    z_score = np.full(n, np.nan, dtype=np.float64)
    thresh_vol = np.full(n, np.nan, dtype=np.float64)

    dv_base = np.full(n, np.nan, dtype=np.float64)
    rv_dv = np.full(n, np.nan, dtype=np.float64)
    amp_sigma = np.full(n, np.nan, dtype=np.float64)
    rel_move = np.full(n, np.nan, dtype=np.float64)
    ber = np.full(n, np.nan, dtype=np.float64)
    impact_cost = np.full(n, np.nan, dtype=np.float64)
    impact_pct = np.full(n, np.nan, dtype=np.float64)

    warm = np.zeros(n, dtype=np.bool_)
    live = np.zeros(n, dtype=np.bool_)
    is_spike = np.zeros(n, dtype=np.bool_)

    o_px_list = o_px.tolist()
    h_px_list = h_px.tolist()
    l_px_list = l_px.tolist()
    c_px_list = c_px.tolist()
    h_list = h.tolist()
    l_list = l.tolist()
    v_list = v_px.tolist()
    dv_list = dv.tolist()
    sb_list = sigma_base.tolist()

    vol_buf: list[float] = []
    dv_buf: list[float] = []
    cost_buf: list[float] = []

    is_std_mode = rvol_mode == "std"
    half_idx = dv_lookback // 2
    is_odd_dv = (dv_lookback % 2) == 1
    min_pct = min(MIN_PCT_BARS, pct_len)
    inv_rvol_len = 1.0 / float(rvol_len)

    for t in range(n):
        v_t = v_list[t]
        dv_t = dv_list[t]
        sb = sb_list[t]

        # 1. Causal OWE-22 RVOL & Z-Score engine (reads prior rvol_len bars only)
        if len(vol_buf) == rvol_len:
            b_mean = sum(vol_buf) * inv_rvol_len
            var_sum = 0.0
            for v_hist in vol_buf:
                diff_v = v_hist - b_mean
                var_sum += diff_v * diff_v
            b_std = math.sqrt(var_sum * inv_rvol_len)
            vol_mean[t] = b_mean
            vol_std[t] = b_std

            if b_mean > STD_EPS:
                rvol[t] = v_t / b_mean
            if b_std > STD_EPS:
                z_score[t] = (v_t - b_mean) / b_std

            t_line = math.nan
            if is_std_mode:
                if b_std > STD_EPS:
                    t_line = b_mean + thresh_val * b_std
            else:
                if b_mean > STD_EPS:
                    t_line = b_mean * thresh_val

            thresh_vol[t] = t_line
            if (v_t > VOL_FLOOR) and (not math.isnan(t_line)) and (v_t >= t_line):
                is_spike[t] = True

        # 2. Causal Unit-Move Dollar Cost (relative dollar volume / relative net move)
        is_warm = (len(dv_buf) == dv_lookback) and math.isfinite(sb) and (sb > STD_EPS)
        is_live = False
        has_trade = False
        cost_v = math.nan

        if is_warm:
            warm[t] = True
            s_dv = sorted(dv_buf)
            dv_b = s_dv[half_idx] if is_odd_dv else 0.5 * (s_dv[half_idx - 1] + s_dv[half_idx])
            amp_s = (h_list[t] - l_list[t]) / sb
            body_ret = abs(c_px_list[t] - o_px_list[t]) / o_px_list[t]
            range_ret = (h_px_list[t] - l_px_list[t]) / o_px_list[t]
            rm_v = body_ret / sb
            ber_v = min(1.0, body_ret / range_ret) if (range_ret > 0.0) else 0.0

            dv_base[t] = dv_b
            amp_sigma[t] = amp_s
            rel_move[t] = rm_v
            ber[t] = ber_v

            is_live = dv_b > STD_EPS
            if is_live:
                live[t] = True
                rv_v = dv_t / dv_b
                rv_dv[t] = rv_v
                has_trade = rv_v > VOL_FLOOR
                if has_trade:
                    move_eff = max(rm_v, BODY_FLOOR)
                    cost_v = rv_v / move_eff
                    impact_cost[t] = cost_v

                    n_buf = len(cost_buf)
                    if n_buf >= min_pct:
                        n_lt = 0
                        n_eq = 0
                        for c_hist in cost_buf:
                            if c_hist < cost_v - CMP_EPS:
                                n_lt += 1
                            elif abs(c_hist - cost_v) <= CMP_EPS:
                                n_eq += 1
                        impact_pct[t] = 100.0 * (n_lt + 0.5 * n_eq) / n_buf

        # 3. Push current bar into causal rolling buffers AFTER evaluation
        vol_buf.append(v_t)
        while len(vol_buf) > rvol_len:
            vol_buf.pop(0)

        dv_buf.append(dv_t)
        while len(dv_buf) > dv_lookback:
            dv_buf.pop(0)

        if is_warm and is_live and has_trade:
            cost_buf.append(cost_v)
            while len(cost_buf) > pct_len:
                cost_buf.pop(0)

    return {
        "vol_mean": vol_mean,
        "vol_std": vol_std,
        "rvol": rvol,
        "z_score": z_score,
        "thresh_vol": thresh_vol,
        "sigma": sigma,
        "sigma_base": sigma_base,
        "dv": dv,
        "dv_base": dv_base,
        "rv_dv": rv_dv,
        "amp_sigma": amp_sigma,
        "rel_move": rel_move,
        "ber": ber,
        "impact_cost": impact_cost,
        "impact_pct": impact_pct,
        "warm": warm,
        "live": live,
        "is_up": is_up,
        "is_spike": is_spike,
    }
