"""OWE-35 Single-Bucket Turning-Point Study, Segmented Strategy Matrix, IS->OOS & Rule Card.

Implements Invariants I4 and I5 from `docs/plans/2026-11-30-owe35-single-bucket-final.md`.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from scipy.stats import t as t_dist

from backtest.theme_crowding.bt_stats import forward_metrics, shift_k_list
from backtest.theme_crowding.sb_engine import ADMISSION_QUARTERS, quarter_label

LAMP_STATES = frozenset({"WARM", "CROWDED"})
LOW_STATES = frozenset({"PULLBACK_HIGHVOL", "LOW_MILD", "COLD"})

TURNING_POINT_KEYS: Tuple[str, ...] = ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8")
TURNING_POINT_META: Dict[str, dict] = {
    "E1": {"name_zh": "首次亮黄灯 (破8.0)", "direction": "neutral", "role": "cycle_start"},
    "E2": {"name_zh": "本轮首次进红灯 (破9.0)", "direction": "sell", "role": "top_watch"},
    "E3": {"name_zh": "本轮首次退红 (破8.5)", "direction": "sell", "role": "sell"},
    "E4": {"name_zh": "同轮二次冲红 (未灭灯重上9.0)", "direction": "sell", "role": "top_watch"},
    "E5": {"name_zh": "同轮二次退红 (顶背离破8.5)", "direction": "sell", "role": "sell"},
    "E6": {"name_zh": "彻底灭灯 (破7.5)", "direction": "sell", "role": "sell"},
    "E7": {"name_zh": "低分放量急跌 (<5.0且量≥7)", "direction": "buy", "role": "buy"},
    "E8": {"name_zh": "低分缩量冷清 (<5.0且量≤4)", "direction": "buy", "role": "buy"},
}

HORIZONS: Tuple[int, ...] = (5, 10, 20, 40, 60)
CLUSTER_DAYS = 5
IS_OOS_SPLIT_DATE = "2025-07-01"
IS_QUARTERS = ("2024Q1", "2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2")
OOS_QUARTERS = ("2025Q3", "2025Q4", "2026Q1", "2026Q2", "2026Q3", "2026Q4")

SELL_CODES: Tuple[str, ...] = ("S1", "S2", "S3", "S4")
REENTRY_CODES: Tuple[str, ...] = ("R_LOW", "R_HV", "R_COLD", "R_F20")
SELL_REENTRY_STRATEGIES: Tuple[str, ...] = tuple(
    f"{s}_{r}" for s in SELL_CODES for r in REENTRY_CODES
)
STATIC_COUNTER_STRATEGIES: Tuple[str, ...] = ("X1", "X2")
ADD_STRATEGIES: Tuple[str, ...] = ("C_Y", "C_R")
ALL_STRATEGIES: Tuple[str, ...] = (
    ("BH", "BH50") + SELL_REENTRY_STRATEGIES + STATIC_COUNTER_STRATEGIES + ADD_STRATEGIES
)

# Pre-locked simplicity priority (smaller rank = preferred on tie)
_SELL_SIMPLICITY = {"S2": 0, "S1": 1, "S3": 2, "S4": 3}
_REENTRY_SIMPLICITY = {"R_LOW": 0, "R_HV": 1, "R_COLD": 2, "R_F20": 3}
_ADD_SIMPLICITY = {"C_Y": 0, "C_R": 1}

STRATEGY_META: Dict[str, dict] = {
    "BH": {"group": "baseline", "init_w": 1.0, "label_zh": "死拿满仓 (BH)"},
    "BH50": {"group": "baseline", "init_w": 0.5, "label_zh": "死拿半仓 (BH50)"},
    "X1": {"group": "static_counter", "init_w": 1.0, "label_zh": "反例：见红灯就清仓 (X1)"},
    "X2": {"group": "static_counter", "init_w": 1.0, "label_zh": "反例：见黄/红灯就减半 (X2)"},
    "C_Y": {"group": "add", "init_w": 0.5, "label_zh": "左侧加仓：低分放量急跌加满·见黄灯回半仓 (C_Y)"},
    "C_R": {"group": "add", "init_w": 0.5, "label_zh": "左侧加仓：低分放量急跌加满·见红灯回半仓 (C_R)"},
}
_SELL_ZH = {
    "S1": "首次退红减半",
    "S2": "二次退红减半",
    "S3": "二次退红清仓",
    "S4": "彻底灭灯减半",
}
_RE_ZH = {
    "R_LOW": "进低分区(<5)接回",
    "R_HV": "低分放量急跌接回",
    "R_COLD": "低分缩量冷清接回",
    "R_F20": "固定躲20日接回",
}
for _sc in SELL_CODES:
    for _rc in REENTRY_CODES:
        STRATEGY_META[f"{_sc}_{_rc}"] = {
            "group": "sell_reentry",
            "sell": _sc,
            "reentry": _rc,
            "init_w": 1.0,
            "label_zh": f"{_SELL_ZH[_sc]} × {_RE_ZH[_rc]}",
        }


def _safe_float(val: Optional[float]) -> Optional[float]:
    if val is None:
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _median_finite(vals: Sequence[Optional[float]]) -> Optional[float]:
    arr = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    return float(np.median(arr)) if arr else None


def _mean_finite(vals: Sequence[Optional[float]]) -> Optional[float]:
    arr = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    return float(np.mean(arr)) if arr else None


def detect_turning_points(states: Sequence[str], first_signal_idx: int) -> dict:
    """Detect all 8 turning points (E1..E8) continuously from `first_signal_idx`.

    - Preserves prior state across missing/empty score days (`not st`).
    - If already in LAMP at `first_signal_idx`, opens episode 1 with `born_lit=True`
      (counts toward episode totals; `events_excl_born_lit` strips events inside that episode).
    - `E4` primary is exact `k_in == 2` (`E4_ge2` tracks `k_in >= 2`).
    - `E5` primary is locked to exact `k_out == 2` (`E5_ge2` tracks `>= 2`, `E5_ge3` tracks `>= 3`).
    """
    events: Dict[str, List[int]] = {k: [] for k in TURNING_POINT_KEYS}
    events_excl_born: Dict[str, List[int]] = {k: [] for k in TURNING_POINT_KEYS}
    extended: Dict[str, List[int]] = {"E4_ge2": [], "E5_ge2": [], "E5_ge3": []}
    extended_excl_born: Dict[str, List[int]] = {"E4_ge2": [], "E5_ge2": [], "E5_ge3": []}

    prev: Optional[str] = None
    in_ep = False
    cur_born_lit = False
    ep_red_in = 0
    ep_red_out = 0

    n_episodes = 0
    n_born_lit_episodes = 0
    n_red_in_total = 0
    n_red_out_total = 0
    valid_days = 0
    lamp_days = 0
    red_days = 0
    warm_days = 0

    def _rec(key: str, idx: int, born: bool) -> None:
        events[key].append(idx)
        if not born:
            events_excl_born[key].append(idx)

    def _rec_ext(key: str, idx: int, born: bool) -> None:
        extended[key].append(idx)
        if not born:
            extended_excl_born[key].append(idx)

    for t in range(int(first_signal_idx), len(states)):
        st = states[t]
        if not st:
            continue
        valid_days += 1
        if st in LAMP_STATES:
            lamp_days += 1
            if st == "CROWDED":
                red_days += 1
            else:
                warm_days += 1

        if prev is None:
            prev = st
            if st in LAMP_STATES:
                in_ep = True
                cur_born_lit = True
                n_episodes += 1
                n_born_lit_episodes += 1
                if st == "CROWDED":
                    ep_red_in = 1
                    n_red_in_total += 1
                else:
                    ep_red_in = 0
                ep_red_out = 0
            continue

        pl = prev in LAMP_STATES
        cl = st in LAMP_STATES

        if cl and not pl:
            in_ep = True
            cur_born_lit = False
            ep_red_in = 0
            ep_red_out = 0
            n_episodes += 1
            _rec("E1", t, False)

        if st == "CROWDED" and prev != "CROWDED":
            n_red_in_total += 1
            if in_ep:
                ep_red_in += 1
                if ep_red_in == 1:
                    _rec("E2", t, cur_born_lit)
                else:
                    if ep_red_in == 2:
                        _rec("E4", t, cur_born_lit)
                    _rec_ext("E4_ge2", t, cur_born_lit)

        if prev == "CROWDED" and st != "CROWDED":
            n_red_out_total += 1
            if in_ep:
                ep_red_out += 1
                if ep_red_out == 1:
                    _rec("E3", t, cur_born_lit)
                else:
                    if ep_red_out == 2:
                        _rec("E5", t, cur_born_lit)
                    _rec_ext("E5_ge2", t, cur_born_lit)
                    if ep_red_out >= 3:
                        _rec_ext("E5_ge3", t, cur_born_lit)

        if pl and not cl:
            _rec("E6", t, cur_born_lit)
            in_ep = False
            cur_born_lit = False
            ep_red_in = 0
            ep_red_out = 0

        if st == "PULLBACK_HIGHVOL" and prev != "PULLBACK_HIGHVOL":
            _rec("E7", t, False)
        if st == "COLD" and prev != "COLD":
            _rec("E8", t, False)

        prev = st

    return {
        "events": events,
        "events_excl_born_lit": events_excl_born,
        "extended": extended,
        "extended_excl_born_lit": extended_excl_born,
        "summary": {
            "n_episodes": int(n_episodes),
            "n_born_lit_episodes": int(n_born_lit_episodes),
            "n_red_in_total": int(n_red_in_total),
            "n_red_out_total": int(n_red_out_total),
            "valid_days": int(valid_days),
            "lamp_days": int(lamp_days),
            "red_days": int(red_days),
            "warm_days": int(warm_days),
            "lamp_day_share": float(lamp_days / valid_days) if valid_days > 0 else 0.0,
            "red_day_share": float(red_days / valid_days) if valid_days > 0 else 0.0,
        },
    }


def find_major_drawdowns(
    nav: np.ndarray,
    start_idx: int,
    *,
    end_idx: Optional[int] = None,
    dd_thresh: float = 0.15,
    rebound_thresh: float = 0.10,
) -> List[dict]:
    """Deterministic dual-state machine extracting >=15% peak-to-trough drawdown episodes."""
    arr = np.asarray(nav, dtype=float)
    n = len(arr) if end_idx is None else min(len(arr), int(end_idx))
    if start_idx >= n:
        return []

    episodes: List[dict] = []
    mode = "SEEK_PEAK"
    peak_idx = int(start_idx)
    peak_val = float(arr[peak_idx])
    locked_peak_idx = peak_idx
    locked_peak_val = peak_val
    trough_idx = peak_idx
    trough_val = peak_val

    for i in range(int(start_idx) + 1, n):
        v = float(arr[i])
        if not math.isfinite(v) or v <= 0.0:
            continue
        if mode == "SEEK_PEAK":
            if v >= peak_val:
                peak_idx = i
                peak_val = v
            elif (v / peak_val - 1.0) <= -dd_thresh:
                mode = "SEEK_TROUGH"
                locked_peak_idx = peak_idx
                locked_peak_val = peak_val
                trough_idx = i
                trough_val = v
        else:  # SEEK_TROUGH
            if v < trough_val:
                trough_idx = i
                trough_val = v
            elif (v / trough_val - 1.0) >= rebound_thresh or v > locked_peak_val:
                episodes.append(
                    {
                        "peak_idx": int(locked_peak_idx),
                        "trough_idx": int(trough_idx),
                        "drawdown": float(trough_val / locked_peak_val - 1.0),
                        "closed_by": "rebound",
                    }
                )
                mode = "SEEK_PEAK"
                peak_idx = i
                peak_val = v

    if mode == "SEEK_TROUGH":
        episodes.append(
            {
                "peak_idx": int(locked_peak_idx),
                "trough_idx": int(trough_idx),
                "drawdown": float(trough_val / locked_peak_val - 1.0),
                "closed_by": "tail_open",
            }
        )
    return episodes


def build_earn_mask(
    calendar: Sequence[str],
    admission: Mapping[str, Mapping[str, Any]],
    *,
    first_signal_idx: int,
    b_ret: np.ndarray,
    use_vol_only_ref: bool = False,
    date_lo: Optional[str] = None,
    date_hi: Optional[str] = None,
) -> np.ndarray:
    """Strictly causal earning-day mask (known at i-1 close). Fails closed if any b_ret is invalid."""
    n = len(calendar)
    mask = np.zeros(n, dtype=bool)
    adm_key = "vol_only_ref" if use_vol_only_ref else "admitted"
    for i in range(int(first_signal_idx) + 1, n):
        d = calendar[i]
        if date_lo is not None and d < date_lo:
            continue
        if date_hi is not None and d >= date_hi:
            continue
        q = quarter_label(d)
        q_info = admission.get(q)
        if q_info and bool(q_info.get(adm_key, False)):
            mask[i] = True

    bad = np.flatnonzero(mask & ((~np.isfinite(b_ret)) | (1.0 + b_ret <= 0.0)))
    if len(bad) > 0:
        raise RuntimeError(
            f"Invalid b_ret inside earn_mask at indices {bad[:5].tolist()} ({[calendar[int(x)] for x in bad[:5]]})"
        )
    return mask


def build_fwd_valid_mask(
    calendar: Sequence[str],
    admission: Mapping[str, Mapping[str, Any]],
    earn_mask: np.ndarray,
    b_ret: np.ndarray,
    b_on: np.ndarray,
    *,
    first_signal_idx: int,
    horizon: int,
    entry: str = "t1open",
    use_vol_only_ref: bool = False,
    min_start_idx: Optional[int] = None,
    max_last_bar_exclusive: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute forward returns and strictly intra-segment valid start mask `fwd_valid`."""
    fwd_ret, _ = forward_metrics(b_ret, b_on, horizon=horizon, entry=entry)
    n = len(calendar)
    adm_key = "vol_only_ref" if use_vol_only_ref else "admitted"
    lo_t = max(int(first_signal_idx), 0 if min_start_idx is None else int(min_start_idx))
    limit = n if max_last_bar_exclusive is None else min(n, int(max_last_bar_exclusive))

    # Prefix sum of earn_mask for O(1) range-all-True check
    ps = np.zeros(n + 1, dtype=int)
    ps[1:] = np.cumsum(earn_mask.astype(int))

    fv = np.zeros(n, dtype=bool)
    extra = 0 if entry == "t1open" else 1
    for t in range(lo_t, limit):
        q_info = admission.get(quarter_label(calendar[t]))
        if not (q_info and bool(q_info.get(adm_key, False))):
            continue
        last_bar = t + extra + int(horizon)
        if last_bar >= limit:
            continue
        req_len = last_bar - t
        if (ps[last_bar + 1] - ps[t + 1]) != req_len:
            continue
        if math.isfinite(float(fwd_ret[t])):
            fv[t] = True
    return fv, fwd_ret


