"""Read-only weekly crowding for the live core themes and the seven benchmarks."""
from __future__ import annotations

from bisect import bisect_left
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Sequence, Tuple

import numpy as np

from backtest.theme_crowding import engine, sb_engine
from src.data.prosperity_delivery import md_escape
from terminal.theme_baskets import get_basket_members


LIVE_ADMISSION_MIN_ELIG: int = 6

LIVE_CORE_IDS: Tuple[str, ...] = (
    "l1_semiconductor",
    "ipp_nuclear_clean_power",
    "gold_precious_metals",
    "optical_highspeed_interconnect",
    "cloud_data_ai_platform",
    "dc_grid_power_cooling",
    "industrial_metals_mining",
    "enterprise_workflow_saas",
    "asset_wealth_management",
    "shale_ep_natgas",
    "ecommerce_local_platform",
    "life_sci_tools_diagnostics",
    "us_housing_building_materials",
    "travel_hospitality_cruise",
    "payments_fintech",
    "us_regional_commercial_banks",
    "global_integrated_oil",
    "innovative_biotech",
    "it_consulting_info_services",
    "aerospace_defense_primes",
    "ai_server_enterprise_hardware",
    "cybersecurity",
    "refining_oilfield_services",
    "apparel_luxury_brands",
    "autos_ev_manufacturers",
    "heavy_equipment_rental",
    "hyperscale_ai_cloud",
    "airlines_airport_services",
    "digital_infra_reits",
)

MAIN_20_IDS: Tuple[str, ...] = LIVE_CORE_IDS


class WeeklyGateError(RuntimeError):
    """The inputs cannot produce a publishable weekly report."""


def admission_quarters(calendar: Sequence[str]) -> Tuple[str, ...]:
    last = sb_engine.quarter_label(calendar[-1])
    return tuple(
        label
        for year in range(2024, int(last[:4]) + 1)
        for quarter in range(1, 5)
        if (label := f"{year}Q{quarter}") <= last
    )


def build_live_main20_pool(db_path: Path) -> dict:
    baskets = {}
    symbols: set[str] = set()
    for bid in LIVE_CORE_IDS:
        try:
            live = get_basket_members(bid, scope="active", db_path=db_path)
        except KeyError as exc:
            raise WeeklyGateError(f"{bid}: missing from the live theme registry") from exc
        members = sorted(live["members"])
        if not members:
            raise WeeklyGateError(f"{bid}: no active members")
        overlap = symbols.intersection(members)
        if overlap:
            raise WeeklyGateError(f"{bid}: overlapping MAIN_20 members {', '.join(sorted(overlap))}")
        symbols.update(members)
        baskets[bid] = {"label_zh": live["label_zh"], "members": members}

    with closing(engine._connect_readonly_sqlite(db_path)) as conn:
        dual_map = sb_engine.load_dual_class_dv_map(conn, symbols)
    wanted = symbols | {"SPY", "QQQ", "SOXX"}
    for secondaries in dual_map.values():
        wanted.update(secondaries)
    return {"baskets": baskets, "dual_map": dual_map, "wanted_syms": wanted}


def compute_como_scores(como20_corr, dd_gate, crowd) -> Tuple[np.ndarray, np.ndarray]:
    """Apply the same independent and drawdown-gated scores as the benchmark engine."""
    percentile, _ = engine.roll_pctile_bounded(como20_corr)
    raw = percentile / 10.0
    score = engine.ema_joint_valid(raw, np.isfinite(raw))
    gated_raw = raw * dd_gate
    gated = engine.ema_joint_valid(gated_raw, np.isfinite(gated_raw))
    weight = engine.COMO_4D_HI_WEIGHT
    composite = np.where(
        np.isfinite(crowd) & np.isfinite(gated), (1.0 - weight) * crowd + weight * gated, np.nan,
    )
    return score, composite


