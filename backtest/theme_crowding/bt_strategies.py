"""Trading strategy simulator, equal-sleeve composite, and cross-basket rotation (Task 3)."""
from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from backtest.theme_crowding.bt_stats import shift_k_list, shift_labels

SINGLE_STRATEGIES = (
    "BH",
    "EXIT_LAMP",
    "EXIT_RED",
    "HALF_LAMP",
    "LADDER",
    "TRIM_WAIT_LOW",
)

XS_STRATEGIES = (
    "XS_EW",
    "XS_MOM",
    "XS_MOM_NOLAMP",
    "XS_LOWCROWD",
)

VALID_ENTRIES = ("tclose", "t1open", "t1close")


def build_strategy_targets(
    rule: str,
    states: Sequence[str],
    start_idx: int,
) -> List[Optional[List[float]]]:
    """Generate daily target weight vectors for one of the 6 single-basket rules."""
    if rule not in SINGLE_STRATEGIES:
        raise ValueError(f"Unknown single-basket rule: {rule}")

    n = len(states)
    targets: List[Optional[List[float]]] = [None] * n
    cur_trim_w = 1.0

    for t in range(start_idx, n):
        st = states[t]
        if rule == "BH":
            targets[t] = [1.0]
            continue
        if not st:
            continue
        if rule == "EXIT_LAMP":
            w = 0.0 if st in {"WARM", "CROWDED"} else 1.0
        elif rule == "EXIT_RED":
            w = 0.0 if st == "CROWDED" else 1.0
        elif rule == "HALF_LAMP":
            w = 0.5 if st in {"WARM", "CROWDED"} else 1.0
        elif rule == "LADDER":
            if st == "CROWDED":
                w = 0.0
            elif st == "WARM":
                w = 0.5
            else:
                w = 1.0
        else:  # TRIM_WAIT_LOW
            if st in {"WARM", "CROWDED"}:
                cur_trim_w = 0.5
            elif st in {"COLD", "LOW_MILD"}:
                cur_trim_w = 1.0
            w = cur_trim_w
        targets[t] = [w]

    return targets


def compute_equity_metrics(
    equity: np.ndarray,
    start_idx: int,
    cash_rate_annual: float,
    risky_w: Optional[np.ndarray] = None,
    step_turnover: Optional[np.ndarray] = None,
    step_cost: Optional[np.ndarray] = None,
    n_trades: int = 0,
    n_open_fallback: int = 0,
) -> dict:
    """Compute CAGR, excess Sharpe over cash rate, MaxDD, Calmar, turnover, and exposure."""
    eq_active = np.asarray(equity[start_idx:], dtype=float)
    n_steps = len(eq_active) - 1
    if n_steps < 1 or eq_active[0] <= 0.0:
        raise ValueError("Equity series must have at least 2 active points and positive start value")

    total_ret = float(eq_active[-1] / eq_active[0] - 1.0)
    cagr = float((eq_active[-1] / eq_active[0]) ** (252.0 / float(n_steps)) - 1.0) if eq_active[-1] > 0 else -1.0

    daily_ret = eq_active[1:] / eq_active[:-1] - 1.0
    r_cash = (1.0 + float(cash_rate_annual)) ** (1.0 / 252.0) - 1.0
    excess_ret = daily_ret - r_cash

    if len(daily_ret) >= 2:
        ann_vol = float(np.std(daily_ret, ddof=1) * math.sqrt(252.0))
        ex_std = float(np.std(excess_ret, ddof=1))
        sharpe = float(np.mean(excess_ret) / ex_std * math.sqrt(252.0)) if ex_std > 1e-12 else 0.0
    else:
        ann_vol = 0.0
        sharpe = 0.0

    run_max = np.maximum.accumulate(eq_active)
    dd_series = eq_active / run_max - 1.0
    max_dd = float(np.min(dd_series))
    calmar = float(cagr / abs(max_dd)) if max_dd < -1e-12 else 0.0

    time_in_mkt = float(np.mean(risky_w[start_idx:])) if risky_w is not None else 1.0
    tot_turn = float(np.sum(step_turnover[start_idx + 1 :])) if step_turnover is not None else 0.0
    ann_turn = float(tot_turn * (252.0 / float(n_steps)))
    tot_cost = float(np.sum(step_cost[start_idx + 1 :])) if step_cost is not None else 0.0

    return {
        "n_days": int(len(eq_active)),
        "n_steps": int(n_steps),
        "total_return": total_ret,
        "cagr": cagr,
        "annual_vol": ann_vol,
        "sharpe": sharpe,
        "max_dd": max_dd,
        "calmar": calmar,
        "time_in_market": time_in_mkt,
        "annual_turnover": ann_turn,
        "total_cost": tot_cost,
        "n_trades": int(n_trades),
        "n_open_fallback": int(n_open_fallback),
    }


