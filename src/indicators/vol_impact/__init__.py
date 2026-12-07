"""Unit-Move Dollar Impact Cost sub-pane indicator (Python twin of ``vol_impact_v1.pine``).

Pure math: no I/O, no pandas, no timestamps.  Decoupled from RVOL and designed
as a dedicated 0..100 sub-pane ruler centered at 50:

    rv_dv       = dv / median(prior dv_lookback dv)
    rel_move    = (|close - open| / open) / sigma_base
    impact_cost = rv_dv / max(rel_move, BODY_FLOOR)

``impact_pct`` ranks ``impact_cost`` causally over the prior two-year window
(default 504 equity trading days / 730 crypto calendar days):
- High percentile (>= ``high_band``, default 85): huge dollar volume burned per
  unit net price move -> strong **disagreement** (absorption / tug-of-war).
- Low percentile (<= ``low_band``, default 15): little dollar volume needed per
  unit net price move -> strong **consensus** (thin resistance / clean move).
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
    dv_lookback: int = 120,
    pct_lookback: int | None = None,
    half_life: float = 25.0,
    high_band: float = 85.0,
    low_band: float = 15.0,
    active_rv_min: float = 1.0,
) -> dict[str, np.ndarray]:
    """Return the 16 per-bar standalone Impact-Cost series (10 float64, 6 bool)."""
    o_px, h_px, l_px, c_px, v_px = _ohlcv(opens, highs, lows, closes, volumes)
    if not isinstance(market, str) or market not in _MARKETS:
        raise ValueError("market must be 'equity' or 'crypto'")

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

    high_band = _real("high_band", high_band)
    low_band = _real("low_band", low_band)
    if not (50.0 < high_band <= 100.0):
        raise ValueError("high_band must satisfy 50.0 < high_band <= 100.0")
    if not (0.0 <= low_band < 50.0):
        raise ValueError("low_band must satisfy 0.0 <= low_band < 50.0")
    active_rv_min = _real("active_rv_min", active_rv_min)
    if not active_rv_min >= 0.0:
        raise ValueError("active_rv_min must be >= 0.0")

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
    rv_dv = np.full(n, np.nan, dtype=np.float64)
    amp_sigma = np.full(n, np.nan, dtype=np.float64)
    rel_move = np.full(n, np.nan, dtype=np.float64)
    ber = np.full(n, np.nan, dtype=np.float64)
    impact_cost = np.full(n, np.nan, dtype=np.float64)
    impact_pct = np.full(n, np.nan, dtype=np.float64)

    warm = np.zeros(n, dtype=np.bool_)
    live = np.zeros(n, dtype=np.bool_)
    is_active = np.zeros(n, dtype=np.bool_)
    high_disagreement = np.zeros(n, dtype=np.bool_)
    high_consensus = np.zeros(n, dtype=np.bool_)

    o_px_list = o_px.tolist()
    h_px_list = h_px.tolist()
    l_px_list = l_px.tolist()
    c_px_list = c_px.tolist()
    h_list = h.tolist()
    l_list = l.tolist()
    dv_list = dv.tolist()
    sb_list = sigma_base.tolist()

    dv_buf: list[float] = []
    cost_buf: list[float] = []

    half_idx = dv_lookback // 2
    is_odd_dv = (dv_lookback % 2) == 1
    min_pct = min(MIN_PCT_BARS, pct_len)

    for t in range(n):
        dv_t = dv_list[t]
        sb = sb_list[t]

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
                is_active[t] = rv_v >= active_rv_min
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
                        pct_v = 100.0 * (n_lt + 0.5 * n_eq) / n_buf
                        impact_pct[t] = pct_v
                        high_disagreement[t] = pct_v >= high_band
                        high_consensus[t] = pct_v <= low_band

        dv_buf.append(dv_t)
        while len(dv_buf) > dv_lookback:
            dv_buf.pop(0)

        if is_warm and is_live and has_trade:
            cost_buf.append(cost_v)
            while len(cost_buf) > pct_len:
                cost_buf.pop(0)

    return {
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
        "is_active": is_active,
        "high_disagreement": high_disagreement,
        "high_consensus": high_consensus,
    }