def build_main20_weekly(db_path: Path) -> dict:
    pool = build_live_main20_pool(db_path)
    shared = sb_engine.load_sb_shared_market(db_path, pool, dedup_ohlcv_after="2026-11-27")
    calendar = shared["calendar"]
    as_of = calendar[-1]
    quarters = admission_quarters(calendar)
    closes = shared["causal_adj_close_matrix"]
    returns = {
        s: engine._causal_ret_from_close(closes[s])
        for meta in pool["baskets"].values()
        for s in meta["members"]
        if s in closes
    }

    baskets, admission = {}, {}
    for bid, meta in pool["baskets"].items():
        series = sb_engine.build_basket_capped_series(
            shared, basket_id=bid, members=meta["members"], dual_map=pool["dual_map"], require_full=False,
        )
        members_by_day = []
        members = []
        for day in calendar:
            if day in series["rebal_n_elig"]:
                members = series["rebal_members"][day] if series["rebal_n_elig"][day] else []
            members_by_day.append(members)
        corr, n_valid = engine.compute_como20_corr(returns, shared["spy_ret"], members_by_day)
        score, composite = compute_como_scores(corr, series["dd_gate"], series["crowd"])
        series.update(
            como20_corr=corr, como20_n_valid=n_valid, s_como=score, crowd_4d_hi=composite,
            meta=meta,
        )
        baskets[bid] = series
        admission[bid] = sb_engine.compute_quarterly_admission(
            calendar, series["b_ret"], shared["qqq_ret"], series["rebal_n_elig"],
            quarters=quarters, min_elig=LIVE_ADMISSION_MIN_ELIG,
        )

    last_price_date = shared.get("last_price_date") or {}
    stale_by_sym: dict[str, list[str]] = {}
    for bid, meta in pool["baskets"].items():
        for sym in meta["members"]:
            last_d = last_price_date.get(sym)
            if last_d is None or last_d < as_of:
                stale_by_sym.setdefault(sym, []).append(bid)
    stale_members = [
        {"symbol": sym, "last_date": last_price_date.get(sym), "baskets": stale_by_sym[sym]}
        for sym in sorted(stale_by_sym)
    ]
    return {
        "calendar": calendar, "baskets": baskets, "admission": admission,
        "stale_members": stale_members,
    }


_SIGNAL_LABELS = {"HOT": "真过热", "E7_S": "S 级错杀", "EDGE": "擦边放量"}
_TAG_LABELS = {
    "deep_dd": "同时深跌放量", "e7_a": "同时 E7 A 级", "e7_como_na": "同时 E7，抱团未知",
    "also_e7_s": "周内也曾命中 S 级错杀", "also_edge": "周内也曾命中擦边放量",
}


def classify_week_day(state_code, s_como, dd60, d_vol) -> Tuple[str | None, Tuple[str, ...]]:
    has_como = s_como is not None and np.isfinite(s_como)
    high_como = has_como and s_como >= engine.COMO_HIGH_THRESH
    edge = dd60 is not None and dd60 >= 0.15 and d_vol is not None and d_vol >= 7.0
    if state_code == "CROWDED" and high_como:
        return "HOT", ()
    if state_code == "PULLBACK_HIGHVOL":
        if high_como:
            return "E7_S", ("deep_dd",) if edge else ()
        if edge:
            return "EDGE", ("e7_a" if has_como else "e7_como_na",)
    return ("EDGE", ()) if edge else (None, ())


def summarize_week(day_records: Sequence[dict], *, is_benchmark: bool, asof_valid: bool) -> dict:
    """Summarize chronological daily records, applying the admission of each hit day."""
    hits: dict[str, list[str]] = {cls: [] for cls in _SIGNAL_LABELS}
    tags: dict[str, set[str]] = {cls: set() for cls in _SIGNAL_LABELS}
    counts = {
        "hot_low_como_or_na": False, "e7_a_or_na": False,
        "unadmitted_triggered": False, "unknown_asof": not asof_valid,
    }
    for record in day_records:
        if not record["valid"]:
            continue
        state = record["state_code"]
        cls, day_tags = classify_week_day(state, record["s_como"], record["dd60"], record["d_vol"])
        if not is_benchmark and record["admission"] != "ADMITTED":
            counts["unadmitted_triggered"] |= cls is not None
            continue
        counts["hot_low_como_or_na"] |= state == "CROWDED" and cls != "HOT"
        counts["e7_a_or_na"] |= state == "PULLBACK_HIGHVOL" and cls is None
        if cls:
            hits[cls].append(record["day"])
            tags[cls].update(day_tags)

    asof = day_records[-1]
    winner = next((cls for cls in hits if hits[cls]), None)
    dates = hits[winner] if winner else []
    last = dates[-1] if dates else None
    notes = sorted(tags[winner]) if winner else []
    notes.extend(f"also_{cls.lower()}" for cls in hits if cls != winner and hits[cls])
    return {
        "signal": {
            "cls": winner, "n_hit_days": len(dates), "last_hit_day": last,
            "active_at_as_of": last == asof["day"] if asof_valid else None,
            "asof_valid": asof_valid,
            "eligible_at_as_of": is_benchmark or asof["admission"] == "ADMITTED",
            "tags": notes,
        },
        "counts": counts,
    }


