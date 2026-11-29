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
import bisect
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
from scipy.stats import spearmanr, t as t_dist, ttest_1samp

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
XS_STRATEGIES = ("XS_EW", "XS_MOM", "XS_MOM_NOLAMP", "XS_LOWCROWD")
HORIZONS_STATE = (10, 20, 40, 60)
COST_GRID_BPS = (0.0, 5.0, 10.0, 25.0, 50.0)
CASH_GRID = (("4.0%", 0.04), ("0.0%", 0.0))
ENTRY_GRID = ("t1open", "tclose", "t1close")


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {token}")


def _parse_finite_float(token: str) -> float:
    val = float(token)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite float overflow rejected: {token}")
    return val


def _loads_strict(raw_bytes: bytes) -> Any:
    return json.loads(
        raw_bytes.decode("utf-8"),
        parse_constant=_reject_non_finite,
        parse_float=_parse_finite_float,
    )


def _scan_non_finite(obj: Any, path: str = "root") -> Optional[str]:
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return f"Non-finite float at {path}: {obj}"
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            err = _scan_non_finite(v, f"{path}.{k}")
            if err is not None:
                return err
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            err = _scan_non_finite(v, f"{path}[{idx}]")
            if err is not None:
                return err
    return None


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _num_close(rv: Any, hv: Any, tol: float) -> bool:
    if not (_is_finite_num(rv) and _is_finite_num(hv)):
        return False
    return abs(float(rv) - float(hv)) <= tol


def _opt_num_close(rv: Any, hv: Any, tol: float) -> bool:
    if hv is None:
        return rv is None
    if rv is None:
        return False
    return _num_close(rv, hv, tol)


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
    for key in ("version", "strict_pit_disclosures", "as_of", "n_days", "data_sha256", "pools", "hygiene"):
        if key not in meta:
            _fail("schema_required_key", f"Missing meta.{key}")
    if meta.get("strict_pit_disclosures") is not True:
        _fail("strict_pit_disclosures", "meta.strict_pit_disclosures must be True")
    if data.get("strict_pit_disclosures") is not True:
        _fail("strict_pit_disclosures", "data.strict_pit_disclosures must be True")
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
        pvp = verdicts["decision_card"].get("prior_vs_posterior")
        if pvp is not None:
            if not isinstance(pvp, list) or not all(isinstance(x, dict) and isinstance(x.get("prior_id"), str) for x in pvp):
                _fail("schema_required_key", "verdicts.decision_card.prior_vs_posterior must be list of dicts with prior_id")
            else:
                p_ids = [x["prior_id"] for x in pvp]
                if len(p_ids) != len(set(p_ids)):
                    _fail("schema_required_key", f"Duplicate prior_id in prior_vs_posterior: {p_ids}")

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
    ct = t1.get("confirmatory_tests")
    if not isinstance(ct, list) or len(ct) != 8 or not all(isinstance(x, dict) for x in ct):
        _fail("schema_required_key", "confirmatory_tests must be a list of 8 dicts")
    else:
        c_ids = [x.get("id") for x in ct]
        if c_ids != [f"C{k}" for k in range(1, 9)]:
            _fail("schema_required_key", f"confirmatory_tests IDs mismatch: {c_ids}")
        for item in ct:
            for ik in ("beta", "se", "t_stat", "p_val", "p_bh", "p_placebo_2s", "beta_common", "p_placebo_sync_2s", "ci90_lo", "ci90_hi", "mde80", "delta_neg", "verdict"):
                if ik not in item:
                    _fail("schema_required_key", f"Missing {item.get('id')}.{ik}")
            for int_k in ("df", "n_obs", "n_active_days", "n_comp", "n_same_sign", "k_placebo", "k_placebo_sync", "n_common_days"):
                if int_k in item and not _is_strict_int(item[int_k]):
                    _fail("int_type", f"{item.get('id')}.{int_k} must be strict int")

    for k in ("single_baskets", "composites", "strategy_placebo", "cross_rotation"):
        if k not in res["track2"]:
            _fail("schema_required_key", f"Missing track2.{k}")
    if isinstance(res["track2"].get("strategy_placebo"), dict):
        for sk in [r for r in SINGLE_STRATEGIES if r != "BH"]:
            if sk not in res["track2"]["strategy_placebo"]:
                _fail("schema_required_key", f"Missing track2.strategy_placebo.{sk}")

    for k in ("ablation", "perturbations"):
        if k not in res["track3"]:
            _fail("schema_required_key", f"Missing track3.{k}")
    if isinstance(res["track3"].get("ablation"), dict):
        for av in ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL"):
            if av not in res["track3"]["ablation"]:
                _fail("schema_required_key", f"Missing track3.ablation.{av}")
    if isinstance(res["track3"].get("perturbations"), dict):
        for pk in ("hot_thresholds", "low_vol_split"):
            if pk not in res["track3"]["perturbations"]:
                _fail("schema_required_key", f"Missing track3.perturbations.{pk}")

    if isinstance(data.get("baskets"), dict):
        for code in POOLS["ALL_7"]:
            bd = data["baskets"].get(code)
            if not isinstance(bd, dict) or "sub_raw" not in bd:
                _fail("schema_required_data_key", f"Missing data.baskets.{code}.sub_raw")
            elif isinstance(bd["sub_raw"], dict):
                for srk in ("mom", "exvol", "exvol_ug", "dvshare", "turn", "val", "val500"):
                    if srk not in bd["sub_raw"]:
                        _fail("schema_required_data_key", f"Missing data.baskets.{code}.sub_raw.{srk}")
            if isinstance(bd, dict) and "first_disclosure_date" not in bd:
                _fail("schema_required_data_key", f"Missing data.baskets.{code}.first_disclosure_date")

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
        mdd = 0.0
        peak = path[0]
        for px in path:
            if px > peak:
                peak = px
            dd = px / peak - 1.0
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

    d_valid_base: Dict[str, np.ndarray] = {}
    y_valid_base: Dict[str, np.ndarray] = {}
    for c, bf in baskets_data.items():
        vi = valid_idxs[c]
        sts = bf["states"]
        if group_kind == "hot_vs_rest":
            d_valid_base[c] = np.array([1.0 if sts[i] in {"WARM", "CROWDED"} else 0.0 for i in vi], dtype=float)
        else:
            d_valid_base[c] = np.array(
                [1.0 if sts[i] == "PULLBACK_HIGHVOL" else (0.0 if sts[i] == "COLD" else np.nan) for i in vi],
                dtype=float,
            )
        y_valid_base[c] = y_by_b[c][vi]

    betas_perm: List[float] = []
    for k in range(g, n_min - g + 1):
        q_xx = 0.0
        q_xy = 0.0
        for c, d_orig in d_valid_base.items():
            d_sub = np.roll(d_orig, k)
            y_sub = y_valid_base[c]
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


def _het_placebo_sync(
    baskets_data: Mapping[str, Mapping[str, Any]],
    group_kind: str,
    y_by_b: Mapping[str, np.ndarray],
    horizon: int,
) -> dict:
    codes = list(baskets_data.keys())
    n_days = len(baskets_data[codes[0]]["valid"])
    common_mask = np.ones(n_days, dtype=bool)
    for c in codes:
        common_mask &= np.asarray(baskets_data[c]["valid"], dtype=bool)
    common_idx = np.flatnonzero(common_mask)
    n_common = int(len(common_idx))
    g = max(horizon + 1, 25)
    if n_common == 0:
        return {"beta_common": None, "p_placebo_sync_2s": None, "k_placebo_sync": 0, "n_common_days": 0}

    n_b = len(codes)
    d_base = np.full((n_common, n_b), np.nan, dtype=float)
    y_mat = np.full((n_common, n_b), np.nan, dtype=float)
    for j, c in enumerate(codes):
        sts = baskets_data[c]["states"]
        y_mat[:, j] = y_by_b[c][common_idx]
        for r_i, cal_i in enumerate(common_idx):
            s = sts[cal_i]
            if group_kind == "hot_vs_rest":
                if s:
                    d_base[r_i, j] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
            else:
                if s == "PULLBACK_HIGHVOL":
                    d_base[r_i, j] = 1.0
                elif s == "COLD":
                    d_base[r_i, j] = 0.0

    def _beta_sync(d_m: np.ndarray) -> Optional[float]:
        q_xx = 0.0
        q_xy = 0.0
        for j in range(n_b):
            dc = d_m[:, j]
            yc = y_mat[:, j]
            m = np.isfinite(dc) & np.isfinite(yc)
            nv = int(np.sum(m))
            if nv < 2:
                continue
            dv = dc[m]
            sd = float(np.sum(dv))
            if not (0.0 < sd < float(nv)):
                continue
            yv = yc[m]
            dt = dv - sd / float(nv)
            yt = yv - float(np.mean(yv))
            q_xx += float(np.dot(dt, dt))
            q_xy += float(np.dot(dt, yt))
        return float(q_xy / q_xx) if q_xx > 1e-12 else None

    beta_common = _beta_sync(d_base)
    if beta_common is None or n_common - g < g:
        return {"beta_common": beta_common, "p_placebo_sync_2s": None, "k_placebo_sync": 0, "n_common_days": n_common}

    betas_p: List[float] = []
    for k in range(g, n_common - g + 1):
        bk = _beta_sync(np.roll(d_base, k, axis=0))
        if bk is not None and math.isfinite(bk):
            betas_p.append(bk)
    if not betas_p:
        return {"beta_common": beta_common, "p_placebo_sync_2s": None, "k_placebo_sync": 0, "n_common_days": n_common}
    arr = np.asarray(betas_p, dtype=float)
    return {
        "beta_common": beta_common,
        "p_placebo_sync_2s": float((1 + int(np.sum(np.abs(arr) >= abs(beta_common) - 1e-15))) / (1 + len(arr))),
        "k_placebo_sync": int(len(arr)),
        "n_common_days": n_common,
    }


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
    step_turnover = np.zeros(n_days, dtype=float)
    step_cost = np.zeros(n_days, dtype=float)
    tot_turn = 0.0
    tot_cost = 0.0
    n_trades = 0

    s_val = 1.0
    c_val = 0.0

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
        if exec_bar - 1 >= cur_bar:
            s_val, c_val = _fill_hold_span(cur_bar, exec_bar - 1, s_val, c_val)

        r_ex = float(r_clean[exec_bar])
        on_ex = float(on[exec_bar])
        if entry == "tclose":
            e_before = s_val + c_val
            s_new = w_new * e_before
            vol = abs(s_new - s_val)
            fee = c * vol
            c_post = e_before - s_new - fee
            if vol > 1e-15 and e_before > 0.0:
                step_turnover[exec_bar] = vol / e_before
                step_cost[exec_bar] = fee / e_before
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
                    step_turnover[exec_bar] = vol / e_open
                    step_cost[exec_bar] = fee / e_open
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
                    step_turnover[exec_bar] = vol / e_before
                    step_cost[exec_bar] = fee / e_before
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
                step_turnover[exec_bar] = vol / e_before
                step_cost[exec_bar] = fee / e_before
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
    total_ret = float(eq_act[-1] / eq_act[0] - 1.0)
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
        "risky_w": risky_w,
        "step_turnover": step_turnover,
        "step_cost": step_cost,
        "equity_end": float(eq_act[-1]),
        "total_return": total_ret,
        "cagr": float(cagr),
        "sharpe": sharpe,
        "max_dd": mdd,
        "calmar": calmar,
        "time_in_market": float(np.mean(risky_w[start_idx:])),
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


