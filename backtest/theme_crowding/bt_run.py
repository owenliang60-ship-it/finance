"""Three-track backtest orchestrator and pre-registered verdict engine (Task 4)."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
from scipy.stats import spearmanr

from backtest.event_study.stats import deoverlap_symbol_events
from backtest.research.prosperity_health import bh_adjust
from backtest.theme_crowding.bt_stats import (
    count_forward_drops,
    episode_study,
    extract_entry_indices,
    forward_metrics,
    panel_effect,
    panel_placebo_sync_test,
    panel_placebo_test,
)
from backtest.theme_crowding.bt_strategies import (
    SINGLE_STRATEGIES,
    build_strategy_targets,
    equal_sleeve_composite,
    run_cross_basket_rotation,
    simulate_portfolio,
    strategy_placebo_test,
)
from backtest.theme_crowding.engine import POST_EMA_SPAN, ema_joint_valid, run_hysteresis_states

POOLS: Dict[str, Tuple[str, ...]] = {
    "PIT_CORE_5": ("SOX", "QQQ", "MEMORY", "SEMI_EQUIP", "HYPERSCALERS"),
    "TIER_A_ETF_PIT_2": ("SOX", "QQQ"),
    "TIER_B_CURATED_3": ("MEMORY", "SEMI_EQUIP", "HYPERSCALERS"),
    "ALL_7": ("SOX", "QQQ", "MEMORY", "SEMI_EQUIP", "HYPERSCALERS", "IGV", "XLF"),
}

STATE_ORDER = ("CROWDED", "WARM", "NEUTRAL", "LOW_MILD", "COLD", "PULLBACK_HIGHVOL")
STATE_ZH: Dict[str, str] = {
    "CROWDED": "拥挤红灯",
    "WARM": "偏热黄灯",
    "NEUTRAL": "常态中性",
    "LOW_MILD": "温和低分",
    "COLD": "缩量冷清",
    "PULLBACK_HIGHVOL": "放量回调",
}
COST_GRID_BPS = (0.0, 5.0, 10.0, 25.0, 50.0)
CASH_GRID = (("4.0%", 0.04), ("0.0%", 0.0))
ENTRY_GRID = ("t1open", "tclose", "t1close")
HORIZONS_STATE = (10, 20, 40, 60)

SEALED_PRIORS = [
    {
        "id": "prior_a",
        "title": "先验 A（温度计左尾预警，初始置信度 60%）",
        "text": "拥挤度亮灯后未来 20–60 日前瞻回撤更深、MDD<=-15% 左尾概率更高，但在单边牛市中超额收益未必转负。",
    },
    {
        "id": "prior_b",
        "title": "先验 B（单因子机械清仓择时，初始置信度 75% 偏反驳）",
        "text": "亮灯即全退现金容易因牛市早退踏空拖累净值与年化；仅部分减仓收割有望在不明显牺牲收益下改善回撤与 Calmar。",
    },
    {
        "id": "prior_c",
        "title": "先验 C（低位三态拆分，初始置信度 40%）",
        "text": "低分区放量回调短期继续回调风险可能高于缩量冷清，但受限于历史样本量，统计检验功效可能不足。",
    },
]


def serialize_json_bytes(obj: Any) -> bytes:
    """Deterministically serialize object to compact UTF-8 JSON bytes while rejecting NaN/Inf."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _arr_to_json_list(arr: np.ndarray) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    for x in np.asarray(arr, dtype=float):
        fx = float(x)
        out.append(fx if math.isfinite(fx) else None)
    return out


def _opt_float(val: Optional[float]) -> Optional[float]:
    if val is None:
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def build_export_data(full: Mapping[str, Any]) -> dict:
    """Build deterministic full-precision float64 export dict (`_data.json`)."""
    baskets_out: Dict[str, dict] = {}
    for code in POOLS["ALL_7"]:
        bf = full["baskets"][code]
        baskets_out[code] = {
            "id": code,
            "name": bf["name"],
            "kind": bf["kind"],
            "has_pre2026_pit_holdings": bool(bf["has_pre2026_pit_holdings"]),
            "weekly_pit_start": bf["weekly_pit_start"],
            "first_disclosure_date": bf["first_disclosure_date"],
            "first_i": int(bf["first_i"]),
            "last_i": int(bf["last_i"]),
            "valid": [bool(v) for v in bf["valid"]],
            "b_ret": _arr_to_json_list(bf["b_ret"]),
            "b_on": _arr_to_json_list(bf["b_on"]),
            "b_nav": _arr_to_json_list(bf["b_nav"]),
            "crowd": _arr_to_json_list(bf["crowd"]),
            "crowd_raw": _arr_to_json_list(bf["crowd_raw"]),
            "crowd_v1": _arr_to_json_list(bf["crowd_v1"]),
            "d_ret": _arr_to_json_list(bf["d_ret"]),
            "d_vol": _arr_to_json_list(bf["d_vol"]),
            "d_val": _arr_to_json_list(bf["d_val"]),
            "dd60": _arr_to_json_list(bf["dd60"]),
            "dd_gate": _arr_to_json_list(bf["dd_gate"]),
            "states": list(bf["states"]),
            "state_labels": list(bf["state_labels"]),
            "hyst_entries": [int(i) for i in bf["hyst_entries"]],
            "sub_raw": {
                sk: _arr_to_json_list(bf["sub_raw"][sk])
                for sk in ("mom", "exvol", "exvol_ug", "dvshare", "turn", "val", "val500")
            },
        }
    return {
        "version": full["version"],
        "strict_pit_disclosures": bool(full["strict_pit_disclosures"]),
        "as_of": full["as_of"],
        "calendar_start": full["calendar_start"],
        "calendar": list(full["calendar"]),
        "n_days": int(full["n_days"]),
        "spy_ret": _arr_to_json_list(full["spy_ret"]),
        "spy_on": _arr_to_json_list(full["spy_on"]),
        "baskets": baskets_out,
    }


def judge_confirmatory_test(test: Mapping[str, Any], expected_dir: str) -> str:
    """Apply pre-registered 3-state verdict rule (`支持` / `反驳` / `证据不足`)."""
    beta = test.get("beta")
    p_bh = test.get("p_bh")
    p_pl = test.get("p_placebo_2s")
    ci_lo = test.get("ci90_lo")
    ci_hi = test.get("ci90_hi")
    delta_neg = test.get("delta_neg")
    n_comp = int(test.get("n_comp", 0))
    n_same = int(test.get("n_same_sign", 0))

    if beta is None or p_bh is None:
        return "证据不足"

    dir_ok = (beta < 0.0) if expected_dir == "neg" else (abs(beta) > 1e-15)
    if (
        p_pl is not None
        and p_bh < 0.10
        and p_pl < 0.10
        and dir_ok
        and n_comp >= 3
        and n_same >= math.ceil(0.8 * n_comp)
    ):
        return "支持"

    narrow_ok = (
        ci_lo is not None
        and ci_hi is not None
        and delta_neg is not None
        and ci_lo >= -delta_neg
        and ci_hi <= delta_neg
    )
    opp_sig = expected_dir == "neg" and beta > 0.0 and p_bh < 0.10
    if narrow_ok or opp_sig:
        return "反驳"

    return "证据不足"


def _group_hot_vs_rest(states_map: Mapping[str, Sequence[str]]) -> Dict[str, np.ndarray]:
    out: Dict[str, np.ndarray] = {}
    for code, st_seq in states_map.items():
        arr = np.full(len(st_seq), np.nan, dtype=float)
        for i, s in enumerate(st_seq):
            if not s:
                continue
            arr[i] = 1.0 if s in {"WARM", "CROWDED"} else 0.0
        out[code] = arr
    return out


def _group_pullback_vs_cold(states_map: Mapping[str, Sequence[str]]) -> Dict[str, np.ndarray]:
    out: Dict[str, np.ndarray] = {}
    for code, st_seq in states_map.items():
        arr = np.full(len(st_seq), np.nan, dtype=float)
        for i, s in enumerate(st_seq):
            if s == "PULLBACK_HIGHVOL":
                arr[i] = 1.0
            elif s == "COLD":
                arr[i] = 0.0
        out[code] = arr
    return out


