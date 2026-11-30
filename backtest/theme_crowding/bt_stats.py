"""Statistical primitives for Theme Crowding V2.2 backtest (Task 2).

Implements:
- Causal forward returns & max drawdowns for tclose / t1open / t1close entries.
- Fixed-effects panel regression with Driscoll-Kraay (1998) moment-level Bartlett HAC SE.
- Synchronous circular-shift placebo test guarded by shortest valid series length.
- Hard-window deoverlapped & 5-day anchored cross-basket episode study.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from scipy.stats import t as t_dist
from scipy.stats import ttest_1samp

from backtest.event_study.stats import deoverlap_symbol_events

ENTRY_TARGETS: Dict[str, set[str]] = {
    "enter_lamp": {"WARM", "CROWDED"},
    "enter_crowded": {"CROWDED"},
    "enter_cold": {"COLD"},
    "enter_pullback_highvol": {"PULLBACK_HIGHVOL"},
}

VALID_ENTRIES = ("tclose", "t1open", "t1close")


def forward_metrics(
    ret: np.ndarray,
    on: np.ndarray,
    horizon: int,
    entry: str,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute causal forward cumulative return and path max drawdown."""
    if horizon < 1:
        raise ValueError(f"horizon must be >= 1, got {horizon}")
    if entry not in VALID_ENTRIES:
        raise ValueError(f"Invalid entry mode: {entry}")

    ret_arr = np.asarray(ret, dtype=float)
    on_arr = np.asarray(on, dtype=float)
    if ret_arr.shape != on_arr.shape:
        raise ValueError("ret and on must have identical shape")

    n = len(ret_arr)
    fwd_ret = np.full(n, np.nan, dtype=float)
    fwd_mdd = np.full(n, np.nan, dtype=float)

    for t in range(n):
        if entry == "tclose":
            if t + horizon >= n:
                break
            seg = ret_arr[t + 1 : t + horizon + 1]
            if not (np.all(np.isfinite(seg)) and np.all(seg > -1.0)):
                continue
            path = np.empty(horizon + 1, dtype=float)
            path[0] = 1.0
            path[1:] = np.cumprod(1.0 + seg)
        elif entry == "t1open":
            if t + horizon >= n:
                break
            on_next = float(on_arr[t + 1])
            if not (math.isfinite(on_next) and on_next > -0.99):
                continue
            seg = ret_arr[t + 1 : t + horizon + 1]
            if not (np.all(np.isfinite(seg)) and np.all(seg > -1.0)):
                continue
            p0 = 1.0 + on_next
            rel_close = np.cumprod(1.0 + seg)
            path = np.empty(horizon + 1, dtype=float)
            path[0] = 1.0
            path[1:] = rel_close / p0
        else:  # t1close
            if t + 1 + horizon >= n:
                break
            seg = ret_arr[t + 2 : t + 2 + horizon]
            if not (np.all(np.isfinite(seg)) and np.all(seg > -1.0)):
                continue
            path = np.empty(horizon + 1, dtype=float)
            path[0] = 1.0
            path[1:] = np.cumprod(1.0 + seg)

        fwd_ret[t] = float(path[-1] / path[0] - 1.0)
        run_max = np.maximum.accumulate(path)
        fwd_mdd[t] = float(np.min(path / run_max - 1.0))

    return fwd_ret, fwd_mdd


def count_forward_drops(
    valid_mask: np.ndarray,
    fwd_arr: np.ndarray,
    horizon: int,
    entry: str,
    hot_mask: Optional[np.ndarray] = None,
) -> Dict[str, int]:
    """Count signal-valid days dropped due to tail horizon vs internal missing data."""
    n = len(valid_mask)
    need_end = horizon + 1 if entry == "t1close" else horizon
    in_horizon = np.zeros(n, dtype=bool)
    if n - need_end > 0:
        in_horizon[: n - need_end] = True
    valid = np.asarray(valid_mask, dtype=bool)
    finite = np.isfinite(fwd_arr)
    out = {
        "n_valid_signal": int(np.sum(valid)),
        "n_scored": int(np.sum(valid & finite)),
        "n_dropped_tail": int(np.sum(valid & (~in_horizon))),
        "n_dropped_nan": int(np.sum(valid & in_horizon & (~finite))),
    }
    if hot_mask is not None:
        hot = np.asarray(hot_mask, dtype=bool)
        out["n_dropped_tail_hot"] = int(np.sum(valid & hot & (~in_horizon)))
    return out


