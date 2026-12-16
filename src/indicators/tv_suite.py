"""Python twins of Boss's three locked TradingView Pine v6 indicators.

Exact mathematical ports (no I/O, strictly causal, Python 3.10+ compatible):
1. ``compute_supertrend_cow`` — Supertrend + 奶牛趋势通道融合版 (v16.0)
2. ``compute_vol_rvol``       — Vol + RVOL 放量融合版 (v8.0, SKILL locked inputs)
3. ``compute_extremity_v6_1`` — 双轴极端度 Z + S (2年精确滚动版 v6.1)

Every bar ``i`` reads only bars ``<= i``; rolling windows and baselines exclude
bar ``i`` when Pine does (zero look-ahead).
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np

from src.indicators.extremity import RAIL_BARS, STD_EPS, _ewma, _ohlc, _seq_sum, hysteresis_signals

_GK_K = 2.0 * math.log(2.0) - 1.0
_CLAMP = 6.0

EXTREMITY_STATE_LABELS: Mapping[int, str] = {
    -3: "恐慌急杀 · 慎接飞刀",
    -2: "减速超跌 · 观察企稳",
    -1: "超跌警戒 · 弱势下探",
    0: "常态区间",
    1: "急杀回踩 · 假极端",
    2: "慢牛钝化 · 禁逆势",
    3: "喷发过热 · 止盈警戒",
}


def _pine_tr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray) -> np.ndarray:
    """Pine ``ta.tr(true)``: bar 0 uses ``high - low``."""
    n = highs.size
    tr = np.empty(n, dtype=np.float64)
    tr[0] = highs[0] - lows[0]
    if n > 1:
        prev_c = closes[:-1]
        tr[1:] = np.maximum(
            highs[1:] - lows[1:],
            np.maximum(np.abs(highs[1:] - prev_c), np.abs(lows[1:] - prev_c)),
        )
    return tr


def _pine_rma(values: np.ndarray, length: int) -> np.ndarray:
    """Pine ``ta.rma(src, length)``: SMA-seeded Wilder moving average."""
    n = values.size
    out = np.full(n, np.nan, dtype=np.float64)
    if length < 1 or n < length:
        return out
    alpha = 1.0 / float(length)
    # Seed at the first contiguous finite window of size `length`.
    vals = values.tolist()
    run_sum = 0.0
    run_cnt = 0
    seed_idx = -1
    for i, v in enumerate(vals):
        if math.isfinite(v):
            run_sum += v
            run_cnt += 1
            if run_cnt == length:
                seed_idx = i
                out[i] = run_sum / float(length)
                break
        else:
            run_sum = 0.0
            run_cnt = 0
    if seed_idx < 0:
        return out
    acc = float(out[seed_idx])
    for i in range(seed_idx + 1, n):
        v = vals[i]
        if math.isfinite(v):
            acc = alpha * v + (1.0 - alpha) * acc
        out[i] = acc
    return out


def _pine_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, length: int) -> np.ndarray:
    """Pine ``ta.atr(length)`` = ``ta.rma(ta.tr(true), length)``."""
    return _pine_rma(_pine_tr(highs, lows, closes), length)


def _pine_ema(values: np.ndarray, length: int) -> np.ndarray:
    """Pine ``ta.ema(src, length)``: SMA-seeded exponential moving average."""
    n = values.size
    out = np.full(n, np.nan, dtype=np.float64)
    if length < 1 or n < length:
        return out
    alpha = 2.0 / float(length + 1)
    vals = values.tolist()
    run_sum = 0.0
    run_cnt = 0
    seed_idx = -1
    for i, v in enumerate(vals):
        if math.isfinite(v):
            run_sum += v
            run_cnt += 1
            if run_cnt == length:
                seed_idx = i
                out[i] = run_sum / float(length)
                break
        else:
            run_sum = 0.0
            run_cnt = 0
    if seed_idx < 0:
        return out
    acc = float(out[seed_idx])
    for i in range(seed_idx + 1, n):
        v = vals[i]
        if math.isfinite(v):
            acc = alpha * v + (1.0 - alpha) * acc
        out[i] = acc
    return out


def _pine_sma(values: np.ndarray, length: int) -> np.ndarray:
    """Pine ``ta.sma(src, length)``."""
    n = values.size
    out = np.full(n, np.nan, dtype=np.float64)
    if length < 1 or n < length:
        return out
    csum = np.cumsum(values, dtype=np.float64)
    out[length - 1] = csum[length - 1] / float(length)
    if n > length:
        out[length:] = (csum[length:] - csum[:-length]) / float(length)
    return out


def _pine_stdev_pop(values: np.ndarray, length: int) -> np.ndarray:
    """Pine ``ta.stdev(src, length)``: biased population std (``ddof=0``)."""
    n = values.size
    out = np.full(n, np.nan, dtype=np.float64)
    if length < 1 or n < length:
        return out
    for i in range(length - 1, n):
        win = values[i - length + 1 : i + 1]
        mean = float(np.mean(win))
        diff = win - mean
        out[i] = math.sqrt(max(0.0, float(np.mean(diff * diff))))
    return out


def compute_supertrend_cow(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    *,
    timestamps_sec: Sequence[float] | None = None,
    st_atr_len: int = 14,
    st_factor: float = 2.0,
    ema_len: int = 30,
    cow_atr_len: int = 14,
    band_mult: float = 1.0,
    d_ema_len: int = 84,
    d_atr_len: int = 14,
    rank_years: int = 2,
    high_pct: float = 90.0,
    low_pct: float = 10.0,
    fallback_bars_per_year: int = 252,
) -> dict[str, np.ndarray]:
    """Compute Supertrend + 奶牛趋势通道融合版 (v16.0) bar-by-bar."""
    _, h_px, l_px, c_px = _ohlc(opens, highs, lows, closes)
    n = c_px.size

    if timestamps_sec is not None:
        ts_arr = np.asarray(timestamps_sec, dtype=np.float64)
        if ts_arr.ndim != 1 or ts_arr.size != n or not np.all(np.isfinite(ts_arr)):
            raise ValueError("timestamps_sec must be finite 1D sequence matching OHLC length")
    else:
        ts_arr = None

    # 1. Supertrend (exact Pine ta.supertrend(stFactor, stAtrLen) + dual tracks)
    hl2 = (h_px + l_px) * 0.5
    st_atr = _pine_atr(h_px, l_px, c_px, st_atr_len)
    st_upper = np.full(n, np.nan, dtype=np.float64)
    st_lower = np.full(n, np.nan, dtype=np.float64)
    st_raw = np.full(n, np.nan, dtype=np.float64)
    st_val = np.full(n, np.nan, dtype=np.float64)
    st_dir = np.ones(n, dtype=np.int8)  # 1 = bear, -1 = bull

    for i in range(n):
        atr_i = float(st_atr[i])
        if math.isnan(atr_i):
            st_dir[i] = 1
            continue
        raw_up = float(hl2[i]) + st_factor * atr_i
        raw_lo = float(hl2[i]) - st_factor * atr_i
        prev_up = float(st_upper[i - 1]) if i > 0 else math.nan
        prev_lo = float(st_lower[i - 1]) if i > 0 else math.nan
        prev_c = float(c_px[i - 1]) if i > 0 else math.nan

        lb = raw_lo if (math.isnan(prev_lo) or raw_lo > prev_lo or prev_c < prev_lo) else prev_lo
        ub = raw_up if (math.isnan(prev_up) or raw_up < prev_up or prev_c > prev_up) else prev_up
        st_lower[i] = lb
        st_upper[i] = ub

        if i == 0 or math.isnan(float(st_atr[i - 1])):
            direction = 1
        elif float(st_raw[i - 1]) == prev_up:
            direction = -1 if float(c_px[i]) > ub else 1
        else:
            direction = 1 if float(c_px[i]) < lb else -1
        st_dir[i] = direction
        st_raw[i] = lb if direction == -1 else ub
        if i > 0:
            st_val[i] = st_raw[i]

    st_lower_val = st_lower.copy()
    st_upper_val = st_upper.copy()
    if n > 0:
        st_lower_val[0] = np.nan
        st_upper_val[0] = np.nan

    st_bull = st_dir < 0
    st_bear = st_dir > 0
    st_flip_long = np.zeros(n, dtype=bool)
    st_flip_short = np.zeros(n, dtype=bool)
    if n > 1:
        st_flip_long[1:] = (st_dir[1:] < 0) & (st_dir[:-1] > 0)
        st_flip_short[1:] = (st_dir[1:] > 0) & (st_dir[:-1] < 0)

    # 2. Cow Trend Channel (EMA30 ± 1 ATR14)
    ema_mid = _pine_ema(c_px, ema_len)
    cow_atr = _pine_atr(h_px, l_px, c_px, cow_atr_len)
    cow_upper = ema_mid + band_mult * cow_atr
    cow_lower = ema_mid - band_mult * cow_atr

    mid_dir = np.zeros(n, dtype=np.int8)
    cur_dir = 0
    for i in range(n):
        up_i = float(cow_upper[i])
        lo_i = float(cow_lower[i])
        ci = float(c_px[i])
        if not math.isnan(up_i) and ci > up_i:
            cur_dir = 1
        elif not math.isnan(lo_i) and ci < lo_i:
            cur_dir = -1
        mid_dir[i] = cur_dir

    cow_bull = mid_dir == 1
    cow_bear = mid_dir == -1
    prev_mid = np.zeros(n, dtype=np.int8)
    if n > 1:
        prev_mid[1:] = mid_dir[:-1]
    cow_flip_long = (mid_dir == 1) & (prev_mid != 1)
    cow_flip_short = (mid_dir == -1) & (prev_mid != -1)

    both_bull = st_bull & cow_bull
    both_bear = st_bear & cow_bear
    sync_flip_long = both_bull & (st_flip_long | cow_flip_long)
    sync_flip_short = both_bear & (st_flip_short | cow_flip_short)

    # 3. Original Deviation D (EMA84 / ATR14) and causal 2Y percentile on latest bar
    d_ema = _pine_ema(c_px, d_ema_len)
    d_atr = _pine_atr(h_px, l_px, c_px, d_atr_len)
    d_val = np.full(n, np.nan, dtype=np.float64)
    valid_d = np.isfinite(d_ema) & np.isfinite(d_atr) & (d_atr > 0.0)
    d_val[valid_d] = (c_px[valid_d] - d_ema[valid_d]) / d_atr[valid_d]

    d_pct = np.full(n, np.nan, dtype=np.float64)
    d_high_th = np.full(n, np.nan, dtype=np.float64)
    d_low_th = np.full(n, np.nan, dtype=np.float64)
    d_has_full_win = np.zeros(n, dtype=bool)

    lookback_sec = float(rank_years) * 365.0 * 86400.0
    fallback_win = max(1, int(rank_years * fallback_bars_per_year))
    valid_indices = np.flatnonzero(np.isfinite(d_val))
    if valid_indices.size > 1:
        # Compute on last 2 bars (covers latest closed bar and forming bar if any)
        eval_indices = [int(idx) for idx in range(max(0, n - 2), n) if math.isfinite(float(d_val[idx]))]
        for idx in eval_indices:
            if ts_arr is not None:
                cutoff = float(ts_arr[idx]) - lookback_sec
                prev_mask = (np.arange(n) < idx) & np.isfinite(d_val) & (ts_arr >= cutoff)
                older_exists = bool(np.any((np.arange(n) < idx) & np.isfinite(d_val) & (ts_arr < cutoff)))
                win_d = d_val[prev_mask]
                if win_d.size > 0:
                    first_ts = float(ts_arr[np.flatnonzero(prev_mask)[0]])
                    d_has_full_win[idx] = older_exists or (first_ts <= cutoff + 7.0 * 86400.0)
            else:
                prev_idx = valid_indices[valid_indices < idx]
                older_exists = prev_idx.size > fallback_win
                win_d = d_val[prev_idx[-fallback_win:]]
                d_has_full_win[idx] = older_exists or (win_d.size >= fallback_win)
            if win_d.size > 0:
                cur_d = float(d_val[idx])
                d_pct[idx] = float(np.count_nonzero(win_d <= cur_d)) / float(win_d.size) * 100.0
                d_high_th[idx] = float(np.percentile(win_d, high_pct, method="linear"))
                d_low_th[idx] = float(np.percentile(win_d, low_pct, method="linear"))

    return {
        "st_val": st_val,
        "st_dir": st_dir,
        "st_lower": st_lower_val,
        "st_upper": st_upper_val,
        "st_bull": st_bull,
        "st_bear": st_bear,
        "st_flip_long": st_flip_long,
        "st_flip_short": st_flip_short,
        "ema_mid": ema_mid,
        "cow_atr": cow_atr,
        "cow_upper": cow_upper,
        "cow_lower": cow_lower,
        "mid_dir": mid_dir,
        "cow_bull": cow_bull,
        "cow_bear": cow_bear,
        "cow_flip_long": cow_flip_long,
        "cow_flip_short": cow_flip_short,
        "both_bull": both_bull,
        "both_bear": both_bear,
        "sync_flip_long": sync_flip_long,
        "sync_flip_short": sync_flip_short,
        "d_ema": d_ema,
        "d_atr": d_atr,
        "d_val": d_val,
        "d_pct": d_pct,
        "d_high_th": d_high_th,
        "d_low_th": d_low_th,
        "d_has_full_win": d_has_full_win,
    }


def compute_vol_rvol(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    *,
    vol_ma_len: int = 20,
    rvol_len: int = 120,
    thresh_val: float = 2.0,
    mode: str = "std",
) -> dict[str, np.ndarray]:
    """Compute Vol + RVOL 放量融合版 (v8.0, default locked to SKILL 120d / 2.0σ)."""
    o_px, _, _, c_px = _ohlc(opens, highs, lows, closes)
    vol = np.asarray(volumes, dtype=np.float64)
    n = c_px.size
    if vol.ndim != 1 or vol.size != n or not np.all(np.isfinite(vol)) or np.any(vol < 0.0):
        raise ValueError("volumes must be a finite non-negative 1D sequence matching OHLC length")
    if mode not in ("std", "rvol"):
        raise ValueError("mode must be 'std' or 'rvol'")

    vol_ma = _pine_sma(vol, vol_ma_len)
    vol_mean = _pine_sma(vol, rvol_len)
    vol_std = _pine_stdev_pop(vol, rvol_len)

    base_mean = np.full(n, np.nan, dtype=np.float64)
    base_std = np.full(n, np.nan, dtype=np.float64)
    if n > 1:
        base_mean[1:] = vol_mean[:-1]
        base_std[1:] = vol_std[:-1]

    rvol = np.full(n, np.nan, dtype=np.float64)
    z_score = np.full(n, np.nan, dtype=np.float64)
    thresh_line = np.full(n, np.nan, dtype=np.float64)

    ok_mean = np.isfinite(base_mean) & (base_mean > 0.0)
    ok_std = np.isfinite(base_std) & (base_std > 0.0)
    rvol[ok_mean] = vol[ok_mean] / base_mean[ok_mean]
    z_score[ok_std] = (vol[ok_std] - base_mean[ok_std]) / base_std[ok_std]

    if mode == "std":
        thresh_line[ok_std] = base_mean[ok_std] + thresh_val * base_std[ok_std]
    else:
        thresh_line[ok_mean] = base_mean[ok_mean] * thresh_val

    is_spike = (vol > 0.0) & np.isfinite(thresh_line) & (vol >= thresh_line)
    is_up = c_px >= o_px

    return {
        "volume": vol,
        "vol_ma": vol_ma,
        "base_mean": base_mean,
        "base_std": base_std,
        "rvol": rvol,
        "z_score": z_score,
        "thresh_line": thresh_line,
        "is_spike": is_spike,
        "is_up": is_up,
        "spike_up": is_spike & is_up,
        "spike_down": is_spike & (~is_up),
    }


def compute_extremity_v6_1(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    *,
    market: str,
    rail_bars: int | None = None,
    ema_len: int = 84,
    speed_len: int = 5,
    half_life: float = 25.0,
    prior_weight: float = 200.0,
    k_warn: float = 2.0,
    k_ext: float = 2.5,
    k_speed_ext: float = 2.0,
    k_dip: float = 1.5,
    hyst_buf: float = 0.25,
) -> dict[str, np.ndarray]:
    """Compute 双轴极端度 Z + S (2年精确滚动版 v6.1) bar-by-bar."""
    o_px, h_px, l_px, c_px = _ohlc(opens, highs, lows, closes)
    if market not in RAIL_BARS:
        raise ValueError("market must be 'equity' or 'crypto'")
    rail = RAIL_BARS[market] if rail_bars is None else int(rail_bars)
    if rail < 1:
        raise ValueError("rail_bars must be >= 1")

    alpha = 1.0 - math.pow(0.5, 1.0 / half_life)
    n = c_px.size
    x, o, h, l = np.log(c_px), np.log(o_px), np.log(h_px), np.log(l_px)

    if market == "crypto":
        d_hl = h - l
        d_xo = x - o
        var_vol = _ewma(np.maximum(0.0, 0.5 * (d_hl * d_hl) - _GK_K * (d_xo * d_xo)), alpha)
    else:
        r_o = np.full(n, np.nan, dtype=np.float64)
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
    sigma_lag = np.full(n, np.nan, dtype=np.float64)
    if n > speed_len:
        sigma_lag[speed_len:] = sigma[: n - speed_len]

    # Pine v6.1 uses ta.ema(x, emaLen) — SMA-seeded!
    ema_x = _pine_ema(x, ema_len)
    c_n = (ema_len - 1.0) / (2.0 * math.sqrt(ema_len))
    root_k = math.sqrt(speed_len)
    fake_dip_k = max(1.2, k_warn - 0.3)

    f = {
        key: np.full(n, np.nan, dtype=np.float64)
        for key in (
            "z", "s", "mean_z", "std_up", "std_dn", "std_s", "u_dn", "u_up",
            "z_up_warn", "z_up_ext", "z_dn_warn", "z_dn_ext", "s_ext", "s_dip",
            "z_sigma_signed", "s_ext_pct", "z_rank", "s_rank",
        )
    }
    b = {
        key: np.zeros(n, dtype=bool)
        for key in (
            "warm", "live", "panic_bottom", "deep_oversold", "warn_oversold",
            "climax_top", "slow_grind", "fake_dip",
        )
    }
    state_code = np.zeros(n, dtype=np.int8)

    z_hist = np.empty(n, dtype=np.float64)
    s_hist = np.empty(n, dtype=np.float64)
    cnt = 0

    for i in range(ema_len + speed_len, n):
        sl = float(sigma_lag[i])
        ex = float(ema_x[i])
        if math.isnan(ex) or math.isnan(sl) or not sl > 0.0:
            continue
        xi = float(x[i])
        zi = (xi - ex) / (c_n * sl)
        si = (xi - float(x[i - speed_len])) / (sl * root_k)
        if not (math.isfinite(zi) and math.isfinite(si)):
            continue

        start = max(0, cnt - rail)
        zw = z_hist[start:cnt]
        sw = s_hist[start:cnt]
        w_len = float(cnt - start)
        eff_pri = max(0.0, prior_weight - w_len)
        mean = _seq_sum(zw) / max(1.0, w_len + eff_pri)
        dz = zw - mean
        up = dz >= 0.0
        sq = dz * dz
        n_up = float(np.count_nonzero(up))
        n_dn = w_len - n_up
        std_up = math.sqrt(max(0.0, _seq_sum(sq[up]) + eff_pri * 0.5) / max(1.0, n_up + eff_pri * 0.5))
        std_dn = math.sqrt(max(0.0, _seq_sum(sq[~up]) + eff_pri * 0.5) / max(1.0, n_dn + eff_pri * 0.5))
        std_s = math.sqrt(max(0.0, _seq_sum(sw * sw) + eff_pri) / max(1.0, w_len + eff_pri))

        z_up_warn = mean + k_warn * std_up
        z_up_ext = mean + k_ext * std_up
        z_dn_warn = mean - k_warn * std_dn
        z_dn_ext = mean - k_ext * std_dn
        s_ext = k_speed_ext * std_s
        s_dip = k_dip * std_s

        b["warm"][i] = True
        for key, val in (
            ("z", zi), ("s", si), ("mean_z", mean), ("std_up", std_up), ("std_dn", std_dn),
            ("std_s", std_s), ("z_up_warn", z_up_warn), ("z_up_ext", z_up_ext),
            ("z_dn_warn", z_dn_warn), ("z_dn_ext", z_dn_ext), ("s_ext", s_ext), ("s_dip", s_dip),
        ):
            f[key][i] = val

        if cnt - start > 0:
            f["z_rank"][i] = float(np.count_nonzero(zw <= zi)) / w_len * 100.0
            f["s_rank"][i] = float(np.count_nonzero(sw <= si)) / w_len * 100.0

        if std_up > STD_EPS and std_dn > STD_EPS and std_s > STD_EPS:
            u_dn = (mean - zi) / std_dn
            u_up = (zi - mean) / std_up
            panic = zi <= z_dn_ext and si <= -s_ext
            deep = zi <= z_dn_ext and si > -s_ext
            warn_dn = z_dn_ext < zi <= z_dn_warn
            climax = zi >= z_up_ext or (zi >= z_up_warn and si >= s_ext)
            slow = zi >= z_up_warn and not climax
            fake = (
                zi > (mean - fake_dip_k * std_dn)
                and si <= -s_dip
                and not climax
                and not slow
                and not warn_dn
            )

            b["live"][i] = True
            f["u_dn"][i] = u_dn
            f["u_up"][i] = u_up
            f["z_sigma_signed"][i] = u_up if zi >= mean else -u_dn
            f["s_ext_pct"][i] = (si / s_ext) * 100.0

            b["panic_bottom"][i] = panic
            b["deep_oversold"][i] = deep
            b["warn_oversold"][i] = warn_dn
            b["climax_top"][i] = climax
            b["slow_grind"][i] = slow
            b["fake_dip"][i] = fake

            if panic:
                state_code[i] = -3
            elif deep:
                state_code[i] = -2
            elif warn_dn:
                state_code[i] = -1
            elif climax:
                state_code[i] = 3
            elif slow:
                state_code[i] = 2
            elif fake:
                state_code[i] = 1
            else:
                state_code[i] = 0

        # Push clamped Z/S only after bar i is judged (zero look-ahead)
        z_hist[cnt] = max(-_CLAMP, min(_CLAMP, zi))
        s_hist[cnt] = max(-_CLAMP, min(_CLAMP, si))
        cnt += 1

    enter_dn_warn, exit_dn_warn = hysteresis_signals(f["u_dn"], k_warn, hyst_buf)
    enter_dn_ext, exit_dn_ext = hysteresis_signals(f["u_dn"], k_ext, hyst_buf)
    exit_up_ext = hysteresis_signals(f["u_up"], k_ext, hyst_buf)[1]
    exit_up_warn = hysteresis_signals(f["u_up"], k_warn, hyst_buf)[1]

    return {
        "sigma": sigma,
        "state_code": state_code,
        **f,
        **b,
        "enter_dn_warn": enter_dn_warn,
        "exit_dn_warn": exit_dn_warn,
        "enter_dn_ext": enter_dn_ext,
        "exit_dn_ext": exit_dn_ext,
        "exit_up_ext": exit_up_ext,
        "exit_up_warn": exit_up_warn,
    }


def summarize_latest_bar(
    trend: Mapping[str, np.ndarray],
    ext: Mapping[str, np.ndarray],
    vol: Mapping[str, np.ndarray] | None = None,
    *,
    idx: int = -1,
) -> dict:
    """Summarize latest closed bar events and state for daily morning screening."""
    n = trend["st_dir"].size
    i = n + idx if idx < 0 else idx
    if i < 0 or i >= n:
        raise IndexError(f"bar index {idx} out of range for length {n}")

    trend_events: list[str] = []
    if bool(trend["sync_flip_long"][i]):
        trend_events.append("双多共振触发")
    if bool(trend["sync_flip_short"][i]):
        trend_events.append("双空共振触发")
    if bool(trend["cow_flip_long"][i]):
        trend_events.append("奶牛翻多")
    if bool(trend["cow_flip_short"][i]):
        trend_events.append("奶牛翻空")
    if bool(trend["st_flip_long"][i]):
        trend_events.append("ST翻多")
    if bool(trend["st_flip_short"][i]):
        trend_events.append("ST翻空")

    code = int(ext["state_code"][i])
    prev_code = int(ext["state_code"][i - 1]) if i > 0 else 0
    st_bull = bool(trend["st_bull"][i])
    cow_bull = bool(trend["cow_bull"][i])
    cow_bear = bool(trend["cow_bear"][i])
    sync_state = "双多共振" if (st_bull and cow_bull) else ("双空共振" if (not st_bull and cow_bear) else "信号分歧")

    def _f(arr: np.ndarray) -> float | None:
        v = float(arr[i])
        return v if math.isfinite(v) else None

    out = {
        "sync_state": sync_state,
        "st_dir": "做多" if st_bull else "做空",
        "st_val": _f(trend["st_val"]),
        "cow_dir": "做多" if cow_bull else ("做空" if cow_bear else "待确认"),
        "cow_upper": _f(trend["cow_upper"]),
        "cow_lower": _f(trend["cow_lower"]),
        "ema_mid": _f(trend["ema_mid"]),
        "d_val": _f(trend["d_val"]),
        "d_pct": _f(trend["d_pct"]),
        "trend_events": trend_events,
        "has_trend_event": bool(trend_events),
        "ext_state_code": code,
        "ext_state_label": EXTREMITY_STATE_LABELS.get(code, "未知"),
        "ext_is_active": code != 0,
        "ext_is_new_state": code != 0 and code != prev_code,
        "z_val": _f(ext["z"]),
        "z_sigma_signed": _f(ext["z_sigma_signed"]),
        "z_rank": _f(ext["z_rank"]),
        "s_val": _f(ext["s"]),
        "s_ext_pct": _f(ext["s_ext_pct"]),
        "s_rank": _f(ext["s_rank"]),
        "band_p20": _f(ext["z_up_warn"]),
        "band_p25": _f(ext["z_up_ext"]),
        "band_m20": _f(ext["z_dn_warn"]),
        "band_m25": _f(ext["z_dn_ext"]),
    }
    if vol is not None:
        out.update({
            "vol_rvol": _f(vol["rvol"]),
            "vol_z_score": _f(vol["z_score"]),
            "vol_is_spike": bool(vol["is_spike"][i]),
            "vol_spike_dir": ("放量涨" if bool(vol["spike_up"][i]) else ("放量跌" if bool(vol["spike_down"][i]) else None)),
        })
    return out