def _run_confirmatory_battery(
    baskets: Mapping[str, Mapping[str, Any]],
    fwd_excess: Mapping[int, Mapping[str, np.ndarray]],
    fwd_mdd: Mapping[int, Mapping[str, np.ndarray]],
    specs: Sequence[Tuple[str, str, str, int, str]],
) -> List[dict]:
    """Run panel HAC + placebo + BH-FDR for a battery of confirmatory tests."""
    raw_items: List[dict] = []
    states_map = {c: baskets[c]["states"] for c in baskets}

    for tid, label, group_kind, horizon, exp_dir in specs:
        group_fn = _group_hot_vs_rest if group_kind == "hot_vs_rest" else _group_pullback_vs_cold
        y_map = fwd_excess[horizon] if tid in {"C1", "C2", "C5", "C6"} else fwd_mdd[horizon]
        d_map = group_fn(states_map)
        eff = panel_effect(d_map, y_map, horizon=horizon)
        p_2s, p_neg, k_pl = panel_placebo_test(
            eff["beta"],
            baskets,
            group_fn,
            y_map,
            horizon=horizon,
        )
        sync_pl = panel_placebo_sync_test(
            baskets,
            group_kind,
            y_map,
            horizon=horizon,
        )
        raw_items.append(
            {
                "id": tid,
                "label": label,
                "group_kind": group_kind,
                "horizon": int(horizon),
                "expected_dir": exp_dir,
                "beta": _opt_float(eff["beta"]),
                "se": _opt_float(eff["se"]),
                "t_stat": _opt_float(eff["t_stat"]),
                "p_val": _opt_float(eff["p_val"]),
                "p_placebo_2s": _opt_float(p_2s),
                "p_placebo_neg": _opt_float(p_neg),
                "k_placebo": int(k_pl),
                "beta_common": _opt_float(sync_pl["beta_common"]),
                "p_placebo_sync_2s": _opt_float(sync_pl["p_placebo_sync_2s"]),
                "p_placebo_sync_neg": _opt_float(sync_pl["p_placebo_sync_neg"]),
                "k_placebo_sync": int(sync_pl["k_placebo_sync"]),
                "n_common_days": int(sync_pl["n_common_days"]),
                "ci90_lo": _opt_float(eff["ci90_lo"]),
                "ci90_hi": _opt_float(eff["ci90_hi"]),
                "mde80": _opt_float(eff["mde80"]),
                "df": int(eff["df"]),
                "n_obs": int(eff["n_obs"]),
                "n_active_days": int(eff["n_active_days"]),
                "n_comp": int(eff["n_comp"]),
                "n_same_sign": int(eff["n_same_sign"]),
                "n_d1": int(eff["n_d1"]),
                "n_d0": int(eff["n_d0"]),
                "mean_d1": _opt_float(eff["mean_d1"]),
                "mean_d0": _opt_float(eff["mean_d0"]),
                "sd_within": _opt_float(eff["sd_within"]),
                "delta_neg": _opt_float(eff["delta_neg"]),
                "per_basket_diff": {k: _opt_float(v) for k, v in eff["per_basket_diff"].items()},
            }
        )

    p_bhs = bh_adjust([item["p_val"] for item in raw_items])
    for item, p_bh in zip(raw_items, p_bhs):
        item["p_bh"] = _opt_float(p_bh)
        item["verdict"] = judge_confirmatory_test(item, expected_dir=item["expected_dir"])

    return raw_items


CONFIRMATORY_SPECS: Tuple[Tuple[str, str, str, int, str], ...] = (
    ("C1", "亮灯(≥黄灯) vs 其余：20日超额收益", "hot_vs_rest", 20, "neg"),
    ("C2", "亮灯(≥黄灯) vs 其余：60日超额收益", "hot_vs_rest", 60, "neg"),
    ("C3", "亮灯(≥黄灯) vs 其余：20日最大回撤", "hot_vs_rest", 20, "neg"),
    ("C4", "亮灯(≥黄灯) vs 其余：60日最大回撤", "hot_vs_rest", 60, "neg"),
    ("C5", "低位放量回调 vs 缩量冷清：20日超额收益", "pb_vs_cold", 20, "two_sided"),
    ("C6", "低位放量回调 vs 缩量冷清：60日超额收益", "pb_vs_cold", 60, "two_sided"),
    ("C7", "低位放量回调 vs 缩量冷清：20日最大回撤", "pb_vs_cold", 20, "two_sided"),
    ("C8", "低位放量回调 vs 缩量冷清：60日最大回撤", "pb_vs_cold", 60, "two_sided"),
)


def _compute_panorama(full: Mapping[str, Any]) -> dict:
    cal = full["calendar"]
    n_days = int(full["n_days"])
    codes = POOLS["ALL_7"]

    state_counts: Dict[str, dict] = {}
    for code in codes:
        bf = full["baskets"][code]
        valid = np.asarray(bf["valid"], dtype=bool)
        states = bf["states"]
        crowd = np.asarray(bf["crowd"], dtype=float)
        valid_idx = np.flatnonzero(valid)

        six = {s: 0 for s in STATE_ORDER}
        four = {"ge9": 0, "b8_9": 0, "b5_8": 0, "lt5": 0}
        for i in valid_idx:
            st = states[i]
            six[st] += 1
            cv = float(crowd[i])
            if cv >= 9.0:
                four["ge9"] += 1
            elif cv >= 8.0:
                four["b8_9"] += 1
            elif cv >= 5.0:
                four["b5_8"] += 1
            else:
                four["lt5"] += 1

        state_counts[code] = {
            "id": code,
            "name": bf["name"],
            "first_disclosure_date": bf["first_disclosure_date"],
            "n_valid_days": int(len(valid_idx)),
            "valid_start": cal[int(valid_idx[0])],
            "valid_end": cal[int(valid_idx[-1])],
            "n_hyst_entries": int(len(bf["hyst_entries"])),
            "six_states": six,
            "four_buckets": four,
        }

    # Cross-basket same-day lamp overlap & daily return correlation
    overlap_matrix: Dict[str, Dict[str, dict]] = {}
    for b1 in codes:
        overlap_matrix[b1] = {}
        bf1 = full["baskets"][b1]
        v1 = np.asarray(bf1["valid"], dtype=bool)
        r1 = np.asarray(bf1["b_ret"], dtype=float)
        h1 = np.array([s in {"WARM", "CROWDED"} for s in bf1["states"]], dtype=bool)
        for b2 in codes:
            bf2 = full["baskets"][b2]
            v2 = np.asarray(bf2["valid"], dtype=bool)
            r2 = np.asarray(bf2["b_ret"], dtype=float)
            h2 = np.array([s in {"WARM", "CROWDED"} for s in bf2["states"]], dtype=bool)
            jv = v1 & v2
            n_jv = int(np.sum(jv))
            n_both = int(np.sum(jv & h1 & h2))
            n_either = int(np.sum(jv & (h1 | h2)))
            jr = np.isfinite(r1) & np.isfinite(r2) & jv
            corr = float(np.corrcoef(r1[jr], r2[jr])[0, 1]) if int(np.sum(jr)) >= 2 else None
            overlap_matrix[b1][b2] = {
                "n_joint_valid": n_jv,
                "n_both_hot": n_both,
                "both_hot_rate": float(n_both / n_jv) if n_jv > 0 else 0.0,
                "jaccard_hot": float(n_both / n_either) if n_either > 0 else 0.0,
                "ret_corr": _opt_float(corr),
            }

    # PIT_CORE_5 concurrent lamp count histogram
    pit5 = POOLS["PIT_CORE_5"]
    first_any = min(int(full["baskets"][c]["first_i"]) for c in codes)
    conc_hist = {str(k): 0 for k in range(len(pit5) + 1)}
    for i in range(first_any, n_days):
        if not any(full["baskets"][c]["valid"][i] for c in pit5):
            continue
        cnt = sum(1 for c in pit5 if full["baskets"][c]["states"][i] in {"WARM", "CROWDED"})
        conc_hist[str(cnt)] += 1

    # Compact timeline for SVG band rendering (state code index 0..5, -1 for invalid)
    code_to_int = {s: idx for idx, s in enumerate(STATE_ORDER)}
    timeline = {
        "dates": list(cal[first_any:]),
        "series": {
            c: [code_to_int.get(full["baskets"][c]["states"][i], -1) for i in range(first_any, n_days)]
            for c in codes
        },
    }

    return {
        "state_counts": state_counts,
        "overlap_matrix": overlap_matrix,
        "pit5_concurrent_hot_hist": conc_hist,
        "timeline": timeline,
    }