def deoverlap_indices(indices: Sequence[int], horizon: int) -> List[int]:
    """Greedy sorted de-overlap keeping strictly `t - last_kept > horizon`."""
    kept: List[int] = []
    last = -10**9
    for t in sorted(int(x) for x in indices):
        if t - last > int(horizon):
            kept.append(t)
            last = t
    return kept


def bh_fdr(p_values: Sequence[Optional[float]]) -> List[Optional[float]]:
    """Benjamini-Hochberg FDR adjustment preserving None entries."""
    indexed = [(i, float(p)) for i, p in enumerate(p_values) if p is not None and math.isfinite(float(p))]
    m = len(indexed)
    out: List[Optional[float]] = [None] * len(p_values)
    if m == 0:
        return out
    indexed.sort(key=lambda x: x[1])
    raw_q = [0.0] * m
    for rank_0, (_orig_i, p) in enumerate(indexed):
        raw_q[rank_0] = p * m / float(rank_0 + 1)
    # Enforce monotonicity from right to left
    for k in range(m - 2, -1, -1):
        raw_q[k] = min(raw_q[k], raw_q[k + 1])
    for rank_0, (orig_i, _p) in enumerate(indexed):
        out[orig_i] = min(1.0, max(0.0, raw_q[rank_0]))
    return out