def simulate_portfolio(
    ret_matrix: np.ndarray,
    on_matrix: np.ndarray,
    targets: Sequence[Optional[Sequence[float]]],
    start_idx: int,
    entry: str,
    cost_bps: float,
    cash_rate_annual: float,
    init_mode: str = "invested",
    always_rebalance: bool = False,
) -> dict:
    """Simulate (S, C) equity accounting with zero daily rebalancing drift and exact fees."""
    if entry not in VALID_ENTRIES:
        raise ValueError(f"Invalid entry mode: {entry}")
    if init_mode not in {"invested", "cash"}:
        raise ValueError(f"Invalid init_mode: {init_mode}")

    ret_arr = np.asarray(ret_matrix, dtype=float)
    on_arr = np.asarray(on_matrix, dtype=float)
    if ret_arr.ndim != 2 or on_arr.shape != ret_arr.shape:
        raise ValueError("ret_matrix and on_matrix must be 2D arrays with identical shape")

    n_assets, n_days = ret_arr.shape
    if len(targets) != n_days:
        raise ValueError("targets length must match n_days")
    if start_idx < 0 or start_idx >= n_days - 1:
        raise ValueError(f"Invalid start_idx={start_idx} for n_days={n_days}")

    c = float(cost_bps) * 1e-4
    r_cash = (1.0 + float(cash_rate_annual)) ** (1.0 / 252.0) - 1.0

    if n_assets == 1:
        ret_list = [x if math.isfinite(x) else 0.0 for x in ret_arr[0].tolist()]
        on_list = on_arr[0].tolist()
        s_val = 1.0 if init_mode == "invested" else 0.0
        c_val = 0.0 if init_mode == "invested" else 1.0
        active_w = 1.0 if init_mode == "invested" else 0.0
        equity_l = [math.nan] * n_days
        risky_l = [math.nan] * n_days
        turn_l = [0.0] * n_days
        cost_l = [0.0] * n_days
        equity_l[start_idx] = 1.0
        risky_l[start_idx] = s_val
        trade_log: List[dict] = []
        n_open_fallback = 0

        for t in range(start_idx, n_days - 1):
            i = t + 1
            w_raw = targets[t]
            need_trade = False
            w_req = active_w
            if w_raw is not None:
                w_req = float(w_raw[0])
                need_trade = True if always_rebalance else (abs(w_req - active_w) > 1e-12)
            r_i = ret_list[i]

            if entry == "tclose":
                if need_trade:
                    e_before = s_val + c_val
                    s_new = w_req * e_before
                    vol = abs(s_new - s_val)
                    fee = c * vol
                    s_val = s_new
                    c_val = e_before - s_new - fee
                    active_w = w_req
                    if vol > 1e-15 and e_before > 0.0:
                        turn_l[i] = vol / e_before
                        cost_l[i] = fee / e_before
                        trade_log.append(
                            {
                                "idx": int(t),
                                "exec_idx": int(i),
                                "equity_before": e_before,
                                "equity_after": s_val + c_val,
                                "turnover_dollars": vol,
                                "fee": fee,
                            }
                        )
                s_val *= 1.0 + r_i
                c_val *= 1.0 + r_cash
            elif entry == "t1open":
                if need_trade:
                    involved = (abs(s_val) > 1e-15) or (abs(w_req) > 1e-15)
                    on_v = float(on_list[i]) if involved else 0.0
                    all_on_ok = (not involved) or (math.isfinite(on_v) and on_v > -0.99)
                    if all_on_ok:
                        s_open = s_val * (1.0 + on_v) if involved else s_val
                        e_open = s_open + c_val
                        s_new = w_req * e_open
                        vol = abs(s_new - s_open)
                        fee = c * vol
                        c_post = e_open - s_new - fee
                        active_w = w_req
                        if vol > 1e-15 and e_open > 0.0:
                            turn_l[i] = vol / e_open
                            cost_l[i] = fee / e_open
                            trade_log.append(
                                {
                                    "idx": int(t),
                                    "exec_idx": int(i),
                                    "equity_before": e_open,
                                    "equity_after": s_new + c_post,
                                    "turnover_dollars": vol,
                                    "fee": fee,
                                }
                            )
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
                        fee = c * vol
                        s_val = s_new
                        c_val = e_before - s_new - fee
                        active_w = w_req
                        if vol > 1e-15 and e_before > 0.0:
                            turn_l[i] = vol / e_before
                            cost_l[i] = fee / e_before
                            trade_log.append(
                                {
                                    "idx": int(t),
                                    "exec_idx": int(i),
                                    "equity_before": e_before,
                                    "equity_after": s_val + c_val,
                                    "turnover_dollars": vol,
                                    "fee": fee,
                                }
                            )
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
                    fee = c * vol
                    s_val = s_new
                    c_val = e_before - s_new - fee
                    active_w = w_req
                    if vol > 1e-15 and e_before > 0.0:
                        turn_l[i] = vol / e_before
                        cost_l[i] = fee / e_before
                        trade_log.append(
                            {
                                "idx": int(t),
                                "exec_idx": int(i),
                                "equity_before": e_before,
                                "equity_after": s_val + c_val,
                                "turnover_dollars": vol,
                                "fee": fee,
                            }
                        )

            eq_i = s_val + c_val
            equity_l[i] = eq_i
            risky_l[i] = s_val / eq_i if eq_i > 0.0 else 0.0

        equity = np.asarray(equity_l, dtype=float)
        risky_w = np.asarray(risky_l, dtype=float)
        step_turnover = np.asarray(turn_l, dtype=float)
        step_cost = np.asarray(cost_l, dtype=float)
        metrics = compute_equity_metrics(
            equity=equity,
            start_idx=start_idx,
            cash_rate_annual=cash_rate_annual,
            risky_w=risky_w,
            step_turnover=step_turnover,
            step_cost=step_cost,
            n_trades=len(trade_log),
            n_open_fallback=n_open_fallback,
        )
        return {
            "start_idx": int(start_idx),
            "equity": equity,
            "risky_w": risky_w,
            "step_turnover": step_turnover,
            "step_cost": step_cost,
            "total_cost": metrics["total_cost"],
            "n_trades": len(trade_log),
            "n_open_fallback": n_open_fallback,
            "trade_log": trade_log,
            "metrics": metrics,
        }

    if init_mode == "invested":
        if n_assets != 1:
            raise ValueError("invested init_mode requires single asset")
        s_vec = np.array([1.0], dtype=float)
        c_val = 0.0
        active_target = np.array([1.0], dtype=float)
    else:
        s_vec = np.zeros(n_assets, dtype=float)
        c_val = 1.0
        active_target = np.zeros(n_assets, dtype=float)

    equity = np.full(n_days, np.nan, dtype=float)
    risky_w = np.full(n_days, np.nan, dtype=float)
    step_turnover = np.zeros(n_days, dtype=float)
    step_cost = np.zeros(n_days, dtype=float)
    equity[start_idx] = 1.0
    risky_w[start_idx] = float(np.sum(s_vec))

    trade_log: List[dict] = []
    n_open_fallback = 0
    pending_w: Optional[np.ndarray] = None

    def _exec_trade(
        s_cur: np.ndarray,
        c_cur: float,
        w_req: np.ndarray,
        t_sig: int,
        bar_i: int,
    ) -> Tuple[np.ndarray, float]:
        e_before = float(np.sum(s_cur)) + c_cur
        s_new = w_req * e_before
        vol = float(np.sum(np.abs(s_new - s_cur)))
        fee = c * vol
        c_new = e_before - float(np.sum(s_new)) - fee
        if vol > 1e-15 and e_before > 0.0:
            step_turnover[bar_i] = vol / e_before
            step_cost[bar_i] = fee / e_before
            trade_log.append(
                {
                    "idx": int(t_sig),
                    "exec_idx": int(bar_i),
                    "equity_before": e_before,
                    "equity_after": float(np.sum(s_new)) + c_new,
                    "turnover_dollars": vol,
                    "fee": fee,
                }
            )
        return s_new, c_new

    def _close_tradable(s_cur: np.ndarray, w_req: np.ndarray, raw_ok: np.ndarray) -> bool:
        involved = (np.abs(s_cur) > 1e-15) | (np.abs(w_req) > 1e-15)
        return bool(np.all(raw_ok | (~involved)))

    for t in range(start_idx, n_days - 1):
        i = t + 1
        w_raw = targets[t]
        need_trade = False
        w_req = active_target
        if w_raw is not None:
            cand_w = np.asarray(w_raw, dtype=float)
            if always_rebalance or not np.allclose(cand_w, active_target, atol=1e-12, rtol=0.0):
                pending_w = cand_w.copy()
            else:
                pending_w = None
        if pending_w is not None:
            need_trade = True
            w_req = pending_w

        raw_ret_ok = np.isfinite(ret_arr[:, i])
        r_i = np.where(raw_ret_ok, ret_arr[:, i], 0.0)

        if entry == "tclose":
            if need_trade:
                raw_ret_ok_t = np.ones(n_assets, dtype=bool) if t == 0 else np.isfinite(ret_arr[:, t])
                if _close_tradable(s_vec, w_req, raw_ret_ok_t):
                    s_vec, c_val = _exec_trade(s_vec, c_val, w_req, t, i)
                    active_target = w_req.copy()
                    pending_w = None
                else:
                    pending_w = w_req.copy()
            s_vec = s_vec * (1.0 + r_i)
            c_val = c_val * (1.0 + r_cash)
        elif entry == "t1open":
            if need_trade:
                involved = (np.abs(s_vec) > 1e-15) | (np.abs(w_req) > 1e-15)
                inv_idx = np.flatnonzero(involved)
                all_on_ok = all(
                    math.isfinite(float(on_arr[k, i])) and float(on_arr[k, i]) > -0.99
                    for k in inv_idx
                )
                if all_on_ok:
                    on_vec = np.where(involved, on_arr[:, i], 0.0)
                    s_open = s_vec * (1.0 + on_vec)
                    s_post, c_post = _exec_trade(s_open, c_val, w_req, t, i)
                    active_target = w_req.copy()
                    pending_w = None
                    r_intra = np.where(involved, (1.0 + r_i) / (1.0 + on_vec) - 1.0, 0.0)
                    s_vec = s_post * (1.0 + r_intra)
                    c_val = c_post * (1.0 + r_cash)
                else:
                    s_vec = s_vec * (1.0 + r_i)
                    c_val = c_val * (1.0 + r_cash)
                    if _close_tradable(s_vec, w_req, raw_ret_ok):
                        n_open_fallback += 1
                        s_vec, c_val = _exec_trade(s_vec, c_val, w_req, t, i)
                        active_target = w_req.copy()
                        pending_w = None
                    else:
                        pending_w = w_req.copy()
            else:
                s_vec = s_vec * (1.0 + r_i)
                c_val = c_val * (1.0 + r_cash)
        else:  # t1close
            s_vec = s_vec * (1.0 + r_i)
            c_val = c_val * (1.0 + r_cash)
            if need_trade:
                if _close_tradable(s_vec, w_req, raw_ret_ok):
                    s_vec, c_val = _exec_trade(s_vec, c_val, w_req, t, i)
                    active_target = w_req.copy()
                    pending_w = None
                else:
                    pending_w = w_req.copy()

        eq_i = float(np.sum(s_vec)) + c_val
        equity[i] = eq_i
        risky_w[i] = float(np.sum(s_vec)) / eq_i if eq_i > 0.0 else 0.0

    metrics = compute_equity_metrics(
        equity=equity,
        start_idx=start_idx,
        cash_rate_annual=cash_rate_annual,
        risky_w=risky_w,
        step_turnover=step_turnover,
        step_cost=step_cost,
        n_trades=len(trade_log),
        n_open_fallback=n_open_fallback,
    )
    return {
        "start_idx": int(start_idx),
        "equity": equity,
        "risky_w": risky_w,
        "step_turnover": step_turnover,
        "step_cost": step_cost,
        "total_cost": metrics["total_cost"],
        "n_trades": len(trade_log),
        "n_open_fallback": n_open_fallback,
        "trade_log": trade_log,
        "metrics": metrics,
    }