def _prepare_panel_regressors(
    d_by_basket: Mapping[str, np.ndarray],
    y_by_basket: Mapping[str, np.ndarray],
) -> Tuple[
    List[Tuple[str, np.ndarray, np.ndarray, np.ndarray]],
    Dict[str, Optional[float]],
    Dict[str, Tuple[int, int]],
    int,
    int,
    Optional[float],
    Optional[float],
]:
    b_reg: List[Tuple[str, np.ndarray, np.ndarray, np.ndarray]] = []
    per_basket_diff: Dict[str, Optional[float]] = {}
    group_counts: Dict[str, Tuple[int, int]] = {}
    n_d1_tot = 0
    n_d0_tot = 0
    sum_d1 = 0.0
    sum_d0 = 0.0

    for code in d_by_basket:
        d_arr = np.asarray(d_by_basket[code], dtype=float)
        y_arr = np.asarray(y_by_basket[code], dtype=float)
        vb_mask = np.isfinite(d_arr) & np.isfinite(y_arr)
        idx_vb = np.flatnonzero(vb_mask)
        if len(idx_vb) == 0:
            per_basket_diff[code] = None
            group_counts[code] = (0, 0)
            continue

        d_v = d_arr[idx_vb]
        y_v = y_arr[idx_vb]
        m1 = d_v == 1.0
        m0 = d_v == 0.0
        n1 = int(np.sum(m1))
        n0 = int(np.sum(m0))
        group_counts[code] = (n1, n0)
        n_d1_tot += n1
        n_d0_tot += n0
        if n1 > 0:
            sum_d1 += float(np.sum(y_v[m1]))
        if n0 > 0:
            sum_d0 += float(np.sum(y_v[m0]))
        if n1 > 0 and n0 > 0:
            per_basket_diff[code] = float(np.mean(y_v[m1]) - np.mean(y_v[m0]))
        else:
            per_basket_diff[code] = None

        sum_d = float(np.sum(d_v))
        if len(d_v) >= 2 and 0.0 < sum_d < float(len(d_v)):
            d_tilde = d_v - float(np.mean(d_v))
            y_tilde = y_v - float(np.mean(y_v))
            b_reg.append((code, idx_vb, d_tilde, y_tilde))

    mean_d1 = float(sum_d1 / n_d1_tot) if n_d1_tot > 0 else None
    mean_d0 = float(sum_d0 / n_d0_tot) if n_d0_tot > 0 else None
    return b_reg, per_basket_diff, group_counts, n_d1_tot, n_d0_tot, mean_d1, mean_d0


def _fast_panel_beta(
    d_by_basket: Mapping[str, np.ndarray],
    y_by_basket: Mapping[str, np.ndarray],
) -> Optional[float]:
    q_xx = 0.0
    q_xy = 0.0
    for code, d_raw in d_by_basket.items():
        d_arr = np.asarray(d_raw, dtype=float)
        y_arr = np.asarray(y_by_basket[code], dtype=float)
        mask = np.isfinite(d_arr) & np.isfinite(y_arr)
        n_v = int(np.sum(mask))
        if n_v < 2:
            continue
        d_v = d_arr[mask]
        sum_d = float(np.sum(d_v))
        if not (0.0 < sum_d < float(n_v)):
            continue
        y_v = y_arr[mask]
        d_tilde = d_v - (sum_d / n_v)
        y_tilde = y_v - float(np.mean(y_v))
        q_xx += float(np.dot(d_tilde, d_tilde))
        q_xy += float(np.dot(d_tilde, y_tilde))
    if q_xx <= 1e-12:
        return None
    return float(q_xy / q_xx)