def _het_hyst_entries_and_states(
    sig: np.ndarray,
    start_v: int,
    d_vol: Optional[np.ndarray] = None,
    warm_in: float = 8.0,
    warm_out: float = 7.5,
    crowd_in: float = 9.0,
    crowd_out: float = 8.5,
    vol_hi: float = 7.0,
    vol_lo: float = 4.0,
) -> Tuple[List[str], List[int]]:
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
            if c < warm_out:
                hot_level = 0
            elif c < crowd_out:
                hot_level = 1
        elif hot_level == 1:
            if c >= crowd_in:
                hot_level = 2
            elif c < warm_out:
                hot_level = 0
        else:
            if c >= crowd_in:
                hot_level = 2
            elif c >= warm_in:
                hot_level = 1
        if not prev_hot and hot_level > 0:
            entries.append(i)
        if hot_level == 2:
            states[i] = "CROWDED"
        elif hot_level == 1:
            states[i] = "WARM"
        elif c >= 5.0:
            states[i] = "NEUTRAL"
        elif d_vol is not None and math.isfinite(float(d_vol[i])):
            vv = float(d_vol[i])
            if vv >= vol_hi:
                states[i] = "PULLBACK_HIGHVOL"
            elif vv <= vol_lo:
                states[i] = "COLD"
            else:
                states[i] = "LOW_MILD"
        else:
            states[i] = "LOW"
    return states, entries