def equal_sleeve_composite(
    sleeve_results: Mapping[str, dict],
    cash_rate_annual: float,
) -> dict:
    """Combine single-basket sleeve curves using arithmetic mean of active daily returns."""
    if not sleeve_results:
        raise ValueError("sleeve_results must be non-empty")

    codes = list(sleeve_results.keys())
    n_days = len(sleeve_results[codes[0]]["equity"])
    starts = {c: int(sleeve_results[c]["start_idx"]) for c in codes}
    comp_start = min(starts.values())

    comp_eq = np.full(n_days, np.nan, dtype=float)
    comp_risky_w = np.full(n_days, np.nan, dtype=float)
    comp_turn = np.zeros(n_days, dtype=float)
    comp_cost = np.zeros(n_days, dtype=float)

    comp_eq[comp_start] = 1.0
    init_w = [float(sleeve_results[c]["risky_w"][comp_start]) for c in codes if starts[c] == comp_start]
    comp_risky_w[comp_start] = float(np.mean(init_w)) if init_w else 1.0

    n_trades_tot = sum(int(sleeve_results[c]["n_trades"]) for c in codes)
    n_fb_tot = sum(int(sleeve_results[c]["n_open_fallback"]) for c in codes)

    n_sleeves = len(codes)
    active_mat = np.zeros((n_sleeves, n_days), dtype=bool)
    ret_mat = np.zeros((n_sleeves, n_days), dtype=float)
    rw_mat = np.zeros((n_sleeves, n_days), dtype=float)
    tn_mat = np.zeros((n_sleeves, n_days), dtype=float)
    cs_mat = np.zeros((n_sleeves, n_days), dtype=float)
    for idx_c, c in enumerate(codes):
        st = starts[c]
        sr = sleeve_results[c]
        eq_c = sr["equity"]
        if st + 1 < n_days:
            active_mat[idx_c, st + 1 :] = True
            ret_mat[idx_c, st + 1 :] = eq_c[st + 1 :] / eq_c[st:-1] - 1.0
            rw_mat[idx_c, st + 1 :] = sr["risky_w"][st + 1 :]
            tn_mat[idx_c, st + 1 :] = sr["step_turnover"][st + 1 :]
            cs_mat[idx_c, st + 1 :] = sr["step_cost"][st + 1 :]

    cnt_active = np.sum(active_mat[:, comp_start + 1 :], axis=0)
    r_mean_arr = np.sum(np.where(active_mat[:, comp_start + 1 :], ret_mat[:, comp_start + 1 :], 0.0), axis=0) / cnt_active
    comp_eq[comp_start + 1 :] = np.cumprod(1.0 + r_mean_arr)
    comp_risky_w[comp_start + 1 :] = (
        np.sum(np.where(active_mat[:, comp_start + 1 :], rw_mat[:, comp_start + 1 :], 0.0), axis=0) / cnt_active
    )
    comp_turn[comp_start + 1 :] = (
        np.sum(np.where(active_mat[:, comp_start + 1 :], tn_mat[:, comp_start + 1 :], 0.0), axis=0) / cnt_active
    )
    comp_cost[comp_start + 1 :] = (
        np.sum(np.where(active_mat[:, comp_start + 1 :], cs_mat[:, comp_start + 1 :], 0.0), axis=0) / cnt_active
    )

    metrics = compute_equity_metrics(
        equity=comp_eq,
        start_idx=comp_start,
        cash_rate_annual=cash_rate_annual,
        risky_w=comp_risky_w,
        step_turnover=comp_turn,
        step_cost=comp_cost,
        n_trades=n_trades_tot,
        n_open_fallback=n_fb_tot,
    )
    return {
        "start_idx": int(comp_start),
        "equity": comp_eq,
        "risky_w": comp_risky_w,
        "step_turnover": comp_turn,
        "step_cost": comp_cost,
        "metrics": metrics,
    }


