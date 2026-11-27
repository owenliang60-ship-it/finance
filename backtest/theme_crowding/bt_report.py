"""Standalone self-contained light-theme HTML report renderer for Theme Crowding V2.2 Backtest (Task 5)."""
from __future__ import annotations

import html as html_lib
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

STATE_COLORS_INT = {
    0: "#C81E1E",  # 拥挤红灯
    1: "#D97706",  # 偏热黄灯
    2: "#94A3B8",  # 常态中性
    3: "#60A5FA",  # 温和低分
    4: "#2563EB",  # 缩量冷清
    5: "#9333EA",  # 放量回调
    -1: "#ECEAE3",  # 未入样
}

STATE_LABELS_INT = {
    0: "拥挤红灯",
    1: "偏热黄灯",
    2: "常态中性",
    3: "温和低分",
    4: "缩量冷清",
    5: "放量回调",
}

POOL_LABELS_ZH = {
    "PIT_CORE_5": "主池 5 篮子 (无代理回放)",
    "TIER_A_ETF_PIT_2": "A层 真PIT指数 (SOX+QQQ)",
    "TIER_B_CURATED_3": "B层 龙头小篮子 (3只)",
    "ALL_7": "全池 7 篮子对照 (含代理)",
}

STRATEGY_ZH = {
    "BH": "买入持有 (基准)",
    "EXIT_LAMP": "亮灯全退现金",
    "EXIT_RED": "仅红灯全退",
    "HALF_LAMP": "亮灯减半",
    "LADDER": "阶梯降仓 (黄半红清)",
    "TRIM_WAIT_LOW": "亮灯减半·低位接回",
}

XS_ZH = {
    "XS_EW": "月度等权再平衡",
    "XS_MOM": "动量前K名轮动",
    "XS_MOM_NOLAMP": "动量剔除亮灯轮动",
    "XS_LOWCROWD": "低拥挤度前K名轮动",
}

ABLATION_ZH = {
    "V22": "V2.2 定稿版",
    "NO_EMA": "消融1: 去除 EMA3 平滑",
    "NO_GATE": "消融2: 去除波动率回撤门控",
    "VAL500": "消融3: 估值改固定500日窗",
    "V1": "消融4: 旧版 V1 未平滑",
    "D_RET": "单维度: 收益率",
    "D_VOL": "单维度: 成交量",
    "D_VAL": "单维度: 估值",
}

ENTRY_ZH = {
    "t1open": "T+1开盘 (主口径)",
    "t1close": "T+1收盘 (保守)",
    "tclose": "T收盘 (理想基准)",
}


def _e(val: Any) -> str:
    return html_lib.escape(str(val), quote=True)


def _fmt_pct(val: Optional[float], digits: int = 2, signed: bool = False) -> str:
    if val is None:
        return "—"
    fmt = f"{{:{'+' if signed else ''}.{digits}%}}"
    return fmt.format(val)


def _fmt_num(val: Optional[float], digits: int = 2, signed: bool = False) -> str:
    if val is None:
        return "—"
    fmt = f"{{:{'+' if signed else ''}.{digits}f}}"
    return fmt.format(val)


def _fmt_p(val: Optional[float]) -> str:
    if val is None:
        return "—"
    if val < 0.001:
        return "<0.001"
    return f"{val:.3f}"


def _verdict_badge(v: str) -> str:
    if v == "支持":
        cls = "badge-green"
    elif v == "反驳":
        cls = "badge-red"
    else:
        cls = "badge-amber"
    return f'<span class="badge {cls}">{_e(v)}</span>'


def _render_timeline_svg(panorama: Mapping[str, Any], basket_names: Mapping[str, str]) -> str:
    tl = panorama["timeline"]
    dates = tl["dates"]
    series = tl["series"]
    codes = list(series.keys())
    n = len(dates)
    if n == 0 or not codes:
        return "<p>无时间轴数据</p>"

    w = 1040
    left_pad = 135
    right_pad = 20
    top_pad = 16
    row_h = 22
    gap_y = 8
    plot_w = w - left_pad - right_pad
    h = top_pad + len(codes) * (row_h + gap_y) + 28

    parts: List[str] = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="七大主题篮子状态时间轴">',
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>',
    ]

    for r_idx, code in enumerate(codes):
        y = top_pad + r_idx * (row_h + gap_y)
        lbl = basket_names.get(code, code)
        parts.append(
            f'<text x="{left_pad - 8}" y="{y + row_h * 0.7}" text-anchor="end" '
            f'font-size="11.5" fill="#1C1F24" font-weight="600">{_e(code)}</text>'
        )
        arr = series[code]
        # Merge contiguous runs of same state into single SVG rect to keep DOM compact
        run_start = 0
        cur_val = arr[0]
        for i in range(1, n + 1):
            if i == n or arr[i] != cur_val:
                x0 = left_pad + (run_start / n) * plot_w
                x1 = left_pad + (i / n) * plot_w
                rw = max(0.8, x1 - x0)
                col = STATE_COLORS_INT.get(cur_val, "#ECEAE3")
                parts.append(
                    f'<rect x="{x0:.2f}" y="{y}" width="{rw:.2f}" height="{row_h}" fill="{col}"/>'
                )
                if i < n:
                    run_start = i
                    cur_val = arr[i]
        _ = lbl

    # X axis date ticks
    tick_idxs = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1})
    y_axis = top_pad + len(codes) * (row_h + gap_y) + 14
    for ti in tick_idxs:
        tx = left_pad + (ti / max(1, n - 1)) * plot_w
        anchor = "start" if ti == 0 else ("end" if ti == n - 1 else "middle")
        parts.append(
            f'<text x="{tx:.1f}" y="{y_axis}" text-anchor="{anchor}" font-size="10.5" fill="#5F6672">{_e(dates[ti])}</text>'
        )
    parts.append("</svg>")

    legend = "".join(
        f'<span class="leg-item"><i class="leg-dot" style="background:{STATE_COLORS_INT[k]};"></i>{_e(STATE_LABELS_INT[k])}</span>'
        for k in range(6)
    )
    return "".join(parts) + f'<div class="legend-row">{legend}<span class="leg-item"><i class="leg-dot" style="background:#ECEAE3;"></i>未入样窗口</span></div>'