def _week_activity(calendar, baskets, indices, admission=None) -> dict:
    outcomes = {}
    is_benchmark = admission is None
    for code, basket in baskets.items():
        valid = basket["valid" if is_benchmark else "joint_valid"]
        states = basket["states" if is_benchmark else "states_main"]
        records = [
            {
                "day": calendar[i], "valid": bool(valid[i]), "state_code": states[i],
                "s_como": basket["s_como"][i], "dd60": basket["dd60"][i], "d_vol": basket["d_vol"][i],
                "admission": "NA" if is_benchmark else admission[code][sb_engine.quarter_label(calendar[i])]["status"],
            }
            for i in indices
        ]
        outcomes[code] = summarize_week(records, is_benchmark=is_benchmark, asof_valid=bool(valid[-1]))
    return outcomes


def _display_number(value, digits=2):
    return round(float(value), digits) if np.isfinite(value) else None


def _display_main20(calendar, basket) -> dict:
    indices = np.flatnonzero(basket["joint_valid"])
    nav = basket["b_nav"]
    ytd_base = nav[max(0, bisect_left(calendar, calendar[-1][:4] + "-01-01") - 1)]
    sub_keys = {
        "s_mom": "s_mom", "s_vol": "s_exvol", "s_dvs": "s_dvshare",
        "s_trn": "s_turn", "s_val": "s_val", "s_como": "s_como",
    }
    series = [
        {
            "d": calendar[i], "nav_full": _display_number(nav[i] / nav[indices[0]] * 100),
            "nav_ytd": _display_number(nav[i] / ytd_base * 100),
            "c": _display_number(basket["crowd"][i]),
            "st": basket["states_main"][i], "st_lbl": basket["labels_main"][i],
            **{key: _display_number(basket[source][i]) for key, source in sub_keys.items()},
        }
        for i in indices
    ]

    valid = bool(basket["joint_valid"][-1])
    como = basket["s_como"][-1]
    rebalance = next(reversed(basket["rebal_n_elig"]), None)
    weights = basket["rebal_weights"].get(rebalance, {})
    constituents = sorted(weights, key=weights.__getitem__, reverse=True)[:20]
    return {
        "name": basket["meta"]["label_zh"], "kind": "main20", "series": series,
        "latest": {
            "date": calendar[-1], "state_code": basket["states_main"][-1] if valid else "UNKNOWN",
            "state_label": basket["labels_main"][-1] if valid else "UNKNOWN",
            "crowding": _display_number(basket["crowd"][-1]),
            "dd60_pct": _display_number(basket["dd60"][-1] * 100, 1),
            "dvs_pct": _display_number(basket["dvs_1d"][-1] * 100),
            "turn_pct": _display_number(basket["trn_1d"][-1] * 100, 3),
            "sp_pct": _display_number(basket["sp_1d"][-1] * 100),
            "como20_corr": _display_number(basket["como20_corr"][-1], 3),
            "como20_n_valid": int(basket["como20_n_valid"][-1]),
            "como20_valid_days": int(np.count_nonzero(np.isfinite(basket["como20_corr"]))),
            "como_is_high": bool(como >= engine.COMO_HIGH_THRESH) if np.isfinite(como) else None,
            "n_active": int(basket["n_active"][-1]), "rebalance_date": rebalance,
            **{key: _display_number(basket[key][-1]) for key in (
                "d_ret", "d_vol", "d_val", "s_mom", "s_exvol", "s_dvshare", "s_turn", "s_val",
                "dd_gate", "s_como", "crowd_4d_hi",
            )},
        },
        "constituents_top": [
            {"symbol": s, "rebalance_weight_pct": _display_number(weights[s] * 100)}
            for s in constituents
        ],
    }