def _compute_state_tables(
    pool_baskets: Mapping[str, Mapping[str, Any]],
    fwd_ret: Mapping[int, Mapping[str, np.ndarray]],
    fwd_excess: Mapping[int, Mapping[str, np.ndarray]],
    fwd_mdd: Mapping[int, Mapping[str, np.ndarray]],
    horizons: Sequence[int],
) -> Dict[str, List[dict]]:
    groups = [
        ("ALL_VALID", "全部有效日基线", lambda st, cv: st != ""),
        ("HOT_LAMP", "亮灯区间 (红+黄)", lambda st, cv: st in {"WARM", "CROWDED"}),
        ("CROWDED", "拥挤红灯", lambda st, cv: st == "CROWDED"),
        ("WARM", "偏热黄灯", lambda st, cv: st == "WARM"),
        ("NEUTRAL", "常态中性", lambda st, cv: st == "NEUTRAL"),
        ("LOW_MILD", "温和低分", lambda st, cv: st == "LOW_MILD"),
        ("COLD", "缩量冷清", lambda st, cv: st == "COLD"),
        ("PULLBACK_HIGHVOL", "放量回调", lambda st, cv: st == "PULLBACK_HIGHVOL"),
        ("SCORE_GE9", "分值 >= 9.0", lambda st, cv: st != "" and cv >= 9.0),
        ("SCORE_8_9", "分值 8.0 - 9.0", lambda st, cv: st != "" and 8.0 <= cv < 9.0),
        ("SCORE_5_8", "分值 5.0 - 8.0", lambda st, cv: st != "" and 5.0 <= cv < 8.0),
        ("SCORE_LT5", "分值 < 5.0", lambda st, cv: st != "" and cv < 5.0),
    ]

    out: Dict[str, List[dict]] = {}
    for h in horizons:
        rows: List[dict] = []
        for g_key, g_label, pred in groups:
            ex_vals: List[float] = []
            ret_vals: List[float] = []
            mdd_vals: List[float] = []
            for code, bf in pool_baskets.items():
                states = bf["states"]
                crowd = bf["crowd"]
                valid = bf["valid"]
                f_ex = fwd_excess[h][code]
                f_rt = fwd_ret[h][code]
                f_md = fwd_mdd[h][code]
                for i in range(len(states)):
                    if not valid[i]:
                        continue
                    if not pred(states[i], float(crowd[i])):
                        continue
                    if math.isfinite(float(f_ex[i])) and math.isfinite(float(f_md[i])):
                        ex_vals.append(float(f_ex[i]))
                        ret_vals.append(float(f_rt[i]))
                        mdd_vals.append(float(f_md[i]))
            if ex_vals:
                ex_a = np.asarray(ex_vals, dtype=float)
                rt_a = np.asarray(ret_vals, dtype=float)
                md_a = np.asarray(mdd_vals, dtype=float)
                rows.append(
                    {
                        "group_key": g_key,
                        "label": g_label,
                        "n_obs": int(len(ex_a)),
                        "mean_excess": float(np.mean(ex_a)),
                        "median_excess": float(np.median(ex_a)),
                        "mean_ret": float(np.mean(rt_a)),
                        "mean_mdd": float(np.mean(md_a)),
                        "median_mdd": float(np.median(md_a)),
                        "p_dd10": float(np.mean(md_a <= -0.10)),
                        "p_dd15": float(np.mean(md_a <= -0.15)),
                        "p_dd20": float(np.mean(md_a <= -0.20)),
                    }
                )
            else:
                rows.append(
                    {
                        "group_key": g_key,
                        "label": g_label,
                        "n_obs": 0,
                        "mean_excess": None,
                        "median_excess": None,
                        "mean_ret": None,
                        "mean_mdd": None,
                        "median_mdd": None,
                        "p_dd10": None,
                        "p_dd15": None,
                        "p_dd20": None,
                    }
                )
        out[str(h)] = rows
    return out


def _compute_lamp_ledger_and_path(
    pit5_baskets: Mapping[str, Mapping[str, Any]],
    full: Mapping[str, Any],
    fwd_ret: Mapping[int, Mapping[str, np.ndarray]],
    fwd_excess: Mapping[int, Mapping[str, np.ndarray]],
    fwd_mdd: Mapping[int, Mapping[str, np.ndarray]],
) -> Tuple[List[dict], dict]:
    cal = full["calendar"]
    n_days = int(full["n_days"])
    spy_nav = np.asarray(full["spy_nav"], dtype=float)

    cal_map = {d: i for i, d in enumerate(cal)}
    raw_dates = {}
    idx_maps = {}
    raw_items: List[Tuple[int, str]] = []
    for code, bf in pit5_baskets.items():
        idxs = extract_entry_indices(bf["states"], int(bf["first_i"]), "enter_lamp")
        raw_dates[code] = [cal[i] for i in idxs]
        idx_maps[code] = cal_map
        for i in idxs:
            raw_items.append((i, code))

    dedup20 = {c: set(v) for c, v in deoverlap_symbol_events(raw_dates, idx_maps, 20).items()}
    dedup60 = {c: set(v) for c, v in deoverlap_symbol_events(raw_dates, idx_maps, 60).items()}

    raw_items.sort(key=lambda item: (item[0], item[1]))
    ledger: List[dict] = []
    taus = list(range(-20, 61))
    rel_paths: List[List[Optional[float]]] = []

    for idx, code in raw_items:
        bf = pit5_baskets[code]
        d_str = cal[idx]
        b_nav = np.asarray(bf["b_nav"], dtype=float)
        ledger.append(
            {
                "date": d_str,
                "basket": code,
                "idx": int(idx),
                "crowd": float(bf["crowd"][idx]),
                "state_code": bf["states"][idx],
                "state_zh": STATE_ZH.get(bf["states"][idx], bf["states"][idx]),
                "kept_h20": d_str in dedup20.get(code, set()),
                "kept_h60": d_str in dedup60.get(code, set()),
                "excess_20": _opt_float(fwd_excess[20][code][idx]),
                "excess_60": _opt_float(fwd_excess[60][code][idx]),
                "mdd_20": _opt_float(fwd_mdd[20][code][idx]),
                "mdd_60": _opt_float(fwd_mdd[60][code][idx]),
                "ret_20": _opt_float(fwd_ret[20][code][idx]),
                "ret_60": _opt_float(fwd_ret[60][code][idx]),
            }
        )
        row_p: List[Optional[float]] = []
        for tau in taus:
            j = idx + tau
            if 0 <= j < n_days and b_nav[idx] > 0 and spy_nav[idx] > 0:
                val = (b_nav[j] / b_nav[idx] - 1.0) - (spy_nav[j] / spy_nav[idx] - 1.0)
                row_p.append(float(val))
            else:
                row_p.append(None)
        rel_paths.append(row_p)

    mean_p: List[Optional[float]] = []
    p25_p: List[Optional[float]] = []
    p75_p: List[Optional[float]] = []
    n_p: List[int] = []
    for col_idx in range(len(taus)):
        col_vals = [rp[col_idx] for rp in rel_paths if rp[col_idx] is not None]
        n_p.append(len(col_vals))
        if col_vals:
            arr = np.asarray(col_vals, dtype=float)
            mean_p.append(float(np.mean(arr)))
            p25_p.append(float(np.percentile(arr, 25)))
            p75_p.append(float(np.percentile(arr, 75)))
        else:
            mean_p.append(None)
            p25_p.append(None)
            p75_p.append(None)

    event_path = {
        "taus": taus,
        "mean": mean_p,
        "p25": p25_p,
        "p75": p75_p,
        "n_valid": n_p,
    }
    return ledger, event_path


def _yearly_returns(equity: np.ndarray, start_idx: int, calendar: Sequence[str]) -> Dict[str, Optional[float]]:
    years = sorted({d[:4] for d in calendar[start_idx:]})
    out: Dict[str, Optional[float]] = {}
    for yr in years:
        idxs = [i for i in range(start_idx, len(calendar)) if calendar[i].startswith(yr)]
        if not idxs:
            out[yr] = None
            continue
        i_end = idxs[-1]
        i_prev = idxs[0] - 1
        if i_prev < start_idx:
            i_prev = idxs[0]
        if i_end <= i_prev or equity[i_prev] <= 0.0:
            out[yr] = None
            continue
        out[yr] = float(equity[i_end] / equity[i_prev] - 1.0)
    return out


def _worst_rolling_6m_vs_bh(
    eq_strat: np.ndarray,
    eq_bh: np.ndarray,
    start_idx: int,
    calendar: Sequence[str],
    window: int = 126,
) -> dict:
    n = len(eq_strat)
    if start_idx + window >= n:
        return {"min_rel_diff": None, "start_date": None, "end_date": None}
    best_diff: Optional[float] = None
    best_t = start_idx
    for t in range(start_idx, n - window):
        r_s = float(eq_strat[t + window] / eq_strat[t] - 1.0)
        r_b = float(eq_bh[t + window] / eq_bh[t] - 1.0)
        diff = r_s - r_b
        if best_diff is None or diff < best_diff:
            best_diff = diff
            best_t = t
    return {
        "min_rel_diff": best_diff,
        "start_date": calendar[best_t],
        "end_date": calendar[best_t + window],
    }


def _downsample_chart_indices(start_idx: int, n_days: int, step: int = 4) -> List[int]:
    idxs = list(range(start_idx, n_days, step))
    if idxs[-1] != n_days - 1:
        idxs.append(n_days - 1)
    return idxs


def _extract_chart_curve(sim: Mapping[str, Any], idxs: Sequence[int]) -> dict:
    eq = np.asarray(sim["equity"], dtype=float)
    start_idx = int(sim["start_idx"])
    run_max = np.maximum.accumulate(eq[start_idx:])
    dd_full = np.full(len(eq), np.nan, dtype=float)
    dd_full[start_idx:] = eq[start_idx:] / run_max - 1.0
    return {
        "eq": [round(float(eq[i]), 4) for i in idxs],
        "dd": [round(float(dd_full[i]), 4) for i in idxs],
    }


def build_ablation_scores(bf: Mapping[str, Any]) -> Dict[str, np.ndarray]:
    """Synthesize the 8 Track 3 ablation score variants from `compute_crowding_full` output."""
    sub = bf["sub_raw"]
    raw_ng = (
        0.5 * (sub["mom"] + sub["exvol_ug"])
        + 0.5 * (sub["dvshare"] + sub["turn"])
        + sub["val"]
    ) / 3.0
    ema_ng = ema_joint_valid(raw_ng, ~np.isnan(raw_ng), POST_EMA_SPAN)

    raw_v5 = (
        0.5 * (sub["mom"] + sub["exvol"])
        + 0.5 * (sub["dvshare"] + sub["turn"])
        + sub["val500"]
    ) / 3.0
    ema_v5 = ema_joint_valid(raw_v5, ~np.isnan(raw_v5), POST_EMA_SPAN)

    return {
        "V22": np.asarray(bf["crowd"], dtype=float),
        "NO_EMA": np.asarray(bf["crowd_raw"], dtype=float),
        "NO_GATE": ema_ng,
        "VAL500": ema_v5,
        "V1": np.asarray(bf["crowd_v1"], dtype=float),
        "D_RET": np.asarray(bf["d_ret"], dtype=float),
        "D_VOL": np.asarray(bf["d_vol"], dtype=float),
        "D_VAL": np.asarray(bf["d_val"], dtype=float),
    }