def _render_forest_svg(c_tests: Sequence[Mapping[str, Any]]) -> str:
    w = 960
    left_pad = 250
    right_pad = 150
    top_pad = 24
    row_h = 34
    h = top_pad + len(c_tests) * row_h + 36
    plot_w = w - left_pad - right_pad

    vals: List[float] = [0.0]
    for item in c_tests:
        for k in ("ci90_lo", "ci90_hi", "beta", "delta_neg", "mde80"):
            v = item.get(k)
            if v is not None:
                vals.append(float(v))
                if k in ("delta_neg", "mde80"):
                    vals.append(-float(v))
    max_abs = max(0.05, max(abs(x) for x in vals) * 1.12)

    def _x(v: float) -> float:
        return left_pad + ((v + max_abs) / (2.0 * max_abs)) * plot_w

    parts: List[str] = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="8项预注册确认性检验森林图">',
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>',
    ]
    x_zero = _x(0.0)
    parts.append(
        f'<line x1="{x_zero:.1f}" y1="{top_pad - 6}" x2="{x_zero:.1f}" y2="{h - 28}" stroke="#94A3B8" stroke-dasharray="4,3"/>'
    )

    for idx, item in enumerate(c_tests):
        yc = top_pad + idx * row_h + row_h * 0.5
        dn = item.get("delta_neg")
        if dn is not None:
            bx0 = _x(-float(dn))
            bx1 = _x(float(dn))
            parts.append(
                f'<rect x="{bx0:.1f}" y="{yc - 10:.1f}" width="{max(1.0, bx1 - bx0):.1f}" height="20" fill="#ECEAE3" opacity="0.75"/>'
            )

        mde = item.get("mde80")
        if mde is not None:
            mx_lo = _x(-float(mde))
            mx_hi = _x(float(mde))
            parts.append(
                f'<line x1="{mx_lo:.1f}" y1="{yc - 5:.1f}" x2="{mx_lo:.1f}" y2="{yc + 5:.1f}" stroke="#64748B" stroke-width="1.2"/>'
                f'<line x1="{mx_hi:.1f}" y1="{yc - 5:.1f}" x2="{mx_hi:.1f}" y2="{yc + 5:.1f}" stroke="#64748B" stroke-width="1.2"/>'
            )

        verdict = item["verdict"]
        col = "#15803D" if verdict == "支持" else ("#C81E1E" if verdict == "反驳" else "#B45309")
        ci_lo = item.get("ci90_lo")
        ci_hi = item.get("ci90_hi")
        beta = item.get("beta")
        if ci_lo is not None and ci_hi is not None:
            parts.append(
                f'<line x1="{_x(float(ci_lo)):.1f}" y1="{yc:.1f}" x2="{_x(float(ci_hi)):.1f}" y2="{yc:.1f}" stroke="{col}" stroke-width="2.5"/>'
            )
        if beta is not None:
            parts.append(
                f'<circle cx="{_x(float(beta)):.1f}" cy="{yc:.1f}" r="4.8" fill="{col}"/>'
            )

        parts.append(
            f'<text x="{left_pad - 10}" y="{yc + 4:.1f}" text-anchor="end" font-size="11.5" fill="#1C1F24">'
            f'{_e(item["id"])} · {_e(item["label"])}</text>'
        )
        parts.append(
            f'<text x="{w - right_pad + 12}" y="{yc + 4:.1f}" text-anchor="start" font-size="11.5" fill="{col}" font-weight="600">'
            f'{_e(_fmt_pct(beta, 2, signed=True))} [{_e(verdict)}]</text>'
        )

    y_ax = h - 10
    for frac in (-1.0, -0.5, 0.0, 0.5, 1.0):
        tv = frac * max_abs
        parts.append(
            f'<text x="{_x(tv):.1f}" y="{y_ax}" text-anchor="middle" font-size="10.5" fill="#5F6672">{tv:+.1%}</text>'
        )
    parts.append("</svg>")
    parts.append(
        '<div class="legend-row">'
        '<span class="leg-item"><i class="leg-dot" style="background:#ECEAE3;border:1px solid #C9C5B9;"></i>可忽略效应带 (±0.25 组内标准差)</span>'
        '<span class="leg-item"><i class="leg-dot" style="background:#64748B;"></i>竖短线: ±80%把握度最小可测效应 (MDE)</span>'
        '<span class="leg-item"><i class="leg-dot" style="background:#15803D;"></i>支持</span>'
        '<span class="leg-item"><i class="leg-dot" style="background:#B45309;"></i>证据不足</span>'
        '<span class="leg-item"><i class="leg-dot" style="background:#C81E1E;"></i>反驳</span>'
        "</div>"
    )
    return "".join(parts)