def _het_enter_lamp_episode(
    pit5_data: Mapping[str, Mapping[str, Any]],
    y_ex: Mapping[str, np.ndarray],
    y_md: Mapping[str, np.ndarray],
    horizon: int,
    baseline_mdd_mean: float = 0.0,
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
    mdd_mean_cl = float(np.mean(cl_md)) if cl_md else None
    mdd_diff_cl = (mdd_mean_cl - baseline_mdd_mean) if mdd_mean_cl is not None else None
    if len(cl_md) >= 8:
        diff_arr = np.asarray(cl_md, dtype=float) - float(baseline_mdd_mean)
        if float(np.std(diff_arr, ddof=1)) <= 1e-15:
            mdd_p_val = 1.0 if abs(float(np.mean(diff_arr))) <= 1e-15 else 0.0
        else:
            mdd_p_val = float(ttest_1samp(diff_arr, 0.0).pvalue)
    else:
        mdd_p_val = None
    return {
        "n_raw": n_raw,
        "n_dedup": n_dedup,
        "n_clusters": len(clusters),
        "excess_mean_cluster": float(np.mean(cl_ex)) if cl_ex else None,
        "mdd_mean_cluster": mdd_mean_cl,
        "mdd_diff_mean_cluster": mdd_diff_cl,
        "mdd_p_val": mdd_p_val,
    }


def _het_composite_metrics(
    single_map: Mapping[str, dict],
    pcodes: Sequence[str],
    n_days: int,
    cash_rate: float,
) -> dict:
    starts = {c: int(single_map[c]["start_idx"]) for c in pcodes}
    comp_start = min(starts.values())
    n_sl = len(pcodes)
    ret_mat = np.full((n_sl, n_days), np.nan, dtype=float)
    rw_mat = np.full((n_sl, n_days), np.nan, dtype=float)
    tn_mat = np.full((n_sl, n_days), np.nan, dtype=float)
    cs_mat = np.full((n_sl, n_days), np.nan, dtype=float)
    for idx_c, c in enumerate(pcodes):
        st = starts[c]
        sm = single_map[c]
        if st + 1 < n_days:
            eq_c = sm["equity"]
            ret_mat[idx_c, st + 1 :] = eq_c[st + 1 :] / eq_c[st:-1] - 1.0
            rw_mat[idx_c, st + 1 :] = sm["risky_w"][st + 1 :]
            tn_mat[idx_c, st + 1 :] = sm["step_turnover"][st + 1 :]
            cs_mat[idx_c, st + 1 :] = sm["step_cost"][st + 1 :]

    init_rw = [float(single_map[c]["risky_w"][comp_start]) for c in pcodes if starts[c] == comp_start]
    rw0 = float(np.mean(init_rw)) if init_rw else 1.0
    sl = slice(comp_start + 1, n_days)
    r_mean = np.nanmean(ret_mat[:, sl], axis=0)
    comp_eq_tail = np.cumprod(1.0 + r_mean)
    eq_act = np.concatenate(([1.0], comp_eq_tail))
    comp_rw_act = np.concatenate(([rw0], np.nanmean(rw_mat[:, sl], axis=0)))
    comp_turn_tail = np.nanmean(tn_mat[:, sl], axis=0)
    comp_cost_tail = np.nanmean(cs_mat[:, sl], axis=0)

    n_steps = len(eq_act) - 1
    total_ret = float(eq_act[-1] / eq_act[0] - 1.0)
    cagr = (eq_act[-1] / eq_act[0]) ** (252.0 / float(n_steps)) - 1.0
    dr = eq_act[1:] / eq_act[:-1] - 1.0
    r_cash = (1.0 + cash_rate) ** (1.0 / 252.0) - 1.0
    ex = dr - r_cash
    ex_std = float(np.std(ex, ddof=1)) if len(ex) >= 2 else 0.0
    sharpe = float(np.mean(ex) / ex_std * math.sqrt(252.0)) if ex_std > 1e-12 else 0.0
    mdd = float(np.min(eq_act / np.maximum.accumulate(eq_act) - 1.0))
    calmar = float(cagr / abs(mdd)) if mdd < -1e-12 else 0.0
    return {
        "equity_end": float(eq_act[-1]),
        "total_return": total_ret,
        "cagr": float(cagr),
        "sharpe": sharpe,
        "max_dd": mdd,
        "calmar": calmar,
        "time_in_market": float(np.mean(comp_rw_act)),
        "annual_turnover": float(np.sum(comp_turn_tail) * (252.0 / float(n_steps))),
        "total_cost": float(np.sum(comp_cost_tail)),
        "n_trades": int(sum(int(single_map[c]["n_trades"]) for c in pcodes)),
    }


def _het_strategy_placebo(
    pit5_data: Mapping[str, Mapping[str, Any]],
    pit5_primary_m: Mapping[str, Mapping[str, float]],
    n_days: int,
    rules: Optional[Sequence[str]] = None,
) -> dict:
    pit5_codes = list(pit5_data.keys())
    valid_idxs = {c: np.flatnonzero(np.asarray(pit5_data[c]["valid"], dtype=bool)) for c in pit5_codes}
    n_min = min(len(v) for v in valid_idxs.values())
    g = 25

    rets = {c: np.array([np.nan if x is None else float(x) for x in pit5_data[c]["b_ret"]], dtype=float) for c in pit5_codes}
    ons = {c: np.array([np.nan if x is None else float(x) for x in pit5_data[c]["b_on"]], dtype=float) for c in pit5_codes}
    starts = {c: int(pit5_data[c]["first_i"]) for c in pit5_codes}
    state_arrs = {c: np.asarray(pit5_data[c]["states"], dtype=object) for c in pit5_codes}

    rules_test = list(rules) if rules is not None else [r for r in SINGLE_STRATEGIES if r != "BH"]
    bh_m = pit5_primary_m["BH"]
    obs_deltas = {
        r: {
            "delta_sharpe": float(pit5_primary_m[r]["sharpe"] - bh_m["sharpe"]),
            "delta_max_dd": float(pit5_primary_m[r]["max_dd"] - bh_m["max_dd"]),
            "delta_calmar": float(pit5_primary_m[r]["calmar"] - bh_m["calmar"]),
        }
        for r in rules_test
    }
    perm_deltas: Dict[str, Dict[str, List[float]]] = {
        r: {"sharpe": [], "max_dd": [], "calmar": []} for r in rules_test
    }

    k_cnt = 0
    if n_min - g >= g:
        for k in range(g, n_min - g + 1):
            shifted_sts: Dict[str, List[str]] = {}
            for c in pit5_codes:
                out = np.full(n_days, "", dtype=object)
                vi = valid_idxs[c]
                out[vi] = np.roll(state_arrs[c][vi], k)
                shifted_sts[c] = out.tolist()
            for r in rules_test:
                sleeves = {
                    c: _het_piecewise_single_strategy(rets[c], ons[c], shifted_sts[c], starts[c], r, "t1open", 10.0, 0.04)
                    for c in pit5_codes
                }
                mk = _het_composite_metrics(sleeves, pit5_codes, n_days, 0.04)
                perm_deltas[r]["sharpe"].append(float(mk["sharpe"] - bh_m["sharpe"]))
                perm_deltas[r]["max_dd"].append(float(mk["max_dd"] - bh_m["max_dd"]))
                perm_deltas[r]["calmar"].append(float(mk["calmar"] - bh_m["calmar"]))
        k_cnt = len(perm_deltas[rules_test[0]]["sharpe"]) if rules_test else 0

    # Synchronous common-window placebo over exact common valid intersection
    common_mask = np.logical_and.reduce([np.asarray(pit5_data[c]["valid"], dtype=bool) for c in pit5_codes])
    vi_common = np.flatnonzero(common_mask)
    n_common = int(len(vi_common))
    common_start = int(vi_common[0]) if n_common > 0 else 0
    obs_sync_deltas: Dict[str, dict] = {}
    perm_sync_deltas: Dict[str, Dict[str, List[float]]] = {
        r: {"sharpe": [], "max_dd": [], "calmar": []} for r in rules_test
    }
    ks_cnt = 0
    if n_common - g >= g and n_days - common_start >= 2:
        obs_sync_sts = {
            c: [pit5_data[c]["states"][idx] if common_mask[idx] else "" for idx in range(n_days)]
            for c in pit5_codes
        }
        bh_sync = _het_composite_metrics(
            {c: _het_piecewise_single_strategy(rets[c], ons[c], obs_sync_sts[c], common_start, "BH", "t1open", 10.0, 0.04) for c in pit5_codes},
            pit5_codes, n_days, 0.04,
        )
        for r in rules_test:
            obs_r_sync = _het_composite_metrics(
                {c: _het_piecewise_single_strategy(rets[c], ons[c], obs_sync_sts[c], common_start, r, "t1open", 10.0, 0.04) for c in pit5_codes},
                pit5_codes, n_days, 0.04,
            )
            obs_sync_deltas[r] = {
                "delta_sharpe_sync": float(obs_r_sync["sharpe"] - bh_sync["sharpe"]),
                "delta_max_dd_sync": float(obs_r_sync["max_dd"] - bh_sync["max_dd"]),
                "delta_calmar_sync": float(obs_r_sync["calmar"] - bh_sync["calmar"]),
            }

        for k in range(g, n_common - g + 1):
            sync_sts: Dict[str, List[str]] = {}
            for c in pit5_codes:
                shifted_arr = np.full(n_days, "", dtype=object)
                shifted_arr[vi_common] = np.roll(state_arrs[c][vi_common], k)
                sync_sts[c] = shifted_arr.tolist()
            for r in rules_test:
                ms = _het_composite_metrics(
                    {c: _het_piecewise_single_strategy(rets[c], ons[c], sync_sts[c], common_start, r, "t1open", 10.0, 0.04) for c in pit5_codes},
                    pit5_codes, n_days, 0.04,
                )
                perm_sync_deltas[r]["sharpe"].append(float(ms["sharpe"] - bh_sync["sharpe"]))
                perm_sync_deltas[r]["max_dd"].append(float(ms["max_dd"] - bh_sync["max_dd"]))
                perm_sync_deltas[r]["calmar"].append(float(ms["calmar"] - bh_sync["calmar"]))
        ks_cnt = len(perm_sync_deltas[rules_test[0]]["sharpe"]) if rules_test else 0

    out: Dict[str, dict] = {}
    for r in rules_test:
        row: dict = {
            **obs_deltas[r],
            "n_shifts": int(k_cnt),
            "common_start_idx": int(common_start),
        }
        if k_cnt == 0:
            row.update({"p_sharpe_hi": None, "p_mdd_hi": None, "p_calmar_hi": None})
        else:
            row.update({
                "p_sharpe_hi": float((1 + int(np.sum(np.asarray(perm_deltas[r]["sharpe"]) >= obs_deltas[r]["delta_sharpe"] - 1e-15))) / (1 + k_cnt)),
                "p_mdd_hi": float((1 + int(np.sum(np.asarray(perm_deltas[r]["max_dd"]) >= obs_deltas[r]["delta_max_dd"] - 1e-15))) / (1 + k_cnt)),
                "p_calmar_hi": float((1 + int(np.sum(np.asarray(perm_deltas[r]["calmar"]) >= obs_deltas[r]["delta_calmar"] - 1e-15))) / (1 + k_cnt)),
            })
        if ks_cnt == 0 or r not in obs_sync_deltas:
            row.update({
                "delta_sharpe_sync": None,
                "delta_max_dd_sync": None,
                "delta_calmar_sync": None,
                "n_shifts_sync": 0,
                "p_sharpe_hi_sync": None,
                "p_mdd_hi_sync": None,
                "p_calmar_hi_sync": None,
            })
        else:
            ds_obs = obs_sync_deltas[r]
            row.update({
                **ds_obs,
                "n_shifts_sync": int(ks_cnt),
                "p_sharpe_hi_sync": float((1 + int(np.sum(np.asarray(perm_sync_deltas[r]["sharpe"]) >= ds_obs["delta_sharpe_sync"] - 1e-15))) / (1 + ks_cnt)),
                "p_mdd_hi_sync": float((1 + int(np.sum(np.asarray(perm_sync_deltas[r]["max_dd"]) >= ds_obs["delta_max_dd_sync"] - 1e-15))) / (1 + ks_cnt)),
                "p_calmar_hi_sync": float((1 + int(np.sum(np.asarray(perm_sync_deltas[r]["calmar"]) >= ds_obs["delta_calmar_sync"] - 1e-15))) / (1 + ks_cnt)),
            })
        out[r] = row
    return out


def _het_cross_rotation(
    baskets_data: Mapping[str, Mapping[str, Any]],
    pcodes: Sequence[str],
    n_days: int,
    top_k: int,
    entry: str,
    cash_rate_annual: float,
    cost_bps: float = 10.0,
    rebalance_freq: int = 21,
) -> Dict[str, dict]:
    codes = sorted(pcodes)
    n_assets = len(codes)
    pos = {c: idx for idx, c in enumerate(codes)}
    ret_mat = np.vstack([np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_ret"]], dtype=float) for c in codes])
    on_mat = np.vstack([np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_on"]], dtype=float) for c in codes])
    val_mat = np.vstack([np.asarray(baskets_data[c]["valid"], dtype=bool) for c in codes])
    nav_mat = np.vstack([np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_nav"]], dtype=float) for c in codes])
    crowd_mat = np.vstack([np.array([np.nan if x is None else float(x) for x in baskets_data[c]["crowd"]], dtype=float) for c in codes])

    xs_start = int(np.flatnonzero(np.sum(val_mat, axis=0) >= min(3, n_assets))[0])
    c_fee = cost_bps * 1e-4
    r_cash = (1.0 + cash_rate_annual) ** (1.0 / 252.0) - 1.0

    out: Dict[str, dict] = {}
    for rule in XS_STRATEGIES:
        targets: List[Optional[np.ndarray]] = [None] * n_days
        n_rebal = 0
        for t in range(xs_start, n_days - 1):
            if (t - xs_start) % rebalance_freq != 0:
                continue
            vcodes = [c for c in codes if val_mat[pos[c], t]]
            wv = np.zeros(n_assets, dtype=float)
            if rule == "XS_EW":
                if vcodes:
                    wt = 1.0 / float(len(vcodes))
                    for c in vcodes:
                        wv[pos[c]] = wt
            elif rule in {"XS_MOM", "XS_MOM_NOLAMP"}:
                sc: List[Tuple[float, str]] = []
                for c in vcodes:
                    p = pos[c]
                    if rule == "XS_MOM_NOLAMP" and baskets_data[c]["states"][t] in {"WARM", "CROWDED"}:
                        continue
                    if t >= 126 and nav_mat[p, t - 126] > 0.0 and nav_mat[p, t] > 0.0:
                        mv = float(nav_mat[p, t] / nav_mat[p, t - 126] - 1.0)
                        if math.isfinite(mv):
                            sc.append((mv, c))
                sc.sort(key=lambda item: (-item[0], item[1]))
                wt = 1.0 / float(top_k) if top_k > 0 else 0.0
                for _, c in sc[:top_k]:
                    wv[pos[c]] = wt
            else:
                sc_c = [(float(crowd_mat[pos[c], t]), c) for c in vcodes if math.isfinite(float(crowd_mat[pos[c], t]))]
                sc_c.sort(key=lambda item: (item[0], item[1]))
                wt = 1.0 / float(top_k) if top_k > 0 else 0.0
                for _, c in sc_c[:top_k]:
                    wv[pos[c]] = wt
            targets[t] = wv
            n_rebal += 1

        s_vec = np.zeros(n_assets, dtype=float)
        c_val = 1.0
        eq = np.full(n_days, np.nan, dtype=float)
        rw = np.full(n_days, np.nan, dtype=float)
        eq[xs_start] = 1.0
        rw[xs_start] = 0.0
        tot_turn = 0.0
        tot_cost = 0.0
        n_tr = 0
        pend_w: Optional[np.ndarray] = None

        def _do_trade(s_cur: np.ndarray, c_cur: float, w_req: np.ndarray) -> Tuple[np.ndarray, float]:
            nonlocal tot_turn, tot_cost, n_tr
            eb = float(np.sum(s_cur)) + c_cur
            sn = w_req * eb
            vol = float(np.sum(np.abs(sn - s_cur)))
            fee = c_fee * vol
            cn = eb - float(np.sum(sn)) - fee
            if vol > 1e-15 and eb > 0.0:
                tot_turn += vol / eb
                tot_cost += fee / eb
                n_tr += 1
            return sn, cn

        for t in range(xs_start, n_days - 1):
            i = t + 1
            if targets[t] is not None:
                pend_w = targets[t]
            raw_ok = np.isfinite(ret_mat[:, i])
            r_i = np.where(raw_ok, ret_mat[:, i], 0.0)
            if pend_w is not None:
                inv = (np.abs(s_vec) > 1e-15) | (np.abs(pend_w) > 1e-15)
                if entry == "tclose":
                    raw_ok_t = np.ones(n_assets, dtype=bool) if t == 0 else np.isfinite(ret_mat[:, t])
                    if np.all(raw_ok_t | (~inv)):
                        s_vec, c_val = _do_trade(s_vec, c_val, pend_w)
                        pend_w = None
                    s_vec = s_vec * (1.0 + r_i)
                    c_val = c_val * (1.0 + r_cash)
                elif entry == "t1open":
                    on_ok = all(math.isfinite(float(on_mat[k, i])) and float(on_mat[k, i]) > -0.99 for k in np.flatnonzero(inv))
                    if on_ok:
                        ov = np.where(inv, on_mat[:, i], 0.0)
                        s_op = s_vec * (1.0 + ov)
                        s_p, c_p = _do_trade(s_op, c_val, pend_w)
                        pend_w = None
                        s_vec = s_p * (1.0 + np.where(inv, (1.0 + r_i) / (1.0 + ov) - 1.0, 0.0))
                        c_val = c_p * (1.0 + r_cash)
                    else:
                        s_vec = s_vec * (1.0 + r_i)
                        c_val = c_val * (1.0 + r_cash)
                        if np.all(raw_ok | (~inv)):
                            s_vec, c_val = _do_trade(s_vec, c_val, pend_w)
                            pend_w = None
                else:
                    s_vec = s_vec * (1.0 + r_i)
                    c_val = c_val * (1.0 + r_cash)
                    if np.all(raw_ok | (~inv)):
                        s_vec, c_val = _do_trade(s_vec, c_val, pend_w)
                        pend_w = None
            else:
                s_vec = s_vec * (1.0 + r_i)
                c_val = c_val * (1.0 + r_cash)
            eq_i = float(np.sum(s_vec)) + c_val
            eq[i] = eq_i
            rw[i] = float(np.sum(s_vec)) / eq_i if eq_i > 0.0 else 0.0

        ea = eq[xs_start:]
        ns = len(ea) - 1
        tret = float(ea[-1] / ea[0] - 1.0)
        cg = (ea[-1] / ea[0]) ** (252.0 / float(ns)) - 1.0
        dr = ea[1:] / ea[:-1] - 1.0
        ex = dr - r_cash
        exs = float(np.std(ex, ddof=1)) if len(ex) >= 2 else 0.0
        sh = float(np.mean(ex) / exs * math.sqrt(252.0)) if exs > 1e-12 else 0.0
        md = float(np.min(ea / np.maximum.accumulate(ea) - 1.0))
        ca = float(cg / abs(md)) if md < -1e-12 else 0.0
        out[rule] = {
            "n_rebalances": n_rebal,
            "equity_end": float(ea[-1]),
            "metrics": {
                "total_return": tret,
                "cagr": float(cg),
                "sharpe": sh,
                "max_dd": md,
                "calmar": ca,
                "time_in_market": float(np.mean(rw[xs_start:])),
                "annual_turnover": float(tot_turn * (252.0 / float(ns))),
                "total_cost": float(tot_cost),
                "n_trades": n_tr,
            },
        }
    return out


def _het_spearman_safe(x: np.ndarray, y: np.ndarray) -> Optional[float]:
    m = np.isfinite(x) & np.isfinite(y)
    if int(np.sum(m)) < 3:
        return None
    xv, yv = x[m], y[m]
    if float(np.std(xv)) <= 1e-12 or float(np.std(yv)) <= 1e-12:
        return 0.0
    v = float(spearmanr(xv, yv).statistic)
    return v if math.isfinite(v) else None


def _het_judge_c(item: Mapping[str, Any], exp_dir: str) -> str:
    b_v = item.get("beta")
    pbh_v = item.get("p_bh")
    ppl_v = item.get("p_placebo_2s")
    clo = item.get("ci90_lo")
    chi = item.get("ci90_hi")
    dneg = item.get("delta_neg")
    nc = int(item.get("n_comp", 0))
    ns = int(item.get("n_same_sign", 0))
    if b_v is None or pbh_v is None:
        return "证据不足"
    if (
        ppl_v is not None
        and pbh_v < 0.10
        and ppl_v < 0.10
        and ((b_v < 0.0) if exp_dir == "neg" else (abs(b_v) > 1e-15))
        and nc >= 3
        and ns >= math.ceil(0.8 * nc)
    ):
        return "支持"
    if (
        (clo is not None and chi is not None and dneg is not None and clo >= -dneg and chi <= dneg)
        or (exp_dir == "neg" and b_v > 0.0 and pbh_v < 0.10)
    ):
        return "反驳"
    return "证据不足"


def _het_roles_from_inputs(
    v_map: Mapping[str, str],
    bh_m: Mapping[str, float],
    ex_m: Mapping[str, float],
    hf_m: Mapping[str, float],
    p_sh_ex: Optional[float],
    p_md_hf: Optional[float],
) -> Dict[str, dict]:
    return {
        "thermometer": {
            "verdict": (
                "支持" if (v_map["C3"] == "支持" or v_map["C4"] == "支持")
                else ("反驳" if (v_map["C3"] == "反驳" and v_map["C4"] == "反驳") else "证据不足")
            )
        },
        "low_split": {
            "verdict": (
                "支持" if any(v_map[f"C{k}"] == "支持" for k in range(5, 9))
                else ("反驳" if all(v_map[f"C{k}"] == "反驳" for k in range(5, 9)) else "证据不足")
            )
        },
        "hard_timing": {
            "verdict": (
                "支持" if (ex_m["sharpe"] > bh_m["sharpe"] and ex_m["max_dd"] > bh_m["max_dd"] and p_sh_ex is not None and p_sh_ex < 0.10)
                else ("反驳" if (ex_m["cagr"] < bh_m["cagr"] - 0.02 and ex_m["sharpe"] <= bh_m["sharpe"]) else "证据不足")
            )
        },
        "partial_harvest": {
            "verdict": (
                "支持" if (hf_m["max_dd"] > bh_m["max_dd"] and p_md_hf is not None and p_md_hf < 0.10 and hf_m["calmar"] > bh_m["calmar"])
                else ("反驳" if (hf_m["calmar"] < bh_m["calmar"] and hf_m["max_dd"] <= bh_m["max_dd"]) else "证据不足")
            )
        },
    }


def _het_compute_ablation(
    pit5_data: Mapping[str, Mapping[str, Any]],
    fwd_ex: Mapping[int, Mapping[str, np.ndarray]],
    fwd_md: Mapping[int, Mapping[str, np.ndarray]],
    n_days: int,
) -> Dict[str, dict]:
    ab_variants = ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL")
    pit5_codes = list(pit5_data.keys())
    het_ab_scores = {c: _het_ablation_scores(pit5_data[c]) for c in pit5_codes}
    common_masks: Dict[str, np.ndarray] = {}
    common_starts: Dict[str, int] = {}
    for c in pit5_codes:
        mask = np.ones(n_days, dtype=bool)
        for v in ab_variants:
            mask &= np.isfinite(het_ab_scores[c][v])
        common_masks[c] = mask
        common_starts[c] = int(np.flatnonzero(mask)[0]) if np.any(mask) else n_days

    out: Dict[str, dict] = {}
    for var in ab_variants:
        sp_l: Dict[str, List[float]] = {"x20": [], "x60": [], "mdd20": [], "mdd60": []}
        ann_cross: List[float] = []
        tot_ent = 0
        ep_durs: List[int] = []
        b5_d = b5_e = b20_d = b20_e = 0
        ex_sl: Dict[str, dict] = {}
        hf_sl: Dict[str, dict] = {}
        for c in pit5_codes:
            bd = pit5_data[c]
            cm = common_masks[c]
            sig = np.where(cm, het_ab_scores[c][var], np.nan)
            sv = common_starts[c]
            v_idx = np.flatnonzero(cm)
            d_vol = np.array([np.nan if x is None else float(x) for x in bd["d_vol"]], dtype=float)
            sts, ent = _het_hyst_entries_and_states(sig, sv, d_vol=d_vol)
            tot_ent += len(ent)

            for k_sp, y_a in (("x20", fwd_ex[20][c]), ("x60", fwd_ex[60][c]), ("mdd20", fwd_md[20][c]), ("mdd60", fwd_md[60][c])):
                spv = _het_spearman_safe(sig, y_a)
                if spv is not None:
                    sp_l[k_sp].append(spv)

            nc8 = 0
            pge8 = False
            for idx_i in v_idx:
                g8 = float(sig[idx_i]) >= 8.0
                if g8 and not pge8:
                    nc8 += 1
                pge8 = g8
            ann_cross.append(float(nc8 * 252.0 / len(v_idx)) if len(v_idx) else 0.0)

            cur_d = 0
            for idx_i in range(sv, n_days):
                st_i = sts[idx_i]
                if not st_i:
                    continue
                if st_i in {"WARM", "CROWDED"}:
                    cur_d += 1
                elif cur_d > 0:
                    ep_durs.append(cur_d)
                    cur_d = 0
            if cur_d > 0:
                ep_durs.append(cur_d)

            dd60 = np.array([np.nan if x is None else float(x) for x in bd["dd60"]], dtype=float)
            ent_set = set(ent)
            for idx_i in v_idx:
                dv = float(dd60[idx_i]) if math.isfinite(float(dd60[idx_i])) else 0.0
                g8 = float(sig[idx_i]) >= 8.0
                if dv > 0.05:
                    if g8:
                        b5_d += 1
                    if idx_i in ent_set:
                        b5_e += 1
                if dv >= 0.20:
                    if g8:
                        b20_d += 1
                    if idx_i in ent_set:
                        b20_e += 1

            br = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
            bo = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
            ex_sl[c] = _het_piecewise_single_strategy(br, bo, sts, sv, "EXIT_LAMP", "t1open", 10.0, 0.04)
            hf_sl[c] = _het_piecewise_single_strategy(br, bo, sts, sv, "HALF_LAMP", "t1open", 10.0, 0.04)

        out[var] = {
            "mean_spearman": {k: float(np.mean(v)) if v else None for k, v in sp_l.items()},
            "ann_cross_ge8": float(np.mean(ann_cross)) if ann_cross else 0.0,
            "n_hyst_entries": int(tot_ent),
            "mean_episode_days": float(np.mean(ep_durs)) if ep_durs else 0.0,
            "bear_dd_gt5_days_ge8": int(b5_d),
            "bear_dd_gt5_new_lamps": int(b5_e),
            "bear_dd_ge20_days_ge8": int(b20_d),
            "bear_dd_ge20_new_lamps": int(b20_e),
            "exit_lamp": _het_composite_metrics(ex_sl, pit5_codes, n_days, 0.04),
            "half_lamp": _het_composite_metrics(hf_sl, pit5_codes, n_days, 0.04),
        }
    return out


def _het_run_c_battery(
    pit5_data: Mapping[str, Mapping[str, Any]],
    fwd_ex: Mapping[int, Mapping[str, np.ndarray]],
    fwd_md: Mapping[int, Mapping[str, np.ndarray]],
    n_days: int,
) -> Tuple[List[dict], Dict[str, str]]:
    pit5_codes = list(pit5_data.keys())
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
    c_list: List[dict] = []
    for tid, gk, h, exp_dir, ym in c_specs:
        d_map: Dict[str, np.ndarray] = {}
        for c in pit5_codes:
            sts = pit5_data[c]["states"]
            arr = np.full(n_days, np.nan, dtype=float)
            for i, s in enumerate(sts):
                if gk == "hot_vs_rest":
                    if s:
                        arr[i] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
                else:
                    if s == "PULLBACK_HIGHVOL":
                        arr[i] = 1.0
                    elif s == "COLD":
                        arr[i] = 0.0
            d_map[c] = arr
        est = _het_panel_lstsq_bartlett(d_map, {c: ym[c] for c in pit5_codes}, horizon=h)
        p_pl = _het_placebo_2s(est["beta"], pit5_data, gk, {c: ym[c] for c in pit5_codes}, horizon=h)
        sync = _het_placebo_sync(pit5_data, gk, {c: ym[c] for c in pit5_codes}, horizon=h)
        c_list.append({
            "id": tid, "exp_dir": exp_dir, **est,
            "p_placebo_2s": p_pl,
            "beta_common": sync["beta_common"],
            "p_placebo_sync_2s": sync["p_placebo_sync_2s"],
            "k_placebo_sync": sync["k_placebo_sync"],
            "n_common_days": sync["n_common_days"],
        })
    pbhs = _het_bh_adjust([x["p_val"] for x in c_list])
    v_map: Dict[str, str] = {}
    for item, p_bh in zip(c_list, pbhs):
        item["p_bh"] = p_bh
        v = _het_judge_c(item, item["exp_dir"])
        item["verdict"] = v
        v_map[item["id"]] = v
    return c_list, v_map


def _het_compute_perturbations(
    pit5_data: Mapping[str, Mapping[str, Any]],
    base_c_list: Sequence[dict],
    base_comp_prim: Mapping[str, dict],
    base_pl: Mapping[str, dict],
    base_roles: Mapping[str, dict],
    fwd_ex: Mapping[int, Mapping[str, np.ndarray]],
    fwd_md: Mapping[int, Mapping[str, np.ndarray]],
    n_days: int,
) -> dict:
    pit5_codes = list(pit5_data.keys())
    hot_out: Dict[str, dict] = {}
    for key, wi, wo, ci, co in (
        ("minus_05", 7.5, 7.0, 8.5, 8.0),
        ("baseline", 8.0, 7.5, 9.0, 8.5),
        ("plus_05", 8.5, 8.0, 9.5, 9.0),
    ):
        if key == "baseline":
            hot_out[key] = {
                "c_tests": {x["id"]: x for x in base_c_list if x["id"] in {"C1", "C2", "C3", "C4"}},
                "exit_lamp": base_comp_prim["EXIT_LAMP"],
                "half_lamp": base_comp_prim["HALF_LAMP"],
                "bh": base_comp_prim["BH"],
                "placebo": base_pl,
                "roles": {k: base_roles[k]["verdict"] for k in ("thermometer", "hard_timing", "partial_harvest")},
            }
            continue
        mod_b: Dict[str, dict] = {}
        sl_by_r: Dict[str, Dict[str, dict]] = {"BH": {}, "EXIT_LAMP": {}, "HALF_LAMP": {}}
        for c in pit5_codes:
            bd = pit5_data[c]
            crowd = np.array([np.nan if x is None else float(x) for x in bd["crowd"]], dtype=float)
            d_vol = np.array([np.nan if x is None else float(x) for x in bd["d_vol"]], dtype=float)
            st, _ = _het_hyst_entries_and_states(crowd, int(bd["first_i"]), d_vol=d_vol, warm_in=wi, warm_out=wo, crowd_in=ci, crowd_out=co)
            mod_b[c] = {**bd, "states": st}
            br = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
            bo = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
            for r in ("BH", "EXIT_LAMP", "HALF_LAMP"):
                sl_by_r[r][c] = _het_piecewise_single_strategy(br, bo, st, int(bd["first_i"]), r, "t1open", 10.0, 0.04)
        all_8, vm = _het_run_c_battery(mod_b, fwd_ex, fwd_md, n_days)
        comp_m = {r: _het_composite_metrics(sl_by_r[r], pit5_codes, n_days, 0.04) for r in ("BH", "EXIT_LAMP", "HALF_LAMP")}
        pl_m = _het_strategy_placebo(mod_b, comp_m, n_days, rules=("EXIT_LAMP", "HALF_LAMP"))
        rl_m = _het_roles_from_inputs(vm, comp_m["BH"], comp_m["EXIT_LAMP"], comp_m["HALF_LAMP"], pl_m["EXIT_LAMP"]["p_sharpe_hi"], pl_m["HALF_LAMP"]["p_mdd_hi"])
        hot_out[key] = {
            "c_tests": {x["id"]: x for x in all_8 if x["id"] in {"C1", "C2", "C3", "C4"}},
            "exit_lamp": comp_m["EXIT_LAMP"],
            "half_lamp": comp_m["HALF_LAMP"],
            "bh": comp_m["BH"],
            "placebo": pl_m,
            "roles": {k: rl_m[k]["verdict"] for k in ("thermometer", "hard_timing", "partial_harvest")},
        }

    low_out: Dict[str, dict] = {}
    for key, vhi, vlo in (("tight_05", 6.5, 4.5), ("baseline", 7.0, 4.0), ("wide_05", 7.5, 3.5)):
        if key == "baseline":
            low_out[key] = {
                "c_tests": {x["id"]: x for x in base_c_list if x["id"] in {"C5", "C6", "C7", "C8"}},
                "low_split": base_roles["low_split"]["verdict"],
            }
            continue
        mod_b = {}
        for c in pit5_codes:
            bd = pit5_data[c]
            crowd = np.array([np.nan if x is None else float(x) for x in bd["crowd"]], dtype=float)
            d_vol = np.array([np.nan if x is None else float(x) for x in bd["d_vol"]], dtype=float)
            st, _ = _het_hyst_entries_and_states(crowd, int(bd["first_i"]), d_vol=d_vol, vol_hi=vhi, vol_lo=vlo)
            mod_b[c] = {**bd, "states": st}
        all_8_l, vm_l = _het_run_c_battery(mod_b, fwd_ex, fwd_md, n_days)
        low_out[key] = {
            "c_tests": {x["id"]: x for x in all_8_l if x["id"] in {"C5", "C6", "C7", "C8"}},
            "low_split": "支持" if any(vm_l[f"C{k}"] == "支持" for k in range(5, 9)) else ("反驳" if all(vm_l[f"C{k}"] == "反驳" for k in range(5, 9)) else "证据不足"),
        }
    return {"hot_thresholds": hot_out, "low_vol_split": low_out}


def verify_payloads(
    result_bytes: bytes,
    data_bytes: bytes,
    html_text: str,
    market_db: Optional[Path] = None,
    expected_code_version: Optional[str] = None,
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

    for label_scan, obj_scan in (("result", res), ("data", data)):
        scan_err = _scan_non_finite(obj_scan, label_scan)
        if scan_err is not None:
            _fail("json_non_finite_or_syntax", scan_err)
            return {"passed": False, "status": "FAIL", "failures": failures, "db_anchor": {"status": "SKIPPED"}}

    schema_fails = _check_required_schema(res, data)
    failures.extend(schema_fails)
    if schema_fails:
        return {"passed": False, "status": "FAIL", "failures": failures, "db_anchor": {"status": "SKIPPED"}}

    cv = res["meta"].get("code_version")
    cv_hex = cv.split("-", 1)[0] if isinstance(cv, str) else ""
    if (
        not isinstance(cv, str)
        or not re.fullmatch(r"[0-9a-f]{7,40}(-dirty)?", cv)
        or set(cv_hex) == {"0"}
    ):
        _fail("code_version", f"Invalid meta.code_version: {cv!r}")
    elif expected_code_version is not None and cv != expected_code_version:
        _fail("code_version", f"meta.code_version {cv!r} != expected {expected_code_version!r}")

    actual_sha = hashlib.sha256(data_bytes).hexdigest()
    if actual_sha != res["meta"]["data_sha256"]:
        _fail("data_sha256", f"sha256 mismatch: expected {res['meta']['data_sha256']}, got {actual_sha}")

    if market_db is not None:
        if not market_db.is_file():
            _fail("db_missing", f"DB not found: {market_db}")
        else:
            st_db = market_db.resolve().stat()
            exp_fp = {"size_bytes": int(st_db.st_size), "mtime_ns": int(st_db.st_mtime_ns)}
            if res["meta"].get("db_fingerprint") != exp_fp:
                _fail("db_fingerprint", f"db_fingerprint mismatch: {res['meta'].get('db_fingerprint')} != {exp_fp}")
            for base in (market_db.parent.resolve() / market_db.name, market_db.resolve()):
                wal_p = base.with_name(base.name + "-wal")
                if wal_p.exists() and wal_p.stat().st_size > 0:
                    _fail("db_wal_nonzero", f"Non-zero -wal sidecar present: {wal_p}")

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
    cal = data["calendar"]
    n_days = int(data["n_days"])

    # Verify strict disclosure timing on PIT_CORE_5
    for code in pit5_codes:
        bd = baskets_data[code]
        if bd.get("has_pre2026_pit_holdings") is not True:
            _fail("strict_pit_eligibility", f"{code}.has_pre2026_pit_holdings is not True")
        fdd = bd.get("first_disclosure_date")
        fi = int(bd["first_i"])
        if not isinstance(fdd, str) or fdd > cal[fi]:
            _fail("strict_pit_eligibility", f"{code} first_disclosure_date={fdd} > valid_start={cal[fi]}")

    # Pillar 2: Forward log1p & peak-loop MDD verification across ALL 192 rows (4 pools x 4 horizons x 12 groups)
    fwd_ex: Dict[int, Dict[str, np.ndarray]] = {}
    fwd_md: Dict[int, Dict[str, np.ndarray]] = {}
    for h in HORIZONS_STATE:
        fwd_ex[h] = {}
        fwd_md[h] = {}
        spy_rh, _ = _het_forward(spy_ret, spy_on, horizon=h, entry="t1open")
        for code in POOLS["ALL_7"]:
            bd = baskets_data[code]
            b_ret = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
            b_on = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
            fr, fm = _het_forward(b_ret, b_on, horizon=h, entry="t1open")
            fwd_ex[h][code] = fr - spy_rh
            fwd_md[h][code] = fm

    state_group_defs = (
        ("ALL_VALID", lambda s, cv: s != ""),
        ("HOT_LAMP", lambda s, cv: s in {"WARM", "CROWDED"}),
        ("CROWDED", lambda s, cv: s == "CROWDED"),
        ("WARM", lambda s, cv: s == "WARM"),
        ("NEUTRAL", lambda s, cv: s == "NEUTRAL"),
        ("LOW_MILD", lambda s, cv: s == "LOW_MILD"),
        ("COLD", lambda s, cv: s == "COLD"),
        ("PULLBACK_HIGHVOL", lambda s, cv: s == "PULLBACK_HIGHVOL"),
        ("SCORE_GE9", lambda s, cv: s != "" and cv >= 9.0),
        ("SCORE_8_9", lambda s, cv: s != "" and 8.0 <= cv < 9.0),
        ("SCORE_5_8", lambda s, cv: s != "" and 5.0 <= cv < 8.0),
        ("SCORE_LT5", lambda s, cv: s != "" and cv < 5.0),
    )

    rep_st_tables = res["track1"]["state_tables"]
    if set(rep_st_tables.keys()) != set(POOLS.keys()):
        _fail("state_table_completeness", f"Pool keys mismatch: {sorted(rep_st_tables.keys())}")
    else:
        for pname, pcodes in POOLS.items():
            if set(rep_st_tables[pname].keys()) != {str(h) for h in HORIZONS_STATE}:
                _fail("state_table_completeness", f"{pname} horizon keys mismatch")
                continue
            for h in HORIZONS_STATE:
                rows_list = rep_st_tables[pname][str(h)]
                if not isinstance(rows_list, list) or len(rows_list) != 12 or not all(isinstance(r, dict) for r in rows_list):
                    _fail("state_table_completeness", f"{pname} H={h} must be list of 12 dicts")
                    continue
                row_keys = [r.get("group_key") for r in rows_list]
                if len(set(row_keys)) != 12 or set(row_keys) != {g[0] for g in state_group_defs}:
                    _fail("state_table_completeness", f"{pname} H={h} group keys mismatch: {row_keys}")
                    continue
                rep_rows = {r["group_key"]: r for r in rows_list}
                for g_key, pred in state_group_defs:
                    ex_vals: List[float] = []
                    md_vals: List[float] = []
                    for code in pcodes:
                        sts = baskets_data[code]["states"]
                        crw = baskets_data[code]["crowd"]
                        val_m = baskets_data[code]["valid"]
                        for i, (st, c_v, v_flag) in enumerate(zip(sts, crw, val_m)):
                            if not v_flag or c_v is None or not pred(st, float(c_v)):
                                continue
                            ev = float(fwd_ex[h][code][i])
                            mv = float(fwd_md[h][code][i])
                            if math.isfinite(ev) and math.isfinite(mv):
                                ex_vals.append(ev)
                                md_vals.append(mv)
                    row = rep_rows[g_key]
                    if not _is_strict_int(row.get("n_obs")) or row["n_obs"] != len(ex_vals):
                        _fail("state_table_n_obs", f"{pname} H={h} {g_key}: n_obs {row.get('n_obs')} != {len(ex_vals)}")
                    elif ex_vals:
                        exp_vals = {
                            "mean_excess": float(np.mean(ex_vals)),
                            "median_excess": float(np.median(ex_vals)),
                            "mean_mdd": float(np.mean(md_vals)),
                            "p_dd15": float(np.mean(np.asarray(md_vals) <= -0.15)),
                            "p_dd20": float(np.mean(np.asarray(md_vals) <= -0.20)),
                        }
                        for fk, hv in exp_vals.items():
                            if not _num_close(row.get(fk), hv, 1e-9):
                                _fail(f"state_table_{fk}", f"{pname} H={h} {g_key} {fk}: {row.get(fk)} != {hv}")
                    else:
                        for fk in ("mean_excess", "median_excess", "mean_mdd", "p_dd15", "p_dd20"):
                            if row.get(fk) is not None:
                                _fail(f"state_table_{fk}", f"{pname} H={h} {g_key} {fk} expected None when n_obs=0")

    # Pillar 3: Heterogeneous lstsq FE + T x T Bartlett matrix + BH-FDR + both placebos
    pit5_data = {c: baskets_data[c] for c in pit5_codes}
    het_c_list, het_verdicts = _het_run_c_battery(pit5_data, fwd_ex, fwd_md, n_days)
    rep_c_map = {x["id"]: x for x in res["track1"]["confirmatory_tests"]}
    for hc in het_c_list:
        tid = hc["id"]
        rc = rep_c_map[tid]
        for fk in ("beta", "se", "ci90_lo", "ci90_hi", "mde80", "delta_neg", "beta_common"):
            if not _opt_num_close(rc.get(fk), hc.get(fk), 1e-9):
                _fail("panel_lstsq_hac", f"{tid}.{fk}: result={rc.get(fk)} != het={hc.get(fk)}")
        for ik in ("df", "n_comp", "n_same_sign", "k_placebo_sync", "n_common_days"):
            if not _is_strict_int(rc.get(ik)) or rc.get(ik) != hc.get(ik):
                _fail("panel_lstsq_hac", f"{tid}.{ik}: result={rc.get(ik)} != het={hc.get(ik)}")
        for pk, tol in (("t_stat", 1e-7), ("p_val", 1e-7), ("p_bh", 1e-7), ("p_placebo_2s", 1e-7), ("p_placebo_sync_2s", 1e-7)):
            if not _opt_num_close(rc.get(pk), hc.get(pk), tol):
                _fail("panel_p_val", f"{tid}.{pk}: result={rc.get(pk)} != het={hc.get(pk)}")
        if rc.get("verdict") != het_verdicts[tid]:
            _fail("confirmatory_verdict", f"{tid}.verdict: result={rc.get('verdict')} != het={het_verdicts[tid]}")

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
            if not _opt_num_close(rep_lt.get(fk), hv, 1e-9):
                _fail("left_tail_test", f"mdd15_{h}.{fk}: result={rep_lt.get(fk)} != het={hv}")
        if not _opt_num_close(rep_lt.get("p_val"), lt_est["p_val"], 1e-7):
            _fail("left_tail_test", f"mdd15_{h}.p_val: result={rep_lt.get('p_val')} != het={lt_est['p_val']}")

    # Independent check (2): track1.episodes["enter_lamp"] (H=20, H=60) with baseline MDD relative test
    for h in (20, 60):
        base_mdd_vals = [
            float(fwd_md[h][c][i])
            for c in pit5_codes
            for i in range(n_days)
            if pit5_data[c]["valid"][i] and math.isfinite(float(fwd_md[h][c][i]))
        ]
        base_mdd_mean = float(np.mean(base_mdd_vals)) if base_mdd_vals else 0.0
        ep_het = _het_enter_lamp_episode(pit5_data, fwd_ex[h], fwd_md[h], horizon=h, baseline_mdd_mean=base_mdd_mean)
        rep_ep = res["track1"]["episodes"]["enter_lamp"][str(h)]
        for ik in ("n_raw", "n_dedup", "n_clusters"):
            if not _is_strict_int(rep_ep.get(ik)) or rep_ep.get(ik) != ep_het[ik]:
                _fail("episode_enter_lamp", f"H={h}.{ik}: result={rep_ep.get(ik)} != het={ep_het[ik]}")
        for fk in ("excess_mean_cluster", "mdd_mean_cluster", "mdd_diff_mean_cluster"):
            if not _opt_num_close(rep_ep.get(fk), ep_het[fk], 1e-9):
                _fail("episode_enter_lamp", f"H={h}.{fk}: result={rep_ep.get(fk)} != het={ep_het[fk]}")
        if not _opt_num_close(rep_ep.get("mdd_p_val"), ep_het["mdd_p_val"], 1e-7):
            _fail("episode_enter_lamp", f"H={h}.mdd_p_val: result={rep_ep.get('mdd_p_val')} != het={ep_het['mdd_p_val']}")

    # Pillar 4: Closed-form piecewise-segmented strategy & equal-sleeve verification (ALL 9 metrics + equity_end)
    pit5_primary_het_m: Dict[str, dict] = {}
    float_metric_keys = ("total_return", "cagr", "sharpe", "max_dd", "calmar", "time_in_market", "annual_turnover", "total_cost")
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
                        for mk in float_metric_keys:
                            if not _num_close(rep_s["metrics"].get(mk), hs[mk], 1e-9):
                                _fail("strategy_single_piecewise", f"{code} {entry}/{c_key}/{cash_lbl}/{rule}.{mk}: {rep_s['metrics'].get(mk)} != {hs[mk]}")
                        if not _is_strict_int(rep_s["metrics"].get("n_trades")) or rep_s["metrics"]["n_trades"] != hs["n_trades"]:
                            _fail("strategy_single_piecewise", f"{code} {entry}/{c_key}/{cash_lbl}/{rule}.n_trades mismatch")
                        if not _num_close(rep_s.get("equity_end"), hs["equity_end"], 1e-9):
                            _fail("strategy_single_piecewise", f"{code} {rule} equity_end mismatch")

                    for pname, pcodes in POOLS.items():
                        comp_m = _het_composite_metrics(single_het, pcodes, n_days, cash_rate)
                        if pname == "PIT_CORE_5" and entry == "t1open" and c_key == "10" and cash_lbl == "4.0%":
                            pit5_primary_het_m[rule] = comp_m
                        rep_c = res["track2"]["composites"][pname][entry][c_key][cash_lbl][rule]
                        for mk in float_metric_keys:
                            if not _num_close(rep_c["metrics"].get(mk), comp_m[mk], 1e-9):
                                _fail("strategy_composite", f"{pname} {entry}/{c_key}/{cash_lbl}/{rule}.{mk}: {rep_c['metrics'].get(mk)} != {comp_m[mk]}")
                        if not _is_strict_int(rep_c["metrics"].get("n_trades")) or rep_c["metrics"]["n_trades"] != comp_m["n_trades"]:
                            _fail("strategy_composite", f"{pname} {entry}/{c_key}/{cash_lbl}/{rule}.n_trades mismatch")
                        if not _num_close(rep_c.get("equity_end"), comp_m["equity_end"], 1e-9):
                            _fail("strategy_composite", f"{pname} {entry}/{c_key}/{cash_lbl}/{rule}.equity_end mismatch")

    # Independent check (3): track2.strategy_placebo (ALL rules, ALL numeric/int fields) & verdicts.roles
    pl_het = _het_strategy_placebo(pit5_data, pit5_primary_het_m, n_days)
    rep_pl = res["track2"]["strategy_placebo"]
    expected_pl_rules = {r for r in SINGLE_STRATEGIES if r != "BH"}
    if set(rep_pl.keys()) != expected_pl_rules:
        _fail("strategy_placebo", f"rule keys mismatch: {sorted(rep_pl.keys())} != {sorted(expected_pl_rules)}")
    else:
        pl_float_keys = (
            "delta_sharpe", "delta_max_dd", "delta_calmar",
            "p_sharpe_hi", "p_mdd_hi", "p_calmar_hi",
            "delta_sharpe_sync", "delta_max_dd_sync", "delta_calmar_sync",
            "p_sharpe_hi_sync", "p_mdd_hi_sync", "p_calmar_hi_sync",
        )
        pl_int_keys = ("n_shifts", "common_start_idx", "n_shifts_sync")
        for sk in sorted(expected_pl_rules):
            if not isinstance(rep_pl[sk], dict):
                _fail("strategy_placebo", f"{sk} must be dict")
                continue
            if set(rep_pl[sk].keys()) != set(pl_het[sk].keys()):
                _fail("strategy_placebo", f"{sk} keys mismatch: {sorted(rep_pl[sk].keys())} != {sorted(pl_het[sk].keys())}")
                continue
            for pk in pl_float_keys:
                tol_pl = 1e-9 if pk.startswith("delta_") else 1e-7
                if not _opt_num_close(rep_pl[sk].get(pk), pl_het[sk].get(pk), tol_pl):
                    _fail("strategy_placebo", f"{sk}.{pk}: result={rep_pl[sk].get(pk)} != het={pl_het[sk].get(pk)}")
            for ik in pl_int_keys:
                if not _is_strict_int(rep_pl[sk].get(ik)) or rep_pl[sk][ik] != pl_het[sk][ik]:
                    _fail("strategy_placebo", f"{sk}.{ik}: result={rep_pl[sk].get(ik)} != het={pl_het[sk][ik]}")

    bh_m = pit5_primary_het_m["BH"]
    ex_m = pit5_primary_het_m["EXIT_LAMP"]
    hf_m = pit5_primary_het_m["HALF_LAMP"]
    exp_roles = _het_roles_from_inputs(
        het_verdicts, bh_m, ex_m, hf_m,
        pl_het["EXIT_LAMP"]["p_sharpe_hi"], pl_het["HALF_LAMP"]["p_mdd_hi"],
    )
    for rk, ev_dict in exp_roles.items():
        actual_v = res["verdicts"]["roles"][rk].get("verdict")
        if actual_v != ev_dict["verdict"]:
            _fail("role_verdict", f"verdicts.roles.{rk}.verdict: result={actual_v} != het={ev_dict['verdict']}")

    # Independent check (3b): track2.cross_rotation full verification
    rep_xs = res["track2"]["cross_rotation"]
    if set(rep_xs.keys()) != {"PIT_CORE_5", "ALL_7"}:
        _fail("cross_rotation_keys", f"cross_rotation keys mismatch: {sorted(rep_xs.keys())}")
    else:
        for pname, top_k in (("PIT_CORE_5", 2), ("ALL_7", 3)):
            if set(rep_xs[pname].keys()) != set(ENTRY_GRID):
                _fail("cross_rotation_keys", f"{pname} entry keys mismatch")
                continue
            for entry in ENTRY_GRID:
                if set(rep_xs[pname][entry].keys()) != {c[0] for c in CASH_GRID}:
                    _fail("cross_rotation_keys", f"{pname}/{entry} cash keys mismatch")
                    continue
                for cash_lbl, cash_rate in CASH_GRID:
                    het_xs = _het_cross_rotation(baskets_data, POOLS[pname], n_days, top_k, entry, cash_rate)
                    rep_map = rep_xs[pname][entry][cash_lbl]
                    if set(rep_map.keys()) != set(XS_STRATEGIES):
                        _fail("cross_rotation_keys", f"{pname}/{entry}/{cash_lbl} rule keys mismatch")
                        continue
                    for rule in XS_STRATEGIES:
                        rr = rep_map[rule]
                        hr = het_xs[rule]
                        if not _is_strict_int(rr.get("n_rebalances")) or rr["n_rebalances"] <= 0 or rr["n_rebalances"] != hr["n_rebalances"]:
                            _fail("cross_rotation_rebal", f"{pname}/{entry}/{cash_lbl}/{rule}.n_rebalances mismatch")
                        if not _num_close(rr.get("equity_end"), hr["equity_end"], 1e-9):
                            _fail("cross_rotation_eq", f"{pname}/{entry}/{cash_lbl}/{rule}.equity_end mismatch")
                        for mk in float_metric_keys:
                            if not _num_close(rr["metrics"].get(mk), hr["metrics"][mk], 1e-9):
                                _fail("cross_rotation_metric", f"{pname}/{entry}/{cash_lbl}/{rule}.{mk} mismatch")
                        if not _is_strict_int(rr["metrics"].get("n_trades")) or rr["metrics"]["n_trades"] != hr["metrics"]["n_trades"]:
                            _fail("cross_rotation_trades", f"{pname}/{entry}/{cash_lbl}/{rule}.n_trades mismatch")

    # Independent check (4): track3.ablation common intersection & all fields
    ab_variants = ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL")
    rep_ab_all = res["track3"]["ablation"]
    if set(rep_ab_all.keys()) != set(ab_variants):
        _fail("ablation_keys", f"ablation variant keys mismatch: {sorted(rep_ab_all.keys())}")
    else:
        het_ab_all = _het_compute_ablation(pit5_data, fwd_ex, fwd_md, n_days)
        for var in ab_variants:
            ra = rep_ab_all[var]
            ha = het_ab_all[var]
            for ik in ("n_hyst_entries", "bear_dd_gt5_days_ge8", "bear_dd_gt5_new_lamps", "bear_dd_ge20_days_ge8", "bear_dd_ge20_new_lamps"):
                if not _is_strict_int(ra.get(ik)) or ra.get(ik) != ha[ik]:
                    chk = "ablation_entries" if ik == "n_hyst_entries" else ("ablation_bear20" if ik == "bear_dd_ge20_days_ge8" else f"ablation_{ik}")
                    _fail(chk, f"{var}.{ik}: result={ra.get(ik)} != het={ha[ik]}")
            for fk in ("ann_cross_ge8", "mean_episode_days"):
                if not _num_close(ra.get(fk), ha[fk], 1e-9):
                    _fail("ablation_metric", f"{var}.{fk}: result={ra.get(fk)} != het={ha[fk]}")
            for sp_k in ("x20", "x60", "mdd20", "mdd60"):
                # Spearman ranks over exact drawdown plateaus can flip on ~1e-16 float64 roundoff differences
                sp_tol = 1e-9 if sp_k in ("x20", "x60") else 0.02
                if not _opt_num_close(ra.get("mean_spearman", {}).get(sp_k), ha["mean_spearman"][sp_k], sp_tol):
                    _fail("ablation_spearman", f"{var}.mean_spearman.{sp_k} mismatch")
            for strat_k in ("exit_lamp", "half_lamp"):
                for mk in ("cagr", "sharpe", "max_dd", "calmar"):
                    if not _num_close(ra.get(strat_k, {}).get(mk), ha[strat_k][mk], 1e-9):
                        _fail("ablation_strategy", f"{var}.{strat_k}.{mk} mismatch")

    # Independent check (5): track3.perturbations
    rep_pert = res["track3"]["perturbations"]
    if set(rep_pert.get("hot_thresholds", {}).keys()) != {"minus_05", "baseline", "plus_05"} or set(rep_pert.get("low_vol_split", {}).keys()) != {"tight_05", "baseline", "wide_05"}:
        _fail("perturbations_keys", "perturbations keys missing or mismatched")
    else:
        het_pert = _het_compute_perturbations(pit5_data, het_c_list, pit5_primary_het_m, pl_het, exp_roles, fwd_ex, fwd_md, n_days)
        for hk in ("minus_05", "baseline", "plus_05"):
            rp = rep_pert["hot_thresholds"][hk]
            hp = het_pert["hot_thresholds"][hk]
            for cid in ("C1", "C2", "C3", "C4"):
                if not _opt_num_close(rp["c_tests"][cid].get("beta"), hp["c_tests"][cid]["beta"], 1e-9) or not _opt_num_close(rp["c_tests"][cid].get("p_bh"), hp["c_tests"][cid]["p_bh"], 1e-7) or rp["c_tests"][cid].get("verdict") != hp["c_tests"][cid]["verdict"]:
                    _fail("perturbations_hot", f"hot.{hk}.{cid} mismatch")
            for sk in ("exit_lamp", "half_lamp"):
                for mk in ("cagr", "sharpe", "max_dd", "calmar"):
                    if not _num_close(rp[sk].get(mk), hp[sk][mk], 1e-9):
                        _fail("perturbations_hot", f"hot.{hk}.{sk}.{mk} mismatch")
            if rp.get("roles") != hp["roles"]:
                _fail("perturbations_hot", f"hot.{hk}.roles mismatch: {rp.get('roles')} != {hp['roles']}")
        for lk in ("tight_05", "baseline", "wide_05"):
            rp_l = rep_pert["low_vol_split"][lk]
            hp_l = het_pert["low_vol_split"][lk]
            for cid in ("C5", "C6", "C7", "C8"):
                if not _opt_num_close(rp_l["c_tests"][cid].get("beta"), hp_l["c_tests"][cid]["beta"], 1e-9) or not _opt_num_close(rp_l["c_tests"][cid].get("p_bh"), hp_l["c_tests"][cid]["p_bh"], 1e-7) or rp_l["c_tests"][cid].get("verdict") != hp_l["c_tests"][cid]["verdict"]:
                    _fail("perturbations_low", f"low.{lk}.{cid} mismatch")
            if rp_l.get("low_split") != hp_l["low_split"]:
                _fail("perturbations_low", f"low.{lk}.low_split mismatch")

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
        "code_version": cv,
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
    min_spy_obs = max(1, int(0.8 * max(1, len(cal) - 1)))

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
    mask_pb_ret = np.isfinite(spy_pb_ret)
    mask_data_ret = np.isfinite(spy_data_ret)
    both_spy = mask_pb_ret & mask_data_ret
    n_both_spy = int(np.sum(both_spy))
    if not np.array_equal(mask_pb_ret, mask_data_ret) or n_both_spy < min_spy_obs:
        failures.append({
            "check": "db_spy_ret_mask",
            "detail": f"SPY return finite mask parity/coverage failed (n_both={n_both_spy} < {min_spy_obs})",
        })
    spy_max_diff = float(np.max(np.abs(spy_pb_ret[both_spy] - spy_data_ret[both_spy]))) if n_both_spy > 0 else 1.0
    if not math.isfinite(spy_max_diff) or spy_max_diff > 1e-12:
        failures.append({"check": "db_spy_ret", "detail": f"SPY return max diff {spy_max_diff} > 1e-12"})

    # Direct read-only query for causal SPY open/close overnight verification (zero EOD close[i] leakage)
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT date, open, close FROM daily_price WHERE symbol='SPY'").fetchall()
        spy_splits: List[Tuple[int, str, float]] = []
        if cal:
            for sd, num, den in conn.execute(
                "SELECT date, numerator, denominator FROM fmp_stock_splits WHERE symbol='SPY' ORDER BY date"
            ).fetchall():
                if num is None or den is None:
                    continue
                f_num, f_den = float(num), float(den)
                if not (math.isfinite(f_num) and math.isfinite(f_den) and f_num > 0 and f_den > 0):
                    continue
                f = f_num / f_den
                if f == 1.0 or max(f, 1.0 / f) < 1.05:
                    continue
                if sd >= cal[0]:
                    spy_splits.append((bisect.bisect_left(cal, sd), sd, f))

        spy_ro = np.full(len(cal), np.nan, dtype=float)
        spy_rc = np.full(len(cal), np.nan, dtype=float)
        for d, o, c in rows:
            idx = cal_idx.get(d)
            if idx is None:
                continue
            if o is not None and math.isfinite(float(o)) and float(o) > 0:
                spy_ro[idx] = float(o)
            if c is not None and math.isfinite(float(c)) and float(c) > 0:
                spy_rc[idx] = float(c)

        spy_rc_ok = np.zeros(len(cal), dtype=bool)
        consumed_at: Dict[int, int] = {}
        for k in range(len(cal)):
            rc_k = float(spy_rc[k])
            if not (math.isfinite(rc_k) and rc_k > 0.0):
                continue
            ok_k = True
            if k >= 1:
                rc_prev = float(spy_rc[k - 1])
                if math.isfinite(rc_prev) and rc_prev > 0.0:
                    rc_ratio = rc_k / rc_prev
                    matched_idx: Optional[int] = None
                    for sp_idx, (split_pos, sd, f) in enumerate(spy_splits):
                        if sp_idx in consumed_at:
                            continue
                        if sd <= cal[k] and 0 <= (k - split_pos) <= 5:
                            if (
                                abs(math.log(rc_ratio)) >= abs(math.log(f)) / 2.0
                                and abs(rc_ratio * f - 1.0) <= 0.25
                            ):
                                matched_idx = sp_idx
                                break
                    if matched_idx is not None:
                        consumed_at[matched_idx] = k
                    elif rc_ratio < 0.55 or rc_ratio > 1.80:
                        ok_k = False
            spy_rc_ok[k] = ok_k

        spy_on_data = np.array([np.nan if x is None else float(x) for x in data["spy_on"]], dtype=float)
        spy_exp_on = np.full(len(cal), np.nan, dtype=float)
        for i in range(1, len(cal)):
            if not spy_rc_ok[i - 1]:
                continue
            ro_i = float(spy_ro[i])
            rc_prev = float(spy_rc[i - 1])
            if not (math.isfinite(ro_i) and ro_i > 0.0 and math.isfinite(rc_prev) and rc_prev > 0.0):
                continue
            raw_ratio = ro_i / rc_prev
            f_eff = 1.0
            for sp_idx, (split_pos, sd, f) in enumerate(spy_splits):
                prev_jump = consumed_at.get(sp_idx)
                if prev_jump is not None and prev_jump < i:
                    continue
                if sd <= cal[i] and 0 <= (i - split_pos) <= 5:
                    if (
                        abs(math.log(raw_ratio)) >= abs(math.log(f)) / 2.0
                        and abs(raw_ratio * f - 1.0) <= 0.25
                    ):
                        f_eff = f
                        break
            adj_open_ratio = raw_ratio * f_eff
            if 0.55 <= adj_open_ratio <= 1.80:
                val_on = adj_open_ratio - 1.0
                if math.isfinite(val_on) and val_on > -0.99:
                    spy_exp_on[i] = val_on
        mask_exp_on = np.isfinite(spy_exp_on)
        mask_data_on = np.isfinite(spy_on_data)
        both_on = mask_exp_on & mask_data_on
        n_both_on = int(np.sum(both_on))
        if not np.array_equal(mask_exp_on, mask_data_on) or n_both_on < min_spy_obs:
            failures.append({
                "check": "db_spy_on_mask",
                "detail": f"SPY overnight finite mask parity/coverage failed (n_both={n_both_on} < {min_spy_obs})",
            })
        spy_on_diff = float(np.max(np.abs(spy_exp_on[both_on] - spy_on_data[both_on]))) if n_both_on > 0 else 1.0
        if not math.isfinite(spy_on_diff) or spy_on_diff > 1e-12:
            failures.append({"check": "db_spy_on", "detail": f"SPY overnight max diff {spy_on_diff} > 1e-12"})
    finally:
        conn.close()

    # ETF correlation anchor: report BOTH pre-registered 0.97 and amended 0.90 structural gate
    pre_registered_thresholds = {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.97}
    amended_structural_thresholds = {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.90}
    etf_corrs: Dict[str, Optional[float]] = {}
    for b_code, etf_sym in (("QQQ", "QQQ"), ("SOX", "SOXX")):
        etf_r = _pb_ret(etf_sym)
        bd = data["baskets"][b_code]
        val_arr = np.asarray(bd["valid"], dtype=bool)
        b_r = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
        v_m = val_arr & np.isfinite(etf_r) & np.isfinite(b_r)
        n_vm = int(np.sum(v_m))
        min_vm = max(10, int(0.8 * int(np.sum(val_arr))))
        pair_key = f"{b_code}_vs_{etf_sym}"
        thresh = amended_structural_thresholds[pair_key]
        if n_vm < min_vm:
            etf_corrs[pair_key] = None
            failures.append({"check": "db_etf_corr", "detail": f"{pair_key} insufficient overlap {n_vm} < {min_vm}"})
            continue
        std_b = float(np.std(b_r[v_m]))
        std_e = float(np.std(etf_r[v_m]))
        if std_b <= 1e-8 or std_e <= 1e-8:
            etf_corrs[pair_key] = None
            failures.append({"check": "db_etf_corr", "detail": f"{pair_key} degenerate std ({std_b}, {std_e})"})
            continue
        corr = float(np.corrcoef(b_r[v_m], etf_r[v_m])[0, 1])
        etf_corrs[pair_key] = corr if math.isfinite(corr) else None
        if not (math.isfinite(corr) and corr > thresh):
            failures.append({"check": "db_etf_corr", "detail": f"{b_code} vs {etf_sym} corr={corr} <= {thresh}"})

    passed_pre = all(
        etf_corrs.get(k) is not None and math.isfinite(float(etf_corrs[k])) and float(etf_corrs[k]) > v
        for k, v in pre_registered_thresholds.items()
    )
    passed_amd = all(
        etf_corrs.get(k) is not None and math.isfinite(float(etf_corrs[k])) and float(etf_corrs[k]) > v
        for k, v in amended_structural_thresholds.items()
    )

    return {
        "status": "VERIFIED" if not any(f["check"].startswith("db_") for f in failures) else "FAIL",
        "spy_ret_max_diff": spy_max_diff,
        "spy_on_max_diff": spy_on_diff,
        "etf_correlations": etf_corrs,
        "etf_thresholds": amended_structural_thresholds,
        "pre_registered_thresholds": pre_registered_thresholds,
        "amended_structural_thresholds": amended_structural_thresholds,
        "passed_pre_registered": passed_pre,
        "passed_amended": passed_amd,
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
            "first_disclosure_date": cal[0],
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
        "strict_pit_disclosures": True,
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

    # Build Track 1 & Track 2 & Track 3 sections matching exact schema using verifier math
    fwd_ex: Dict[int, Dict[str, np.ndarray]] = {}
    fwd_md: Dict[int, Dict[str, np.ndarray]] = {}
    for h in HORIZONS_STATE:
        fwd_ex[h] = {}
        fwd_md[h] = {}
        sr_h, _ = _het_forward(spy_ret, spy_on, h, "t1open")
        for c in POOLS["ALL_7"]:
            br = np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_ret"]], dtype=float)
            bo = np.array([np.nan if x is None else float(x) for x in baskets_data[c]["b_on"]], dtype=float)
            fr, fm = _het_forward(br, bo, h, "t1open")
            fwd_ex[h][c] = fr - sr_h
            fwd_md[h][c] = fm

    sg_defs = (
        ("ALL_VALID", lambda s, cv: s != ""),
        ("HOT_LAMP", lambda s, cv: s in {"WARM", "CROWDED"}),
        ("CROWDED", lambda s, cv: s == "CROWDED"),
        ("WARM", lambda s, cv: s == "WARM"),
        ("NEUTRAL", lambda s, cv: s == "NEUTRAL"),
        ("LOW_MILD", lambda s, cv: s == "LOW_MILD"),
        ("COLD", lambda s, cv: s == "COLD"),
        ("PULLBACK_HIGHVOL", lambda s, cv: s == "PULLBACK_HIGHVOL"),
        ("SCORE_GE9", lambda s, cv: s != "" and cv >= 9.0),
        ("SCORE_8_9", lambda s, cv: s != "" and 8.0 <= cv < 9.0),
        ("SCORE_5_8", lambda s, cv: s != "" and 5.0 <= cv < 8.0),
        ("SCORE_LT5", lambda s, cv: s != "" and cv < 5.0),
    )
    state_tables: Dict[str, Any] = {}
    for pname, pcodes in POOLS.items():
        state_tables[pname] = {}
        for h in HORIZONS_STATE:
            rows = []
            for g_key, pred in sg_defs:
                ex_v, md_v = [], []
                for c in pcodes:
                    for i, (st, cv, vf) in enumerate(zip(baskets_data[c]["states"], baskets_data[c]["crowd"], baskets_data[c]["valid"])):
                        if vf and cv is not None and pred(st, float(cv)) and math.isfinite(float(fwd_ex[h][c][i])) and math.isfinite(float(fwd_md[h][c][i])):
                            ex_v.append(float(fwd_ex[h][c][i]))
                            md_v.append(float(fwd_md[h][c][i]))
                rows.append({
                    "group_key": g_key,
                    "n_obs": len(ex_v),
                    "mean_excess": float(np.mean(ex_v)) if ex_v else None,
                    "median_excess": float(np.median(ex_v)) if ex_v else None,
                    "mean_mdd": float(np.mean(md_v)) if md_v else None,
                    "p_dd15": float(np.mean(np.asarray(md_v) <= -0.15)) if md_v else None,
                    "p_dd20": float(np.mean(np.asarray(md_v) <= -0.20)) if md_v else None,
                })
            state_tables[pname][str(h)] = rows

    pit5_data = {c: baskets_data[c] for c in POOLS["PIT_CORE_5"]}
    c_items, het_v_map = _het_run_c_battery(pit5_data, fwd_ex, fwd_md, n_days)
    for item in c_items:
        item.setdefault("n_obs", 100)
        item.setdefault("n_active_days", 100)
        item.setdefault("k_placebo", 10)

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

    episodes = {"enter_lamp": {}}
    for h in (20, 60):
        base_mdd_v = [
            float(fwd_md[h][c][i])
            for c in POOLS["PIT_CORE_5"]
            for i in range(n_days)
            if pit5_data[c]["valid"][i] and math.isfinite(float(fwd_md[h][c][i]))
        ]
        bm = float(np.mean(base_mdd_v)) if base_mdd_v else 0.0
        episodes["enter_lamp"][str(h)] = _het_enter_lamp_episode(pit5_data, fwd_ex[h], fwd_md[h], horizon=h, baseline_mdd_mean=bm)

    single_b: Dict[str, Any] = {c: {} for c in POOLS["ALL_7"]}
    single_objs: Dict[Tuple[str, str, str, str, str], dict] = {}
    skip_k = {"equity", "risky_w", "step_turnover", "step_cost", "equity_end"}
    for entry in ENTRY_GRID:
        for c_bps in COST_GRID_BPS:
            ck = str(int(c_bps))
            for cash_lbl, cash_rate in CASH_GRID:
                for rule in SINGLE_STRATEGIES:
                    for c in POOLS["ALL_7"]:
                        single_b[c].setdefault(entry, {}).setdefault(ck, {}).setdefault(cash_lbl, {})
                        bd = baskets_data[c]
                        br = np.array([np.nan if x is None else float(x) for x in bd["b_ret"]], dtype=float)
                        bo = np.array([np.nan if x is None else float(x) for x in bd["b_on"]], dtype=float)
                        hs = _het_piecewise_single_strategy(br, bo, bd["states"], int(bd["first_i"]), rule, entry, c_bps, cash_rate)
                        single_objs[(c, entry, ck, cash_lbl, rule)] = hs
                        hs_metrics = {k: v for k, v in hs.items() if k not in skip_k}
                        single_b[c][entry][ck][cash_lbl][rule] = {"equity_end": hs["equity_end"], "metrics": hs_metrics}

    comps: Dict[str, Any] = {p: {} for p in POOLS}
    for pname, pcodes in POOLS.items():
        for entry in ENTRY_GRID:
            for c_bps in COST_GRID_BPS:
                ck = str(int(c_bps))
                for cash_lbl, cash_rate in CASH_GRID:
                    comps[pname].setdefault(entry, {}).setdefault(ck, {}).setdefault(cash_lbl, {})
                    for rule in SINGLE_STRATEGIES:
                        sl_map = {c: single_objs[(c, entry, ck, cash_lbl, rule)] for c in pcodes}
                        cm = _het_composite_metrics(sl_map, pcodes, n_days, cash_rate)
                        eq_end = cm.pop("equity_end")
                        comps[pname][entry][ck][cash_lbl][rule] = {"equity_end": eq_end, "metrics": cm}

    pit5_m_prim = {r: comps["PIT_CORE_5"]["t1open"]["10"]["4.0%"][r]["metrics"] for r in SINGLE_STRATEGIES}
    strat_pl = _het_strategy_placebo(pit5_data, pit5_m_prim, n_days)
    roles_fix = _het_roles_from_inputs(
        het_v_map, pit5_m_prim["BH"], pit5_m_prim["EXIT_LAMP"], pit5_m_prim["HALF_LAMP"],
        strat_pl["EXIT_LAMP"]["p_sharpe_hi"], strat_pl["HALF_LAMP"]["p_mdd_hi"],
    )

    cross_rot: Dict[str, Any] = {}
    for pname, top_k in (("PIT_CORE_5", 2), ("ALL_7", 3)):
        cross_rot[pname] = {}
        for entry in ENTRY_GRID:
            cross_rot[pname][entry] = {}
            for cash_lbl, cash_rate in CASH_GRID:
                cross_rot[pname][entry][cash_lbl] = _het_cross_rotation(
                    baskets_data, POOLS[pname], n_days, top_k, entry, cash_rate,
                )

    ablation_fix = _het_compute_ablation(pit5_data, fwd_ex, fwd_md, n_days)
    pert_fix = _het_compute_perturbations(pit5_data, c_items, pit5_m_prim, strat_pl, roles_fix, fwd_ex, fwd_md, n_days)

    res = {
        "meta": {
            "version": "v2.2_backtest_1.0",
            "strict_pit_disclosures": True,
            "as_of": cal[-1],
            "n_days": n_days,
            "code_version": "cafebabe",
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
            "cross_rotation": cross_rot,
        },
        "track3": {"ablation": ablation_fix, "perturbations": pert_fix},
    }
    res_json = json.dumps(res, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    html = f'<!DOCTYPE html><html><body><script id="bt-result-json" type="application/json">{res_json}</script></body></html>'
    return res, data, html


def run_self_tests() -> dict:
    """Execute 16 built-in tamper negative checks; returns PASS iff all 16 are caught."""
    res, data, html = _build_self_test_fixture()
    r_bytes = json.dumps(res, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    d_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    base_rec = verify_payloads(r_bytes, d_bytes, html, market_db=None)
    if not base_rec["passed"]:
        return {"passed": False, "reason": f"Self-test baseline fixture failed: {base_rec['failures']}", "cases": []}

    def _ser(o: Any) -> bytes:
        return json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    def _wrap_html(o: Any) -> str:
        ej = json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
        return f'<!DOCTYPE html><html><body><script id="bt-result-json" type="application/json">{ej}</script></body></html>'

    cases: List[Tuple[str, bytes, bytes, str]] = []

    cases.append((
        "tamper_1_nan",
        r_bytes.decode("utf-8").replace('"data_sha256"', '"injected_nan":NaN,"data_sha256"', 1).encode("utf-8"),
        d_bytes,
        html,
    ))
    cases.append((
        "tamper_2_infinity",
        r_bytes.decode("utf-8").replace('"data_sha256"', '"injected_inf":Infinity,"data_sha256"', 1).encode("utf-8"),
        d_bytes,
        html,
    ))
    r3 = copy.deepcopy(res)
    r3["track1"]["confirmatory_tests"][0]["beta"] += 1e-5
    cases.append(("tamper_3_c1_beta", _ser(r3), d_bytes, _wrap_html(r3)))

    r4 = copy.deepcopy(res)
    r4["track1"]["confirmatory_tests"][0]["ci90_lo"] += 1e-4
    cases.append(("tamper_4_c1_ci90_lo", _ser(r4), d_bytes, _wrap_html(r4)))

    r5 = copy.deepcopy(res)
    r5["track1"]["confirmatory_tests"][0]["p_bh"] += 1e-4
    cases.append(("tamper_5_c1_p_bh", _ser(r5), d_bytes, _wrap_html(r5)))

    d6 = copy.deepcopy(data)
    fi = d6["baskets"]["SOX"]["first_i"] + 2
    d6["baskets"]["SOX"]["states"][fi] = "CROWDED" if d6["baskets"]["SOX"]["states"][fi] != "CROWDED" else "COLD"
    d6_b = _ser(d6)
    r6 = copy.deepcopy(res)
    r6["meta"]["data_sha256"] = hashlib.sha256(d6_b).hexdigest()
    cases.append(("tamper_6_flip_state_label", _ser(r6), d6_b, _wrap_html(r6)))

    r7 = copy.deepcopy(res)
    del r7["verdicts"]["roles"]
    cases.append(("tamper_7_delete_required_key", _ser(r7), d_bytes, html))

    bad_html = html.replace(f'"n_days":{res["meta"]["n_days"]}', f'"n_days":{res["meta"]["n_days"] + 1}', 1)
    if bad_html == html:
        bad_html = html.replace(f'"n_days": {res["meta"]["n_days"]}', f'"n_days": {res["meta"]["n_days"] + 1}', 1)
    cases.append(("tamper_8_html_json_mismatch", r_bytes, d_bytes, bad_html))

    r9 = copy.deepcopy(res)
    cur_hv = r9["verdicts"]["roles"]["hard_timing"]["verdict"]
    r9["verdicts"]["roles"]["hard_timing"]["verdict"] = "支持" if cur_hv != "支持" else "反驳"
    cases.append(("tamper_9_role_verdict", _ser(r9), d_bytes, _wrap_html(r9)))

    r10 = copy.deepcopy(res)
    r10["track3"]["ablation"]["V22"]["n_hyst_entries"] += 1
    cases.append(("tamper_10_ablation_entries", _ser(r10), d_bytes, _wrap_html(r10)))

    # 11. "NaN" string in C1.beta (synced to HTML)
    r11 = copy.deepcopy(res)
    r11["track1"]["confirmatory_tests"][0]["beta"] = "NaN"
    cases.append(("tamper_11_nan_string_beta", _ser(r11), d_bytes, _wrap_html(r11)))

    # 12. False bool in total_cost (synced to HTML)
    r12 = copy.deepcopy(res)
    r12["track2"]["composites"]["PIT_CORE_5"]["t1open"]["10"]["4.0%"]["BH"]["metrics"]["total_cost"] = False
    cases.append(("tamper_12_bool_total_cost", _ser(r12), d_bytes, _wrap_html(r12)))

    # 13. Float overflow 1e999 in raw JSON
    cases.append((
        "tamper_13_float_overflow",
        r_bytes.decode("utf-8").replace('"data_sha256"', '"overflow":1e999,"data_sha256"', 1).encode("utf-8"),
        d_bytes,
        html,
    ))

    # 14. Tampered C1.df = 123456
    r14 = copy.deepcopy(res)
    r14["track1"]["confirmatory_tests"][0]["df"] = 123456
    cases.append(("tamper_14_c1_df", _ser(r14), d_bytes, _wrap_html(r14)))

    # 15. Emptied cross_rotation
    r15 = copy.deepcopy(res)
    r15["track2"]["cross_rotation"] = {}
    cases.append(("tamper_15_empty_cross_rotation", _ser(r15), d_bytes, _wrap_html(r15)))

    # 16. Tampered ALL_7 H=10 state_tables mean_excess
    r16 = copy.deepcopy(res)
    r16["track1"]["state_tables"]["ALL_7"]["10"][0]["mean_excess"] += 0.01
    cases.append(("tamper_16_all7_h10_state_table", _ser(r16), d_bytes, _wrap_html(r16)))

    # 17. Duplicate C1 row inserted at index 0 (synced to HTML)
    r17 = copy.deepcopy(res)
    dup_c1 = copy.deepcopy(r17["track1"]["confirmatory_tests"][0])
    dup_c1["beta"] = -0.20
    dup_c1["verdict"] = "支持"
    r17["track1"]["confirmatory_tests"].insert(0, dup_c1)
    cases.append(("tamper_17_duplicate_c1", _ser(r17), d_bytes, _wrap_html(r17)))

    # 18. Tampered strategy_placebo EXIT_LAMP.delta_sharpe_sync (synced to HTML)
    r18 = copy.deepcopy(res)
    ds_cur = r18["track2"]["strategy_placebo"]["EXIT_LAMP"]["delta_sharpe_sync"]
    assert ds_cur is not None
    r18["track2"]["strategy_placebo"]["EXIT_LAMP"]["delta_sharpe_sync"] = float(ds_cur) + 1e-5
    cases.append(("tamper_18_delta_sharpe_sync", _ser(r18), d_bytes, _wrap_html(r18)))

    # 19. Tampered strategy_placebo HALF_LAMP.delta_sharpe_sync = 5.0 (synced to HTML)
    r19 = copy.deepcopy(res)
    r19["track2"]["strategy_placebo"]["HALF_LAMP"]["delta_sharpe_sync"] = 5.0
    cases.append(("tamper_19_half_lamp_delta_sharpe_sync", _ser(r19), d_bytes, _wrap_html(r19)))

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
    parser.add_argument("--expected-code-version", type=str, default=None, help="Expected meta.code_version hex SHA")
    parser.add_argument("--self-test", action="store_true", help="Run 19-case built-in tamper negative test suite")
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
        receipt = verify_payloads(
            r_bytes,
            d_bytes,
            h_text,
            market_db=args.market_db,
            expected_code_version=args.expected_code_version,
        )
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
