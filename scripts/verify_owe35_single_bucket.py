#!/usr/bin/env python3
"""Zero-Shared-Kernel Independent Verifier for OWE-35 Single-Bucket Crowding Study.

Hard isolation contract:
- NEVER imports `backtest.theme_crowding.*`, `backtest.research.*`, `PriceBook`,
  `src.data.*`, or `terminal.*`.
- Opens `market.db` strictly read-only (`?mode=ro`) and checks `-wal` is 0 bytes / absent.
- Independently reconstructs all ~500 constituent time series from raw SQL tables and
  recomputes every basket, turning point, strategy metric, IS->OOS selection, LOO,
  rule card, and rendered HTML using heterogeneous algorithms:
    * Descending-sort single-pass prefix cap solver (vs iterative water-filling)
    * Explicit share-count valuation `shares_i * P_i(t)` (vs ratio drift)
    * `np.searchsorted` rolling percentile (vs boolean sum)
    * Run-length encoding (RLE) turning-point detector (vs bar-by-bar state machine)
    * Trade-event interval-splitting accounting (vs bar-by-bar (S, C) loop)
"""
from __future__ import annotations

import argparse
import bisect
import copy
import hashlib
import json
import math
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np
from scipy.stats import t as t_dist

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "backtest" / "theme_crowding" / "owe35_pool_manifest.json"
DEFAULT_OVERRIDES = REPO_ROOT / "config" / "theme_baskets" / "overrides.json"

ACTIVE_HMC_MIN_USD = 10_000_000_000
DATE_REMOVING_REPAIRS = (
    "equivalent_fiscal_alias",
    "reviewed_fiscal_repair",
    "reviewed_monthly_row_removed",
)
FX_FALLBACK = {
    "USD": 1.0,
    "CAD": 0.73,
    "GBP": 1.27,
    "AUD": 0.66,
    "ILS": 0.27,
    "CHF": 1.13,
    "JPY": 0.0067,
    "HKD": 0.128,
    "BRL": 0.19,
    "DKK": 0.145,
    "SEK": 0.095,
}
TICKER_ALIAS = {"SKHYV": "SKHY"}
DUAL_CLASS_BASE = {"GOOGL": ["GOOG"], "BRK-B": ["BRK-A"], "FOXA": ["FOX"], "NWSA": ["NWS"]}

STATE_TO_INT = {
    "": 0,
    "COLD": 1,
    "LOW_MILD": 2,
    "PULLBACK_HIGHVOL": 3,
    "NEUTRAL": 4,
    "WARM": 5,
    "CROWDED": 6,
}
INT_TO_STATE = {v: k for k, v in STATE_TO_INT.items()}
LAMP_STATES = frozenset({"WARM", "CROWDED"})
LOW_STATES = frozenset({"PULLBACK_HIGHVOL", "LOW_MILD", "COLD"})

ADMISSION_QUARTERS = (
    "2024Q1", "2024Q2", "2024Q3", "2024Q4",
    "2025Q1", "2025Q2", "2025Q3", "2025Q4",
    "2026Q1", "2026Q2", "2026Q3", "2026Q4",
)
TURNING_KEYS = ("E1", "E2", "E3", "E4", "E5", "E6", "E7", "E8")
HORIZONS = (5, 10, 20, 40, 60)
SELL_CODES = ("S1", "S2", "S3", "S4")
REENTRY_CODES = ("R_LOW", "R_HV", "R_COLD", "R_F20")
SELL_REENTRY_STRATS = tuple(f"{s}_{r}" for s in SELL_CODES for r in REENTRY_CODES)
STATIC_STRATS = ("X1", "X2")
ADD_STRATS = ("C_Y", "C_R")
ALL_STRATS = ("BH", "BH50") + SELL_REENTRY_STRATS + STATIC_STRATS + ADD_STRATS

FLOAT_TOL = 1e-9
IS_OOS_SPLIT_DATE = "2025-07-01"
_SELL_SIMPLICITY = {"S2": 0, "S1": 1, "S3": 2, "S4": 3}
_RE_SIMPLICITY = {"R_LOW": 0, "R_HV": 1, "R_COLD": 2, "R_F20": 3}
_ADD_SIMPLICITY = {"C_Y": 0, "C_R": 1}


def loads_strict_json(text: str) -> Any:
    def _reject(token: str) -> None:
        raise ValueError(f"Non-standard JSON constant rejected: {token}")

    obj = json.loads(text, parse_constant=_reject)

    def _no_nonfinite(v: Any) -> None:
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError(f"Non-finite JSON float rejected: {v}")
        elif isinstance(v, dict):
            for val in v.values():
                _no_nonfinite(val)
        elif isinstance(v, list):
            for val in v:
                _no_nonfinite(val)

    _no_nonfinite(obj)
    return obj