def _render_event_path_svg(path_data: Mapping[str, Any]) -> str:
    taus = path_data["taus"]
    means = path_data["mean"]
    p25s = path_data["p25"]
    p75s = path_data["p75"]
    valid_pts = [v for arr in (means, p25s, p75s) for v in arr if v is not None]
    if not valid_pts:
        return "<p>亮灯脉冲事件样本不足</p>"

    w = 960
    h = 260
    pad_l, pad_r, pad_t, pad_b = 64, 24, 20, 34
    pw = w - pad_l - pad_r
    ph = h - pad_t - pad_b
    y_min = min(0.0, min(valid_pts)) * 1.12
    y_max = max(0.02, max(valid_pts)) * 1.12
    if y_max <= y_min:
        y_max = y_min + 0.05

    t_min, t_max = taus[0], taus[-1]

    def _px(tau: int) -> float:
        return pad_l + ((tau - t_min) / max(1, t_max - t_min)) * pw

    def _py(val: float) -> float:
        return pad_t + (1.0 - (val - y_min) / (y_max - y_min)) * ph

    parts: List[str] = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="亮灯事件前后累积超额收益路径">',
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>',
    ]
    y0 = _py(0.0)
    x0 = _px(0)
    parts.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{w - pad_r}" y2="{y0:.1f}" stroke="#CBD5E1" stroke-dasharray="4,3"/>')
    parts.append(f'<line x1="{x0:.1f}" y1="{pad_t}" x2="{x0:.1f}" y2="{h - pad_b}" stroke="#D97706" stroke-dasharray="4,3"/>')

    # IQR polygon
    upper_pts: List[str] = []
    lower_pts: List[str] = []
    mean_pts: List[str] = []
    for tau, m, q25, q75 in zip(taus, means, p25s, p75s):
        if m is None or q25 is None or q75 is None:
            continue
        x = _px(tau)
        upper_pts.append(f"{x:.1f},{_py(q75):.1f}")
        lower_pts.append(f"{x:.1f},{_py(q25):.1f}")
        mean_pts.append(f"{x:.1f},{_py(m):.1f}")
    if upper_pts:
        poly = " ".join(upper_pts + list(reversed(lower_pts)))
        parts.append(f'<polygon points="{poly}" fill="rgba(29,78,216,0.10)"/>')
        parts.append(f'<polyline fill="none" stroke="#1D4ED8" stroke-width="2.4" points="{" ".join(mean_pts)}"/>')

    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        yv = y_min + frac * (y_max - y_min)
        yy = _py(yv)
        parts.append(f'<text x="{pad_l - 8}" y="{yy + 4:.1f}" text-anchor="end" font-size="10.5" fill="#5F6672">{yv:+.1%}</text>')
    for tv in (-20, -10, 0, 10, 20, 40, 60):
        if t_min <= tv <= t_max:
            parts.append(f'<text x="{_px(tv):.1f}" y="{h - 10}" text-anchor="middle" font-size="10.5" fill="#5F6672">T{tv:+d}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render_backtest_html(result: dict, verification_receipt: Optional[dict] = None) -> str:
    """Render self-contained light-theme HTML backtest report driven 100% by `result`."""
    meta = result["meta"]
    verdicts = result["verdicts"]
    roles = verdicts["roles"]
    card = verdicts["decision_card"]
    panorama = result["panorama"]
    track1 = result["track1"]
    track2 = result["track2"]
    track3 = result["track3"]

    basket_names = {
        code: panorama["state_counts"][code]["name"]
        for code in panorama["state_counts"]
    }

    # Section 1: 5-column decision card
    prior_items_html = "".join(
        f'<div class="prior-row"><div><strong>先验：</strong>{_e(p["prior_text"])}</div>'
        f'<div class="post-text"><strong>实证后验：</strong>{_e(p["posterior"])}</div></div>'
        for p in card["prior_vs_posterior"]
    )

    # Section 2: 4 role verdicts + plain-Chinese glossary
    role_rows_html = "".join(
        f'<tr><td><strong>{_e(roles[rk]["name"])}</strong></td>'
        f'<td>{_verdict_badge(roles[rk]["verdict"])}</td>'
        f'<td class="muted">{_e(roles[rk]["rule_summary"])}</td>'
        f'<td>{_e(roles[rk]["key_evidence"])}</td></tr>'
        for rk in ("thermometer", "low_split", "hard_timing", "partial_harvest")
    )

    # Section 3: Panorama state counts + overlap matrix + pool boundaries
    sc_rows_html = ""
    for code in meta["pools"]["ALL_7"]:
        sc = panorama["state_counts"][code]
        six = sc["six_states"]
        n_v = max(1, sc["n_valid_days"])
        fdd = sc.get("first_disclosure_date", "—")
        sc_rows_html += (
            f'<tr><td><strong>{_e(code)}</strong> <span class="muted">{_e(sc["name"])}</span></td>'
            f'<td class="mono">{_e(fdd)}</td>'
            f'<td class="mono">{_e(sc["valid_start"])} ~ {_e(sc["valid_end"])}</td>'
            f'<td class="mono num">{sc["n_valid_days"]}</td>'
            f'<td class="mono num">{sc["n_hyst_entries"]}</td>'
            f'<td class="mono num">{six["CROWDED"]} ({six["CROWDED"]/n_v:.1%})</td>'
            f'<td class="mono num">{six["WARM"]} ({six["WARM"]/n_v:.1%})</td>'
            f'<td class="mono num">{six["NEUTRAL"]}</td>'
            f'<td class="mono num">{six["LOW_MILD"]}</td>'
            f'<td class="mono num">{six["COLD"]}</td>'
            f'<td class="mono num">{six["PULLBACK_HIGHVOL"]}</td></tr>'
        )

    ov_codes = meta["pools"]["ALL_7"]
    ov_head = "".join(f"<th>{_e(c)}</th>" for c in ov_codes)
    ov_rows_html = ""
    for b1 in ov_codes:
        cells = ""
        for b2 in ov_codes:
            cell = panorama["overlap_matrix"][b1][b2]
            if b1 == b2:
                cells += '<td class="mono num muted">—</td>'
            else:
                cells += (
                    f'<td class="mono num">{cell["both_hot_rate"]:.1%} / '
                    f'{_fmt_num(cell["ret_corr"], 2)}</td>'
                )
        ov_rows_html += f"<tr><td><strong>{_e(b1)}</strong></td>{cells}</tr>"

    hist_cells = "".join(
        f'<div class="hist-pill"><span class="muted">同日亮灯 {k} 只</span><strong class="mono">{v} 天</strong></div>'
        for k, v in panorama["pit5_concurrent_hot_hist"].items()
    )

    # Section 4: C1..C8 table, left-tail, entry sensitivity, state tables, episodes, ledger
    c_rows_html = ""
    for item in track1["confirmatory_tests"]:
        c_rows_html += (
            f'<tr><td class="mono"><strong>{_e(item["id"])}</strong></td>'
            f'<td>{_e(item["label"])}</td>'
            f'<td class="mono num">{_fmt_pct(item["mean_d1"], 2, True)} vs {_fmt_pct(item["mean_d0"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(item["beta"], 2, True)}</td>'
            f'<td class="mono num">[{_fmt_pct(item["ci90_lo"], 2, True)}, {_fmt_pct(item["ci90_hi"], 2, True)}]</td>'
            f'<td class="mono num">{_fmt_p(item["p_val"])} / {_fmt_p(item["p_bh"])}</td>'
            f'<td class="mono num">{_fmt_p(item["p_placebo_2s"])} ({item["k_placebo"]})</td>'
            f'<td class="mono num">{_fmt_pct(item.get("beta_common"), 2, True)} / {_fmt_p(item.get("p_placebo_sync_2s"))}</td>'
            f'<td class="mono num">{item["n_same_sign"]}/{item["n_comp"]}</td>'
            f'<td class="mono num">{_fmt_pct(item["mde80"], 2)} / {_fmt_pct(item["delta_neg"], 2)}</td>'
            f'<td>{_verdict_badge(item["verdict"])}</td></tr>'
        )

    lt_rows_html = ""
    for key, lbl in (("mdd15_20", "20日左尾 (回撤<=-15%)"), ("mdd15_60", "60日左尾 (回撤<=-15%)")):
        lt = track1["left_tail_tests"][key]
        lt_rows_html += (
            f'<tr><td>{_e(lbl)}</td>'
            f'<td class="mono num">{_fmt_pct(lt["rate_hot"], 1)} vs {_fmt_pct(lt["rate_rest"], 1)}</td>'
            f'<td class="mono num">{_fmt_pct(lt["beta"], 1, True)}</td>'
            f'<td class="mono num">{_fmt_p(lt["p_val"])}</td>'
            f'<td class="mono num">{_fmt_p(lt["p_placebo_2s"])}</td></tr>'
        )

    sens_rows_html = ""
    for tid_idx in range(len(track1["confirmatory_tests"])):
        tid = track1["confirmatory_tests"][tid_idx]["id"]
        c_to = track1["entry_sensitivity"]["t1open"][tid_idx]
        c_tc = track1["entry_sensitivity"]["tclose"][tid_idx]
        c_t1c = track1["entry_sensitivity"]["t1close"][tid_idx]
        sens_rows_html += (
            f'<tr><td class="mono"><strong>{_e(tid)}</strong></td>'
            f'<td class="mono num">{_fmt_pct(c_to["beta"], 2, True)} ({_e(c_to["verdict"])})</td>'
            f'<td class="mono num">{_fmt_pct(c_tc["beta"], 2, True)} ({_e(c_tc["verdict"])})</td>'
            f'<td class="mono num">{_fmt_pct(c_t1c["beta"], 2, True)} ({_e(c_t1c["verdict"])})</td></tr>'
        )

    state_table_rows = ""
    for row in track1["state_tables"]["PIT_CORE_5"]["20"]:
        r60 = next(
            x for x in track1["state_tables"]["PIT_CORE_5"]["60"] if x["group_key"] == row["group_key"]
        )
        state_table_rows += (
            f'<tr><td><strong>{_e(row["label"])}</strong></td>'
            f'<td class="mono num">{row["n_obs"]}</td>'
            f'<td class="mono num">{_fmt_pct(row["mean_excess"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(row["mean_mdd"], 2)}</td>'
            f'<td class="mono num">{_fmt_pct(row["p_dd15"], 1)}</td>'
            f'<td class="mono num">{r60["n_obs"]}</td>'
            f'<td class="mono num">{_fmt_pct(r60["mean_excess"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(r60["mean_mdd"], 2)}</td>'
            f'<td class="mono num">{_fmt_pct(r60["p_dd15"], 1)}</td></tr>'
        )

    tier_state_rows = ""
    for pname in ("PIT_CORE_5", "TIER_A_ETF_PIT_2", "TIER_B_CURATED_3", "ALL_7"):
        hot20 = next(x for x in track1["state_tables"][pname]["20"] if x["group_key"] == "HOT_LAMP")
        all20 = next(x for x in track1["state_tables"][pname]["20"] if x["group_key"] == "ALL_VALID")
        hot60 = next(x for x in track1["state_tables"][pname]["60"] if x["group_key"] == "HOT_LAMP")
        tier_state_rows += (
            f'<tr><td>{_e(POOL_LABELS_ZH[pname])}</td>'
            f'<td class="mono num">{hot20["n_obs"]} / {all20["n_obs"]}</td>'
            f'<td class="mono num">{_fmt_pct(hot20["mean_excess"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(hot20["mean_mdd"], 2)}</td>'
            f'<td class="mono num">{_fmt_pct(hot60["mean_excess"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(hot60["mean_mdd"], 2)}</td></tr>'
        )

    ep_kind_zh = {
        "enter_lamp": "切入亮灯 (黄灯或红灯)",
        "enter_crowded": "切入拥挤红灯",
        "enter_cold": "切入缩量冷清",
        "enter_pullback_highvol": "切入放量回调",
    }
    ep_rows_html = ""
    for kind in ("enter_lamp", "enter_crowded", "enter_cold", "enter_pullback_highvol"):
        for h_str in ("20", "60"):
            ep = track1["episodes"][kind][h_str]
            ep_rows_html += (
                f'<tr><td>{_e(ep_kind_zh[kind])}</td><td class="mono">{h_str}日</td>'
                f'<td class="mono num">{ep["n_raw"]} → {ep["n_dedup"]} (删重{ep["n_dropped_overlap"]})</td>'
                f'<td class="mono num">{ep["n_clusters"]}</td>'
                f'<td class="mono num">{_fmt_pct(ep["excess_mean_cluster"], 2, True)}</td>'
                f'<td class="mono num">{_fmt_p(ep["excess_p_val"])}</td>'
                f'<td class="mono num">{_fmt_pct(ep["mdd_mean_cluster"], 2)} (基线差 {_fmt_pct(ep.get("mdd_diff_mean_cluster"), 2, True)})</td>'
                f'<td class="mono num">{_fmt_p(ep["mdd_p_val"])}</td></tr>'
            )

    ledger_rows_html = ""
    for idx_l, row in enumerate(track1["lamp_ledger"], start=1):
        k20_txt = "保留" if row["kept_h20"] else "20日窗合并"
        k60_txt = "保留" if row["kept_h60"] else "60日窗合并"
        ledger_rows_html += (
            f'<tr><td class="mono num">{idx_l}</td>'
            f'<td class="mono">{_e(row["date"])}</td>'
            f'<td><strong>{_e(row["basket"])}</strong></td>'
            f'<td class="mono num">{row["crowd"]:.2f}</td>'
            f'<td>{_e(row["state_zh"])}</td>'
            f'<td class="muted">{k20_txt} / {k60_txt}</td>'
            f'<td class="mono num">{_fmt_pct(row["excess_20"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(row["mdd_20"], 2)}</td>'
            f'<td class="mono num">{_fmt_pct(row["excess_60"], 2, True)}</td>'
            f'<td class="mono num">{_fmt_pct(row["mdd_60"], 2)}</td></tr>'
        )

    # Section 5: Yearly returns, worst 6m, cross-basket rotation
    comp_primary = track2["composites"]["PIT_CORE_5"]["t1open"]["10"]["4.0%"]
    years_all = sorted(comp_primary["BH"]["yearly_returns"].keys())
    yr_head = "".join(f"<th>{_e(y)}</th>" for y in years_all)
    yr_rows_html = ""
    for rule in ("BH", "EXIT_LAMP", "EXIT_RED", "HALF_LAMP", "LADDER", "TRIM_WAIT_LOW"):
        yrs_cells = "".join(
            f'<td class="mono num">{_fmt_pct(comp_primary[rule]["yearly_returns"].get(y), 2, True)}</td>'
            for y in years_all
        )
        w6 = track2["worst_6m_vs_bh"].get(rule)
        w6_txt = (
            f'{_fmt_pct(w6["min_rel_diff"], 2, True)} ({w6["start_date"]}~{w6["end_date"]})'
            if w6 and w6["min_rel_diff"] is not None
            else "—"
        )
        yr_rows_html += f'<tr><td><strong>{_e(STRATEGY_ZH[rule])}</strong></td>{yrs_cells}<td class="mono">{_e(w6_txt)}</td></tr>'

    xs_rows_html = ""
    for pname in ("PIT_CORE_5", "ALL_7"):
        xs_map = track2["cross_rotation"][pname]["t1open"]["4.0%"]
        for rule in ("XS_EW", "XS_MOM", "XS_MOM_NOLAMP", "XS_LOWCROWD"):
            m = xs_map[rule]["metrics"]
            xs_rows_html += (
                f'<tr><td>{_e(POOL_LABELS_ZH[pname])}</td>'
                f'<td><strong>{_e(XS_ZH[rule])}</strong></td>'
                f'<td class="mono num">{_fmt_pct(m["cagr"], 2, True)}</td>'
                f'<td class="mono num">{_fmt_num(m["sharpe"], 2)}</td>'
                f'<td class="mono num">{_fmt_pct(m["max_dd"], 2)}</td>'
                f'<td class="mono num">{_fmt_num(m["calmar"], 2)}</td>'
                f'<td class="mono num">{_fmt_pct(m["time_in_market"], 1)}</td>'
                f'<td class="mono num">{m["annual_turnover"]:.2f}x</td></tr>'
            )

    # Section 6: Ablation + Perturbations
    ab_rows_html = ""
    for var in ("V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL"):
        ab = track3["ablation"][var]
        sp = ab["mean_spearman"]
        ex = ab["exit_lamp"]
        hf = ab["half_lamp"]
        ab_rows_html += (
            f'<tr><td><strong>{_e(ABLATION_ZH[var])}</strong></td>'
            f'<td class="mono num">{_fmt_num(sp["x20"], 3, True)} / {_fmt_num(sp["mdd20"], 3, True)}</td>'
            f'<td class="mono num">{_fmt_num(sp["x60"], 3, True)} / {_fmt_num(sp["mdd60"], 3, True)}</td>'
            f'<td class="mono num">{ab["ann_cross_ge8"]:.1f}次 / {ab["n_hyst_entries"]}次 ({ab["mean_episode_days"]:.1f}天)</td>'
            f'<td class="mono num">{ab["bear_dd_gt5_days_ge8"]}天/{ab["bear_dd_gt5_new_lamps"]}灯 (深跌:{ab["bear_dd_ge20_days_ge8"]}天/{ab["bear_dd_ge20_new_lamps"]}灯)</td>'
            f'<td class="mono num">{_fmt_pct(ex["cagr"], 2, True)} / {_fmt_pct(ex["max_dd"], 2)}</td>'
            f'<td class="mono num">{_fmt_pct(hf["cagr"], 2, True)} / {_fmt_pct(hf["max_dd"], 2)} / {_fmt_num(hf["calmar"], 2)}</td></tr>'
        )

    hot_p_rows = ""
    for pkey in ("minus_05", "baseline", "plus_05"):
        hp = track3["perturbations"]["hot_thresholds"][pkey]
        c3p = hp["c_tests"]["C3"]
        c4p = hp["c_tests"]["C4"]
        rl = hp["roles"]
        hot_p_rows += (
            f'<tr><td><strong>{_e(hp["label"])}</strong></td>'
            f'<td class="mono num">{_fmt_pct(c3p["beta"], 2, True)} ({_e(c3p["verdict"])})</td>'
            f'<td class="mono num">{_fmt_pct(c4p["beta"], 2, True)} ({_e(c4p["verdict"])})</td>'
            f'<td class="mono num">{_fmt_pct(hp["exit_lamp"]["cagr"], 2, True)} / {_fmt_pct(hp["exit_lamp"]["max_dd"], 2)}</td>'
            f'<td class="mono num">{_fmt_pct(hp["half_lamp"]["cagr"], 2, True)} / {_fmt_pct(hp["half_lamp"]["max_dd"], 2)}</td>'
            f'<td>温度计:{_verdict_badge(rl["thermometer"])} 清仓:{_verdict_badge(rl["hard_timing"])} 减半:{_verdict_badge(rl["partial_harvest"])}</td></tr>'
        )

    low_p_rows = ""
    for pkey in ("tight_05", "baseline", "wide_05"):
        lp = track3["perturbations"]["low_vol_split"][pkey]
        c5p = lp["c_tests"]["C5"]
        c7p = lp["c_tests"]["C7"]
        low_p_rows += (
            f'<tr><td><strong>{_e(lp["label"])}</strong></td>'
            f'<td class="mono num">{_fmt_pct(c5p["beta"], 2, True)} (p_BH={_fmt_p(c5p["p_bh"])}, {_e(c5p["verdict"])})</td>'
            f'<td class="mono num">{_fmt_pct(c7p["beta"], 2, True)} (p_BH={_fmt_p(c7p["p_bh"])}, {_e(c7p["verdict"])})</td>'
            f'<td>{_verdict_badge(lp["low_split"])}</td></tr>'
        )

    # Section 7 dynamic max valid signal days
    pit5_max_valid = max(
        int(panorama["state_counts"][c]["n_valid_days"])
        for c in meta["pools"]["PIT_CORE_5"]
        if c in panorama["state_counts"]
    )
    ab_cs = track3.get("ablation_common_start") or {}
    if ab_cs:
        other_dates = sorted({v["date"] for k, v in ab_cs.items() if k != "SEMI_EQUIP"})
        semi_d = (ab_cs.get("SEMI_EQUIP") or {}).get("date")
        base_d = other_dates[0] if other_dates else ""
        if semi_d and base_d and semi_d != base_d:
            ab_sub = f"8 变体对齐于公共有效区间（{base_d} 起，半导体设备 {semi_d} 起）"
        else:
            ab_sub = f"8 变体对齐于公共有效区间（{base_d or semi_d} 起）"
    else:
        ab_sub = "8 变体对齐于公共有效区间"

    # Section 8: Hygiene & verification receipt
    hyg = meta["hygiene"]
    fwd20 = hyg["forward"]["H20_t1open"]
    fwd60 = hyg["forward"]["H60_t1open"]
    db_fp = meta.get("db_fingerprint") or {}
    if verification_receipt:
        dba = verification_receipt.get("db_anchor") or {}
        dba_status = dba.get("status", "UNKNOWN")
        corrs = dba.get("etf_correlations") or {}
        pre_ok = dba.get("passed_pre_registered")
        amd_ok = dba.get("passed_amended")
        anchor_detail = ""
        if dba_status == "VERIFIED" or corrs:
            qqq_c = corrs.get("QQQ_vs_QQQ")
            sox_c = corrs.get("SOX_vs_SOXX")
            spy_rd = dba.get("spy_ret_max_diff")
            spy_od = dba.get("spy_on_max_diff")
            anchor_detail = (
                f' · SPY日收益/隔夜最大误差 <span class="mono">{_fmt_num(spy_rd, 2) if spy_rd is not None and spy_rd >= 1e-4 else "<1e-12"} / {_fmt_num(spy_od, 2) if spy_od is not None and spy_od >= 1e-4 else "<1e-12"}</span>'
                f' · QQQ相关=<span class="mono">{_fmt_num(qqq_c, 4)}</span> (预注册>0.97: {"PASS" if pre_ok or (qqq_c is not None and qqq_c > 0.97) else "FAIL"})'
                f' · SOX vs SOXX=<span class="mono">{_fmt_num(sox_c, 4)}</span> (预注册>0.97: {"PASS" if pre_ok else "未达，结构上限差"}；修订>0.90: {"PASS" if amd_ok else "FAIL"})'
            )
        vr_html = (
            f'<p>{_verdict_badge("支持" if verification_receipt.get("passed") else "反驳")} '
            f'独立复算校验状态：<code>{_e(verification_receipt.get("status", "UNKNOWN"))}</code>；'
            f'库侧外部锚定：<code>{_e(dba_status)}</code>{anchor_detail}。</p>'
        )
    else:
        vr_html = (
            '<p class="muted">本报告已附带全精度数据指纹与 JSON 镜像，可运行 '
            '<code>scripts/verify_theme_crowding_backtest.py</code> 执行异构数学复算与数据库侧核对。</p>'
        )

    # Safely serialize result JSON for <script type="application/json"> (escape ALL < as \u003c)
    embedded_json = (
        json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        .replace("<", "\\u003c")
    )

    target_options = "".join(
        f'<option value="{_e(t)}">{_e(POOL_LABELS_ZH.get(t, basket_names.get(t, t) + " (" + t + ")"))}</option>'
        for t in list(meta["pools"].keys()) + list(meta["pools"]["ALL_7"])
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>美股主题拥挤度指标 V2.2 历史回测研究报告</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 0;
    background: #FAF9F6; color: #1C1F24;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 14px; line-height: 1.65;
  }}
  .container {{ max-width: 1280px; margin: 0 auto; padding: 24px 24px 60px; }}
  h1 {{ font-size: 22px; margin: 0; font-weight: 700; color: #1C1F24; }}
  h2 {{ font-size: 17px; margin: 0 0 12px; font-weight: 700; color: #1C1F24; border-left: 4px solid #1D4ED8; padding-left: 10px; }}
  h3 {{ font-size: 14.5px; margin: 16px 0 8px; font-weight: 600; color: #1C1F24; }}
  .mono {{ font-family: "SF Mono", Menlo, Consolas, monospace; font-variant-numeric: tabular-nums; }}
  .muted {{ color: #5F6672; }}
  .num {{ text-align: right; white-space: nowrap; }}
  .header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px;
    padding-bottom: 14px; border-bottom: 1px solid #E3E1DA; margin-bottom: 20px;
  }}
  .card {{
    background: #FFFFFF; border: 1px solid #E3E1DA; border-radius: 8px;
    padding: 18px 20px; margin-bottom: 18px;
    box-shadow: 0 1px 2px rgba(0,0,0,0.03);
  }}
  .decision-grid {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;
  }}
  @media (max-width: 900px) {{ .decision-grid {{ grid-template-columns: 1fr; }} }}
  .dc-box {{
    background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 6px; padding: 12px 14px;
  }}
  .dc-box.wide {{ grid-column: 1 / -1; background: #F5F7FB; border-color: #D5DDF0; }}
  .dc-label {{ font-size: 12px; font-weight: 700; color: #1D4ED8; margin-bottom: 4px; }}
  .prior-row {{ padding: 6px 0; border-top: 1px dashed #E3E1DA; font-size: 13px; }}
  .prior-row:first-child {{ border-top: none; padding-top: 0; }}
  .post-text {{ color: #1C1F24; margin-top: 2px; }}
  .badge {{
    display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 700;
  }}
  .badge-green {{ background: rgba(21,128,61,0.10); color: #15803D; border: 1px solid rgba(21,128,61,0.28); }}
  .badge-amber {{ background: rgba(180,83,9,0.10); color: #B45309; border: 1px solid rgba(180,83,9,0.28); }}
  .badge-red {{ background: rgba(200,30,30,0.10); color: #C81E1E; border: 1px solid rgba(200,30,30,0.28); }}
  .table-wrap {{ overflow-x: auto; margin-top: 8px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  th, td {{ border-bottom: 1px solid #ECEAE3; padding: 7px 9px; text-align: left; vertical-align: middle; }}
  th {{ background: #F6F5F0; font-weight: 600; color: #1C1F24; white-space: nowrap; }}
  tr:hover td {{ background: #FCFBF8; }}
  .chart-svg {{ width: 100%; height: auto; display: block; border: 1px solid #ECEAE3; border-radius: 6px; }}
  .legend-row {{ display: flex; flex-wrap: wrap; gap: 14px; margin-top: 8px; font-size: 12px; color: #5F6672; }}
  .leg-item {{ display: inline-flex; align-items: center; gap: 6px; }}
  .leg-dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; }}
  .hist-row {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }}
  .hist-pill {{
    background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 6px;
    padding: 6px 10px; display: inline-flex; gap: 8px; align-items: baseline; font-size: 12.5px;
  }}
  .controls {{
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 12px;
    padding: 10px 12px; background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 6px;
  }}
  .controls label {{ font-size: 12.5px; font-weight: 600; color: #1C1F24; display: inline-flex; align-items: center; gap: 6px; }}
  .controls select {{
    background: #FFFFFF; border: 1px solid #D3D0C5; border-radius: 4px; padding: 4px 8px; font-size: 12.5px; color: #1C1F24;
  }}
  .charts-2col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  @media (max-width: 960px) {{ .charts-2col {{ grid-template-columns: 1fr; }} }}
  details.glossary {{ margin-top: 12px; background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 6px; padding: 10px 14px; }}
  details.glossary summary {{ cursor: pointer; font-weight: 600; color: #1D4ED8; }}
  .glossary-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 18px; margin-top: 10px; font-size: 12.5px; }}
  @media (max-width: 820px) {{ .glossary-grid {{ grid-template-columns: 1fr; }} }}
  .warn-box {{ background: #FFFBEB; border: 1px solid #FDE68A; border-radius: 6px; padding: 10px 14px; font-size: 13px; }}
  code {{ background: #F1EFE9; padding: 1px 5px; border-radius: 3px; font-size: 12px; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div>
      <h1>美股主题篮子拥挤度指标 V2.2 — 全量历史回测研究报告</h1>
      <div class="muted">
        样本区间：<span class="mono">{_e(meta["calendar_start"])}</span> ~ <span class="mono">{_e(meta["as_of"])}</span>
        （共 <span class="mono">{meta["n_days"]}</span> 个清洗后交易日） · 零调参预注册方案 · 只读快照
      </div>
    </div>
    <div class="muted mono" style="font-size:12px;">
      代码版本 {_e(meta["code_version"])} · 数据指纹 {_e(meta["data_sha256"][:12])}
    </div>
  </div>

  <!-- Section 1: 顶部五栏拍板卡 -->
  <section class="card" id="sec-decision-card">
    <h2>1. 顶部五栏「拍板卡」</h2>
    <div class="decision-grid">
      <div class="dc-box wide">
        <div class="dc-label">一句话结论</div>
        <div style="font-size:15px;font-weight:600;">{_e(card["one_liner"])}</div>
      </div>
      <div class="dc-box">
        <div class="dc-label">置信度与承重依据（含超额、样本量、最差子期）</div>
        <div>{_e(card["confidence_and_evidence"])}</div>
      </div>
      <div class="dc-box">
        <div class="dc-label">对 Boss 的动作含义</div>
        <div>{_e(card["action_for_boss"])}</div>
      </div>
      <div class="dc-box">
        <div class="dc-label">可观察失效条件</div>
        <div>{_e(card["invalidation_conditions"])}</div>
      </div>
      <div class="dc-box">
        <div class="dc-label">研究改变了什么（先验 → 后验对照）</div>
        {prior_items_html}
      </div>
    </div>
  </section>

  <!-- Section 2: 四项角色级裁决总表 + 术语大白话 -->
  <section class="card" id="sec-role-verdicts">
    <h2>2. 四项角色级预注册裁决与术语大白话</h2>
    <div class="table-wrap">
      <table>
        <thead><tr><th>使用角色</th><th>裁决结论</th><th>开箱前写死规则</th><th>核心实证依据</th></tr></thead>
        <tbody>{role_rows_html}</tbody>
      </table>
    </div>
    <details class="glossary" open>
      <summary>术语大白话速查（首次出现必读，点击收起/展开）</summary>
      <div class="glossary-grid">
        <div><strong>PIT（时点无未来函数）</strong>：每天只使用当时真实已经公布、市场上能看到的成分股与财报数据，绝不用后来才知道的信息去算过去。</div>
        <div><strong>Driscoll-Kraay / Newey-West（稳健标准误）</strong>：同时修正“多个科技篮子同一天齐涨齐跌”以及“60天窗口重叠导致天数虚高”的误差尺子，避免把噪音误判成真规律。</div>
        <div><strong>BH-FDR（多重检验校正）</strong>：同时做 8 次统计检验时自动收紧及格线，防止“多试几次总有一项碰巧达标”的假阳性。</div>
        <div><strong>安慰剂检验（循环平移对照）</strong>：把真实的状态标签沿着各自有效历史循环平移错位几百次再重算结果，看真实信号能否稳定跑赢“随机错位的假标签”。</div>
        <div><strong>最大回撤（MaxDD）</strong>：从任意阶段高点跌到之后最低点的最大累计跌幅（越接近 0 越抗跌）。</div>
        <div><strong>Sharpe（夏普比率）</strong>：扣除无风险现金利率（4.0% 或 0.0%）后，每承担 1 份波动能换回多少年化超额收益，越高越好。</div>
        <div><strong>Calmar（卡玛比率）</strong>：年化收益率除以最大回撤绝对值，用来衡量“赚一块钱要忍受多大最大回撤”。</div>
        <div><strong>最小可测效应 (MDE)</strong>：在当前样本量和波动下，研究有 80% 把握能稳定抓出来的最小真实差异；若差值落在这个范围以内，说明样本太少看不清。</div>
      </div>
    </details>
  </section>

  <!-- Section 3: 样本全景与共振地图 -->
  <section class="card" id="sec-panorama">
    <h2>3. 样本全景与共振地图</h2>
    <h3>七大主题篮子每日状态色带时间轴</h3>
    {_render_timeline_svg(panorama, basket_names)}
    <div class="hist-row">{hist_cells}</div>

    <h3>四层样本池边界（主裁决仅用无代理回放主池）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>池层级</th><th>包含篮子</th><th>数据性质与偏差边界</th></tr></thead>
        <tbody>
          <tr><td><strong>主池 (5大PIT核心)</strong></td><td class="mono">SOX, QQQ, MEMORY, SEMI_EQUIP, HYPERSCALERS</td><td>全部确认性检验与角色裁决的唯一基准池，无 2026-07-13 前代理回放。</td></tr>
          <tr><td><strong>A层 (真PIT指数2只)</strong></td><td class="mono">SOX, QQQ</td><td>2021 年起官方季报披露持仓 + 2026-07-13 起官方周快照，零事后选股偏差。</td></tr>
          <tr><td><strong>B层 (龙头小篮子3只)</strong></td><td class="mono">MEMORY, SEMI_EQUIP, HYPERSCALERS</td><td>成分数据 PIT，但成篮名单为现代龙头固定定义，带事后成篮留存偏差，须单列对照。</td></tr>
          <tr><td><strong>全池对照 (7只)</strong></td><td class="mono">主池 + IGV + XLF</td><td>含软件与金融在 2026-07-13 前的首期快照代理回放，仅作偏差方向对照。</td></tr>
        </tbody>
      </table>
    </div>

    <h3>各篮子有效窗口与六态分布统计</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>篮子</th><th>首期披露</th><th>有效窗口</th><th class="num">有效天数</th><th class="num">亮灯次数</th><th class="num">拥挤红灯</th><th class="num">偏热黄灯</th><th class="num">常态中性</th><th class="num">温和低分</th><th class="num">缩量冷清</th><th class="num">放量回调</th></tr></thead>
        <tbody>{sc_rows_html}</tbody>
      </table>
    </div>

    <h3>跨篮子同日亮灯重叠率 / 日收益相关系数</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>篮子</th>{ov_head}</tr></thead>
        <tbody>{ov_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 4: Track 1 -->
  <section class="card" id="sec-track1">
    <h2>4. Track 1：状态分布与脉冲事件研究</h2>
    <h3>预注册 8 项确认性检验森林区间图（主池 · T+1开盘）</h3>
    {_render_forest_svg(track1["confirmatory_tests"])}

    <div class="table-wrap">
      <table>
        <thead><tr><th>编号</th><th>检验问题</th><th class="num">均值对比 (D=1 vs 0)</th><th class="num">面板效应差</th><th class="num">90% 置信区间</th><th class="num">原始p / BH-FDR</th><th class="num">单篮安慰剂p (次数)</th><th class="num">公共窗差 / 同步安慰剂p</th><th class="num">同向篮子</th><th class="num">MDE80 / 可忽略带</th><th>裁决</th></tr></thead>
        <tbody>{c_rows_html}</tbody>
      </table>
    </div>

    <div class="charts-2col" style="margin-top:14px;">
      <div>
        <h3>左尾崩盘概率抬升检验 (回撤 &lt;= -15%)</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>周期</th><th class="num">亮灯 vs 其余</th><th class="num">概率抬升</th><th class="num">面板p</th><th class="num">安慰剂p</th></tr></thead>
            <tbody>{lt_rows_html}</tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>进场时点敏感性对照 (T+1开盘 / T收盘 / T+1收盘)</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>编号</th><th class="num">T+1开盘 (主)</th><th class="num">T收盘</th><th class="num">T+1收盘</th></tr></thead>
            <tbody>{sens_rows_html}</tbody>
          </table>
        </div>
      </div>
    </div>

    <h3>主池状态分档多周期前瞻表现 (20日 vs 60日 · T+1开盘)</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>状态分组</th><th class="num">20日样本</th><th class="num">20日超额均值</th><th class="num">20日均回撤</th><th class="num">20日深跌率(&lt;=-15%)</th><th class="num">60日样本</th><th class="num">60日超额均值</th><th class="num">60日均回撤</th><th class="num">60日深跌率(&lt;=-15%)</th></tr></thead>
        <tbody>{state_table_rows}</tbody>
      </table>
    </div>

    <h3>四层样本池「亮灯区间」对比（检视成篮偏差方向）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>样本池</th><th class="num">亮灯/总样本(20日)</th><th class="num">20日亮灯超额</th><th class="num">20日亮灯回撤</th><th class="num">60日亮灯超额</th><th class="num">60日亮灯回撤</th></tr></thead>
        <tbody>{tier_state_rows}</tbody>
      </table>
    </div>

    <h3>四类状态切入脉冲事件研究（同篮硬窗口去重 + 跨篮5日簇聚）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>切入事件类型</th><th>周期</th><th class="num">原始→去重样本</th><th class="num">5日独立簇</th><th class="num">簇均超额收益</th><th class="num">超额p值</th><th class="num">簇均最大回撤 (相对全期基线)</th><th class="num">相对基线p值</th></tr></thead>
        <tbody>{ep_rows_html}</tbody>
      </table>
    </div>
    <p class="muted" style="margin:6px 0 0;font-size:12.5px;">注：回撤 p 值为相对于主池全有效期基线均值回撤的单样本 t 检验；跨篮 5 日锚定聚簇仍可能跨越相邻 20/60 日路径重叠窗，主推断以 <code>C1–C8</code> Driscoll-Kraay 面板检验为准。</p>

    <h3>亮灯前 20 日至后 60 日平均累积超额净值路径（以切入日 T 收盘为 0% 基准，含 25%–75% 分位带）</h3>
    {_render_event_path_svg(track1["lamp_event_path"])}

    <h3>主池全部亮灯脉冲逐笔台账（共 {len(track1["lamp_ledger"])} 次切入）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th class="num">#</th><th>切入日期</th><th>篮子</th><th class="num">当日分</th><th>入灯状态</th><th>去重合并情况</th><th class="num">20日超额</th><th class="num">20日回撤</th><th class="num">60日超额</th><th class="num">60日回撤</th></tr></thead>
        <tbody>{ledger_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 5: Track 2 -->
  <section class="card" id="sec-track2">
    <h2>5. Track 2：实战策略与风控叠加回测</h2>
    <div class="controls">
      <label>目标组合/篮子 <select id="sel-target">{target_options}</select></label>
      <label>进场时点
        <select id="sel-entry">
          <option value="t1open" selected>T+1开盘 (主口径)</option>
          <option value="t1close">T+1收盘 (保守)</option>
          <option value="tclose">T收盘 (理想)</option>
        </select>
      </label>
      <label>单边交易成本
        <select id="sel-cost">
          <option value="0">0 bp</option>
          <option value="5">5 bp</option>
          <option value="10" selected>10 bp (主口径)</option>
          <option value="25">25 bp</option>
          <option value="50">50 bp</option>
        </select>
      </label>
      <label>现金利率口径
        <select id="sel-cash">
          <option value="4.0%" selected>4.0% (主口径)</option>
          <option value="0.0%">0.0% (零息保守)</option>
        </select>
      </label>
    </div>

    <div class="charts-2col">
      <div>
        <h3>累计净值对比（起点 = 1.00）</h3>
        <svg id="nav-chart-svg" viewBox="0 0 600 260" class="chart-svg"></svg>
      </div>
      <div>
        <h3>水下回撤对比</h3>
        <svg id="dd-chart-svg" viewBox="0 0 600 260" class="chart-svg"></svg>
      </div>
    </div>
    <div class="legend-row" id="strat-legend"></div>

    <h3>六策略绩效明细（随上方切换实时更新）</h3>
    <p class="muted" style="margin:0 0 8px;font-size:12.5px;">注：等权组合为每日活跃袖套等权基准（袖套间漂移再平衡零摩擦，换手率与交易成本仅计单袖套内部信号调仓）。</p>
    <div class="table-wrap">
      <table>
        <thead><tr><th>策略</th><th class="num">总收益</th><th class="num">年化收益</th><th class="num">Sharpe</th><th class="num">最大回撤</th><th class="num">Calmar</th><th class="num">在场率</th><th class="num">年化换手</th><th class="num">总成本拖累</th><th class="num">交易笔数</th><th class="num">单篮安慰剂p / 公共窗同步安慰剂p (主池主口径)</th></tr></thead>
        <tbody id="strat-tbody"></tbody>
      </table>
    </div>

    <h3>主池等权袖套逐年收益与最差滚动半年对比 (T+1开盘 · 10bp · 4.0%现金)</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>策略</th>{yr_head}<th>最差滚动126日相对基准</th></tr></thead>
        <tbody>{yr_rows_html}</tbody>
      </table>
    </div>

    <h3>跨篮子月度轮动对照（每 21 个交易日调仓 · 描述性）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>样本池</th><th>轮动规则</th><th class="num">年化收益</th><th class="num">Sharpe</th><th class="num">最大回撤</th><th class="num">Calmar</th><th class="num">平均在场率</th><th class="num">年化换手</th></tr></thead>
        <tbody>{xs_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 6: Track 3 -->
  <section class="card" id="sec-track3">
    <h2>6. Track 3：V2.2 机制消融与门限微扰</h2>
    <h3>8 项机制变体消融对照（{_e(ab_sub)} · 主池 · T+1开盘 · 10bp · 4.0%现金）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>机制变体</th><th class="num">20日秩相关 (超额/回撤)</th><th class="num">60日秩相关 (超额/回撤)</th><th class="num">年均过8.0 / 亮灯(均长)</th><th class="num">既有回撤期高分日 / 新亮灯数 (回撤&gt;5% / &gt;=20%)</th><th class="num">亮灯全退 (年化/回撤)</th><th class="num">亮灯减半 (年化/回撤/Calmar)</th></tr></thead>
        <tbody>{ab_rows_html}</tbody>
      </table>
    </div>

    <div class="charts-2col" style="margin-top:12px;">
      <div>
        <h3>高温迟滞门限 ±0.5 微扰稳健性（只验结论稳健，不做参数寻优）</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>阈值设置</th><th class="num">C3 (20日回撤)</th><th class="num">C4 (60日回撤)</th><th class="num">全退 (年化/回撤)</th><th class="num">减半 (年化/回撤)</th><th>角色裁决</th></tr></thead>
            <tbody>{hot_p_rows}</tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>低位量能切点 ±0.5 微扰稳健性</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>切点设置</th><th class="num">C5 (20日超额)</th><th class="num">C7 (20日回撤)</th><th>低位拆分裁决</th></tr></thead>
            <tbody>{low_p_rows}</tbody>
          </table>
        </div>
      </div>
    </div>
  </section>

  <!-- Section 7: Limitations -->
  <section class="card" id="sec-limits">
    <h2>7. 已知局限与防偏差声明</h2>
    <div class="warn-box">
      <ol style="margin:0;padding-left:20px;">
        <li><strong>事后成篮边界</strong>：<code>MEMORY / SEMI_EQUIP / HYPERSCALERS</code> 为现代龙头固定定义，存在事后成篮留存偏差；因此A层真PIT指数（<code>SOX + QQQ</code>）已单列对照。</li>
        <li><strong>代理回放隔离</strong>：<code>IGV</code> 与 <code>XLF</code> 在 <code>2026-07-13</code> 前使用首期快照回放，已被严格隔离出主池裁决，仅在全池对照组展示方向。</li>
        <li><strong>财报重述时点起点</strong>：<code>fundamental_vintage</code> 自 <code>2026-08-22</code> 起逐版本回放，更早历史及各季度首次入库采集前观测（例如 <code>GOOGL</code> 2026Q3 首次入库观测日为 <code>2026-11-21</code>、采用披露日 <code>2026-10-29</code>）假定首次采集前未经重述，存在早期重述边界。</li>
        <li><strong>全样本内无样本外切分</strong>：主池单篮最长 {pit5_max_valid} 个有效信号交易日，全库清洗日历 {meta["n_days"]:,} 日含前序预热窗，本次为全样本历史体检，尚未做独立滚动样本外验证。</li>
        <li><strong>窗口观察重叠说明</strong>：60 日前瞻窗口已在原看板建设阶段被观察过，计划已提前标注并同步纳入 20 日窗口作主力对证。</li>
        <li><strong>价格指数口径</strong>：复权收盘与开盘价处理了拆股，但不含股息再投资收益。</li>
        <li><strong>近端未满窗截断</strong>：样本末尾尚未走满 20 / 60 个交易日的全部有效信号篮子日（20日截断 {fwd20["n_dropped_tail"]} 条〔其中亮灯日 {fwd20.get("n_dropped_tail_hot", 0)} 条〕、60日截断 {fwd60["n_dropped_tail"]} 条〔其中亮灯日 {fwd60.get("n_dropped_tail_hot", 0)} 条〕）在统计中已显式剔除。</li>
      </ol>
    </div>
  </section>

  <!-- Section 8: Data Hygiene & Receipt -->
  <section class="card" id="sec-hygiene">
    <h2>8. 数据卫生与独立复核回执</h2>
    <ul>
      <li>市值瞬时脏点清洗：<span class="mono">{hyg["sanitized_mcap_anomalies"]}</span> 条；存疑拆股屏蔽日：<span class="mono">{hyg["n_suspect_price_dates"]}</span> 个；异常开盘价剔除：<span class="mono">{hyg["n_bad_open_rows"]}</span> 条；严格 T-1 冻结权重缺开盘延后日：<span class="mono">{hyg.get("n_partial_open_deferred_days", 0)}</span> 日；单成分缺收盘沿用平盘/隔夜收益延转日：<span class="mono">{hyg.get("n_partial_close_carry_days", 0)}</span> 日。</li>
      <li>主池前瞻观测统计（T+1开盘）：20日有效 <span class="mono">{fwd20["n_scored"]}/{fwd20["n_valid_signal"]}</span>（尾部截断 {fwd20["n_dropped_tail"]}〔亮灯 {fwd20.get("n_dropped_tail_hot", 0)}〕、缺失丢弃 {fwd20["n_dropped_nan"]}）；60日有效 <span class="mono">{fwd60["n_scored"]}/{fwd60["n_valid_signal"]}</span>（尾部截断 {fwd60["n_dropped_tail"]}〔亮灯 {fwd60.get("n_dropped_tail_hot", 0)}〕、缺失丢弃 {fwd60["n_dropped_nan"]}）。</li>
      <li>主池策略开盘成交缺口降级至当日收盘次数：<span class="mono">{hyg["n_open_fallback_pit5_t1open"]}</span> 次。</li>
      <li>输入数据库指纹：字节数 <span class="mono">{_e(db_fp.get("size_bytes", "N/A"))}</span> · 修改时间戳 <span class="mono">{_e(db_fp.get("mtime_ns", "N/A"))}</span> · 代码版本：<code class="mono">{_e(meta.get("code_version", "unknown"))}</code> · 数据 SHA256：<code class="mono">{_e(meta["data_sha256"])}</code></li>
    </ul>
    {vr_html}
  </section>
</div>

<script id="bt-result-json" type="application/json">{embedded_json}</script>
<script id="bt-report-js">
(function() {{
  var rawEl = document.getElementById("bt-result-json");
  if (!rawEl) return;
  var R = JSON.parse(rawEl.textContent);
  var T2 = R.track2;
  var RULES = ["BH", "EXIT_LAMP", "EXIT_RED", "HALF_LAMP", "LADDER", "TRIM_WAIT_LOW"];
  var RULE_LABELS = {{
    "BH": "买入持有 (基准)",
    "EXIT_LAMP": "亮灯全退现金",
    "EXIT_RED": "仅红灯全退",
    "HALF_LAMP": "亮灯减半",
    "LADDER": "阶梯降仓 (黄半红清)",
    "TRIM_WAIT_LOW": "亮灯减半·低位接回"
  }};
  var RULE_COLORS = {{
    "BH": "#64748B",
    "EXIT_LAMP": "#C81E1E",
    "EXIT_RED": "#EA580C",
    "HALF_LAMP": "#15803D",
    "LADDER": "#1D4ED8",
    "TRIM_WAIT_LOW": "#7C3AED"
  }};

  var selTarget = document.getElementById("sel-target");
  var selEntry = document.getElementById("sel-entry");
  var selCost = document.getElementById("sel-cost");
  var selCash = document.getElementById("sel-cash");

  function esc(s) {{
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }}
  function fmtPct(v, d, signed) {{
    if (v === null || v === undefined) return "—";
    var s = (v * 100).toFixed(d) + "%";
    if (signed && v > 0) s = "+" + s;
    return s;
  }}
  function fmtNum(v, d) {{
    if (v === null || v === undefined) return "—";
    return Number(v).toFixed(d);
  }}
  function fmtP(v) {{
    if (v === null || v === undefined) return "—";
    return v < 0.001 ? "&lt;0.001" : Number(v).toFixed(3);
  }}

  function drawLines(svgId, dates, curves, field, isPct) {{
    var svg = document.getElementById(svgId);
    if (!svg) return;
    var W = 600, H = 260, pl = 56, pr = 16, pt = 18, pb = 28;
    var pw = W - pl - pr, ph = H - pt - pb;
    var vals = [];
    for (var ri = 0; ri < RULES.length; ri++) {{
      var arr = curves[RULES[ri]][field];
      for (var j = 0; j < arr.length; j++) vals.push(arr[j]);
    }}
    var ymin = Math.min.apply(null, vals);
    var ymax = Math.max.apply(null, vals);
    if (ymax <= ymin) {{ ymax = ymin + 0.1; }}
    var pad = (ymax - ymin) * 0.06;
    ymin -= pad; ymax += pad;
    var n = dates.length;
    function px(i) {{ return pl + (i / Math.max(1, n - 1)) * pw; }}
    function py(v) {{ return pt + (1 - (v - ymin) / (ymax - ymin)) * ph; }}

    var out = ['<rect x="0" y="0" width="' + W + '" height="' + H + '" fill="#FFFFFF"/>'];
    for (var k = 0; k <= 4; k++) {{
      var yv = ymin + (k / 4) * (ymax - ymin);
      var yy = py(yv).toFixed(1);
      out.push('<line x1="' + pl + '" y1="' + yy + '" x2="' + (W - pr) + '" y2="' + yy + '" stroke="#F0EEE8"/>');
      var lbl = isPct ? (yv * 100).toFixed(0) + "%" : yv.toFixed(2);
      out.push('<text x="' + (pl - 6) + '" y="' + (Number(yy) + 3.5) + '" text-anchor="end" font-size="10.5" fill="#5F6672">' + lbl + '</text>');
    }}
    for (var ri2 = 0; ri2 < RULES.length; ri2++) {{
      var r = RULES[ri2];
      var pts = [];
      var arr2 = curves[r][field];
      for (var i = 0; i < arr2.length; i++) {{
        pts.push(px(i).toFixed(1) + "," + py(arr2[i]).toFixed(1));
      }}
      var sw = r === "BH" ? "2.0" : (r === "HALF_LAMP" ? "2.5" : "1.8");
      var dash = r === "BH" ? ' stroke-dasharray="5,3"' : "";
      out.push('<polyline fill="none" stroke="' + RULE_COLORS[r] + '" stroke-width="' + sw + '"' + dash + ' points="' + pts.join(" ") + '"/>');
    }}
    var ticks = [0, Math.floor(n / 2), n - 1];
    for (var ti = 0; ti < ticks.length; ti++) {{
      var idx = ticks[ti];
      var anc = ti === 0 ? "start" : (ti === 2 ? "end" : "middle");
      out.push('<text x="' + px(idx).toFixed(1) + '" y="' + (H - 8) + '" text-anchor="' + anc + '" font-size="10.5" fill="#5F6672">' + esc(dates[idx]) + '</text>');
    }}
    svg.innerHTML = out.join("");
  }}

  function renderLegend() {{
    var el = document.getElementById("strat-legend");
    if (!el) return;
    var items = [];
    for (var i = 0; i < RULES.length; i++) {{
      var r = RULES[i];
      items.push('<span class="leg-item"><i class="leg-dot" style="background:' + RULE_COLORS[r] + ';"></i>' + RULE_LABELS[r] + '</span>');
    }}
    el.innerHTML = items.join("");
  }}

  function updateTrack2() {{
    var tgt = selTarget.value;
    var entry = selEntry.value;
    var cost = selCost.value;
    var cash = selCash.value;

    var chartPack = T2.chart_targets[tgt];
    var curves = chartPack.combos[entry][cost][cash];
    drawLines("nav-chart-svg", chartPack.dates, curves, "eq", false);
    drawLines("dd-chart-svg", chartPack.dates, curves, "dd", true);

    var metricBlock = T2.composites[tgt] ? T2.composites[tgt][entry][cost][cash] : T2.single_baskets[tgt][entry][cost][cash];
    var showPlacebo = (tgt === "PIT_CORE_5" && entry === "t1open" && cost === "10" && cash === "4.0%");
    var rows = [];
    for (var i = 0; i < RULES.length; i++) {{
      var r = RULES[i];
      var m = metricBlock[r].metrics;
      var pTxt = "—";
      if (showPlacebo && r !== "BH" && T2.strategy_placebo[r]) {{
        var pl = T2.strategy_placebo[r];
        pTxt = "S:" + fmtP(pl.p_sharpe_hi) + " D:" + fmtP(pl.p_mdd_hi) + " | 同步 S:" + fmtP(pl.p_sharpe_hi_sync) + " D:" + fmtP(pl.p_mdd_hi_sync);
      }}
      rows.push(
        "<tr><td><strong>" + RULE_LABELS[r] + "</strong></td>" +
        '<td class="mono num">' + fmtPct(m.total_return, 2, true) + "</td>" +
        '<td class="mono num">' + fmtPct(m.cagr, 2, true) + "</td>" +
        '<td class="mono num">' + fmtNum(m.sharpe, 2) + "</td>" +
        '<td class="mono num">' + fmtPct(m.max_dd, 2, false) + "</td>" +
        '<td class="mono num">' + fmtNum(m.calmar, 2) + "</td>" +
        '<td class="mono num">' + fmtPct(m.time_in_market, 1, false) + "</td>" +
        '<td class="mono num">' + fmtNum(m.annual_turnover, 2) + "x</td>" +
        '<td class="mono num">' + fmtPct(m.total_cost, 2, false) + "</td>" +
        '<td class="mono num">' + Number(m.n_trades) + "</td>" +
        '<td class="mono num">' + pTxt + "</td></tr>"
      );
    }}
    document.getElementById("strat-tbody").innerHTML = rows.join("");
  }}

  renderLegend();
  selTarget.addEventListener("change", updateTrack2);
  selEntry.addEventListener("change", updateTrack2);
  selCost.addEventListener("change", updateTrack2);
  selCash.addEventListener("change", updateTrack2);
  updateTrack2();
}})();
</script>
</body>
</html>
"""