def _episode_durations(states: Sequence[str], start_idx: int) -> List[int]:
    durations: List[int] = []
    cur = 0
    for i in range(start_idx, len(states)):
        st = states[i]
        if not st:
            continue
        if st in {"WARM", "CROWDED"}:
            cur += 1
        elif cur > 0:
            durations.append(cur)
            cur = 0
    if cur > 0:
        durations.append(cur)
    return durations


def _spearman_safe(x: np.ndarray, y: np.ndarray) -> Optional[float]:
    mask = np.isfinite(x) & np.isfinite(y)
    if int(np.sum(mask)) < 3:
        return None
    xv = x[mask]
    yv = y[mask]
    if float(np.std(xv)) <= 1e-12 or float(np.std(yv)) <= 1e-12:
        return 0.0
    res = spearmanr(xv, yv)
    val = float(res.statistic)
    return val if math.isfinite(val) else None


def _compute_ablation(
    pit5_baskets: Mapping[str, Mapping[str, Any]],
    fwd_excess: Mapping[int, Mapping[str, np.ndarray]],
    fwd_mdd: Mapping[int, Mapping[str, np.ndarray]],
    calendar: Sequence[str],
) -> Tuple[Dict[str, dict], Dict[str, dict]]:
    variants = ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL")
    ab_scores = {c: build_ablation_scores(bf) for c, bf in pit5_baskets.items()}
    common_masks: Dict[str, np.ndarray] = {}
    common_starts: Dict[str, dict] = {}
    n_cal = len(calendar)
    for code in pit5_baskets:
        mask = np.ones(n_cal, dtype=bool)
        for v in variants:
            mask &= np.isfinite(ab_scores[code][v])
        if not np.any(mask):
            raise ValueError(f"Empty common ablation intersection mask for basket {code}")
        common_masks[code] = mask
        cs_idx = int(np.flatnonzero(mask)[0])
        common_starts[code] = {"idx": int(cs_idx), "date": calendar[cs_idx]}

    out: Dict[str, dict] = {}

    for var in variants:
        sp_lists: Dict[str, List[float]] = {"x20": [], "x60": [], "mdd20": [], "mdd60": []}
        ann_cross_list: List[float] = []
        tot_hyst_entries = 0
        ep_durations: List[int] = []
        bear5_days = 0
        bear5_entries = 0
        bear20_days = 0
        bear20_entries = 0

        exit_sleeves: Dict[str, dict] = {}
        half_sleeves: Dict[str, dict] = {}

        for code, bf in pit5_baskets.items():
            c_mask = common_masks[code]
            sig = np.where(c_mask, ab_scores[code][var], np.nan)
            start_v = int(common_starts[code]["idx"])
            valid_idx = np.flatnonzero(c_mask)
            states, _, entries = run_hysteresis_states(sig, bf["dd_gate"], bf["d_vol"], start_v)

            for key, y_arr in (
                ("x20", fwd_excess[20][code]),
                ("x60", fwd_excess[60][code]),
                ("mdd20", fwd_mdd[20][code]),
                ("mdd60", fwd_mdd[60][code]),
            ):
                sp = _spearman_safe(sig, y_arr)
                if sp is not None:
                    sp_lists[key].append(sp)

            # Raw >= 8.0 upward crossings (from < 8.0 or start)
            n_cross8 = 0
            prev_ge8 = False
            for i in valid_idx:
                ge8 = float(sig[i]) >= 8.0
                if ge8 and not prev_ge8:
                    n_cross8 += 1
                prev_ge8 = ge8
            ann_cross_list.append(float(n_cross8 * 252.0 / len(valid_idx)))

            tot_hyst_entries += len(entries)
            ep_durations.extend(_episode_durations(states, start_v))

            dd60 = np.asarray(bf["dd60"], dtype=float)
            entry_set = set(entries)
            for i in valid_idx:
                d_val = float(dd60[i]) if math.isfinite(float(dd60[i])) else 0.0
                ge8 = float(sig[i]) >= 8.0
                if d_val > 0.05:
                    if ge8:
                        bear5_days += 1
                    if i in entry_set:
                        bear5_entries += 1
                if d_val >= 0.20:
                    if ge8:
                        bear20_days += 1
                    if i in entry_set:
                        bear20_entries += 1

            ret_m = np.asarray(bf["b_ret"], dtype=float)[None, :]
            on_m = np.asarray(bf["b_on"], dtype=float)[None, :]
            exit_sleeves[code] = simulate_portfolio(
                ret_m, on_m, build_strategy_targets("EXIT_LAMP", states, start_v),
                start_idx=start_v, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04,
            )
            half_sleeves[code] = simulate_portfolio(
                ret_m, on_m, build_strategy_targets("HALF_LAMP", states, start_v),
                start_idx=start_v, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04,
            )

        exit_comp = equal_sleeve_composite(exit_sleeves, cash_rate_annual=0.04)["metrics"]
        half_comp = equal_sleeve_composite(half_sleeves, cash_rate_annual=0.04)["metrics"]

        out[var] = {
            "mean_spearman": {
                k: float(np.mean(v)) if v else None for k, v in sp_lists.items()
            },
            "ann_cross_ge8": float(np.mean(ann_cross_list)) if ann_cross_list else 0.0,
            "n_hyst_entries": int(tot_hyst_entries),
            "mean_episode_days": float(np.mean(ep_durations)) if ep_durations else 0.0,
            "bear_dd_gt5_days_ge8": int(bear5_days),
            "bear_dd_gt5_new_lamps": int(bear5_entries),
            "bear_dd_ge20_days_ge8": int(bear20_days),
            "bear_dd_ge20_new_lamps": int(bear20_entries),
            "exit_lamp": exit_comp,
            "half_lamp": half_comp,
        }

    return out, common_starts


def _fmt_p(val: Optional[float]) -> str:
    return f"{val:.3f}" if val is not None else "N/A"


def _judge_role_verdicts(
    c_map: Mapping[str, dict],
    pit5_comp: Mapping[str, dict],
    placebo_map: Mapping[str, dict],
) -> Dict[str, dict]:
    # 1. thermometer
    c3, c4 = c_map["C3"], c_map["C4"]
    if c3["verdict"] == "支持" or c4["verdict"] == "支持":
        therm_v = "支持"
    elif c3["verdict"] == "反驳" and c4["verdict"] == "反驳":
        therm_v = "反驳"
    else:
        therm_v = "证据不足"

    # 2. low_split
    low_list = [c_map[f"C{k}"]["verdict"] for k in range(5, 9)]
    if any(v == "支持" for v in low_list):
        low_v = "支持"
    elif all(v == "反驳" for v in low_list):
        low_v = "反驳"
    else:
        low_v = "证据不足"

    # 3. hard_timing (EXIT_LAMP vs BH on PIT_CORE_5, t1open, 10bp, cash=4.0%)
    bh_m = pit5_comp["BH"]["metrics"]
    ex_m = pit5_comp["EXIT_LAMP"]["metrics"]
    ex_pl = placebo_map["EXIT_LAMP"]
    if (
        ex_m["sharpe"] > bh_m["sharpe"]
        and ex_m["max_dd"] > bh_m["max_dd"]
        and ex_pl["p_sharpe_hi"] is not None
        and ex_pl["p_sharpe_hi"] < 0.10
    ):
        hard_v = "支持"
    elif ex_m["cagr"] < bh_m["cagr"] - 0.02 and ex_m["sharpe"] <= bh_m["sharpe"]:
        hard_v = "反驳"
    else:
        hard_v = "证据不足"

    # 4. partial_harvest (HALF_LAMP vs BH on PIT_CORE_5, t1open, 10bp, cash=4.0%)
    hf_m = pit5_comp["HALF_LAMP"]["metrics"]
    hf_pl = placebo_map["HALF_LAMP"]
    if (
        hf_m["max_dd"] > bh_m["max_dd"]
        and hf_pl["p_mdd_hi"] is not None
        and hf_pl["p_mdd_hi"] < 0.10
        and hf_m["calmar"] > bh_m["calmar"]
    ):
        part_v = "支持"
    elif hf_m["calmar"] < bh_m["calmar"] and hf_m["max_dd"] <= bh_m["max_dd"]:
        part_v = "反驳"
    else:
        part_v = "证据不足"

    return {
        "thermometer": {
            "name": "情绪 / 尾部风险温度计",
            "verdict": therm_v,
            "rule_summary": "C3 或 C4 任一支持 → 支持；两者皆反驳 → 反驳；否则证据不足",
            "key_evidence": (
                f"C3(20日最大回撤)={c3['beta']:+.2%} (p_BH={_fmt_p(c3['p_bh'])}, 安慰剂p={_fmt_p(c3['p_placebo_2s'])}, {c3['verdict']}); "
                f"C4(60日最大回撤)={c4['beta']:+.2%} (p_BH={_fmt_p(c4['p_bh'])}, 安慰剂p={_fmt_p(c4['p_placebo_2s'])}, {c4['verdict']})"
                if c3["beta"] is not None and c4["beta"] is not None
                else "样本不足"
            ),
        },
        "low_split": {
            "name": "低位放量回调 vs 缩量冷清区分",
            "verdict": low_v,
            "rule_summary": "C5..C8 任一支持 → 支持；全部反驳 → 反驳；否则证据不足",
            "key_evidence": "；".join(
                f"{c_map[f'C{k}']['id']}:{c_map[f'C{k}']['verdict']}"
                + (
                    f"(差={c_map[f'C{k}']['beta']:+.2%}, MDE={c_map[f'C{k}']['mde80']:.2%})"
                    if c_map[f"C{k}"]["beta"] is not None and c_map[f"C{k}"]["mde80"] is not None
                    else ""
                )
                for k in range(5, 9)
            ),
        },
        "hard_timing": {
            "name": "单因子机械清仓择时器 (亮灯全退现金)",
            "verdict": hard_v,
            "rule_summary": "亮灯全退在 Sharpe 与最大回撤双优且安慰剂 p<0.10 → 支持；年化落后超2pp且Sharpe不优 → 反驳",
            "key_evidence": (
                f"亮灯全退 CAGR={ex_m['cagr']:.2%} vs 基准={bh_m['cagr']:.2%}, "
                f"Sharpe={ex_m['sharpe']:.2f} vs {bh_m['sharpe']:.2f} (安慰剂p={_fmt_p(ex_pl['p_sharpe_hi'])}), "
                f"最大回撤={ex_m['max_dd']:.2%} vs {bh_m['max_dd']:.2%}"
            ),
        },
        "partial_harvest": {
            "name": "偏热减半收割风控叠加 (亮灯减半)",
            "verdict": part_v,
            "rule_summary": "亮灯减半回撤变浅(安慰剂p<0.10)且 Calmar 优于基准 → 支持；Calmar更低且回撤未减 → 反驳",
            "key_evidence": (
                f"亮灯减半 CAGR={hf_m['cagr']:.2%} vs 基准={bh_m['cagr']:.2%}, "
                f"Calmar={hf_m['calmar']:.2f} vs {bh_m['calmar']:.2f}, "
                f"最大回撤={hf_m['max_dd']:.2%} vs {bh_m['max_dd']:.2%} (安慰剂p={_fmt_p(hf_pl['p_mdd_hi'])})"
            ),
        },
    }


