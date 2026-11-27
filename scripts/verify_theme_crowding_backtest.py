#!/usr/bin/env python3
"""Heterogeneous independent verifier for Theme Crowding V2.2 Backtest (Task 6).

Hard isolation rule: MUST NOT import any `backtest.theme_crowding` module.
Uses:
- Strict JSON non-finite rejection (`NaN`/`Infinity`) and schema/type checks.
- `math.log1p` + nested-loop drawdown checks on state tables.
- Explicit dummy-variable fixed effects via `np.linalg.lstsq`, explicit T x T
  Bartlett matrix quadratic form `h @ W @ h`, independent BH-FDR, and `np.roll` placebo.
- Closed-form piecewise-segmented strategy & equal-sleeve verification.
- Optional read-only `market.db` anchor (SPY price/open, QQQ corr > 0.97, SOX corr > 0.90).
- Built-in 10-case tamper negative `--self-test`.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from scipy.stats import t as t_dist

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.research.prosperity_health import PriceBook  # noqa: E402
from src.data.market_store import MarketStore  # noqa: E402

POOLS: Dict[str, Tuple[str, ...]] = {
    "PIT_CORE_5": ("SOX", "QQQ", "MEMORY", "SEMI_EQUIP", "HYPERSCALERS"),
    "TIER_A_ETF_PIT_2": ("SOX", "QQQ"),
    "TIER_B_CURATED_3": ("MEMORY", "SEMI_EQUIP", "HYPERSCALERS"),
    "ALL_7": ("SOX", "QQQ", "MEMORY", "SEMI_EQUIP", "HYPERSCALERS", "IGV", "XLF"),
}
SINGLE_STRATEGIES = ("BH", "EXIT_LAMP", "EXIT_RED", "HALF_LAMP", "LADDER", "TRIM_WAIT_LOW")
COST_GRID_BPS = (0.0, 5.0, 10.0, 25.0, 50.0)
CASH_GRID = (("4.0%", 0.04), ("0.0%", 0.0))
ENTRY_GRID = ("t1open", "tclose", "t1close")


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {token}")


def _loads_strict(raw_bytes: bytes) -> Any:
    return json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_non_finite)


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _check_required_schema(res: Any, data: Any) -> List[dict]:
    failures: List[dict] = []

    def _fail(check: str, detail: str) -> None:
        failures.append({"check": check, "detail": detail})

    if not isinstance(res, dict) or not isinstance(data, dict):
        _fail("schema_root", "Root result/data must be JSON objects")
        return failures

    for key in ("meta", "verdicts", "panorama", "track1", "track2", "track3"):
        if key not in res:
            _fail("schema_required_key", f"Missing top-level result key: {key}")

    for key in ("calendar", "n_days", "spy_ret", "spy_on", "baskets"):
        if key not in data:
            _fail("schema_required_data_key", f"Missing top-level data key: {key}")

    if failures:
        return failures

    meta = res["meta"]
    for key in ("version", "as_of", "n_days", "data_sha256", "pools", "hygiene"):
        if key not in meta:
            _fail("schema_required_key", f"Missing meta.{key}")
    if "n_days" in meta and not _is_strict_int(meta["n_days"]):
        _fail("int_type", "meta.n_days must be strict int")
    if "n_days" in data and not _is_strict_int(data["n_days"]):
        _fail("int_type", "data.n_days must be strict int")

    verdicts = res["verdicts"]
    if "roles" not in verdicts or "decision_card" not in verdicts:
        _fail("schema_required_key", "Missing verdicts.roles or verdicts.decision_card")
    else:
        for rk in ("thermometer", "low_split", "hard_timing", "partial_harvest"):
            if rk not in verdicts["roles"]:
                _fail("schema_required_key", f"Missing verdicts.roles.{rk}")
        for ck in ("one_liner", "confidence_and_evidence", "action_for_boss", "invalidation_conditions", "prior_vs_posterior"):
            if ck not in verdicts["decision_card"]:
                _fail("schema_required_key", f"Missing verdicts.decision_card.{ck}")

    t1 = res["track1"]
    for key in ("confirmatory_tests", "left_tail_tests", "state_tables", "episodes", "lamp_ledger"):
        if key not in t1:
            _fail("schema_required_key", f"Missing track1.{key}")
    if isinstance(t1.get("left_tail_tests"), dict):
        for lk in ("mdd15_20", "mdd15_60"):
            if lk not in t1["left_tail_tests"]:
                _fail("schema_required_key", f"Missing track1.left_tail_tests.{lk}")
    if isinstance(t1.get("episodes"), dict):
        el = t1["episodes"].get("enter_lamp")
        if not isinstance(el, dict) or "20" not in el or "60" not in el:
            _fail("schema_required_key", "Missing track1.episodes.enter_lamp['20'/'60']")
    if isinstance(t1.get("confirmatory_tests"), list):
        c_ids = [x.get("id") for x in t1["confirmatory_tests"] if isinstance(x, dict)]
        if set(c_ids) != {f"C{k}" for k in range(1, 9)}:
            _fail("schema_required_key", f"confirmatory_tests IDs mismatch: {c_ids}")
        for item in t1["confirmatory_tests"]:
            for ik in ("beta", "se", "p_val", "p_bh", "p_placebo_2s", "ci90_lo", "ci90_hi", "mde80", "delta_neg", "verdict"):
                if ik not in item:
                    _fail("schema_required_key", f"Missing {item.get('id')}.{ik}")
            for int_k in ("df", "n_obs", "n_active_days", "n_comp", "n_same_sign", "k_placebo"):
                if int_k in item and not _is_strict_int(item[int_k]):
                    _fail("int_type", f"{item.get('id')}.{int_k} must be strict int")

    for k in ("single_baskets", "composites", "strategy_placebo", "cross_rotation"):
        if k not in res["track2"]:
            _fail("schema_required_key", f"Missing track2.{k}")
    if isinstance(res["track2"].get("strategy_placebo"), dict):
        for sk in ("EXIT_LAMP", "HALF_LAMP"):
            if sk not in res["track2"]["strategy_placebo"]:
                _fail("schema_required_key", f"Missing track2.strategy_placebo.{sk}")

    for k in ("ablation", "perturbations"):
        if k not in res["track3"]:
            _fail("schema_required_key", f"Missing track3.{k}")
    if isinstance(res["track3"].get("ablation"), dict):
        for av in ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL"):
            if av not in res["track3"]["ablation"]:
                _fail("schema_required_key", f"Missing track3.ablation.{av}")

    if isinstance(data.get("baskets"), dict):
        for code in POOLS["ALL_7"]:
            bd = data["baskets"].get(code)
            if not isinstance(bd, dict) or "sub_raw" not in bd:
                _fail("schema_required_data_key", f"Missing data.baskets.{code}.sub_raw")
            elif isinstance(bd["sub_raw"], dict):
                for srk in ("mom", "exvol", "exvol_ug", "dvshare", "turn", "val", "val500"):
                    if srk not in bd["sub_raw"]:
                        _fail("schema_required_data_key", f"Missing data.baskets.{code}.sub_raw.{srk}")

    return failures


def _het_forward(
    ret: np.ndarray,
    on: np.ndarray,
    horizon: int,
    entry: str,
) -> Tuple[np.ndarray, np.ndarray]:
    """Independent forward return & max drawdown using math.log1p + explicit double loop."""
    n = len(ret)
    fwd_ret = np.full(n, np.nan, dtype=float)
    fwd_mdd = np.full(n, np.nan, dtype=float)

    for t in range(n):
        if entry == "tclose":
            if t + horizon >= n:
                break
            seg = ret[t + 1 : t + horizon + 1]
            if not (np.all(np.isfinite(seg)) and np.all(seg > -1.0)):
                continue
            path = [1.0]
            log_acc = 0.0
            for r in seg:
                log_acc += math.log1p(float(r))
                path.append(math.exp(log_acc))
        elif entry == "t1open":
            if t + horizon >= n:
                break
            on_v = float(on[t + 1])
            if not (math.isfinite(on_v) and on_v > -0.99):
                continue
            seg = ret[t + 1 : t + horizon + 1]
            if not (np.all(np.isfinite(seg)) and np.all(seg > -1.0)):
                continue
            log_p0 = math.log1p(on_v)
            path = [1.0]
            log_acc = 0.0
            for r in seg:
                log_acc += math.log1p(float(r))
                path.append(math.exp(log_acc - log_p0))
        else:  # t1close
            if t + 1 + horizon >= n:
                break
            seg = ret[t + 2 : t + 2 + horizon]
            if not (np.all(np.isfinite(seg)) and np.all(seg > -1.0)):
                continue
            path = [1.0]
            log_acc = 0.0
            for r in seg:
                log_acc += math.log1p(float(r))
                path.append(math.exp(log_acc))

        fwd_ret[t] = path[-1] - 1.0
        # Explicit nested-style peak-tracking loop for max drawdown
        mdd = 0.0
        for j in range(len(path)):
            peak = path[0]
            for k in range(1, j + 1):
                if path[k] > peak:
                    peak = path[k]
            dd = path[j] / peak - 1.0
            if dd < mdd:
                mdd = dd
        fwd_mdd[t] = mdd

    return fwd_ret, fwd_mdd


def _het_panel_lstsq_bartlett(
    d_by_b: Mapping[str, np.ndarray],
    y_by_b: Mapping[str, np.ndarray],
    horizon: int,
) -> dict:
    """Explicit FE dummy OLS via np.linalg.lstsq + T x T Bartlett quadratic form h @ W @ h."""
    active_b: List[Tuple[str, np.ndarray, np.ndarray, np.ndarray]] = []
    diffs: Dict[str, Optional[float]] = {}

    for code in d_by_b:
        d_a = d_by_b[code]
        y_a = y_by_b[code]
        idx = np.flatnonzero(np.isfinite(d_a) & np.isfinite(y_a))
        if len(idx) == 0:
            diffs[code] = None
            continue
        dv = d_a[idx]
        yv = y_a[idx]
        m1 = dv == 1.0
        m0 = dv == 0.0
        diffs[code] = float(np.mean(yv[m1]) - np.mean(yv[m0])) if (np.any(m1) and np.any(m0)) else None
        if len(idx) >= 2 and 0.0 < float(np.sum(dv)) < float(len(idx)):
            active_b.append((code, idx, dv, yv))

    n_comp = sum(1 for v in diffs.values() if v is not None)
    if not active_b:
        return {"beta": None, "se": None, "p_val": None, "ci90_lo": None, "ci90_hi": None, "mde80": None, "delta_neg": None, "n_comp": n_comp, "n_same_sign": 0}

    n_b = len(active_b)
    n_obs = sum(len(x[1]) for x in active_b)
    X = np.zeros((n_obs, n_b + 1), dtype=float)
    Y = np.zeros(n_obs, dtype=float)
    all_t: List[np.ndarray] = []
    d_tilde_rows: List[np.ndarray] = []
    y_tilde_sq_sum = 0.0

    row_ptr = 0
    for b_col, (_, idx, dv, yv) in enumerate(active_b):
        m = len(idx)
        X[row_ptr : row_ptr + m, b_col] = 1.0
        X[row_ptr : row_ptr + m, n_b] = dv
        Y[row_ptr : row_ptr + m] = yv
        all_t.append(idx)
        d_tilde_rows.append(dv - float(np.mean(dv)))
        yv_tilde = yv - float(np.mean(yv))
        y_tilde_sq_sum += float(np.dot(yv_tilde, yv_tilde))
        row_ptr += m

    q_xx = sum(float(np.dot(dt, dt)) for dt in d_tilde_rows)
    if q_xx <= 1e-12:
        return {"beta": None, "se": None, "p_val": None, "ci90_lo": None, "ci90_hi": None, "mde80": None, "delta_neg": None, "n_comp": n_comp, "n_same_sign": 0}

    coef, *_ = np.linalg.lstsq(X, Y, rcond=None)
    beta = float(coef[n_b])
    resid = Y - X @ coef

    sd_within = math.sqrt(max(0.0, y_tilde_sq_sum) / max(1, n_obs - n_b))
    delta_neg = 0.25 * sd_within

    t_cat = np.concatenate(all_t)
    d_tilde_cat = np.concatenate(d_tilde_rows)
    t_min = int(np.min(t_cat))
    t_max = int(np.max(t_cat))
    span_t = t_max - t_min + 1
    h = np.zeros(span_t, dtype=float)
    active_days = np.zeros(span_t, dtype=bool)
    for t_i, dt_v, r_v in zip(t_cat, d_tilde_cat, resid):
        u = int(t_i) - t_min
        h[u] += float(dt_v * r_v)
        active_days[u] = True

    lag_l = min(max(0, horizon - 1), max(0, span_t - 1))
    idx_grid = np.arange(span_t)
    dist = np.abs(idx_grid[:, None] - idx_grid[None, :])
    W = np.where(dist <= lag_l, 1.0 - dist / float(lag_l + 1), 0.0)
    omega = float(h @ W @ h)
    se = math.sqrt(max(0.0, omega)) / q_xx
    df = max(1, (int(np.sum(active_days)) // max(1, horizon)) - 1)

    if se <= 1e-15:
        if abs(beta) <= 1e-15:
            t_stat, p_val = 0.0, 1.0
        else:
            t_stat, p_val = math.copysign(1e12, beta), 0.0
    else:
        t_stat = beta / se
        p_val = float(2.0 * t_dist.sf(abs(t_stat), df=df))

    t95 = float(t_dist.ppf(0.95, df=df))
    ci90_lo = beta - t95 * se
    ci90_hi = beta + t95 * se
    mde80 = (float(t_dist.ppf(0.975, df=df)) + float(t_dist.ppf(0.80, df=df))) * se
    n_same = 0 if abs(beta) <= 1e-15 else sum(1 for dv in diffs.values() if dv is not None and dv * beta > 0.0)
    return {
        "beta": beta,
        "se": se,
        "t_stat": t_stat,
        "p_val": p_val,
        "ci90_lo": ci90_lo,
        "ci90_hi": ci90_hi,
        "mde80": mde80,
        "delta_neg": delta_neg,
        "n_comp": n_comp,
        "n_same_sign": n_same,
        "df": df,
    }


def _het_bh_adjust(p_vals: Sequence[Optional[float]]) -> List[Optional[float]]:
    n = len(p_vals)
    clean = [1.0 if p is None else float(p) for p in p_vals]
    order = sorted(range(n), key=lambda idx: clean[idx])
    adj = [1.0] * n
    run_min = 1.0
    for rev_pos, orig_i in enumerate(reversed(order)):
        rank = n - rev_pos
        cand = min(1.0, clean[orig_i] * n / float(rank))
        run_min = min(run_min, cand)
        adj[orig_i] = run_min
    return [None if p is None else adj[i] for i, p in enumerate(p_vals)]


def _het_placebo_2s(
    obs_beta: Optional[float],
    baskets_data: Mapping[str, Mapping[str, Any]],
    group_kind: str,
    y_by_b: Mapping[str, np.ndarray],
    horizon: int,
) -> Optional[float]:
    if obs_beta is None:
        return None
    valid_idxs = {c: np.flatnonzero(np.asarray(bf["valid"], dtype=bool)) for c, bf in baskets_data.items()}
    n_min = min(len(v) for v in valid_idxs.values())
    g = max(horizon + 1, 25)
    if n_min - g < g:
        return None

    state_arrs = {c: np.asarray(bf["states"], dtype=object) for c, bf in baskets_data.items()}
    betas_perm: List[float] = []
    for k in range(g, n_min - g + 1):
        q_xx = 0.0
        q_xy = 0.0
        for c, st_arr in state_arrs.items():
            vi = valid_idxs[c]
            rolled = np.roll(st_arr[vi], k)
            if group_kind == "hot_vs_rest":
                d_sub = np.array([1.0 if s in {"WARM", "CROWDED"} else 0.0 for s in rolled], dtype=float)
            else:
                d_sub = np.array([1.0 if s == "PULLBACK_HIGHVOL" else (0.0 if s == "COLD" else np.nan) for s in rolled], dtype=float)
            y_sub = y_by_b[c][vi]
            m = np.isfinite(d_sub) & np.isfinite(y_sub)
            nv = int(np.sum(m))
            if nv < 2:
                continue
            dv = d_sub[m]
            sd = float(np.sum(dv))
            if not (0.0 < sd < float(nv)):
                continue
            yv = y_sub[m]
            dt = dv - sd / nv
            yt = yv - float(np.mean(yv))
            q_xx += float(np.dot(dt, dt))
            q_xy += float(np.dot(dt, yt))
        if q_xx > 1e-12:
            betas_perm.append(q_xy / q_xx)

    if not betas_perm:
        return None
    arr = np.asarray(betas_perm, dtype=float)
    return float((1 + int(np.sum(np.abs(arr) >= abs(obs_beta) - 1e-15))) / (1 + len(arr)))


def _build_targets_piecewise(rule: str, states: Sequence[str], start_idx: int) -> List[Optional[float]]:
    n = len(states)
    w_arr: List[Optional[float]] = [None] * n
    cur_trim = 1.0
    for t in range(start_idx, n):
        st = states[t]
        if rule == "BH":
            w_arr[t] = 1.0
            continue
        if not st:
            continue
        if rule == "EXIT_LAMP":
            w_arr[t] = 0.0 if st in {"WARM", "CROWDED"} else 1.0
        elif rule == "EXIT_RED":
            w_arr[t] = 0.0 if st == "CROWDED" else 1.0
        elif rule == "HALF_LAMP":
            w_arr[t] = 0.5 if st in {"WARM", "CROWDED"} else 1.0
        elif rule == "LADDER":
            w_arr[t] = 0.0 if st == "CROWDED" else (0.5 if st == "WARM" else 1.0)
        else:  # TRIM_WAIT_LOW
            if st in {"WARM", "CROWDED"}:
                cur_trim = 0.5
            elif st in {"COLD", "LOW_MILD"}:
                cur_trim = 1.0
            w_arr[t] = cur_trim
    return w_arr


def _het_piecewise_single_strategy(
    ret: np.ndarray,
    on: np.ndarray,
    states: Sequence[str],
    start_idx: int,
    rule: str,
    entry: str,
    cost_bps: float,
    cash_rate_annual: float,
) -> dict:
    """Closed-form piecewise constant-target segment simulator (no day-by-day simulator loop)."""
    n_days = len(ret)
    r_clean = np.where(np.isfinite(ret), ret, 0.0)
    targets = _build_targets_piecewise(rule, states, start_idx)
    c = cost_bps * 1e-4
    r_cash = (1.0 + cash_rate_annual) ** (1.0 / 252.0) - 1.0

    # Identify signal indices t in [start_idx .. n_days - 2] where target changes
    transitions: List[Tuple[int, float]] = []
    active_w = 1.0
    for t in range(start_idx, n_days - 1):
        wt = targets[t]
        if wt is not None and abs(wt - active_w) > 1e-12:
            transitions.append((t, float(wt)))
            active_w = float(wt)

    equity = np.full(n_days, np.nan, dtype=float)
    equity[start_idx] = 1.0
    risky_w = np.full(n_days, np.nan, dtype=float)
    risky_w[start_idx] = 1.0
    tot_turn = 0.0
    tot_cost = 0.0
    n_trades = 0

    s_val = 1.0
    c_val = 0.0

    # Build segments [seg_first_bar .. seg_last_bar]
    # Before first transition (or full horizon if no transition), apply closed-form compounding
    first_bar = start_idx + 1
    boundaries = [(t_sig + 1, w_new) for t_sig, w_new in transitions]

    def _fill_hold_span(bar_lo: int, bar_hi: int, s0: float, c0: float) -> Tuple[float, float]:
        if bar_hi < bar_lo:
            return s0, c0
        span_len = bar_hi - bar_lo + 1
        r_cum = np.cumprod(1.0 + r_clean[bar_lo : bar_hi + 1])
        c_cum = (1.0 + r_cash) ** np.arange(1, span_len + 1, dtype=float)
        s_vec = s0 * r_cum
        c_vec = c0 * c_cum
        eq_vec = s_vec + c_vec
        equity[bar_lo : bar_hi + 1] = eq_vec
        risky_w[bar_lo : bar_hi + 1] = np.where(eq_vec > 0.0, s_vec / eq_vec, 0.0)
        return float(s_vec[-1]), float(c_vec[-1])

    cur_bar = first_bar
    for exec_bar, w_new in boundaries:
        # Hold untouched up to exec_bar - 1
        if exec_bar - 1 >= cur_bar:
            s_val, c_val = _fill_hold_span(cur_bar, exec_bar - 1, s_val, c_val)

        # Execute trade at exec_bar according to entry mode
        r_ex = float(r_clean[exec_bar])
        on_ex = float(on[exec_bar])
        if entry == "tclose":
            e_before = s_val + c_val
            s_new = w_new * e_before
            vol = abs(s_new - s_val)
            fee = c * vol
            c_post = e_before - s_new - fee
            if vol > 1e-15 and e_before > 0.0:
                tot_turn += vol / e_before
                tot_cost += fee / e_before
                n_trades += 1
            s_val = s_new * (1.0 + r_ex)
            c_val = c_post * (1.0 + r_cash)
        elif entry == "t1open":
            involved = (abs(s_val) > 1e-15) or (abs(w_new) > 1e-15)
            on_ok = (not involved) or (math.isfinite(on_ex) and on_ex > -0.99)
            if on_ok:
                s_open = s_val * (1.0 + on_ex) if involved else s_val
                e_open = s_open + c_val
                s_new = w_new * e_open
                vol = abs(s_new - s_open)
                fee = c * vol
                c_post = e_open - s_new - fee
                if vol > 1e-15 and e_open > 0.0:
                    tot_turn += vol / e_open
                    tot_cost += fee / e_open
                    n_trades += 1
                r_intra = ((1.0 + r_ex) / (1.0 + on_ex) - 1.0) if involved else 0.0
                s_val = s_new * (1.0 + r_intra)
                c_val = c_post * (1.0 + r_cash)
            else:
                s_val *= 1.0 + r_ex
                c_val *= 1.0 + r_cash
                e_before = s_val + c_val
                s_new = w_new * e_before
                vol = abs(s_new - s_val)
                fee = c * vol
                s_val = s_new
                c_val = e_before - s_new - fee
                if vol > 1e-15 and e_before > 0.0:
                    tot_turn += vol / e_before
                    tot_cost += fee / e_before
                    n_trades += 1
        else:  # t1close
            s_val *= 1.0 + r_ex
            c_val *= 1.0 + r_cash
            e_before = s_val + c_val
            s_new = w_new * e_before
            vol = abs(s_new - s_val)
            fee = c * vol
            s_val = s_new
            c_val = e_before - s_new - fee
            if vol > 1e-15 and e_before > 0.0:
                tot_turn += vol / e_before
                tot_cost += fee / e_before
                n_trades += 1

        eq_ex = s_val + c_val
        equity[exec_bar] = eq_ex
        risky_w[exec_bar] = s_val / eq_ex if eq_ex > 0.0 else 0.0
        cur_bar = exec_bar + 1

    if cur_bar <= n_days - 1:
        s_val, c_val = _fill_hold_span(cur_bar, n_days - 1, s_val, c_val)

    eq_act = equity[start_idx:]
    n_steps = len(eq_act) - 1
    cagr = (eq_act[-1] / eq_act[0]) ** (252.0 / float(n_steps)) - 1.0
    dr = eq_act[1:] / eq_act[:-1] - 1.0
    ex = dr - r_cash
    ex_std = float(np.std(ex, ddof=1)) if len(ex) >= 2 else 0.0
    sharpe = float(np.mean(ex) / ex_std * math.sqrt(252.0)) if ex_std > 1e-12 else 0.0
    mdd = float(np.min(eq_act / np.maximum.accumulate(eq_act) - 1.0))
    calmar = float(cagr / abs(mdd)) if mdd < -1e-12 else 0.0
    return {
        "start_idx": start_idx,
        "equity": equity,
        "equity_end": float(eq_act[-1]),
        "cagr": float(cagr),
        "sharpe": sharpe,
        "max_dd": mdd,
        "calmar": calmar,
        "annual_turnover": float(tot_turn * (252.0 / float(n_steps))),
        "total_cost": float(tot_cost),
        "n_trades": int(n_trades),
    }


def _het_ema3(raw_arr: np.ndarray) -> np.ndarray:
    """Independent causal EMA3 (alpha=0.5) stepping only on finite points."""
    out = np.full(len(raw_arr), np.nan, dtype=float)
    st: Optional[float] = None
    for i, v in enumerate(raw_arr):
        fv = float(v)
        if math.isfinite(fv):
            st = fv if st is None else 0.5 * fv + 0.5 * st
            out[i] = st
    return out


def _het_ablation_scores(bd: Mapping[str, Any]) -> Dict[str, np.ndarray]:
    sub = bd["sub_raw"]
    to_arr = lambda seq: np.array([np.nan if x is None else float(x) for x in seq], dtype=float)
    mom = to_arr(sub["mom"])
    exvol = to_arr(sub["exvol"])
    exvol_ug = to_arr(sub["exvol_ug"])
    dvs = to_arr(sub["dvshare"])
    trn = to_arr(sub["turn"])
    val = to_arr(sub["val"])
    val500 = to_arr(sub["val500"])
    raw_ng = (0.5 * (mom + exvol_ug) + 0.5 * (dvs + trn) + val) / 3.0
    raw_v5 = (0.5 * (mom + exvol) + 0.5 * (dvs + trn) + val500) / 3.0
    return {
        "V22": to_arr(bd["crowd"]),
        "NO_EMA": to_arr(bd["crowd_raw"]),
        "NO_GATE": _het_ema3(raw_ng),
        "VAL500": _het_ema3(raw_v5),
        "V1": to_arr(bd["crowd_v1"]),
        "D_RET": to_arr(bd["d_ret"]),
        "D_VOL": to_arr(bd["d_vol"]),
        "D_VAL": to_arr(bd["d_val"]),
    }


def _het_hyst_entries_and_states(sig: np.ndarray, start_v: int) -> Tuple[List[str], List[int]]:
    n = len(sig)
    states = [""] * n
    entries: List[int] = []
    hot_level = 0
    for i in range(start_v, n):
        c = float(sig[i])
        if not math.isfinite(c):
            continue
        prev_hot = hot_level > 0
        if hot_level == 2:
            if c < 7.5:
                hot_level = 0
            elif c < 8.5:
                hot_level = 1
        elif hot_level == 1:
            if c >= 9.0:
                hot_level = 2
            elif c < 7.5:
                hot_level = 0
        else:
            if c >= 9.0:
                hot_level = 2
            elif c >= 8.0:
                hot_level = 1
        if not prev_hot and hot_level > 0:
            entries.append(i)
        states[i] = "CROWDED" if hot_level == 2 else ("WARM" if hot_level == 1 else ("NEUTRAL" if c >= 5.0 else "LOW"))
    return states, entries


def _het_enter_lamp_episode(
    pit5_data: Mapping[str, Mapping[str, Any]],
    y_ex: Mapping[str, np.ndarray],
    y_md: Mapping[str, np.ndarray],
    horizon: int,
) -> dict:
    raw_by_b: Dict[str, List[int]] = {}
    for code, bd in pit5_data.items():
        sts = bd["states"]
        first_i = int(bd["first_i"])
        prev = "NEUTRAL"
        raw_idxs: List[int] = []
        for i in range(first_i, len(sts)):
            st = sts[i]
            if not st:
                continue
            if st in {"WARM", "CROWDED"} and prev not in {"WARM", "CROWDED"}:
                raw_idxs.append(i)
            prev = st
        raw_by_b[code] = raw_idxs

    n_raw = sum(len(v) for v in raw_by_b.values())
    dedup_by_b: Dict[str, List[int]] = {}
    for code, idxs in raw_by_b.items():
        kept: List[int] = []
        last_kept: Optional[int] = None
        for idx in idxs:
            if last_kept is None or idx - last_kept > horizon:
                kept.append(idx)
                last_kept = idx
        dedup_by_b[code] = kept
    n_dedup = sum(len(v) for v in dedup_by_b.values())

    scored: List[Tuple[int, str, float, float]] = []
    for code, idxs in dedup_by_b.items():
        for idx in idxs:
            ev = float(y_ex[code][idx])
            mv = float(y_md[code][idx])
            if math.isfinite(ev) and math.isfinite(mv):
                scored.append((idx, code, ev, mv))
    scored.sort(key=lambda item: (item[0], item[1]))

    clusters: List[List[Tuple[int, str, float, float]]] = []
    cl_start: Optional[int] = None
    for item in scored:
        if cl_start is None or item[0] - cl_start > 5:
            clusters.append([item])
            cl_start = item[0]
        else:
            clusters[-1].append(item)

    cl_ex = [float(np.mean([x[2] for x in cl])) for cl in clusters]
    cl_md = [float(np.mean([x[3] for x in cl])) for cl in clusters]
    return {
        "n_raw": n_raw,
        "n_dedup": n_dedup,
        "n_clusters": len(clusters),
        "excess_mean_cluster": float(np.mean(cl_ex)) if cl_ex else None,
        "mdd_mean_cluster": float(np.mean(cl_md)) if cl_md else None,
    }


def _het_composite_metrics(
    single_map: Mapping[str, dict],
    pcodes: Sequence[str],
    n_days: int,
    cash_rate: float,
) -> dict:
    starts = {c: int(single_map[c]["start_idx"]) for c in pcodes}
    comp_start = min(starts.values())
    comp_eq = np.full(n_days, np.nan, dtype=float)
    comp_eq[comp_start] = 1.0
    for i in range(comp_start + 1, n_days):
        rs = [
            single_map[c]["equity"][i] / single_map[c]["equity"][i - 1] - 1.0
            for c in pcodes if i > starts[c]
        ]
        comp_eq[i] = comp_eq[i - 1] * (1.0 + float(np.mean(rs)))
    eq_act = comp_eq[comp_start:]
    n_steps = len(eq_act) - 1
    cagr = (eq_act[-1] / eq_act[0]) ** (252.0 / float(n_steps)) - 1.0
    dr = eq_act[1:] / eq_act[:-1] - 1.0
    r_cash = (1.0 + cash_rate) ** (1.0 / 252.0) - 1.0
    ex = dr - r_cash
    ex_std = float(np.std(ex, ddof=1)) if len(ex) >= 2 else 0.0
    sharpe = float(np.mean(ex) / ex_std * math.sqrt(252.0)) if ex_std > 1e-12 else 0.0
    mdd = float(np.min(eq_act / np.maximum.accumulate(eq_act) - 1.0))
    calmar = float(cagr / abs(mdd)) if mdd < -1e-12 else 0.0
    return {"cagr": float(cagr), "sharpe": sharpe, "max_dd": mdd, "calmar": calmar}


def _het_strategy_placebo(
    pit5_data: Mapping[str, Mapping[str, Any]],
    bh_m: Mapping[str, float],
    obs_ex_m: Mapping[str, float],
    obs_hf_m: Mapping[str, float],
    n_days: int,
) -> dict:
    pit5_codes = list(pit5_data.keys())
    valid_idxs = {c: np.flatnonzero(np.asarray(pit5_data[c]["valid"], dtype=bool)) for c in pit5_codes}
    n_min = min(len(v) for v in valid_idxs.values())
    g = 25
    if n_min - g < g:
        return {"EXIT_LAMP": {"p_sharpe_hi": None}, "HALF_LAMP": {"p_mdd_hi": None}}

    rets = {c: np.array([np.nan if x is None else float(x) for x in pit5_data[c]["b_ret"]], dtype=float) for c in pit5_codes}
    ons = {c: np.array([np.nan if x is None else float(x) for x in pit5_data[c]["b_on"]], dtype=float) for c in pit5_codes}
    starts = {c: int(pit5_data[c]["first_i"]) for c in pit5_codes}
    state_arrs = {c: np.asarray(pit5_data[c]["states"], dtype=object) for c in pit5_codes}

    obs_d_sh_ex = obs_ex_m["sharpe"] - bh_m["sharpe"]
    obs_d_md_hf = obs_hf_m["max_dd"] - bh_m["max_dd"]
    ex_d_sharpes: List[float] = []
    hf_d_mdds: List[float] = []

    for k in range(g, n_min - g + 1):
        shifted_sts: Dict[str, List[str]] = {}
        for c in pit5_codes:
            out = np.full(n_days, "", dtype=object)
            vi = valid_idxs[c]
            out[vi] = np.roll(state_arrs[c][vi], k)
            shifted_sts[c] = out.tolist()

        ex_sleeves = {
            c: _het_piecewise_single_strategy(rets[c], ons[c], shifted_sts[c], starts[c], "EXIT_LAMP", "t1open", 10.0, 0.04)
            for c in pit5_codes
        }
        hf_sleeves = {
            c: _het_piecewise_single_strategy(rets[c], ons[c], shifted_sts[c], starts[c], "HALF_LAMP", "t1open", 10.0, 0.04)
            for c in pit5_codes
        }
        mk_ex = _het_composite_metrics(ex_sleeves, pit5_codes, n_days, 0.04)
        mk_hf = _het_composite_metrics(hf_sleeves, pit5_codes, n_days, 0.04)
        ex_d_sharpes.append(mk_ex["sharpe"] - bh_m["sharpe"])
        hf_d_mdds.append(mk_hf["max_dd"] - bh_m["max_dd"])

    k_cnt = len(ex_d_sharpes)
    p_sh = float((1 + int(np.sum(np.asarray(ex_d_sharpes) >= obs_d_sh_ex - 1e-15))) / (1 + k_cnt))
    p_md = float((1 + int(np.sum(np.asarray(hf_d_mdds) >= obs_d_md_hf - 1e-15))) / (1 + k_cnt))
    return {"EXIT_LAMP": {"p_sharpe_hi": p_sh}, "HALF_LAMP": {"p_mdd_hi": p_md}}


def verify_payloads(
    result_bytes: bytes,
    data_bytes: bytes,
    html_text: str,
    market_db: Optional[Path] = None,
) -> dict:
    """Run all heterogeneous verification checks against raw JSON bytes, HTML, and optional DB."""
    failures: List[dict] = []

    def _fail(check: str, detail: str) -> None:
        failures.append({"check": check, "detail": detail})

    try:
        res = _loads_strict(result_bytes)
    except Exception as exc:
        _fail("json_non_finite_or_syntax", f"result.json decode failed: {exc}")
        return {"passed": False, "status": "FAIL", "failures": failures, "db_anchor": {"status": "SKIPPED"}}

    try:
        data = _loads_strict(data_bytes)
    except Exception as exc:
        _fail("json_non_finite_or_syntax", f"data.json decode failed: {exc}")
        return {"passed": False, "status": "FAIL", "failures": failures, "db_anchor": {"status": "SKIPPED"}}

    schema_fails = _check_required_schema(res, data)
    failures.extend(schema_fails)
    if schema_fails:
        return {"passed": False, "status": "FAIL", "failures": failures, "db_anchor": {"status": "SKIPPED"}}

    # Data SHA256 integrity
    actual_sha = hashlib.sha256(data_bytes).hexdigest()
    if actual_sha != res["meta"]["data_sha256"]:
        _fail("data_sha256", f"sha256 mismatch: expected {res['meta']['data_sha256']}, got {actual_sha}")

    # HTML embedded JSON equality
    m_json = re.search(
        r'<script id="bt-result-json" type="application/json">\s*(.*?)\s*</script>',
        html_text,
        flags=re.DOTALL,
    )
    if m_json is None:
        _fail("html_embedded_json", "Missing <script id='bt-result-json'> in HTML")
    else:
        try:
            html_obj = _loads_strict(m_json.group(1).encode("utf-8"))
            if html_obj != res:
                _fail("html_embedded_json", "HTML embedded JSON differs from result.json")
        except Exception as exc:
            _fail("html_embedded_json", f"HTML JSON decode failed: {exc}")

    # Prepare numpy arrays from data.json
    spy_ret = np.array([np.nan if x is None else float(x) for x in data["spy_ret"]], dtype=float)
    spy_on = np.array([np.nan if x is None else float(x) for x in data["spy_on"]], dtype=float)
    baskets_data = data["baskets"]
    pit5_codes = POOLS["PIT_CORE_5"]

    # Pillar 2: Forward log1p & double-loop MDD check on state_tables PIT_CORE_5 H=20 & H=60
    fwd_ex: Dict[int, Dict[str, np.ndarray]] = {20: {}, 60: {}}
    fwd_md: Dict[int, Dict[str, np.ndarray]] = {20: {}, 60: {}}
    for h in (20, 60):
        spy_rh, _ = _het_forward(spy_ret, spy_on, horizon=h, entry="t1open")
        for code in POOLS["ALL_7"]:
            bd = baskets_data[code]
            b_ret = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
            b_on = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
            fr, fm = _het_forward(b_ret, b_on, horizon=h, entry="t1open")
            fwd_ex[h][code] = fr - spy_rh
            fwd_md[h][code] = fm

        rep_rows = {r["group_key"]: r for r in res["track1"]["state_tables"]["PIT_CORE_5"][str(h)]}
        for g_key, pred in (
            ("ALL_VALID", lambda s: s != ""),
            ("HOT_LAMP", lambda s: s in {"WARM", "CROWDED"}),
            ("COLD", lambda s: s == "COLD"),
            ("PULLBACK_HIGHVOL", lambda s: s == "PULLBACK_HIGHVOL"),
        ):
            ex_vals: List[float] = []
            md_vals: List[float] = []
            for code in pit5_codes:
                sts = baskets_data[code]["states"]
                val_m = baskets_data[code]["valid"]
                for i, (st, v_flag) in enumerate(zip(sts, val_m)):
                    if not v_flag or not pred(st):
                        continue
                    ev = float(fwd_ex[h][code][i])
                    mv = float(fwd_md[h][code][i])
                    if math.isfinite(ev) and math.isfinite(mv):
                        ex_vals.append(ev)
                        md_vals.append(mv)
            row = rep_rows[g_key]
            if row["n_obs"] != len(ex_vals):
                _fail("state_table_n_obs", f"H={h} {g_key}: n_obs {row['n_obs']} != {len(ex_vals)}")
            elif ex_vals:
                if abs(row["mean_excess"] - float(np.mean(ex_vals))) > 1e-9:
                    _fail("state_table_mean_excess", f"H={h} {g_key} mean_excess mismatch")
                if abs(row["median_excess"] - float(np.median(ex_vals))) > 1e-9:
                    _fail("state_table_median_excess", f"H={h} {g_key} median_excess mismatch")
                if abs(row["mean_mdd"] - float(np.mean(md_vals))) > 1e-9:
                    _fail("state_table_mean_mdd", f"H={h} {g_key} mean_mdd mismatch")
                p15 = float(np.mean(np.asarray(md_vals) <= -0.15))
                if abs(row["p_dd15"] - p15) > 1e-9:
                    _fail("state_table_p_dd15", f"H={h} {g_key} p_dd15 mismatch")

    # Pillar 3: Heterogeneous lstsq FE + T x T Bartlett matrix + BH-FDR + circular placebo
    c_specs = [
        ("C1", "hot_vs_rest", 20, "neg", fwd_ex[20]),
        ("C2", "hot_vs_rest", 60, "neg", fwd_ex[60]),
        ("C3", "hot_vs_rest", 20, "neg", fwd_md[20]),
        ("C4", "hot_vs_rest", 60, "neg", fwd_md[60]),
        ("C5", "pb_vs_cold", 20, "two_sided", fwd_ex[20]),
        ("C6", "pb_vs_cold", 60, "two_sided", fwd_ex[60]),
        ("C7", "pb_vs_cold", 20, "two_sided", fwd_md[20]),
        ("C8", "pb_vs_cold", 60, "two_sided", fwd_md[60]),
    ]
    pit5_data = {c: baskets_data[c] for c in pit5_codes}
    het_c_list: List[dict] = []
    for tid, gkind, h, exp_dir, y_map in c_specs:
        d_map: Dict[str, np.ndarray] = {}
        for c in pit5_codes:
            sts = pit5_data[c]["states"]
            arr = np.full(len(sts), np.nan, dtype=float)
            for i, s in enumerate(sts):
                if gkind == "hot_vs_rest":
                    if s:
                        arr[i] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
                else:
                    if s == "PULLBACK_HIGHVOL":
                        arr[i] = 1.0
                    elif s == "COLD":
                        arr[i] = 0.0
            d_map[c] = arr
        est = _het_panel_lstsq_bartlett(d_map, {c: y_map[c] for c in pit5_codes}, horizon=h)
        p_pl = _het_placebo_2s(est["beta"], pit5_data, gkind, {c: y_map[c] for c in pit5_codes}, horizon=h)
        het_c_list.append({"id": tid, "exp_dir": exp_dir, **est, "p_placebo_2s": p_pl})

    het_pbhs = _het_bh_adjust([x["p_val"] for x in het_c_list])
    rep_c_map = {x["id"]: x for x in res["track1"]["confirmatory_tests"]}
    het_verdicts: Dict[str, str] = {}
    for hc, p_bh in zip(het_c_list, het_pbhs):
        tid = hc["id"]
        rc = rep_c_map[tid]
        for fk in ("beta", "se", "ci90_lo", "ci90_hi", "mde80", "delta_neg"):
            rv, hv = rc.get(fk), hc.get(fk)
            if (rv is None) != (hv is None) or (rv is not None and abs(float(rv) - float(hv)) > 1e-9):
                _fail("panel_lstsq_hac", f"{tid}.{fk}: result={rv} != het={hv}")
        for ik in ("n_comp", "n_same_sign"):
            if rc.get(ik) != hc.get(ik):
                _fail("panel_lstsq_hac", f"{tid}.{ik}: result={rc.get(ik)} != het={hc.get(ik)}")
        for pk, tol in (("p_val", 1e-7), ("p_placebo_2s", 1e-7)):
            rv, hv = rc.get(pk), hc.get(pk)
            if (rv is None) != (hv is None) or (rv is not None and abs(float(rv) - float(hv)) > tol):
                _fail("panel_p_val", f"{tid}.{pk}: result={rv} != het={hv}")
        if (rc.get("p_bh") is None) != (p_bh is None) or (p_bh is not None and abs(float(rc["p_bh"]) - float(p_bh)) > 1e-7):
            _fail("panel_bh_fdr", f"{tid}.p_bh: result={rc.get('p_bh')} != het={p_bh}")

        # Independent check of 3-state verdict rule
        exp_dir = hc["exp_dir"]
        b_v, pbh_v, ppl_v = hc["beta"], p_bh, hc["p_placebo_2s"]
        clo, chi, dneg = hc["ci90_lo"], hc["ci90_hi"], hc["delta_neg"]
        nc, ns = hc["n_comp"], hc["n_same_sign"]
        if b_v is None or pbh_v is None or ppl_v is None:
            exp_v = "证据不足"
        elif (
            pbh_v < 0.10
            and ppl_v < 0.10
            and ((b_v < 0.0) if exp_dir == "neg" else (abs(b_v) > 1e-15))
            and nc >= 3
            and ns >= math.ceil(0.8 * nc)
        ):
            exp_v = "支持"
        elif (
            (clo is not None and chi is not None and dneg is not None and clo >= -dneg and chi <= dneg)
            or (exp_dir == "neg" and b_v > 0.0 and pbh_v < 0.10)
        ):
            exp_v = "反驳"
        else:
            exp_v = "证据不足"
        het_verdicts[tid] = exp_v
        if rc.get("verdict") != exp_v:
            _fail("confirmatory_verdict", f"{tid}.verdict: result={rc.get('verdict')} != het={exp_v}")

    # Independent check (1): track1.left_tail_tests (mdd15_20, mdd15_60)
    d_hot_pit5: Dict[str, np.ndarray] = {}
    for c in pit5_codes:
        sts = pit5_data[c]["states"]
        arr = np.full(len(sts), np.nan, dtype=float)
        for i, s in enumerate(sts):
            if s:
                arr[i] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
        d_hot_pit5[c] = arr
    for h in (20, 60):
        y_tail = {
            c: np.where(np.isfinite(fwd_md[h][c]), (fwd_md[h][c] <= -0.15).astype(float), np.nan)
            for c in pit5_codes
        }
        lt_est = _het_panel_lstsq_bartlett(d_hot_pit5, y_tail, horizon=h)
        hot_vals: List[float] = []
        rest_vals: List[float] = []
        for c in pit5_codes:
            dc, yc = d_hot_pit5[c], y_tail[c]
            vm = np.isfinite(dc) & np.isfinite(yc)
            hot_vals.extend(yc[vm & (dc == 1.0)].tolist())
            rest_vals.extend(yc[vm & (dc == 0.0)].tolist())
        rate_hot = float(np.mean(hot_vals)) if hot_vals else None
        rate_rest = float(np.mean(rest_vals)) if rest_vals else None
        rep_lt = res["track1"]["left_tail_tests"][f"mdd15_{h}"]
        for fk, hv in (("beta", lt_est["beta"]), ("se", lt_est["se"]), ("rate_hot", rate_hot), ("rate_rest", rate_rest)):
            rv = rep_lt.get(fk)
            if (rv is None) != (hv is None) or (rv is not None and abs(float(rv) - float(hv)) > 1e-9):
                _fail("left_tail_test", f"mdd15_{h}.{fk}: result={rv} != het={hv}")
        if (rep_lt.get("p_val") is None) != (lt_est["p_val"] is None) or (
            lt_est["p_val"] is not None and abs(float(rep_lt["p_val"]) - float(lt_est["p_val"])) > 1e-7
        ):
            _fail("left_tail_test", f"mdd15_{h}.p_val: result={rep_lt.get('p_val')} != het={lt_est['p_val']}")

    # Independent check (2): track1.episodes["enter_lamp"] (H=20, H=60)
    for h in (20, 60):
        ep_het = _het_enter_lamp_episode(pit5_data, fwd_ex[h], fwd_md[h], horizon=h)
        rep_ep = res["track1"]["episodes"]["enter_lamp"][str(h)]
        for ik in ("n_raw", "n_dedup", "n_clusters"):
            if rep_ep.get(ik) != ep_het[ik]:
                _fail("episode_enter_lamp", f"H={h}.{ik}: result={rep_ep.get(ik)} != het={ep_het[ik]}")
        for fk in ("excess_mean_cluster", "mdd_mean_cluster"):
            rv, hv = rep_ep.get(fk), ep_het[fk]
            if (rv is None) != (hv is None) or (rv is not None and abs(float(rv) - float(hv)) > 1e-9):
                _fail("episode_enter_lamp", f"H={h}.{fk}: result={rv} != het={hv}")

    # Pillar 4: Closed-form piecewise-segmented strategy & equal-sleeve verification
    pit5_primary_het_m: Dict[str, dict] = {}
    for entry in ENTRY_GRID:
        for cost_bps in COST_GRID_BPS:
            c_key = str(int(cost_bps))
            for cash_lbl, cash_rate in CASH_GRID:
                for rule in SINGLE_STRATEGIES:
                    single_het: Dict[str, dict] = {}
                    for code in POOLS["ALL_7"]:
                        bd = baskets_data[code]
                        b_ret = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
                        b_on = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
                        hs = _het_piecewise_single_strategy(
                            b_ret, b_on, bd["states"], int(bd["first_i"]),
                            rule=rule, entry=entry, cost_bps=cost_bps, cash_rate_annual=cash_rate,
                        )
                        single_het[code] = hs
                        rep_s = res["track2"]["single_baskets"][code][entry][c_key][cash_lbl][rule]
                        for mk in ("cagr", "sharpe", "max_dd", "calmar", "annual_turnover", "total_cost"):
                            if abs(rep_s["metrics"][mk] - hs[mk]) > 1e-9:
                                _fail(
                                    "strategy_single_piecewise",
                                    f"{code} {entry}/{c_key}/{cash_lbl}/{rule}.{mk}: {rep_s['metrics'][mk]} != {hs[mk]}",
                                )
                        if abs(rep_s["equity_end"] - hs["equity_end"]) > 1e-9:
                            _fail("strategy_single_piecewise", f"{code} {rule} equity_end mismatch")

                    # Check equal-sleeve composites for all 4 pools
                    for pname, pcodes in POOLS.items():
                        comp_m = _het_composite_metrics(single_het, pcodes, int(data["n_days"]), cash_rate)
                        if pname == "PIT_CORE_5" and entry == "t1open" and c_key == "10" and cash_lbl == "4.0%":
                            pit5_primary_het_m[rule] = comp_m
                        rep_c = res["track2"]["composites"][pname][entry][c_key][cash_lbl][rule]
                        for mk, hv in comp_m.items():
                            if abs(rep_c["metrics"][mk] - hv) > 1e-9:
                                _fail("strategy_composite", f"{pname} {entry}/{c_key}/{cash_lbl}/{rule}.{mk}: {rep_c['metrics'][mk]} != {hv}")

    # Independent check (3): track2.strategy_placebo & verdicts.roles
    pl_het = _het_strategy_placebo(
        pit5_data,
        pit5_primary_het_m["BH"],
        pit5_primary_het_m["EXIT_LAMP"],
        pit5_primary_het_m["HALF_LAMP"],
        int(data["n_days"]),
    )
    rep_pl = res["track2"]["strategy_placebo"]
    for sk, pk in (("EXIT_LAMP", "p_sharpe_hi"), ("HALF_LAMP", "p_mdd_hi")):
        rv = rep_pl[sk].get(pk)
        hv = pl_het[sk].get(pk)
        if (rv is None) != (hv is None) or (rv is not None and abs(float(rv) - float(hv)) > 1e-7):
            _fail("strategy_placebo", f"{sk}.{pk}: result={rv} != het={hv}")

    # Verify 4 role verdicts independently
    bh_m = pit5_primary_het_m["BH"]
    ex_m = pit5_primary_het_m["EXIT_LAMP"]
    hf_m = pit5_primary_het_m["HALF_LAMP"]
    p_sh_ex = pl_het["EXIT_LAMP"]["p_sharpe_hi"]
    p_md_hf = pl_het["HALF_LAMP"]["p_mdd_hi"]

    exp_roles = {
        "thermometer": (
            "支持" if (het_verdicts["C3"] == "支持" or het_verdicts["C4"] == "支持")
            else ("反驳" if (het_verdicts["C3"] == "反驳" and het_verdicts["C4"] == "反驳") else "证据不足")
        ),
        "low_split": (
            "支持" if any(het_verdicts[f"C{k}"] == "支持" for k in range(5, 9))
            else ("反驳" if all(het_verdicts[f"C{k}"] == "反驳" for k in range(5, 9)) else "证据不足")
        ),
        "hard_timing": (
            "支持" if (ex_m["sharpe"] > bh_m["sharpe"] and ex_m["max_dd"] > bh_m["max_dd"] and p_sh_ex is not None and p_sh_ex < 0.10)
            else ("反驳" if (ex_m["cagr"] < bh_m["cagr"] - 0.02 and ex_m["sharpe"] <= bh_m["sharpe"]) else "证据不足")
        ),
        "partial_harvest": (
            "支持" if (hf_m["max_dd"] > bh_m["max_dd"] and p_md_hf is not None and p_md_hf < 0.10 and hf_m["calmar"] > bh_m["calmar"])
            else ("反驳" if (hf_m["calmar"] < bh_m["calmar"] and hf_m["max_dd"] <= bh_m["max_dd"]) else "证据不足")
        ),
    }
    for rk, ev in exp_roles.items():
        actual_v = res["verdicts"]["roles"][rk].get("verdict")
        if actual_v != ev:
            _fail("role_verdict", f"verdicts.roles.{rk}.verdict: result={actual_v} != het={ev}")

    # Independent check (4): track3.ablation common aligned window n_hyst_entries & bear_dd_ge20_days_ge8
    ab_variants = ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL")
    het_ab_scores = {c: _het_ablation_scores(pit5_data[c]) for c in pit5_codes}
    het_common_starts = {
        c: max(int(np.flatnonzero(np.isfinite(het_ab_scores[c][v]))[0]) for v in ab_variants)
        for c in pit5_codes
    }
    for var in ab_variants:
        tot_ent = 0
        bear20_d = 0
        for c in pit5_codes:
            sig = het_ab_scores[c][var]
            sv = het_common_starts[c]
            _, entries_v = _het_hyst_entries_and_states(sig, sv)
            tot_ent += len(entries_v)
            dd60 = np.array([np.nan if x is None else float(x) for x in pit5_data[c]["dd60"]], dtype=float)
            for i in range(sv, len(sig)):
                if math.isfinite(float(sig[i])) and math.isfinite(float(dd60[i])) and dd60[i] >= 0.20 and float(sig[i]) >= 8.0:
                    bear20_d += 1
        rep_ab = res["track3"]["ablation"][var]
        if rep_ab.get("n_hyst_entries") != tot_ent:
            _fail("ablation_entries", f"{var}.n_hyst_entries: result={rep_ab.get('n_hyst_entries')} != het={tot_ent}")
        if rep_ab.get("bear_dd_ge20_days_ge8") != bear20_d:
            _fail("ablation_bear20", f"{var}.bear_dd_ge20_days_ge8: result={rep_ab.get('bear_dd_ge20_days_ge8')} != het={bear20_d}")

    # Pillar 5: Optional DB external anchor
    if market_db is None:
        db_anchor = {"status": "UNVERIFIED_NO_DB", "reason": "No --market-db supplied"}
    else:
        db_anchor = _verify_db_anchor(market_db, data, failures)

    passed = len(failures) == 0
    return {
        "passed": passed,
        "status": "PASS" if passed else "FAIL",
        "failures": failures,
        "db_anchor": db_anchor,
        "data_sha256": actual_sha,
    }


def _verify_db_anchor(db_path: Path, data: Mapping[str, Any], failures: List[dict]) -> dict:
    if not db_path.is_file():
        failures.append({"check": "db_missing", "detail": f"DB not found: {db_path}"})
        return {"status": "FAIL", "error": "missing_db"}

    store = MarketStore(db_path, read_only=True)
    pb = PriceBook.load(store, ["SPY", "QQQ", "SOXX"])
    store.close()

    cal = data["calendar"]
    cal_idx = {d: i for i, d in enumerate(cal)}

    def _sym_suspects(sym: str) -> set[str]:
        ser = pb._series[sym]
        sus = {nd for nd, _r, kind in ser.notable if kind == "split_suspect"}
        for lo, hi in pb._unresolved.get(sym, []):
            for d in ser.dates:
                if lo <= d <= hi:
                    sus.add(d)
        return sus

    def _pb_ret(sym: str) -> np.ndarray:
        ser = pb._series[sym]
        sus = _sym_suspects(sym)
        c_map = dict(zip(ser.dates, ser.closes))
        arr = np.array([np.nan if d in sus else c_map.get(d, np.nan) for d in cal], dtype=float)
        r = np.full(len(cal), np.nan, dtype=float)
        r[1:] = arr[1:] / arr[:-1] - 1.0
        for sd in sus:
            if sd in cal_idx:
                r[cal_idx[sd]] = np.nan
        return r

    spy_pb_ret = _pb_ret("SPY")
    spy_data_ret = np.array([np.nan if x is None else float(x) for x in data["spy_ret"]], dtype=float)
    both_spy = np.isfinite(spy_pb_ret) & np.isfinite(spy_data_ret)
    spy_max_diff = float(np.max(np.abs(spy_pb_ret[both_spy] - spy_data_ret[both_spy]))) if np.any(both_spy) else 1.0
    if spy_max_diff > 1e-12:
        failures.append({"check": "db_spy_ret", "detail": f"SPY return max diff {spy_max_diff} > 1e-12"})

    # Direct read-only query for SPY open/close overnight verification
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        spy_ser = pb._series["SPY"]
        spy_sus = _sym_suspects("SPY")
        pb_close_map = dict(zip(spy_ser.dates, spy_ser.closes))
        rows = conn.execute("SELECT date, open, close FROM daily_price WHERE symbol='SPY' AND close > 0").fetchall()
        raw_map = {d: (o, c) for d, o, c in rows}
        spy_on_data = np.array([np.nan if x is None else float(x) for x in data["spy_on"]], dtype=float)
        on_diffs: List[float] = []
        for i in range(1, len(cal)):
            d1, d0 = cal[i], cal[i - 1]
            if d1 in spy_sus or d0 in spy_sus:
                continue
            if d1 not in raw_map or d1 not in pb_close_map or d0 not in pb_close_map:
                continue
            o1, c1 = raw_map[d1]
            if o1 is None or float(o1) <= 0 or not math.isfinite(spy_on_data[i]):
                continue
            adj_o1 = float(o1) * (pb_close_map[d1] / float(c1))
            exp_on = adj_o1 / pb_close_map[d0] - 1.0
            on_diffs.append(abs(exp_on - spy_on_data[i]))
        spy_on_diff = max(on_diffs) if on_diffs else 1.0
        if spy_on_diff > 1e-12:
            failures.append({"check": "db_spy_on", "detail": f"SPY overnight max diff {spy_on_diff} > 1e-12"})
    finally:
        conn.close()

    # ETF correlation anchor: QQQ vs QQQ (> 0.97); SOX uncapped vs SOXX capped (> 0.90)
    etf_thresholds = {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.90}
    etf_corrs: Dict[str, float] = {}
    for b_code, etf_sym in (("QQQ", "QQQ"), ("SOX", "SOXX")):
        etf_r = _pb_ret(etf_sym)
        bd = data["baskets"][b_code]
        b_r = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
        v_m = np.asarray(bd["valid"], dtype=bool) & np.isfinite(etf_r) & np.isfinite(b_r)
        corr = float(np.corrcoef(b_r[v_m], etf_r[v_m])[0, 1]) if int(np.sum(v_m)) >= 10 else 0.0
        pair_key = f"{b_code}_vs_{etf_sym}"
        etf_corrs[pair_key] = corr
        thresh = etf_thresholds[pair_key]
        if corr <= thresh:
            failures.append({"check": "db_etf_corr", "detail": f"{b_code} vs {etf_sym} corr={corr:.4f} <= {thresh}"})

    return {
        "status": "VERIFIED" if not any(f["check"].startswith("db_") for f in failures) else "FAIL",
        "spy_ret_max_diff": spy_max_diff,
        "spy_on_max_diff": spy_on_diff,
        "etf_correlations": etf_corrs,
        "etf_thresholds": etf_thresholds,
        "etf_note": "split_suspect & unresolved masked via PriceBook; SOX uses uncapped mcap weights (NVDA ~31%) vs SOXX ETF capped weights (NVDA ~6.5%).",
    }


def _build_self_test_fixture() -> Tuple[dict, dict, str]:
    """Build a minimal valid (result, data, html) fixture using verifier's own independent math."""
    rng = np.random.default_rng(12345)
    n_days = 160
    cal = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n_days)]
    spy_ret = rng.normal(0.0005, 0.008, size=n_days)
    spy_ret[0] = np.nan
    spy_on = 0.25 * spy_ret
    spy_on[0] = np.nan

    baskets_data: Dict[str, dict] = {}
    for b_i, code in enumerate(POOLS["ALL_7"]):
        first_i = 10 if code != "SEMI_EQUIP" else 20
        valid = [i >= first_i for i in range(n_days)]
        states = [""] * first_i + [
            "WARM" if (i % 19 in (0, 1, 2, 3)) else ("CROWDED" if (i % 29 == 0) else ("COLD" if (i % 13 in (4, 5)) else ("PULLBACK_HIGHVOL" if (i % 17 == 6) else "NEUTRAL")))
            for i in range(first_i, n_days)
        ]
        b_ret = spy_ret + rng.normal(0.0002 * (b_i % 3), 0.01, size=n_days)
        b_ret[0] = np.nan
        b_on = 0.3 * b_ret
        b_on[0] = np.nan
        b_nav = np.ones(n_days, dtype=float)
        for i in range(1, n_days):
            b_nav[i] = b_nav[i - 1] * (1.0 + b_ret[i])
        mom_a = [None if i < first_i else (8.5 if states[i] in {"WARM", "CROWDED"} else 5.0) for i in range(n_days)]
        exv_a = [None if i < first_i else 5.0 for i in range(n_days)]
        dvs_a = [None if i < first_i else 5.0 for i in range(n_days)]
        trn_a = [None if i < first_i else 5.0 for i in range(n_days)]
        val_a = [None if i < first_i else 5.0 for i in range(n_days)]
        raw_comp = (0.5 * (np.array([np.nan if x is None else x for x in mom_a]) + np.array([np.nan if x is None else x for x in exv_a])) + 0.5 * (np.array([np.nan if x is None else x for x in dvs_a]) + np.array([np.nan if x is None else x for x in trn_a])) + np.array([np.nan if x is None else x for x in val_a])) / 3.0
        ema_comp = _het_ema3(raw_comp)
        baskets_data[code] = {
            "id": code,
            "name": f"Syn {code}",
            "kind": "curated_core",
            "has_pre2026_pit_holdings": True,
            "weekly_pit_start": None,
            "first_i": first_i,
            "last_i": n_days - 1,
            "valid": valid,
            "b_ret": [None if np.isnan(x) else float(x) for x in b_ret],
            "b_on": [None if np.isnan(x) else float(x) for x in b_on],
            "b_nav": [float(x) for x in b_nav],
            "crowd": [None if np.isnan(x) else float(x) for x in ema_comp],
            "crowd_raw": [None if np.isnan(x) else float(x) for x in raw_comp],
            "crowd_v1": [None if i < first_i + 5 else 5.0 for i in range(n_days)],
            "d_ret": [None if i < first_i else 5.0 for i in range(n_days)],
            "d_vol": [None if i < first_i else 5.0 for i in range(n_days)],
            "d_val": [None if i < first_i else 5.0 for i in range(n_days)],
            "dd60": [None if i < first_i else (0.22 if i == first_i + 15 else 0.02) for i in range(n_days)],
            "dd_gate": [None if i < first_i else 1.0 for i in range(n_days)],
            "states": states,
            "state_labels": states,
            "hyst_entries": [],
            "sub_raw": {
                "mom": mom_a,
                "exvol": exv_a,
                "exvol_ug": exv_a,
                "dvshare": dvs_a,
                "turn": trn_a,
                "val": val_a,
                "val500": val_a,
            },
        }

    data = {
        "version": "v2.2_codex_audited",
        "as_of": cal[-1],
        "calendar_start": cal[0],
        "calendar": cal,
        "n_days": n_days,
        "spy_ret": [None if np.isnan(x) else float(x) for x in spy_ret],
        "spy_on": [None if np.isnan(x) else float(x) for x in spy_on],
        "baskets": baskets_data,
    }
    data_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    data_sha = hashlib.sha256(data_bytes).hexdigest()

    # Build Track 1 & Track 2 sections matching exact schema using verifier math
    fwd_ex = {20: {}, 60: {}}
    fwd_md = {20: {}, 60: {}}
    for h in (20, 60):
        sr_h, _ = _het_forward(spy_ret, spy_on, h, "t1open")
        for c in POOLS["ALL_7"]:
            br = np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_ret"]], dtype=float)
            bo = np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_on"]], dtype=float)
            fr, fm = _het_forward(br, bo, h, "t1open")
            fwd_ex[h][c] = fr - sr_h
            fwd_md[h][c] = fm

    state_tables: Dict[str, Any] = {"PIT_CORE_5": {}}
    for h in (20, 60):
        rows = []
        for g_key, pred in (
            ("ALL_VALID", lambda s: s != ""),
            ("HOT_LAMP", lambda s: s in {"WARM", "CROWDED"}),
            ("COLD", lambda s: s == "COLD"),
            ("PULLBACK_HIGHVOL", lambda s: s == "PULLBACK_HIGHVOL"),
        ):
            ex_v, md_v = [], []
            for c in POOLS["PIT_CORE_5"]:
                for i, (st, vf) in enumerate(zip(baskets_data[c]["states"], baskets_data[c]["valid"])):
                    if vf and pred(st) and math.isfinite(float(fwd_ex[h][c][i])) and math.isfinite(float(fwd_md[h][c][i])):
                        ex_v.append(float(fwd_ex[h][c][i]))
                        md_v.append(float(fwd_md[h][c][i]))
            rows.append({
                "group_key": g_key,
                "n_obs": len(ex_v),
                "mean_excess": float(np.mean(ex_v)) if ex_v else None,
                "median_excess": float(np.median(ex_v)) if ex_v else None,
                "mean_mdd": float(np.mean(md_v)) if md_v else None,
                "p_dd15": float(np.mean(np.asarray(md_v) <= -0.15)) if md_v else None,
            })
        state_tables["PIT_CORE_5"][str(h)] = rows

    c_specs = [
        ("C1", "hot_vs_rest", 20, fwd_ex[20]),
        ("C2", "hot_vs_rest", 60, fwd_ex[60]),
        ("C3", "hot_vs_rest", 20, fwd_md[20]),
        ("C4", "hot_vs_rest", 60, fwd_md[60]),
        ("C5", "pb_vs_cold", 20, fwd_ex[20]),
        ("C6", "pb_vs_cold", 60, fwd_ex[60]),
        ("C7", "pb_vs_cold", 20, fwd_md[20]),
        ("C8", "pb_vs_cold", 60, fwd_md[60]),
    ]
    pit5_data = {c: baskets_data[c] for c in POOLS["PIT_CORE_5"]}
    c_items = []
    for tid, gk, h, ym in c_specs:
        d_m = {}
        for c in POOLS["PIT_CORE_5"]:
            arr = np.full(n_days, np.nan, dtype=float)
            for i, s in enumerate(pit5_data[c]["states"]):
                if gk == "hot_vs_rest" and s:
                    arr[i] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
                elif gk == "pb_vs_cold":
                    if s == "PULLBACK_HIGHVOL":
                        arr[i] = 1.0
                    elif s == "COLD":
                        arr[i] = 0.0
            d_m[c] = arr
        est = _het_panel_lstsq_bartlett(d_m, {c: ym[c] for c in POOLS["PIT_CORE_5"]}, h)
        p_pl = _het_placebo_2s(est["beta"], pit5_data, gk, {c: ym[c] for c in POOLS["PIT_CORE_5"]}, h)
        c_items.append({"id": tid, "exp_dir": "neg" if tid in {"C1", "C2", "C3", "C4"} else "two_sided", "n_obs": 100, "n_active_days": 100, "k_placebo": 10, "p_placebo_2s": p_pl, **est})
    het_v_map: Dict[str, str] = {}
    for item, pbh in zip(c_items, _het_bh_adjust([x["p_val"] for x in c_items])):
        item["p_bh"] = pbh
        bv, pv, ppl = item["beta"], pbh, item["p_placebo_2s"]
        clo, chi, dneg = item["ci90_lo"], item["ci90_hi"], item["delta_neg"]
        nc, ns = item["n_comp"], item["n_same_sign"]
        if bv is None or pv is None or ppl is None:
            v_str = "证据不足"
        elif pv < 0.10 and ppl < 0.10 and ((bv < 0.0) if item["exp_dir"] == "neg" else abs(bv) > 1e-15) and nc >= 3 and ns >= math.ceil(0.8 * nc):
            v_str = "支持"
        elif (clo is not None and chi is not None and dneg is not None and clo >= -dneg and chi <= dneg) or (item["exp_dir"] == "neg" and bv > 0.0 and pv < 0.10):
            v_str = "反驳"
        else:
            v_str = "证据不足"
        item["verdict"] = v_str
        het_v_map[item["id"]] = v_str

    # Left-tail tests & enter_lamp episodes
    d_hot_p5 = {
        c: np.array([np.nan if not s else (1.0 if s in {"WARM", "CROWDED"} else 0.0) for s in pit5_data[c]["states"]], dtype=float)
        for c in POOLS["PIT_CORE_5"]
    }
    left_tail: Dict[str, dict] = {}
    for h in (20, 60):
        yt = {c: np.where(np.isfinite(fwd_md[h][c]), (fwd_md[h][c] <= -0.15).astype(float), np.nan) for c in POOLS["PIT_CORE_5"]}
        est_t = _het_panel_lstsq_bartlett(d_hot_p5, yt, horizon=h)
        hv = [float(yt[c][i]) for c in POOLS["PIT_CORE_5"] for i in range(n_days) if math.isfinite(float(d_hot_p5[c][i])) and math.isfinite(float(yt[c][i])) and d_hot_p5[c][i] == 1.0]
        rv = [float(yt[c][i]) for c in POOLS["PIT_CORE_5"] for i in range(n_days) if math.isfinite(float(d_hot_p5[c][i])) and math.isfinite(float(yt[c][i])) and d_hot_p5[c][i] == 0.0]
        left_tail[f"mdd15_{h}"] = {
            "beta": est_t["beta"], "se": est_t["se"], "p_val": est_t["p_val"],
            "rate_hot": float(np.mean(hv)) if hv else None,
            "rate_rest": float(np.mean(rv)) if rv else None,
        }
    episodes = {
        "enter_lamp": {
            str(h): _het_enter_lamp_episode(pit5_data, fwd_ex[h], fwd_md[h], horizon=h)
            for h in (20, 60)
        }
    }

    single_b: Dict[str, Any] = {c: {} for c in POOLS["ALL_7"]}
    single_objs: Dict[Tuple[str, str, str, str, str], dict] = {}
    for entry in ENTRY_GRID:
        for c_bps in COST_GRID_BPS:
            ck = str(int(cost_bps := c_bps))
            for cash_lbl, cash_rate in CASH_GRID:
                for rule in SINGLE_STRATEGIES:
                    for c in POOLS["ALL_7"]:
                        single_b[c].setdefault(entry, {}).setdefault(ck, {}).setdefault(cash_lbl, {})
                        bd = baskets_data[c]
                        br = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
                        bo = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
                        hs = _het_piecewise_single_strategy(br, bo, bd["states"], int(bd["first_i"]), rule, entry, cost_bps, cash_rate)
                        single_objs[(c, entry, ck, cash_lbl, rule)] = hs
                        hs_metrics = {k: v for k, v in hs.items() if k != "equity"}
                        single_b[c][entry][ck][cash_lbl][rule] = {"equity_end": hs["equity_end"], "metrics": hs_metrics}

    comps: Dict[str, Any] = {p: {} for p in POOLS}
    for pname, pcodes in POOLS.items():
        for entry in ENTRY_GRID:
            for c_bps in COST_GRID_BPS:
                ck = str(int(c_bps))
                for cash_lbl, cash_rate in CASH_GRID:
                    comps[pname].setdefault(entry, {}).setdefault(ck, {}).setdefault(cash_lbl, {})
                    for rule in SINGLE_STRATEGIES:
                        starts = {c: single_objs[(c, entry, ck, cash_lbl, rule)]["start_idx"] for c in pcodes}
                        cs = min(starts.values())
                        ceq = np.full(n_days, np.nan, dtype=float)
                        ceq[cs] = 1.0
                        for i in range(cs + 1, n_days):
                            rs = [single_objs[(c, entry, ck, cash_lbl, rule)]["equity"][i] / single_objs[(c, entry, ck, cash_lbl, rule)]["equity"][i - 1] - 1.0 for c in pcodes if i > starts[c]]
                            ceq[i] = ceq[i - 1] * (1.0 + float(np.mean(rs)))
                        ea = ceq[cs:]
                        nst = len(ea) - 1
                        cg = (ea[-1] / ea[0]) ** (252.0 / float(nst)) - 1.0
                        dr = ea[1:] / ea[:-1] - 1.0
                        rc = (1.0 + cash_rate) ** (1.0 / 252.0) - 1.0
                        ex = dr - rc
                        sh = float(np.mean(ex) / np.std(ex, ddof=1) * math.sqrt(252.0)) if np.std(ex, ddof=1) > 1e-12 else 0.0
                        md = float(np.min(ea / np.maximum.accumulate(ea) - 1.0))
                        ca = float(cg / abs(md)) if md < -1e-12 else 0.0
                        comps[pname][entry][ck][cash_lbl][rule] = {"metrics": {"cagr": cg, "sharpe": sh, "max_dd": md, "calmar": ca}}

    pit5_m_prim = {r: comps["PIT_CORE_5"]["t1open"]["10"]["4.0%"][r]["metrics"] for r in SINGLE_STRATEGIES}
    strat_pl = _het_strategy_placebo(pit5_data, pit5_m_prim["BH"], pit5_m_prim["EXIT_LAMP"], pit5_m_prim["HALF_LAMP"], n_days)
    bh_m = pit5_m_prim["BH"]
    ex_m = pit5_m_prim["EXIT_LAMP"]
    hf_m = pit5_m_prim["HALF_LAMP"]
    p_sh_ex = strat_pl["EXIT_LAMP"]["p_sharpe_hi"]
    p_md_hf = strat_pl["HALF_LAMP"]["p_mdd_hi"]
    roles_fix = {
        "thermometer": {"verdict": "支持" if (het_v_map["C3"] == "支持" or het_v_map["C4"] == "支持") else ("反驳" if (het_v_map["C3"] == "反驳" and het_v_map["C4"] == "反驳") else "证据不足")},
        "low_split": {"verdict": "支持" if any(het_v_map[f"C{k}"] == "支持" for k in range(5, 9)) else ("反驳" if all(het_v_map[f"C{k}"] == "反驳" for k in range(5, 9)) else "证据不足")},
        "hard_timing": {"verdict": "支持" if (ex_m["sharpe"] > bh_m["sharpe"] and ex_m["max_dd"] > bh_m["max_dd"] and p_sh_ex is not None and p_sh_ex < 0.10) else ("反驳" if (ex_m["cagr"] < bh_m["cagr"] - 0.02 and ex_m["sharpe"] <= bh_m["sharpe"]) else "证据不足")},
        "partial_harvest": {"verdict": "支持" if (hf_m["max_dd"] > bh_m["max_dd"] and p_md_hf is not None and p_md_hf < 0.10 and hf_m["calmar"] > bh_m["calmar"]) else ("反驳" if (hf_m["calmar"] < bh_m["calmar"] and hf_m["max_dd"] <= bh_m["max_dd"]) else "证据不足")},
    }
    ab_vars = ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL")
    ab_sc = {c: _het_ablation_scores(pit5_data[c]) for c in POOLS["PIT_CORE_5"]}
    ab_cs = {c: max(int(np.flatnonzero(np.isfinite(ab_sc[c][v]))[0]) for v in ab_vars) for c in POOLS["PIT_CORE_5"]}
    ablation_fix: Dict[str, dict] = {}
    for var in ab_vars:
        tot_ent = 0
        b20_d = 0
        for c in POOLS["PIT_CORE_5"]:
            sig = ab_sc[c][var]
            sv = ab_cs[c]
            _, ent = _het_hyst_entries_and_states(sig, sv)
            tot_ent += len(ent)
            for i in range(sv, n_days):
                dd_v = pit5_data[c]["dd60"][i]
                if sig[i] is not None and math.isfinite(float(sig[i])) and dd_v is not None and float(dd_v) >= 0.20 and float(sig[i]) >= 8.0:
                    b20_d += 1
        ablation_fix[var] = {"n_hyst_entries": tot_ent, "bear_dd_ge20_days_ge8": b20_d}

    res = {
        "meta": {
            "version": "v2.2_backtest_1.0",
            "as_of": cal[-1],
            "n_days": n_days,
            "data_sha256": data_sha,
            "pools": {k: list(v) for k, v in POOLS.items()},
            "hygiene": {},
        },
        "verdicts": {
            "roles": roles_fix,
            "decision_card": {
                "one_liner": "x",
                "confidence_and_evidence": "x",
                "action_for_boss": "x",
                "invalidation_conditions": "x",
                "prior_vs_posterior": [],
            },
        },
        "panorama": {"state_counts": {}},
        "track1": {
            "confirmatory_tests": c_items,
            "left_tail_tests": left_tail,
            "state_tables": state_tables,
            "episodes": episodes,
            "lamp_ledger": [],
        },
        "track2": {
            "single_baskets": single_b,
            "composites": comps,
            "strategy_placebo": strat_pl,
            "cross_rotation": {},
        },
        "track3": {"ablation": ablation_fix, "perturbations": {}},
    }
    res_json = json.dumps(res, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
    html = f'<!DOCTYPE html><html><body><script id="bt-result-json" type="application/json">{res_json}</script></body></html>'
    return res, data, html


def run_self_tests() -> dict:
    """Execute 10 built-in tamper negative checks; returns PASS iff all 10 are caught."""
    res, data, html = _build_self_test_fixture()
    r_bytes = json.dumps(res, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    d_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    # Sanity check: un-tampered fixture MUST pass!
    base_rec = verify_payloads(r_bytes, d_bytes, html, market_db=None)
    if not base_rec["passed"]:
        return {"passed": False, "reason": f"Self-test baseline fixture failed: {base_rec['failures']}", "cases": []}

    def _ser(o: Any) -> bytes:
        return json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    def _wrap_html(o: Any) -> str:
        ej = json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
        return f'<!DOCTYPE html><html><body><script id="bt-result-json" type="application/json">{ej}</script></body></html>'

    cases: List[Tuple[str, bytes, bytes, str]] = []

    # 1. Inject NaN
    cases.append((
        "tamper_1_nan",
        r_bytes.decode("utf-8").replace('"data_sha256"', '"injected_nan":NaN,"data_sha256"', 1).encode("utf-8"),
        d_bytes,
        html,
    ))
    # 2. Inject Infinity
    cases.append((
        "tamper_2_infinity",
        r_bytes.decode("utf-8").replace('"data_sha256"', '"injected_inf":Infinity,"data_sha256"', 1).encode("utf-8"),
        d_bytes,
        html,
    ))
    # 3. C1.beta +1e-5
    r3 = copy.deepcopy(res)
    r3["track1"]["confirmatory_tests"][0]["beta"] += 1e-5
    cases.append(("tamper_3_c1_beta", _ser(r3), d_bytes, _wrap_html(r3)))

    # 4. C1.ci90_lo +1e-4
    r4 = copy.deepcopy(res)
    r4["track1"]["confirmatory_tests"][0]["ci90_lo"] += 1e-4
    cases.append(("tamper_4_c1_ci90_lo", _ser(r4), d_bytes, _wrap_html(r4)))

    # 5. C1.p_bh +1e-4
    r5 = copy.deepcopy(res)
    r5["track1"]["confirmatory_tests"][0]["p_bh"] += 1e-4
    cases.append(("tamper_5_c1_p_bh", _ser(r5), d_bytes, _wrap_html(r5)))

    # 6. Flip state label in data.json (re-hashing data_sha256 so math verification catches it)
    d6 = copy.deepcopy(data)
    fi = d6["baskets"]["SOX"]["first_i"] + 2
    d6["baskets"]["SOX"]["states"][fi] = "CROWDED" if d6["baskets"]["SOX"]["states"][fi] != "CROWDED" else "COLD"
    d6_b = _ser(d6)
    r6 = copy.deepcopy(res)
    r6["meta"]["data_sha256"] = hashlib.sha256(d6_b).hexdigest()
    cases.append(("tamper_6_flip_state_label", _ser(r6), d6_b, _wrap_html(r6)))

    # 7. Delete required key
    r7 = copy.deepcopy(res)
    del r7["verdicts"]["roles"]
    cases.append(("tamper_7_delete_required_key", _ser(r7), d_bytes, html))

    # 8. Tamper HTML embedded JSON one number
    bad_html = html.replace(f'"n_days":{res["meta"]["n_days"]}', f'"n_days":{res["meta"]["n_days"] + 1}', 1)
    if bad_html == html:
        bad_html = html.replace(f'"n_days": {res["meta"]["n_days"]}', f'"n_days": {res["meta"]["n_days"] + 1}', 1)
    cases.append(("tamper_8_html_json_mismatch", r_bytes, d_bytes, bad_html))

    # 9. Flip verdicts.roles.hard_timing.verdict
    r9 = copy.deepcopy(res)
    cur_hv = r9["verdicts"]["roles"]["hard_timing"]["verdict"]
    r9["verdicts"]["roles"]["hard_timing"]["verdict"] = "支持" if cur_hv != "支持" else "反驳"
    cases.append(("tamper_9_role_verdict", _ser(r9), d_bytes, _wrap_html(r9)))

    # 10. Perturb track3.ablation.V22.n_hyst_entries +1
    r10 = copy.deepcopy(res)
    r10["track3"]["ablation"]["V22"]["n_hyst_entries"] += 1
    cases.append(("tamper_10_ablation_entries", _ser(r10), d_bytes, _wrap_html(r10)))

    case_results = []
    all_caught = True
    for cname, rb, db, ht in cases:
        rec = verify_payloads(rb, db, ht, market_db=None)
        caught = not rec["passed"]
        if not caught:
            all_caught = False
        case_results.append({
            "case": cname,
            "caught": caught,
            "checks_triggered": [f["check"] for f in rec["failures"]],
        })

    return {"passed": all_caught, "cases": case_results}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Heterogeneous independent verifier for Theme Crowding V2.2 Backtest")
    parser.add_argument("--result", type=Path, default=None, help="Path to *_result.json")
    parser.add_argument("--data", type=Path, default=None, help="Path to *_data.json")
    parser.add_argument("--html", type=Path, default=None, help="Path to *.html report")
    parser.add_argument("--market-db", type=Path, default=None, help="Optional read-only market.db for external anchoring")
    parser.add_argument("--self-test", action="store_true", help="Run 8-case built-in tamper negative test suite")
    args = parser.parse_args(argv)

    has_bundle = any(x is not None for x in (args.result, args.data, args.html))
    if not args.self_test and not has_bundle:
        parser.error("Supply --result, --data, --html and/or --self-test")

    if has_bundle and not all(x is not None for x in (args.result, args.data, args.html)):
        parser.error("--result, --data, and --html must all be provided together")

    exit_code = 0
    if has_bundle:
        try:
            r_bytes = args.result.read_bytes()
            d_bytes = args.data.read_bytes()
            h_text = args.html.read_text(encoding="utf-8")
        except OSError as exc:
            print(json.dumps({"passed": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 6
        receipt = verify_payloads(r_bytes, d_bytes, h_text, market_db=args.market_db)
        print(json.dumps({"verify_receipt": receipt}, ensure_ascii=False, indent=2))
        if not receipt["passed"]:
            exit_code = 6

    if args.self_test:
        st_report = run_self_tests()
        print(json.dumps({"self_test": st_report}, ensure_ascii=False, indent=2))
        if not st_report["passed"]:
            exit_code = 6

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