def build_weekly_payload(db_path: Path, prev_summary_loader=None) -> Tuple[dict, dict]:
    payload, full = engine.compute_crowding_full(db_path, strict_pit_disclosures=False, require_full=False)
    calendar = full["calendar"]
    as_of = calendar[-1]
    last_day = date.fromisoformat(as_of)
    monday = (last_day - timedelta(days=last_day.weekday())).isoformat()
    indices = range(bisect_left(calendar, monday), len(calendar))
    outcomes = _week_activity(calendar, full["baskets"], indices)
    del full

    main = build_main20_weekly(db_path)
    if main["calendar"] != calendar:
        raise WeeklyGateError("MAIN_20 and benchmark calendar mismatch")
    outcomes.update(_week_activity(calendar, main["baskets"], indices, main["admission"]))
    signals = {code: result["signal"] for code, result in outcomes.items()}
    counts = {
        key: sum(result["counts"][key] for result in outcomes.values())
        for key in next(iter(outcomes.values()))["counts"]
    }

    quarter = sb_engine.quarter_label(as_of)
    benchmark_codes = list(payload["baskets"])
    admission_keys = ("quarter", "status", "reason", "n_elig", "vol_252", "vol_threshold")
    admission = {
        code: dict.fromkeys(admission_keys) | {"quarter": quarter, "status": "NA"}
        for code in benchmark_codes
    }
    members, changes = {}, {}
    previous = prev_summary_loader(as_of) if prev_summary_loader else None
    previous_members = previous["members"] if previous else {}
    for bid, basket in main["baskets"].items():
        payload["baskets"][bid] = _display_main20(calendar, basket)
        gate = main["admission"][bid][quarter]
        admission[bid] = {key: gate[key] for key in admission_keys}
        symbols = basket["meta"]["members"]
        members[bid] = {"n": len(symbols), "sha256": sb_engine._members_sha256(symbols), "symbols": symbols}
        if bid in previous_members:
            old, new = set(previous_members[bid]["symbols"]), set(symbols)
            if old != new:
                changes[bid] = {"added": sorted(new - old), "removed": sorted(old - new)}

    weekly = {
        "week_days": [calendar[i] for i in indices], "signals": signals, "counts": counts,
        "members": members, "member_changes": changes,
        "stale_members": list(main.get("stale_members") or []),
    }
    payload.update(
        version="weekly_v1",
        partitions=[
            {
                "id": "MAIN_20",
                "label": f"核心 {len(LIVE_CORE_IDS)} 桶（季度准入·9 只起单股封顶 12%，不足 9 只等权·按本周成员回算）",
                "codes": list(LIVE_CORE_IDS),
            },
            {
                "id": "BENCHMARK_7",
                "label": f"原 {len(benchmark_codes)} 基准（V2.2 原口径·不设准入）",
                "codes": benchmark_codes,
            },
        ],
        admission=admission, weekly=weekly,
    )
    summary = {
        "version": payload["version"], "as_of": as_of, "admission": admission, **weekly,
        "baskets": {
            code: {
                "name": basket["name"], "state_code": basket["latest"]["state_code"],
                **{field: basket["latest"][field] for field in ("crowding", "s_como", "crowd_4d_hi", "dd60_pct", "d_vol")},
            }
            for code, basket in payload["baskets"].items()
        },
    }
    return payload, summary