def _compute_perturbations(
    pit5_baskets: Mapping[str, Mapping[str, Any]],
    fwd_excess: Mapping[int, Mapping[str, np.ndarray]],
    fwd_mdd: Mapping[int, Mapping[str, np.ndarray]],
    base_c_tests: Sequence[dict],
    base_comp: Mapping[str, dict],
    base_placebo: Mapping[str, dict],
    base_roles: Mapping[str, dict],
) -> dict:
    hot_specs = [
        ("minus_05", "整体下移 -0.5 (7.5/7.0, 8.5/8.0)", 7.5, 7.0, 8.5, 8.0),
        ("baseline", "基准阈值 (8.0/7.5, 9.0/8.5)", 8.0, 7.5, 9.0, 8.5),
        ("plus_05", "整体上移 +0.5 (8.5/8.0, 9.5/9.0)", 8.5, 8.0, 9.5, 9.0),
    ]
    hot_out: Dict[str, dict] = {}
    c14_specs = CONFIRMATORY_SPECS[:4]
    c58_specs = CONFIRMATORY_SPECS[4:]

    for key, label, wi, wo, ci, co in hot_specs:
        if key == "baseline":
            c_sub = {item["id"]: item for item in base_c_tests if item["id"] in {"C1", "C2", "C3", "C4"}}
            hot_out[key] = {
                "label": label,
                "c_tests": c_sub,
                "exit_lamp": base_comp["EXIT_LAMP"]["metrics"],
                "half_lamp": base_comp["HALF_LAMP"]["metrics"],
                "bh": base_comp["BH"]["metrics"],
                "placebo": {
                    "EXIT_LAMP": base_placebo["EXIT_LAMP"],
                    "HALF_LAMP": base_placebo["HALF_LAMP"],
                },
                "roles": {
                    k: base_roles[k]["verdict"]
                    for k in ("thermometer", "hard_timing", "partial_harvest")
                },
            }
            continue

        mod_baskets: Dict[str, dict] = {}
        sleeves_by_rule: Dict[str, Dict[str, dict]] = {"BH": {}, "EXIT_LAMP": {}, "HALF_LAMP": {}}
        for code, bf in pit5_baskets.items():
            st, _, _ = run_hysteresis_states(
                bf["crowd"], bf["dd_gate"], bf["d_vol"], int(bf["first_i"]),
                warm_in=wi, warm_out=wo, crowd_in=ci, crowd_out=co,
            )
            mod_baskets[code] = {**bf, "states": st}
            ret_m = np.asarray(bf["b_ret"], dtype=float)[None, :]
            on_m = np.asarray(bf["b_on"], dtype=float)[None, :]
            start_v = int(bf["first_i"])
            for r in ("BH", "EXIT_LAMP", "HALF_LAMP"):
                sleeves_by_rule[r][code] = simulate_portfolio(
                    ret_m, on_m, build_strategy_targets(r, st, start_v),
                    start_idx=start_v, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04,
                )

        all_8 = _run_confirmatory_battery(mod_baskets, fwd_excess, fwd_mdd, CONFIRMATORY_SPECS)
        c_all_map = {item["id"]: item for item in all_8}
        c_sub = {item["id"]: item for item in all_8 if item["id"] in {"C1", "C2", "C3", "C4"}}
        comp_sub = {r: equal_sleeve_composite(sleeves_by_rule[r], 0.04) for r in ("BH", "EXIT_LAMP", "HALF_LAMP")}
        pl_sub = strategy_placebo_test(
            mod_baskets, comp_sub, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, guard=25,
            rules=("EXIT_LAMP", "HALF_LAMP"),
        )
        roles_sub = _judge_role_verdicts(c_all_map, comp_sub, pl_sub)
        hot_out[key] = {
            "label": label,
            "c_tests": c_sub,
            "exit_lamp": comp_sub["EXIT_LAMP"]["metrics"],
            "half_lamp": comp_sub["HALF_LAMP"]["metrics"],
            "bh": comp_sub["BH"]["metrics"],
            "placebo": {"EXIT_LAMP": pl_sub["EXIT_LAMP"], "HALF_LAMP": pl_sub["HALF_LAMP"]},
            "roles": {
                k: roles_sub[k]["verdict"]
                for k in ("thermometer", "hard_timing", "partial_harvest")
            },
        }

    low_specs = [
        ("tight_05", "收窄 ±0.5 (6.5 / 4.5)", 6.5, 4.5),
        ("baseline", "基准切点 (7.0 / 4.0)", 7.0, 4.0),
        ("wide_05", "放宽 ±0.5 (7.5 / 3.5)", 7.5, 3.5),
    ]
    low_out: Dict[str, dict] = {}
    for key, label, vhi, vlo in low_specs:
        if key == "baseline":
            c_sub = {item["id"]: item for item in base_c_tests if item["id"] in {"C5", "C6", "C7", "C8"}}
            low_out[key] = {
                "label": label,
                "c_tests": c_sub,
                "low_split": base_roles["low_split"]["verdict"],
            }
            continue
        mod_baskets = {}
        for code, bf in pit5_baskets.items():
            st, _, _ = run_hysteresis_states(
                bf["crowd"], bf["dd_gate"], bf["d_vol"], int(bf["first_i"]),
                vol_hi=vhi, vol_lo=vlo,
            )
            mod_baskets[code] = {**bf, "states": st}
        all_8_low = _run_confirmatory_battery(mod_baskets, fwd_excess, fwd_mdd, CONFIRMATORY_SPECS)
        c_sub = {item["id"]: item for item in all_8_low if item["id"] in {"C5", "C6", "C7", "C8"}}
        low_list = [c_sub[f"C{k}"]["verdict"] for k in range(5, 9)]
        if any(v == "支持" for v in low_list):
            lv = "支持"
        elif all(v == "反驳" for v in low_list):
            lv = "反驳"
        else:
            lv = "证据不足"
        low_out[key] = {"label": label, "c_tests": c_sub, "low_split": lv}

    return {"hot_thresholds": hot_out, "low_vol_split": low_out}


def _fpct(val: Optional[float], digits: int = 2, signed: bool = False) -> str:
    if val is None:
        return "—"
    fmt = f"{{:{'+' if signed else ''}.{digits}%}}"
    return fmt.format(float(val))