def run_cross_basket_rotation(
    baskets: Mapping[str, Mapping[str, Any]],
    calendar: Sequence[str],
    top_k: int,
    entry: str,
    cost_bps: float,
    cash_rate_annual: float,
    rebalance_freq: int = 21,
) -> Dict[str, dict]:
    """Run descriptive 21-trading-day cross-basket rotation strategies."""
    if not baskets:
        raise ValueError("baskets must be non-empty")

    codes = sorted(baskets.keys())
    n_assets = len(codes)
    n_days = len(calendar)
    code_to_pos = {c: idx for idx, c in enumerate(codes)}

    ret_matrix = np.vstack([np.asarray(baskets[c]["b_ret"], dtype=float) for c in codes])
    on_matrix = np.vstack([np.asarray(baskets[c]["b_on"], dtype=float) for c in codes])
    valid_mat = np.vstack([np.asarray(baskets[c]["valid"], dtype=bool) for c in codes])
    nav_mat = np.vstack([np.asarray(baskets[c]["b_nav"], dtype=float) for c in codes])
    crowd_mat = np.vstack([np.asarray(baskets[c]["crowd"], dtype=float) for c in codes])

    min_valid_needed = min(3, n_assets)
    valid_counts = np.sum(valid_mat, axis=0)
    eligible_days = np.flatnonzero(valid_counts >= min_valid_needed)
    if len(eligible_days) == 0:
        raise ValueError("No calendar date has enough valid baskets for cross-basket rotation")
    xs_start = int(eligible_days[0])
    if xs_start >= n_days - 1:
        raise ValueError("xs_start leaves zero forward trading bars")

    results: Dict[str, dict] = {}
    for rule in XS_STRATEGIES:
        targets: List[Optional[List[float]]] = [None] * n_days
        reb_log: List[dict] = []

        for t in range(xs_start, n_days - 1):
            if (t - xs_start) % rebalance_freq != 0:
                continue
            valid_codes = [c for c in codes if valid_mat[code_to_pos[c], t]]
            w_vec = [0.0] * n_assets
            selected: List[str] = []

            if rule == "XS_EW":
                selected = list(valid_codes)
                if selected:
                    wt = 1.0 / float(len(selected))
                    for c in selected:
                        w_vec[code_to_pos[c]] = wt
            elif rule in {"XS_MOM", "XS_MOM_NOLAMP"}:
                scored: List[Tuple[float, str]] = []
                for c in valid_codes:
                    p = code_to_pos[c]
                    if rule == "XS_MOM_NOLAMP" and baskets[c]["states"][t] in {"WARM", "CROWDED"}:
                        continue
                    if t >= 126 and nav_mat[p, t - 126] > 0.0 and nav_mat[p, t] > 0.0:
                        mom = float(nav_mat[p, t] / nav_mat[p, t - 126] - 1.0)
                        if math.isfinite(mom):
                            scored.append((mom, c))
                scored.sort(key=lambda item: (-item[0], item[1]))
                selected = [c for _, c in scored[:top_k]]
                wt = 1.0 / float(top_k) if top_k > 0 else 0.0
                for c in selected:
                    w_vec[code_to_pos[c]] = wt
            else:  # XS_LOWCROWD
                scored_c: List[Tuple[float, str]] = []
                for c in valid_codes:
                    p = code_to_pos[c]
                    cv = float(crowd_mat[p, t])
                    if math.isfinite(cv):
                        scored_c.append((cv, c))
                scored_c.sort(key=lambda item: (item[0], item[1]))
                selected = [c for _, c in scored_c[:top_k]]
                wt = 1.0 / float(top_k) if top_k > 0 else 0.0
                for c in selected:
                    w_vec[code_to_pos[c]] = wt

            targets[t] = w_vec
            reb_log.append(
                {
                    "idx": int(t),
                    "date": calendar[t],
                    "selected": selected,
                    "cash_weight": max(0.0, 1.0 - float(sum(w_vec))),
                }
            )

        sim = simulate_portfolio(
            ret_matrix=ret_matrix,
            on_matrix=on_matrix,
            targets=targets,
            start_idx=xs_start,
            entry=entry,
            cost_bps=cost_bps,
            cash_rate_annual=cash_rate_annual,
            init_mode="cash",
            always_rebalance=True,
        )
        sim["rebalance_log"] = reb_log
        results[rule] = sim

    return results