def panel_effect(
    d_by_basket: Mapping[str, np.ndarray],
    y_by_basket: Mapping[str, np.ndarray],
    horizon: int,
) -> dict:
    """Estimate fixed-effects treatment difference with Driscoll-Kraay Bartlett HAC SE."""
    if horizon < 1:
        raise ValueError(f"horizon must be >= 1, got {horizon}")

    (
        b_reg,
        per_basket_diff,
        group_counts,
        n_d1_tot,
        n_d0_tot,
        mean_d1,
        mean_d0,
    ) = _prepare_panel_regressors(d_by_basket, y_by_basket)

    n_comp = sum(1 for v in per_basket_diff.values() if v is not None)
    q_xx = sum(float(np.dot(dt, dt)) for _, _, dt, _ in b_reg)
    if not b_reg or q_xx <= 1e-12:
        return {
            "beta": None,
            "se": None,
            "t_stat": None,
            "p_val": None,
            "ci90_lo": None,
            "ci90_hi": None,
            "mde80": None,
            "df": 0,
            "n_obs": 0,
            "n_active_days": 0,
            "n_baskets_reg": len(b_reg),
            "n_comp": n_comp,
            "n_same_sign": 0,
            "n_d1": n_d1_tot,
            "n_d0": n_d0_tot,
            "mean_d1": mean_d1,
            "mean_d0": mean_d0,
            "sd_within": None,
            "delta_neg": None,
            "per_basket_diff": per_basket_diff,
            "group_counts": group_counts,
        }

    q_xy = sum(float(np.dot(dt, yt)) for _, _, dt, yt in b_reg)
    beta = float(q_xy / q_xx)

    n_obs = sum(len(idx_vb) for _, idx_vb, _, _ in b_reg)
    sum_y_tilde_sq = sum(float(np.dot(yt, yt)) for _, _, _, yt in b_reg)
    sd_within = math.sqrt(max(0.0, sum_y_tilde_sq) / max(1, n_obs - len(b_reg)))
    delta_neg = 0.25 * sd_within

    t_min = min(int(idx_vb[0]) for _, idx_vb, _, _ in b_reg)
    t_max = max(int(idx_vb[-1]) for _, idx_vb, _, _ in b_reg)
    span_t = t_max - t_min + 1
    h_vec = np.zeros(span_t, dtype=float)
    active_days = np.zeros(span_t, dtype=bool)
    for _, idx_vb, dt, yt in b_reg:
        resid = yt - beta * dt
        u_idx = idx_vb - t_min
        h_vec[u_idx] += dt * resid
        active_days[u_idx] = True

    n_active_days = int(np.sum(active_days))
    lag_l = min(max(0, horizon - 1), max(0, span_t - 1))
    omega = float(np.dot(h_vec, h_vec))
    for k in range(1, lag_l + 1):
        w_k = 1.0 - float(k) / float(lag_l + 1)
        omega += 2.0 * w_k * float(np.dot(h_vec[k:], h_vec[:-k]))

    se = math.sqrt(max(0.0, omega)) / q_xx
    df = max(1, (n_active_days // max(1, horizon)) - 1)

    if se <= 1e-15:
        if abs(beta) <= 1e-15:
            t_stat = 0.0
            p_val = 1.0
        else:
            t_stat = float(math.copysign(1e12, beta))
            p_val = 0.0
    else:
        t_stat = float(beta / se)
        p_val = float(2.0 * t_dist.sf(abs(t_stat), df=df))

    t95 = float(t_dist.ppf(0.95, df=df))
    ci90_lo = float(beta - t95 * se)
    ci90_hi = float(beta + t95 * se)
    mde80 = float((float(t_dist.ppf(0.975, df=df)) + float(t_dist.ppf(0.80, df=df))) * se)

    if abs(beta) <= 1e-15:
        n_same_sign = 0
    else:
        n_same_sign = sum(
            1
            for diff_val in per_basket_diff.values()
            if diff_val is not None and ((diff_val > 0.0 and beta > 0.0) or (diff_val < 0.0 and beta < 0.0))
        )

    return {
        "beta": beta,
        "se": se,
        "t_stat": t_stat,
        "p_val": p_val,
        "ci90_lo": ci90_lo,
        "ci90_hi": ci90_hi,
        "mde80": mde80,
        "df": df,
        "n_obs": n_obs,
        "n_active_days": n_active_days,
        "n_baskets_reg": len(b_reg),
        "n_comp": n_comp,
        "n_same_sign": n_same_sign,
        "n_d1": n_d1_tot,
        "n_d0": n_d0_tot,
        "mean_d1": mean_d1,
        "mean_d0": mean_d0,
        "sd_within": sd_within,
        "delta_neg": delta_neg,
        "per_basket_diff": per_basket_diff,
        "group_counts": group_counts,
    }


def shift_k_list(n_min: int, horizon: int, guard: Optional[int] = None) -> List[int]:
    """Deterministic circular-shift offsets guarded against zero-wrap on shortest valid series."""
    g = max(horizon + 1, 25) if guard is None else int(guard)
    if n_min - g < g:
        return []
    return list(range(g, n_min - g + 1))


def shift_labels(baskets: Mapping[str, Mapping[str, Any]], k: int) -> Dict[str, List[str]]:
    """Circularly right-shift each basket's valid-interval state labels by `k`."""
    shifted: Dict[str, List[str]] = {}
    for code, bf in baskets.items():
        states = np.asarray(bf["states"], dtype=object)
        valid_idx = np.flatnonzero(np.asarray(bf["valid"], dtype=bool))
        out = np.full(len(states), "", dtype=object)
        if len(valid_idx) > 0:
            out[valid_idx] = np.roll(states[valid_idx], k)
        shifted[code] = out.tolist()
    return shifted


def panel_placebo_test(
    obs_beta: Optional[float],
    baskets: Mapping[str, Mapping[str, Any]],
    group_fn: Callable[[Mapping[str, Sequence[str]]], Dict[str, np.ndarray]],
    y_by_basket: Mapping[str, np.ndarray],
    horizon: int,
    guard: Optional[int] = None,
) -> Tuple[Optional[float], Optional[float], int]:
    """Run synchronous circular-shift placebo test over valid intervals."""
    if obs_beta is None or not baskets:
        return None, None, 0

    valid_lengths = [int(np.sum(np.asarray(bf["valid"], dtype=bool))) for bf in baskets.values()]
    n_min = min(valid_lengths) if valid_lengths else 0
    ks = shift_k_list(n_min, horizon, guard=guard)
    if not ks:
        return None, None, 0

    # Pre-extract valid indices & state arrays once so inner loop avoids Python list conversions
    valid_idxs = {c: np.flatnonzero(np.asarray(bf["valid"], dtype=bool)) for c, bf in baskets.items()}
    state_arrs = {c: np.asarray(bf["states"], dtype=object) for c, bf in baskets.items()}
    lengths = {c: len(state_arrs[c]) for c in baskets}

    betas_perm: List[float] = []
    for k in ks:
        shifted_map: Dict[str, np.ndarray] = {}
        for c in baskets:
            out = np.full(lengths[c], "", dtype=object)
            vi = valid_idxs[c]
            if len(vi) > 0:
                out[vi] = np.roll(state_arrs[c][vi], k)
            shifted_map[c] = out
        d_k = group_fn(shifted_map)
        beta_k = _fast_panel_beta(d_k, y_by_basket)
        if beta_k is not None and math.isfinite(beta_k):
            betas_perm.append(beta_k)

    if not betas_perm:
        return None, None, 0

    arr = np.asarray(betas_perm, dtype=float)
    k_valid = int(len(arr))
    p_2s = float((1 + int(np.sum(np.abs(arr) >= abs(obs_beta) - 1e-15))) / (1 + k_valid))
    p_neg = float((1 + int(np.sum(arr <= obs_beta + 1e-15))) / (1 + k_valid))
    return p_2s, p_neg, k_valid


def panel_placebo_sync_test(
    baskets: Mapping[str, Mapping[str, Any]],
    group_kind: str,
    y_by_basket: Mapping[str, np.ndarray],
    horizon: int,
    guard: Optional[int] = None,
) -> dict:
    """Run synchronous common-calendar circular-shift placebo test preserving co-crowding."""
    if not baskets:
        return {
            "beta_common": None,
            "p_placebo_sync_2s": None,
            "p_placebo_sync_neg": None,
            "k_placebo_sync": 0,
            "n_common_days": 0,
        }

    codes = list(baskets.keys())
    n_days = len(baskets[codes[0]]["valid"])
    common_mask = np.ones(n_days, dtype=bool)
    for c in codes:
        common_mask &= np.asarray(baskets[c]["valid"], dtype=bool)
    common_idx = np.flatnonzero(common_mask)
    n_common = int(len(common_idx))

    if n_common == 0:
        return {
            "beta_common": None,
            "p_placebo_sync_2s": None,
            "p_placebo_sync_neg": None,
            "k_placebo_sync": 0,
            "n_common_days": 0,
        }

    # Build (n_common, n_baskets) indicator and response matrices
    n_b = len(codes)
    d_base = np.full((n_common, n_b), np.nan, dtype=float)
    y_mat = np.full((n_common, n_b), np.nan, dtype=float)
    for j, c in enumerate(codes):
        sts = baskets[c]["states"]
        y_arr = np.asarray(y_by_basket[c], dtype=float)
        y_mat[:, j] = y_arr[common_idx]
        for row_i, cal_i in enumerate(common_idx):
            s = sts[cal_i]
            if group_kind == "hot_vs_rest":
                if s:
                    d_base[row_i, j] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
            else:
                if s == "PULLBACK_HIGHVOL":
                    d_base[row_i, j] = 1.0
                elif s == "COLD":
                    d_base[row_i, j] = 0.0

    def _beta_mat(d_m: np.ndarray) -> Optional[float]:
        q_xx = 0.0
        q_xy = 0.0
        for col in range(n_b):
            dc = d_m[:, col]
            yc = y_mat[:, col]
            m = np.isfinite(dc) & np.isfinite(yc)
            nv = int(np.sum(m))
            if nv < 2:
                continue
            dv = dc[m]
            sd = float(np.sum(dv))
            if not (0.0 < sd < float(nv)):
                continue
            yv = yc[m]
            dt = dv - (sd / float(nv))
            yt = yv - float(np.mean(yv))
            q_xx += float(np.dot(dt, dt))
            q_xy += float(np.dot(dt, yt))
        if q_xx <= 1e-12:
            return None
        return float(q_xy / q_xx)

    beta_common = _beta_mat(d_base)
    ks = shift_k_list(n_common, horizon, guard=guard)
    if beta_common is None or not ks:
        return {
            "beta_common": beta_common,
            "p_placebo_sync_2s": None,
            "p_placebo_sync_neg": None,
            "k_placebo_sync": 0,
            "n_common_days": n_common,
        }

    betas_perm: List[float] = []
    for k in ks:
        bk = _beta_mat(np.roll(d_base, k, axis=0))
        if bk is not None and math.isfinite(bk):
            betas_perm.append(bk)

    if not betas_perm:
        return {
            "beta_common": beta_common,
            "p_placebo_sync_2s": None,
            "p_placebo_sync_neg": None,
            "k_placebo_sync": 0,
            "n_common_days": n_common,
        }

    arr = np.asarray(betas_perm, dtype=float)
    k_valid = int(len(arr))
    p_2s = float((1 + int(np.sum(np.abs(arr) >= abs(beta_common) - 1e-15))) / (1 + k_valid))
    p_neg = float((1 + int(np.sum(arr <= beta_common + 1e-15))) / (1 + k_valid))
    return {
        "beta_common": beta_common,
        "p_placebo_sync_2s": p_2s,
        "p_placebo_sync_neg": p_neg,
        "k_placebo_sync": k_valid,
        "n_common_days": n_common,
    }


def extract_entry_indices(states: Sequence[str], start_idx: int, kind: str) -> List[int]:
    """Identify entry indices for a target state set, assuming NEUTRAL before `start_idx`."""
    if kind not in ENTRY_TARGETS:
        raise ValueError(f"Unknown episode kind: {kind}")
    targets = ENTRY_TARGETS[kind]
    entries: List[int] = []
    prev_state = "NEUTRAL"
    for i in range(start_idx, len(states)):
        st = states[i]
        if not st:
            continue
        if st in targets and prev_state not in targets:
            entries.append(i)
        prev_state = st
    return entries


def episode_study(
    baskets: Mapping[str, Mapping[str, Any]],
    y_by_basket: Mapping[str, np.ndarray],
    calendar: Sequence[str],
    horizon: int,
    kind: str,
    null_mean: float = 0.0,
    entries_by_basket: Optional[Mapping[str, Sequence[int]]] = None,
) -> dict:
    """Run hard-window deoverlapped & 5-day anchored clustered episode study.

    `entries_by_basket` (optional) supplies precomputed event indices per basket (any `kind` label);
    when omitted, entries come from `extract_entry_indices(states, first_i, kind)` as before.
    """
    cal_map = {d: i for i, d in enumerate(calendar)}
    raw_by_basket: Dict[str, List[int]] = {}
    raw_dates_by_basket: Dict[str, List[str]] = {}
    date_idx_by_basket: Dict[str, Dict[str, int]] = {}

    for code, bf in baskets.items():
        if entries_by_basket is not None:
            idxs = sorted(int(x) for x in entries_by_basket.get(code, []))
        else:
            idxs = extract_entry_indices(bf["states"], int(bf["first_i"]), kind)
        raw_by_basket[code] = idxs
        raw_dates_by_basket[code] = [calendar[i] for i in idxs]
        date_idx_by_basket[code] = cal_map

    n_raw = sum(len(v) for v in raw_by_basket.values())
    dedup_dates = deoverlap_symbol_events(raw_dates_by_basket, date_idx_by_basket, horizon)
    n_dedup = sum(len(v) for v in dedup_dates.values())
    n_dropped_overlap = n_raw - n_dedup

    scored_events: List[Tuple[int, str, float]] = []
    for code, d_list in dedup_dates.items():
        y_arr = np.asarray(y_by_basket[code], dtype=float)
        for d_str in d_list:
            idx = cal_map[d_str]
            val = float(y_arr[idx])
            if math.isfinite(val):
                scored_events.append((idx, code, val))

    scored_events.sort(key=lambda item: (item[0], item[1]))
    n_scored = len(scored_events)

    clusters: List[List[Tuple[int, str, float]]] = []
    cluster_start: Optional[int] = None
    for ev in scored_events:
        idx = ev[0]
        if cluster_start is None or idx - cluster_start > 5:
            clusters.append([ev])
            cluster_start = idx
        else:
            clusters[-1].append(ev)

    cluster_means = [float(np.mean([e[2] for e in cl])) for cl in clusters]
    event_values = [e[2] for e in scored_events]
    n_clusters = len(cluster_means)
    mu0 = float(null_mean)

    if n_clusters >= 8:
        arr_c = np.asarray(cluster_means, dtype=float)
        diff_c = arr_c - mu0
        mean_diff = float(np.mean(diff_c))
        if float(np.std(diff_c, ddof=1)) <= 1e-15:
            if abs(mean_diff) <= 1e-15:
                t_stat, p_val = 0.0, 1.0
            else:
                t_stat, p_val = float(math.copysign(1e12, mean_diff)), 0.0
        else:
            res_t = ttest_1samp(diff_c, 0.0)
            t_stat = float(res_t.statistic)
            p_val = float(res_t.pvalue)
        note = "ok"
    else:
        t_stat = None
        p_val = None
        note = "insufficient_clusters"

    mean_cluster = float(np.mean(cluster_means)) if cluster_means else None
    diff_mean_cluster = (mean_cluster - mu0) if mean_cluster is not None else None
    return {
        "kind": kind,
        "horizon": int(horizon),
        "null_mean": mu0,
        "n_raw": int(n_raw),
        "n_dedup": int(n_dedup),
        "n_dropped_overlap": int(n_dropped_overlap),
        "n_scored": int(n_scored),
        "n_clusters": int(n_clusters),
        "cluster_means": cluster_means,
        "event_values": event_values,
        "mean_event": float(np.mean(event_values)) if event_values else None,
        "median_event": float(np.median(event_values)) if event_values else None,
        "mean_cluster": mean_cluster,
        "diff_mean_cluster": diff_mean_cluster,
        "median_cluster": float(np.median(cluster_means)) if cluster_means else None,
        "t_stat": t_stat,
        "p_val": p_val,
        "note": note,
        "events": [
            {"date": calendar[idx], "basket": code, "idx": int(idx), "value": float(val)}
            for idx, code, val in scored_events
        ],
    }