def build_series_2y_payload(payload: dict, *, max_days: int = 504) -> dict:
    """Extract a compact 2-year columnar series payload from build_weekly_payload output."""
    limit = max(0, int(max_days))
    weekly = payload.get("weekly") or {}
    members_meta = weekly.get("members") or {}
    compact_baskets: dict[str, dict] = {}
    for code, basket in (payload.get("baskets") or {}).items():
        raw_series = basket.get("series")
        if isinstance(raw_series, dict):
            d_col = list(raw_series.get("d") or [])
            d_slice = d_col[-limit:] if limit > 0 else []
            n = len(d_slice)
            series_out: dict[str, list] = {"d": d_slice}
            for col in ("c", "s_como", "nav_full", "st"):
                vals = raw_series.get(col)
                if isinstance(vals, list):
                    sliced = vals[-limit:] if limit > 0 else []
                    if len(sliced) < n:
                        sliced = [None] * (n - len(sliced)) + sliced
                    elif len(sliced) > n:
                        sliced = sliced[-n:]
                    series_out[col] = sliced
                else:
                    series_out[col] = [None] * n
        else:
            rows = list(raw_series or [])
            tail = rows[-limit:] if limit > 0 else []
            series_out = {
                col: [row.get(col) if isinstance(row, dict) else None for row in tail]
                for col in ("d", "c", "s_como", "nav_full", "st")
            }

        constituents_top = list(basket.get("constituents_top") or [])
        n_members = basket.get("n_members")
        if n_members is None:
            m_info = members_meta.get(code)
            if isinstance(m_info, dict) and m_info.get("n") is not None:
                n_members = m_info["n"]
            else:
                latest = basket.get("latest") or {}
                n_members = latest.get("n_active")
        total_count = basket.get("constituents_total_count")
        if total_count is None:
            total_count = n_members if n_members is not None else len(constituents_top)

        compact_baskets[code] = {
            "id": basket.get("id", code),
            "name": basket.get("name"),
            "kind": basket.get("kind"),
            "n_members": n_members,
            "latest": basket.get("latest") or {},
            "constituents_top": constituents_top,
            "constituents_total_count": total_count,
            "series": series_out,
        }

    return {
        "version": "series_2y_v1",
        "as_of": payload.get("as_of"),
        "generated_at": payload.get("generated_at"),
        "max_days": limit,
        "partitions": payload.get("partitions") or [],
        "admission": payload.get("admission") or {},
        "weekly": weekly,
        "baskets": compact_baskets,
    }


def render_weekly_message(summary: dict, max_len: int = 3500) -> str:
    lines = [f'*主题拥挤度周报 {md_escape(summary["as_of"])}*']
    counts = summary["counts"]
    if counts["unknown_asof"]:
        lines.append(f'末日读数 UNKNOWN {counts["unknown_asof"]} 组')
    if counts["unadmitted_triggered"]:
        lines.append(f'未准入且曾触发 {counts["unadmitted_triggered"]} 组')
    stale_members = summary.get("stale_members") or []
    if stale_members:
        shown_stale = [
            f'{md_escape(m["symbol"])}({md_escape(m.get("last_date") or "无行情")})'
            for m in stale_members[:5]
        ]
        suffix = f" 等 {len(stale_members)} 只" if len(stale_members) > 5 else ""
        lines.append(f'行情停更成员 {len(stale_members)} 只：{"、".join(shown_stale)}{suffix}')
    groups: dict[str, list[str]] = {cls: [] for cls in _SIGNAL_LABELS}
    for code, hit in summary["signals"].items():
        if hit["cls"] is None:
            continue
        name = md_escape(summary["baskets"][code]["name"])
        last = md_escape(hit["last_hit_day"])
        active = {True: "末日仍命中", False: "末日未命中", None: "末日未知"}[hit["active_at_as_of"]]
        notes = "".join(f" · {_TAG_LABELS[tag]}" for tag in hit["tags"])
        groups[hit["cls"]].append(f'• {name} · {hit["n_hit_days"]} 日 · 末次 {last} · {active}{notes}')

    total = sum(map(len, groups.values()))
    if not total:
        if not counts["unknown_asof"]:
            lines.append("末日读数 UNKNOWN 0 组")
        lines.append("本周无重点信号")
        return _fit_lines(lines, max_len)

    shown = 0
    for cls, rows in groups.items():
        heading = [f"*{_SIGNAL_LABELS[cls]}*"]
        for row in rows:
            remaining = total - shown - 1
            footer = [f"其余 {remaining} 组见附件"] if remaining else []
            if len("\n".join(lines + heading + [row] + footer)) > max_len:
                return _fit_lines(lines + [f"其余 {total - shown} 组见附件"], max_len)
            lines.extend(heading + [row])
            heading = []
            shown += 1
    return _fit_lines(lines, max_len)


def _fit_lines(lines: list[str], max_len: int) -> str:
    """Preserve complete Markdown lines, even with a small caller-supplied limit."""
    while len("\n".join(lines)) > max_len and lines:
        lines.pop(-2 if len(lines) > 1 else -1)
    return "\n".join(lines)