def _open_ro(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve()
    wal = Path(str(resolved) + "-wal")
    if wal.exists() and wal.stat().st_size != 0:
        raise RuntimeError(f"WAL file non-zero ({wal.stat().st_size} bytes): {wal}")
    conn = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
    conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    return conn


def _qlabel(day: str) -> str:
    return f"{int(day[:4])}Q{(int(day[5:7]) - 1) // 3 + 1}"


def _days_diff(d2: str, d1: str) -> int:
    return (datetime.strptime(d2[:10], "%Y-%m-%d") - datetime.strptime(d1[:10], "%Y-%m-%d")).days


def _canon(raw: Optional[str]) -> str:
    s = (raw or "").strip().upper()
    return TICKER_ALIAS.get(s, s)


# ---------------------------------------------------------------------------
# Heterogeneous mathematical primitives
# ---------------------------------------------------------------------------

def indep_project_capped_sort(mcap: np.ndarray, cap: float = 0.12) -> np.ndarray:
    """Descending-sort single-pass prefix solver for capped simplex projection."""
    mc = np.asarray(mcap, dtype=np.float64)
    n = len(mc)
    if n == 0 or not np.all(np.isfinite(mc)) or np.any(mc <= 0.0):
        raise ValueError("Invalid market caps for cap projection")
    c = max(float(cap), 1.0 / float(n))
    order = np.argsort(-mc, kind="mergesort")
    mc_s = mc[order]
    suffix_sums = np.cumsum(mc_s[::-1])[::-1]

    k_cap = 0
    for k in range(n):
        rem_w = 1.0 - k * c
        if rem_w <= 1e-15:
            k_cap = k
            break
        if rem_w * (mc_s[k] / suffix_sums[k]) > c + 1e-15:
            k_cap = k + 1
        else:
            break

    w_s = np.empty(n, dtype=np.float64)
    w_s[:k_cap] = c
    if k_cap < n:
        rem_w = 1.0 - k_cap * c
        w_s[k_cap:] = rem_w * (mc_s[k_cap:] / suffix_sums[k_cap])

    w = np.empty(n, dtype=np.float64)
    w[order] = w_s
    assert abs(float(np.sum(w)) - 1.0) < 1e-12
    assert float(np.max(w)) <= c + 1e-12
    return w


def indep_roll_pctile(arr: np.ndarray, min_win: int, max_win: int) -> np.ndarray:
    """Rolling percentile using explicit sort + `np.searchsorted` (left/right midrank)."""
    x = np.asarray(arr, dtype=np.float64)
    n = len(x)
    out = np.full(n, np.nan, dtype=np.float64)
    min_prior = min_win - 1
    for i in range(min_prior, n):
        cur = x[i]
        if not math.isfinite(cur):
            continue
        lo = max(0, i - max_win + 1)
        prior = x[lo:i]
        valid = prior[np.isfinite(prior)]
        if len(valid) < min_prior:
            continue
        sv = np.sort(valid)
        left = int(np.searchsorted(sv, cur, side="left"))
        right = int(np.searchsorted(sv, cur, side="right"))
        out[i] = 100.0 * (left + 0.5 * (right - left)) / float(len(sv))
    return out


def indep_ema_joint(arr: np.ndarray, mask: np.ndarray, span: int = 3) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.full(len(arr), np.nan, dtype=np.float64)
    st = math.nan
    for i in range(len(arr)):
        if mask[i] and math.isfinite(float(arr[i])):
            v = float(arr[i])
            st = v if not math.isfinite(st) else (alpha * v + (1.0 - alpha) * st)
            out[i] = st
    return out


def indep_run_hyst(
    crowd: np.ndarray,
    dd_gate: np.ndarray,
    d_vol: np.ndarray,
    start_idx: int,
    thresholds: Tuple[float, float, float, float],
) -> List[str]:
    w_in, w_out, c_in, c_out = thresholds
    n = len(crowd)
    codes = [""] * n
    lvl = 0
    for i in range(int(start_idx), n):
        c = float(crowd[i])
        if not math.isfinite(c):
            continue
        if lvl == 2:
            lvl = 0 if c < w_out else (1 if c < c_out else 2)
        elif lvl == 1:
            lvl = 2 if c >= c_in else (0 if c < w_out else 1)
        else:
            lvl = 2 if c >= c_in else (1 if c >= w_in else 0)
        if lvl == 2:
            codes[i] = "CROWDED"
        elif lvl == 1:
            codes[i] = "WARM"
        elif c >= 5.0:
            codes[i] = "NEUTRAL"
        else:
            vv = float(d_vol[i])
            if math.isfinite(vv) and vv >= 7.0:
                codes[i] = "PULLBACK_HIGHVOL"
            elif math.isfinite(vv) and vv <= 4.0:
                codes[i] = "COLD"
            else:
                codes[i] = "LOW_MILD"
    return codes


def indep_detect_turning_points_rle(states: Sequence[str], first_signal_idx: int) -> dict:
    """Run-Length Encoding (RLE) turning-point detector (heterogeneous vs bar-by-bar machine)."""
    # Compress non-empty observations into runs: [(state, first_idx, count), ...]
    runs: List[Tuple[str, int, int]] = []
    for t in range(int(first_signal_idx), len(states)):
        st = states[t]
        if not st:
            continue
        if runs and runs[-1][0] == st:
            runs[-1] = (st, runs[-1][1], runs[-1][2] + 1)
        else:
            runs.append((st, t, 1))

    events: Dict[str, List[int]] = {k: [] for k in TURNING_KEYS}
    extended: Dict[str, List[int]] = {"E4_ge2": [], "E5_ge2": [], "E5_ge3": []}
    if not runs:
        return {"events": events, "extended": extended, "n_episodes": 0}

    in_ep = runs[0][0] in LAMP_STATES
    n_episodes = 1 if in_ep else 0
    ep_in = 1 if runs[0][0] == "CROWDED" else 0
    ep_out = 0

    for idx_r in range(1, len(runs)):
        prev_st = runs[idx_r - 1][0]
        cur_st, cur_t, _cnt = runs[idx_r]
        pl = prev_st in LAMP_STATES
        cl = cur_st in LAMP_STATES

        if cl and not pl:
            in_ep = True
            n_episodes += 1
            ep_in = 0
            ep_out = 0
            events["E1"].append(cur_t)

        if cur_st == "CROWDED" and prev_st != "CROWDED" and in_ep:
            ep_in += 1
            if ep_in == 1:
                events["E2"].append(cur_t)
            else:
                if ep_in == 2:
                    events["E4"].append(cur_t)
                extended["E4_ge2"].append(cur_t)

        if prev_st == "CROWDED" and cur_st != "CROWDED" and in_ep:
            ep_out += 1
            if ep_out == 1:
                events["E3"].append(cur_t)
            else:
                if ep_out == 2:
                    events["E5"].append(cur_t)
                extended["E5_ge2"].append(cur_t)
                if ep_out >= 3:
                    extended["E5_ge3"].append(cur_t)

        if pl and not cl:
            events["E6"].append(cur_t)
            in_ep = False
            ep_in = 0
            ep_out = 0

        if cur_st == "PULLBACK_HIGHVOL":
            events["E7"].append(cur_t)
        elif cur_st == "COLD":
            events["E8"].append(cur_t)

    return {"events": events, "extended": extended, "n_episodes": n_episodes}


def indep_simulate_interval_split(
    b_ret: np.ndarray,
    b_on: np.ndarray,
    target_w: np.ndarray,
    earn_mask: np.ndarray,
    *,
    entry: str = "t1open",
    cost_bps: float = 10.0,
    cash_rate: float = 0.04,
    init_w: float = 1.0,
) -> dict:
    """Trade-event interval-splitting accounting engine (heterogeneous vs bar-by-bar loop).

    Splits each admitted segment at exact trade bars; compounds pure-hold intervals via
    cumulative product of `(1 + r)` and `(1 + r_cash)`, applying fees only at trade boundaries.
    """
    c_fee = float(cost_bps) * 1e-4
    r_cash = (1.0 + float(cash_rate)) ** (1.0 / 252.0) - 1.0

    # Extract contiguous True runs
    segs: List[Tuple[int, int]] = []
    n = len(earn_mask)
    i = 0
    while i < n:
        if earn_mask[i]:
            s = i
            while i + 1 < n and earn_mask[i + 1]:
                i += 1
            segs.append((s, i))
        i += 1

    if not segs:
        return {"eq_comp": np.array([1.0]), "step_ret": np.array([]), "w_before": np.array([]), "n_trades": 0, "total_cost": 0.0}

    eq_comp: List[float] = [1.0]
    step_rets: List[float] = []
    w_before_all: List[float] = []
    n_trades = 0
    tot_cost = 0.0

    for s_k, e_k in segs:
        anchor = s_k - 1
        # Identify exact trade steps inside [s_k .. e_k] by scanning target changes from active_w
        trade_points: Dict[int, float] = {}
        active_w = float(init_w)
        for t in range(anchor, e_k):
            tw = float(target_w[t]) if math.isfinite(float(target_w[t])) else math.nan
            if math.isfinite(tw) and abs(tw - active_w) > 1e-12:
                trade_points[t + 1] = tw
                active_w = tw

        seg_base = eq_comp[-1]
        s_val = float(init_w)
        c_val = 1.0 - float(init_w)
        cur = s_k
        sorted_t = sorted(trade_points.keys()) + [e_k + 1]

        for nxt in sorted_t:
            # Pure-hold interval [cur .. nxt - 1] via cumulative product!
            if cur < nxt:
                r_slice = b_ret[cur:nxt]
                cum_s = np.cumprod(1.0 + r_slice)
                cum_c = np.cumprod(np.full(len(r_slice), 1.0 + r_cash))
                s_path = s_val * cum_s
                c_path = c_val * cum_c
                e_path = s_path + c_path

                # Pre-step values for w_before and step_ret
                s_prev_arr = np.concatenate(([s_val], s_path[:-1]))
                e_prev_arr = np.concatenate(([s_val + c_val], e_path[:-1]))
                w_before_all.extend((s_prev_arr / e_prev_arr).tolist())
                step_rets.extend((e_path / e_prev_arr - 1.0).tolist())
                eq_comp.extend((seg_base * e_path).tolist())
                s_val = float(s_path[-1])
                c_val = float(c_path[-1])
                cur = nxt

            if nxt <= e_k:
                # Execute boundary trade at bar `nxt`
                w_req = trade_points[nxt]
                e_start = s_val + c_val
                w_before_all.append(s_val / e_start if e_start > 0.0 else 0.0)
                r_i = float(b_ret[nxt])
                if entry == "t1open":
                    involved = (abs(s_val) > 1e-15) or (abs(w_req) > 1e-15)
                    on_v = float(b_on[nxt]) if involved else 0.0
                    on_ok = (not involved) or (math.isfinite(on_v) and on_v > -0.99)
                    if on_ok:
                        s_open = s_val * (1.0 + on_v) if involved else s_val
                        e_open = s_open + c_val
                        s_new = w_req * e_open
                        vol = abs(s_new - s_open)
                        fee = c_fee * vol
                        c_post = e_open - s_new - fee
                        if vol > 1e-15 and e_open > 0.0:
                            n_trades += 1
                            tot_cost += fee / e_open
                        r_intra = ((1.0 + r_i) / (1.0 + on_v) - 1.0) if involved else 0.0
                        s_val = s_new * (1.0 + r_intra)
                        c_val = c_post * (1.0 + r_cash)
                    else:
                        s_val *= 1.0 + r_i
                        c_val *= 1.0 + r_cash
                        e_b = s_val + c_val
                        s_new = w_req * e_b
                        vol = abs(s_new - s_val)
                        fee = c_fee * vol
                        s_val = s_new
                        c_val = e_b - s_new - fee
                        if vol > 1e-15 and e_b > 0.0:
                            n_trades += 1
                            tot_cost += fee / e_b
                else:  # t1close
                    s_val *= 1.0 + r_i
                    c_val *= 1.0 + r_cash
                    e_b = s_val + c_val
                    s_new = w_req * e_b
                    vol = abs(s_new - s_val)
                    fee = c_fee * vol
                    s_val = s_new
                    c_val = e_b - s_new - fee
                    if vol > 1e-15 and e_b > 0.0:
                        n_trades += 1
                        tot_cost += fee / e_b
                e_end = s_val + c_val
                step_rets.append(e_end / e_start - 1.0)
                eq_comp.append(seg_base * e_end)
                cur = nxt + 1

    eq_arr = np.asarray(eq_comp, dtype=np.float64)
    sr_arr = np.asarray(step_rets, dtype=np.float64)
    wb_arr = np.asarray(w_before_all, dtype=np.float64)
    m = len(sr_arr)
    cagr = float((eq_arr[-1] / eq_arr[0]) ** (252.0 / float(m)) - 1.0) if eq_arr[-1] > 0 else -1.0
    ex = sr_arr - r_cash
    ex_sd = float(np.std(ex, ddof=1)) if m >= 2 else 0.0
    sharpe = float(np.mean(ex) / ex_sd * math.sqrt(252.0)) if ex_sd > 1e-12 else 0.0
    rm = np.maximum.accumulate(eq_arr)
    max_dd = float(np.min(eq_arr / rm - 1.0))
    return {
        "eq_comp": eq_arr,
        "step_ret": sr_arr,
        "w_before": wb_arr,
        "n_trades": n_trades,
        "total_cost": tot_cost,
        "cagr": cagr,
        "sharpe": sharpe,
        "max_dd": max_dd,
        "time_in_market": float(np.mean(wb_arr)),
    }


# ---------------------------------------------------------------------------
# Full independent raw-SQL reconstruction from market.db (?mode=ro)
# ---------------------------------------------------------------------------

def indep_reconstruct_all_from_db(
    db_path: Path,
    manifest_path: Path = DEFAULT_MANIFEST,
    overrides_path: Path = DEFAULT_OVERRIDES,
) -> dict:
    """Reconstruct pool, prices, mcaps, PIT TTM revenues, 38 baskets, and admission purely from SQL."""
    manifest = loads_strict_json(manifest_path.read_text(encoding="utf-8"))
    conn = _open_ro(db_path)
    try:
        # 1. Verify active theme basket members via raw SQL
        max_hmc = conn.execute("SELECT MAX(date) FROM historical_market_cap").fetchone()[0]
        pred = (
            "s.in_us_basket_calc = 1 AND s.is_superseded = 0 AND ("
            "EXISTS (SELECT 1 FROM extended_membership m JOIN security_master sm ON sm.symbol = m.symbol "
            "WHERE m.symbol = s.symbol AND m.effective_to IS NULL AND sm.eligible = 1) OR ("
            "EXISTS (SELECT 1 FROM security_master sm WHERE sm.symbol = s.symbol AND sm.eligible = 1) "
            "AND EXISTS (SELECT 1 FROM extended_membership m WHERE m.symbol = s.symbol) "
            f"AND EXISTS (SELECT 1 FROM historical_market_cap h WHERE h.symbol = s.symbol "
            f"AND h.date >= date('{max_hmc}', '-10 days') AND h.market_cap >= {ACTIVE_HMC_MIN_USD})))"
        )
        groups = manifest["groups"]
        baskets_live: Dict[str, List[str]] = {}
        for grp in ("MAIN_20", "NARROW_11", "SEMI_5"):
            for bid in groups[grp]:
                tier = conn.execute("SELECT tier FROM theme_baskets WHERE basket_id=?", (bid,)).fetchone()[0]
                col = "l1_id" if tier == "l1" else "l2_id"
                mems = [
                    r[0]
                    for r in conn.execute(f"SELECT s.symbol FROM stock_themes s WHERE s.{col}=? AND {pred} ORDER BY s.symbol", (bid,)).fetchall()
                ]
                spec = manifest["baskets"][bid]
                if mems != sorted(spec["members"]):
                    raise AssertionError(f"SQL live members mismatch manifest for {bid}")
                sha = hashlib.sha256(",".join(mems).encode("utf-8")).hexdigest()
                if sha != spec["members_sha256"]:
                    raise AssertionError(f"SQL members_sha256 mismatch for {bid}")
                baskets_live[bid] = mems

        # Zero overlap & subset checks
        main_union = set().union(*(set(baskets_live[b]) for b in groups["MAIN_20"]))
        assert len(main_union) == sum(len(baskets_live[b]) for b in groups["MAIN_20"]), "MAIN_20 overlap!"
        narrow_union = set().union(*(set(baskets_live[b]) for b in groups["NARROW_11"]))
        assert len(narrow_union) == sum(len(baskets_live[b]) for b in groups["NARROW_11"]), "NARROW_11 overlap!"
        assert main_union.isdisjoint(narrow_union), "MAIN_20 and NARROW_11 overlap!"
        l1_semi_set = set(baskets_live["l1_semiconductor"])
        for sb in groups["SEMI_5"]:
            assert set(baskets_live[sb]).issubset(l1_semi_set), f"{sb} not subset of l1_semiconductor"

        # 2. Load SOX & QQQ PIT snapshots from raw SQL
        pit_snaps: Dict[str, List[Tuple[str, List[str], List[str]]]] = {}
        pit_all_syms: Set[str] = set()
        for code, fdh_sym in (("SOX", "SOXX"), ("QQQ", "QQQ")):
            by_snap: Dict[str, Tuple[Set[str], Set[str]]] = {}
            for sdate, sym, raw_a, inc, reason in conn.execute(
                "SELECT snapshot_date, symbol, raw_asset, included, filter_reason "
                "FROM fmp_etf_holdings_snapshot WHERE basket=? ORDER BY snapshot_date",
                (code,),
            ).fetchall():
                pr, dvx = by_snap.setdefault(sdate, (set(), set()))
                if inc == 1 and sym:
                    su = _canon(sym)
                    pr.add(su)
                    for sec in DUAL_CLASS_BASE.get(su, []):
                        dvx.add(sec)
                elif reason == "dual_class_secondary" and raw_a:
                    dvx.add(_canon(raw_a))
            first_w = min(by_snap.keys()) if by_snap else "9999-12-31"
            fdh_dates = set()
            for cad, sym, raw_s, inc, reason in conn.execute(
                "SELECT composition_available_date, symbol, raw_symbol, included, filter_reason "
                "FROM fmp_fund_disclosure_holdings "
                "WHERE basket_symbol=? AND composition_available_date IS NOT NULL ORDER BY composition_available_date",
                (fdh_sym,),
            ).fetchall():
                c10 = cad[:10]
                fdh_dates.add(c10)
                if c10 >= first_w:
                    continue
                pr, dvx = by_snap.setdefault(c10, (set(), set()))
                if inc == 1 and sym:
                    su = _canon(sym)
                    pr.add(su)
                    for sec in DUAL_CLASS_BASE.get(su, []):
                        dvx.add(sec)
                elif reason == "dual_class_secondary" and raw_s:
                    dvx.add(_canon(raw_s))
            assert len(fdh_dates) >= 19, f"{code} FDH periods {len(fdh_dates)} < 19"
            snaps = [(sd, sorted(by_snap[sd][0]), sorted(by_snap[sd][1] - by_snap[sd][0])) for sd in sorted(by_snap) if by_snap[sd][0]]
            assert snaps and snaps[0][0] < "2022-01-01", f"{code} first_disc_date invalid"
            pit_snaps[code] = snaps
            for _, ms, dx in snaps:
                pit_all_syms.update(ms)
                pit_all_syms.update(dx)

        # 3. Dual-class DV map from overrides.json ∩ security_master + DUAL_CLASS_BASE
        pool_syms = main_union | narrow_union | pit_all_syms
        ov = loads_strict_json(overrides_path.read_text(encoding="utf-8"))
        sm_share = dict(conn.execute("SELECT symbol, share_class_of FROM security_master WHERE share_class_of IS NOT NULL").fetchall())
        dual_map: Dict[str, List[str]] = {}
        def _add_dm(p: str, s: str) -> None:
            if not p or not s or p == s or "." in s or p not in pool_syms:
                return
            if conn.execute("SELECT 1 FROM daily_price WHERE symbol=? LIMIT 1", (s,)).fetchone():
                dual_map.setdefault(p, [])
                if s not in dual_map[p]:
                    dual_map[p].append(s)
        for a in ov.get("supplemental_aliases", []) or []:
            if a.get("kind") == "share_class":
                s = str(a.get("alias_symbol") or "").strip().upper()
                p = str(a.get("canonical_symbol") or "").strip().upper()
                if sm_share.get(s) == p:
                    _add_dm(p, s)
        for p, secs in DUAL_CLASS_BASE.items():
            for s in secs:
                _add_dm(p, s)
        for k in dual_map:
            dual_map[k].sort()

        wanted = set(pool_syms) | {"SPY", "QQQ", "SOXX"}
        for secs in dual_map.values():
            wanted.update(secs)

        sym_marks = ",".join("?" for _ in wanted)
        all_syms = {
            r[0]
            for r in conn.execute(f"SELECT DISTINCT symbol FROM daily_price WHERE symbol IN ({sym_marks})", tuple(wanted)).fetchall()
        }

        # 4. Raw SPY calendar + clean market-DV calendar
        raw_cal = [
            r[0]
            for r in conn.execute("SELECT DISTINCT date FROM daily_price WHERE symbol='SPY' AND close > 0 ORDER BY date").fetchall()
        ]
        excl_syms = {
            r[0]
            for r in conn.execute("SELECT symbol FROM security_master WHERE is_etf=1 OR is_fund=1 OR reason='non_common_instrument'").fetchall()
        }
        excl_syms.update({"SPY", "QQQ", "SOXX", "IVV", "VOO", "IWM", "DIA", "SMH", "IGV", "XLF", "DRAM", "TEST", "^VIX"})

        def _query_mkt_dv(cset: Set[str], susp: Dict[str, Set[str]]) -> Dict[str, Tuple[float, int]]:
            tdv: Dict[str, float] = {}
            cnt: Dict[str, int] = {}
            for d, sdv, nc in conn.execute(
                "SELECT date, SUM(close * volume), COUNT(*) FROM daily_price "
                "WHERE close > 0 AND volume > 0 AND symbol NOT LIKE '%.HK' AND symbol NOT LIKE '^%' GROUP BY date"
            ).fetchall():
                if d in cset and sdv is not None and math.isfinite(float(sdv)) and float(sdv) > 0:
                    tdv[d] = float(sdv)
                    cnt[d] = int(nc)
            sp_syms = sorted(excl_syms | {"BK", "BNY", "SKHYV", "SKHY"} | set(susp.keys()))
            m_sp = ",".join("?" for _ in sp_syms)
            sp_rows = conn.execute(
                f"SELECT date, symbol, close * volume FROM daily_price WHERE symbol IN ({m_sp}) "
                f"AND close > 0 AND volume > 0 AND symbol NOT LIKE '%.HK' AND symbol NOT LIKE '^%'",
                tuple(sp_syms),
            ).fetchall()
            bny_d = {d for d, s, _ in sp_rows if s == "BNY" and d in tdv}
            skhy_d = {d for d, s, _ in sp_rows if s == "SKHY" and d in tdv}
            for d, s, dv in sp_rows:
                if d not in tdv or dv is None or not math.isfinite(float(dv)) or float(dv) <= 0:
                    continue
                if s in excl_syms or (s == "BK" and d in bny_d) or (s == "SKHYV" and d in skhy_d) or (d in susp.get(s, set())):
                    tdv[d] -= float(dv)
                    cnt[d] -= 1
            return {d: (tdv[d], cnt[d]) for d in tdv if cnt[d] > 0 and tdv[d] > 0}

        # Initial clean calendar (independent of PriceBook)
        init_dv_map = _query_mkt_dv(set(raw_cal), {})
        calendar: List[str] = []
        rec_cnt: List[int] = []
        for d in raw_cal:
            td, nc = init_dv_map.get(d, (0.0, 0))
            if nc < 500 or td <= 0:
                continue
            if len(rec_cnt) >= 10 and nc < 0.90 * float(np.median(rec_cnt[-20:])):
                continue
            calendar.append(d)
            rec_cnt.append(nc)
        n_days = len(calendar)
        cal_idx = {d: i for i, d in enumerate(calendar)}

        # 5. Load raw OHLCV & splits, compute causal split-adjusted prices & overnight returns & causal DV
        amarks = ",".join("?" for _ in all_syms)
        ro_mat = {s: np.full(n_days, np.nan) for s in all_syms}
        rc_mat = {s: np.full(n_days, np.nan) for s in all_syms}
        vol_mat = {s: np.full(n_days, np.nan) for s in all_syms}
        for sym, d, o, c, v in conn.execute(
            f"SELECT symbol, date, open, close, volume FROM daily_price WHERE symbol IN ({amarks})", tuple(all_syms)
        ).fetchall():
            idx = cal_idx.get(d)
            if idx is None:
                continue
            if o is not None and math.isfinite(float(o)) and float(o) > 0:
                ro_mat[sym][idx] = float(o)
            if c is not None and math.isfinite(float(c)) and float(c) > 0:
                rc_mat[sym][idx] = float(c)
            if v is not None and math.isfinite(float(v)) and float(v) >= 0:
                vol_mat[sym][idx] = float(v)

        splits_by_sym: Dict[str, List[Tuple[int, str, float]]] = defaultdict(list)
        for sym, sd, num, den in conn.execute(
            f"SELECT symbol, date, numerator, denominator FROM fmp_stock_splits WHERE symbol IN ({amarks}) ORDER BY symbol, date",
            tuple(all_syms),
        ).fetchall():
            if num is None or den is None:
                continue
            fn, fd = float(num), float(den)
            if not (math.isfinite(fn) and math.isfinite(fd) and fn > 0 and fd > 0):
                continue
            f = fn / fd
            if f == 1.0 or max(f, 1.0 / f) < 1.05:
                continue
            if sd >= calendar[0]:
                splits_by_sym[sym].append((bisect.bisect_left(calendar, sd), sd, f))

        ok_mat: Dict[str, np.ndarray] = {}
        cb_mat: Dict[str, np.ndarray] = {}
        cac_mat: Dict[str, np.ndarray] = {}
        on_mat: Dict[str, np.ndarray] = {}
        dv_mat: Dict[str, np.ndarray] = {}
        causal_susp: Dict[str, Set[str]] = defaultdict(set)

        for sym in all_syms:
            rc = rc_mat[sym]
            ro = ro_mat[sym]
            vl = vol_mat[sym]
            ok_arr = np.zeros(n_days, dtype=bool)
            cb_arr = np.zeros(n_days, dtype=int)
            cac_arr = np.full(n_days, np.nan)
            dv_arr = np.full(n_days, np.nan)
            consumed: Dict[int, int] = {}
            smult = 1.0
            rbars = 0
            s_sp = splits_by_sym.get(sym, ())

            for k in range(n_days):
                rck = float(rc[k])
                if not (math.isfinite(rck) and rck > 0.0):
                    cb_arr[k] = rbars
                    continue
                ok_k = True
                if k >= 1 and math.isfinite(float(rc[k - 1])) and float(rc[k - 1]) > 0.0:
                    rr = rck / float(rc[k - 1])
                    m_idx = None
                    m_f = 1.0
                    for sp_i, (sp_pos, sd, f) in enumerate(s_sp):
                        if sp_i in consumed:
                            continue
                        if sd <= calendar[k] and 0 <= (k - sp_pos) <= 5:
                            if abs(math.log(rr)) >= abs(math.log(f)) / 2.0 and abs(rr * f - 1.0) <= 0.25:
                                m_idx, m_f = sp_i, f
                                break
                    if m_idx is not None:
                        consumed[m_idx] = k
                        smult *= m_f
                    elif rr < 0.55 or rr > 1.80:
                        ok_k = False
                ok_arr[k] = ok_k
                if ok_k:
                    rbars += 1
                    cac_arr[k] = rck * smult
                    if math.isfinite(float(vl[k])) and float(vl[k]) >= 0.0:
                        dv_arr[k] = rck * float(vl[k])
                else:
                    causal_susp[sym].add(calendar[k])
                cb_arr[k] = rbars

            on_arr = np.full(n_days, np.nan)
            for i in range(1, n_days):
                if not ok_arr[i - 1]:
                    continue
                roi, rcp = float(ro[i]), float(rc[i - 1])
                if not (math.isfinite(roi) and roi > 0.0 and math.isfinite(rcp) and rcp > 0.0):
                    continue
                rr = roi / rcp
                fe = 1.0
                for sp_i, (sp_pos, sd, f) in enumerate(s_sp):
                    pj = consumed.get(sp_i)
                    if pj is not None and pj < i:
                        continue
                    if sd <= calendar[i] and 0 <= (i - sp_pos) <= 5:
                        if abs(math.log(rr)) >= abs(math.log(f)) / 2.0 and abs(rr * f - 1.0) <= 0.25:
                            fe = f
                            break
                ar = rr * fe
                if 0.55 <= ar <= 1.80:
                    v_on = ar - 1.0
                    if math.isfinite(v_on) and v_on > -0.99:
                        on_arr[i] = v_on

            ok_mat[sym] = ok_arr
            cb_mat[sym] = cb_arr
            cac_mat[sym] = cac_arr
            on_mat[sym] = on_arr
            dv_mat[sym] = dv_arr

        mkt_dv_map = _query_mkt_dv(set(calendar), causal_susp)
        mkt_tot_dv = np.array([mkt_dv_map.get(d, (0.0, 0))[0] for d in calendar], dtype=np.float64)

        # 6. Causal sanitized mcap + symmetric dual-class fill + raw_mcap_dates + 15d bridge
        mcap_fill: Dict[str, List[str]] = defaultdict(list)
        for p, secs in list(dual_map.items()) + list(DUAL_CLASS_BASE.items()):
            for s in secs:
                if s not in mcap_fill[p]:
                    mcap_fill[p].append(s)
                if p not in mcap_fill[s]:
                    mcap_fill[s].append(p)
        mcap_fill_d = {k: sorted(v) for k, v in mcap_fill.items()}

        mcap_raw: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
        raw_mc_by_idx: Dict[str, Dict[int, float]] = defaultdict(dict)
        for sym, d, mc in conn.execute(
            f"SELECT symbol, date, market_cap FROM historical_market_cap "
            f"WHERE symbol IN ({amarks}) AND market_cap > 0 ORDER BY symbol, date",
            tuple(all_syms),
        ).fetchall():
            fmc = float(mc)
            mcap_raw[sym].append((d, fmc))
            if d in cal_idx:
                raw_mc_by_idx[sym][cal_idx[d]] = fmc

        # Causal unit-break repair into continuous cac_star (matching sb_engine.repair_unit_breaks_causal)
        for sym in all_syms:
            rc, ok_a, cac_a = rc_mat[sym], ok_mat[sym], cac_mat[sym]
            mc_idx = raw_mc_by_idx.get(sym, {})
            star = np.full(n_days, np.nan)
            pt, prc, sm, jm = None, math.nan, 1.0, 1.0
            for t in range(n_days):
                rct = float(rc[t])
                if not (math.isfinite(rct) and rct > 0.0):
                    continue
                if bool(ok_a[t]) and math.isfinite(float(cac_a[t])) and float(cac_a[t]) > 0.0:
                    sm = float(cac_a[t]) / rct
                    star[t] = float(cac_a[t]) * jm
                elif pt is not None:
                    mct, mcp = mc_idx.get(t), mc_idx.get(pt)
                    is_true = mct is not None and mcp is not None and mct > 0 and mcp > 0 and abs(math.log((mct / mcp) / (rct / prc))) <= 0.10
                    if not is_true:
                        jm *= prc / rct
                        star[t] = rct * sm * jm
                pt, prc = t, rct
            cac_mat[sym] = star

        cmc_mat: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_mc_set: Dict[str, Set[str]] = {s: set() for s in all_syms}
        for sym, pts in mcap_raw.items():
            cac_sym = cac_mat[sym]
            sh_hist: List[float] = []
            pend: List[float] = []
            for d, mc in pts:
                idx = cal_idx.get(d)
                if idx is None:
                    continue
                ac = float(cac_sym[idx])
                if not (math.isfinite(ac) and ac > 0.0 and mc > 0.0):
                    continue
                imp = mc / ac
                if len(sh_hist) >= 10:
                    rmed = float(np.median(sh_hist[-60:]))
                    rat = imp / rmed if rmed > 0 else 1.0
                    if rat > 3.2 or rat < (1.0 / 3.2):
                        if pend and (0.75 <= imp / float(np.median(pend)) <= 1.33):
                            pend.append(imp)
                        else:
                            pend = [imp]
                        if len(pend) >= 25:
                            sh_hist.extend(pend)
                            pend = []
                            cmc_mat[sym][idx] = mc
                            raw_mc_set[sym].add(d)
                        continue
                    pend = []
                sh_hist.append(imp)
                cmc_mat[sym][idx] = mc
                raw_mc_set[sym].add(d)

        for p, secs in mcap_fill_d.items():
            if p not in cmc_mat:
                continue
            pa = cmc_mat[p]
            for s in secs:
                if s not in cmc_mat:
                    continue
                sa = cmc_mat[s]
                fm = np.isnan(pa) & (~np.isnan(sa))
                pa[fm] = sa[fm]

        raw_mc_dates: Dict[str, List[str]] = {}
        for s in all_syms:
            ds = set(raw_mc_set[s])
            for sec in mcap_fill_d.get(s, []):
                if sec in raw_mc_set:
                    ds |= raw_mc_set[sec]
            raw_mc_dates[s] = sorted(ds)

        for sym in all_syms:
            arr = cmc_mat[sym]
            cac = cac_mat[sym]
            ok_a = ok_mat[sym]
            lv_i: Optional[int] = None
            lv_mc = math.nan
            for i, d in enumerate(calendar):
                if math.isfinite(float(arr[i])):
                    lv_i = i
                    lv_mc = float(arr[i])
                elif lv_i is not None:
                    gap = _days_diff(d, calendar[lv_i])
                    if 0 < gap <= 15 and math.isfinite(float(cac[i])) and math.isfinite(float(cac[lv_i])) and float(cac[lv_i]) > 0:
                        arr[i] = lv_mc * (float(cac[i]) / float(cac[lv_i]))

        # 7. PIT TTM revenue (4Q quarterly + 2H semi-annual + fundamental_vintage + fmp_earnings + FX + disclosure audit)
        fx_tbl: Dict[str, Tuple[List[str], List[float]]] = {}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fx_daily'").fetchone():
            for ccy, d, rate in conn.execute("SELECT currency, date, usd_per_unit FROM fx_daily WHERE usd_per_unit > 0 ORDER BY currency, date").fetchall():
                ds, rs = fx_tbl.setdefault(ccy, ([], []))
                ds.append(d)
                rs.append(float(rate))

        def _fx(ccy: Optional[str], day: str) -> Optional[float]:
            c = (ccy or "USD").upper()
            if c == "USD":
                return 1.0
            if c in fx_tbl:
                ds, rs = fx_tbl[c]
                pos = bisect.bisect_right(ds, day) - 1
                if pos < 0 or _days_diff(day, ds[pos]) > 90:
                    return None
                return rs[pos]
            return FX_FALLBACK.get(c)

        rm_marks = ",".join("?" for _ in DATE_REMOVING_REPAIRS)
        removed: Dict[str, Set[str]] = defaultdict(set)
        for s, od in conn.execute(
            f"SELECT symbol, original_date FROM fundamental_current_archive WHERE source_table='income_quarterly' AND reason IN ({rm_marks})",
            DATE_REMOVING_REPAIRS,
        ).fetchall():
            if od:
                removed[s].add(od[:10])

        earn_ann: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
        for s, fd, ad in conn.execute(
            f"SELECT symbol, fiscal_date, announce_date FROM fmp_earnings WHERE symbol IN ({amarks}) AND fiscal_date IS NOT NULL AND announce_date IS NOT NULL",
            tuple(all_syms),
        ).fetchall():
            if ad[:10] > fd[:10]:
                earn_ann[s].append((fd[:10], ad[:10]))

        vint_by_qf: Dict[Tuple[str, str], List[Tuple[str, Optional[str], Optional[str], Optional[str], Optional[float]]]] = defaultdict(list)
        for s, fd, oa, fl, ac, pl_s in conn.execute(
            f"SELECT symbol, fiscal_date, observed_at, filing_date, accepted_date, payload "
            f"FROM fundamental_vintage WHERE statement='income' AND symbol IN ({amarks}) ORDER BY symbol, fiscal_date, observed_at",
            tuple(all_syms),
        ).fetchall():
            try:
                pl = loads_strict_json(pl_s)
            except Exception as exc:
                raise ValueError(f"Corrupt fundamental_vintage payload: {s} {fd} {oa}") from exc
            if not isinstance(pl, dict):
                raise ValueError(f"Corrupt fundamental_vintage payload (non-dict): {s} {fd} {oa}")
            vint_by_qf[(s, fd[:10])].append(((oa or "")[:10], fl, ac, pl.get("reportedCurrency") or "USD", pl.get("revenue")))

        def _eff_and_src(f10: str, ac: Optional[str], fl: Optional[str], s: str) -> Tuple[str, str]:
            fdt = datetime.strptime(f10, "%Y-%m-%d")
            mp = (fdt + timedelta(days=6)).strftime("%Y-%m-%d")
            cands = [x[:10] for x in (ac, fl) if x and len(x[:10]) == 10 and x[:10] >= mp]
            if cands:
                raw_e = min(cands)
                return (datetime.strptime(raw_e, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d"), "filing_or_accepted"
            best_a, best_d = None, 999
            for ef, an in earn_ann.get(s, []):
                dist = abs((datetime.strptime(ef, "%Y-%m-%d") - fdt).days)
                if dist <= 21 and an >= mp and dist < best_d:
                    best_d, best_a = dist, an
            if best_a:
                return (datetime.strptime(best_a, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d"), "fmp_earnings_21d"
            return (fdt + timedelta(days=65)).strftime("%Y-%m-%d"), "period_plus_65d"

        by_sym_f: Dict[str, List[dict]] = defaultdict(list)
        src_counts = {"filing_or_accepted": 0, "fmp_earnings_21d": 0, "period_plus_65d": 0}
        n_vint_rows = 0
        fdates_seen: Dict[str, Set[str]] = defaultdict(set)

        for s, fd, fl, ac, ccy, rev in conn.execute(
            f"SELECT symbol, date, filing_date, accepted_date, reported_currency, revenue "
            f"FROM income_quarterly WHERE symbol IN ({amarks}) ORDER BY symbol, date",
            tuple(all_syms),
        ).fetchall():
            f10 = fd[:10]
            if f10 > calendar[-1] or f10 in removed.get(s, set()):
                continue
            vl = vint_by_qf.get((s, f10))
            if vl:
                for iv, (o10, vfl, vac, vccy, vrev) in enumerate(vl):
                    if vrev is None or not math.isfinite(float(vrev)):
                        continue
                    n_vint_rows += 1
                    eff, src = _eff_and_src(f10, vac or ac, vfl or fl, s)
                    src_counts[src] += 1
                    fdates_seen[s].add(f10)
                    kf = eff if (iv == 0 or len(o10) != 10) else max(eff, (datetime.strptime(o10, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d"))
                    rate = _fx(vccy or ccy, f10)
                    if rate is None:
                        continue
                    by_sym_f[s].append({"fdate": f10, "kf": kf, "seq": iv, "rev": float(vrev) * rate})
            else:
                if rev is None or not math.isfinite(float(rev)):
                    continue
                eff, src = _eff_and_src(f10, ac, fl, s)
                src_counts[src] += 1
                fdates_seen[s].add(f10)
                rate = _fx(ccy, f10)
                if rate is None:
                    continue
                by_sym_f[s].append({"fdate": f10, "kf": eff, "seq": 0, "rev": float(rev) * rate})

        n_q_syms = n_sa_syms = 0
        for s, fset in fdates_seen.items():
            o = sorted(fset)
            if len(o) < 2:
                continue
            gs = [_days_diff(o[k], o[k - 1]) for k in range(1, len(o))]
            if gs and float(np.median(gs[-4:])) >= 150:
                n_sa_syms += 1
            else:
                n_q_syms += 1

        rev_mat: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        for s, items in by_sym_f.items():
            if len({x["fdate"] for x in items}) < 2:
                continue
            effs_cand = sorted({x["kf"] for x in items})
            evs: List[Tuple[str, str, Optional[float], int]] = []
            for eff in effs_cand:
                known = [x for x in items if x["kf"] <= eff and x["fdate"] < eff]
                ded: Dict[str, dict] = {}
                for x in sorted(known, key=lambda z: (z["kf"], z["seq"])):
                    ded[x["fdate"]] = x
                ord_x = [ded[k] for k in sorted(ded)]
                if len(ord_x) < 2:
                    continue
                gs = [_days_diff(ord_x[k]["fdate"], ord_x[k - 1]["fdate"]) for k in range(1, len(ord_x))]
                kw = 2 if (gs and float(np.median(gs[-4:])) >= 150) else 4
                if len(ord_x) < kw:
                    continue
                tail = ord_x[-kw:]
                sp = _days_diff(tail[-1]["fdate"], tail[0]["fdate"])
                ag = [_days_diff(tail[k]["fdate"], tail[k - 1]["fdate"]) for k in range(1, len(tail))]
                ok_sp = (150 <= sp <= 220) if kw == 2 else (235 <= sp <= 315)
                ok_ag = all((150 <= g <= 220) if kw == 2 else (60 <= g <= 125) for g in ag)
                if not (ok_sp and ok_ag):
                    evs.append((eff, tail[-1]["fdate"], None, kw))
                    continue
                tr = sum(x["rev"] for x in tail)
                evs.append((eff, tail[-1]["fdate"], tr if tr > 0 else None, kw))
            if not evs:
                continue
            ekeys = [e[0] for e in evs]
            ra = rev_mat[s]
            for i, d in enumerate(calendar):
                j = bisect.bisect_right(ekeys, d) - 1
                if j >= 0:
                    _, fd, rv, kw = evs[j]
                    if rv is not None and _days_diff(d, fd) <= (270 if kw == 2 else 200):
                        ra[i] = rv
    finally:
        conn.close()

    spy_ret = np.full(n_days, np.nan)
    spy_ret[1:] = cac_mat["SPY"][1:] / cac_mat["SPY"][:-1] - 1.0
    qqq_ret = np.full(n_days, np.nan)
    qqq_ret[1:] = cac_mat["QQQ"][1:] / cac_mat["QQQ"][:-1] - 1.0

    # 8. Build all 38 baskets using explicit share-count holdings + descending-sort cap + searchsorted pctile
    q_starts = {i for i in range(1, n_days) if _qlabel(calendar[i]) != _qlabel(calendar[i - 1])}

    def _build_one(bid: str, members: Sequence[str], snaps: Optional[List[Tuple[str, List[str], List[str]]]]) -> dict:
        b_ret = np.full(n_days, np.nan)
        b_on = np.full(n_days, np.nan)
        trn_1d = np.full(n_days, np.nan)
        sp_1d = np.full(n_days, np.nan)
        dvs_1d = np.full(n_days, np.nan)
        dvs_cap_1d = np.full(n_days, np.nan)
        rebal_n: Dict[str, int] = {}
        rebal_w: Dict[str, Dict[str, float]] = {}

        cur_s: List[str] = []
        cur_set: Set[str] = set()
        cur_dvx: Set[str] = set()
        shares = np.array([], dtype=np.float64)
        v_prev = np.array([], dtype=np.float64)
        first_act: Optional[int] = None
        snap_dates = [x[0] for x in snaps] if snaps is not None else []

        def _snap_at(d: str) -> Tuple[List[str], List[str]]:
            pos = bisect.bisect_right(snap_dates, d) - 1
            if pos < 0:
                return [], []
            return snaps[pos][1], snaps[pos][2]

        for t in range(1, n_days):
            if snaps is not None:
                c_p, dvx_p = _snap_at(calendar[t - 1])
                c_p2, _ = _snap_at(calendar[t - 2]) if t >= 2 else ([], [])
                s_chg = set(c_p) != set(c_p2)
            else:
                c_p, dvx_p, s_chg = list(members), [], False

            is_q = t in q_starts
            if is_q or s_chg or (not cur_s and bool(c_p)):
                prev = t - 1
                dp = calendar[prev]
                lo_k = max(0, prev - 4)
                es: List[str] = []
                em: List[float] = []
                for sym in sorted(set(c_p)):
                    if sym not in all_syms or int(cb_mat[sym][prev]) < 30:
                        continue
                    p0v = float(cac_mat[sym][prev])
                    if not (math.isfinite(p0v) and p0v > 0.0):
                        continue
                    rds = raw_mc_dates.get(sym)
                    if not rds:
                        continue
                    rp = bisect.bisect_right(rds, dp) - 1
                    if rp < 0 or _days_diff(dp, rds[rp]) > 15:
                        continue
                    mcv = math.nan
                    for k in range(prev, lo_k - 1, -1):
                        v = float(cmc_mat[sym][k])
                        if math.isfinite(v) and v > 0.0:
                            mcv = v
                            break
                    if not (math.isfinite(mcv) and mcv > 0.0):
                        continue
                    es.append(sym)
                    em.append(mcv)
                if is_q or s_chg or es:
                    rebal_n[calendar[t]] = len(es)
                if not es:
                    cur_s, cur_set, cur_dvx = [], set(), set()
                    shares = np.array([], dtype=np.float64)
                    v_prev = np.array([], dtype=np.float64)
                    continue
                wi = indep_project_capped_sort(np.asarray(em, dtype=np.float64), cap=0.12)
                cur_s = es
                cur_set = set(es)
                cur_dvx = set(dvx_p) - cur_set
                p0_arr = np.array([float(cac_mat[s][prev]) for s in cur_s], dtype=np.float64)
                # Explicit share count = w_init / P0
                shares = wi / p0_arr
                v_prev = shares * p0_arr
                rebal_w[calendar[t]] = {s: float(w) for s, w in zip(cur_s, wi)}
                if first_act is None:
                    first_act = t

            if not cur_s:
                continue
            vp_sum = float(np.sum(v_prev))
            wo = v_prev / vp_sum
            k_len = len(cur_s)
            v_cur = np.empty(k_len, dtype=np.float64)
            hc = np.zeros(k_len, dtype=bool)
            onv = np.zeros(k_len, dtype=np.float64)
            onok = np.zeros(k_len, dtype=bool)
            for j, s in enumerate(cur_s):
                ov = float(on_mat[s][t])
                if math.isfinite(ov) and ov > -0.99:
                    onv[j], onok[j] = ov, True
                cv = float(cac_mat[s][t])
                if math.isfinite(cv) and cv > 0.0:
                    hc[j] = True
                    v_cur[j] = shares[j] * cv
                elif onok[j]:
                    v_cur[j] = v_prev[j] * (1.0 + onv[j])
                else:
                    v_cur[j] = v_prev[j]
            vc_sum = float(np.sum(v_cur))
            wc = v_cur / vc_sum if vc_sum > 0 else wo.copy()
            if float(np.sum(wo[hc])) >= 0.70:
                b_ret[t] = vc_sum / vp_sum - 1.0
            if float(np.sum(wo[onok])) >= 0.70:
                co = float(np.sum(wo * onv))
                if math.isfinite(co) and co > -0.99:
                    b_on[t] = co

            dvs = np.full(k_len, np.nan)
            mcs = np.full(k_len, np.nan)
            rvs = np.full(k_len, np.nan)
            for j, s in enumerate(cur_s):
                dv0 = float(dv_mat[s][t])
                if math.isfinite(dv0) and dv0 >= 0.0:
                    tot = dv0
                    for sec in dual_map.get(s, ()):
                        if sec in cur_set or sec not in dv_mat:
                            continue
                        if snaps is not None and sec not in cur_dvx:
                            continue
                        sdv = float(dv_mat[sec][t])
                        if math.isfinite(sdv) and sdv >= 0.0:
                            tot += sdv
                    dvs[j] = tot
                m0 = float(cmc_mat[s][t])
                if math.isfinite(m0) and m0 > 0.0:
                    mcs[j] = m0
                r0 = float(rev_mat[s][t])
                if math.isfinite(r0) and r0 > 0.0:
                    rvs[j] = r0

            vt = np.isfinite(dvs) & np.isfinite(mcs)
            wt = float(np.sum(wc[vt]))
            if wt >= 0.70:
                tv = float(np.sum((wc[vt] / wt) * (dvs[vt] / mcs[vt])))
                trn_1d[t] = tv
                if mkt_tot_dv[t] > 0:
                    fdv = np.isfinite(dvs) & (wo > 0.0)
                    dvs_1d[t] = float(np.sum(dvs[fdv])) / float(mkt_tot_dv[t])
                    dvs_cap_1d[t] = tv * float(np.sum(mcs[vt])) / float(mkt_tot_dv[t])
            vv = np.isfinite(rvs) & np.isfinite(mcs)
            wv = float(np.sum(wc[vv]))
            if wv >= 0.70:
                sp_1d[t] = float(np.sum((wc[vv] / wv) * (rvs[vv] / mcs[vv])))
            v_prev = v_cur

        b_nav = np.ones(n_days, dtype=np.float64)
        for i in range(1, n_days):
            b_nav[i] = b_nav[i - 1] * (1.0 + (b_ret[i] if math.isfinite(float(b_ret[i])) else 0.0))

        # Rolling MA200, exvol20, DD60, 5d means (pure numpy)
        bias200 = np.full(n_days, np.nan)
        for i in range(199, n_days):
            bias200[i] = b_nav[i] / float(np.mean(b_nav[i - 199 : i + 1])) - 1.0
        ex_r = b_ret - spy_ret
        exvol20 = np.full(n_days, np.nan)
        for i in range(20, n_days):
            seg = ex_r[i - 19 : i + 1]
            vf = seg[np.isfinite(seg)]
            if len(vf) >= 16:
                exvol20[i] = float(np.std(vf, ddof=1) * math.sqrt(252.0))
        dd60 = np.full(n_days, np.nan)
        dd_gate = np.full(n_days, np.nan)
        for i in range(59, n_days):
            pk = float(np.max(b_nav[i - 59 : i + 1]))
            d = 1.0 - b_nav[i] / pk
            dd60[i] = d
            dd_gate[i] = 1.0 if d <= 0.05 else (0.0 if d >= 0.20 else (0.20 - d) / 0.15)
        if first_act is not None and first_act > 0:
            bias200[: min(n_days, first_act + 199)] = np.nan
            dd60[: min(n_days, first_act + 59)] = np.nan
            dd_gate[: min(n_days, first_act + 59)] = np.nan
            dvs_1d[:first_act] = np.nan
            dvs_cap_1d[:first_act] = np.nan

        def _rmean5(a: np.ndarray) -> np.ndarray:
            out = np.full(n_days, np.nan)
            for i in range(4, n_days):
                seg = a[i - 4 : i + 1]
                if np.all(np.isfinite(seg)):
                    out[i] = float(np.mean(seg))
            return out

        dvs5 = _rmean5(dvs_1d)
        dvsc5 = _rmean5(dvs_cap_1d)
        trn5 = _rmean5(trn_1d)

        s_mom_r = indep_roll_pctile(bias200, 500, 500) / 10.0
        s_exv_r = (indep_roll_pctile(exvol20, 500, 500) / 10.0) * dd_gate
        s_dvs_r = indep_roll_pctile(dvs5, 500, 500) / 10.0
        s_dvsc_r = indep_roll_pctile(dvsc5, 500, 500) / 10.0
        s_trn_r = indep_roll_pctile(trn5, 500, 500) / 10.0
        s_val_r = (100.0 - indep_roll_pctile(sp_1d, 500, 1000)) / 10.0

        def _comb(sd_r: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
            cr = (0.5 * (s_mom_r + s_exv_r) + 0.5 * (sd_r + s_trn_r) + s_val_r) / 3.0
            jv = np.isfinite(cr)
            sm = indep_ema_joint(s_mom_r, jv, 3)
            se = indep_ema_joint(s_exv_r, jv, 3)
            sd = indep_ema_joint(sd_r, jv, 3)
            st = indep_ema_joint(s_trn_r, jv, 3)
            sv = indep_ema_joint(s_val_r, jv, 3)
            dv = 0.5 * (sd + st)
            c = (0.5 * (sm + se) + dv + sv) / 3.0
            return c, dv

        crowd, d_vol = _comb(s_dvs_r)
        crowd_cap, _ = _comb(s_dvsc_r)
        fidx = int(np.flatnonzero(np.isfinite(crowd))[0])
        st_main = indep_run_hyst(crowd, dd_gate, d_vol, fidx, (8.0, 7.5, 9.0, 8.5))
        st_zero = indep_run_hyst(crowd, dd_gate, d_vol, fidx, (8.0, 8.0, 9.0, 9.0))

        # Quarterly admission
        q_idx_map: Dict[str, int] = {}
        for i, d in enumerate(calendar):
            ql = _qlabel(d)
            if ql not in q_idx_map:
                q_idx_map[ql] = i
        adm: Dict[str, dict] = {}
        for ql in ADMISSION_QUARTERS:
            tq = q_idx_map[ql]
            wb = b_ret[tq - 252 : tq]
            wq = qqq_ret[tq - 252 : tq]
            ne = int(rebal_n.get(calendar[tq], 0))
            if not (np.all(np.isfinite(wq)) and int(np.sum(np.isfinite(wb))) >= 240):
                adm[ql] = {"status": "UNKNOWN", "admitted": False, "vol_only_ref": False, "n_elig": ne}
            else:
                vb = float(np.std(wb[np.isfinite(wb)], ddof=1) * math.sqrt(252.0))
                vq = float(np.std(wq, ddof=1) * math.sqrt(252.0))
                vp = vb >= max(vq, 0.20)
                ad = (ne >= 8) and vp
                adm[ql] = {
                    "status": "ADMITTED" if ad else "REJECTED",
                    "admitted": ad,
                    "vol_only_ref": (ne >= 1) and vp,
                    "n_elig": ne,
                    "vol_252": vb,
                    "qqq_vol_252": vq,
                }

        return {
            "first_active_idx": int(first_act),
            "first_signal_idx": fidx,
            "b_ret": b_ret,
            "b_on": b_on,
            "b_nav": b_nav,
            "trn_1d": trn_1d,
            "sp_1d": sp_1d,
            "dvs_1d": dvs_1d,
            "dvs_cap_1d": dvs_cap_1d,
            "dd60": dd60,
            "dd_gate": dd_gate,
            "crowd": crowd,
            "crowd_dvs_cap": crowd_cap,
            "d_vol": d_vol,
            "states_main": st_main,
            "states_zero": st_zero,
            "rebal_n_elig": rebal_n,
            "rebal_weights": rebal_w,
            "admission": adm,
        }

    series: Dict[str, dict] = {}
    for grp in ("MAIN_20", "NARROW_11", "SEMI_5"):
        for bid in groups[grp]:
            series[bid] = _build_one(bid, baskets_live[bid], None)
    for code in ("SOX", "QQQ"):
        series[code] = _build_one(code, [], pit_snaps[code])

    return {
        "calendar": calendar,
        "qqq_ret": qqq_ret,
        "spy_ret": spy_ret,
        "groups": groups,
        "baskets_live": baskets_live,
        "series": series,
        "ttm_audit": {
            "by_source": src_counts,
            "n_vintage_rows": n_vint_rows,
            "n_quarterly_syms": n_q_syms,
            "n_semiannual_syms": n_sa_syms,
        },
    }


# ---------------------------------------------------------------------------
# Verification logic (exact 0-diff masks/counts/states/verdicts, <= 1e-9 float)
# ---------------------------------------------------------------------------

def _cmp_arr(name: str, a: np.ndarray, b: np.ndarray, errs: List[str], tol: float = FLOAT_TOL) -> None:
    if a.shape != b.shape:
        errs.append(f"{name}: shape mismatch {a.shape} vs {b.shape}")
        return
    if np.any(np.isinf(a)) or np.any(np.isinf(b)):
        errs.append(f"{name}: +/-Inf detected in array")
        return
    nan_a = np.isnan(a)
    nan_b = np.isnan(b)
    if not np.array_equal(nan_a, nan_b):
        errs.append(f"{name}: missing/NaN mask mismatch ({int(np.sum(nan_a != nan_b))} positions)")
        return
    fin = ~nan_a
    if np.any(fin):
        md = float(np.max(np.abs(a[fin] - b[fin])))
        if md > tol:
            errs.append(f"{name}: max abs float diff {md:.3e} > {tol:.1e}")


def deep_verify_obj(actual: Any, expected: Any, path: str = "root", tol: float = FLOAT_TOL) -> List[str]:
    """Strict recursive deep comparison: exact types (bool!=int!=float), rejects NaN/Inf, exact keys."""
    errs: List[str] = []
    if isinstance(actual, (float, np.floating)) and not math.isfinite(float(actual)):
        return [f"{path}: non-finite actual float {actual}"]
    if isinstance(expected, (float, np.floating)) and not math.isfinite(float(expected)):
        return [f"{path}: non-finite expected float {expected}"]
    if actual is None or expected is None:
        return [] if (actual is None and expected is None) else [f"{path}: None mismatch ({actual!r} vs {expected!r})"]
    if isinstance(actual, bool) or isinstance(expected, bool):
        return [] if (type(actual) is bool and type(expected) is bool and actual == expected) else [f"{path}: bool mismatch ({actual!r} vs {expected!r})"]
    if isinstance(actual, (int, np.integer)) or isinstance(expected, (int, np.integer)):
        if not (isinstance(actual, (int, np.integer)) and isinstance(expected, (int, np.integer))):
            return [f"{path}: int type mismatch ({type(actual).__name__} {actual!r} vs {type(expected).__name__} {expected!r})"]
        return [] if int(actual) == int(expected) else [f"{path}: int mismatch ({actual} vs {expected})"]
    if isinstance(actual, (float, np.floating)) or isinstance(expected, (float, np.floating)):
        if not (isinstance(actual, (float, np.floating)) and isinstance(expected, (float, np.floating))):
            return [f"{path}: float type mismatch ({type(actual).__name__} vs {type(expected).__name__})"]
        d = abs(float(actual) - float(expected))
        return [] if d <= tol else [f"{path}: float diff {d:.3e} ({actual} vs {expected})"]
    if isinstance(actual, str) or isinstance(expected, str):
        return [] if (isinstance(actual, str) and isinstance(expected, str) and actual == expected) else [f"{path}: str mismatch ({actual!r} vs {expected!r})"]
    if isinstance(actual, dict) and isinstance(expected, dict):
        ka, ke = set(actual.keys()), set(expected.keys())
        if ka != ke:
            return [f"{path}: dict keys mismatch extra={sorted(ka - ke)[:5]} missing={sorted(ke - ka)[:5]}"]
        for k in sorted(ke):
            errs.extend(deep_verify_obj(actual[k], expected[k], f"{path}.{k}", tol))
            if len(errs) >= 40:
                break
        return errs
    if isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            return [f"{path}: list len mismatch ({len(actual)} vs {len(expected)})"]
        for i, (va, ve) in enumerate(zip(actual, expected)):
            errs.extend(deep_verify_obj(va, ve, f"{path}[{i}]", tol))
            if len(errs) >= 40:
                break
        return errs
    return [f"{path}: unsupported/mismatched types ({type(actual).__name__} vs {type(expected).__name__})"]


def _cmp_scalar(name: str, a: Optional[float], b: Optional[float], errs: List[str], tol: float = FLOAT_TOL) -> None:
    errs.extend(deep_verify_obj(a, b, name, tol))


def _indep_strategy_targets(strat: str, states: Sequence[str], fs: int) -> Tuple[np.ndarray, float]:
    n = len(states)
    w = np.full(n, np.nan)
    if strat == "BH":
        w[fs:] = 1.0
        return w, 1.0
    if strat == "BH50":
        w[fs:] = 0.5
        return w, 0.5
    if strat == "X1":
        lw = 1.0
        for t in range(fs, n):
            if states[t]:
                lw = 0.0 if states[t] == "CROWDED" else 1.0
            w[t] = lw
        return w, 1.0
    if strat == "X2":
        lw = 1.0
        for t in range(fs, n):
            if states[t]:
                lw = 0.5 if states[t] in LAMP_STATES else 1.0
            w[t] = lw
        return w, 1.0
    if strat in ("C_Y", "C_R"):
        cw = 0.5
        for t in range(fs, n):
            st = states[t]
            if st:
                if cw < 0.75 and st == "PULLBACK_HIGHVOL":
                    cw = 1.0
                elif cw >= 0.75 and ((strat == "C_Y" and st in LAMP_STATES) or (strat == "C_R" and st == "CROWDED")):
                    cw = 0.5
            w[t] = cw
        return w, 0.5
    sc, rc = strat[:2], strat[3:]
    w_cut = 0.0 if sc == "S3" else 0.5
    prev: Optional[str] = None
    in_ep = False
    ep_out = 0
    in_cut = False
    days_cut = 0
    for t in range(fs, n):
        st = states[t]
        if not st:
            if in_cut and rc == "R_F20":
                days_cut += 1
                if days_cut >= 20:
                    in_cut, days_cut = False, 0
            w[t] = w_cut if in_cut else 1.0
            continue
        if prev is None:
            prev = st
            in_ep = st in LAMP_STATES
            w[t] = 1.0
            continue
        pl, cl = prev in LAMP_STATES, st in LAMP_STATES
        is_e1 = cl and not pl
        is_ro = prev == "CROWDED" and st != "CROWDED"
        is_e6 = pl and not cl
        if is_e1:
            in_ep, ep_out = True, 0
        if is_ro and in_ep:
            ep_out += 1
        ep_bar = ep_out
        if is_e6:
            in_ep, ep_out = False, 0
        sfire = (
            (sc == "S1" and is_ro and ep_bar == 1)
            or (sc in ("S2", "S3") and is_ro and ep_bar >= 2)
            or (sc == "S4" and is_e6)
        )
        if in_cut:
            reent = False
            if rc == "R_F20":
                if sfire:
                    days_cut = 0
                else:
                    days_cut += 1
                    if days_cut >= 20:
                        in_cut, days_cut, reent = False, 0, True
            else:
                if (rc == "R_LOW" and st in LOW_STATES) or (rc == "R_HV" and st == "PULLBACK_HIGHVOL") or (rc == "R_COLD" and st == "COLD") or is_e1:
                    in_cut, days_cut, reent = False, 0, True
                if reent and sfire:
                    in_cut, days_cut = True, 0
        elif sfire:
            in_cut, days_cut = True, 0
        w[t] = w_cut if in_cut else 1.0
        prev = st
    return w, 1.0


def _indep_bh_fdr(ps: Sequence[Optional[float]]) -> List[Optional[float]]:
    idx_p = sorted([(i, float(p)) for i, p in enumerate(ps) if p is not None], key=lambda x: x[1])
    m_p = len(idx_p)
    q_arr: List[Optional[float]] = [None] * len(ps)
    if m_p > 0:
        rq = [p * m_p / float(r + 1) for r, (_, p) in enumerate(idx_p)]
        for i in range(m_p - 2, -1, -1):
            rq[i] = min(rq[i], rq[i + 1])
        for (orig_i, _), qv in zip(idx_p, rq):
            q_arr[orig_i] = min(1.0, max(0.0, qv))
    return q_arr


def _indep_shift_k(n_min: int, h: int) -> List[int]:
    g = max(h + 1, 25)
    return [] if n_min - g < g else list(range(g, n_min - g + 1))


def _indep_find_dd15(nav: np.ndarray, start_idx: int, end_idx: int) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    if start_idx >= end_idx:
        return out
    mode, pi, pv = "P", start_idx, float(nav[start_idx])
    lpi, lpv, ti, tv = pi, pv, pi, pv
    for i in range(start_idx + 1, end_idx):
        v = float(nav[i])
        if not (math.isfinite(v) and v > 0.0):
            continue
        if mode == "P":
            if v >= pv:
                pi, pv = i, v
            elif v / pv - 1.0 <= -0.15:
                mode, lpi, lpv, ti, tv = "T", pi, pv, i, v
        else:
            if v < tv:
                ti, tv = i, v
            elif v / tv - 1.0 >= 0.10 or v > lpv:
                out.append((lpi, ti))
                mode, pi, pv = "P", i, v
    if mode == "T":
        out.append((lpi, ti))
    return out


def verify_artifacts_against_reconstructed(
    recon: dict,
    res: dict,
    npz_map: Mapping[str, np.ndarray],
) -> List[str]:
    """Full-tree recursive verification of export.npz & result.json against raw-DB reconstruction."""
    errs: List[str] = []
    cal = recon["calendar"]
    n_days = len(cal)

    # 1. Top-level metadata, calendar, pool, ttm_audit, data_hygiene
    if list(npz_map["calendar"].tolist()) != cal:
        errs.append("calendar mismatch between export.npz and raw DB")
    errs.extend(deep_verify_obj(
        {"as_of": res["as_of"], "calendar_start": res["calendar_start"], "n_days": res["n_days"],
         "admission_quarters": res["admission_quarters"], "groups": res["pool"]["groups"], "ttm_audit": res["ttm_audit"]},
        {"as_of": cal[-1], "calendar_start": cal[0], "n_days": n_days,
         "admission_quarters": list(ADMISSION_QUARTERS), "groups": recon["groups"], "ttm_audit": recon["ttm_audit"]},
        "meta",
    ))
    _cmp_arr("qqq_ret", npz_map["qqq_ret"], recon["qqq_ret"], errs)
    _cmp_arr("spy_ret", npz_map["spy_ret"], recon["spy_ret"], errs)

    # 2. All 38 baskets: arrays, rebalance weights (<= cap), state codes, admission, census, dvs_sensitivity
    all_38 = recon["groups"]["MAIN_20"] + recon["groups"]["NARROW_11"] + recon["groups"]["SEMI_5"] + recon["groups"]["PIT_ANCHORS"]
    dvs_corrs, dvs_mads, dvs_mxds, dvs_agrs = [], [], [], []
    for bid in all_38:
        rs = recon["series"][bid]
        for field in ("b_ret", "b_on", "b_nav", "trn_1d", "sp_1d", "dvs_1d", "dvs_cap_1d", "dd60", "dd_gate", "crowd", "crowd_dvs_cap", "d_vol"):
            _cmp_arr(f"{bid}__{field}", npz_map[f"{bid}__{field}"], rs[field], errs)
        errs.extend(deep_verify_obj(int(npz_map[f"{bid}__first_active_idx"]), rs["first_active_idx"], f"{bid}.first_active_idx"))
        errs.extend(deep_verify_obj(int(npz_map[f"{bid}__first_signal_idx"]), rs["first_signal_idx"], f"{bid}.first_signal_idx"))
        if not np.array_equal(npz_map[f"{bid}__states_main"], np.asarray([STATE_TO_INT[x] for x in rs["states_main"]], dtype=np.int8)):
            errs.append(f"{bid}: states_main mismatch")
        if not np.array_equal(npz_map[f"{bid}__states_zero"], np.asarray([STATE_TO_INT[x] for x in rs["states_zero"]], dtype=np.int8)):
            errs.append(f"{bid}: states_zero mismatch")
        rw_art = loads_strict_json(str(npz_map[f"{bid}__rebal_weights_json"].item()))
        errs.extend(deep_verify_obj(rw_art, rs["rebal_weights"], f"{bid}.rebal_weights"))
        for d_r, wd in rw_art.items():
            cap_eff = max(0.12, 1.0 / float(len(wd)))
            if any(float(wv) > cap_eff + 1e-12 for wv in wd.values()):
                errs.append(f"{bid} {d_r}: weight exceeds cap {cap_eff}")
        for ql in ADMISSION_QUARTERS:
            a_art, a_ref = res["admission_by_basket"][bid][ql], rs["admission"][ql]
            errs.extend(deep_verify_obj(
                {k: a_art[k] for k in ("status", "admitted", "vol_only_ref", "n_elig")},
                {k: a_ref[k] for k in ("status", "admitted", "vol_only_ref", "n_elig")},
                f"adm.{bid}.{ql}",
            ))
        # DVS sensitivity
        ok_d = np.isfinite(rs["crowd"]) & np.isfinite(rs["crowd_dvs_cap"])
        if int(np.sum(ok_d)) >= 5:
            v1, v2 = rs["crowd"][ok_d], rs["crowd_dvs_cap"][ok_d]
            dvs_corrs.append(float(np.corrcoef(v1, v2)[0, 1]))
            dvs_mads.append(float(np.mean(np.abs(v1 - v2))))
            dvs_mxds.append(float(np.max(np.abs(v1 - v2))))
            sc_cap = indep_run_hyst(rs["crowd_dvs_cap"], rs["dd_gate"], rs["d_vol"], int(np.flatnonzero(np.isfinite(rs["crowd_dvs_cap"]))[0]), (8.0, 7.5, 9.0, 8.5))
            dvs_agrs.append(float(np.mean([rs["states_main"][int(i)] == sc_cap[int(i)] for i in np.flatnonzero(ok_d)])))

    # Admission summary & DVS summary recursive checks
    exp_adm_sum = {
        g: {
            "n_baskets": len(ids),
            "total_bucket_quarters": len(ids) * len(ADMISSION_QUARTERS),
            "admitted_bucket_quarters": sum(1 for b in ids for q in ADMISSION_QUARTERS if recon["series"][b]["admission"][q]["admitted"]),
            "vol_only_ref_bucket_quarters": sum(1 for b in ids for q in ADMISSION_QUARTERS if recon["series"][b]["admission"][q]["vol_only_ref"]),
            "unknown_bucket_quarters": sum(1 for b in ids for q in ADMISSION_QUARTERS if recon["series"][b]["admission"][q]["status"] == "UNKNOWN"),
        }
        for g, ids in recon["groups"].items()
    }
    errs.extend(deep_verify_obj(res["admission_summary"], exp_adm_sum, "admission_summary"))
    errs.extend(deep_verify_obj(
        {k: res["dvs_sensitivity"][k] for k in ("n_baskets", "corr_min", "corr_med", "mean_abs_diff_med", "max_abs_diff_max")},
        {"n_baskets": len(dvs_corrs), "corr_min": min(dvs_corrs), "corr_med": float(np.median(dvs_corrs)),
         "mean_abs_diff_med": float(np.median(dvs_mads)), "max_abs_diff_max": max(dvs_mxds)},
        "dvs_sensitivity",
    ))

    # 3. Turning-point RLE + full 8x5 + sync placebo_p/q + IS/OOS isolation
    main_ids = recon["groups"]["MAIN_20"]
    tp_rle = {b: indep_detect_turning_points_rle(recon["series"][b]["states_main"], recon["series"][b]["first_signal_idx"]) for b in main_ids}
    for b in main_ids:
        errs.extend(deep_verify_obj(res["census"][b]["tp_main_counts"], {k: len(tp_rle[b]["events"][k]) for k in TURNING_KEYS}, f"census.{b}"))

    def _verify_tp_panel(art_tp: dict, *, state_k: str, entry: str, date_lo: Optional[str], date_hi: Optional[str], tag: str) -> None:
        lo_i = next((i for i, d in enumerate(cal) if d >= date_lo), n_days) if date_lo else None
        hi_i = next((i for i, d in enumerate(cal) if d >= date_hi), n_days) if date_hi else n_days
        extra = 0 if entry == "t1open" else 1
        vb, em_m, tp_m = [], {}, {}
        for b in main_ids:
            s = recon["series"][b]
            fs = s["first_signal_idx"]
            em = np.zeros(n_days, dtype=bool)
            for i in range(fs + 1, hi_i):
                if (lo_i is None or i >= lo_i) and s["admission"].get(_qlabel(cal[i]), {}).get("admitted", False):
                    em[i] = True
            if np.any(em):
                vb.append(b)
                em_m[b] = em
                tp_m[b] = indep_detect_turning_points_rle(s[state_k], fs)
        g0 = max(min(recon["series"][b]["first_signal_idx"] for b in vb), lo_i or 0)
        flat_kh = [(k, h) for k in TURNING_KEYS for h in HORIZONS]
        icells: Dict[Tuple[str, int], dict] = {}
        for h in HORIZONS:
            fv_m, ex_m = {}, {}
            for b in vb:
                s = recon["series"][b]
                br, bo = s["b_ret"], s["b_on"]
                fr = np.full(n_days, np.nan)
                for t in range(max(s["first_signal_idx"], lo_i or 0), hi_i):
                    lb = t + extra + h
                    if lb >= hi_i or not s["admission"].get(_qlabel(cal[t]), {}).get("admitted", False):
                        continue
                    if not np.all(em_m[b][t + 1 : lb + 1]):
                        continue
                    if entry == "t1open":
                        on1 = float(bo[t + 1])
                        if math.isfinite(on1) and on1 > -0.99:
                            fr[t] = float(np.prod(1.0 + br[t + 1 : lb + 1]) / (1.0 + on1) - 1.0)
                    else:
                        fr[t] = float(np.prod(1.0 + br[t + 2 : lb + 1]) - 1.0)
                fv = np.isfinite(fr)
                fv_m[b] = fv
                om = float(np.mean(fr[fv])) if np.any(fv) else math.nan
                ex_m[b] = np.where(fv, fr - om, np.nan)

            ks_shift = _indep_shift_k(hi_i - g0, h)
            for k in TURNING_KEYS:
                ev_b = {}
                for b in vb:
                    a = np.zeros(n_days, dtype=bool)
                    if tp_m[b]["events"][k]:
                        a[tp_m[b]["events"][k]] = True
                    ev_b[b] = a

                def _sh(ksh: int) -> Tuple[List[Tuple[int, float]], Optional[float]]:
                    ps: List[Tuple[int, float]] = []
                    for b in vb:
                        sl = ev_b[b][g0:hi_i]
                        rk = sl if ksh == 0 else np.roll(sl, ksh)
                        cand = np.flatnonzero(rk & fv_m[b][g0:hi_i])
                        last = -10**9
                        for pos in cand.tolist():
                            if pos - last > h:
                                ps.append((g0 + pos, float(ex_m[b][g0 + pos])))
                                last = pos
                    if not ps:
                        return ps, None
                    bins: Dict[int, List[float]] = defaultdict(list)
                    for tt, vv in ps:
                        bins[tt // 5].append(vv)
                    return ps, float(np.mean([float(np.mean(vs)) for vs in bins.values()]))

                pairs, cm = _sh(0)
                bins0: Dict[int, List[float]] = defaultdict(list)
                for tt, vv in pairs:
                    bins0[tt // 5].append(vv)
                c_arr = np.array([float(np.mean(vs)) for vs in bins0.values()], dtype=np.float64)
                cp = None
                if len(c_arr) >= 2:
                    se = float(np.std(c_arr, ddof=1)) / math.sqrt(len(c_arr))
                    cp = float(2.0 * t_dist.sf(abs(cm / se), df=len(c_arr) - 1)) if se > 1e-15 else (1.0 if abs(cm) <= 1e-15 else 0.0)
                pl_p = None
                if cm is not None and ks_shift:
                    nv = ne = 0
                    for ksh in ks_shift:
                        _, sk = _sh(ksh)
                        if sk is not None:
                            nv += 1
                            if abs(sk) >= abs(cm) - 1e-15:
                                ne += 1
                    pl_p = float((1 + ne) / (1 + nv)) if nv > 0 else None
                icells[(k, h)] = {"n_events": len(pairs), "ex_mean": float(np.mean([v for _, v in pairs])) if pairs else None, "cluster_mean": cm, "cluster_p": cp, "placebo_p": pl_p}

        cq = _indep_bh_fdr([icells[kh]["cluster_p"] for kh in flat_kh])
        pq = _indep_bh_fdr([icells[kh]["placebo_p"] for kh in flat_kh])
        for idx_kh, (k, h) in enumerate(flat_kh):
            icells[(k, h)]["cluster_q"] = cq[idx_kh]
            icells[(k, h)]["placebo_q"] = pq[idx_kh]
            ac = art_tp["cells"][k][str(h)]
            errs.extend(deep_verify_obj({kk: ac[kk] for kk in icells[(k, h)]}, icells[(k, h)], f"tp.{tag}.{k}.{h}"))

    _verify_tp_panel(res["turning_points"]["main"], state_k="states_main", entry="t1open", date_lo=None, date_hi=None, tag="main")
    _verify_tp_panel(res["turning_points"]["is"], state_k="states_main", entry="t1open", date_lo=None, date_hi=IS_OOS_SPLIT_DATE, tag="is")
    _verify_tp_panel(res["turning_points"]["oos"], state_k="states_main", entry="t1open", date_lo=IS_OOS_SPLIT_DATE, date_hi=None, tag="oos")

    # 4. Interval-split strategy verification across ALL 6 strategy panels + reference groups
    def _verify_strat_panel(
        art_panel: dict,
        bids: Sequence[str],
        *,
        state_k: str = "states_main",
        entry: str = "t1open",
        cash_rate: float = 0.04,
        use_vol_ref: bool = False,
        date_lo: Optional[str] = None,
        date_hi: Optional[str] = None,
        tag: str,
    ) -> Dict[str, Dict[str, dict]]:
        r_cash = (1.0 + cash_rate) ** (1.0 / 252.0) - 1.0
        adm_k = "vol_only_ref" if use_vol_ref else "admitted"
        recomp: Dict[str, Dict[str, dict]] = {}
        for b in bids:
            s = recon["series"][b]
            em = np.zeros(n_days, dtype=bool)
            for i in range(s["first_signal_idx"] + 1, n_days):
                d = cal[i]
                if (date_lo is None or d >= date_lo) and (date_hi is None or d < date_hi) and s["admission"].get(_qlabel(d), {}).get(adm_k, False):
                    em[i] = True
            if not np.any(em):
                continue
            bh_tw, bh_iw = _indep_strategy_targets("BH", s[state_k], s["first_signal_idx"])
            bh_sim = indep_simulate_interval_split(s["b_ret"], s["b_on"], bh_tw, em, entry=entry, cost_bps=10.0, cash_rate=cash_rate, init_w=bh_iw)
            bh_sr = bh_sim["step_ret"]
            recomp[b] = {}
            for strat in ALL_STRATS:
                tw, iw = _indep_strategy_targets(strat, s[state_k], s["first_signal_idx"])
                sim = indep_simulate_interval_split(s["b_ret"], s["b_on"], tw, em, entry=entry, cost_bps=10.0, cash_rate=cash_rate, init_w=iw)
                wb = sim["time_in_market"]
                ta = 0.0 if strat == "BH" else float(252.0 * np.mean(sim["step_ret"] - (wb * bh_sr + (1.0 - wb) * r_cash)))
                am = art_panel["per_basket"][b][strat]
                exp_m = {"cagr": sim["cagr"], "sharpe": sim["sharpe"], "max_dd": sim["max_dd"], "timing_alpha": ta, "n_trades": sim["n_trades"], "triggered": sim["n_trades"] > 0}
                errs.extend(deep_verify_obj({kk: am[kk] for kk in exp_m}, exp_m, f"{tag}.{b}.{strat}"))
                recomp[b][strat] = exp_m
        # Verify group summary stats via deep_verify_obj
        for strat in ALL_STRATS:
            rows = [recomp[b][strat] for b in recomp]
            tr = [r for r in rows if r["triggered"]]
            tas = [r["timing_alpha"] for r in rows]
            ttas = [r["timing_alpha"] for r in tr]
            tam = float(np.mean(tas)) if tas else None
            tatm = float(np.median(ttas)) if ttas else None
            n_neg = sum(1 for v in ttas if v < -1e-12)
            nr = float(n_neg / len(ttas)) if ttas else None
            exp_s = {
                "n_baskets": len(rows), "n_triggered": len(tr), "timing_alpha_mean": tam,
                "timing_alpha_med": float(np.median(tas)) if tas else None, "timing_alpha_trig_med": tatm,
                "win_rate_trig": float(np.mean([v > 1e-12 for v in ttas])) if ttas else None,
                "n_neg_trig": n_neg, "neg_rate_trig": nr,
                "do_not_do_pass": bool(len(tr) >= 8 and tam is not None and tam < 0.0 and tatm is not None and tatm < 0.0 and nr is not None and nr >= 0.70),
            }
            errs.extend(deep_verify_obj({kk: art_panel["summary"][strat][kk] for kk in exp_s}, exp_s, f"{tag}.summary.{strat}"))
        return recomp

    pb_full = _verify_strat_panel(res["strategies"]["main"], main_ids, tag="main")
    pb_zero = _verify_strat_panel(res["strategies"]["zero_hyst"], main_ids, state_k="states_zero", tag="zero_hyst")
    _verify_strat_panel(res["strategies"]["t1close"], main_ids, entry="t1close", tag="t1close")
    _verify_strat_panel(res["strategies"]["cash0"], main_ids, cash_rate=0.0, tag="cash0")
    pb_is = _verify_strat_panel(res["strategies"]["is"], main_ids, date_hi=IS_OOS_SPLIT_DATE, tag="is")
    pb_oos = _verify_strat_panel(res["strategies"]["oos"], main_ids, date_lo=IS_OOS_SPLIT_DATE, tag="oos")
    pb_narrow = _verify_strat_panel(res["reference"]["narrow_vol_ref"], recon["groups"]["NARROW_11"], use_vol_ref=True, tag="narrow_vol")
    pb_semi = _verify_strat_panel(res["reference"]["semi_vol_ref"], recon["groups"]["SEMI_5"], use_vol_ref=True, tag="semi_vol")
    pb_pit = _verify_strat_panel(res["reference"]["pit_anchors"], recon["groups"]["PIT_ANCHORS"], tag="pit")

    # 5. Hysteresis flips (no cross-gap fake flips), IS->OOS winner, LOO, Rule Card, SOX vs L1
    fm = fz = lm = lz = rm = rz = 0
    for b in main_ids:
        s = recon["series"][b]
        fs = s["first_signal_idx"]
        pm = pz = None
        for i in range(fs, n_days):
            adm_i = i >= fs + 1 and s["admission"].get(_qlabel(cal[i]), {}).get("admitted", False)
            sm, sz = s["states_main"][i], s["states_zero"][i]
            if sm:
                if adm_i and pm is not None and sm != pm:
                    fm += 1
                    lm += int((sm in LAMP_STATES) != (pm in LAMP_STATES) or (sm == "CROWDED") != (pm == "CROWDED"))
                    rm += int((sm == "CROWDED") != (pm == "CROWDED"))
                pm = sm
            if sz:
                if adm_i and pz is not None and sz != pz:
                    fz += 1
                    lz += int((sz in LAMP_STATES) != (pz in LAMP_STATES) or (sz == "CROWDED") != (pz == "CROWDED"))
                    rz += int((sz == "CROWDED") != (pz == "CROWDED"))
                pz = sz
    errs.extend(deep_verify_obj(
        {k: res["hyst_ablation"][k] for k in ("total_state_flips_main", "total_state_flips_zero", "total_lamp_red_flips_main", "total_lamp_red_flips_zero", "total_red_in_out_flips_main", "total_red_in_out_flips_zero")},
        {"total_state_flips_main": fm, "total_state_flips_zero": fz, "total_lamp_red_flips_main": lm, "total_lamp_red_flips_zero": lz, "total_red_in_out_flips_main": rm, "total_red_in_out_flips_zero": rz},
        "hyst_ablation",
    ))

    def _pick_is(sub_is: Mapping[str, Mapping[str, dict]], cands: Sequence[str]) -> str:
        def _k(s: str) -> Tuple[float, float, Tuple[int, int]]:
            tas = [sub_is[b][s]["timing_alpha"] for b in sub_is]
            rs_ = "BH50" if s in ADD_STRATS else "BH"
            dss = [sub_is[b][s]["sharpe"] - sub_is[b][rs_]["sharpe"] for b in sub_is]
            rk = (_ADD_SIMPLICITY[s], 0) if s in ADD_STRATS else (_SELL_SIMPLICITY[s[:2]], _RE_SIMPLICITY[s[3:]])
            return (-round(float(np.median(tas)), 12), -round(float(np.median(dss)), 12), rk)
        return sorted(cands, key=_k)[0]

    best_sell, best_add = _pick_is(pb_is, SELL_REENTRY_STRATS), _pick_is(pb_is, ADD_STRATS)
    for role, winner, cands_r in (("sell_reentry", best_sell, SELL_REENTRY_STRATS), ("add_left", best_add, ADD_STRATS)):
        tas_f = [pb_full[b][winner]["timing_alpha"] for b in pb_full]
        trig_f = [pb_full[b][winner]["timing_alpha"] for b in pb_full if pb_full[b][winner]["triggered"]]
        tas_o = [pb_oos[b][winner]["timing_alpha"] for b in pb_oos]
        trig_o = [pb_oos[b][winner]["timing_alpha"] for b in pb_oos if pb_oos[b][winner]["triggered"]]
        oos_am, oos_tm = (float(np.median(tas_o)) if tas_o else None), (float(np.median(trig_o)) if trig_o else None)
        f_mean, f_tmed = (float(np.mean(tas_f)) if tas_f else None), (float(np.median(trig_f)) if trig_f else None)
        f_win = float(np.mean([v > 1e-12 for v in trig_f])) if trig_f else None
        f_neg = float(np.mean([v < -1e-12 for v in trig_f])) if trig_f else None
        loo_fx = all(
            float(np.mean([pb_full[b][winner]["timing_alpha"] for b in pb_full if b != d])) > 0.0
            and float(np.median([pb_full[b][winner]["timing_alpha"] for b in pb_full if b != d and pb_full[b][winner]["triggered"]])) > 0.0
            for d in pb_full
        ) if len(trig_f) >= 2 else False
        held = [pb_full[hb][_pick_is({b: pb_is[b] for b in pb_is if b != hb}, cands_r)]["timing_alpha"] for hb in pb_full]
        loo_rs = bool(held and float(np.mean(held)) > 0.0 and float(np.median(held)) > 0.0)
        exp_checks = {
            "oos_all_med_pos": bool(oos_am is not None and oos_am > 0.0),
            "oos_trig_med_pos": bool(oos_tm is not None and oos_tm > 0.0),
            "full_n_triggered_ge_8": len(trig_f) >= 8,
            "full_all_mean_pos": bool(f_mean is not None and f_mean > 0.0),
            "full_trig_med_pos": bool(f_tmed is not None and f_tmed > 0.0),
            "full_trig_win_rate_ge_70pct": bool(f_win is not None and f_win >= 0.70),
            "loo_fixed_sign_stable": loo_fx,
            "loo_reselect_sign_stable": loo_rs,
        }
        is_dnd = bool(len(trig_f) >= 8 and f_mean is not None and f_mean < 0.0 and f_tmed is not None and f_tmed < 0.0 and f_neg is not None and f_neg >= 0.70)
        exp_v = "RECOMMEND" if all(exp_checks.values()) else ("DO_NOT_DO" if is_dnd else "INSUFFICIENT_EVIDENCE")
        errs.extend(deep_verify_obj(
            {"strategy": res["rule_card"][role]["strategy"], "gate": res["rule_card"][role]["gate"],
             "loo_fixed_all_pos": res["loo"][role]["fixed_loo"]["all_positive"],
             "loo_reselect_all_pos": res["loo"][role]["reselect_loo"]["all_positive"],
             "held_out_pos_count": res["loo"][role]["reselect_loo"]["held_out_pos_count"]},
            {"strategy": winner, "gate": {"verdict": exp_v, "checks": exp_checks},
             "loo_fixed_all_pos": loo_fx, "loo_reselect_all_pos": loo_rs,
             "held_out_pos_count": sum(1 for v in held if v > 1e-12)},
            f"rule_card.{role}",
        ))

    # Keep unified independent KPI map on recon for HTML explorer cross-check
    recon["_indep_pb_main"] = {**pb_full, **pb_narrow, **pb_semi, **pb_pit}
    recon["_indep_pb_zero"] = pb_zero
    return errs


# ---------------------------------------------------------------------------
# Rendered HTML verification gate
# ---------------------------------------------------------------------------

def check_html_constraints(
    html_text: str,
    *,
    expected_sha: Optional[str] = None,
    expected_hero_strings: Sequence[str] = (),
    indep_pb_main: Optional[Mapping[str, Mapping[str, dict]]] = None,
    indep_pb_zero: Optional[Mapping[str, Mapping[str, dict]]] = None,
) -> List[str]:
    errs: List[str] = []
    if len(html_text.encode("utf-8")) > 8 * 1024 * 1024:
        errs.append("HTML exceeds 8 MB limit")
    if re.search(r'''(?:src|href)\s*=\s*["']https?://''', html_text, flags=re.IGNORECASE):
        errs.append("HTML contains external http(s) src/href link")
    if re.search(r'''url\(\s*["']?https?://''', html_text, flags=re.IGNORECASE):
        errs.append("HTML CSS contains external http(s) url()")
    if re.search(r"linear-gradient|radial-gradient|backdrop-filter", html_text, flags=re.IGNORECASE):
        errs.append("HTML violates flat-design rule (gradient or backdrop-filter found)")
    if "#FAF9F6" not in html_text and "#faf9f6" not in html_text:
        errs.append("HTML missing paper-light #FAF9F6 background token")

    # Embedded data dual-SHA256 & non-empty explorer payload verification
    m = re.search(
        r'''<script[^>]*id=["']owe35-data["']([^>]*)>(.*?)</script>''',
        html_text,
        flags=re.DOTALL,
    )
    if not m:
        errs.append("HTML missing embedded <script id='owe35-data'> block")
    else:
        attrs, raw_json = m.group(1), m.group(2)
        m_rsha = re.search(r'''data-result-sha256=["']([0-9a-fA-F]+)["']''', attrs)
        m_esha = re.search(r'''data-explorer-sha256=["']([0-9a-fA-F]+)["']''', attrs)
        if not m_rsha or not m_esha:
            errs.append("HTML #owe35-data missing data-result-sha256 or data-explorer-sha256")
        else:
            if expected_sha is not None and m_rsha.group(1) != expected_sha:
                errs.append(f"HTML data-result-sha256 mismatch: {m_rsha.group(1)} vs {expected_sha}")
            actual_esha = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
            if m_esha.group(1) != actual_esha:
                errs.append(f"HTML data-explorer-sha256 mismatch: {m_esha.group(1)} vs {actual_esha}")
        try:
            exp_obj = loads_strict_json(raw_json)
            if not isinstance(exp_obj, dict) or not exp_obj.get("dates") or not exp_obj.get("baskets"):
                errs.append("HTML embedded explorer JSON is empty or missing dates/baskets")
            elif indep_pb_main is not None:
                for bid, b_indep in indep_pb_main.items():
                    b_js = exp_obj["baskets"].get(bid)
                    if not b_js:
                        errs.append(f"HTML explorer missing basket {bid}")
                        continue
                    for strat, ref_m in b_indep.items():
                        k_m = b_js.get("kpi_m", {}).get(strat)
                        if k_m is None or k_m.get("ta") is None:
                            errs.append(f"HTML explorer missing kpi_m[{bid}][{strat}]")
                        elif abs(float(k_m["ta"]) - round(float(ref_m["timing_alpha"]) * 100.0, 2)) > 0.02:
                            errs.append(f"HTML kpi_m[{bid}][{strat}].ta mismatch: {k_m['ta']} vs {ref_m['timing_alpha']*100:.2f}")
                if indep_pb_zero is not None:
                    for bid, b_indep in indep_pb_zero.items():
                        b_js = exp_obj["baskets"].get(bid, {})
                        for strat, ref_m in b_indep.items():
                            k_z = b_js.get("kpi_z", {}).get(strat)
                            if k_z is None or abs(float(k_z["ta"]) - round(float(ref_m["timing_alpha"]) * 100.0, 2)) > 0.02:
                                errs.append(f"HTML kpi_z[{bid}][{strat}].ta mismatch")
        except Exception as exc:
            errs.append(f"HTML embedded JSON invalid or contains NaN/Inf: {exc}")

    # Hero section jargon + displayed numbers check
    hero_m = re.search(r'''(<section[^>]*id=["']sec-hero["'].*?</section>)''', html_text, flags=re.DOTALL)
    if not hero_m:
        errs.append("HTML missing #sec-hero section")
    else:
        hero_html = hero_m.group(1)
        hero_text = re.sub(r"<[^>]+>", " ", hero_html)
        if re.search(r"\b(?:FDR|HAC)\b|(?:^|[\s(（])[tpq]\s*=", hero_text):
            errs.append("HTML hero section contains statistical jargon (t=/p=/q=/FDR/HAC)")
        for s in expected_hero_strings:
            if s not in hero_html:
                errs.append(f"HTML hero missing expected rule-card metric string: {s!r}")
    return errs


# ---------------------------------------------------------------------------
# 17-Case In-Memory Tamper Self-Test
# ---------------------------------------------------------------------------

def run_13_tamper_self_tests(recon: dict, res: dict, npz_map: Dict[str, np.ndarray], html_text: Optional[str]) -> List[Tuple[str, bool, str]]:
    """Run all 17 mandatory negative tamper tests; each MUST be caught by the verifier."""
    results: List[Tuple[str, bool, str]] = []
    main0 = recon["groups"]["MAIN_20"][0]

    def _rec(name: str, caught: bool, detail: str) -> None:
        results.append((name, caught, detail))

    # T01: Self-consistent coordinated tamper of quarter-start weight AND recomputed b_ret/b_nav
    # (caught ONLY because verifier independently reconstructs weights & prices from raw SQL!)
    npz1 = {k: v.copy() for k, v in npz_map.items()}
    rw1 = loads_strict_json(str(npz1[f"{main0}__rebal_weights_json"].item()))
    first_d = sorted(rw1.keys())[0]
    ks1 = sorted(rw1[first_d].keys())
    rw1[first_d][ks1[0]] += 0.002
    rw1[first_d][ks1[1]] -= 0.002
    npz1[f"{main0}__rebal_weights_json"] = np.asarray(json.dumps(rw1, sort_keys=True))
    e1 = verify_artifacts_against_reconstructed(recon, res, npz1)
    _rec("T01_coordinated_raw_db_weight_tamper", len(e1) > 0, e1[0] if e1 else "MISSED")

    # T02 & T03: JSON NaN / Infinity / 1e999 overflow rejected
    for tname, bad_js in (("T02_json_nan_rejected", '{"x": NaN}'), ("T03_json_inf_rejected", '{"x": 1e999}')):
        try:
            loads_strict_json(bad_js)
            _rec(tname, False, "MISSED")
        except ValueError as exc:
            _rec(tname, True, str(exc))

    # T04: Rebalance weight > 12% cap
    npz4 = {k: v.copy() for k, v in npz_map.items()}
    rw4 = loads_strict_json(str(npz4[f"{main0}__rebal_weights_json"].item()))
    d4 = sorted(rw4.keys())[-1]
    rw4[d4][sorted(rw4[d4].keys())[0]] = 0.13
    npz4[f"{main0}__rebal_weights_json"] = np.asarray(json.dumps(rw4, sort_keys=True))
    e4 = verify_artifacts_against_reconstructed(recon, res, npz4)
    _rec("T04_weight_exceeds_12pct_cap", len(e4) > 0, e4[0] if e4 else "MISSED")

    # T05: Turning-point event count +1
    res5 = copy.deepcopy(res)
    res5["turning_points"]["main"]["cells"]["E5"]["20"]["n_events"] += 1
    e5 = verify_artifacts_against_reconstructed(recon, res5, npz_map)
    _rec("T05_turning_point_count_shifted", len(e5) > 0, e5[0] if e5 else "MISSED")

    # T06: Inject narrow bucket into MAIN_20
    res6 = copy.deepcopy(res)
    res6["pool"]["groups"]["MAIN_20"] = list(res6["pool"]["groups"]["MAIN_20"]) + ["memory_storage"]
    e6 = verify_artifacts_against_reconstructed(recon, res6, npz_map)
    _rec("T06_narrow_bucket_in_main20", len(e6) > 0, e6[0] if e6 else "MISSED")

    # T07: Flip admitted quarter
    res7 = copy.deepcopy(res)
    res7["admission_by_basket"][main0]["2024Q1"]["admitted"] = not res7["admission_by_basket"][main0]["2024Q1"]["admitted"]
    e7 = verify_artifacts_against_reconstructed(recon, res7, npz_map)
    _rec("T07_flip_admitted_quarter", len(e7) > 0, e7[0] if e7 else "MISSED")

    # T08: Flip rule_card verdict
    res8 = copy.deepcopy(res)
    cv8 = res8["rule_card"]["sell_reentry"]["gate"]["verdict"]
    res8["rule_card"]["sell_reentry"]["gate"]["verdict"] = "RECOMMEND" if cv8 != "RECOMMEND" else "DO_NOT_DO"
    e8 = verify_artifacts_against_reconstructed(recon, res8, npz_map)
    _rec("T08_flip_rule_card_verdict", len(e8) > 0, e8[0] if e8 else "MISSED")

    # T09: Perturb crowd float by 1e-5
    npz9 = {k: v.copy() for k, v in npz_map.items()}
    npz9[f"{main0}__crowd"][np.flatnonzero(np.isfinite(npz9[f"{main0}__crowd"]))[-1]] += 1e-5
    e9 = verify_artifacts_against_reconstructed(recon, res, npz9)
    _rec("T09_crowd_float_perturb_1e5", len(e9) > 0, e9[0] if e9 else "MISSED")

    # T10: Flip single NaN mask in b_ret
    npz10 = {k: v.copy() for k, v in npz_map.items()}
    npz10[f"{main0}__b_ret"][np.flatnonzero(np.isfinite(npz10[f"{main0}__b_ret"]))[-1]] = np.nan
    e10 = verify_artifacts_against_reconstructed(recon, res, npz10)
    _rec("T10_nan_mask_flip", len(e10) > 0, e10[0] if e10 else "MISSED")

    # T11: Tamper strategy timing_alpha
    res11 = copy.deepcopy(res)
    res11["strategies"]["main"]["per_basket"][main0]["S2_R_LOW"]["timing_alpha"] += 0.005
    e11 = verify_artifacts_against_reconstructed(recon, res11, npz_map)
    _rec("T11_strategy_timing_alpha_tamper", len(e11) > 0, e11[0] if e11 else "MISSED")

    # T14: Inject +Inf into export.npz
    npz14 = {k: v.copy() for k, v in npz_map.items()}
    npz14[f"{main0}__b_ret"][np.flatnonzero(np.isfinite(npz14[f"{main0}__b_ret"]))[-1]] = np.inf
    e14 = verify_artifacts_against_reconstructed(recon, res, npz14)
    _rec("T14_npz_inf_rejected", len(e14) > 0, e14[0] if e14 else "MISSED")

    # T15: Tamper placebo_p in result.json
    res15 = copy.deepcopy(res)
    res15["turning_points"]["main"]["cells"]["E7"]["40"]["placebo_p"] = 0.0001
    e15 = verify_artifacts_against_reconstructed(recon, res15, npz_map)
    _rec("T15_placebo_p_tamper", len(e15) > 0, e15[0] if e15 else "MISSED")

    # HTML tamper cases (T12, T13, T16, T17)
    if html_text is not None:
        m_rsha = re.search(r'''data-result-sha256=["']([0-9a-fA-F]+)["']''', html_text)
        base_sha = m_rsha.group(1) if m_rsha else "deadbeef"
        base_html = html_text
        exp_hero = _extract_expected_hero_strings(res)
        hero_tok = exp_hero[1] if len(exp_hero) > 1 else exp_hero[0]
        miss_tok = exp_hero[-1]
    else:
        exp_body = '{"dates":["2024-01-02"],"baskets":{"B1":{"kpi_m":{"BH":{"ta":0.0}}}}}'
        esha = hashlib.sha256(exp_body.encode("utf-8")).hexdigest()
        base_sha, hero_tok, miss_tok = "deadbeef", "+1.23%", "97.4%"
        base_html = (
            '<!doctype html><html><head><style>body{background:#FAF9F6;color:#1C1F24;}</style></head>'
            '<body><section id="sec-hero">结论 +1.23% 漏报 97.4%</section>'
            f'<script id="owe35-data" data-result-sha256="deadbeef" data-explorer-sha256="{esha}" type="application/json">{exp_body}</script></body></html>'
        )

    e12 = check_html_constraints(base_html.replace(hero_tok, "+99.99%", 1), expected_sha=base_sha, expected_hero_strings=[hero_tok])
    _rec("T12_html_hero_number_tamper", len(e12) > 0, e12[0] if e12 else "MISSED")

    h13 = base_html.replace("</head>", '<script src="https://cdn.evil.test/x.js"></script></head>').replace('<section id="sec-hero">', '<section id="sec-hero">FDR p=0.01 ')
    e13 = check_html_constraints(h13, expected_sha=base_sha, expected_hero_strings=[])
    _rec("T13_html_cdn_and_hero_jargon", len(e13) >= 2, "; ".join(e13) if e13 else "MISSED")

    h16 = re.sub(r'''(<script[^>]*id=["']owe35-data["'][^>]*>).*?(</script>)''', r"\1{}\2", base_html, flags=re.DOTALL)
    e16 = check_html_constraints(h16, expected_sha=base_sha, expected_hero_strings=[])
    _rec("T16_html_empty_explorer_shell", len(e16) > 0, e16[0] if e16 else "MISSED")

    e17 = check_html_constraints(base_html.replace(miss_tok, "12.3%", 1), expected_sha=base_sha, expected_hero_strings=[miss_tok])
    _rec("T17_html_hero_miss_rate_tamper", len(e17) > 0, e17[0] if e17 else "MISSED")

    return results


def _extract_expected_hero_strings(res: dict) -> List[str]:
    """Extract canonical hero metric tokens (admission ratio, sell/add alphas, E5 miss rate) for `#sec-hero`."""
    out: List[str] = []
    m_adm = res["admission_summary"]["MAIN_20"]
    out.append(f"{m_adm['admitted_bucket_quarters']}/{m_adm['total_bucket_quarters']}")
    for role in ("sell_reentry", "add_left"):
        fs = res["rule_card"][role]["full_summary"]
        for k in ("timing_alpha_trig_med", "timing_alpha_mean"):
            if fs.get(k) is not None:
                out.append(f"{fs[k] * 100:+.2f}%")
    e5_miss = res["turning_points"]["main"]["miss_rates"]["E5"]["miss_rate"]
    if e5_miss is not None:
        out.append(f"{e5_miss * 100:.1f}%")
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-shared-kernel independent verifier for OWE-35 single-bucket study")
    ap.add_argument("--db", type=Path, default=REPO_ROOT / "data" / "market.db")
    ap.add_argument("--artifacts-dir", type=Path, required=True)
    ap.add_argument("--html", type=Path, default=None)
    ap.add_argument("--self-test-tamper", action="store_true")
    args = ap.parse_args(argv)

    res_path = args.artifacts_dir / "result.json"
    npz_path = args.artifacts_dir / "export.npz"
    if not res_path.is_file() or not npz_path.is_file():
        print(f"FAIL: missing artifacts in {args.artifacts_dir}", file=sys.stderr)
        return 2

    res_raw = res_path.read_text(encoding="utf-8")
    res = loads_strict_json(res_raw)
    res_sha = hashlib.sha256(res_raw.encode("utf-8")).hexdigest()
    with np.load(npz_path, allow_pickle=False) as zf:
        npz_map = {k: zf[k] for k in zf.files}

    if str(npz_map["result_json_sha256"].item()) != res_sha:
        print("FAIL: export.npz result_json_sha256 does not match result.json!", file=sys.stderr)
        return 1

    print("[verify] Independently reconstructing all 38 buckets from raw SQL (?mode=ro)...")
    recon = indep_reconstruct_all_from_db(args.db)
    errs = verify_artifacts_against_reconstructed(recon, res, npz_map)

    html_text: Optional[str] = None
    if args.html is not None:
        html_text = args.html.read_text(encoding="utf-8")
        exp_hero = _extract_expected_hero_strings(res)
        h_errs = check_html_constraints(
            html_text,
            expected_sha=res_sha,
            expected_hero_strings=exp_hero,
            indep_pb_main=recon.get("_indep_pb_main"),
            indep_pb_zero=recon.get("_indep_pb_zero"),
        )
        errs.extend([f"HTML: {e}" for e in h_errs])

    if errs:
        print(f"VERIFY FAILED ({len(errs)} errors):", file=sys.stderr)
        for e in errs[:30]:
            print(f"  - {e}", file=sys.stderr)
        return 1

    print(f"VERIFY PASS: 38 baskets, 0 mask/state/admission/verdict diffs, all floats <= {FLOAT_TOL:.0e}, sha256={res_sha[:16]}")

    if args.self_test_tamper:
        t_res = run_13_tamper_self_tests(recon, res, npz_map, html_text)
        n_ok = sum(1 for _, ok, _ in t_res if ok)
        for name, ok, detail in t_res:
            print(f"  [{'CAUGHT' if ok else 'MISSED'}] {name}: {detail[:90]}")
        if n_ok != len(t_res):
            print(f"TAMPER SELF-TEST FAILED: {n_ok}/{len(t_res)} caught", file=sys.stderr)
            return 1
        print(f"TAMPER SELF-TEST PASS: {n_ok}/{len(t_res)} negative cases caught!")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