def _fnum(val: Optional[float], digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{float(val):.{digits}f}"


def _build_decision_card(
    verdicts: Mapping[str, dict],
    c_map: Mapping[str, dict],
    left_tail: Mapping[str, dict],
    pit5_comp_4: Mapping[str, dict],
    pit5_comp_0: Mapping[str, dict],
    worst_6m: Mapping[str, dict],
    ablation: Mapping[str, dict],
    perturbations: Mapping[str, dict],
    as_of: str,
) -> dict:
    """Synthesize the 5-column decision card 100% dynamically from backtest results."""
    bh4 = pit5_comp_4["BH"]["metrics"]
    ex4 = pit5_comp_4["EXIT_LAMP"]["metrics"]
    hf4 = pit5_comp_4["HALF_LAMP"]["metrics"]
    tr4 = pit5_comp_4["TRIM_WAIT_LOW"]["metrics"]
    hf0 = pit5_comp_0["HALF_LAMP"]["metrics"]
    bh0 = pit5_comp_0["BH"]["metrics"]

    v_th = verdicts["thermometer"]["verdict"]
    v_ls = verdicts["low_split"]["verdict"]
    v_ht = verdicts["hard_timing"]["verdict"]
    v_ph = verdicts["partial_harvest"]["verdict"]

    one_liner = (
        f"主池(5大PIT核心篮子，T+1开盘)预注册裁决：温度计「{v_th}」、偏热减半「{v_ph}」、"
        f"清仓择时「{v_ht}」、低位三态拆分「{v_ls}」。"
    )

    c1, c2, c3, c4, c5 = c_map["C1"], c_map["C2"], c_map["C3"], c_map["C4"], c_map["C5"]
    lt20 = left_tail["mdd15_20"]
    lt60 = left_tail["mdd15_60"]
    w6_ex = worst_6m["EXIT_LAMP"]
    w6_hf = worst_6m["HALF_LAMP"]
    confidence_evidence = (
        f"样本期 {bh4['n_days']} 交易日；C3(20日最大回撤)={_fpct(c3['beta'], 2, True)} "
        f"(p_BH={_fmt_p(c3['p_bh'])}, 单篮安慰剂p={_fmt_p(c3['p_placebo_2s'])}, 同步安慰剂p={_fmt_p(c3.get('p_placebo_sync_2s'))})，"
        f"C4(60日最大回撤)={_fpct(c4['beta'], 2, True)} "
        f"(p_BH={_fmt_p(c4['p_bh'])}, 单篮安慰剂p={_fmt_p(c4['p_placebo_2s'])}, 同步安慰剂p={_fmt_p(c4.get('p_placebo_sync_2s'))})；"
        f"左尾崩盘(MDD<=-15%)抬升 20日{_fpct(lt20['beta'], 1, True)}(p={_fmt_p(lt20['p_val'])}) / "
        f"60日{_fpct(lt60['beta'], 1, True)}(p={_fmt_p(lt60['p_val'])})；"
        f"主池等权袖套(4%现金) 买入持有 CAGR={_fpct(bh4['cagr'])}/回撤={_fpct(bh4['max_dd'])}/Calmar={_fnum(bh4['calmar'])}，"
        f"亮灯减半 CAGR={_fpct(hf4['cagr'])}/回撤={_fpct(hf4['max_dd'])}/Calmar={_fnum(hf4['calmar'])}，"
        f"(0%零息口径下减半 Calmar={_fnum(hf0['calmar'])} vs 基准={_fnum(bh0['calmar'])})；"
        f"最差半年跑输：清仓 {_fpct(w6_ex['min_rel_diff'], 2, True)} ({w6_ex['start_date'] or '—'}~{w6_ex['end_date'] or '—'})，"
        f"减半 {_fpct(w6_hf['min_rel_diff'], 2, True)} ({w6_hf['start_date'] or '—'}~{w6_hf['end_date'] or '—'})。"
    )

    actions: List[str] = []
    if v_th == "支持":
        actions.append("把亮灯(偏热黄灯/拥挤红灯)作为尾部回撤风险预警温度计，提示避免在拥挤高分期加杠杆或追高。")
    else:
        actions.append("亮灯作为回撤温度计尚未达到预注册双重显著门槛，暂不作为硬风控依据，仅作背景参考。")
    if v_ht == "反驳":
        actions.append("禁止将拥挤度当作单因子清仓信号（亮灯全退现金会严重踏空，年化落后且风险调整收益未占优）。")
    elif v_ht == "支持":
        actions.append("单因子亮灯全退现金在回测期内显著改善了夏普与回撤，可结合结构趋势二次核查后谨慎使用。")
    else:
        actions.append("单因子亮灯清仓证据不足，不建议单独触发全仓清盘。")
    if v_ph == "支持":
        actions.append(
            f"支持用「亮灯减半」(CAGR={_fpct(hf4['cagr'])}, 最大回撤={_fpct(hf4['max_dd'])}) 或"
            f"「亮灯减半·低位接回」(CAGR={_fpct(tr4['cagr'])}, 最大回撤={_fpct(tr4['max_dd'])}) 作仓位节流叠加，而非清零。"
        )
    else:
        actions.append("偏热减半对 Calmar 或回撤改善未过预注册门控，仓位调节仍需结合景气与技术面共振判断。")
    if v_ls == "证据不足":
        actions.append("低位「放量回调 vs 缩量冷清」当前样本太少(MDE偏宽)，暂不做自动抄底或排雷分叉动作，继续积累实盘观测。")
    elif v_ls == "支持":
        sup_ls = [c_map[f"C{k}"] for k in range(5, 9) if c_map[f"C{k}"]["verdict"] == "支持"]
        ls_dirs: List[str] = []
        for item in sup_ls:
            b_val = item.get("beta")
            if b_val is None:
                continue
            kind_txt = "超额" if item["id"] in {"C5", "C6"} else "回撤"
            cmp_txt = "好于" if b_val > 0 else "弱于/深于"
            ls_dirs.append(f"{item['id']}({kind_txt}{cmp_txt}缩量冷清 {_fpct(b_val, 2, True)})")
        actions.append(
            f"低位三态拆分达到显著差异（{'；'.join(ls_dirs)}），可按对应显著方向调节低位执行。"
            if ls_dirs
            else "低位三态拆分在主池达到显著差异，可按对应显著子项方向调整低位执行。"
        )
    else:
        actions.append("低位放量回调与缩量冷清前瞻表现无实质差异，暂不对其做差异化执行。")

    hot_roles = {
        k: f"{v['roles']['thermometer']}/{v['roles']['hard_timing']}/{v['roles']['partial_harvest']}"
        for k, v in perturbations["hot_thresholds"].items()
    }
    ab_v1 = ablation["V1"]["half_lamp"]
    ab_v22 = ablation["V22"]["half_lamp"]
    invalidation = (
        f"1) 本次全部检验在样本窗口（截至 {as_of}，共 {pit5_comp_4['BH']['metrics']['n_days']} 交易日）内完成，若市场切入长熊市或高利率滞胀，先验关系可能偏移；"
        f"2) 高温门限 ±0.5 微扰下「温度计/清仓/减半」裁决分别为 {hot_roles['minus_05']} / {hot_roles['baseline']} / {hot_roles['plus_05']}，若未来新样本导致跨阈值翻转须重评；"
        f"3) V2.2 vs V1 减半策略年化 {_fpct(ab_v22['cagr'])} vs {_fpct(ab_v1['cagr'])}、最大回撤 {_fpct(ab_v22['max_dd'])} vs {_fpct(ab_v1['max_dd'])}，若未来回撤门控在深V市失灵需复检。"
    )

    prior_vs_posterior = [
        {
            "prior_id": "prior_a",
            "prior_text": SEALED_PRIORS[0]["text"],
            "posterior": (
                f"裁决「{v_th}」：亮灯后 20日/60日超额收益 beta={_fpct(c1['beta'], 2, True)}/{_fpct(c2['beta'], 2, True)}"
                f"(p_BH={_fmt_p(c1['p_bh'])}/{_fmt_p(c2['p_bh'])})，"
                f"最大回撤 beta={_fpct(c3['beta'], 2, True)}/{_fpct(c4['beta'], 2, True)}(p_BH={_fmt_p(c3['p_bh'])}/{_fmt_p(c4['p_bh'])}, "
                f"单篮安慰剂p={_fmt_p(c3['p_placebo_2s'])}/{_fmt_p(c4['p_placebo_2s'])}, "
                f"同步安慰剂p={_fmt_p(c3.get('p_placebo_sync_2s'))}/{_fmt_p(c4.get('p_placebo_sync_2s'))})，"
                f"左尾(MDD<=-15%)抬升 {_fpct(lt20['beta'], 1, True)}(20日)/{_fpct(lt60['beta'], 1, True)}(60日)。"
            ),
        },
        {
            "prior_id": "prior_b",
            "prior_text": SEALED_PRIORS[1]["text"],
            "posterior": (
                f"清仓择时「{v_ht}」（亮灯全退 CAGR={_fpct(ex4['cagr'])} vs 基准={_fpct(bh4['cagr'])}, "
                f"Sharpe={_fnum(ex4['sharpe'])} vs {_fnum(bh4['sharpe'])}）；"
                f"偏热减半「{v_ph}」（亮灯减半 CAGR={_fpct(hf4['cagr'])}, 回撤={_fpct(hf4['max_dd'])}, Calmar={_fnum(hf4['calmar'])}）。"
            ),
        },
        {
            "prior_id": "prior_c",
            "prior_text": SEALED_PRIORS[2]["text"],
            "posterior": (
                f"低位三态拆分「{v_ls}」：C5..C8 均未过双重门控或落入可忽略带，"
                f"其中 C5(20日超额)={_fpct(c5['beta'], 2, True)}(MDE={_fpct(c5['mde80'])}, n_comp={c5['n_comp']})，"
                f"符合低样本功效约束预期。"
                if v_ls == "证据不足" and c5["beta"] is not None
                else f"低位三态拆分裁决「{v_ls}」：{verdicts['low_split']['key_evidence']}。"
            ),
        },
    ]

    return {
        "one_liner": one_liner,
        "confidence_and_evidence": confidence_evidence,
        "action_for_boss": " ".join(actions),
        "invalidation_conditions": invalidation,
        "prior_vs_posterior": prior_vs_posterior,
    }


def run_backtest(
    full: Mapping[str, Any],
    code_version: str = "unknown",
    db_fingerprint: Optional[dict] = None,
) -> Tuple[dict, dict]:
    """Execute full 3-track backtest over `compute_crowding_full` output."""
    if full.get("strict_pit_disclosures") is not True:
        raise ValueError("Backtest requires strict_pit_disclosures=True on compute_crowding_full")
    cal = full["calendar"]
    n_days = int(full["n_days"])
    spy_ret = np.asarray(full["spy_ret"], dtype=float)
    spy_on = np.asarray(full["spy_on"], dtype=float)
    all_baskets = full["baskets"]
    for c in POOLS["PIT_CORE_5"]:
        bf_c = all_baskets[c]
        if bf_c.get("has_pre2026_pit_holdings") is not True:
            raise ValueError(f"PIT_CORE_5 basket {c} must have has_pre2026_pit_holdings=True")
        fdd = bf_c.get("first_disclosure_date")
        first_valid_d = cal[int(bf_c["first_i"])]
        if not fdd or fdd > first_valid_d:
            raise ValueError(
                f"PIT_CORE_5 basket {c} failed strict disclosure eligibility: "
                f"first_disclosure_date={fdd}, valid_start={first_valid_d}"
            )
    pit5_baskets = {c: all_baskets[c] for c in POOLS["PIT_CORE_5"]}

    data_export = build_export_data(full)
    data_sha256 = hashlib.sha256(serialize_json_bytes(data_export)).hexdigest()

    # Precompute forward metrics for all baskets x 3 entries x 4 horizons
    fwd_ret_by_entry: Dict[str, Dict[int, Dict[str, np.ndarray]]] = {}
    fwd_mdd_by_entry: Dict[str, Dict[int, Dict[str, np.ndarray]]] = {}
    fwd_excess_by_entry: Dict[str, Dict[int, Dict[str, np.ndarray]]] = {}
    spy_fwd_by_entry: Dict[str, Dict[int, np.ndarray]] = {}

    for entry in ENTRY_GRID:
        fwd_ret_by_entry[entry] = {}
        fwd_mdd_by_entry[entry] = {}
        fwd_excess_by_entry[entry] = {}
        spy_fwd_by_entry[entry] = {}
        for h in HORIZONS_STATE:
            spy_r_h, _ = forward_metrics(spy_ret, spy_on, horizon=h, entry=entry)
            spy_fwd_by_entry[entry][h] = spy_r_h
            fwd_ret_by_entry[entry][h] = {}
            fwd_mdd_by_entry[entry][h] = {}
            fwd_excess_by_entry[entry][h] = {}
            for code, bf in all_baskets.items():
                fr, fm = forward_metrics(
                    np.asarray(bf["b_ret"], dtype=float),
                    np.asarray(bf["b_on"], dtype=float),
                    horizon=h,
                    entry=entry,
                )
                fwd_ret_by_entry[entry][h][code] = fr
                fwd_mdd_by_entry[entry][h][code] = fm
                fwd_excess_by_entry[entry][h][code] = fr - spy_r_h

    # Track 1: confirmatory tests on PIT_CORE_5 (primary t1open)
    c_tests = _run_confirmatory_battery(
        pit5_baskets, fwd_excess_by_entry["t1open"], fwd_mdd_by_entry["t1open"], CONFIRMATORY_SPECS,
    )
    c_map = {item["id"]: item for item in c_tests}

    # Left-tail crash probability P(MDD <= -15%) panel tests (H=20, H=60)
    left_tail: Dict[str, dict] = {}
    states_pit5 = {c: pit5_baskets[c]["states"] for c in pit5_baskets}
    d_hot_pit5 = _group_hot_vs_rest(states_pit5)
    for h in (20, 60):
        y_tail = {
            c: np.where(np.isfinite(fwd_mdd_by_entry["t1open"][h][c]), (fwd_mdd_by_entry["t1open"][h][c] <= -0.15).astype(float), np.nan)
            for c in pit5_baskets
        }
        eff_t = panel_effect(d_hot_pit5, y_tail, horizon=h)
        p2, pneg, kp = panel_placebo_test(eff_t["beta"], pit5_baskets, _group_hot_vs_rest, y_tail, horizon=h)
        sync_lt = panel_placebo_sync_test(pit5_baskets, "hot_vs_rest", y_tail, horizon=h)
        left_tail[f"mdd15_{h}"] = {
            "horizon": h,
            "beta": _opt_float(eff_t["beta"]),
            "se": _opt_float(eff_t["se"]),
            "p_val": _opt_float(eff_t["p_val"]),
            "p_placebo_2s": _opt_float(p2),
            "p_placebo_neg": _opt_float(pneg),
            "k_placebo": int(kp),
            "beta_common": _opt_float(sync_lt["beta_common"]),
            "p_placebo_sync_2s": _opt_float(sync_lt["p_placebo_sync_2s"]),
            "k_placebo_sync": int(sync_lt["k_placebo_sync"]),
            "rate_hot": _opt_float(eff_t["mean_d1"]),
            "rate_rest": _opt_float(eff_t["mean_d0"]),
        }

    # Entry sensitivity on C1..C8
    entry_sensitivity: Dict[str, List[dict]] = {}
    for entry in ENTRY_GRID:
        if entry == "t1open":
            entry_sensitivity[entry] = c_tests
        else:
            entry_sensitivity[entry] = _run_confirmatory_battery(
                pit5_baskets, fwd_excess_by_entry[entry], fwd_mdd_by_entry[entry], CONFIRMATORY_SPECS,
            )

    # Multi-horizon state tables across all 4 pools
    state_tables: Dict[str, Dict[str, List[dict]]] = {}
    for pool_name, codes in POOLS.items():
        sub_b = {c: all_baskets[c] for c in codes}
        state_tables[pool_name] = _compute_state_tables(
            sub_b, fwd_ret_by_entry["t1open"], fwd_excess_by_entry["t1open"], fwd_mdd_by_entry["t1open"], HORIZONS_STATE,
        )

    # Episode studies (4 entry kinds x H in (20, 60)), using valid PIT_CORE_5 mean MDD as baseline null
    episodes: Dict[str, Dict[str, dict]] = {}
    baseline_mdd_by_h: Dict[int, float] = {}
    for h in (20, 60):
        vals_mdd_h = [
            float(fwd_mdd_by_entry["t1open"][h][c][i])
            for c, bf in pit5_baskets.items()
            for i in range(n_days)
            if bf["valid"][i] and math.isfinite(float(fwd_mdd_by_entry["t1open"][h][c][i]))
        ]
        baseline_mdd_by_h[h] = float(np.mean(vals_mdd_h)) if vals_mdd_h else 0.0

    for kind in ("enter_lamp", "enter_crowded", "enter_cold", "enter_pullback_highvol"):
        episodes[kind] = {}
        for h in (20, 60):
            base_mdd = baseline_mdd_by_h[h]
            ep_ex = episode_study(pit5_baskets, fwd_excess_by_entry["t1open"][h], cal, horizon=h, kind=kind)
            ep_md = episode_study(pit5_baskets, fwd_mdd_by_entry["t1open"][h], cal, horizon=h, kind=kind, null_mean=base_mdd)
            episodes[kind][str(h)] = {
                "n_raw": ep_ex["n_raw"],
                "n_dedup": ep_ex["n_dedup"],
                "n_dropped_overlap": ep_ex["n_dropped_overlap"],
                "n_scored": ep_ex["n_scored"],
                "n_clusters": ep_ex["n_clusters"],
                "excess_mean_event": _opt_float(ep_ex["mean_event"]),
                "excess_median_event": _opt_float(ep_ex["median_event"]),
                "excess_mean_cluster": _opt_float(ep_ex["mean_cluster"]),
                "excess_t_stat": _opt_float(ep_ex["t_stat"]),
                "excess_p_val": _opt_float(ep_ex["p_val"]),
                "mdd_mean_event": _opt_float(ep_md["mean_event"]),
                "mdd_median_event": _opt_float(ep_md["median_event"]),
                "mdd_mean_cluster": _opt_float(ep_md["mean_cluster"]),
                "mdd_baseline_mean": _opt_float(base_mdd),
                "mdd_diff_mean_cluster": _opt_float(ep_md["diff_mean_cluster"]),
                "mdd_t_stat": _opt_float(ep_md["t_stat"]),
                "mdd_p_val": _opt_float(ep_md["p_val"]),
                "note": ep_ex["note"],
            }

    lamp_ledger, lamp_event_path = _compute_lamp_ledger_and_path(
        pit5_baskets, full, fwd_ret_by_entry["t1open"], fwd_excess_by_entry["t1open"], fwd_mdd_by_entry["t1open"],
    )

    # Forward hygiene drop counts on PIT_CORE_5
    fwd_hygiene: Dict[str, dict] = {}
    for h in (20, 60):
        tot = {"n_valid_signal": 0, "n_scored": 0, "n_dropped_tail": 0, "n_dropped_tail_hot": 0, "n_dropped_nan": 0}
        for c, bf in pit5_baskets.items():
            hot_m = np.array([s in {"WARM", "CROWDED"} for s in bf["states"]], dtype=bool)
            d_cnt = count_forward_drops(bf["valid"], fwd_excess_by_entry["t1open"][h][c], h, "t1open", hot_mask=hot_m)
            for k in tot:
                tot[k] += d_cnt[k]
        fwd_hygiene[f"H{h}_t1open"] = tot

    # Track 2: single baskets + equal-sleeve composites across grid
    single_results: Dict[str, dict] = {c: {} for c in POOLS["ALL_7"]}
    single_sims_store: Dict[Tuple[str, str, str, str, str], dict] = {}

    for code in POOLS["ALL_7"]:
        bf = all_baskets[code]
        start_v = int(bf["first_i"])
        ret_m = np.asarray(bf["b_ret"], dtype=float)[None, :]
        on_m = np.asarray(bf["b_on"], dtype=float)[None, :]
        targets_by_rule = {r: build_strategy_targets(r, bf["states"], start_v) for r in SINGLE_STRATEGIES}

        for entry in ENTRY_GRID:
            single_results[code][entry] = {}
            for cost_bps in COST_GRID_BPS:
                c_key = str(int(cost_bps))
                single_results[code][entry][c_key] = {}
                for cash_lbl, cash_rate in CASH_GRID:
                    single_results[code][entry][c_key][cash_lbl] = {}
                    for rule in SINGLE_STRATEGIES:
                        sim = simulate_portfolio(
                            ret_m, on_m, targets_by_rule[rule],
                            start_idx=start_v, entry=entry, cost_bps=cost_bps, cash_rate_annual=cash_rate,
                        )
                        single_sims_store[(code, entry, c_key, cash_lbl, rule)] = sim
                        single_results[code][entry][c_key][cash_lbl][rule] = {
                            "start_idx": int(sim["start_idx"]),
                            "equity_end": float(sim["equity"][-1]),
                            "metrics": sim["metrics"],
                        }

    composites: Dict[str, dict] = {p: {} for p in POOLS}
    comp_sims_store: Dict[Tuple[str, str, str, str, str], dict] = {}
    for pool_name, codes in POOLS.items():
        for entry in ENTRY_GRID:
            composites[pool_name][entry] = {}
            for cost_bps in COST_GRID_BPS:
                c_key = str(int(cost_bps))
                composites[pool_name][entry][c_key] = {}
                for cash_lbl, cash_rate in CASH_GRID:
                    composites[pool_name][entry][c_key][cash_lbl] = {}
                    for rule in SINGLE_STRATEGIES:
                        sleeves = {c: single_sims_store[(c, entry, c_key, cash_lbl, rule)] for c in codes}
                        comp = equal_sleeve_composite(sleeves, cash_rate_annual=cash_rate)
                        comp_sims_store[(pool_name, entry, c_key, cash_lbl, rule)] = comp
                        composites[pool_name][entry][c_key][cash_lbl][rule] = {
                            "start_idx": int(comp["start_idx"]),
                            "equity_end": float(comp["equity"][-1]),
                            "metrics": comp["metrics"],
                            "yearly_returns": _yearly_returns(comp["equity"], int(comp["start_idx"]), cal),
                        }

    # Interactive chart curves (sampled every 4 trading days + start/end) for all 11 targets x grid
    chart_targets: Dict[str, dict] = {}
    all_target_names = list(POOLS.keys()) + list(POOLS["ALL_7"])
    for tgt in all_target_names:
        is_pool = tgt in POOLS
        start_tgt = (
            int(comp_sims_store[(tgt, "t1open", "10", "4.0%", "BH")]["start_idx"])
            if is_pool
            else int(single_sims_store[(tgt, "t1open", "10", "4.0%", "BH")]["start_idx"])
        )
        idxs = _downsample_chart_indices(start_tgt, n_days, step=4)
        tgt_entry_map: Dict[str, dict] = {}
        for entry in ENTRY_GRID:
            tgt_entry_map[entry] = {}
            for cost_bps in COST_GRID_BPS:
                c_key = str(int(cost_bps))
                tgt_entry_map[entry][c_key] = {}
                for cash_lbl, _ in CASH_GRID:
                    tgt_entry_map[entry][c_key][cash_lbl] = {}
                    for rule in SINGLE_STRATEGIES:
                        sim_obj = (
                            comp_sims_store[(tgt, entry, c_key, cash_lbl, rule)]
                            if is_pool
                            else single_sims_store[(tgt, entry, c_key, cash_lbl, rule)]
                        )
                        tgt_entry_map[entry][c_key][cash_lbl][rule] = _extract_chart_curve(sim_obj, idxs)
        chart_targets[tgt] = {
            "dates": [cal[i] for i in idxs],
            "combos": tgt_entry_map,
        }

    # Primary PIT_CORE_5 equal-sleeve strategy placebo & worst 6m rolling diff
    pit5_primary_comp = {
        r: comp_sims_store[("PIT_CORE_5", "t1open", "10", "4.0%", r)] for r in SINGLE_STRATEGIES
    }
    pit5_zero_comp = {
        r: comp_sims_store[("PIT_CORE_5", "t1open", "10", "0.0%", r)] for r in SINGLE_STRATEGIES
    }
    strategy_placebo = strategy_placebo_test(
        pit5_baskets, pit5_primary_comp, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, guard=25,
    )
    worst_6m_vs_bh = {
        r: _worst_rolling_6m_vs_bh(
            pit5_primary_comp[r]["equity"],
            pit5_primary_comp["BH"]["equity"],
            int(pit5_primary_comp["BH"]["start_idx"]),
            cal,
        )
        for r in SINGLE_STRATEGIES
        if r != "BH"
    }

    # Cross-basket monthly rotation (PIT_CORE_5 K=2, ALL_7 K=3)
    cross_rotation: Dict[str, dict] = {}
    for pool_name, top_k in (("PIT_CORE_5", 2), ("ALL_7", 3)):
        sub_b = {c: all_baskets[c] for c in POOLS[pool_name]}
        cross_rotation[pool_name] = {}
        for entry in ENTRY_GRID:
            cross_rotation[pool_name][entry] = {}
            for cash_lbl, cash_rate in CASH_GRID:
                xs_res = run_cross_basket_rotation(
                    sub_b, calendar=cal, top_k=top_k, entry=entry, cost_bps=10.0, cash_rate_annual=cash_rate,
                )
                cross_rotation[pool_name][entry][cash_lbl] = {
                    rule: {
                        "start_idx": int(res["start_idx"]),
                        "equity_end": float(res["equity"][-1]),
                        "metrics": res["metrics"],
                        "n_rebalances": len(res["rebalance_log"]),
                    }
                    for rule, res in xs_res.items()
                }

    # Verdicts (roles)
    roles = _judge_role_verdicts(c_map, pit5_primary_comp, strategy_placebo)

    # Track 3: ablation + perturbations
    ablation, ablation_common_start = _compute_ablation(
        pit5_baskets, fwd_excess_by_entry["t1open"], fwd_mdd_by_entry["t1open"], cal,
    )
    perturbations = _compute_perturbations(
        pit5_baskets,
        fwd_excess_by_entry["t1open"],
        fwd_mdd_by_entry["t1open"],
        c_tests,
        pit5_primary_comp,
        strategy_placebo,
        roles,
    )

    decision_card = _build_decision_card(
        verdicts=roles,
        c_map=c_map,
        left_tail=left_tail,
        pit5_comp_4=pit5_primary_comp,
        pit5_comp_0=pit5_zero_comp,
        worst_6m=worst_6m_vs_bh,
        ablation=ablation,
        perturbations=perturbations,
        as_of=full["as_of"],
    )

    result = {
        "meta": {
            "version": "v2.2_backtest_1.0",
            "engine_version": full["version"],
            "strict_pit_disclosures": bool(full["strict_pit_disclosures"]),
            "as_of": full["as_of"],
            "calendar_start": full["calendar_start"],
            "n_days": n_days,
            "code_version": code_version,
            "db_fingerprint": db_fingerprint,
            "data_sha256": data_sha256,
            "pools": {k: list(v) for k, v in POOLS.items()},
            "priors": SEALED_PRIORS,
            "hygiene": {
                **full["hygiene"],
                "forward": fwd_hygiene,
                "n_open_fallback_pit5_t1open": int(
                    sum(
                        comp_sims_store[("PIT_CORE_5", "t1open", "10", "4.0%", r)]["metrics"]["n_open_fallback"]
                        for r in SINGLE_STRATEGIES
                    )
                ),
            },
        },
        "verdicts": {
            "roles": roles,
            "decision_card": decision_card,
        },
        "panorama": _compute_panorama(full),
        "track1": {
            "confirmatory_tests": c_tests,
            "left_tail_tests": left_tail,
            "entry_sensitivity": entry_sensitivity,
            "state_tables": state_tables,
            "episodes": episodes,
            "lamp_ledger": lamp_ledger,
            "lamp_event_path": lamp_event_path,
        },
        "track2": {
            "single_baskets": single_results,
            "composites": composites,
            "chart_targets": chart_targets,
            "strategy_placebo": strategy_placebo,
            "worst_6m_vs_bh": worst_6m_vs_bh,
            "cross_rotation": cross_rotation,
        },
        "track3": {
            "ablation": ablation,
            "ablation_common_start": ablation_common_start,
            "perturbations": perturbations,
        },
    }

    return result, data_export