def strategy_placebo_test(
    baskets: Mapping[str, Mapping[str, Any]],
    obs_comp_by_rule: Mapping[str, dict],
    entry: str = "t1open",
    cost_bps: float = 10.0,
    cash_rate_annual: float = 0.04,
    guard: int = 25,
    rules: Optional[Sequence[str]] = None,
) -> Dict[str, dict]:
    """Run both per-basket valid-slice and synchronous common-window circular-shift placebo tests."""
    codes = list(baskets.keys())
    valid_lengths = [int(np.sum(np.asarray(baskets[c]["valid"], dtype=bool))) for c in codes]
    n_min = min(valid_lengths) if valid_lengths else 0
    ks = shift_k_list(n_min, horizon=20, guard=guard)

    bh_m = obs_comp_by_rule["BH"]["metrics"]
    rules_test = list(rules) if rules is not None else [r for r in SINGLE_STRATEGIES if r != "BH"]

    obs_deltas: Dict[str, dict] = {}
    perm_deltas: Dict[str, Dict[str, List[float]]] = {
        r: {"sharpe": [], "max_dd": [], "calmar": []} for r in rules_test
    }
    for r in rules_test:
        m = obs_comp_by_rule[r]["metrics"]
        obs_deltas[r] = {
            "delta_sharpe": float(m["sharpe"] - bh_m["sharpe"]),
            "delta_max_dd": float(m["max_dd"] - bh_m["max_dd"]),
            "delta_calmar": float(m["calmar"] - bh_m["calmar"]),
        }

    ret_by_c = {c: np.asarray(baskets[c]["b_ret"], dtype=float)[None, :] for c in codes}
    on_by_c = {c: np.asarray(baskets[c]["b_on"], dtype=float)[None, :] for c in codes}
    start_by_c = {c: int(baskets[c]["first_i"]) for c in codes}

    for k in ks:
        shifted_states = shift_labels(baskets, k)
        for r in rules_test:
            sleeves = {
                c: simulate_portfolio(
                    ret_matrix=ret_by_c[c],
                    on_matrix=on_by_c[c],
                    targets=build_strategy_targets(r, shifted_states[c], start_by_c[c]),
                    start_idx=start_by_c[c],
                    entry=entry,
                    cost_bps=cost_bps,
                    cash_rate_annual=cash_rate_annual,
                    init_mode="invested",
                )
                for c in codes
            }
            comp_k = equal_sleeve_composite(sleeves, cash_rate_annual=cash_rate_annual)
            mk = comp_k["metrics"]
            perm_deltas[r]["sharpe"].append(float(mk["sharpe"] - bh_m["sharpe"]))
            perm_deltas[r]["max_dd"].append(float(mk["max_dd"] - bh_m["max_dd"]))
            perm_deltas[r]["calmar"].append(float(mk["calmar"] - bh_m["calmar"]))

    # Synchronous common-calendar circular shift over exact common valid intersection
    n_days = len(baskets[codes[0]]["valid"]) if codes else 0
    if codes:
        common_mask = np.ones(n_days, dtype=bool)
        for c in codes:
            common_mask &= np.asarray(baskets[c]["valid"], dtype=bool)
        vi_common = np.flatnonzero(common_mask)
    else:
        common_mask = np.zeros(n_days, dtype=bool)
        vi_common = np.zeros(0, dtype=int)
    n_common = int(len(vi_common))
    common_start_idx = int(vi_common[0]) if n_common > 0 else 0
    ks_sync = shift_k_list(n_common, horizon=20, guard=guard)
    obs_sync_deltas: Dict[str, dict] = {}
    perm_sync_deltas: Dict[str, Dict[str, List[float]]] = {
        r: {"sharpe": [], "max_dd": [], "calmar": []} for r in rules_test
    }
    if ks_sync and n_days - common_start_idx >= 2:
        obs_sync_states = {
            c: [baskets[c]["states"][idx] if common_mask[idx] else "" for idx in range(n_days)]
            for c in codes
        }
        obs_bh_sync = equal_sleeve_composite(
            {
                c: simulate_portfolio(
                    ret_matrix=ret_by_c[c],
                    on_matrix=on_by_c[c],
                    targets=build_strategy_targets("BH", obs_sync_states[c], common_start_idx),
                    start_idx=common_start_idx,
                    entry=entry,
                    cost_bps=cost_bps,
                    cash_rate_annual=cash_rate_annual,
                    init_mode="invested",
                )
                for c in codes
            },
            cash_rate_annual=cash_rate_annual,
        )["metrics"]
        for r in rules_test:
            obs_r_sync = equal_sleeve_composite(
                {
                    c: simulate_portfolio(
                        ret_matrix=ret_by_c[c],
                        on_matrix=on_by_c[c],
                        targets=build_strategy_targets(r, obs_sync_states[c], common_start_idx),
                        start_idx=common_start_idx,
                        entry=entry,
                        cost_bps=cost_bps,
                        cash_rate_annual=cash_rate_annual,
                        init_mode="invested",
                    )
                    for c in codes
                },
                cash_rate_annual=cash_rate_annual,
            )["metrics"]
            obs_sync_deltas[r] = {
                "delta_sharpe_sync": float(obs_r_sync["sharpe"] - obs_bh_sync["sharpe"]),
                "delta_max_dd_sync": float(obs_r_sync["max_dd"] - obs_bh_sync["max_dd"]),
                "delta_calmar_sync": float(obs_r_sync["calmar"] - obs_bh_sync["calmar"]),
            }

        state_arrs = {c: np.asarray(baskets[c]["states"], dtype=object) for c in codes}
        for k in ks_sync:
            sync_states: Dict[str, List[str]] = {}
            for c in codes:
                shifted_arr = np.full(n_days, "", dtype=object)
                shifted_arr[vi_common] = np.roll(state_arrs[c][vi_common], k)
                sync_states[c] = shifted_arr.tolist()
            for r in rules_test:
                sleeves_s = {
                    c: simulate_portfolio(
                        ret_matrix=ret_by_c[c],
                        on_matrix=on_by_c[c],
                        targets=build_strategy_targets(r, sync_states[c], common_start_idx),
                        start_idx=common_start_idx,
                        entry=entry,
                        cost_bps=cost_bps,
                        cash_rate_annual=cash_rate_annual,
                        init_mode="invested",
                    )
                    for c in codes
                }
                ms = equal_sleeve_composite(sleeves_s, cash_rate_annual=cash_rate_annual)["metrics"]
                perm_sync_deltas[r]["sharpe"].append(float(ms["sharpe"] - obs_bh_sync["sharpe"]))
                perm_sync_deltas[r]["max_dd"].append(float(ms["max_dd"] - obs_bh_sync["max_dd"]))
                perm_sync_deltas[r]["calmar"].append(float(ms["calmar"] - obs_bh_sync["calmar"]))

    out: Dict[str, dict] = {}
    k_cnt = len(ks)
    ks_cnt = len(ks_sync)
    for r in rules_test:
        entry_out: dict = {
            **obs_deltas[r],
            "n_shifts": k_cnt,
            "common_start_idx": int(common_start_idx),
        }
        if k_cnt == 0:
            entry_out.update({"p_sharpe_hi": None, "p_mdd_hi": None, "p_calmar_hi": None})
        else:
            sh_arr = np.asarray(perm_deltas[r]["sharpe"], dtype=float)
            md_arr = np.asarray(perm_deltas[r]["max_dd"], dtype=float)
            ca_arr = np.asarray(perm_deltas[r]["calmar"], dtype=float)
            entry_out.update({
                "p_sharpe_hi": float((1 + int(np.sum(sh_arr >= obs_deltas[r]["delta_sharpe"] - 1e-15))) / (1 + k_cnt)),
                "p_mdd_hi": float((1 + int(np.sum(md_arr >= obs_deltas[r]["delta_max_dd"] - 1e-15))) / (1 + k_cnt)),
                "p_calmar_hi": float((1 + int(np.sum(ca_arr >= obs_deltas[r]["delta_calmar"] - 1e-15))) / (1 + k_cnt)),
            })

        if ks_cnt == 0 or r not in obs_sync_deltas:
            entry_out.update({
                "delta_sharpe_sync": None,
                "delta_max_dd_sync": None,
                "delta_calmar_sync": None,
                "n_shifts_sync": 0,
                "p_sharpe_hi_sync": None,
                "p_mdd_hi_sync": None,
                "p_calmar_hi_sync": None,
            })
        else:
            ss_arr = np.asarray(perm_sync_deltas[r]["sharpe"], dtype=float)
            ms_arr = np.asarray(perm_sync_deltas[r]["max_dd"], dtype=float)
            cs_arr = np.asarray(perm_sync_deltas[r]["calmar"], dtype=float)
            ds_obs = obs_sync_deltas[r]
            entry_out.update({
                **ds_obs,
                "n_shifts_sync": ks_cnt,
                "p_sharpe_hi_sync": float((1 + int(np.sum(ss_arr >= ds_obs["delta_sharpe_sync"] - 1e-15))) / (1 + ks_cnt)),
                "p_mdd_hi_sync": float((1 + int(np.sum(ms_arr >= ds_obs["delta_max_dd_sync"] - 1e-15))) / (1 + ks_cnt)),
                "p_calmar_hi_sync": float((1 + int(np.sum(cs_arr >= ds_obs["delta_calmar_sync"] - 1e-15))) / (1 + ks_cnt)),
            })
        out[r] = entry_out
    return out
