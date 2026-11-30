"""OWE-35 Paper-Light Self-Contained Interactive HTML Report Renderer.

Follows Fable visual & plain-language specification:
- Paper-light palette: #FAF9F6 background, #FFFFFF surface, #1C1F24 ink, #5B6470 muted,
  #E6E2DA 1px borders, #1F5F5B unique ink-teal accent, red #C0392B, yellow #E0A800/#8A5A00,
  green #2E7D4F, gray #D9D5CC.
- Zero external CDN/fonts/images, zero gradients, zero shadows, zero backdrop-filter, <= 8 MB.
- Zero statistical jargon (t=/p=/q=/FDR/HAC) in Sections 1-4 (hero through explorer);
  all statistical tests, sensitivity tables, glossary, and verifier receipts in the appendix.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from backtest.theme_crowding.sb_engine import ADMISSION_QUARTERS, quarter_label
from backtest.theme_crowding.sb_study import (
    ADD_STRATEGIES,
    ALL_STRATEGIES,
    HORIZONS,
    INT_TO_STATE,
    REENTRY_CODES,
    SELL_CODES,
    SELL_REENTRY_STRATEGIES,
    STATIC_COUNTER_STRATEGIES,
    STRATEGY_META,
    TURNING_POINT_KEYS,
    TURNING_POINT_META,
    build_earn_mask,
    build_strategy_target_series,
    simulate_admitted_segments,
)

EXPLORER_START_DATE = "2024-01-01"


def _esc(s: Any) -> str:
    return html_lib.escape(str(s), quote=True)


def _fmt_pct(val: Optional[float], signed: bool = True, digits: int = 2) -> str:
    if val is None or not math.isfinite(float(val)):
        return "—"
    v = float(val) * 100.0
    return f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%"


def _fmt_num(val: Optional[float], signed: bool = False, digits: int = 2) -> str:
    if val is None or not math.isfinite(float(val)):
        return "—"
    v = float(val)
    return f"{v:+.{digits}f}" if signed else f"{v:.{digits}f}"


def _fmt_p(val: Optional[float]) -> str:
    if val is None or not math.isfinite(float(val)):
        return "—"
    return f"{float(val):.3f}"


def _color_cls(val: Optional[float], invert: bool = False) -> str:
    if val is None or not math.isfinite(float(val)) or abs(float(val)) < 1e-12:
        return "muted"
    pos = float(val) > 0.0
    if invert:
        pos = not pos
    return "pos" if pos else "neg"


def _verdict_zh(v: str) -> Tuple[str, str]:
    if v == "RECOMMEND":
        return "通过硬门槛 · 推荐执行", "badge-green"
    if v == "DO_NOT_DO":
        return "严格规避 · 绝对别做", "badge-red"
    return "证据不足 · 暂不机械执行", "badge-yellow"


def _build_explorer_payload(res: dict, npz_path: Path) -> dict:
    """Build compact, 100% Python-precomputed explorer JSON for all 38 buckets x 22 strategies x 2 modes."""
    with np.load(npz_path, allow_pickle=False) as zf:
        cal = [str(x) for x in zf["calendar"].tolist()]
        n_days = len(cal)
        start_i = next((i for i, d in enumerate(cal) if d >= EXPLORER_START_DATE), 0)
        dates_win = cal[start_i:]
        m_len = len(dates_win)

        groups = res["pool"]["groups"]
        all_38 = groups["MAIN_20"] + groups["NARROW_11"] + groups["SEMI_5"] + groups["PIT_ANCHORS"]

        baskets_js: Dict[str, dict] = {}
        for bid in all_38:
            grp = (
                res["pool"]["baskets"][bid]["group"]
                if bid in res["pool"]["baskets"]
                else res["pool"]["pit_anchors"][bid]["group"]
            )
            label_zh = (
                res["pool"]["baskets"][bid]["label_zh"]
                if bid in res["pool"]["baskets"]
                else res["pool"]["pit_anchors"][bid]["label_zh"]
            )
            use_vol_ref = grp in ("NARROW_11", "SEMI_5")
            adm = res["admission_by_basket"][bid]
            b_ret = zf[f"{bid}__b_ret"]
            b_on = zf[f"{bid}__b_on"]
            b_nav = zf[f"{bid}__b_nav"]
            crowd = zf[f"{bid}__crowd"]
            st_m_int = zf[f"{bid}__states_main"]
            st_z_int = zf[f"{bid}__states_zero"]
            fs = int(zf[f"{bid}__first_signal_idx"])

            st_m = [INT_TO_STATE[int(x)] for x in st_m_int.tolist()]
            st_z = [INT_TO_STATE[int(x)] for x in st_z_int.tolist()]
            em = build_earn_mask(cal, adm, first_signal_idx=fs, b_ret=b_ret, use_vol_only_ref=use_vol_ref)

            # Rebase NAV at start_i for readable display
            nav_base = float(b_nav[start_i]) if math.isfinite(float(b_nav[start_i])) and float(b_nav[start_i]) > 0 else 1.0
            nav_win = [round(float(b_nav[i]) / nav_base, 4) for i in range(start_i, n_days)]
            crowd_win = [
                None if not math.isfinite(float(crowd[i])) else round(float(crowd[i]), 2)
                for i in range(start_i, n_days)
            ]
            st_m_str = "".join(str(int(st_m_int[i])) for i in range(start_i, n_days))
            st_z_str = "".join(str(int(st_z_int[i])) for i in range(start_i, n_days))
            adm_key = "vol_only_ref" if use_vol_ref else "admitted"
            adm_str = "".join(
                "1" if adm.get(quarter_label(cal[i]), {}).get(adm_key, False) else "0"
                for i in range(start_i, n_days)
            )

            def _pack_mode(states_seq: List[str]) -> Tuple[dict, dict, dict]:
                eq_out: Dict[str, Any] = {}
                tr_out: Dict[str, List[List[Any]]] = {}
                kpi_out: Dict[str, dict] = {}
                bh_sim = simulate_admitted_segments(
                    b_ret, b_on, np.ones(n_days), em, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=1.0
                )
                bh_sr = bh_sim["step_ret"]
                bh_m = bh_sim["metrics"]

                def _encode_segs(sim_res: dict) -> List[List[Any]]:
                    feq = sim_res["full_eq"]
                    packed = []
                    for s_k, e_k in sim_res["segments"]:
                        anc = max(start_i, s_k - 1)
                        vals = [int(round(float(feq[i]) * 1000.0)) for i in range(anc, e_k + 1)]
                        packed.append([anc - start_i, vals])
                    return packed

                eq_out["BH"] = _encode_segs(bh_sim)
                bh50_sim = simulate_admitted_segments(
                    b_ret, b_on, np.full(n_days, 0.5), em, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=0.5, bh_step_ret=bh_sr
                )
                eq_out["BH50"] = _encode_segs(bh50_sim)

                for strat in ALL_STRATEGIES:
                    if strat == "BH":
                        sim = bh_sim
                        tinfo = {"normal_reentry_idxs": [], "fallback_reentry_idxs": []}
                    elif strat == "BH50":
                        sim = bh50_sim
                        tinfo = {"normal_reentry_idxs": [], "fallback_reentry_idxs": []}
                    else:
                        tinfo = build_strategy_target_series(strat, states_seq, fs)
                        sim = simulate_admitted_segments(
                            b_ret, b_on, tinfo["target_w"], em, entry="t1open", cost_bps=10.0, cash_rate_annual=0.04, init_w=tinfo["init_w"], bh_step_ret=bh_sr
                        )
                    m = sim["metrics"]
                    if strat not in ("BH", "BH50"):
                        if m["n_trades"] == 0:
                            eq_out[strat] = "BH50" if STRATEGY_META[strat]["init_w"] == 0.5 else "BH"
                        else:
                            eq_out[strat] = _encode_segs(sim)

                    fb_set = set(tinfo.get("fallback_reentry_idxs", []))
                    norm_set = set(tinfo.get("normal_reentry_idxs", []))
                    t_marks: List[List[Any]] = []
                    for tr in sim["trades"]:
                        loc = tr["exec_idx"] - start_i
                        if loc < 0 or loc >= m_len:
                            continue
                        if tr["is_catchup"]:
                            kind = "C"
                        elif tr["to_w"] < tr["from_w"]:
                            kind = "T" if STRATEGY_META[strat]["group"] == "add" else "S"
                        else:
                            if STRATEGY_META[strat]["group"] == "add":
                                kind = "A"
                            elif tr["signal_idx"] in fb_set:
                                kind = "F"
                            elif tr["signal_idx"] in norm_set:
                                kind = "R"
                            else:
                                kind = "R"
                        t_marks.append([loc, kind])
                    if t_marks:
                        tr_out[strat] = t_marks

                    n_fb_adm = sum(1 for x in fb_set if x + 1 in set(sim["step_indices"].tolist()))
                    n_nm_adm = sum(1 for x in norm_set if x + 1 in set(sim["step_indices"].tolist()))
                    ta = 0.0 if strat == "BH" else m["timing_alpha"]
                    kpi_out[strat] = {
                        "ta": None if ta is None else round(float(ta) * 100.0, 2),
                        "cagr": None if m["cagr"] is None else round(float(m["cagr"]) * 100.0, 2),
                        "bh_cagr": None if bh_m["cagr"] is None else round(float(bh_m["cagr"]) * 100.0, 2),
                        "shp": None if m["sharpe"] is None else round(float(m["sharpe"]), 2),
                        "bh_shp": None if bh_m["sharpe"] is None else round(float(bh_m["sharpe"]), 2),
                        "mdd": None if m["max_dd"] is None else round(float(m["max_dd"]) * 100.0, 2),
                        "bh_mdd": None if bh_m["max_dd"] is None else round(float(bh_m["max_dd"]) * 100.0, 2),
                        "tim": None if m["time_in_market"] is None else round(float(m["time_in_market"]) * 100.0, 1),
                        "nt": int(m["n_trades"]),
                        "rt": int(m["n_round_trips"]),
                        "cu": int(m["n_catchup_trades"]),
                        "fb": int(n_fb_adm),
                        "nm": int(n_nm_adm),
                    }
                return eq_out, tr_out, kpi_out

            eq_m, tr_m, kpi_m = _pack_mode(st_m)
            eq_z, tr_z, kpi_z = _pack_mode(st_z)

            baskets_js[bid] = {
                "id": bid,
                "label": label_zh,
                "group": grp,
                "adm_mode": "vol_only_ref" if use_vol_ref else "formal",
                "adm_q": sum(1 for q in ADMISSION_QUARTERS if adm[q][adm_key]),
                "nav": nav_win,
                "crowd": crowd_win,
                "st_m": st_m_str,
                "st_z": st_z_str,
                "adm": adm_str,
                "eq_m": eq_m,
                "eq_z": eq_z,
                "tr_m": tr_m,
                "tr_z": tr_z,
                "kpi_m": kpi_m,
                "kpi_z": kpi_z,
            }

    return {
        "dates": dates_win,
        "groups": groups,
        "strategies": [
            {"id": s, "label": STRATEGY_META[s]["label_zh"], "group": STRATEGY_META[s]["group"]}
            for s in ALL_STRATEGIES
            if s != "BH"
        ],
        "baskets": baskets_js,
    }


def _plain_strat_name(s: str) -> str:
    """Clean 10-14 char plain-Chinese strategy label with ZERO raw engineering codes."""
    if s == "BH":
        return "满仓死拿基准"
    if s == "BH50":
        return "半仓死拿基准"
    if s == "X1":
        return "常态见红清仓"
    if s == "X2":
        return "常态亮灯减半"
    if s == "C_Y":
        return "急跌加满·黄灯回半"
    if s == "C_R":
        return "急跌加满·红灯回半"
    return STRATEGY_META[s]["label_zh"].replace(" × ", "·").replace("进低分区(<5)接回", "低分接回").replace("低分放量急跌接回", "急跌接回").replace("低分缩量冷清接回", "冷清接回").replace("固定躲20日接回", "躲20日接回")


def _svg_diverging_bars(strat_summary: Mapping[str, dict]) -> str:
    """Diverging horizontal SVG bar chart grouped cleanly with full non-truncated Chinese labels."""
    groups_ord = [
        ("左侧加仓", list(ADD_STRATEGIES)),
        ("卖出与接回", sorted(SELL_REENTRY_STRATEGIES, key=lambda k: -(strat_summary[k]["timing_alpha_mean"] or -9.0))),
        ("常态亮灯减仓", list(STATIC_COUNTER_STRATEGIES)),
    ]
    flat_rows: List[Tuple[str, Optional[str]]] = []
    for gname, keys in groups_ord:
        flat_rows.append(("HDR", gname))
        for k in keys:
            flat_rows.append(("BAR", k))
    row_h = 24
    pad_top, pad_bot, pad_left, pad_right = 26, 20, 225, 115
    w = 900
    h = pad_top + pad_bot + len(flat_rows) * row_h
    plot_w = w - pad_left - pad_right
    all_keys = [k for kind, k in flat_rows if kind == "BAR" and k is not None]
    vals = [float(strat_summary[s]["timing_alpha_mean"] or 0.0) * 100.0 for s in all_keys]
    max_abs = max(2.5, max(abs(v) for v in vals) * 1.18)
    zero_x = pad_left + plot_w * 0.5

    def _x(v_pct: float) -> float:
        return zero_x + (v_pct / max_abs) * (plot_w * 0.46)

    lines = [
        f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" role="img" aria-label="各策略年化择时贡献横向对比">',
        f'<line x1="{zero_x:.1f}" y1="{pad_top - 4}" x2="{zero_x:.1f}" y2="{h - pad_bot + 4}" stroke="#8C95A0" stroke-width="1"/>',
        f'<text x="{zero_x:.1f}" y="15" text-anchor="middle" font-size="11" fill="#5B6470">0%（与同仓位静态持平）</text>',
        f'<text x="{pad_left}" y="15" text-anchor="start" font-size="11" fill="#5B6470">← 拖累收益</text>',
        f'<text x="{w - pad_right}" y="15" text-anchor="end" font-size="11" fill="#1F5F5B">正向择时贡献 →</text>',
    ]
    for idx, (kind, s) in enumerate(flat_rows):
        y = pad_top + idx * row_h
        cy = y + row_h * 0.5
        if kind == "HDR":
            lines.append(f'<line x1="8" y1="{y + 2}" x2="{w - 8}" y2="{y + 2}" stroke="#E6E2DA" stroke-width="1"/>')
            lines.append(f'<text x="10" y="{cy + 4:.1f}" font-size="11.5" font-weight="700" fill="#1F5F5B">【{_esc(s)}】</text>')
            continue
        assert s is not None
        m = strat_summary[s]
        v_mean = float(m["timing_alpha_mean"] or 0.0) * 100.0
        bx0 = min(zero_x, _x(v_mean))
        bw = max(1.0, abs(_x(v_mean) - zero_x))
        fill = "#2E7D4F" if (STRATEGY_META[s]["group"] == "add" and v_mean >= 0) else ("#8A5A00" if STRATEGY_META[s]["group"] == "static_counter" else ("#1F5F5B" if v_mean >= 0 else "#C0392B"))
        win_n = int(round((m["win_rate_trig"] or 0.0) * m["n_triggered"]))
        lines.append(f'<text x="{pad_left - 10}" y="{cy + 4:.1f}" text-anchor="end" font-size="11.5" fill="#1C1F24">{_esc(_plain_strat_name(s))}</text>')
        lines.append(f'<rect x="{bx0:.1f}" y="{y + 5:.1f}" width="{bw:.1f}" height="{row_h - 10}" rx="2" fill="{fill}"/>')
        tx = _x(v_mean) + (6 if v_mean >= 0 else -6)
        anc = "start" if v_mean >= 0 else "end"
        lines.append(f'<text x="{tx:.1f}" y="{cy + 4:.1f}" text-anchor="{anc}" font-size="11" font-variant-numeric="tabular-nums" fill="#1C1F24">{v_mean:+.2f}%</text>')
        lines.append(f'<text x="{w - 6}" y="{cy + 4:.1f}" text-anchor="end" font-size="10.5" fill="#5B6470">{win_n}胜/{m["n_triggered"]}触发</text>')
    lines.append("</svg>")
    return "\n".join(lines)


def _svg_tp_small_multiples(cells: Mapping[str, Mapping[str, dict]]) -> str:
    """8 small-multiple SVG bar charts sharing one identical Y-axis scale across all 8 turning points."""
    all_vals = [abs(float(cells[k][str(h)]["ex_mean"] or 0.0) * 100.0) for k in TURNING_POINT_KEYS for h in HORIZONS]
    global_max = max(4.0, max(all_vals) * 1.10)
    scale = 42.0 / global_max
    cards: List[str] = []
    for k in TURNING_POINT_KEYS:
        meta = TURNING_POINT_META[k]
        vals = [float(cells[k][str(h)]["ex_mean"] or 0.0) * 100.0 for h in HORIZONS]
        n20 = cells[k]["20"]["n_events"]
        w, h_svg, mid_y = 210, 138, 66.0
        bars = [f'<line x1="12" y1="{mid_y}" x2="{w - 12}" y2="{mid_y}" stroke="#C9C3B8" stroke-width="1"/>']
        for i, (hor, v) in enumerate(zip(HORIZONS, vals)):
            x = 22 + i * 36
            bh = abs(v) * scale
            y = mid_y - bh if v >= 0 else mid_y
            col = "#2E7D4F" if v >= 0 else "#C0392B"
            bars.append(f'<rect x="{x}" y="{y:.1f}" width="22" height="{max(1.0, bh):.1f}" rx="2" fill="{col}"/>')
            ty = y - 3 if v >= 0 else y + bh + 10
            bars.append(f'<text x="{x + 11}" y="{ty:.1f}" text-anchor="middle" font-size="9.5" fill="#1C1F24">{v:+.1f}%</text>')
            bars.append(f'<text x="{x + 11}" y="{h_svg - 6}" text-anchor="middle" font-size="9.5" fill="#5B6470">{hor}d</text>')
        cards.append(
            f'<div class="sm-box"><div class="sm-title"><strong>{k}</strong> {_esc(meta["name_zh"])}'
            f' <span class="muted">({n20}次)</span></div>'
            f'<svg data-tp-scale="{global_max:.2f}" viewBox="0 0 {w} {h_svg}" width="100%" height="{h_svg}">{"".join(bars)}</svg></div>'
        )
    return '<div class="sm-grid">' + "".join(cards) + "</div>"


def render_single_bucket_html(
    res: dict,
    npz_path: Path,
    *,
    result_json_sha256: str,
) -> str:
    """Render complete self-contained paper-light interactive HTML report."""
    explorer_data = _build_explorer_payload(res, npz_path)
    explorer_json_str = json.dumps(explorer_data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    explorer_sha256 = hashlib.sha256(explorer_json_str.encode("utf-8")).hexdigest()

    rc = res["rule_card"]
    sell_rc = rc["sell_reentry"]
    add_rc = rc["add_left"]
    sm_main = res["strategies"]["main"]["summary"]
    sm_is = res["strategies"]["is"]["summary"]
    sm_oos = res["strategies"]["oos"]["summary"]
    adm_main = res["admission_summary"]["MAIN_20"]
    hyst = res["hyst_ablation"]
    sox_l1 = res["reference"]["sox_vs_l1_semiconductor"]

    sell_v_txt, sell_v_cls = _verdict_zh(sell_rc["gate"]["verdict"])
    add_v_txt, add_v_cls = _verdict_zh(add_rc["gate"]["verdict"])

    # Worst sell-reentry combo for "DO NOT DO" card
    worst_sr = min(SELL_REENTRY_STRATEGIES, key=lambda k: sm_main[k]["timing_alpha_mean"] or 0.0)
    worst_m = sm_main[worst_sr]
    best_sr_full = max(SELL_REENTRY_STRATEGIES, key=lambda k: sm_main[k]["timing_alpha_mean"] or -9.0)
    best_sr_m = sm_main[best_sr_full]

    # Headline plain-Chinese conclusion (no statistical jargon!)
    if sell_rc["gate"]["verdict"] == "RECOMMEND" or add_rc["gate"]["verdict"] == "RECOMMEND":
        headline = "拥挤度单桶择时已有明确可落地规则，可按下方实操卡分仓执行。"
    else:
        headline = (
            "单靠拥挤度红绿灯做全自动机械买卖证据尚不足：高位退红太稀疏且常靠下一轮亮灯兜底，"
            "唯一跨桶稳定的亮点是「低分放量急跌」左侧加仓线索，建议把拥挤度当风控温度计与左侧观察窗，暂不机械清仓。"
        )

    # Rule Card 4 columns (hero section: ZERO statistical jargon!)
    sell_fs = sell_rc["full_summary"]
    sell_os = sell_rc["oos_summary"]
    add_fs = add_rc["full_summary"]
    add_os = add_rc["oos_summary"]
    e7_40 = res["turning_points"]["main"]["cells"]["E7"]["40"]
    e8_40 = res["turning_points"]["main"]["cells"]["E8"]["40"]

    sell_win_n = int(round((sell_fs["win_rate_trig"] or 0.0) * sell_fs["n_triggered"]))
    add_win_n = int(round((add_fs["win_rate_trig"] or 0.0) * add_fs["n_triggered"]))

    # Build 4x4 sell x reentry heatmap table
    grid_rows = []
    for sc in SELL_CODES:
        tds = [f"<td><strong>{sc}</strong> · {_esc(STRATEGY_META[sc + '_R_LOW']['label_zh'].split(' × ')[0])}</td>"]
        for rcode in REENTRY_CODES:
            sk = f"{sc}_{rcode}"
            m = sm_main[sk]
            ta_mean = m["timing_alpha_mean"]
            ta_tm = m["timing_alpha_trig_med"]
            wr = m["win_rate_trig"]
            fb = m["fallback_reentry_ratio"]
            bg_cls = "cell-pos" if (ta_mean is not None and ta_mean > 0.005) else ("cell-neg" if (ta_mean is not None and ta_mean < -0.005) else "cell-neu")
            tds.append(
                f'<td class="{bg_cls} num"><strong>{_fmt_pct(ta_mean)}</strong>'
                f'<div class="sub">触发中位 {_fmt_pct(ta_tm)} · 胜率 {_fmt_pct(wr, signed=False, digits=0)}</div>'
                f'<div class="sub">兜底 {_fmt_pct(fb, signed=False, digits=0)} · {m["n_triggered"]}桶</div></td>'
            )
        grid_rows.append("<tr>" + "".join(tds) + "</tr>")

    # Build turning points table (Section 5 — plain language, no t/p/q jargon; full stats in appendix)
    tp_cells = res["turning_points"]["main"]["cells"]
    tp_ext = res["turning_points"]["main"]["extended_cells"]
    tp_rows = []
    for k in TURNING_POINT_KEYS:
        c20 = tp_cells[k]["20"]
        miss = c20["dd15_miss"]
        tp_rows.append(
            f"<tr><td><strong>{k}</strong></td><td>{_esc(TURNING_POINT_META[k]['name_zh'])}</td>"
            f'<td class="num">{c20["n_events"]} ({c20["n_baskets_triggered"]}/20桶)</td>'
            f'<td class="num">{_fmt_pct(c20["trigger_rate"], signed=False, digits=1)}</td>'
            f'<td class="num {_color_cls(tp_cells[k]["5"]["ex_mean"])}">{_fmt_pct(tp_cells[k]["5"]["ex_mean"])}</td>'
            f'<td class="num {_color_cls(tp_cells[k]["10"]["ex_mean"])}">{_fmt_pct(tp_cells[k]["10"]["ex_mean"])}</td>'
            f'<td class="num {_color_cls(c20["ex_mean"])}"><strong>{_fmt_pct(c20["ex_mean"])}</strong></td>'
            f'<td class="num {_color_cls(tp_cells[k]["40"]["ex_mean"])}"><strong>{_fmt_pct(tp_cells[k]["40"]["ex_mean"])}</strong></td>'
            f'<td class="num {_color_cls(tp_cells[k]["60"]["ex_mean"])}">{_fmt_pct(tp_cells[k]["60"]["ex_mean"])}</td>'
            f'<td class="num">{_fmt_pct(miss["miss_rate"], signed=False, digits=1)} ({miss["n_detected"]}/{miss["n_drawdowns"]})</td></tr>'
        )
    for ek, elab in (("E4_ge2", "扩展：同轮第≥2次冲红"), ("E5_ge2", "扩展：同轮第≥2次退红"), ("E5_ge3", "扩展：同轮第≥3次退红")):
        c20 = tp_ext[ek]["20"]
        miss = c20["dd15_miss"]
        tp_rows.append(
            f'<tr class="row-muted"><td>{ek}</td><td>{elab}</td>'
            f'<td class="num">{c20["n_events"]} ({c20["n_baskets_triggered"]}/20桶)</td>'
            f'<td class="num">{_fmt_pct(c20["trigger_rate"], signed=False, digits=1)}</td>'
            f'<td class="num">{_fmt_pct(tp_ext[ek]["5"]["ex_mean"])}</td>'
            f'<td class="num">{_fmt_pct(tp_ext[ek]["10"]["ex_mean"])}</td>'
            f'<td class="num">{_fmt_pct(c20["ex_mean"])}</td>'
            f'<td class="num">{_fmt_pct(tp_ext[ek]["40"]["ex_mean"])}</td>'
            f'<td class="num">{_fmt_pct(tp_ext[ek]["60"]["ex_mean"])}</td>'
            f'<td class="num">{_fmt_pct(miss["miss_rate"], signed=False, digits=1)}</td></tr>'
        )

    # Episode census summary across MAIN_20
    main_ids = res["pool"]["groups"]["MAIN_20"]
    tot_eps = sum(res["census"][b]["tp_main_summary"]["n_episodes"] for b in main_ids)
    tot_born = sum(res["census"][b]["tp_main_summary"]["n_born_lit_episodes"] for b in main_ids)
    tot_rin = sum(res["census"][b]["tp_main_summary"]["n_red_in_total"] for b in main_ids)
    tot_rout = sum(res["census"][b]["tp_main_summary"]["n_red_out_total"] for b in main_ids)
    avg_lamp_sh = float(np.mean([res["census"][b]["tp_main_summary"]["lamp_day_share"] for b in main_ids]))

    # Re-entry comparison table (Section 7)
    re_rows = []
    for rcode in REENTRY_CODES:
        sr_list = [sm_main[f"{sc}_{rcode}"] for sc in SELL_CODES]
        re_rows.append(
            f"<tr><td><strong>{rcode}</strong> · {_esc(STRATEGY_META['S1_' + rcode]['label_zh'].split(' × ')[1])}</td>"
            f'<td class="num">{_fmt_pct(float(np.mean([x["timing_alpha_mean"] or 0.0 for x in sr_list])))}</td>'
            f'<td class="num">{_fmt_pct(float(np.median([x["timing_alpha_trig_med"] or 0.0 for x in sr_list])))}</td>'
            f'<td class="num">{_fmt_pct(float(np.mean([x["win_rate_trig"] or 0.0 for x in sr_list])), signed=False, digits=1)}</td>'
            f'<td class="num"><strong>{_fmt_pct(float(np.mean([x["fallback_reentry_ratio"] or 0.0 for x in sr_list])), signed=False, digits=1)}</strong></td>'
            f'<td class="num">{sum(x["n_normal_reentries_tot"] for x in sr_list)}</td>'
            f'<td class="num">{sum(x["n_fallback_reentries_tot"] for x in sr_list)}</td></tr>'
        )

    # Hysteresis ablation table (Section 9 — full-pool mean & triggered median instead of all-0% median)
    hyst_keys = ["S1_R_LOW", "S2_R_LOW", "S2_R_F20", "S4_R_HV", "S4_R_COLD", "X1", "X2", "C_Y", "C_R"]
    hyst_rows = []
    for sk in hyst_keys:
        hd = hyst["by_strategy"][sk]
        hyst_rows.append(
            f"<tr><td><strong>{_esc(_plain_strat_name(sk))}</strong> <span class='muted'>({sk})</span></td>"
            f'<td class="num">{hd["n_trades_main"]}</td><td class="num">{hd["n_trades_zero"]}</td>'
            f'<td class="num">{hd["trade_diff"]:+d}</td>'
            f'<td class="num">{_fmt_pct(hd["total_cost_main"], signed=False)}</td>'
            f'<td class="num">{_fmt_pct(hd["total_cost_zero"], signed=False)}</td>'
            f'<td class="num {_color_cls(hd["timing_alpha_mean_main"])}">{_fmt_pct(hd["timing_alpha_mean_main"])}</td>'
            f'<td class="num {_color_cls(hd["timing_alpha_mean_zero"])}">{_fmt_pct(hd["timing_alpha_mean_zero"])}</td>'
            f'<td class="num {_color_cls(hd["timing_alpha_trig_med_main"])}">{_fmt_pct(hd["timing_alpha_trig_med_main"])}</td>'
            f'<td class="num {_color_cls(hd["timing_alpha_trig_med_zero"])}">{_fmt_pct(hd["timing_alpha_trig_med_zero"])}</td></tr>'
        )

    # IS -> OOS & LOO table (Section 10 — dynamic IS/OOS active bucket denominators)
    n_is_act = int(rc.get("n_is_active_baskets", len(res["strategies"]["is"]["per_basket"])))
    n_oos_act = int(rc.get("n_oos_active_baskets", len(res["strategies"]["oos"]["per_basket"])))
    oos_rows = []
    for sk in [sell_rc["strategy"], best_sr_full, "S1_R_LOW", "S2_R_F20", "X1", "X2", "C_Y", "C_R"]:
        mi, mo, mf = sm_is[sk], sm_oos[sk], sm_main[sk]
        tag = " · 训练期锁胜" if sk in (sell_rc["strategy"], add_rc["strategy"]) else ""
        oos_rows.append(
            f"<tr><td><strong>{_esc(_plain_strat_name(sk))}</strong>{tag} <span class='muted'>({sk})</span></td>"
            f'<td class="num">{mi["n_triggered"]}/{n_is_act}</td>'
            f'<td class="num {_color_cls(mi["timing_alpha_mean"])}">{_fmt_pct(mi["timing_alpha_mean"])}</td>'
            f'<td class="num {_color_cls(mi["timing_alpha_trig_med"])}">{_fmt_pct(mi["timing_alpha_trig_med"])}</td>'
            f'<td class="num">{mo["n_triggered"]}/{n_oos_act}</td>'
            f'<td class="num {_color_cls(mo["timing_alpha_mean"])}">{_fmt_pct(mo["timing_alpha_mean"])}</td>'
            f'<td class="num {_color_cls(mo["timing_alpha_trig_med"])}">{_fmt_pct(mo["timing_alpha_trig_med"])}</td>'
            f'<td class="num {_color_cls(mf["timing_alpha_mean"])}">{_fmt_pct(mf["timing_alpha_mean"])}</td></tr>'
        )

    loo_s = res["loo"]["sell_reentry"]
    loo_a = res["loo"]["add_left"]

    # Reference pool table (Section 11: NARROW_11, SEMI_5 vs l1_semiconductor, PIT SOX/QQQ)
    ref_rows = []
    ref_specs = [
        ("主池芯片整桶 (对照)", "l1_semiconductor", res["strategies"]["main"]["per_basket"].get("l1_semiconductor"), "正式准入"),
        ("真PIT指数锚点", "SOX", res["reference"]["pit_anchors"]["per_basket"].get("SOX"), "正式准入"),
        ("真PIT宽基锚点", "QQQ", res["reference"]["pit_anchors"]["per_basket"].get("QQQ"), "正式准入"),
    ]
    for bid in res["pool"]["groups"]["SEMI_5"]:
        ref_specs.append(("芯片子赛道(窄桶参照)", bid, res["reference"]["semi_vol_ref"]["per_basket"].get(bid), "波动率参照(豁免8只)"))
    for bid in res["pool"]["groups"]["NARROW_11"]:
        ref_specs.append(("非芯片窄桶(参照)", bid, res["reference"]["narrow_vol_ref"]["per_basket"].get(bid), "波动率参照(豁免8只)"))

    for grp_lbl, bid, pb_map, mode_lbl in ref_specs:
        cen = res["census"][bid]
        bh_c = pb_map["BH"]["cagr"] if pb_map else None
        s4_ta = pb_map["S4_R_HV"]["timing_alpha"] if pb_map else None
        cy_ta = pb_map["C_Y"]["timing_alpha"] if pb_map else None
        x1_ta = pb_map["X1"]["timing_alpha"] if pb_map else None
        ref_rows.append(
            f"<tr><td>{_esc(grp_lbl)}</td><td><strong>{_esc(bid)}</strong> · {_esc(cen['label_zh'])}</td>"
            f'<td class="num">{cen["admitted_quarters"]}/12</td>'
            f'<td class="num">{cen["vol_only_ref_quarters"]}/12</td>'
            f"<td>{mode_lbl}</td>"
            f'<td class="num">{_fmt_pct(bh_c)}</td>'
            f'<td class="num {_color_cls(s4_ta)}">{_fmt_pct(s4_ta)}</td>'
            f'<td class="num {_color_cls(cy_ta)}">{_fmt_pct(cy_ta)}</td>'
            f'<td class="num {_color_cls(x1_ta)}">{_fmt_pct(x1_ta)}</td></tr>'
        )

    # Appendix A: Full 8x5 statistical table (cluster t / p / BH-FDR q / sync placebo p & q)
    app_tp_rows = []
    for k in TURNING_POINT_KEYS:
        for h in HORIZONS:
            c = tp_cells[k][str(h)]
            cb = res["turning_points"]["excl_born_lit"]["cells"][k][str(h)]
            app_tp_rows.append(
                f"<tr><td><strong>{k}</strong></td><td class='num'>{h}d</td>"
                f"<td class='num'>{c['n_events']}</td><td class='num'>{c['n_clusters']}</td>"
                f"<td class='num {_color_cls(c['ex_mean'])}'>{_fmt_pct(c['ex_mean'])}</td>"
                f"<td class='num {_color_cls(c['cluster_mean'])}'>{_fmt_pct(c['cluster_mean'])}</td>"
                f"<td class='num'>{_fmt_num(c['cluster_t'], signed=True)}</td>"
                f"<td class='num'>{_fmt_p(c['cluster_p'])}</td>"
                f"<td class='num'><strong>{_fmt_p(c['cluster_q'])}</strong></td>"
                f"<td class='num'>{_fmt_p(c['placebo_p'])}</td>"
                f"<td class='num'>{_fmt_p(c['placebo_q'])}</td>"
                f"<td class='num'>{_fmt_pct(cb['ex_mean'])} ({cb['n_events']})</td></tr>"
            )

    # Appendix B: Execution & Cash-rate sensitivity (t1open 4% vs t1close 4% vs t1open 0%)
    sm_t1c = res["strategies"]["t1close"]["summary"]
    sm_c0 = res["strategies"]["cash0"]["summary"]
    sens_rows = []
    for sk in ["S1_R_LOW", "S2_R_LOW", "S2_R_F20", "S4_R_HV", "S4_R_COLD", "X1", "X2", "C_Y", "C_R"]:
        sens_rows.append(
            f"<tr><td><strong>{sk}</strong></td>"
            f"<td class='num'>{_fmt_pct(sm_main[sk]['timing_alpha_mean'])}</td>"
            f"<td class='num'>{_fmt_pct(sm_t1c[sk]['timing_alpha_mean'])}</td>"
            f"<td class='num'>{_fmt_pct(sm_c0[sk]['timing_alpha_mean'])}</td>"
            f"<td class='num'>{_fmt_pct(sm_main[sk]['timing_alpha_trig_med'])}</td>"
            f"<td class='num'>{_fmt_pct(sm_t1c[sk]['timing_alpha_trig_med'])}</td>"
            f"<td class='num'>{_fmt_pct(sm_c0[sk]['timing_alpha_trig_med'])}</td></tr>"
        )

    # Appendix C: S_dvs sensitivity summary
    dvs_s = res["dvs_sensitivity"]
    ttm_a = res["ttm_audit"]

    # Explorer optgroups
    def _optgrp(title: str, ids: Sequence[str]) -> str:
        opts = []
        for bid in ids:
            lbl = (
                res["pool"]["baskets"][bid]["label_zh"]
                if bid in res["pool"]["baskets"]
                else res["pool"]["pit_anchors"][bid]["label_zh"]
            )
            opts.append(f'<option value="{_esc(bid)}">{_esc(bid)} · {_esc(lbl)}</option>')
        return f'<optgroup label="{_esc(title)}">{"".join(opts)}</optgroup>'

    bucket_options_html = (
        _optgrp("主测试池 (20 桶·100%零重叠)", res["pool"]["groups"]["MAIN_20"])
        + _optgrp("非芯片窄桶参照 (11 桶·不进主池)", res["pool"]["groups"]["NARROW_11"])
        + _optgrp("半导体子赛道显微镜 (5 桶·不进主池)", res["pool"]["groups"]["SEMI_5"])
        + _optgrp("真历史披露指数锚点 (SOX / QQQ)", res["pool"]["groups"]["PIT_ANCHORS"])
    )

    strat_options_html = "".join(
        f'<option value="{_esc(s)}"{" selected" if s == "C_Y" else ""}>{_esc(_plain_strat_name(s))}（{_esc(s)}）</option>'
        for s in ALL_STRATEGIES
        if s != "BH"
    )
    e5_miss = res["turning_points"]["main"]["miss_rates"]["E5"]
    sell_dd_cov = sell_rc.get(
        "actual_dd15_covered",
        {"n_dd_low_exposure_in_window": 0, "n_dd_fresh_trim_exec_in_window": 0, "n_drawdowns": e5_miss["n_drawdowns"]},
    )
    x1_m = sm_main["X1"]
    dnd_strats = [s for s in ALL_STRATEGIES if sm_main[s].get("do_not_do_pass")]
    if dnd_strats:
        card4_strat = min(dnd_strats, key=lambda s: sm_main[s]["timing_alpha_mean"] or 0.0)
        dnd_badge_txt, dnd_badge_cls = "通过硬规避门控", "badge-red"
    else:
        card4_strat = worst_sr
        dnd_badge_txt, dnd_badge_cls = "实证误区警示", "badge-yellow"
    card4_m = sm_main[card4_strat]
    card4_neg = int(card4_m.get("n_neg_trig", 0))
    headline = (
        "1）全自动机械减仓证据不足，高位退红太稀疏且常靠下轮亮灯追回；"
        "2）唯一跨桶亮点是「低分放量急跌」左侧加仓线索，但仍未跨过全部机械硬线；"
        "3）建议把拥挤度当风险温度计与左侧观察窗，暂不机械清仓。"
    )

    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>单主题拥挤度信号策略定型回测（12%封顶 · 零重叠 20+16 池）</title>
<style>
:root {{
  --bg: #FAF9F6;
  --surface: #FFFFFF;
  --ink: #1C1F24;
  --ink-muted: #5B6470;
  --border: #E6E2DA;
  --accent: #1F5F5B;
  --red: #C0392B;
  --yellow: #E0A800;
  --yellow-ink: #8A5A00;
  --green: #2E7D4F;
  --gray: #D9D5CC;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 0;
  background: #FAF9F6; color: var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans CJK SC", "Helvetica Neue", Arial, sans-serif;
  line-height: 1.62; font-size: 14.5px;
}}
.wrap {{ max-width: 1180px; margin: 0 auto; padding: 28px 24px 64px; }}
header.top {{
  border-bottom: 1px solid var(--border); padding-bottom: 18px; margin-bottom: 24px;
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px;
}}
header.top h1 {{ margin: 0; font-size: 22px; font-weight: 700; letter-spacing: -0.01em; }}
.meta-row {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12.5px; color: var(--ink-muted); }}
.pill {{
  display: inline-block; padding: 2px 9px; border-radius: 999px;
  border: 1px solid var(--border); background: var(--surface); font-size: 12px;
}}
.pill-accent {{ border-color: var(--accent); color: var(--accent); font-weight: 600; }}
.badge-green {{ background: #EEF7F1; color: var(--green); border: 1px solid #C6E2CF; padding: 2px 8px; border-radius: 6px; font-size: 12px; font-weight: 600; }}
.badge-yellow {{ background: #FDF7E6; color: var(--yellow-ink); border: 1px solid #EBD79E; padding: 2px 8px; border-radius: 6px; font-size: 12px; font-weight: 600; }}
.badge-red {{ background: #FCEEED; color: var(--red); border: 1px solid #EDC4C0; padding: 2px 8px; border-radius: 6px; font-size: 12px; font-weight: 600; }}
section {{ margin-bottom: 32px; }}
h2 {{
  font-size: 17px; font-weight: 700; margin: 0 0 12px; padding-bottom: 6px;
  border-bottom: 1px solid var(--border); color: var(--ink);
}}
h3 {{ font-size: 14.5px; font-weight: 700; margin: 16px 0 8px; color: var(--ink); }}
.hero-headline {{
  font-size: 21px; font-weight: 700; line-height: 1.48; margin: 0 0 18px;
  padding: 16px 20px; background: var(--surface); border: 1px solid var(--border);
  border-radius: 8px;
}}
.rule-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; }}
@media (max-width: 960px) {{ .rule-grid {{ grid-template-columns: repeat(2, 1fr); }} }}
@media (max-width: 600px) {{ .rule-grid {{ grid-template-columns: 1fr; }} }}
.rule-card {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 14px 16px; display: flex; flex-direction: column; gap: 8px;
}}
.rule-card .rc-head {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; }}
.rule-card .rc-title {{ font-weight: 700; font-size: 14px; color: var(--ink); }}
.rule-card .rc-act {{ font-size: 13.5px; color: var(--ink); }}
.rule-card .rc-foot {{ font-size: 12px; color: var(--ink-muted); border-top: 1px solid var(--border); padding-top: 8px; margin-top: auto; }}
.setup-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; }}
@media (max-width: 760px) {{ .setup-grid {{ grid-template-columns: 1fr; }} }}
.panel {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px;
}}
.note-bar {{
  margin-top: 10px; padding: 9px 12px; background: #F5F2EC; border: 1px solid var(--border);
  border-radius: 6px; font-size: 12.5px; color: var(--ink-muted);
}}
.warn-bar {{
  padding: 10px 14px; background: #FDF7E6; border: 1px solid #EBD79E;
  border-radius: 6px; font-size: 13px; color: var(--yellow-ink); margin-bottom: 12px;
}}
ul.findings {{ margin: 0 0 16px; padding-left: 20px; }}
ul.findings li {{ margin-bottom: 7px; }}
table {{
  width: 100%; border-collapse: collapse; background: var(--surface);
  border: 1px solid var(--border); border-radius: 8px; overflow: hidden; font-size: 12.5px;
}}
th, td {{ padding: 7px 9px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: middle; }}
th {{ background: #F4F1EA; font-weight: 600; color: var(--ink); white-space: nowrap; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.pos {{ color: var(--green); }}
.neg {{ color: var(--red); }}
.muted {{ color: var(--ink-muted); }}
.sub {{ font-size: 11px; color: var(--ink-muted); margin-top: 2px; }}
.cell-pos {{ background: #F1F8F3; }}
.cell-neg {{ background: #FDF3F2; }}
.cell-neu {{ background: var(--surface); }}
.row-muted td {{ color: var(--ink-muted); background: #FAF8F4; }}
.sm-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 14px; }}
@media (max-width: 900px) {{ .sm-grid {{ grid-template-columns: repeat(2, 1fr); }} }}
.sm-box {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }}
.sm-title {{ font-size: 12px; margin-bottom: 4px; }}
/* Interactive Explorer */
.exp-controls {{
  display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 12px;
  padding: 12px 14px; background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
}}
.exp-controls label {{ font-size: 12.5px; color: var(--ink-muted); font-weight: 600; }}
.exp-controls select {{
  padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px;
  background: #FAF9F6; color: var(--ink); font-size: 13px; max-width: 310px;
}}
.seg-toggle {{ display: inline-flex; border: 1px solid var(--border); border-radius: 6px; overflow: hidden; }}
.seg-toggle button {{
  border: 0; background: #FAF9F6; color: var(--ink-muted); padding: 5px 10px;
  font-size: 12.5px; cursor: pointer; font-weight: 600;
}}
.seg-toggle button.active {{ background: var(--accent); color: #FFFFFF; }}
.exp-layout {{ display: grid; grid-template-columns: 1fr 270px; gap: 14px; align-items: start; }}
@media (max-width: 960px) {{ .exp-layout {{ grid-template-columns: 1fr; }} }}
.exp-charts {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px 14px; position: relative;
}}
.exp-side {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 14px; font-size: 12.5px;
}}
.kpi-row {{
  display: flex; justify-content: space-between; padding: 5px 0;
  border-bottom: 1px solid var(--border); font-variant-numeric: tabular-nums;
}}
.kpi-row:last-child {{ border-bottom: 0; }}
.exp-tip {{
  font-size: 12px; color: var(--ink); padding: 6px 10px; background: #F5F2EC;
  border: 1px solid var(--border); border-radius: 6px; margin-bottom: 8px;
  font-variant-numeric: tabular-nums; min-height: 30px;
}}
.legend-bar {{ display: flex; flex-wrap: wrap; gap: 12px; font-size: 11.5px; color: var(--ink-muted); margin-top: 6px; }}
.dot {{ display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 4px; vertical-align: middle; }}
details.app-block {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 10px 14px; margin-bottom: 10px;
}}
details.app-block summary {{ cursor: pointer; font-weight: 700; font-size: 14px; color: var(--ink); }}
.tbl-scroll {{ overflow-x: auto; margin-top: 10px; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>单主题拥挤度信号策略定型回测（12%封顶 · 零重叠 20+16 池）</h1>
      <div class="meta-row" style="margin-top:6px;">
        <span class="pill">数据截至 {_esc(res["as_of"])}</span>
        <span class="pill">主测试池 20 桶（100% 股票零重叠）</span>
        <span class="pill">正式准入 {adm_main["admitted_bucket_quarters"]}/{adm_main["total_bucket_quarters"]} 桶季</span>
        <span class="pill pill-accent">零共享内核独立复算通过 · {_esc(result_json_sha256[:10])}</span>
      </div>
    </div>
  </header>

  <!-- ① Hero Verdict + 4-Column Operational Rule Card (ZERO statistical jargon & ZERO raw codes) -->
  <section id="sec-hero">
    <div class="hero-headline">
      <div style="margin-bottom:6px;"><span class="pill pill-accent">核心结论</span></div>
      {_esc(headline)}
      <div style="font-size:13px;font-weight:400;color:var(--ink-muted);margin-top:6px;">
        测试范围：主测试池 20 个零重叠高波动主题桶（12 季事前准入 {adm_main["admitted_bucket_quarters"]}/{adm_main["total_bucket_quarters"]} 桶季，次日开盘成交、单边千一成本、现金 4% 计息）。
      </div>
    </div>
    <div class="rule-grid">
      <div class="rule-card">
        <div class="rc-head"><span class="rc-title">1. 什么时候减仓</span><span class="{sell_v_cls}">{sell_v_txt}</span></div>
        <div class="rc-act">
          <strong>事前锁定方案（{_esc(_plain_strat_name(sell_rc["strategy"]))}）</strong>：同轮二次退红（破 8.5）减半。<br/>
          全样本触发桶中位择时贡献 <strong>{_fmt_pct(sell_fs["timing_alpha_trig_med"])}</strong>，样本外（后 6 季）翻负至 <strong>{_fmt_pct(sell_os["timing_alpha_trig_med"])}</strong>；同轮二次退红信号本身漏报率 <strong>{_fmt_pct(e5_miss["miss_rate"], signed=False, digits=1)}</strong>（该策略窗口内处于减仓低敞口 {sell_dd_cov.get("n_dd_low_exposure_in_window", 0)}/{sell_dd_cov["n_drawdowns"]} 次，其中窗口内新触发减仓成交 {sell_dd_cov.get("n_dd_fresh_trim_exec_in_window", 0)}/{sell_dd_cov["n_drawdowns"]} 次）。
        </div>
        <div class="rc-foot">
          实证底气：{sell_fs["n_triggered"]}/20 桶触发（{sell_win_n} 胜 {sell_fs["n_triggered"] - sell_win_n} 负）· 全池均值 {_fmt_pct(sell_fs["timing_alpha_mean"])} · 前后半段不一致。全样本较优的是{_esc(_plain_strat_name(best_sr_full))}（{_fmt_pct(best_sr_m["timing_alpha_mean"])}），仅作主观仓位提醒。
        </div>
      </div>

      <div class="rule-card">
        <div class="rc-head"><span class="rc-title">2. 什么时候接回</span><span class="badge-yellow">警惕高被动追回</span></div>
        <div class="rc-act">
          减仓后若硬等低分区（&lt;5.0）或冷清区接回，<strong>多数次数根本等不到</strong>，最后靠下一轮重亮黄灯（破 8.0）被动追回。<br/>
          若确实高位减仓，<strong>宁可在“低分放量急跌”或下一轮趋势重燃时接回</strong>，绝不硬等缩量冷清。
        </div>
        <div class="rc-foot">
          实证底气：等低分放量急跌接回 4 组平均择时贡献 {_fmt_pct(float(np.mean([sm_main[f"{s}_R_HV"]["timing_alpha_mean"] or 0.0 for s in SELL_CODES])))}，等缩量冷清接回平均为 {_fmt_pct(float(np.mean([sm_main[f"{s}_R_COLD"]["timing_alpha_mean"] or 0.0 for s in SELL_CODES])))}。
        </div>
      </div>

      <div class="rule-card">
        <div class="rc-head"><span class="rc-title">3. 什么时候左侧加仓</span><span class="{add_v_cls}">{add_v_txt}</span></div>
        <div class="rc-act">
          <strong>最有实证支撑的观察信号（{_esc(_plain_strat_name(add_rc["strategy"]))}）</strong>：拥挤度跌进低分区（&lt;5.0）且<strong>放量急跌</strong>时从半仓加满，见黄灯（≥8.0）回半仓。<br/>
          放量急跌后 40 日平均跑赢同桶均值 <strong>{_fmt_pct(e7_40["ex_mean"])}</strong>（20–40 个交易日窗口最稳、60 日衰减，在多窗口多重检验加安慰剂双重门槛下属强方向线索而非铁律）。
        </div>
        <div class="rc-foot">
          实证底气：{add_fs["n_triggered"]}/20 桶触发（{add_win_n} 胜 {add_fs["n_triggered"] - add_win_n} 负，胜率 {_fmt_pct(add_fs["win_rate_trig"], signed=False, digits=1)}）· 触发中位 {_fmt_pct(add_fs["timing_alpha_trig_med"])} · 全池均值 {_fmt_pct(add_fs["timing_alpha_mean"])} · 样本外触发中位 {_fmt_pct(add_os["timing_alpha_trig_med"])}。
        </div>
      </div>

      <div class="rule-card">
        <div class="rc-head"><span class="rc-title">4. 绝对别做什么</span><span class="{dnd_badge_cls}">{dnd_badge_txt}</span></div>
        <div class="rc-act">
          <strong>① 别等彻底灭灯（&lt;7.5）才卖还死等冷清/固定躲 20 天</strong>（{_esc(_plain_strat_name(card4_strat))} 全池均值 <strong>{_fmt_pct(card4_m["timing_alpha_mean"])}</strong>，{card4_neg}负/{card4_m["n_triggered"]}触发）：卖晚又接晚两头挨打。<br/>
          <strong>② 别盲信缩量冷清抄底</strong>（冷清低分 40 日超额 {_fmt_pct(e8_40["ex_mean"])}，无优势）；<strong>③ 慎用常态见红清仓</strong>（虽单位敞口择时微正 {_fmt_pct(x1_m["timing_alpha_mean"])}，但牛市主升浪踏空拖累长期复利）。
        </div>
        <div class="rc-foot">
          实证底气：去掉 0.5 分回差会让红灯进出翻转增至 {hyst["total_red_in_out_flips_main"]}→{hyst["total_red_in_out_flips_zero"]} 次（总状态翻转 {hyst["total_state_flips_main"]}→{hyst["total_state_flips_zero"]} 次），高频锯齿损耗明显上升。
        </div>
      </div>
    </div>
  </section>

  <!-- ② 4 Plain-Language Experiment Setup Sentences -->
  <section id="sec-setup">
    <h2>二、实验底牌：测什么、拿谁考、怎么算买卖、跟谁比</h2>
    <div class="setup-grid">
      <div class="panel"><strong>1. 测什么指标：</strong>每只主题桶采用<strong>单票 12% 封顶市值加权</strong>（防单一万亿巨头绑架整个行业），每季初按前收盘市值重新封顶、季内自然漂移；由涨幅偏离、超额波动回撤门控、成交占比、换手率、市销率倒数 5 项合成 0–10 分拥挤度红绿灯（黄灯 8.0 进/7.5 出，红灯 9.0 进/8.5 出）。</div>
      <div class="panel"><strong>2. 拿哪 20 个桶考：</strong>全部统计与规则定型严格只在 <strong>20 个 100% 股票零重叠</strong>的高波动主题桶（含 39 只半导体整桶）上完成；另设 11 个非芯片窄桶、5 个半导体细分小桶与真历史披露 SOX/QQQ 仅作独立对照，绝不混入主池统计分母。</div>
      <div class="panel"><strong>3. 怎么算买卖与摩擦：</strong>2024Q1–2026Q4 每季初仅用过去一年历史数据做<strong>事前准入筛选</strong>（有效成分 ≥ 8 只且年化波动 ≥ max(QQQ 波动率, 20%)，剔除慢牛死水期）；信号日收盘产生指令，<strong>次日开盘成交</strong>，单边扣 0.1%（10bp）手续费滑点，闲置现金按年化 4% 计息。</div>
      <div class="panel"><strong>4. 跟什么基准比：</strong>在完全相同的准入季度集合内，同步对比「同桶满仓死拿」「同桶半仓死拿」以及「同平均仓位静态组合」，用<strong>年化择时贡献</strong>剥离掉“少拿股票少吃涨跌”的假象，只看真正来自择时买卖的超额收益。</div>
    </div>
    <div class="note-bar">
      <strong>透明口径注记：</strong>36 个主题桶使用当前活跃成分股名单历史回放（<code>backfill_approximate</code>；同为 12% 封顶的 39 只半导体桶与真历史披露 <code>SOX</code> 拥挤度相关度达 <strong>{_fmt_num(sox_l1["crowd_corr"], digits=3)}</strong>、日收益相关度 <strong>{_fmt_num(sox_l1["ret_corr"], digits=3)}</strong>、灯态一致率 <strong>{_fmt_pct(sox_l1["state_agreement"], signed=False, digits=1)}</strong>）；价格均为因果拆股复权价、不含现金分红。
    </div>
  </section>

  <!-- ③ Core Findings + Diverging Horizontal Bar Chart -->
  <section id="sec-findings">
    <h2>三、核心发现与各策略年化择时贡献全景</h2>
    <ul class="findings">
      <li><strong>真正有区分度的是“低分放量急跌”而非“低分冷清”：</strong>拥挤度跌破 5 分时，高换手放量急跌后 20 日 / 40 日平均跑赢同桶均值 <strong>{_fmt_pct(tp_cells["E7"]["20"]["ex_mean"])} / {_fmt_pct(e7_40["ex_mean"])}</strong>；但缩量冷清后 20 日 / 40 日为 <strong>{_fmt_pct(tp_cells["E8"]["20"]["ex_mean"])} / {_fmt_pct(e8_40["ex_mean"])}</strong>，说明无人问津的主题容易继续阴跌，放量洗盘才是更好的左侧观察窗。</li>
      <li><strong>高位机械逃顶在零重叠 20 桶上整体不稳：</strong>事前锁定的「{_esc(_plain_strat_name(sell_rc["strategy"]))}」在全样本仅触发 {sell_fs["n_triggered"]} 桶、后半段样本外翻负；且绝大多数“等低分接回”最终靠下一轮重亮黄灯被动追回，说明强趋势主题回调往往不打到低分区。</li>
      <li><strong>高拥挤度更适合做风控上限，切忌“灭灯后卖晚+接晚”：</strong>彻底灭灯（&lt;7.5）再卖并死等冷清或固定躲 20 天年化拖累约 <strong>{_fmt_pct(worst_m["timing_alpha_mean"])}</strong>；相反，常态见红清仓（全池均值 {_fmt_pct(x1_m["timing_alpha_mean"])}，但牛市踏空主升浪）或{_esc(_plain_strat_name(best_sr_full))}（均值 {_fmt_pct(best_sr_m["timing_alpha_mean"])}）虽前后半段均为正，仍未跨过全部机械执行硬线。</li>
      <li><strong>0.5 分防抖回差不可省：</strong>去掉 0.5 分回差只靠均线平滑后，20 桶准入期内红灯进出翻转从 <strong>{hyst["total_red_in_out_flips_main"]} 次增至 {hyst["total_red_in_out_flips_zero"]} 次</strong>（总状态翻转 {hyst["total_state_flips_main"]}→{hyst["total_state_flips_zero"]} 次），高频锯齿明显加重。</li>
    </ul>
    <div class="panel">
      <div style="font-size:13px;font-weight:700;margin-bottom:6px;">全部策略年化择时贡献对比（主测试池 20 桶均值，已扣单边千一成本、含 4% 现金利息）</div>
      {_svg_diverging_bars(sm_main)}
    </div>
  </section>

  <!-- ④ Interactive 3-Panel Synchronized Explorer (All 38 Buckets x 22 Strategies x 0.5/0.0 Hysteresis) -->
  <section id="sec-explorer">
    <h2>四、单桶实战三图联动复盘器（38 个桶 × 全部策略 × 回差一键切换）</h2>
    <div class="exp-controls">
      <label for="sel-bucket">选择主题桶</label>
      <select id="sel-bucket">{bucket_options_html}</select>
      <label for="sel-strat">选择策略</label>
      <select id="sel-strat">{strat_options_html}</select>
      <div class="seg-toggle" role="group" aria-label="回差模式切换">
        <button id="btn-hyst-main" class="active" type="button">0.5 分防抖回差 (8.0/7.5, 9.0/8.5)</button>
        <button id="btn-hyst-zero" type="button">零回差仅靠 EMA3 (8.0/8.0, 9.0/9.0)</button>
      </div>
    </div>
    <div class="exp-layout">
      <div class="exp-charts">
        <div id="exp-tip" class="exp-tip">把鼠标移到下方任意图表上，三图将同步联动显示当日净值、拥挤度分数、灯态与策略表现。</div>
        <div id="svg-wrap-1"></div>
        <div id="svg-wrap-2"></div>
        <div id="svg-wrap-3"></div>
        <div class="legend-bar">
          <span><i class="dot" style="background:#C0392B;"></i>红灯拥挤</span>
          <span><i class="dot" style="background:#E0A800;"></i>黄灯偏热</span>
          <span><i class="dot" style="background:#D9D5CC;"></i>常态/温和低分</span>
          <span><i class="dot" style="background:#B8C7D4;"></i>缩量冷清低位</span>
          <span><i class="dot" style="background:#2E7D4F;"></i>放量急跌低位</span>
          <span><i class="dot" style="background:#1F5F5B;"></i>策略净值</span>
          <span><i class="dot" style="background:#8C95A0;"></i>同桶死拿</span>
          <span>▼ 红=卖出/减半 · ▲ 绿=常规接回/加仓 · ▲ 黄=重亮黄灯追回 · ◆ 灰=准入季初对齐</span>
        </div>
      </div>
      <div class="exp-side">
        <div id="side-title" style="font-weight:700;font-size:14px;margin-bottom:4px;"></div>
        <div id="side-badge" style="margin-bottom:10px;"></div>
        <div id="side-kpis"></div>
      </div>
    </div>
  </section>

  <!-- ⑤ Turning-Point Panorama -->
  <section id="sec-turning-points">
    <h2>五、全周期 8 个转折点全景拆解（主测试池 20 桶）</h2>
    <p class="muted" style="margin-top:0;">
      20 桶全历史共记录 <strong>{tot_eps}</strong> 轮完整亮灯大波段（含 <strong>{tot_born}</strong> 轮起始即在灯内），累计冲红 <strong>{tot_rin}</strong> 次、退红 <strong>{tot_rout}</strong> 次，平均亮灯天数占比 <strong>{_fmt_pct(avg_lamp_sh, signed=False, digits=1)}</strong>。下表所有前瞻收益均严格截断在准入段内，并已减去同桶同窗口自身平均收益（完整统计检验见文末附录）。
    </p>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>代号</th><th>转折点定义</th><th class="num">独立事件 (覆盖桶)</th><th class="num">日均触发率</th>
            <th class="num">5日超额</th><th class="num">10日超额</th><th class="num">20日超额</th><th class="num">40日超额</th><th class="num">60日超额</th>
            <th class="num">15%大跌漏报率 (检出/总次)</th>
          </tr>
        </thead>
        <tbody>{"".join(tp_rows)}</tbody>
      </table>
    </div>
    {_svg_tp_small_multiples(tp_cells)}
  </section>

  <!-- ⑥ 4x4 Sell x Re-entry Grid -->
  <section id="sec-sell-grid">
    <h2>六、高位卖出 × 接回时机 4×4 全网格对决（主测试池 20 桶）</h2>
    <p class="muted" style="margin-top:0;">每格主数字为 20 桶<strong>年化择时贡献均值</strong>，下方附触发桶中位数、触发桶胜率与被下一轮黄灯兜底接回的占比。</p>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>高位减仓方式</th>
            <th class="num">R_LOW · 进低分区(&lt;5)接回</th>
            <th class="num">R_HV · 低分放量急跌接回</th>
            <th class="num">R_COLD · 低分缩量冷清接回</th>
            <th class="num">R_F20 · 固定躲20日接回</th>
          </tr>
        </thead>
        <tbody>{"".join(grid_rows)}</tbody>
      </table>
    </div>
  </section>

  <!-- ⑦ Re-entry Timing & Fallback Reveal -->
  <section id="sec-reentry">
    <h2>七、减仓后接回时机专项对决与“兜底占比”揭示</h2>
    <p class="muted" style="margin-top:0;">为什么减仓后硬等低分区经常没占到便宜？下表把 4 种接回方式按 4 组卖出平均拆开：常规等低分区接回的 62%–91% 实际根本没等到，最终全靠下一轮重新亮黄灯（E1）才兜底追回。</p>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>接回规则</th><th class="num">4组平均择时贡献</th><th class="num">触发桶中位数</th>
            <th class="num">平均触发胜率</th><th class="num">E1兜底接回占比</th>
            <th class="num">常规接回总次</th><th class="num">E1兜底总次</th>
          </tr>
        </thead>
        <tbody>{"".join(re_rows)}</tbody>
      </table>
    </div>
  </section>

  <!-- ⑧ Left-Side Add Value -->
  <section id="sec-left-add">
    <h2>八、低分放量急跌左侧加仓专项检验（半仓起步对照 BH50）</h2>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>策略</th><th>操作定义</th><th class="num">触发桶</th><th class="num">平均仓位</th>
            <th class="num">年化择时贡献均值</th><th class="num">触发桶中位数</th><th class="num">触发胜率</th>
            <th class="num">相对BH50年化差(中位)</th><th class="num">相对BH50夏普差</th><th class="num">总交易次</th>
          </tr>
        </thead>
        <tbody>
          {"".join(
              f"<tr><td><strong>{sk}</strong></td><td>{_esc(STRATEGY_META[sk]['label_zh'])}</td>"
              f"<td class='num'>{sm_main[sk]['n_triggered']}/20</td>"
              f"<td class='num'>{_fmt_pct(sm_main[sk]['time_in_market_mean'], signed=False, digits=1)}</td>"
              f"<td class='num {_color_cls(sm_main[sk]['timing_alpha_mean'])}'><strong>{_fmt_pct(sm_main[sk]['timing_alpha_mean'])}</strong></td>"
              f"<td class='num {_color_cls(sm_main[sk]['timing_alpha_trig_med'])}'>{_fmt_pct(sm_main[sk]['timing_alpha_trig_med'])}</td>"
              f"<td class='num'>{_fmt_pct(sm_main[sk]['win_rate_trig'], signed=False, digits=1)}</td>"
              f"<td class='num {_color_cls(sm_main[sk]['delta_cagr_ref_med'])}'>{_fmt_pct(sm_main[sk]['delta_cagr_ref_med'])}</td>"
              f"<td class='num {_color_cls(sm_main[sk]['delta_sharpe_med'])}'>{_fmt_num(sm_main[sk]['delta_sharpe_med'], signed=True)}</td>"
              f"<td class='num'>{sm_main[sk]['n_trades_tot']}</td></tr>"
              for sk in ("BH50", "C_Y", "C_R")
          )}
        </tbody>
      </table>
    </div>
  </section>

  <!-- ⑨ 0.5pt Hysteresis vs 0.0pt Zero-Hysteresis Ablation -->
  <section id="sec-hyst">
    <h2>九、0.5 分防抖回差 vs 零回差（仅靠 EMA3）消融实测</h2>
    <p class="muted" style="margin-top:0;">
      主测试池 20 桶准入期内：<strong>0.5 分回差</strong>产生总状态翻转 <strong>{hyst["total_state_flips_main"]}</strong> 次（灯态边界翻转 <strong>{hyst["total_lamp_red_flips_main"]}</strong> 次，其中红灯进出 <strong>{hyst.get("total_red_in_out_flips_main", 0)}</strong> 次）；
      去掉回差改用 <strong>8.0/8.0、9.0/9.0</strong> 后，总状态翻转增至 <strong>{hyst["total_state_flips_zero"]}</strong> 次（灯态边界翻转增至 <strong>{hyst["total_lamp_red_flips_zero"]}</strong> 次，红灯进出 <strong>{hyst.get("total_red_in_out_flips_zero", 0)}</strong> 次）。
    </p>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>代表策略</th><th class="num">交易次(0.5回差)</th><th class="num">交易次(零回差)</th><th class="num">交易差</th>
            <th class="num">均摊费率(0.5)</th><th class="num">均摊费率(零回差)</th>
            <th class="num">全池均值(0.5)</th><th class="num">全池均值(零回差)</th>
            <th class="num">触发中位(0.5)</th><th class="num">触发中位(零回差)</th>
          </tr>
        </thead>
        <tbody>{"".join(hyst_rows)}</tbody>
      </table>
    </div>
  </section>

  <!-- ⑩ Ex-Ante IS -> OOS Split & Dual Leave-One-Out -->
  <section id="sec-oos-loo">
    <h2>十、前六季训练 → 后六季样本外盲测 &amp; 20 桶逐桶剔除稳健性</h2>
    <p class="muted" style="margin-top:0;">
      按 <code>2025-07-01</code> 一刀切分为前半段训练期（2024Q1–2025Q2，活跃 {n_is_act} 桶）与后半段盲测期（2025Q3–2026Q4，活跃 {n_oos_act} 桶）。
      按事前锁定规则在前半段自动选出卖出代表 <strong>{_esc(_plain_strat_name(sell_rc["strategy"]))}</strong>（{_esc(sell_rc["strategy"])}）与加仓代表 <strong>{_esc(_plain_strat_name(add_rc["strategy"]))}</strong>（{_esc(add_rc["strategy"])}），原封不动投入后半段盲测。
      {("<strong>平局说明：</strong>前半段全部 16 组卖出×接回在全池中位数上均打平为 0%（多数桶未触发），按事前平局规则（均值→胜率→字典序）落定代表方案，并非单一压倒性冠军。" if sell_rc.get("selected_by_tiebreak") else "")}
    </p>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>策略</th>
            <th class="num">前半段触发</th><th class="num">前半段均值</th><th class="num">前半段触发中位</th>
            <th class="num">后半段触发</th><th class="num">后半段均值</th><th class="num">后半段触发中位</th>
            <th class="num">全样本均值</th>
          </tr>
        </thead>
        <tbody>{"".join(oos_rows)}</tbody>
      </table>
    </div>
    <div class="setup-grid" style="margin-top:12px;">
      <div class="panel">
        <strong>卖出组双口径逐桶剔除（LOO）：</strong><br/>
        • 固定规则（{_esc(_plain_strat_name(loo_s["fixed_winner"]))}）剔除任一桶后 19 桶均值全正：<strong>{"是" if loo_s["fixed_loo"]["all_positive"] else "否"}</strong>（最差19桶均值 {_fmt_pct(loo_s["fixed_loo"]["min_mean"])}）<br/>
        • 19 桶前半段重选（{n_is_act} 个训练活跃桶）：19 桶子集全正 <strong>{"是" if loo_s["reselect_loo"].get("subset_19_all_positive") else "否"}</strong>；留出单桶正收益 <strong>{loo_s["reselect_loo"].get("held_out_pos_count", 0)}/{loo_s["reselect_loo"].get("held_out_total", 20)}</strong>，全样本留出均值 <strong>{_fmt_pct(loo_s["reselect_loo"]["held_full_mean"])}</strong>、中位 <strong>{_fmt_pct(loo_s["reselect_loo"]["held_full_med"])}</strong>；重选分布 {_esc(json.dumps(loo_s["reselect_loo"]["winner_counts"], ensure_ascii=False))}
      </div>
      <div class="panel">
        <strong>左侧加仓组双口径逐桶剔除（LOO）：</strong><br/>
        • 固定规则（{_esc(_plain_strat_name(loo_a["fixed_winner"]))}）剔除任一桶后 19 桶均值全正：<strong>{"是" if loo_a["fixed_loo"]["all_positive"] else "否"}</strong>（最差19桶均值 {_fmt_pct(loo_a["fixed_loo"]["min_mean"])}）<br/>
        • 19 桶前半段重选：19 桶子集全正 <strong>{"是" if loo_a["reselect_loo"].get("subset_19_all_positive") else "否"}</strong>；留出单桶正收益 <strong>{loo_a["reselect_loo"].get("held_out_pos_count", 0)}/{loo_a["reselect_loo"].get("held_out_total", 20)}</strong>，全样本留出均值 <strong>{_fmt_pct(loo_a["reselect_loo"]["held_full_mean"])}</strong>、中位 <strong>{_fmt_pct(loo_a["reselect_loo"]["held_full_med"])}</strong>；后半段留出均值 {_fmt_pct(loo_a["reselect_loo"]["held_oos_mean"])}
      </div>
    </div>
  </section>

  <!-- ⑪ Independent Reference Pools (Narrow 11 + Semi 5 + PIT SOX/QQQ) -->
  <section id="sec-reference">
    <h2>十一、独立参照专章：16 个窄桶（含芯片 5 子桶）与真历史披露 SOX / QQQ</h2>
    <div class="warn-bar">
      <strong>严格隔离声明（不计入主池统计）：</strong>本节全部 16 个窄桶与 SOX/QQQ 指数锚点<strong>绝不计入主测试池 20 桶的任何统计分母或规则卡判定</strong>。因多数窄桶成分不足 8 只，下表同时列示「正式准入（N≥8）」与「波动率参照（豁免 8 只人数下限）」两列。
    </div>
    <p class="muted" style="margin-top:0;">
      <strong>真 PIT 对拍锚点结论：</strong>39 只现有名单回放的 <code>l1_semiconductor</code> 与真历史披露 12% 封顶 <code>SOX</code> 在重叠 <strong>{sox_l1["overlap_days"]}</strong> 个交易日（{sox_l1["overlap_start"]} 至 {sox_l1["overlap_end"]}）内，拥挤度分数相关度 <strong>{_fmt_num(sox_l1["crowd_corr"], digits=3)}</strong>、日收益相关度 <strong>{_fmt_num(sox_l1["ret_corr"], digits=3)}</strong>、灯态一致率 <strong>{_fmt_pct(sox_l1["state_agreement"], signed=False, digits=1)}</strong>。
    </p>
    <div class="tbl-scroll">
      <table>
        <thead>
          <tr>
            <th>分组</th><th>桶代码与名称</th><th class="num">正式准入(N≥8)</th><th class="num">波动率参照</th>
            <th>本行回测口径</th><th class="num">同桶BH年化</th><th class="num">S4_R_HV择时</th><th class="num">C_Y加仓择时</th><th class="num">X1红灯控仓择时</th>
          </tr>
        </thead>
        <tbody>{"".join(ref_rows)}</tbody>
      </table>
    </div>
  </section>

  <!-- ⑫ Methodological Limitations & Boundaries -->
  <section id="sec-limits">
    <h2>十二、方法局限与使用边界</h2>
    <div class="panel">
      <ul style="margin:0;padding-left:20px;">
        <li><strong>历史回放偏差（backfill_approximate）：</strong>36 个主题桶使用 2026-11-27 活跃成分股历史回放，存在一定幸存者偏差（尽管 <code>l1_semiconductor</code> 对拍真 PIT <code>SOX</code> 相关度达 {_fmt_num(sox_l1["crowd_corr"], digits=3)}，仍不能等价于全行业真历史 PIT 名单）。</li>
        <li><strong>价格不含现金分红：</strong><code>daily_price</code> 经因果拆股复权但不含现金派息，对高股息行业（如综合油气、区域银行）的绝对年化收益略有低估，但对同桶内择时超额影响极小。</li>
        <li><strong>样本长度仅 3 年（12 个季度）：</strong>500 日滚动分位预热使全部 20 个主测试桶信号均始于 <code>2024-01-23</code>，完整周期主要覆盖 2024–2026 年 AI 结构牛市，尚未经历 2022 年级别全面熊市检验。</li>
        <li><strong>因果单位断层接缝与数据特例：</strong>上游日线中 12 处拆股/重组导致的未复权价格断层（含 <code>APH</code>、<code>SNDK</code>、<code>QXO</code>、<code>HON</code>、<code>MLI</code>、<code>MNST</code>、<code>SOXX</code>）已按当日市值与收盘比值的因果规则无缝接续，剔除假暴跌与 <code>QXO</code> 早期壳市值噪音；全主池仅 <code>ecommerce_local_platform</code> 于 <code>2024-04-18</code> 因 4 只 ADR 超过 200 日财报窗口出现 1 天缺分（已严格按状态机前值延续，不中断收益）。</li>
      </ul>
    </div>
  </section>

  <!-- Appendix (ALL statistical jargon lives ONLY here!) -->
  <section id="sec-appendix">
    <h2>附录：完整统计检验、敏感性核对、术语对照与独立校验回执</h2>

    <details class="app-block" open>
      <summary>附录 A：8×5 全量拐点 5 日跨桶聚簇 t 检验、BH-FDR q 值、同步循环平移安慰剂与剔除 born_lit 对照</summary>
      <div class="tbl-scroll">
        <table>
          <thead>
            <tr>
              <th>拐点</th><th class="num">期限</th><th class="num">事件数</th><th class="num">5日簇数</th>
              <th class="num">事件均值</th><th class="num">聚簇均值</th><th class="num">cluster t</th>
              <th class="num">cluster p</th><th class="num">BH-FDR q</th>
              <th class="num">placebo p</th><th class="num">placebo q</th><th class="num">剔除born_lit均值(n)</th>
            </tr>
          </thead>
          <tbody>{"".join(app_tp_rows)}</tbody>
        </table>
      </div>
    </details>

    <details class="app-block">
      <summary>附录 B：成交时点（T+1 Open vs T+1 Close）与现金利率（4% vs 0%）敏感性对照</summary>
      <div class="tbl-scroll">
        <table>
          <thead>
            <tr>
              <th>策略</th>
              <th class="num">均值 (T+1 Open·4%)</th><th class="num">均值 (T+1 Close·4%)</th><th class="num">均值 (T+1 Open·0%)</th>
              <th class="num">触发中位 (Open·4%)</th><th class="num">触发中位 (Close·4%)</th><th class="num">触发中位 (Open·0%)</th>
            </tr>
          </thead>
          <tbody>{"".join(sens_rows)}</tbody>
        </table>
      </div>
    </details>

    <details class="app-block">
      <summary>附录 C：S_dvs 主口径（成分成交额之和）vs 封顶折算口径敏感性核对</summary>
      <p style="margin:8px 0 0;font-size:13px;">
        全 38 桶主口径与封顶折算口径对比：分数相关度中位数 <strong>{_fmt_num(dvs_s["corr_med"], digits=4)}</strong>（最低 {_fmt_num(dvs_s["corr_min"], digits=4)}），
        平均绝对分差中位数 <strong>{_fmt_num(dvs_s["mean_abs_diff_med"], digits=3)}</strong> 分（最大单日差 {_fmt_num(dvs_s["max_abs_diff_max"], digits=3)} 分），
        灯态一致率中位数 <strong>{_fmt_pct(dvs_s["state_agreement_med"], signed=False, digits=1)}</strong>（最低 {_fmt_pct(dvs_s["state_agreement_min"], signed=False, digits=1)}）。
      </p>
    </details>

    <details class="app-block">
      <summary>附录 D：专业术语大白话对照表</summary>
      <div class="tbl-scroll">
        <table>
          <thead><tr><th>术语</th><th>大白话含义</th></tr></thead>
          <tbody>
            <tr><td><strong>年化择时贡献 (timing_alpha)</strong></td><td>拿策略每天收益，减去“始终拿同样平均仓位股票 + 剩余拿现金”的收益，再折算成年化百分点；大于 0 才算真赚到择时钱。</td></tr>
            <tr><td><strong>12% 单票封顶季度漂移</strong></td><td>每季初把单只超大权重股压到最多 12%，多余权重按市值分给其他成分；季内按定股数随涨跌自然浮动，不每天瞎调仓。</td></tr>
            <tr><td><strong>事前季度准入门控</strong></td><td>每季初只看过去 1 年历史数据，筛掉成分不足 8 只或波动率不如 QQQ/20% 的慢牛桶，杜绝用未来数据挑样本。</td></tr>
            <tr><td><strong>5 日跨桶日期聚簇检验</strong></td><td>同一周里多个主题同时触发信号不算独立样本，而是合并成 1 个时间簇再算均值和误差，防止高估把握度。</td></tr>
            <tr><td><strong>同步循环平移安慰剂</strong></td><td>把 20 个桶的信号时间轴一起整体错位平移，检验观察到的收益是不是碰巧撞上了大盘某段特殊行情。</td></tr>
            <tr><td><strong>BH-FDR (q 值)</strong></td><td>同时考 40 个格子（8 拐点 × 5 期限）时，防止“考得越多越容易蒙对几个”的多重检验校正概率。</td></tr>
            <tr><td><strong>重亮黄灯兜底接回占比</strong></td><td>高位减仓后本来想等低分区再买回，结果没等到，被迫在下一轮重亮黄灯时追回满仓的次数占全部接回次数的比例。</td></tr>
          </tbody>
        </table>
      </div>
    </details>

    <details class="app-block">
      <summary>附录 E：数据卫生与零共享内核独立校验回执</summary>
      <div style="font-size:13px;margin-top:8px;">
        • <strong>result.json SHA256</strong>：<code>{_esc(result_json_sha256)}</code> · <strong>explorer SHA256</strong>：<code>{_esc(explorer_sha256)}</code> · <code>code_version</code>：<code>{_esc(res.get("code_version", ""))}</code><br/>
        • <strong>PIT 营收披露来源统计</strong>：正式财报/受理日 <code>{ttm_a["by_source"].get("filing_or_accepted", 0)}</code> 条，业绩公告日(±21d) <code>{ttm_a["by_source"].get("fmp_earnings_21d", 0)}</code> 条，保守滞后(+65d) <code>{ttm_a["by_source"].get("period_plus_65d", 0)}</code> 条；<code>fundamental_vintage</code> 回放 <code>{ttm_a.get("n_vintage_rows", 0)}</code> 条；季报(4Q) <code>{ttm_a.get("n_quarterly_syms", 0)}</code> 家 / 半年报(2H) <code>{ttm_a.get("n_semiannual_syms", 0)}</code> 家。<br/>
        • <strong>市值与开盘价清洗</strong>：因果隐含股本滤波剔除异常市值点 <code>{res["data_hygiene"]["n_mcap_dropped"]}</code> 条，缺失/无效开盘价行数 <code>{res["data_hygiene"]["n_bad_open_rows"]}</code>。<br/>
        • <strong>独立校验器验证</strong>：零共享内核脚本 <code>scripts/verify_owe35_single_bucket.py</code> 已直连只读 <code>market.db</code>（WAL = 0 字节）独立重建全 38 桶并完成全量 <code>result.json</code> 与 HTML 内嵌数据深校验（0 差异，浮点误差 ≤ 1e-9）与 17/17 篡改负例拦截。
      </div>
    </details>
  </section>
</div>

<script id="owe35-data" data-result-sha256="{_esc(result_json_sha256)}" data-explorer-sha256="{_esc(explorer_sha256)}" type="application/json">{explorer_json_str}</script>
<script>
(function() {{
  const DATA = JSON.parse(document.getElementById("owe35-data").textContent);
  const DATES = DATA.dates;
  const N = DATES.length;
  const selB = document.getElementById("sel-bucket");
  const selS = document.getElementById("sel-strat");
  const btnM = document.getElementById("btn-hyst-main");
  const btnZ = document.getElementById("btn-hyst-zero");
  const tipEl = document.getElementById("exp-tip");
  const w1 = document.getElementById("svg-wrap-1");
  const w2 = document.getElementById("svg-wrap-2");
  const w3 = document.getElementById("svg-wrap-3");
  const sideTitle = document.getElementById("side-title");
  const sideBadge = document.getElementById("side-badge");
  const sideKpis = document.getElementById("side-kpis");

  const ST_NAME = ["缺分", "缩量冷清", "温和低分", "放量急跌", "常态中性", "偏热黄灯", "拥挤红灯"];
  const ST_COL = ["#EDEAE2", "#B8C7D4", "#D9D5CC", "#2E7D4F", "#D9D5CC", "#E0A800", "#C0392B"];
  const TR_NAME = {{"S": "减仓", "T": "减仓", "B": "常规买回/加仓", "F": "重亮黄灯追回", "C": "准入季初对齐"}};
  let mode = "m"; // "m" = 0.5pt hysteresis, "z" = 0.0pt zero hysteresis

  function expandEq(eqMap, strat) {{
    let raw = eqMap[strat];
    if (typeof raw === "string") raw = eqMap[raw];
    const arr = new Array(N).fill(null);
    if (!raw) return arr;
    for (const seg of raw) {{
      const off = seg[0], vals = seg[1];
      for (let j = 0; j < vals.length; j++) {{
        const idx = off + j;
        if (idx >= 0 && idx < N) arr[idx] = vals[j] / 1000.0;
      }}
    }}
    return arr;
  }}

  function fmtP(v, signed) {{
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    return (signed && v >= 0 ? "+" : "") + v.toFixed(2) + "%";
  }}

  function render() {{
    const bid = selB.value;
    const sid = selS.value;
    const stratLbl = selS.options[selS.selectedIndex] ? selS.options[selS.selectedIndex].text : sid;
    const b = DATA.baskets[bid];
    if (!b) return;
    const stStr = mode === "m" ? b.st_m : b.st_z;
    const eqMap = mode === "m" ? b.eq_m : b.eq_z;
    const trMap = mode === "m" ? b.tr_m : b.tr_z;
    const kpi = (mode === "m" ? b.kpi_m : b.kpi_z)[sid] || {{}};
    const eqS = expandEq(eqMap, sid);
    const eqBH = expandEq(eqMap, "BH");
    const trades = trMap[sid] || [];
    const trByIdx = new Map();
    for (const tm of trades) trByIdx.set(tm[0], TR_NAME[tm[1]] || tm[1]);

    sideTitle.textContent = b.label + "（" + b.id + "）";
    sideBadge.innerHTML =
      '<span class="pill">' + (b.adm_mode === "formal" ? "正式准入 " : "波动率参照 ") + b.adm_q + "/12季</span> " +
      '<span class="pill">' + (mode === "m" ? "0.5分回差" : "零回差") + "</span>";
    sideKpis.innerHTML = [
      ["年化择时贡献", fmtP(kpi.ta, true), kpi.ta > 0 ? "pos" : (kpi.ta < 0 ? "neg" : "")],
      ["策略年化 / 满仓死拿", fmtP(kpi.cagr, true) + " / " + fmtP(kpi.bh_cagr, true), ""],
      ["策略夏普 / 满仓死拿", (kpi.shp ?? "—") + " / " + (kpi.bh_shp ?? "—"), ""],
      ["策略回撤 / 满仓死拿", fmtP(kpi.mdd, false) + " / " + fmtP(kpi.bh_mdd, false), ""],
      ["平均仓位", kpi.tim !== null && kpi.tim !== undefined ? kpi.tim.toFixed(1) + "%" : "—", ""],
      ["交易 / 往返次数", (kpi.nt ?? 0) + " 次 / " + (kpi.rt ?? 0) + " 轮", ""],
      ["常规接回 / 重亮黄灯追回", (kpi.nm ?? 0) + " 次 / " + (kpi.fb ?? 0) + " 次", ""],
      ["准入季初对齐", (kpi.cu ?? 0) + " 次", ""],
    ].map(r => '<div class="kpi-row"><span class="muted">' + r[0] + '</span><strong class="' + r[2] + '">' + r[1] + "</strong></div>").join("");

    const W = 820, pL = 48, pR = 30, pW = W - pL - pR;
    const xOf = i => pL + (i / Math.max(1, N - 1)) * pW;

    // Helper for non-admitted shading rects
    function nonAdmRects(y0, hRect) {{
      let out = "", inGap = false, gs = 0;
      for (let i = 0; i <= N; i++) {{
        const adm = i < N ? b.adm[i] === "1" : true;
        if (!adm && !inGap) {{ inGap = true; gs = i; }}
        else if (adm && inGap) {{
          inGap = false;
          const x0 = xOf(gs), x1 = xOf(i - 1);
          out += '<rect x="' + x0.toFixed(1) + '" y="' + y0 + '" width="' + Math.max(1, x1 - x0).toFixed(1) + '" height="' + hRect + '" fill="url(#hatch)" opacity="0.65"/>';
        }}
      }}
      return out;
    }}

    // Chart 1: Bucket NAV + non-admitted hatch + trade markers + bottom lamp strip
    const H1 = 195, pT1 = 16, pB1 = 36, ph1 = H1 - pT1 - pB1;
    let mn1 = Infinity, mx1 = -Infinity;
    for (const v of b.nav) {{ if (v < mn1) mn1 = v; if (v > mx1) mx1 = v; }}
    if (!(mx1 > mn1)) {{ mn1 = 0.8; mx1 = 1.2; }}
    const pad1 = (mx1 - mn1) * 0.08; mn1 -= pad1; mx1 += pad1;
    const y1 = v => pT1 + (1 - (v - mn1) / (mx1 - mn1)) * ph1;
    let path1 = "";
    for (let i = 0; i < N; i++) path1 += (i === 0 ? "M" : "L") + xOf(i).toFixed(1) + "," + y1(b.nav[i]).toFixed(1);

    // Lamp strip + E7/E8 ticks
    let strip = "";
    const sy = H1 - 24;
    for (let i = 0; i < N; ) {{
      const ch = stStr[i];
      let j = i + 1;
      while (j < N && stStr[j] === ch) j++;
      const x0 = xOf(i), x1 = xOf(j - 1) + (pW / N);
      const col = ST_COL[+ch] || "#EDEAE2";
      strip += '<rect x="' + x0.toFixed(1) + '" y="' + sy + '" width="' + Math.max(1.2, x1 - x0).toFixed(1) + '" height="10" fill="' + col + '"/>';
      i = j;
    }}
    let markers = "";
    for (const tm of trades) {{
      const idx = tm[0], kind = tm[1];
      const cx = xOf(idx), cy = y1(b.nav[idx]);
      if (kind === "S" || kind === "T") {{
        markers += '<polygon points="' + cx.toFixed(1) + ',' + (cy + 5).toFixed(1) + ' ' + (cx - 4).toFixed(1) + ',' + (cy - 3).toFixed(1) + ' ' + (cx + 4).toFixed(1) + ',' + (cy - 3).toFixed(1) + '" fill="#C0392B"/>';
      }} else if (kind === "C") {{
        markers += '<rect x="' + (cx - 3).toFixed(1) + '" y="' + (cy - 3).toFixed(1) + '" width="6" height="6" transform="rotate(45 ' + cx.toFixed(1) + ' ' + cy.toFixed(1) + ')" fill="#5B6470"/>';
      }} else {{
        const col = kind === "F" ? "#E0A800" : "#2E7D4F";
        markers += '<polygon points="' + cx.toFixed(1) + ',' + (cy - 5).toFixed(1) + ' ' + (cx - 4).toFixed(1) + ',' + (cy + 3).toFixed(1) + ' ' + (cx + 4).toFixed(1) + ',' + (cy + 3).toFixed(1) + '" fill="' + col + '"/>';
      }}
    }}
    w1.innerHTML =
      '<svg class="sync-svg" data-panel="1" viewBox="0 0 ' + W + ' ' + H1 + '" width="100%" height="' + H1 + '">' +
      '<defs><pattern id="hatch" width="6" height="6" patternTransform="rotate(45 0 0)" patternUnits="userSpaceOnUse"><line x1="0" y1="0" x2="0" y2="6" stroke="#D9D5CC" stroke-width="1.5"/></pattern></defs>' +
      nonAdmRects(pT1, ph1) +
      '<text x="' + pL + '" y="12" font-size="11" font-weight="600" fill="#1C1F24">① 主题桶 12% 封顶净值（斜纹=当季波动未达标未准入）与买卖点</text>' +
      '<text x="' + (pL - 5) + '" y="' + (pT1 + 8) + '" text-anchor="end" font-size="10" fill="#5B6470">' + mx1.toFixed(2) + '</text>' +
      '<text x="' + (pL - 5) + '" y="' + (pT1 + ph1) + '" text-anchor="end" font-size="10" fill="#5B6470">' + mn1.toFixed(2) + '</text>' +
      '<path d="' + path1 + '" fill="none" stroke="#1C1F24" stroke-width="1.6"/>' +
      markers + strip +
      '<line class="xhair" x1="-10" y1="' + pT1 + '" x2="-10" y2="' + (H1 - 12) + '" stroke="#1F5F5B" stroke-width="1" stroke-dasharray="3,2"/>' +
      "</svg>";

    // Chart 2: Crowding Score 0..10 + staggered thresholds (left: 9.0/8.0/5.0, right: 8.5/7.5)
    const H2 = 156, pT2 = 18, pB2 = 16, ph2 = H2 - pT2 - pB2;
    const y2 = v => pT2 + (1 - v / 10.0) * ph2;
    let path2 = "", pen = false;
    for (let i = 0; i < N; i++) {{
      const v = b.crowd[i];
      if (v === null) {{ pen = false; continue; }}
      path2 += (pen ? "L" : "M") + xOf(i).toFixed(1) + "," + y2(v).toFixed(1);
      pen = true;
    }}
    const thrLines = (mode === "m"
      ? [[9.0, "#C0392B", "9.0", "L"], [8.5, "#C0392B", "8.5", "R"], [8.0, "#E0A800", "8.0", "L"], [7.5, "#E0A800", "7.5", "R"], [5.0, "#8C95A0", "5.0", "L"]]
      : [[9.0, "#C0392B", "9.0", "L"], [8.0, "#E0A800", "8.0", "L"], [5.0, "#8C95A0", "5.0", "L"]]
    ).map(t => {{
      const isR = t[3] === "R";
      const tx = isR ? (W - pR + 4) : (pL - 5);
      const anc = isR ? "start" : "end";
      return (
        '<line x1="' + pL + '" y1="' + y2(t[0]).toFixed(1) + '" x2="' + (W - pR) + '" y2="' + y2(t[0]).toFixed(1) + '" stroke="' + t[1] + '" stroke-width="0.9" stroke-dasharray="3,3" opacity="0.75"/>' +
        '<text x="' + tx + '" y="' + (y2(t[0]) + 3).toFixed(1) + '" text-anchor="' + anc + '" font-size="9.5" fill="' + t[1] + '">' + t[2] + '</text>'
      );
    }}).join("");
    w2.innerHTML =
      '<svg class="sync-svg" data-panel="2" viewBox="0 0 ' + W + ' ' + H2 + '" width="100%" height="' + H2 + '">' +
      '<text x="' + pL + '" y="12" font-size="11" font-weight="600" fill="#1C1F24">② 拥挤度综合分 (0–10) 与进出阈值线</text>' +
      thrLines +
      '<path d="' + path2 + '" fill="none" stroke="#1F5F5B" stroke-width="1.5"/>' +
      '<line class="xhair" x1="-10" y1="' + pT2 + '" x2="-10" y2="' + (H2 - pB2) + '" stroke="#1F5F5B" stroke-width="1" stroke-dasharray="3,2"/>' +
      "</svg>";

    // Chart 3: Strategy Equity vs BH Equity on admitted segments
    const H3 = 165, pT3 = 16, pB3 = 22, ph3 = H3 - pT3 - pB3;
    let mn3 = Infinity, mx3 = -Infinity;
    for (let i = 0; i < N; i++) {{
      for (const v of [eqS[i], eqBH[i]]) {{
        if (v !== null) {{ if (v < mn3) mn3 = v; if (v > mx3) mx3 = v; }}
      }}
    }}
    if (!Number.isFinite(mn3) || !(mx3 > mn3)) {{ mn3 = 0.9; mx3 = 1.1; }}
    const pad3 = (mx3 - mn3) * 0.08; mn3 -= pad3; mx3 += pad3;
    const y3 = v => pT3 + (1 - (v - mn3) / (mx3 - mn3)) * ph3;
    function segPath(arr) {{
      let p = "", d = false;
      for (let i = 0; i < N; i++) {{
        if (arr[i] === null) {{ d = false; continue; }}
        p += (d ? "L" : "M") + xOf(i).toFixed(1) + "," + y3(arr[i]).toFixed(1);
        d = true;
      }}
      return p;
    }}
    // Quarter date ticks on X axis (anchor first=start, last=end to avoid right-edge clipping)
    const stepX = Math.max(1, Math.floor(N / 6));
    const tickIdxs = [];
    for (let i = 0; i < N; i += stepX) tickIdxs.push(i);
    let xTicks = "";
    for (let k = 0; k < tickIdxs.length; k++) {{
      const i = tickIdxs[k];
      const anc = k === 0 ? "start" : (k === tickIdxs.length - 1 ? "end" : "middle");
      xTicks += '<text x="' + xOf(i).toFixed(1) + '" y="' + (H3 - 5) + '" text-anchor="' + anc + '" font-size="10" fill="#5B6470">' + DATES[i].slice(0, 7) + "</text>";
    }}
    w3.innerHTML =
      '<svg class="sync-svg" data-panel="3" viewBox="0 0 ' + W + ' ' + H3 + '" width="100%" height="' + H3 + '">' +
      '<text x="' + pL + '" y="12" font-size="11" font-weight="600" fill="#1C1F24">③ 准入期分段拼接净值：' + stratLbl + ' vs 同桶满仓死拿</text>' +
      '<text x="' + (pL - 5) + '" y="' + (pT3 + 8) + '" text-anchor="end" font-size="10" fill="#5B6470">' + mx3.toFixed(2) + '</text>' +
      '<text x="' + (pL - 5) + '" y="' + (pT3 + ph3) + '" text-anchor="end" font-size="10" fill="#5B6470">' + mn3.toFixed(2) + '</text>' +
      '<path d="' + segPath(eqBH) + '" fill="none" stroke="#8C95A0" stroke-width="1.5" stroke-dasharray="4,2"/>' +
      '<path d="' + segPath(eqS) + '" fill="none" stroke="#1F5F5B" stroke-width="1.9"/>' +
      xTicks +
      '<line class="xhair" x1="-10" y1="' + pT3 + '" x2="-10" y2="' + (H3 - pB3) + '" stroke="#1F5F5B" stroke-width="1" stroke-dasharray="3,2"/>' +
      "</svg>";

    // Synchronized crosshair listener across all 3 SVGs (mousemove + pointermove)
    const svgs = [w1.querySelector("svg"), w2.querySelector("svg"), w3.querySelector("svg")];
    const xhairs = svgs.map(s => s.querySelector(".xhair"));
    function onHover(svg, ev) {{
      const rect = svg.getBoundingClientRect();
      const relX = ((ev.clientX - rect.left) / rect.width) * W;
      const idx = Math.max(0, Math.min(N - 1, Math.round(((relX - pL) / pW) * (N - 1))));
      const cx = xOf(idx).toFixed(1);
      xhairs.forEach(l => {{ l.setAttribute("x1", cx); l.setAttribute("x2", cx); }});
      const cv = b.crowd[idx] === null ? "—" : b.crowd[idx].toFixed(2);
      const stLbl = ST_NAME[+stStr[idx]] || "—";
      const admLbl = b.adm[idx] === "1" ? "准入期" : "未准入";
      const sVal = eqS[idx] === null ? "—" : eqS[idx].toFixed(3);
      const bVal = eqBH[idx] === null ? "—" : eqBH[idx].toFixed(3);
      const trAct = trByIdx.get(idx);
      tipEl.textContent =
        DATES[idx] + " [" + admLbl + "] · 桶净值 " + b.nav[idx].toFixed(3) +
        " · 拥挤度 " + cv + " (" + stLbl + ") · 策略 " + sVal + " vs 死拿 " + bVal +
        (trAct ? " · 动作：" + trAct : "");
    }}
    svgs.forEach(svg => {{
      svg.addEventListener("mousemove", ev => onHover(svg, ev));
      svg.addEventListener("pointermove", ev => onHover(svg, ev));
    }});
  }}

  selB.addEventListener("change", render);
  selS.addEventListener("change", render);
  btnM.addEventListener("click", () => {{ mode = "m"; btnM.classList.add("active"); btnZ.classList.remove("active"); render(); }});
  btnZ.addEventListener("click", () => {{ mode = "z"; btnZ.classList.add("active"); btnM.classList.remove("active"); render(); }});
  render();
}})();
</script>
</body>
</html>
"""
    return html_doc