def _clustered_mean_and_t(
    obs_pairs: Sequence[Tuple[int, float]],
    cluster_days: int = CLUSTER_DAYS,
) -> dict:
    """5-trading-day bin cross-bucket clustered mean and t-test."""
    if not obs_pairs:
        return {
            "n_clusters": 0,
            "cluster_mean": None,
            "cluster_se": None,
            "cluster_t": None,
            "cluster_p": None,
        }
    bins: Dict[int, List[float]] = defaultdict(list)
    for t, val in obs_pairs:
        bins[int(t) // int(cluster_days)].append(float(val))
    c_means = np.array([float(np.mean(vs)) for vs in bins.values()], dtype=float)
    n_c = len(c_means)
    mean_c = float(np.mean(c_means))
    if n_c < 2:
        return {
            "n_clusters": int(n_c),
            "cluster_mean": mean_c,
            "cluster_se": None,
            "cluster_t": None,
            "cluster_p": None,
        }
    sd = float(np.std(c_means, ddof=1))
    se = sd / math.sqrt(float(n_c))
    if se <= 1e-15:
        if abs(mean_c) <= 1e-15:
            t_stat, p_val = 0.0, 1.0
        else:
            t_stat, p_val = math.copysign(1e12, mean_c), 0.0
    else:
        t_stat = mean_c / se
        p_val = float(2.0 * t_dist.sf(abs(t_stat), df=n_c - 1))
    return {
        "n_clusters": int(n_c),
        "cluster_mean": mean_c,
        "cluster_se": se,
        "cluster_t": float(t_stat),
        "cluster_p": float(p_val),
    }


def run_sync_shift_placebo(
    ev_bool_by_b: Mapping[str, np.ndarray],
    fwd_valid_by_b: Mapping[str, np.ndarray],
    ex_by_b: Mapping[str, np.ndarray],
    *,
    g0: int,
    horizon: int,
    end_idx: Optional[int] = None,
    cluster_days: int = CLUSTER_DAYS,
) -> dict:
    """Synchronous circular shift placebo on `[g0, end_idx-1]`: roll raw bool -> mask fwd_valid -> deoverlap -> cluster."""
    baskets = sorted(ev_bool_by_b.keys())
    if not baskets:
        return {"obs_cluster_mean": None, "stat0": None, "placebo_p": None, "n_shifts": 0}
    n_total = len(ev_bool_by_b[baskets[0]]) if end_idx is None else min(len(ev_bool_by_b[baskets[0]]), int(end_idx))
    l_cal = n_total - int(g0)

    ev_slice = {b: np.asarray(ev_bool_by_b[b][g0:n_total], dtype=bool) for b in baskets}
    fv_slice = {b: np.asarray(fwd_valid_by_b[b][g0:n_total], dtype=bool) for b in baskets}
    ex_slice = {b: np.asarray(ex_by_b[b][g0:n_total], dtype=float) for b in baskets}

    def _eval_shift(k: int) -> Optional[float]:
        pairs: List[Tuple[int, float]] = []
        for b in baskets:
            ev_k = ev_slice[b] if k == 0 else np.roll(ev_slice[b], k)
            cand = np.flatnonzero(ev_k & fv_slice[b])
            if len(cand) == 0:
                continue
            kept = deoverlap_indices(cand.tolist(), horizon)
            ex_b = ex_slice[b]
            for pos in kept:
                pairs.append((g0 + pos, float(ex_b[pos])))
        if not pairs:
            return None
        bins: Dict[int, List[float]] = defaultdict(list)
        for t_abs, v in pairs:
            bins[t_abs // cluster_days].append(v)
        return float(np.mean([float(np.mean(vs)) for vs in bins.values()]))

    stat0 = _eval_shift(0)
    if stat0 is None:
        return {"obs_cluster_mean": None, "stat0": None, "placebo_p": None, "n_shifts": 0}

    ks = shift_k_list(l_cal, horizon)
    if not ks:
        return {"obs_cluster_mean": stat0, "stat0": stat0, "placebo_p": None, "n_shifts": 0}

    n_valid = 0
    n_extreme = 0
    abs0 = abs(stat0)
    for k in ks:
        sk = _eval_shift(k)
        if sk is None:
            continue
        n_valid += 1
        if abs(sk) >= abs0 - 1e-15:
            n_extreme += 1

    placebo_p = float((1 + n_extreme) / (1 + n_valid)) if n_valid > 0 else None
    return {
        "obs_cluster_mean": float(stat0),
        "stat0": float(stat0),
        "placebo_p": placebo_p,
        "n_shifts": int(n_valid),
        "n_extreme": int(n_extreme),
    }


def run_turning_point_panel(
    sb_data: dict,
    basket_ids: Sequence[str],
    *,
    entry: str = "t1open",
    state_key: str = "states_main",
    exclude_born_lit: bool = False,
    date_lo: Optional[str] = None,
    date_hi: Optional[str] = None,
    include_extended: bool = True,
) -> dict:
    """Run full turning-point study across `basket_ids` and `HORIZONS`."""
    calendar = sb_data["calendar"]
    n_days = sb_data["n_days"]
    min_start_idx: Optional[int] = None
    if date_lo is not None:
        lo_pos = [i for i, d in enumerate(calendar) if d >= date_lo]
        min_start_idx = lo_pos[0] if lo_pos else n_days
    max_last_bar_excl = n_days
    if date_hi is not None:
        hi_pos = [i for i, d in enumerate(calendar) if d >= date_hi]
        max_last_bar_excl = hi_pos[0] if hi_pos else n_days

    tp_by_b: Dict[str, dict] = {}
    em_by_b: Dict[str, np.ndarray] = {}
    dd_by_b: Dict[str, List[dict]] = {}
    valid_baskets: List[str] = []

    for bid in basket_ids:
        s = sb_data["series"][bid]
        fs = s["first_signal_idx"]
        if fs is None:
            continue
        adm = sb_data["admission"][bid]
        em = build_earn_mask(
            calendar, adm, first_signal_idx=fs, b_ret=s["b_ret"], date_lo=date_lo, date_hi=date_hi
        )
        if not np.any(em):
            continue
        valid_baskets.append(bid)
        em_by_b[bid] = em
        tp_by_b[bid] = detect_turning_points(s[state_key], fs)
        dd_start = max(int(fs), 0 if min_start_idx is None else min_start_idx)
        dd_by_b[bid] = find_major_drawdowns(
            s["b_nav"], dd_start, end_idx=max_last_bar_excl, dd_thresh=0.15, rebound_thresh=0.10
        )

    if not valid_baskets:
        return {"cells": {}, "extended_cells": {}, "g0": None}

    g0 = max(
        min(int(sb_data["series"][b]["first_signal_idx"]) for b in valid_baskets),
        0 if min_start_idx is None else min_start_idx,
    )

    # Precompute fwd_valid, fwd_ret, own_mean, excess_fwd per (b, h)
    fv_bh: Dict[Tuple[str, int], np.ndarray] = {}
    raw_bh: Dict[Tuple[str, int], np.ndarray] = {}
    ex_bh: Dict[Tuple[str, int], np.ndarray] = {}
    own_mean_bh: Dict[Tuple[str, int], Optional[float]] = {}

    for bid in valid_baskets:
        s = sb_data["series"][bid]
        fs = int(s["first_signal_idx"])
        adm = sb_data["admission"][bid]
        for h in HORIZONS:
            fv, fr = build_fwd_valid_mask(
                calendar,
                adm,
                em_by_b[bid],
                s["b_ret"],
                s["b_on"],
                first_signal_idx=fs,
                horizon=h,
                entry=entry,
                min_start_idx=min_start_idx,
                max_last_bar_exclusive=max_last_bar_excl,
            )
            fv_bh[(bid, h)] = fv
            raw_bh[(bid, h)] = fr
            if np.any(fv):
                om = float(np.mean(fr[fv]))
                ex = np.where(fv, fr - om, np.nan)
            else:
                om = None
                ex = np.full(n_days, np.nan)
            own_mean_bh[(bid, h)] = om
            ex_bh[(bid, h)] = ex

    # Precompute 15% drawdown detection / miss rates per turning point key
    miss_rates: Dict[str, dict] = {}
    ev_field = "events_excl_born_lit" if exclude_born_lit else "events"
    ext_field = "extended_excl_born_lit" if exclude_born_lit else "extended"

    all_keys_for_miss = list(TURNING_POINT_KEYS) + (["E4_ge2", "E5_ge2", "E5_ge3"] if include_extended else [])
    for key in all_keys_for_miss:
        role = TURNING_POINT_META.get(key, {}).get("role", "sell")
        is_buy = role == "buy"
        tot_dd = 0
        det_dd = 0
        for bid in valid_baskets:
            em = em_by_b[bid]
            adm = sb_data["admission"][bid]
            evs_raw = tp_by_b[bid][ev_field][key] if key in TURNING_POINT_KEYS else tp_by_b[bid][ext_field][key]
            evs_adm = [
                e for e in evs_raw
                if (min_start_idx is None or e >= min_start_idx)
                and e < max_last_bar_excl
                and adm.get(quarter_label(calendar[e]), {}).get("admitted", False)
            ]
            for ep in dd_by_b[bid]:
                anchor = ep["trough_idx"] if is_buy else ep["peak_idx"]
                if not em[anchor]:
                    continue
                tot_dd += 1
                lo_w = anchor - (10 if is_buy else 20)
                hi_w = anchor + 10
                if any(lo_w <= e <= hi_w for e in evs_adm):
                    det_dd += 1
        miss_rates[key] = {
            "n_drawdowns": int(tot_dd),
            "n_detected": int(det_dd),
            "detection_rate": float(det_dd / tot_dd) if tot_dd > 0 else None,
            "miss_rate": float(1.0 - det_dd / tot_dd) if tot_dd > 0 else None,
        }

    def _eval_key(key: str, is_ext: bool) -> Dict[int, dict]:
        out_h: Dict[int, dict] = {}
        ev_bool_by_b: Dict[str, np.ndarray] = {}
        for bid in valid_baskets:
            arr = np.zeros(n_days, dtype=bool)
            idxs = tp_by_b[bid][ext_field][key] if is_ext else tp_by_b[bid][ev_field][key]
            if idxs:
                arr[idxs] = True
            ev_bool_by_b[bid] = arr

        for h in HORIZONS:
            obs_pairs: List[Tuple[int, float]] = []
            raw_vals: List[float] = []
            ex_vals: List[float] = []
            own_vals: List[float] = []
            trig_baskets = 0
            tot_valid_days = 0
            tot_raw_ev = 0

            fv_map = {bid: fv_bh[(bid, h)] for bid in valid_baskets}
            ex_map = {bid: ex_bh[(bid, h)] for bid in valid_baskets}

            for bid in valid_baskets:
                fv = fv_map[bid]
                tot_valid_days += int(np.sum(fv))
                cand = np.flatnonzero(ev_bool_by_b[bid] & fv)
                tot_raw_ev += len(cand)
                kept = deoverlap_indices(cand.tolist(), h)
                if kept:
                    trig_baskets += 1
                    om = own_mean_bh[(bid, h)]
                    for t in kept:
                        obs_pairs.append((t, float(ex_map[bid][t])))
                        ex_vals.append(float(ex_map[bid][t]))
                        raw_vals.append(float(raw_bh[(bid, h)][t]))
                        if om is not None:
                            own_vals.append(float(om))

            cl = _clustered_mean_and_t(obs_pairs, cluster_days=CLUSTER_DAYS)
            pl = run_sync_shift_placebo(
                ev_bool_by_b, fv_map, ex_map, g0=g0, horizon=h, end_idx=max_last_bar_excl, cluster_days=CLUSTER_DAYS
            )
            if cl["cluster_mean"] is not None and pl["stat0"] is not None:
                if abs(cl["cluster_mean"] - pl["stat0"]) >= 1e-12:
                    raise RuntimeError(
                        f"Placebo stat0 mismatch on {key} h={h}: {cl['cluster_mean']} vs {pl['stat0']}"
                    )

            out_h[h] = {
                "key": key,
                "horizon": int(h),
                "n_events": int(len(ex_vals)),
                "n_raw_events": int(tot_raw_ev),
                "n_baskets_triggered": int(trig_baskets),
                "n_baskets_eligible": int(len(valid_baskets)),
                "trigger_rate": float(tot_raw_ev / tot_valid_days) if tot_valid_days > 0 else 0.0,
                "raw_mean": _mean_finite(raw_vals),
                "own_mean_avg": _mean_finite(own_vals),
                "ex_mean": _mean_finite(ex_vals),
                "ex_median": _median_finite(ex_vals),
                "win_rate_ex_pos": float(np.mean([v > 0.0 for v in ex_vals])) if ex_vals else None,
                "win_rate_ex_neg": float(np.mean([v < 0.0 for v in ex_vals])) if ex_vals else None,
                "win_rate_raw_pos": float(np.mean([v > 0.0 for v in raw_vals])) if raw_vals else None,
                "n_clusters": cl["n_clusters"],
                "cluster_mean": cl["cluster_mean"],
                "cluster_se": cl["cluster_se"],
                "cluster_t": cl["cluster_t"],
                "cluster_p": cl["cluster_p"],
                "cluster_q": None,
                "placebo_p": pl["placebo_p"],
                "placebo_q": None,
                "placebo_n_shifts": pl["n_shifts"],
                "dd15_miss": miss_rates[key],
            }
        return out_h

    cells: Dict[str, Dict[int, dict]] = {}
    for key in TURNING_POINT_KEYS:
        cells[key] = _eval_key(key, is_ext=False)

    # 40-cell BH-FDR separately for cluster_p and placebo_p
    flat_keys = [(k, h) for k in TURNING_POINT_KEYS for h in HORIZONS]
    cl_ps = [cells[k][h]["cluster_p"] for k, h in flat_keys]
    pl_ps = [cells[k][h]["placebo_p"] for k, h in flat_keys]
    cl_qs = bh_fdr(cl_ps)
    pl_qs = bh_fdr(pl_ps)
    for (k, h), cq, pq in zip(flat_keys, cl_qs, pl_qs):
        cells[k][h]["cluster_q"] = cq
        cells[k][h]["placebo_q"] = pq

    extended_cells: Dict[str, Dict[int, dict]] = {}
    if include_extended:
        for ek in ("E4_ge2", "E5_ge2", "E5_ge3"):
            extended_cells[ek] = _eval_key(ek, is_ext=True)

    return {
        "g0": int(g0),
        "n_valid_baskets": int(len(valid_baskets)),
        "cells": cells,
        "extended_cells": extended_cells,
        "miss_rates": miss_rates,
    }


def build_strategy_target_series(
    strategy: str,
    states: Sequence[str],
    first_signal_idx: int,
) -> dict:
    """Build causal daily target weight series (and trigger/re-entry metadata) for any single-bucket rule."""
    n = len(states)
    w = np.full(n, np.nan)
    meta = STRATEGY_META.get(strategy)
    if meta is None:
        raise ValueError(f"Unknown strategy: {strategy!r}")

    if strategy in ("BH", "BH50"):
        w[int(first_signal_idx) :] = float(meta["init_w"])
        return {
            "target_w": w,
            "init_w": float(meta["init_w"]),
            "n_normal_reentries": 0,
            "n_fallback_reentries": 0,
            "normal_reentry_idxs": [],
            "fallback_reentry_idxs": [],
            "sell_trigger_idxs": [],
            "add_trigger_idxs": [],
        }

    if strategy == "X1":
        last_w = 1.0
        for t in range(int(first_signal_idx), n):
            st = states[t]
            if not st:
                w[t] = last_w
                continue
            last_w = 0.0 if st == "CROWDED" else 1.0
            w[t] = last_w
        return {
            "target_w": w,
            "init_w": 1.0,
            "n_normal_reentries": 0,
            "n_fallback_reentries": 0,
            "normal_reentry_idxs": [],
            "fallback_reentry_idxs": [],
            "sell_trigger_idxs": [],
            "add_trigger_idxs": [],
        }

    if strategy == "X2":
        last_w = 1.0
        for t in range(int(first_signal_idx), n):
            st = states[t]
            if not st:
                w[t] = last_w
                continue
            last_w = 0.5 if st in LAMP_STATES else 1.0
            w[t] = last_w
        return {
            "target_w": w,
            "init_w": 1.0,
            "n_normal_reentries": 0,
            "n_fallback_reentries": 0,
            "normal_reentry_idxs": [],
            "fallback_reentry_idxs": [],
            "sell_trigger_idxs": [],
            "add_trigger_idxs": [],
        }

    if strategy in ("C_Y", "C_R"):
        cur_w = 0.5
        add_idxs: List[int] = []
        trim_idxs: List[int] = []
        for t in range(int(first_signal_idx), n):
            st = states[t]
            if not st:
                w[t] = cur_w
                continue
            if cur_w < 0.75:
                if st == "PULLBACK_HIGHVOL":
                    cur_w = 1.0
                    add_idxs.append(t)
            else:
                if (strategy == "C_Y" and st in LAMP_STATES) or (strategy == "C_R" and st == "CROWDED"):
                    cur_w = 0.5
                    trim_idxs.append(t)
            w[t] = cur_w
        return {
            "target_w": w,
            "init_w": 0.5,
            "n_normal_reentries": len(trim_idxs),
            "n_fallback_reentries": 0,
            "normal_reentry_idxs": trim_idxs,
            "fallback_reentry_idxs": [],
            "sell_trigger_idxs": trim_idxs,
            "add_trigger_idxs": add_idxs,
        }

    # Sell x Re-entry family (S1..S4 x R_LOW/R_HV/R_COLD/R_F20)
    sell_code = meta["sell"]
    re_code = meta["reentry"]
    w_cut = 0.0 if sell_code == "S3" else 0.5

    prev: Optional[str] = None
    in_ep = False
    ep_red_out = 0
    in_cut = False
    days_in_cut = 0

    sell_idxs: List[int] = []
    norm_re_idxs: List[int] = []
    fb_re_idxs: List[int] = []

    for t in range(int(first_signal_idx), n):
        st = states[t]
        if not st:
            if in_cut and re_code == "R_F20":
                days_in_cut += 1
                if days_in_cut >= 20:
                    in_cut = False
                    days_in_cut = 0
                    norm_re_idxs.append(t)
            w[t] = w_cut if in_cut else 1.0
            continue

        if prev is None:
            prev = st
            if st in LAMP_STATES:
                in_ep = True
                ep_red_out = 0
            w[t] = 1.0
            continue

        pl = prev in LAMP_STATES
        cl = st in LAMP_STATES
        is_e1 = cl and not pl
        is_red_exit = prev == "CROWDED" and st != "CROWDED"
        is_e6 = pl and not cl

        # Episode bookkeeping
        if is_e1:
            in_ep = True
            ep_red_out = 0
        if is_red_exit and in_ep:
            ep_red_out += 1
        if is_e6:
            in_ep = False
            ep_red_out_for_bar = ep_red_out
            ep_red_out = 0
        else:
            ep_red_out_for_bar = ep_red_out

        # Determine sell signal on bar t
        sell_fire = False
        if sell_code == "S1":
            sell_fire = is_red_exit and (ep_red_out_for_bar == 1)
        elif sell_code in ("S2", "S3"):
            sell_fire = is_red_exit and (ep_red_out_for_bar >= 2)
        elif sell_code == "S4":
            sell_fire = is_e6

        if in_cut:
            reentered = False
            if re_code == "R_F20":
                # Fixed 20-trading-day holding cooldown: ignore repeated sell signals while already cut
                days_in_cut += 1
                if days_in_cut >= 20:
                    in_cut = False
                    days_in_cut = 0
                    norm_re_idxs.append(t)
                    reentered = True
            else:
                if (
                    (re_code == "R_LOW" and st in LOW_STATES)
                    or (re_code == "R_HV" and st == "PULLBACK_HIGHVOL")
                    or (re_code == "R_COLD" and st == "COLD")
                ):
                    in_cut = False
                    days_in_cut = 0
                    norm_re_idxs.append(t)
                    reentered = True
                elif is_e1:
                    in_cut = False
                    days_in_cut = 0
                    fb_re_idxs.append(t)
                    reentered = True
                if reentered and sell_fire:
                    in_cut = True
                    days_in_cut = 0
                    sell_idxs.append(t)
        else:
            if sell_fire:
                in_cut = True
                days_in_cut = 0
                sell_idxs.append(t)

        w[t] = w_cut if in_cut else 1.0
        prev = st

    return {
        "target_w": w,
        "init_w": 1.0,
        "n_normal_reentries": len(norm_re_idxs),
        "n_fallback_reentries": len(fb_re_idxs),
        "normal_reentry_idxs": norm_re_idxs,
        "fallback_reentry_idxs": fb_re_idxs,
        "sell_trigger_idxs": sell_idxs,
        "add_trigger_idxs": [],
    }


def _find_contiguous_segments(mask: np.ndarray) -> List[Tuple[int, int]]:
    segs: List[Tuple[int, int]] = []
    n = len(mask)
    i = 0
    while i < n:
        if mask[i]:
            s = i
            while i + 1 < n and mask[i + 1]:
                i += 1
            segs.append((s, i))
        i += 1
    return segs


def simulate_admitted_segments(
    b_ret: np.ndarray,
    b_on: np.ndarray,
    target_w: np.ndarray,
    earn_mask: np.ndarray,
    *,
    entry: str = "t1open",
    cost_bps: float = 10.0,
    cash_rate_annual: float = 0.04,
    init_w: float = 1.0,
    bh_step_ret: Optional[np.ndarray] = None,
    calendar: Optional[Sequence[str]] = None,
) -> dict:
    """Simulate (S, C) equity across disjoint admitted segments with exact arbitrary `init_w`."""
    if entry not in ("t1open", "t1close"):
        raise ValueError(f"Unsupported entry mode: {entry!r}")
    segs = _find_contiguous_segments(earn_mask)
    n = len(b_ret)
    c_fee = float(cost_bps) * 1e-4
    r_cash = (1.0 + float(cash_rate_annual)) ** (1.0 / 252.0) - 1.0

    if not segs:
        return {
            "segments": [],
            "eq_comp": np.array([1.0], dtype=float),
            "step_indices": np.array([], dtype=int),
            "step_ret": np.array([], dtype=float),
            "step_w_before": np.array([], dtype=float),
            "full_eq": np.full(n, np.nan),
            "trades": [],
            "metrics": {
                "n_steps": 0,
                "n_segments": 0,
                "total_return": None,
                "cagr": None,
                "annual_vol": None,
                "sharpe": None,
                "max_dd": None,
                "calmar": None,
                "time_in_market": None,
                "annual_turnover": None,
                "total_cost": 0.0,
                "n_trades": 0,
                "n_round_trips": 0,
                "n_catchup_trades": 0,
                "n_open_fallback": 0,
                "timing_alpha": None,
                "triggered": False,
            },
        }

    eq_comp_list: List[float] = [1.0]
    step_indices: List[int] = []
    step_rets: List[float] = []
    step_w_before: List[float] = []
    step_w_active: List[float] = []
    step_turnovers: List[float] = []
    step_costs: List[float] = []
    trades: List[dict] = []
    full_eq = np.full(n, np.nan)

    n_open_fallback = 0
    n_catchup = 0
    n_sells = 0
    n_buys = 0

    for seg_id, (s_k, e_k) in enumerate(segs):
        anchor = s_k - 1
        if anchor < 0:
            raise RuntimeError(f"Segment start {s_k} has invalid anchor {anchor}")
        s_val = float(init_w)
        c_val = 1.0 - float(init_w)
        active_w = float(init_w)
        seg_base = eq_comp_list[-1]
        full_eq[anchor] = seg_base

        for t in range(anchor, e_k):
            i = t + 1
            r_i = float(b_ret[i])
            if not math.isfinite(r_i) or (1.0 + r_i) <= 0.0:
                raise RuntimeError(f"Invalid b_ret[{i}]={r_i} inside admitted segment")
            e_start = s_val + c_val
            w_pre = s_val / e_start if e_start > 0.0 else 0.0

            w_raw = float(target_w[t]) if math.isfinite(float(target_w[t])) else math.nan
            need_trade = math.isfinite(w_raw) and (abs(w_raw - active_w) > 1e-12)
            w_req = w_raw if math.isfinite(w_raw) else active_w

            turn_i = 0.0
            cost_i = 0.0
            trade_rec: Optional[dict] = None

            if entry == "t1open":
                if need_trade:
                    involved = (abs(s_val) > 1e-15) or (abs(w_req) > 1e-15)
                    on_v = float(b_on[i]) if involved else 0.0
                    on_ok = (not involved) or (math.isfinite(on_v) and on_v > -0.99)
                    if on_ok:
                        s_open = s_val * (1.0 + on_v) if involved else s_val
                        e_open = s_open + c_val
                        s_new = w_req * e_open
                        vol = abs(s_new - s_open)
                        fee = c_fee * vol
                        c_post = e_open - s_new - fee
                        old_w = active_w
                        active_w = w_req
                        if vol > 1e-15 and e_open > 0.0:
                            turn_i = vol / e_open
                            cost_i = fee / e_open
                            trade_rec = {
                                "signal_idx": int(t),
                                "exec_idx": int(i),
                                "from_w": float(old_w),
                                "to_w": float(w_req),
                                "is_catchup": bool(t == anchor),
                                "turnover": float(turn_i),
                                "fee_frac": float(cost_i),
                            }
                        r_intra = ((1.0 + r_i) / (1.0 + on_v) - 1.0) if involved else 0.0
                        s_val = s_new * (1.0 + r_intra)
                        c_val = c_post * (1.0 + r_cash)
                    else:
                        n_open_fallback += 1
                        s_val *= 1.0 + r_i
                        c_val *= 1.0 + r_cash
                        e_before = s_val + c_val
                        s_new = w_req * e_before
                        vol = abs(s_new - s_val)
                        fee = c_fee * vol
                        s_val = s_new
                        c_val = e_before - s_new - fee
                        old_w = active_w
                        active_w = w_req
                        if vol > 1e-15 and e_before > 0.0:
                            turn_i = vol / e_before
                            cost_i = fee / e_before
                            trade_rec = {
                                "signal_idx": int(t),
                                "exec_idx": int(i),
                                "from_w": float(old_w),
                                "to_w": float(w_req),
                                "is_catchup": bool(t == anchor),
                                "turnover": float(turn_i),
                                "fee_frac": float(cost_i),
                            }
                else:
                    s_val *= 1.0 + r_i
                    c_val *= 1.0 + r_cash
            else:  # t1close
                s_val *= 1.0 + r_i
                c_val *= 1.0 + r_cash
                if need_trade:
                    e_before = s_val + c_val
                    s_new = w_req * e_before
                    vol = abs(s_new - s_val)
                    fee = c_fee * vol
                    s_val = s_new
                    c_val = e_before - s_new - fee
                    old_w = active_w
                    active_w = w_req
                    if vol > 1e-15 and e_before > 0.0:
                        turn_i = vol / e_before
                        cost_i = fee / e_before
                        trade_rec = {
                            "signal_idx": int(t),
                            "exec_idx": int(i),
                            "from_w": float(old_w),
                            "to_w": float(w_req),
                            "is_catchup": bool(t == anchor),
                            "turnover": float(turn_i),
                            "fee_frac": float(cost_i),
                        }

            e_end = s_val + c_val
            step_r = e_end / e_start - 1.0
            eq_comp_list.append(seg_base * e_end)
            full_eq[i] = seg_base * e_end
            step_indices.append(i)
            step_rets.append(step_r)
            step_w_before.append(w_pre)
            step_w_active.append(active_w)
            step_turnovers.append(turn_i)
            step_costs.append(cost_i)

            if trade_rec is not None:
                trades.append(trade_rec)
                if trade_rec["is_catchup"]:
                    n_catchup += 1
                if trade_rec["to_w"] < trade_rec["from_w"]:
                    n_sells += 1
                elif trade_rec["to_w"] > trade_rec["from_w"]:
                    n_buys += 1

    eq_comp = np.asarray(eq_comp_list, dtype=float)
    step_ret_arr = np.asarray(step_rets, dtype=float)
    w_before_arr = np.asarray(step_w_before, dtype=float)
    turn_arr = np.asarray(step_turnovers, dtype=float)
    cost_arr = np.asarray(step_costs, dtype=float)
    n_steps = len(step_ret_arr)

    total_ret = float(eq_comp[-1] / eq_comp[0] - 1.0)
    cagr = float((eq_comp[-1] / eq_comp[0]) ** (252.0 / float(n_steps)) - 1.0) if eq_comp[-1] > 0.0 else -1.0
    ex_ret = step_ret_arr - r_cash
    if n_steps >= 2:
        ann_vol = float(np.std(step_ret_arr, ddof=1) * math.sqrt(252.0))
        ex_sd = float(np.std(ex_ret, ddof=1))
        sharpe = float(np.mean(ex_ret) / ex_sd * math.sqrt(252.0)) if ex_sd > 1e-12 else 0.0
    else:
        ann_vol = 0.0
        sharpe = 0.0
    run_max = np.maximum.accumulate(eq_comp)
    max_dd = float(np.min(eq_comp / run_max - 1.0))
    calmar = float(cagr / abs(max_dd)) if max_dd < -1e-12 else 0.0
    w_bar = float(np.mean(w_before_arr))
    ann_turn = float(np.sum(turn_arr) * (252.0 / float(n_steps)))
    tot_cost = float(np.sum(cost_arr))

    timing_alpha: Optional[float] = None
    quarter_ta: Dict[str, float] = {}
    if bh_step_ret is not None and len(bh_step_ret) == n_steps:
        blend_ret = w_bar * bh_step_ret + (1.0 - w_bar) * r_cash
        timing_alpha = float(252.0 * np.mean(step_ret_arr - blend_ret))
        if calendar is not None:
            q_buckets: Dict[str, List[int]] = defaultdict(list)
            for pos, idx_day in enumerate(step_indices):
                q_buckets[quarter_label(calendar[idx_day])].append(pos)
            for ql, poss in q_buckets.items():
                p_arr = np.asarray(poss, dtype=int)
                wq = float(np.mean(w_before_arr[p_arr]))
                bq = wq * bh_step_ret[p_arr] + (1.0 - wq) * r_cash
                quarter_ta[ql] = float(252.0 * np.mean(step_ret_arr[p_arr] - bq))

    return {
        "segments": segs,
        "eq_comp": eq_comp,
        "step_indices": np.asarray(step_indices, dtype=int),
        "step_ret": step_ret_arr,
        "step_w_before": w_before_arr,
        "step_w_active": np.asarray(step_w_active, dtype=float),
        "full_eq": full_eq,
        "trades": trades,
        "quarter_timing_alpha": quarter_ta,
        "metrics": {
            "n_steps": int(n_steps),
            "n_segments": int(len(segs)),
            "total_return": total_ret,
            "cagr": cagr,
            "annual_vol": ann_vol,
            "sharpe": sharpe,
            "max_dd": max_dd,
            "calmar": calmar,
            "time_in_market": w_bar,
            "annual_turnover": ann_turn,
            "total_cost": tot_cost,
            "n_trades": int(len(trades)),
            "n_round_trips": int(min(n_sells, n_buys)),
            "n_catchup_trades": int(n_catchup),
            "n_open_fallback": int(n_open_fallback),
            "timing_alpha": timing_alpha,
            "triggered": bool(len(trades) > 0),
        },
    }


def _simplicity_rank(strategy: str) -> Tuple[int, int]:
    meta = STRATEGY_META[strategy]
    if meta["group"] == "sell_reentry":
        return (_SELL_SIMPLICITY[meta["sell"]], _REENTRY_SIMPLICITY[meta["reentry"]])
    if meta["group"] == "add":
        return (_ADD_SIMPLICITY[strategy], 0)
    return (99, 99)


def select_best_strategy_is(
    summary_by_strategy: Mapping[str, Mapping[str, Optional[float]]],
    candidates: Sequence[str],
) -> str:
    """Pre-locked IS selection: timing_alpha median desc -> delta_sharpe median desc -> simplicity."""
    valid = [s for s in candidates if s in summary_by_strategy]
    if not valid:
        raise ValueError("No valid candidate strategies for IS selection")

    def _sort_key(s: str) -> Tuple[float, float, Tuple[int, int]]:
        m = summary_by_strategy[s]
        ta = m.get("timing_alpha_med")
        ds = m.get("delta_sharpe_med")
        ta_v = -1e9 if (ta is None or not math.isfinite(float(ta))) else float(ta)
        ds_v = -1e9 if (ds is None or not math.isfinite(float(ds))) else float(ds)
        # Round to 1e-12 before comparing so numerical noise never breaks exact ties
        return (-round(ta_v, 12), -round(ds_v, 12), _simplicity_rank(s))

    return sorted(valid, key=_sort_key)[0]


def evaluate_rule_card_gate(
    *,
    oos_all_med: Optional[float],
    oos_trig_med: Optional[float],
    full_n_triggered: int,
    full_all_mean: Optional[float],
    full_trig_med: Optional[float],
    full_trig_win_rate: Optional[float],
    loo_fixed_all_pos: bool,
    loo_reselect_all_pos: bool,
    full_trig_neg_rate: Optional[float] = None,
) -> dict:
    """Pre-locked hard gate determining RECOMMEND / INSUFFICIENT_EVIDENCE / DO_NOT_DO."""
    checks = {
        "oos_all_med_pos": bool(oos_all_med is not None and oos_all_med > 0.0),
        "oos_trig_med_pos": bool(oos_trig_med is not None and oos_trig_med > 0.0),
        "full_n_triggered_ge_8": bool(full_n_triggered >= 8),
        "full_all_mean_pos": bool(full_all_mean is not None and full_all_mean > 0.0),
        "full_trig_med_pos": bool(full_trig_med is not None and full_trig_med > 0.0),
        "full_trig_win_rate_ge_70pct": bool(full_trig_win_rate is not None and full_trig_win_rate >= 0.70),
        "loo_fixed_sign_stable": bool(loo_fixed_all_pos),
        "loo_reselect_sign_stable": bool(loo_reselect_all_pos),
    }
    all_pass = all(checks.values())
    neg_rate = full_trig_neg_rate if full_trig_neg_rate is not None else (
        None if full_trig_win_rate is None else (1.0 - full_trig_win_rate)
    )
    is_do_not_do = bool(
        full_n_triggered >= 8
        and full_all_mean is not None
        and full_all_mean < 0.0
        and full_trig_med is not None
        and full_trig_med < 0.0
        and neg_rate is not None
        and neg_rate >= 0.70
    )
    verdict = "RECOMMEND" if all_pass else ("DO_NOT_DO" if is_do_not_do else "INSUFFICIENT_EVIDENCE")
    return {"verdict": verdict, "checks": checks}


def run_strategy_matrix_for_group(
    sb_data: dict,
    basket_ids: Sequence[str],
    *,
    strategies: Sequence[str] = ALL_STRATEGIES,
    entry: str = "t1open",
    cost_bps: float = 10.0,
    cash_rate_annual: float = 0.04,
    state_key: str = "states_main",
    use_vol_only_ref: bool = False,
    date_lo: Optional[str] = None,
    date_hi: Optional[str] = None,
) -> dict:
    """Run single-bucket strategy matrix for a group of baskets and compute group summaries."""
    calendar = sb_data["calendar"]
    per_basket: Dict[str, Dict[str, dict]] = {}

    for bid in basket_ids:
        s = sb_data["series"][bid]
        fs = s["first_signal_idx"]
        if fs is None:
            continue
        adm = sb_data["admission"][bid]
        em = build_earn_mask(
            calendar,
            adm,
            first_signal_idx=fs,
            b_ret=s["b_ret"],
            use_vol_only_ref=use_vol_only_ref,
            date_lo=date_lo,
            date_hi=date_hi,
        )
        if not np.any(em):
            continue

        states = s[state_key]
        # Always run BH and BH50 first for benchmark diffs
        bh_sim = simulate_admitted_segments(
            s["b_ret"],
            s["b_on"],
            np.ones(len(calendar), dtype=float),
            em,
            entry=entry,
            cost_bps=cost_bps,
            cash_rate_annual=cash_rate_annual,
            init_w=1.0,
            calendar=calendar,
        )
        bh_step_ret = bh_sim["step_ret"]
        bh_m = bh_sim["metrics"]

        bh50_sim = simulate_admitted_segments(
            s["b_ret"],
            s["b_on"],
            np.full(len(calendar), 0.5, dtype=float),
            em,
            entry=entry,
            cost_bps=cost_bps,
            cash_rate_annual=cash_rate_annual,
            init_w=0.5,
            bh_step_ret=bh_step_ret,
            calendar=calendar,
        )
        bh50_m = bh50_sim["metrics"]

        per_basket[bid] = {}

        for strat in strategies:
            if strat == "BH":
                sim = bh_sim
                if sim["metrics"].get("timing_alpha") is None:
                    sim["metrics"]["timing_alpha"] = 0.0
                tinfo = {
                    "n_normal_reentries": 0,
                    "n_fallback_reentries": 0,
                    "normal_reentry_idxs": [],
                    "fallback_reentry_idxs": [],
                }
            elif strat == "BH50":
                sim = bh50_sim
                tinfo = {
                    "n_normal_reentries": 0,
                    "n_fallback_reentries": 0,
                    "normal_reentry_idxs": [],
                    "fallback_reentry_idxs": [],
                }
            else:
                tinfo = build_strategy_target_series(strat, states, fs)
                sim = simulate_admitted_segments(
                    s["b_ret"],
                    s["b_on"],
                    tinfo["target_w"],
                    em,
                    entry=entry,
                    cost_bps=cost_bps,
                    cash_rate_annual=cash_rate_annual,
                    init_w=tinfo["init_w"],
                    bh_step_ret=bh_step_ret,
                    calendar=calendar,
                )

            m = dict(sim["metrics"])
            # Static drift control BH_static(w_bar)
            w_bar = float(m["time_in_market"]) if m["time_in_market"] is not None else 1.0
            static_sim = simulate_admitted_segments(
                s["b_ret"],
                s["b_on"],
                np.full(len(calendar), w_bar, dtype=float),
                em,
                entry=entry,
                cost_bps=cost_bps,
                cash_rate_annual=cash_rate_annual,
                init_w=w_bar,
                bh_step_ret=bh_step_ret,
            )
            st_m = static_sim["metrics"]

            # Count re-entries occurring inside admitted/earning anchor window
            seg_set = set(int(x) for x in sim["step_indices"].tolist())
            n_norm_adm = sum(1 for x in tinfo["normal_reentry_idxs"] if (x + 1) in seg_set)
            n_fb_adm = sum(1 for x in tinfo["fallback_reentry_idxs"] if (x + 1) in seg_set)
            tot_re_adm = n_norm_adm + n_fb_adm

            ref_m = bh50_m if STRATEGY_META[strat]["init_w"] == 0.5 else bh_m
            m["delta_cagr_vs_bh"] = float(m["cagr"] - bh_m["cagr"])
            m["delta_sharpe_vs_bh"] = float(m["sharpe"] - bh_m["sharpe"])
            m["delta_mdd_vs_bh"] = float(m["max_dd"] - bh_m["max_dd"])
            m["delta_cagr_vs_ref"] = float(m["cagr"] - ref_m["cagr"])
            m["delta_sharpe_vs_ref"] = float(m["sharpe"] - ref_m["sharpe"])
            m["delta_mdd_vs_ref"] = float(m["max_dd"] - ref_m["max_dd"])
            m["delta_cagr_vs_static"] = float(m["cagr"] - st_m["cagr"])
            m["delta_sharpe_vs_static"] = float(m["sharpe"] - st_m["sharpe"])
            m["n_normal_reentries_adm"] = int(n_norm_adm)
            m["n_fallback_reentries_adm"] = int(n_fb_adm)
            m["fallback_reentry_ratio"] = float(n_fb_adm / tot_re_adm) if tot_re_adm > 0 else None
            m["quarter_timing_alpha"] = sim["quarter_timing_alpha"]

            per_basket[bid][strat] = m

    summary = summarize_strategy_panel(per_basket, strategies)
    return {"per_basket": per_basket, "summary": summary, "n_baskets_active": len(per_basket)}


def summarize_strategy_panel(
    per_basket: Mapping[str, Mapping[str, Mapping[str, Any]]],
    strategies: Sequence[str],
    basket_subset: Optional[Sequence[str]] = None,
) -> Dict[str, dict]:
    """Aggregate cross-basket strategy metrics (all baskets, triggered baskets, quarterly blocks)."""
    bids = list(per_basket.keys()) if basket_subset is None else [b for b in basket_subset if b in per_basket]
    out: Dict[str, dict] = {}
    for strat in strategies:
        rows = [per_basket[b][strat] for b in bids if strat in per_basket[b]]
        trig_rows = [r for r in rows if r.get("triggered")]

        tas_all = [r["timing_alpha"] for r in rows if r.get("timing_alpha") is not None]
        tas_trig = [r["timing_alpha"] for r in trig_rows if r.get("timing_alpha") is not None]

        # Quarterly block win rate across all admitted bucket-quarters with non-zero exposure diff
        q_tas: List[float] = []
        for r in rows:
            for qv in (r.get("quarter_timing_alpha") or {}).values():
                if math.isfinite(float(qv)) and abs(float(qv)) > 1e-12:
                    q_tas.append(float(qv))

        n_norm_tot = sum(int(r.get("n_normal_reentries_adm", 0)) for r in rows)
        n_fb_tot = sum(int(r.get("n_fallback_reentries_adm", 0)) for r in rows)
        tot_re = n_norm_tot + n_fb_tot

        ta_mean_v = _mean_finite(tas_all)
        ta_tmed_v = _median_finite(tas_trig)
        n_neg_t = sum(1 for v in tas_trig if float(v) < -1e-12)
        neg_rate_t = float(n_neg_t / len(tas_trig)) if tas_trig else None
        dnd_pass = bool(
            len(trig_rows) >= 8
            and ta_mean_v is not None and ta_mean_v < 0.0
            and ta_tmed_v is not None and ta_tmed_v < 0.0
            and neg_rate_t is not None and neg_rate_t >= 0.70
        )

        out[strat] = {
            "strategy": strat,
            "label_zh": STRATEGY_META[strat]["label_zh"],
            "group": STRATEGY_META[strat]["group"],
            "init_w": STRATEGY_META[strat]["init_w"],
            "n_baskets": int(len(rows)),
            "n_triggered": int(len(trig_rows)),
            "timing_alpha_mean": ta_mean_v,
            "timing_alpha_med": _median_finite(tas_all),
            "timing_alpha_trig_mean": _mean_finite(tas_trig),
            "timing_alpha_trig_med": ta_tmed_v,
            "win_rate_all": float(np.mean([v > 1e-12 for v in tas_all])) if tas_all else None,
            "win_rate_trig": float(np.mean([v > 1e-12 for v in tas_trig])) if tas_trig else None,
            "n_neg_trig": int(n_neg_t),
            "neg_rate_trig": neg_rate_t,
            "do_not_do_pass": dnd_pass,
            "quarter_n_active": int(len(q_tas)),
            "quarter_win_rate": float(np.mean([v > 0.0 for v in q_tas])) if q_tas else None,
            "cagr_med": _median_finite([r["cagr"] for r in rows]),
            "sharpe_med": _median_finite([r["sharpe"] for r in rows]),
            "max_dd_med": _median_finite([r["max_dd"] for r in rows]),
            "delta_cagr_bh_med": _median_finite([r["delta_cagr_vs_bh"] for r in rows]),
            "delta_sharpe_med": _median_finite([r["delta_sharpe_vs_ref"] for r in rows]),
            "delta_sharpe_bh_med": _median_finite([r["delta_sharpe_vs_bh"] for r in rows]),
            "delta_mdd_bh_med": _median_finite([r["delta_mdd_vs_bh"] for r in rows]),
            "delta_cagr_ref_med": _median_finite([r["delta_cagr_vs_ref"] for r in rows]),
            "delta_cagr_static_med": _median_finite([r["delta_cagr_vs_static"] for r in rows]),
            "delta_sharpe_static_med": _median_finite([r["delta_sharpe_vs_static"] for r in rows]),
            "time_in_market_mean": _mean_finite([r["time_in_market"] for r in rows]),
            "n_trades_tot": int(sum(int(r["n_trades"]) for r in rows)),
            "n_round_trips_tot": int(sum(int(r["n_round_trips"]) for r in rows)),
            "n_catchup_tot": int(sum(int(r["n_catchup_trades"]) for r in rows)),
            "total_cost_mean": _mean_finite([r["total_cost"] for r in rows]),
            "n_normal_reentries_tot": int(n_norm_tot),
            "n_fallback_reentries_tot": int(n_fb_tot),
            "fallback_reentry_ratio": float(n_fb_tot / tot_re) if tot_re > 0 else None,
        }
    return out


def _compute_hysteresis_ablation(sb_data: dict, main_ids: Sequence[str], strat_main: dict, strat_zero: dict) -> dict:
    """Compare 0.5-pt hysteresis (8.0/7.5, 9.0/8.5) vs 0.0-pt zero hysteresis (8.0/8.0, 9.0/9.0)."""
    calendar = sb_data["calendar"]
    flips_main = flips_zero = lamp_flips_main = lamp_flips_zero = red_flips_main = red_flips_zero = 0
    per_bucket_flips: Dict[str, dict] = {}

    for bid in main_ids:
        s = sb_data["series"][bid]
        fs = int(s["first_signal_idx"])
        adm = sb_data["admission"][bid]
        em = build_earn_mask(calendar, adm, first_signal_idx=fs, b_ret=s["b_ret"])
        fm = fz = lm = lz = rm = rz = 0
        prev_m = prev_z = None
        for i in range(fs, len(calendar)):
            sm, sz = s["states_main"][i], s["states_zero"][i]
            if sm:
                if em[i] and prev_m is not None and sm != prev_m:
                    fm += 1
                    if (sm in LAMP_STATES) != (prev_m in LAMP_STATES) or (sm == "CROWDED") != (prev_m == "CROWDED"):
                        lm += 1
                    if (sm == "CROWDED") != (prev_m == "CROWDED"):
                        rm += 1
                prev_m = sm
            if sz:
                if em[i] and prev_z is not None and sz != prev_z:
                    fz += 1
                    if (sz in LAMP_STATES) != (prev_z in LAMP_STATES) or (sz == "CROWDED") != (prev_z == "CROWDED"):
                        lz += 1
                    if (sz == "CROWDED") != (prev_z == "CROWDED"):
                        rz += 1
                prev_z = sz
        flips_main += fm
        flips_zero += fz
        lamp_flips_main += lm
        lamp_flips_zero += lz
        red_flips_main += rm
        red_flips_zero += rz
        per_bucket_flips[bid] = {
            "state_flips_main": fm,
            "state_flips_zero": fz,
            "lamp_red_flips_main": lm,
            "lamp_red_flips_zero": lz,
            "red_in_out_flips_main": rm,
            "red_in_out_flips_zero": rz,
        }

    strat_diffs: Dict[str, dict] = {}
    for strat in ALL_STRATEGIES:
        if strat in ("BH", "BH50"):
            continue
        sm = strat_main["summary"][strat]
        sz = strat_zero["summary"][strat]
        ta_mean_diff = None if (sm["timing_alpha_mean"] is None or sz["timing_alpha_mean"] is None) else float(sm["timing_alpha_mean"] - sz["timing_alpha_mean"])
        ta_tm_diff = None if (sm["timing_alpha_trig_med"] is None or sz["timing_alpha_trig_med"] is None) else float(sm["timing_alpha_trig_med"] - sz["timing_alpha_trig_med"])
        cost_diff = None if (sm["total_cost_mean"] is None or sz["total_cost_mean"] is None) else float(sm["total_cost_mean"] - sz["total_cost_mean"])
        strat_diffs[strat] = {
            "strategy": strat,
            "label_zh": STRATEGY_META[strat]["label_zh"],
            "n_trades_main": sm["n_trades_tot"],
            "n_trades_zero": sz["n_trades_tot"],
            "trade_diff": int(sm["n_trades_tot"] - sz["n_trades_tot"]),
            "total_cost_main": sm["total_cost_mean"],
            "total_cost_zero": sz["total_cost_mean"],
            "cost_diff": cost_diff,
            "timing_alpha_mean_main": sm["timing_alpha_mean"],
            "timing_alpha_mean_zero": sz["timing_alpha_mean"],
            "timing_alpha_mean_diff": ta_mean_diff,
            "timing_alpha_trig_med_main": sm["timing_alpha_trig_med"],
            "timing_alpha_trig_med_zero": sz["timing_alpha_trig_med"],
            "timing_alpha_trig_med_diff": ta_tm_diff,
            "win_rate_trig_main": sm["win_rate_trig"],
            "win_rate_trig_zero": sz["win_rate_trig"],
        }

    return {
        "total_state_flips_main": int(flips_main),
        "total_state_flips_zero": int(flips_zero),
        "total_lamp_red_flips_main": int(lamp_flips_main),
        "total_lamp_red_flips_zero": int(lamp_flips_zero),
        "total_red_in_out_flips_main": int(red_flips_main),
        "total_red_in_out_flips_zero": int(red_flips_zero),
        "per_bucket_flips": per_bucket_flips,
        "by_strategy": strat_diffs,
    }


def _compute_dvs_sensitivity(sb_data: dict) -> dict:
    """Sensitivity comparison between primary `S_dvs` and capped-equivalent `S_dvs_cap`."""
    per_b: Dict[str, dict] = {}
    corrs: List[float] = []
    max_diffs: List[float] = []
    mean_diffs: List[float] = []
    agrees: List[float] = []
    for bid, s in sb_data["series"].items():
        c1 = s["crowd"]
        c2 = s["crowd_dvs_cap"]
        ok = np.isfinite(c1) & np.isfinite(c2)
        if int(np.sum(ok)) < 5:
            continue
        v1, v2 = c1[ok], c2[ok]
        corr = float(np.corrcoef(v1, v2)[0, 1]) if np.std(v1) > 1e-12 and np.std(v2) > 1e-12 else 1.0
        adiff = np.abs(v1 - v2)
        mad = float(np.mean(adiff))
        mxd = float(np.max(adiff))
        idxs = np.flatnonzero(ok)
        agr = float(np.mean([s["states_main"][int(i)] == s["states_dvs_cap"][int(i)] for i in idxs]))
        per_b[bid] = {
            "n_days": int(len(idxs)),
            "corr": corr,
            "mean_abs_diff": mad,
            "max_abs_diff": mxd,
            "state_agreement": agr,
        }
        corrs.append(corr)
        mean_diffs.append(mad)
        max_diffs.append(mxd)
        agrees.append(agr)
    return {
        "n_baskets": int(len(per_b)),
        "corr_min": float(min(corrs)) if corrs else None,
        "corr_med": _median_finite(corrs),
        "mean_abs_diff_med": _median_finite(mean_diffs),
        "max_abs_diff_max": float(max(max_diffs)) if max_diffs else None,
        "state_agreement_min": float(min(agrees)) if agrees else None,
        "state_agreement_med": _median_finite(agrees),
        "per_basket": per_b,
    }


def _compute_dual_loo(
    full_per_basket: Mapping[str, Mapping[str, Mapping[str, Any]]],
    is_per_basket: Mapping[str, Mapping[str, Mapping[str, Any]]],
    oos_per_basket: Mapping[str, Mapping[str, Mapping[str, Any]]],
    main_ids: Sequence[str],
    candidates: Sequence[str],
    fixed_winner: str,
) -> dict:
    """Dual Leave-One-Out across MAIN_20: fixed-rule LOO + 19-bucket IS-reselect on held-out bucket."""
    active_ids = [b for b in main_ids if b in full_per_basket]

    # 1. Fixed-rule LOO (drop bucket b, compute mean & median of remaining 19)
    fixed_folds: List[dict] = []
    for drop_b in active_ids:
        rem = [b for b in active_ids if b != drop_b]
        s_rem = summarize_strategy_panel(full_per_basket, (fixed_winner,), basket_subset=rem)[fixed_winner]
        fixed_folds.append(
            {
                "dropped": drop_b,
                "timing_alpha_mean": s_rem["timing_alpha_mean"],
                "timing_alpha_med": s_rem["timing_alpha_med"],
                "timing_alpha_trig_med": s_rem["timing_alpha_trig_med"],
            }
        )
    fixed_all_pos = bool(
        fixed_folds
        and all(
            (f["timing_alpha_mean"] is not None and f["timing_alpha_mean"] > 0.0)
            and (f["timing_alpha_trig_med"] is not None and f["timing_alpha_trig_med"] > 0.0)
            for f in fixed_folds
        )
    )

    # 2. Reselect-19 LOO (select best on remaining 19 in IS, evaluate on held-out bucket b)
    reselect_folds: List[dict] = []
    held_full_tas: List[float] = []
    held_oos_tas: List[float] = []
    winner_counts: Dict[str, int] = defaultdict(int)

    subset19_all_pos = True
    for held_b in active_ids:
        train_ids = [b for b in active_ids if b != held_b and b in is_per_basket]
        s_is_19 = summarize_strategy_panel(is_per_basket, candidates, basket_subset=train_ids)
        pick = select_best_strategy_is(s_is_19, candidates)
        winner_counts[pick] += 1
        rem_full = summarize_strategy_panel(full_per_basket, (pick,), basket_subset=[b for b in active_ids if b != held_b])[pick]
        if not (rem_full["timing_alpha_mean"] is not None and rem_full["timing_alpha_mean"] > 0.0 and rem_full["timing_alpha_trig_med"] is not None and rem_full["timing_alpha_trig_med"] > 0.0):
            subset19_all_pos = False
        ta_full = full_per_basket[held_b][pick]["timing_alpha"]
        ta_oos = oos_per_basket[held_b][pick]["timing_alpha"] if held_b in oos_per_basket else None
        if ta_full is not None:
            held_full_tas.append(float(ta_full))
        if ta_oos is not None:
            held_oos_tas.append(float(ta_oos))
        reselect_folds.append(
            {
                "held_out": held_b,
                "n_is_active_baskets": int(len(train_ids)),
                "selected_on_19_is": pick,
                "held_full_timing_alpha": ta_full,
                "held_oos_timing_alpha": ta_oos,
            }
        )

    reselect_full_mean = _mean_finite(held_full_tas)
    reselect_full_med = _median_finite(held_full_tas)
    reselect_oos_mean = _mean_finite(held_oos_tas)
    reselect_oos_med = _median_finite(held_oos_tas)
    held_out_pos_cnt = int(sum(1 for v in held_full_tas if v > 1e-12))
    reselect_all_pos = bool(
        subset19_all_pos
        and held_full_tas
        and all(v > 1e-12 for v in held_full_tas)
    )

    return {
        "fixed_winner": fixed_winner,
        "fixed_loo": {
            "all_positive": fixed_all_pos,
            "min_mean": min((f["timing_alpha_mean"] for f in fixed_folds if f["timing_alpha_mean"] is not None), default=None),
            "min_trig_med": min((f["timing_alpha_trig_med"] for f in fixed_folds if f["timing_alpha_trig_med"] is not None), default=None),
            "folds": fixed_folds,
        },
        "reselect_loo": {
            "all_positive": reselect_all_pos,
            "subset_19_all_positive": bool(subset19_all_pos),
            "held_out_pos_count": held_out_pos_cnt,
            "held_out_total": int(len(held_full_tas)),
            "winner_counts": dict(winner_counts),
            "held_full_mean": reselect_full_mean,
            "held_full_med": reselect_full_med,
            "held_oos_mean": reselect_oos_mean,
            "held_oos_med": reselect_oos_med,
            "folds": reselect_folds,
        },
    }


def run_full_single_bucket_study(sb_data: dict) -> dict:
    """Execute the complete OWE-35 single-bucket turning-point & strategy study."""
    groups = sb_data["pool"]["groups"]
    main_ids = groups["MAIN_20"]
    narrow_ids = groups["NARROW_11"]
    semi_ids = groups["SEMI_5"]
    pit_ids = groups["PIT_ANCHORS"]

    # 1. Episode census across all 38 buckets (main & zero hysteresis)
    census: Dict[str, dict] = {}
    for bid, s in sb_data["series"].items():
        fs = int(s["first_signal_idx"])
        tp_m = detect_turning_points(s["states_main"], fs)
        tp_z = detect_turning_points(s["states_zero"], fs)
        dds = find_major_drawdowns(s["b_nav"], fs, dd_thresh=0.15, rebound_thresh=0.10)
        adm = sb_data["admission"][bid]
        n_adm = sum(1 for q in ADMISSION_QUARTERS if adm[q]["admitted"])
        n_vref = sum(1 for q in ADMISSION_QUARTERS if adm[q]["vol_only_ref"])
        n_unk = sum(1 for q in ADMISSION_QUARTERS if adm[q]["status"] == "UNKNOWN")
        census[bid] = {
            "basket_id": bid,
            "label_zh": s["meta"]["label_zh"],
            "group": s["meta"]["group"],
            "tier": s["meta"]["tier"],
            "pit_basis": s["meta"]["pit_basis"],
            "first_active_date": sb_data["calendar"][s["first_active_idx"]],
            "first_signal_date": sb_data["calendar"][fs],
            "admitted_quarters": int(n_adm),
            "vol_only_ref_quarters": int(n_vref),
            "unknown_quarters": int(n_unk),
            "top1_w_med": _median_finite(s["top1_w"][fs:].tolist()),
            "n_eff_med": _median_finite(s["n_eff"][fs:].tolist()),
            "n_15pct_dd": int(len(dds)),
            "tp_main_summary": tp_m["summary"],
            "tp_zero_summary": tp_z["summary"],
            "tp_main_counts": {k: len(v) for k, v in tp_m["events"].items()},
            "tp_main_ext_counts": {k: len(v) for k, v in tp_m["extended"].items()},
        }

    # 2. Turning-point panels strictly on MAIN_20
    tp_main = run_turning_point_panel(sb_data, main_ids, entry="t1open", state_key="states_main")
    tp_excl_born = run_turning_point_panel(
        sb_data, main_ids, entry="t1open", state_key="states_main", exclude_born_lit=True, include_extended=False
    )
    tp_t1close = run_turning_point_panel(
        sb_data, main_ids, entry="t1close", state_key="states_main", include_extended=False
    )
    tp_zero = run_turning_point_panel(
        sb_data, main_ids, entry="t1open", state_key="states_zero", include_extended=False
    )
    tp_is = run_turning_point_panel(
        sb_data, main_ids, entry="t1open", state_key="states_main", date_hi=IS_OOS_SPLIT_DATE, include_extended=False
    )
    tp_oos = run_turning_point_panel(
        sb_data, main_ids, entry="t1open", state_key="states_main", date_lo=IS_OOS_SPLIT_DATE, include_extended=False
    )

    # 3. Single-bucket strategy matrices on MAIN_20 (primary + ablations + IS/OOS)
    strat_main = run_strategy_matrix_for_group(sb_data, main_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main")
    strat_zero = run_strategy_matrix_for_group(sb_data, main_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_zero")
    strat_t1close = run_strategy_matrix_for_group(sb_data, main_ids, entry="t1close", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main")
    strat_cash0 = run_strategy_matrix_for_group(sb_data, main_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.0, state_key="states_main")
    strat_is = run_strategy_matrix_for_group(sb_data, main_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main", date_hi=IS_OOS_SPLIT_DATE)
    strat_oos = run_strategy_matrix_for_group(sb_data, main_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main", date_lo=IS_OOS_SPLIT_DATE)

    # 4. Pre-locked IS -> OOS winner selection & dual LOO & Rule Card
    is_best_sell = select_best_strategy_is(strat_is["summary"], SELL_REENTRY_STRATEGIES)
    is_best_add = select_best_strategy_is(strat_is["summary"], ADD_STRATEGIES)

    def _is_tiebreak(winner: str, cands: Sequence[str]) -> bool:
        wm = strat_is["summary"][winner]
        wk = (round(float(wm["timing_alpha_med"] or -1e9), 12), round(float(wm["delta_sharpe_med"] or -1e9), 12))
        return sum(
            1 for c in cands
            if (round(float(strat_is["summary"][c]["timing_alpha_med"] or -1e9), 12), round(float(strat_is["summary"][c]["delta_sharpe_med"] or -1e9), 12)) == wk
        ) > 1

    loo_sell = _compute_dual_loo(
        strat_main["per_basket"], strat_is["per_basket"], strat_oos["per_basket"],
        main_ids, SELL_REENTRY_STRATEGIES, is_best_sell,
    )
    loo_add = _compute_dual_loo(
        strat_main["per_basket"], strat_is["per_basket"], strat_oos["per_basket"],
        main_ids, ADD_STRATEGIES, is_best_add,
    )

    def _gate_for(strat: str, loo: dict, cands: Sequence[str]) -> dict:
        fs = strat_main["summary"][strat]
        os_ = strat_oos["summary"][strat]
        gate = evaluate_rule_card_gate(
            oos_all_med=os_["timing_alpha_med"],
            oos_trig_med=os_["timing_alpha_trig_med"],
            full_n_triggered=fs["n_triggered"],
            full_all_mean=fs["timing_alpha_mean"],
            full_trig_med=fs["timing_alpha_trig_med"],
            full_trig_win_rate=fs["win_rate_trig"],
            full_trig_neg_rate=fs["neg_rate_trig"],
            loo_fixed_all_pos=loo["fixed_loo"]["all_positive"],
            loo_reselect_all_pos=loo["reselect_loo"]["all_positive"],
        )
        return {
            "strategy": strat,
            "label_zh": STRATEGY_META[strat]["label_zh"],
            "selected_by_tiebreak": _is_tiebreak(strat, cands),
            "is_summary": strat_is["summary"][strat],
            "oos_summary": os_,
            "full_summary": fs,
            "gate": gate,
        }

    sell_card = _gate_for(is_best_sell, loo_sell, SELL_REENTRY_STRATEGIES)
    add_card = _gate_for(is_best_add, loo_add, ADD_STRATEGIES)

    # Actual simulated drawdown coverage of IS-selected sell strategy in [p-20, p+10]
    dd_tot_s = dd_low_exp = dd_fresh_trim = 0
    for bid in main_ids:
        s = sb_data["series"][bid]
        fs = int(s["first_signal_idx"])
        em = build_earn_mask(sb_data["calendar"], sb_data["admission"][bid], first_signal_idx=fs, b_ret=s["b_ret"])
        tinfo = build_strategy_target_series(is_best_sell, s["states_main"], fs)
        sim_s = simulate_admitted_segments(
            s["b_ret"], s["b_on"], tinfo["target_w"], em,
            entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=tinfo["init_w"],
        )
        low_days = {int(idx) for idx, aw in zip(sim_s["step_indices"].tolist(), sim_s["step_w_active"].tolist()) if aw < 1.0 - 1e-9}
        trim_days = {int(tr["exec_idx"]) for tr in sim_s["trades"] if (not tr["is_catchup"]) and tr["to_w"] < tr["from_w"] - 1e-12}
        for ep in find_major_drawdowns(s["b_nav"], fs, dd_thresh=0.15, rebound_thresh=0.10):
            p = ep["peak_idx"]
            if not em[p]:
                continue
            dd_tot_s += 1
            lo_w, hi_w = max(fs, p - 20), min(len(em) - 1, p + 10)
            if any(lo_w <= d_i <= hi_w for d_i in low_days):
                dd_low_exp += 1
            if any(lo_w <= d_i <= hi_w for d_i in trim_days):
                dd_fresh_trim += 1
    sell_card["actual_dd15_covered"] = {
        "n_dd_low_exposure_in_window": int(dd_low_exp),
        "n_dd_fresh_trim_exec_in_window": int(dd_fresh_trim),
        "n_drawdowns": int(dd_tot_s),
    }

    counter_cards: Dict[str, dict] = {}
    for xk in STATIC_COUNTER_STRATEGIES:
        fs = strat_main["summary"][xk]
        os_ = strat_oos["summary"][xk]
        gate = evaluate_rule_card_gate(
            oos_all_med=os_["timing_alpha_med"],
            oos_trig_med=os_["timing_alpha_trig_med"],
            full_n_triggered=fs["n_triggered"],
            full_all_mean=fs["timing_alpha_mean"],
            full_trig_med=fs["timing_alpha_trig_med"],
            full_trig_win_rate=fs["win_rate_trig"],
            full_trig_neg_rate=fs["neg_rate_trig"],
            loo_fixed_all_pos=False,
            loo_reselect_all_pos=False,
        )
        counter_cards[xk] = {
            "strategy": xk,
            "label_zh": STRATEGY_META[xk]["label_zh"],
            "full_summary": fs,
            "oos_summary": os_,
            "gate": gate,
        }

    rule_card = {
        "sell_reentry": sell_card,
        "add_left": add_card,
        "static_counters": counter_cards,
        "is_split_date": IS_OOS_SPLIT_DATE,
        "n_is_active_baskets": int(strat_is["n_baskets_active"]),
        "n_oos_active_baskets": int(strat_oos["n_baskets_active"]),
    }

    # 5. Reference groups (STRICTLY separate from MAIN_20 statistics!)
    ref_narrow_formal = run_strategy_matrix_for_group(sb_data, narrow_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main", use_vol_only_ref=False)
    ref_narrow_vol = run_strategy_matrix_for_group(sb_data, narrow_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main", use_vol_only_ref=True)
    ref_semi_formal = run_strategy_matrix_for_group(sb_data, semi_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main", use_vol_only_ref=False)
    ref_semi_vol = run_strategy_matrix_for_group(sb_data, semi_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main", use_vol_only_ref=True)
    ref_pit_main = run_strategy_matrix_for_group(sb_data, pit_ids, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, state_key="states_main")

    # SOX vs l1_semiconductor overlap alignment comparison
    sox_s = sb_data["series"]["SOX"]
    l1_s = sb_data["series"]["l1_semiconductor"]
    ov_mask = np.isfinite(sox_s["crowd"]) & np.isfinite(l1_s["crowd"])
    ov_idx = np.flatnonzero(ov_mask)
    sox_vs_l1 = {
        "overlap_days": int(len(ov_idx)),
        "overlap_start": sb_data["calendar"][int(ov_idx[0])] if len(ov_idx) else None,
        "overlap_end": sb_data["calendar"][int(ov_idx[-1])] if len(ov_idx) else None,
        "crowd_corr": float(np.corrcoef(sox_s["crowd"][ov_mask], l1_s["crowd"][ov_mask])[0, 1]) if len(ov_idx) >= 5 else None,
        "ret_corr": float(np.corrcoef(sox_s["b_ret"][ov_mask], l1_s["b_ret"][ov_mask])[0, 1]) if len(ov_idx) >= 5 else None,
        "state_agreement": float(np.mean([sox_s["states_main"][int(i)] == l1_s["states_main"][int(i)] for i in ov_idx])) if len(ov_idx) else None,
    }

    hyst_ablation = _compute_hysteresis_ablation(sb_data, main_ids, strat_main, strat_zero)
    dvs_sens = _compute_dvs_sensitivity(sb_data)

    # Admission overview counts
    admission_summary = {}
    for grp_name, ids in groups.items():
        n_adm_bq = sum(
            1 for bid in ids for q in ADMISSION_QUARTERS if sb_data["admission"][bid][q]["admitted"]
        )
        n_vref_bq = sum(
            1 for bid in ids for q in ADMISSION_QUARTERS if sb_data["admission"][bid][q]["vol_only_ref"]
        )
        n_unk_bq = sum(
            1 for bid in ids for q in ADMISSION_QUARTERS if sb_data["admission"][bid][q]["status"] == "UNKNOWN"
        )
        admission_summary[grp_name] = {
            "n_baskets": int(len(ids)),
            "total_bucket_quarters": int(len(ids) * len(ADMISSION_QUARTERS)),
            "admitted_bucket_quarters": int(n_adm_bq),
            "vol_only_ref_bucket_quarters": int(n_vref_bq),
            "unknown_bucket_quarters": int(n_unk_bq),
        }

    return {
        "as_of": sb_data["as_of"],
        "calendar_start": sb_data["calendar"][0],
        "n_days": sb_data["n_days"],
        "admission_quarters": list(ADMISSION_QUARTERS),
        "admission_summary": admission_summary,
        "admission_by_basket": sb_data["admission"],
        "census": census,
        "turning_points": {
            "main": tp_main,
            "excl_born_lit": tp_excl_born,
            "t1close": tp_t1close,
            "zero_hyst": tp_zero,
            "is": tp_is,
            "oos": tp_oos,
        },
        "strategies": {
            "main": strat_main,
            "zero_hyst": strat_zero,
            "t1close": strat_t1close,
            "cash0": strat_cash0,
            "is": strat_is,
            "oos": strat_oos,
        },
        "hyst_ablation": hyst_ablation,
        "loo": {"sell_reentry": loo_sell, "add_left": loo_add},
        "rule_card": rule_card,
        "reference": {
            "narrow_formal": ref_narrow_formal,
            "narrow_vol_ref": ref_narrow_vol,
            "semi_formal": ref_semi_formal,
            "semi_vol_ref": ref_semi_vol,
            "pit_anchors": ref_pit_main,
            "sox_vs_l1_semiconductor": sox_vs_l1,
        },
        "dvs_sensitivity": dvs_sens,
        "ttm_audit": sb_data["ttm_audit"],
        "data_hygiene": {
            "n_mcap_dropped": int(sb_data["n_mcap_dropped"]),
            "n_bad_open_rows": int(sb_data["n_bad_open_rows"]),
            "pit_basis_theme_36": "backfill_approximate",
            "price_adjustment_note": "split-adjusted prices only; cash dividends excluded",
        },
    }


STATE_TO_INT: Dict[str, int] = {
    "": 0,
    "COLD": 1,
    "LOW_MILD": 2,
    "PULLBACK_HIGHVOL": 3,
    "NEUTRAL": 4,
    "WARM": 5,
    "CROWDED": 6,
}
INT_TO_STATE: Dict[int, str] = {v: k for k, v in STATE_TO_INT.items()}


def save_study_artifacts(
    sb_data: dict,
    study: dict,
    out_dir: Any,
    *,
    code_version_str: str = "",
) -> Tuple[Any, Any]:
    """Write strict-JSON `result.json` (allow_nan=False) and compressed `export.npz`."""
    import hashlib
    import json
    from pathlib import Path

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # Compact pool snapshot for result.json
    pool_out = {
        "manifest_as_of": sb_data["pool"]["manifest_as_of"],
        "groups": sb_data["pool"]["groups"],
        "baskets": {
            bid: {
                "basket_id": b["basket_id"],
                "label_zh": b["label_zh"],
                "tier": b["tier"],
                "group": b["group"],
                "expected_count": b["expected_count"],
                "members": b["members"],
                "members_sha256": b["members_sha256"],
                "pit_basis": b["pit_basis"],
            }
            for bid, b in sb_data["pool"]["baskets"].items()
        },
        "pit_anchors": {
            code: {
                "basket_id": p["basket_id"],
                "label_zh": p["label_zh"],
                "tier": p["tier"],
                "group": p["group"],
                "fdh_period_count": p["fdh_period_count"],
                "first_disclosure_date": p["first_disclosure_date"],
                "weekly_pit_start": p["weekly_pit_start"],
                "n_snapshots": len(p["snapshots"]),
                "pit_basis": p["pit_basis"],
            }
            for code, p in sb_data["pool"]["pit_anchors"].items()
        },
        "dual_map": sb_data["pool"]["dual_map"],
    }

    payload = {k: v for k, v in study.items() if not k.startswith("_")}
    payload["code_version"] = code_version_str
    payload["pool"] = pool_out

    res_json_str = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    res_path = out_path / "result.json"
    res_path.write_text(res_json_str, encoding="utf-8")

    # Build export.npz arrays
    npz_dict: Dict[str, Any] = {
        "calendar": np.asarray(sb_data["calendar"], dtype=str),
        "qqq_ret": np.asarray(sb_data["qqq_ret"], dtype=np.float64),
        "spy_ret": np.asarray(sb_data["spy_ret"], dtype=np.float64),
        "result_json_sha256": np.asarray(hashlib.sha256(res_json_str.encode("utf-8")).hexdigest()),
    }
    for bid, s in sb_data["series"].items():
        npz_dict[f"{bid}__b_ret"] = np.asarray(s["b_ret"], dtype=np.float64)
        npz_dict[f"{bid}__b_on"] = np.asarray(s["b_on"], dtype=np.float64)
        npz_dict[f"{bid}__b_nav"] = np.asarray(s["b_nav"], dtype=np.float64)
        npz_dict[f"{bid}__trn_1d"] = np.asarray(s["trn_1d"], dtype=np.float64)
        npz_dict[f"{bid}__sp_1d"] = np.asarray(s["sp_1d"], dtype=np.float64)
        npz_dict[f"{bid}__dvs_1d"] = np.asarray(s["dvs_1d"], dtype=np.float64)
        npz_dict[f"{bid}__dvs_cap_1d"] = np.asarray(s["dvs_cap_1d"], dtype=np.float64)
        npz_dict[f"{bid}__dd60"] = np.asarray(s["dd60"], dtype=np.float64)
        npz_dict[f"{bid}__dd_gate"] = np.asarray(s["dd_gate"], dtype=np.float64)
        npz_dict[f"{bid}__crowd"] = np.asarray(s["crowd"], dtype=np.float64)
        npz_dict[f"{bid}__crowd_dvs_cap"] = np.asarray(s["crowd_dvs_cap"], dtype=np.float64)
        npz_dict[f"{bid}__d_vol"] = np.asarray(s["d_vol"], dtype=np.float64)
        npz_dict[f"{bid}__states_main"] = np.asarray([STATE_TO_INT[x] for x in s["states_main"]], dtype=np.int8)
        npz_dict[f"{bid}__states_zero"] = np.asarray([STATE_TO_INT[x] for x in s["states_zero"]], dtype=np.int8)
        npz_dict[f"{bid}__first_active_idx"] = np.asarray(int(s["first_active_idx"]), dtype=np.int64)
        npz_dict[f"{bid}__first_signal_idx"] = np.asarray(int(s["first_signal_idx"]), dtype=np.int64)
        npz_dict[f"{bid}__rebal_weights_json"] = np.asarray(
            json.dumps(s["rebal_weights"], sort_keys=True, allow_nan=False)
        )
        npz_dict[f"{bid}__rebal_n_elig_json"] = np.asarray(
            json.dumps(s["rebal_n_elig"], sort_keys=True, allow_nan=False)
        )

    npz_path = out_path / "export.npz"
    np.savez_compressed(npz_path, **npz_dict)
    return res_path, npz_path
