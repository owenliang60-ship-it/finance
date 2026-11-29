"""Standalone self-contained plain-Chinese light-theme HTML report renderer for Theme Crowding V2.2 Backtest."""
from __future__ import annotations

import html as html_lib
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence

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
    "PIT_CORE_5": "5个核心板块平分资金 (主考场·无凑数作弊)",
    "TIER_A_ETF_PIT_2": "A层 官方指数2只 (费半SOX + 纳指QQQ)",
    "TIER_B_CURATED_3": "B层 细分龙头3只 (存储 + 设备 + 云巨头)",
    "ALL_7": "全部7个板块对照 (含软件IGV + 金融XLF代理)",
}

STRATEGY_ZH = {
    "BH": "一直拿着不动 (买入持有基准)",
    "EXIT_LAMP": "一亮灯就全卖光 (亮灯全退现金)",
    "EXIT_RED": "只有红灯才全卖光 (仅红灯全退)",
    "HALF_LAMP": "亮灯卖一半·灯灭立刻买回 (亮灯减半)",
    "LADDER": "黄灯卖一半·红灯全卖光 (阶梯降仓)",
    "TRIM_WAIT_LOW": "亮灯卖一半·等冷清再买回 (减半低位接回)",
}

XS_ZH = {
    "XS_EW": "每月平分资金 (等权基准)",
    "XS_MOM": "每月买近1个月最猛的前K个板块",
    "XS_MOM_NOLAMP": "每月买最猛前K个·但避开亮灯板块",
    "XS_LOWCROWD": "每月专挑分数最低最冷清的前K个板块",
}

ABLATION_ZH = {
    "V22": "V2.2 现行升级版 (完整版)",
    "NO_EMA": "去掉 3 日平滑 (看毛刺有多大)",
    "NO_GATE": "去掉大跌保护门 (看暴跌后会否误报)",
    "VAL500": "估值改短窗口 500 天",
    "V1": "V1 老版本 (无平滑·无迟滞·无大跌保护)",
    "D_RET": "只看涨幅与波动单维度",
    "D_VOL": "只看成交拥挤度单维度",
    "D_VAL": "只看估值贵贱单维度",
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
        txt = "支持（实测有效）"
    elif v == "反驳":
        cls = "badge-red"
        txt = "反驳（实测证伪·别这么用）"
    else:
        cls = "badge-amber"
        txt = "证据不足（可作参考·别当死命令）"
    return f'<span class="badge {cls}">{_e(txt)}</span>'


def _verdict_badge_short(v: str) -> str:
    if v == "支持":
        cls = "badge-green"
    elif v == "反驳":
        cls = "badge-red"
    else:
        cls = "badge-amber"
    return f'<span class="badge {cls}">{_e(v)}</span>'


def _split_numbered_items(text: str) -> str:
    """Render ①/②/③ or 【...】 clauses as clean readable bullet paragraphs."""
    for sep in ("①", "②", "③", "④"):
        text = text.replace(sep, f"\n{sep}")
    text = text.replace(" 【", "\n【")
    chunks = [c.strip() for c in text.split("\n") if c.strip()]
    if len(chunks) <= 1:
        return f"<p style='margin:0;'>{_e(text)}</p>"
    return "".join(f"<div class='bullet-line'>{_e(c)}</div>" for c in chunks)


def _render_strategy_bars_svg(comp_primary: Mapping[str, Any]) -> str:
    """Render an intuitive side-by-side horizontal bar chart of CAGR and MaxDD for the 6 rules."""
    order = ("BH", "TRIM_WAIT_LOW", "EXIT_RED", "HALF_LAMP", "LADDER", "EXIT_LAMP")
    short_names = {
        "BH": "一直拿着不动（基准）",
        "TRIM_WAIT_LOW": "亮灯减半·等冷清再接回",
        "EXIT_RED": "只有红灯才全卖光",
        "HALF_LAMP": "亮灯减半·灯灭立刻买回",
        "LADDER": "黄灯减半·红灯全卖光",
        "EXIT_LAMP": "一亮灯就全卖光（最差）",
    }
    colors = {
        "BH": "#334155",
        "TRIM_WAIT_LOW": "#0F766E",
        "EXIT_RED": "#7C3AED",
        "HALF_LAMP": "#1D4ED8",
        "LADDER": "#D97706",
        "EXIT_LAMP": "#C81E1E",
    }
    cagrs = [max(0.0, float(comp_primary[r]["metrics"]["cagr"])) for r in order]
    mdds = [abs(float(comp_primary[r]["metrics"]["max_dd"])) for r in order]
    max_cagr = max(0.10, max(cagrs) * 1.18)
    max_mdd = max(0.10, max(mdds) * 1.18)

    w = 980
    row_h = 38
    top_pad = 36
    h = top_pad + len(order) * row_h + 18
    left_label_w = 205
    col1_x = left_label_w + 10
    col1_w = 340
    col2_x = col1_x + col1_w + 65
    col2_w = 290

    parts: List[str] = [
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="六种策略年化收益与最大回撤直观对比图">',
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>',
        f'<text x="{col1_x}" y="22" font-size="12.5" font-weight="700" fill="#1C1F24">年化收益率（越长赚得越多）</text>',
        f'<text x="{col2_x}" y="22" font-size="12.5" font-weight="700" fill="#1C1F24">最大回撤幅度（越短越抗跌）</text>',
    ]

    for idx, r in enumerate(order):
        m = comp_primary[r]["metrics"]
        cagr_v = float(m["cagr"])
        mdd_v = float(m["max_dd"])
        y = top_pad + idx * row_h
        bar_y = y + 7
        bar_h = 20
        col = colors[r]

        if idx % 2 == 1:
            parts.append(f'<rect x="8" y="{y}" width="{w - 16}" height="{row_h - 2}" rx="4" fill="#FAF9F6"/>')

        parts.append(
            f'<text x="{left_label_w - 6}" y="{y + 21}" text-anchor="end" font-size="12.5" font-weight="600" fill="#1C1F24">'
            f"{_e(short_names[r])}</text>"
        )

        w1 = max(2.0, (max(0.0, cagr_v) / max_cagr) * col1_w)
        parts.append(f'<rect x="{col1_x}" y="{bar_y}" width="{w1:.1f}" height="{bar_h}" rx="3" fill="{col}" opacity="0.88"/>')
        parts.append(
            f'<text x="{col1_x + w1 + 7:.1f}" y="{y + 21}" font-size="12" font-weight="700" fill="{col}">'
            f"{cagr_v:+.2%}</text>"
        )

        w2 = max(2.0, (abs(mdd_v) / max_mdd) * col2_w)
        dd_fill = "#0F766E" if r == "TRIM_WAIT_LOW" else "#94A3B8"
        parts.append(f'<rect x="{col2_x}" y="{bar_y}" width="{w2:.1f}" height="{bar_h}" rx="3" fill="{dd_fill}" opacity="0.78"/>')
        parts.append(
            f'<text x="{col2_x + w2 + 7:.1f}" y="{y + 21}" font-size="12" font-weight="600" fill="#334155">'
            f"{mdd_v:.2%}</text>"
        )

    parts.append("</svg>")
    return "".join(parts)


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
        f'<svg viewBox="0 0 {w} {h}" class="chart-svg" role="img" aria-label="七大主题板块状态时间轴">',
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
    return "".join(parts) + f'<div class="legend-row">{legend}<span class="leg-item"><i class="leg-dot" style="background:#ECEAE3;"></i>攒够500天前（预热未打分）</span></div>'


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
        '<span class="leg-item"><i class="leg-dot" style="background:#ECEAE3;border:1px solid #C9C5B9;"></i>可忽略微小波动带 (±0.25 标准差)</span>'
        '<span class="leg-item"><i class="leg-dot" style="background:#64748B;"></i>竖短线: 当前样本量有80%把握看清的最小差距 (MDE)</span>'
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
            lbl = "亮灯当天(T)" if tv == 0 else f"T{tv:+d}天"
            parts.append(f'<text x="{_px(tv):.1f}" y="{h - 10}" text-anchor="middle" font-size="10.5" fill="#5F6672">{lbl}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render_backtest_html(result: dict, verification_receipt: Optional[dict] = None) -> str:
    """Render self-contained plain-Chinese light-theme HTML backtest report driven 100% by `result`."""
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

    comp_primary = track2["composites"]["PIT_CORE_5"]["t1open"]["10"]["4.0%"]
    bh_m = comp_primary["BH"]["metrics"]
    ex_m = comp_primary["EXIT_LAMP"]["metrics"]
    hf_m = comp_primary["HALF_LAMP"]["metrics"]
    tr_m = comp_primary["TRIM_WAIT_LOW"]["metrics"]

    c_by_id = {x["id"]: x for x in track1["confirmatory_tests"]}

    def _c_beta(cid: str) -> Optional[float]:
        return (c_by_id.get(cid) or {}).get("beta")

    c4_abs_txt = _fmt_pct(abs(_c_beta("C4")), 2) if _c_beta("C4") is not None else "—"
    lt60 = track1["left_tail_tests"]["mdd15_60"]
    ab_v22 = track3["ablation"]["V22"]
    ab_v1 = track3["ablation"]["V1"]
    ab_ng = track3["ablation"]["NO_GATE"]
    xs_pit5 = track2["cross_rotation"]["PIT_CORE_5"]["t1open"]["4.0%"]

    # Section 1: Prior vs Posterior
    prior_items_html = "".join(
        f'<div class="prior-row"><div><strong>回测前以为：</strong>{_e(p["prior_text"])}</div>'
        f'<div class="post-text"><strong>{_e(p["posterior"])}</strong></div></div>'
        for p in card["prior_vs_posterior"]
    )

    # Section 2: 4 role verdicts
    role_rows_html = "".join(
        f'<tr><td><strong>{_e(roles[rk]["name"])}</strong></td>'
        f'<td>{_verdict_badge(roles[rk]["verdict"])}</td>'
        f'<td class="muted">{_e(roles[rk]["rule_summary"])}</td>'
        f'<td>{_e(roles[rk]["key_evidence"])}</td></tr>'
        for rk in ("hard_timing", "thermometer", "partial_harvest", "low_split")
    )

    # Section 3 (Panorama): state counts + overlap matrix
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
        f'<div class="hist-pill"><span class="muted">同一天 {k} 个板块同时亮灯</span><strong class="mono">{v} 天</strong></div>'
        for k, v in panorama["pit5_concurrent_hot_hist"].items()
    )

    # Track 1 tables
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
            f'<td>{_verdict_badge_short(item["verdict"])}</td></tr>'
        )

    lt_rows_html = ""
    for key, lbl in (("mdd15_20", "之后 1 个月（20交易日）大跌超 15%"), ("mdd15_60", "之后 3 个月（60交易日）大跌超 15%")):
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
        "enter_lamp": "刚亮灯那天买入看后续（黄灯或红灯）",
        "enter_crowded": "刚升上拥挤红灯那天",
        "enter_cold": "刚跌进缩量冷清区那天",
        "enter_pullback_highvol": "刚跌进放量回调区那天",
    }
    ep_rows_html = ""
    for kind in ("enter_lamp", "enter_crowded", "enter_cold", "enter_pullback_highvol"):
        for h_str in ("20", "60"):
            ep = track1["episodes"][kind][h_str]
            ep_rows_html += (
                f'<tr><td>{_e(ep_kind_zh[kind])}</td><td class="mono">{h_str}日</td>'
                f'<td class="mono num">{ep["n_raw"]} → {ep["n_dedup"]} (合并相邻{ep["n_dropped_overlap"]}次)</td>'
                f'<td class="mono num">{ep["n_clusters"]}</td>'
                f'<td class="mono num">{_fmt_pct(ep["excess_mean_cluster"], 2, True)}</td>'
                f'<td class="mono num">{_fmt_p(ep["excess_p_val"])}</td>'
                f'<td class="mono num">{_fmt_pct(ep["mdd_mean_cluster"], 2)} (比平时差 {_fmt_pct(ep.get("mdd_diff_mean_cluster"), 2, True)})</td>'
                f'<td class="mono num">{_fmt_p(ep["mdd_p_val"])}</td></tr>'
            )

    ledger_rows_html = ""
    for idx_l, row in enumerate(track1["lamp_ledger"], start=1):
        k20_txt = "独立保留" if row["kept_h20"] else "20日内重复已合并"
        k60_txt = "独立保留" if row["kept_h60"] else "60日内重复已合并"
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

    # Track 2 tables
    years_all = sorted(comp_primary["BH"]["yearly_returns"].keys())
    yr_head = "".join(f"<th>{_e(y)}年</th>" for y in years_all)
    yr_rows_html = ""
    for rule in ("BH", "TRIM_WAIT_LOW", "EXIT_RED", "HALF_LAMP", "LADDER", "EXIT_LAMP"):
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

    # Track 3: Ablation + Perturbations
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
            f'<td class="mono num">{ab["bear_dd_gt5_days_ge8"]}天/{ab["bear_dd_gt5_new_lamps"]}灯 (深跌≥20%:{ab["bear_dd_ge20_days_ge8"]}天/{ab["bear_dd_ge20_new_lamps"]}灯)</td>'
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
            f'<td>温度计:{_verdict_badge_short(rl["thermometer"])} 清仓:{_verdict_badge_short(rl["hard_timing"])} 减半:{_verdict_badge_short(rl["partial_harvest"])}</td></tr>'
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
            f'<td>{_verdict_badge_short(lp["low_split"])}</td></tr>'
        )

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
        etf_c = dba.get("etf_correlations") or {}
        pre_th = dba.get("pre_registered_thresholds") or {}
        amd_th = dba.get("amended_structural_thresholds") or {}
        qqq_c = etf_c.get("QQQ_vs_QQQ")
        sox_c = etf_c.get("SOX_vs_SOXX")
        vr_html = (
            f'<p>{_verdict_badge_short("支持" if verification_receipt.get("passed") else "反驳")} '
            f'独立数学复算状态：<code>{_e(verification_receipt.get("status", "UNKNOWN"))}</code> · '
            f'真库外部核对：<code>{_e(dba.get("status", "UNKNOWN"))}</code> · '
            f'SPY全天/隔夜误差：<code>{_e(dba.get("spy_ret_max_diff", "N/A"))} / {_e(dba.get("spy_on_max_diff", "N/A"))}</code> · '
            f'QQQ篮与ETF相关性：<code>{_fmt_num(qqq_c, 4)}</code>（预注册门槛 &gt;{pre_th.get("QQQ_vs_QQQ", 0.97)} 通过） · '
            f'SOX无上限市值篮与SOXX单股限权ETF相关性：<code>{_fmt_num(sox_c, 4)}</code>'
            f'（原预注册 &gt;{pre_th.get("SOX_vs_SOXX", 0.97)} 标记 <code>passed_pre_registered={_e(dba.get("passed_pre_registered"))}</code>；'
            f'结构性修正门槛 &gt;{amd_th.get("SOX_vs_SOXX", 0.90)} 标记 <code>passed_amended={_e(dba.get("passed_amended"))}</code>）。</p>'
        )
    else:
        vr_html = (
            '<p class="muted">本报告附带全精度数据指纹与 JSON 镜像，可运行 '
            '<code>scripts/verify_theme_crowding_backtest.py</code> 执行独立数学复算与真库核对。</p>'
        )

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
<title>美股主题拥挤度指标 V2.2 — 大白话实战回测报告</title>
<style>
  :root {{
    color-scheme: light;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px 16px 56px;
    background: #FAF9F6; color: #1C1F24;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    line-height: 1.62; font-size: 14.5px;
  }}
  .container {{ max-width: 1120px; margin: 0 auto; }}
  .header {{
    border-bottom: 2px solid #E3E1DA; padding-bottom: 14px; margin-bottom: 18px;
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 8px;
  }}
  h1 {{ margin: 0; font-size: 25px; font-weight: 800; letter-spacing: -0.2px; color: #111827; }}
  h2 {{ margin: 0 0 10px; font-size: 19px; font-weight: 700; border-left: 4px solid #1D4ED8; padding-left: 10px; color: #111827; }}
  h3 {{ margin: 18px 0 8px; font-size: 15.5px; font-weight: 700; color: #1C1F24; }}
  .muted {{ color: #5F6672; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-variant-numeric: tabular-nums; }}
  .num {{ text-align: right; }}
  .card {{
    background: #FFFFFF; border: 1px solid #E3E1DA; border-radius: 10px;
    padding: 20px 22px; margin-bottom: 18px; box-shadow: 0 1px 2px rgba(0,0,0,0.02);
  }}
  .sec-lead {{
    margin: -2px 0 14px; padding: 9px 13px; background: #F8F7F2; border-left: 3px solid #94A3B8;
    border-radius: 0 6px 6px 0; font-size: 13.5px; color: #374151;
  }}
  .exam-grid {{
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 14px;
  }}
  @media (max-width: 960px) {{ .exam-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
  @media (max-width: 560px) {{ .exam-grid {{ grid-template-columns: 1fr; }} }}
  .exam-item {{
    background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 8px; padding: 11px 13px; font-size: 13px;
  }}
  .exam-item strong {{ display: block; color: #1D4ED8; font-size: 13px; margin-bottom: 4px; }}
  .hero-verdict {{
    background: #EEF4FF; border: 1.5px solid #BFDBFE; border-radius: 8px; padding: 15px 18px; margin-bottom: 14px;
  }}
  .hero-verdict .dc-label {{ font-size: 12.5px; font-weight: 800; color: #1D4ED8; margin-bottom: 5px; letter-spacing: 0.3px; }}
  .hero-verdict .hero-main {{ font-size: 16.5px; font-weight: 700; color: #111827; line-height: 1.65; }}
  .decision-grid {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;
  }}
  @media (max-width: 900px) {{ .decision-grid {{ grid-template-columns: 1fr; }} }}
  .dc-box {{
    background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 8px; padding: 13px 15px; font-size: 13.5px;
  }}
  .dc-label {{ font-size: 13px; font-weight: 700; color: #1D4ED8; margin-bottom: 6px; }}
  .bullet-line {{ padding: 4px 0; border-top: 1px dashed #E5E3DC; }}
  .bullet-line:first-child {{ border-top: none; padding-top: 0; }}
  .prior-row {{ padding: 6px 0; border-top: 1px dashed #E3E1DA; font-size: 13px; }}
  .prior-row:first-child {{ border-top: none; padding-top: 0; }}
  .post-text {{ color: #1C1F24; margin-top: 3px; }}
  .findings-grid {{
    display: grid; grid-template-columns: 1fr; gap: 10px; margin-bottom: 16px;
  }}
  .finding-card {{
    display: flex; gap: 12px; align-items: flex-start;
    background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 8px; padding: 12px 15px;
  }}
  .finding-num {{
    flex: 0 0 28px; height: 28px; border-radius: 50%; background: #1D4ED8; color: #FFFFFF;
    font-weight: 700; font-size: 13.5px; display: flex; align-items: center; justify-content: center; margin-top: 2px;
  }}
  .finding-num.red {{ background: #C81E1E; }}
  .finding-num.teal {{ background: #0F766E; }}
  .finding-body strong.f-title {{ display: block; font-size: 15px; color: #111827; margin-bottom: 3px; }}
  .finding-body p {{ margin: 0; font-size: 13.5px; color: #374151; }}
  .badge {{
    display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 700;
  }}
  .badge-green {{ background: rgba(21,128,61,0.10); color: #15803D; border: 1px solid rgba(21,128,61,0.28); }}
  .badge-amber {{ background: rgba(180,83,9,0.10); color: #B45309; border: 1px solid rgba(180,83,9,0.28); }}
  .badge-red {{ background: rgba(200,30,30,0.10); color: #C81E1E; border: 1px solid rgba(200,30,30,0.28); }}
  .table-wrap {{ overflow-x: auto; margin-top: 8px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid #ECEAE3; padding: 8px 9px; text-align: left; vertical-align: middle; }}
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
    background: #FFFFFF; border: 1px solid #D3D0C5; border-radius: 4px; padding: 5px 8px; font-size: 12.5px; color: #1C1F24;
  }}
  .charts-2col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  @media (max-width: 960px) {{ .charts-2col {{ grid-template-columns: 1fr; }} }}
  details.glossary {{ margin-top: 14px; background: #FAF9F6; border: 1px solid #E3E1DA; border-radius: 6px; padding: 10px 14px; }}
  details.glossary summary {{ cursor: pointer; font-weight: 700; color: #1D4ED8; }}
  .glossary-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 18px; margin-top: 10px; font-size: 12.5px; }}
  @media (max-width: 820px) {{ .glossary-grid {{ grid-template-columns: 1fr; }} }}
  .warn-box {{ background: #FFFBEB; border: 1px solid #FDE68A; border-radius: 8px; padding: 12px 16px; font-size: 13.5px; }}
  code {{ background: #F1EFE9; padding: 1px 5px; border-radius: 3px; font-size: 12px; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div>
      <h1>美股主题拥挤度指标 V2.2 — 大白话实战回测报告</h1>
      <div class="muted">
        正式打分回测期：<strong>2023-11 至 {_e(meta["as_of"])}</strong>（前置 {_e(meta["calendar_start"])} 起攒够 500 天历史预热，全库共 <span class="mono">{meta["n_days"]:,}</span> 个交易日） · 次日开盘真实成交
      </div>
    </div>
    <div class="muted mono" style="font-size:12px;">
      代码版本 {_e(meta["code_version"])} · 数据指纹 {_e(meta["data_sha256"][:12])}
    </div>
  </div>

  <!-- Section 1: 先把前因后果和总结论讲明白 -->
  <section class="card" id="sec-decision-card">
    <h2>1. 先看总结论：这东西到底有没有用、平时该怎么用？</h2>

    <div class="exam-grid">
      <div class="exam-item">
        <strong>① 我们在测哪个指标？</strong>
        刚上线的「主题拥挤度 V2.2」，每天综合涨幅、波动、成交额占比与估值给板块打 <code>0–10</code> 分：破 <code>8.0</code> 亮<b>偏热黄灯</b>、破 <code>9.0</code> 亮<b>拥挤红灯</b>，破 <code>5.0</code> 下进低分区。
      </div>
      <div class="exam-item">
        <strong>② 拿哪几个板块当考卷？</strong>
        主考场是 <b>5 个无历史持仓作弊的核心板块</b>：费半 <code>SOX</code>、纳指 <code>QQQ</code>、存储芯片、半导体设备、云五巨头（软件 <code>IGV</code> 与金融 <code>XLF</code> 单独放旁对照）。
      </div>
      <div class="exam-item">
        <strong>③ 买卖怎么记账才不作弊？</strong>
        绝不用当天收盘价马后炮——今天收盘看到灯亮或灯灭，一律按<b>第二天开盘价</b>成交，每次买卖扣万分之十费用，空仓现金按年化 <code>4.0%</code> 计息。
      </div>
      <div class="exam-item">
        <strong>④ 跟谁比才算真正有用？</strong>
        比两条硬及格线：一是<b>一直拿着不动</b>（看按灯折腾有没有少赚或更抗跌），二是<b>同期标普 500</b>（看亮灯后还能不能跑赢大盘）。
      </div>
    </div>

    <div class="hero-verdict">
      <div class="dc-label">一句话结论（核心拍板）</div>
      <div class="hero-main">{_e(card["one_liner"])}</div>
    </div>

    <div class="decision-grid">
      <div class="dc-box">
        <div class="dc-label">对 Boss 的动作含义（实盘四条规矩）</div>
        {_split_numbered_items(card["action_for_boss"])}
      </div>
      <div class="dc-box">
        <div class="dc-label">置信度与承重依据（这结论有多大把握？）</div>
        {_split_numbered_items(card["confidence_and_evidence"])}
      </div>
      <div class="dc-box">
        <div class="dc-label">研究改变了什么（回测前以为 vs 实测结果）</div>
        {prior_items_html}
      </div>
      <div class="dc-box">
        <div class="dc-label">可观察失效条件（什么情况下要重评？）</div>
        {_split_numbered_items(card["invalidation_conditions"])}
      </div>
    </div>
  </section>

  <!-- Section 2: 五条大白话发现 + 直观条形图 + 四种角色成绩单 -->
  <section class="card" id="sec-role-verdicts">
    <h2>2. 五条核心发现与四种用法成绩单</h2>
    <div class="sec-lead">不用看复杂统计符号，先把这次回测测出来的 5 个大白话事实一次看完：</div>

    <div class="findings-grid">
      <div class="finding-card">
        <div class="finding-num red">1</div>
        <div class="finding-body">
          <strong class="f-title">一见亮灯就清仓跑路，会踏空大半轮牛市（已明确证伪）</strong>
          <p>5 个核心板块平分资金，傻傻一直拿着年化赚 <b>{_fmt_pct(bh_m["cagr"], 2, True)}</b>；一亮黄/红灯就全卖成现金，年化暴跌到 <b>{_fmt_pct(ex_m["cagr"], 2, True)}</b>，而最大回撤（{_fmt_pct(ex_m["max_dd"], 2)} vs {_fmt_pct(bh_m["max_dd"], 2)}）几乎一分没少挨。做月底板块轮动时若故意剔除亮灯板块，年化同样从 <b>{_fmt_pct(xs_pit5["XS_MOM"]["metrics"]["cagr"], 2, True)}</b> 摔到 <b>{_fmt_pct(xs_pit5["XS_MOM_NOLAMP"]["metrics"]["cagr"], 2, True)}</b>。</p>
        </div>
      </div>

      <div class="finding-card">
        <div class="finding-num">2</div>
        <div class="finding-body">
          <strong class="f-title">亮灯不等于马上见顶下跌，但后面 3 个月「深跌超 15%」的概率确实翻倍</strong>
          <p>牛市里亮灯后 1 个月和 3 个月，板块平均还比标普 500 多涨 <b>{_fmt_pct(_c_beta("C1"), 2, True)}</b> 和 <b>{_fmt_pct(_c_beta("C2"), 2, True)}</b>；但中途颠簸明显加剧——之后 3 个月内出现 15% 以上回撤的概率从平时的 <b>{_fmt_pct(lt60["rate_rest"], 1)}</b> 升到 <b>{_fmt_pct(lt60["rate_hot"], 1)}</b>，平均回撤加深 <b>{c4_abs_txt}</b>（5 个板块里 4 个同向）。所以亮灯适合作为<b>「禁加杠杆、禁追高」</b>的提醒，只是近 3 年总次数还不够多，不能当每次必跌的死命令。</p>
        </div>
      </div>

      <div class="finding-card">
        <div class="finding-num teal">3</div>
        <div class="finding-body">
          <strong class="f-title">真想止盈控回撤：「亮灯减半 + 等彻底冷清再接回」远好于「灯一灭立刻追回」</strong>
          <p>如果亮灯砍半仓、刚退回 7.5 分以下灯一灭就买回，年化降到 <b>{_fmt_pct(hf_m["cagr"], 2, True)}</b> 且回撤仍是 <b>{_fmt_pct(hf_m["max_dd"], 2)}</b>；反过来，<b>减半后耐心等板块跌回 5 分以下「缩量冷清」再接回</b>，年化保住 <b>{_fmt_pct(tr_m["cagr"], 2, True)}</b>，最大回撤压到全场最浅的 <b>{_fmt_pct(tr_m["max_dd"], 2)}</b>，每年双边换手仅 <b>{tr_m["annual_turnover"]:.2f} 倍</b>。</p>
        </div>
      </div>

      <div class="finding-card">
        <div class="finding-num">4</div>
        <div class="finding-body">
          <strong class="f-title">牛市里跌到 5 分以下出现「放量急跌」，反而是洗盘黄金坑而非出货雷区</strong>
          <p>原本担心低位放量大跌会继续阴跌，实测这 3 年里低位「放量回调」之后 1 个月和 3 个月反而比「缩量冷清」多涨 <b>{_fmt_pct(_c_beta("C5"), 2, True)}</b> 和 <b>{_fmt_pct(_c_beta("C6"), 2, True)}</b>（所有出现过两态的板块方向全部一致）。但因为还没经历过 2022 年那种真熊市检验，先别写死自动抄底规则。</p>
        </div>
      </div>

      <div class="finding-card">
        <div class="finding-num teal">5</div>
        <div class="finding-body">
          <strong class="f-title">V2.2 升级实打实治好了旧版 V1「已经暴跌 20% 还在狂亮假红灯」的顽疾</strong>
          <p>旧版 V1 在板块已经从高点暴跌超 20% 时，会因为恐慌波动率飙升而误报 <b>{ab_v1["bear_dd_ge20_days_ge8"]} 天高分、触发 {ab_v1["bear_dd_ge20_new_lamps"]} 次假亮灯</b>（无门控版也有 {ab_ng["bear_dd_ge20_days_ge8"]} 天）；V2.2 加上回撤保护门与平滑迟滞后，深跌高分压到仅 <b>{ab_v22["bear_dd_ge20_days_ge8"]} 天（{ab_v22["bear_dd_ge20_new_lamps"]} 次新亮灯）</b>，总亮灯次数从 <b>{ab_v1["n_hyst_entries"]} 次减半到 {ab_v22["n_hyst_entries"]} 次</b>。</p>
        </div>
      </div>
    </div>

    <h3>六种仓位管法一眼对比（5 个核心板块平分资金 · 次日开盘成交 · 扣万十费用）</h3>
    {_render_strategy_bars_svg(comp_primary)}

    <h3>四种预设用法的严格考核成绩单</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>你想拿这个指标干嘛？</th><th>考核结论</th><th>回测前事先定好的过关标准</th><th>实测账本与大白话原因</th></tr></thead>
        <tbody>{role_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 3: 实战策略交互切换台（提前展示，方便直接翻看各板块净值） -->
  <section class="card" id="sec-track2">
    <h2>3. 实战调仓模拟台：自由切换板块、成交时点与手续费</h2>
    <div class="sec-lead">你可以直接在下方下拉框切换单看某个板块（如费半 <code>SOX</code>、存储 <code>MEMORY</code>、纳指 <code>QQQ</code>）或不同手续费，实时对比 6 种做法的净值曲线与水下回撤：</div>
    <div class="controls">
      <label>查看板块/组合 <select id="sel-target">{target_options}</select></label>
      <label>买卖成交时点
        <select id="sel-entry">
          <option value="t1open" selected>次日开盘成交 (T+1开盘·实战主口径)</option>
          <option value="t1close">次日收盘成交 (T+1收盘·慢半拍保守)</option>
          <option value="tclose">当日收盘成交 (T收盘·理想无滑点参照)</option>
        </select>
      </label>
      <label>单边交易费用
        <select id="sel-cost">
          <option value="0">0 bp (免佣理想)</option>
          <option value="5">5 bp (万分之五)</option>
          <option value="10" selected>10 bp (万分之十·主口径)</option>
          <option value="25">25 bp (高冲击)</option>
          <option value="50">50 bp (极端摩擦)</option>
        </select>
      </label>
      <label>空仓现金利息
        <select id="sel-cash">
          <option value="4.0%" selected>年化 4.0% (主口径·买短债吃息)</option>
          <option value="0.0%">年化 0.0% (零息现金趴账)</option>
        </select>
      </label>
    </div>

    <div class="charts-2col">
      <div>
        <h3>1 块钱本金变成多少（累计净值曲线）</h3>
        <svg id="nav-chart-svg" viewBox="0 0 600 260" class="chart-svg"></svg>
      </div>
      <div>
        <h3>中途从高点往下跌了多少（水下回撤曲线）</h3>
        <svg id="dd-chart-svg" viewBox="0 0 600 260" class="chart-svg"></svg>
      </div>
    </div>
    <div class="legend-row" id="strat-legend"></div>

    <h3>六种玩法收益与折腾程度明细（随上方切换实时刷新）</h3>
    <p class="muted" style="margin:0 0 8px;font-size:12.5px;">注：组合口径为每日活跃板块平分资金基准（板块间每日自然漂移再平衡按零摩擦处理，换手率与成本仅统计每个板块内部因信号触发的买卖）。</p>
    <div class="table-wrap">
      <table>
        <thead><tr><th>玩法规则</th><th class="num">累计总赚</th><th class="num">年化收益</th><th class="num">Sharpe</th><th class="num">最大回撤</th><th class="num">Calmar</th><th class="num">平均持仓比例</th><th class="num">每年换手倍数</th><th class="num">累计手续费损耗</th><th class="num">调仓次数</th><th class="num">随机错位检验p / 同步安慰剂p</th></tr></thead>
        <tbody id="strat-tbody"></tbody>
      </table>
    </div>

    <h3>每年分别赚多少 &amp; 最惨的半年比一直拿着少赚多少（5个核心板块 · 次日开盘）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>玩法规则</th>{yr_head}<th>最惨半年相对「一直拿着」跑输幅度</th></tr></thead>
        <tbody>{yr_rows_html}</tbody>
      </table>
    </div>

    <h3>如果拿它做月底板块轮动会怎样？（每 21 个交易日换一次仓）</h3>
    <p class="muted" style="margin:0 0 6px;font-size:12.5px;">看点：每月买近期涨得最猛的前 2 个板块年化高达 <b>{_fmt_pct(xs_pit5["XS_MOM"]["metrics"]["cagr"], 2, True)}</b>，但如果加上「不许买亮灯板块」的紧箍咒，年化直接缩水到 <b>{_fmt_pct(xs_pit5["XS_MOM_NOLAMP"]["metrics"]["cagr"], 2, True)}</b>；专挑冷门低分板块买也只有 <b>{_fmt_pct(xs_pit5["XS_LOWCROWD"]["metrics"]["cagr"], 2, True)}</b>。</p>
    <div class="table-wrap">
      <table>
        <thead><tr><th>板块范围</th><th>每月轮动选法</th><th class="num">年化收益</th><th class="num">Sharpe</th><th class="num">最大回撤</th><th class="num">Calmar</th><th class="num">平均持仓率</th><th class="num">每年换手</th></tr></thead>
        <tbody>{xs_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 4: 历史全景与共振地图 -->
  <section class="card" id="sec-panorama">
    <h2>4. 历史全景：这 7 个板块过去 3 年都在什么时候亮过灯？</h2>
    <div class="sec-lead">红橙色块就是板块发热亮灯的日子，深蓝和紫色是跌回 5 分以下的冷清/回调期；可以看到科技板块经常扎堆在同一段时间一起发热：</div>
    <h3>七大主题板块每日状态色带时间轴</h3>
    {_render_timeline_svg(panorama, basket_names)}
    <div class="hist-row">{hist_cells}</div>

    <h3>为什么要分成四层板块池来核对？（防止拿今天的大赢家去套过去）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>分组名称</th><th>包含哪些板块</th><th>大白话说明（为什么这么分）</th></tr></thead>
        <tbody>
          <tr><td><strong>主考场：5个核心板块</strong></td><td class="mono">SOX, QQQ, MEMORY, SEMI_EQUIP, HYPERSCALERS</td><td>全文结论的唯一判卷池，剔除了早年没有真实历史持仓记录的板块。</td></tr>
          <tr><td><strong>A层：2个官方指数</strong></td><td class="mono">SOX, QQQ</td><td>从 2021 年起就有基金季报真实披露名单，完全不存在“事后挑赢家”的后视镜水分。</td></tr>
          <tr><td><strong>B层：3个细分龙头小篮子</strong></td><td class="mono">MEMORY, SEMI_EQUIP, HYPERSCALERS</td><td>名单是我们今天熟知的行业巨头，难免带一点“已知它们后来长大了”的幸存者光环，所以必须跟 A 层分开对账。</td></tr>
          <tr><td><strong>全池对照：7个板块全上</strong></td><td class="mono">上面 5 个 + IGV(软件) + XLF(金融)</td><td>软件和金融在 2026-07-13 前是用现在的成分股往回套算的，只放在这里看一眼方向有没有跑偏。</td></tr>
        </tbody>
      </table>
    </div>

    <h3>每个板块各自测了多少天、亮过几次灯？</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>板块</th><th>首期披露</th><th>正式打分区间</th><th class="num">打分天数</th><th class="num">亮灯次数</th><th class="num">拥挤红灯</th><th class="num">偏热黄灯</th><th class="num">常态中性</th><th class="num">温和低分</th><th class="num">缩量冷清</th><th class="num">放量回调</th></tr></thead>
        <tbody>{sc_rows_html}</tbody>
      </table>
    </div>

    <h3>板块之间有多容易「同日一起亮灯」？（同日亮灯重合率 / 日涨跌相关性）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>板块</th>{ov_head}</tr></thead>
        <tbody>{ov_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 5: 亮灯之后到底发生了什么 + 25次逐笔台账 -->
  <section class="card" id="sec-track1">
    <h2>5. 亮灯之后发生了什么？各状态后续涨跌与全部 {len(track1["lamp_ledger"])} 次亮灯逐笔复盘</h2>
    <div class="sec-lead">直接看真金白银的后续表现：每次板块处在不同灯号时，往后拿 1 个月（20 交易日）和 3 个月（60 交易日）平均比标普 500 多涨多少、中途最多回撤多少：</div>

    <h3>5 个核心板块处在不同状态时，往后 1 个月和 3 个月的平均表现</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>当天处于什么状态</th><th class="num">1个月样本数</th><th class="num">1个月比大盘多涨</th><th class="num">1个月平均最大回撤</th><th class="num">1个月大跌超15%概率</th><th class="num">3个月样本数</th><th class="num">3个月比大盘多涨</th><th class="num">3个月平均最大回撤</th><th class="num">3个月大跌超15%概率</th></tr></thead>
        <tbody>{state_table_rows}</tbody>
      </table>
    </div>

    <div class="charts-2col" style="margin-top:14px;">
      <div>
        <h3>亮灯后「大跌超 15%」的概率比平时高多少？</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>观察窗口</th><th class="num">亮灯时 vs 平时</th><th class="num">扣除板块底色后抬升</th><th class="num">检验p值</th><th class="num">错位检验p</th></tr></thead>
            <tbody>{lt_rows_html}</tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>不同分组下「亮灯后」表现对比（核对有没有选股光环偏差）</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>板块池</th><th class="num">亮灯天数/总天数</th><th class="num">1个月超额</th><th class="num">1个月回撤</th><th class="num">3个月超额</th><th class="num">3个月回撤</th></tr></thead>
            <tbody>{tier_state_rows}</tbody>
          </table>
        </div>
      </div>
    </div>

    <h3>刚亮灯前 1 个月到亮灯后 3 个月的平均跑赢大盘走势（以切入日 T 收盘为 0% 基准，浅蓝阴影为中间一半样本范围）</h3>
    {_render_event_path_svg(track1["lamp_event_path"])}

    <h3>刚切入各状态的脉冲统计（合并同一波连续亮灯后）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>触发时刻</th><th>往后看多久</th><th class="num">原始次数 → 去重后</th><th class="num">5天内抱团合并成几波</th><th class="num">每波平均跑赢大盘</th><th class="num">超额p值</th><th class="num">每波平均最大回撤 (对比平时)</th><th class="num">回撤差p值</th></tr></thead>
        <tbody>{ep_rows_html}</tbody>
      </table>
    </div>
    <p class="muted" style="margin:6px 0 0;font-size:12.5px;">说明：即便把 5 天内扎堆亮灯的板块合并成一波，相邻两波的 60 天观察期仍可能部分重叠；严谨裁决统一看文末附录的面板回归表。</p>

    <h3>过去 3 年全部 {len(track1["lamp_ledger"])} 次亮灯逐笔明细账（哪天亮的、哪个板块、后来涨跌多少一目了然）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th class="num">#</th><th>亮灯日期</th><th>板块</th><th class="num">当天得分</th><th>刚亮什么灯</th><th>是否同一波重复</th><th class="num">后1个月比大盘多涨</th><th class="num">后1个月最大回撤</th><th class="num">后3个月比大盘多涨</th><th class="num">后3个月最大回撤</th></tr></thead>
        <tbody>{ledger_rows_html}</tbody>
      </table>
    </div>
  </section>

  <!-- Section 6: V2.2 升级体检与分数线稳健性 -->
  <section class="card" id="sec-track3">
    <h2>6. V2.2 升级体检：新加的大跌保护门和平滑迟滞到底好在哪？</h2>
    <div class="sec-lead">把 V2.2 的零件一个个拆掉跟老版 V1 放在同一时间段硬碰硬：重点看「既有回撤期高分日」（板块已经跌了 20% 以上，指标还在报 ≥8 分高分骗人割肉的假警报天数）降了多少：</div>
    <h3>8 个版本拆解对比（{_e(ab_sub)} · 5个核心板块 · 次日开盘成交）</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>版本 / 拆掉哪个零件</th><th class="num">与后1个月涨跌/回撤相关度</th><th class="num">与后3个月涨跌/回撤相关度</th><th class="num">每年过8分次数 / 亮灯总次数(均长)</th><th class="num">既有回撤期高分日 / 新亮灯数 (已跌&gt;5% / 深跌≥20%)</th><th class="num">按它亮灯全卖 (年化/回撤)</th><th class="num">按它亮灯减半 (年化/回撤/Calmar)</th></tr></thead>
        <tbody>{ab_rows_html}</tbody>
      </table>
    </div>

    <div class="charts-2col" style="margin-top:12px;">
      <div>
        <h3>如果把亮灯分数线整体调低或调高 0.5 分，结论会变吗？（只验稳健性，不凑参数）</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>亮灯门槛调整</th><th class="num">1个月回撤差(C3)</th><th class="num">3个月回撤差(C4)</th><th class="num">亮灯全卖 (年化/回撤)</th><th class="num">亮灯减半 (年化/回撤)</th><th>三项结论变没变</th></tr></thead>
            <tbody>{hot_p_rows}</tbody>
          </table>
        </div>
      </div>
      <div>
        <h3>如果把低位「放量 vs 缩量」分界线调动 0.5 分，结论会变吗？</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>低位量能切点调整</th><th class="num">1个月超额差(C5)</th><th class="num">1个月回撤差(C7)</th><th>低位区分结论</th></tr></thead>
            <tbody>{low_p_rows}</tbody>
          </table>
        </div>
      </div>
    </div>
  </section>

  <!-- Section 7: 已知局限 -->
  <section class="card" id="sec-limits">
    <h2>7. 这份回测能信多少？（7 条实话实说的局限）</h2>
    <div class="warn-box">
      <ol style="margin:0;padding-left:20px;">
        <li><strong>近 3 年几乎全是 AI 大牛市</strong>：主考场单板块最长 {pit5_max_valid} 个打分交易日（全库清洗日历 {meta["n_days"]:,} 日含前序预热窗），还没经历过类似 2022 年那种全年单边杀估值的长熊市，熊市里亮灯清仓会不会突然立功需要以后实战检验。</li>
        <li><strong>3 个小篮子带有「事后挑巨头」光环</strong>：<code>MEMORY / SEMI_EQUIP / HYPERSCALERS</code> 是用今天活下来的行业龙头拼出来的，所以我们专门把没有选股水分的 <code>SOX + QQQ</code>（A层）单列出来对过账。</li>
        <li><strong>软件和金融早期持仓是倒推的</strong>：<code>IGV</code> 与 <code>XLF</code> 在 <code>2026-07-13</code> 之前用的是首期名单往回套算，所以已严格踢出主考场，不参与正式判卷。</li>
        <li><strong>早期财报修订记录边界</strong>：数据库里的财报历史版本表从 <code>2026-08-22</code> 开始逐版存档，更早的财报以及某季财报第一次被抓进库之前（如 <code>GOOGL</code> 2026Q3 于 <code>2026-10-29</code> 披露、<code>2026-11-21</code> 首次入库快照）默认按未发生会计重述处理。</li>
        <li><strong>3 个月窗口在开发看板时曾看过一眼</strong>：当初做看板时扫过 60 天统计，因此本次专门加上 20 天（1个月）窗口一起硬核对拍。</li>
        <li><strong>不含现金分红</strong>：股价复权处理了拆股，但没把分红再投资算进净值（科技成长板块分红极低，影响很小）。</li>
        <li><strong>最后几周还没走完观察期的日子已剔除</strong>：临近 <code>{_e(meta["as_of"])}</code> 末尾尚未走满 20 / 60 个交易日的全部有效打分日（20日截断 {fwd20["n_dropped_tail"]} 条〔其中亮灯日 {fwd20.get("n_dropped_tail_hot", 0)} 条〕、60日截断 {fwd60["n_dropped_tail"]} 条〔其中亮灯日 {fwd60.get("n_dropped_tail_hot", 0)} 条〕）已如实剔除，绝不拿半截收益充数。</li>
      </ol>
    </div>
  </section>

  <!-- Section 8: 统计检验原表、术语对照表与独立复核回执（统一放文末备查） -->
  <section class="card" id="sec-hygiene">
    <h2>8. 附录：统计检验细表（C1–C8）、术语大白话对照与数据核对回执</h2>
    <div class="sec-lead">以下是供严谨复核备查的 8 项预注册统计检验原表、专业名词大白话翻译，以及独立校验程序的防篡改回执：</div>

    <h3>附录 A：8 项确认性统计检验森林图与明细表（5个核心板块 · 次日开盘）</h3>
    {_render_forest_svg(track1["confirmatory_tests"])}
    <div class="table-wrap">
      <table>
        <thead><tr><th>编号</th><th>检验问题</th><th class="num">分组均值对比</th><th class="num">面板效应差</th><th class="num">90% 置信区间</th><th class="num">原始p / 多重校正p(BH)</th><th class="num">单篮错位p (次数)</th><th class="num">公共窗差 / 同步安慰剂p</th><th class="num">同向板块数</th><th class="num">最小可测差距MDE / 微小带</th><th>裁决</th></tr></thead>
        <tbody>{c_rows_html}</tbody>
      </table>
    </div>

    <details class="glossary" style="margin-top:12px;">
      <summary>点击展开：如果把「次日开盘成交」换成「当日收盘」或「次日收盘」，C1–C8 数字变不变？</summary>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th class="num">次日开盘 (T+1开盘·主)</th><th class="num">当日收盘 (T收盘)</th><th class="num">次日收盘 (T+1收盘)</th></tr></thead>
          <tbody>{sens_rows_html}</tbody>
        </table>
      </div>
    </details>

    <details class="glossary" open>
      <summary>附录 B：专业术语大白话对照表（点击收起/展开）</summary>
      <div class="glossary-grid">
        <div><strong>PIT（时点无未来函数）</strong>：站在历史上哪一天，就只准用那一天已经公开的成分股和财报，绝不拿后来的名单穿越回去算旧账。</div>
        <div><strong>Driscoll-Kraay（防扎堆重叠误差尺子）</strong>：同时扣掉“几个科技板块同一天齐涨齐跌”和“60天观察期天天重叠导致样本数虚胖”的水分，防止把巧合当真本事。</div>
        <div><strong>BH-FDR（防撞大运多重校正）</strong>：一次连做 8 道题时自动调高及格线，防止“多试几次总有一道题蒙对”。</div>
        <div><strong>安慰剂检验 / 同步循环平移</strong>：把真实的亮灯日期整体往后错位平移几百次变成“假信号”，看真信号能不能明显赢过瞎挪日期的假信号。</div>
        <div><strong>最大回撤（MaxDD）</strong>：买入后从任意阶段最高点跌到后面最低点的最惨跌幅（越接近 0 越抗跌）。</div>
        <div><strong>Sharpe（夏普比率）</strong>：扣掉 4% 现金利息后，每承受 1 份净值颠簸能换回多少超额收益，越高越稳健。</div>
        <div><strong>Calmar（卡玛比率）</strong>：年化收益率除以最大回撤幅度，衡量“每年赚的钱够不够赔一次最惨回撤”。</div>
        <div><strong>最小可测效应（MDE）</strong>：以现在的亮灯次数，至少要拉开多大的真实涨跌差距，统计尺子才有 80% 把握测出来；差值比它小就说明样本还不够多。</div>
      </div>
    </details>

    <h3>附录 C：底层数据清洗账本与异构独立复核回执</h3>
    <ul>
      <li>异常市值毛刺清洗：<span class="mono">{hyg["sanitized_mcap_anomalies"]}</span> 条；存疑未登记拆股屏蔽日：<span class="mono">{hyg["n_suspect_price_dates"]}</span> 个；损坏开盘价（0元）剔除：<span class="mono">{hyg["n_bad_open_rows"]}</span> 条；单成分缺开盘价顺延至收盘日：<span class="mono">{hyg.get("n_partial_open_deferred_days", 0)}</span> 日；单成分停牌缺收盘按前值记账日：<span class="mono">{hyg.get("n_partial_close_carry_days", 0)}</span> 日。</li>
      <li>5 个核心板块有效样本对账（次日开盘）：1个月窗口有效 <span class="mono">{fwd20["n_scored"]}/{fwd20["n_valid_signal"]}</span>（末尾未满窗截断 {fwd20["n_dropped_tail"]}〔亮灯 {fwd20.get("n_dropped_tail_hot", 0)}〕、缺开盘跳过 {fwd20["n_dropped_nan"]}）；3个月窗口有效 <span class="mono">{fwd60["n_scored"]}/{fwd60["n_valid_signal"]}</span>（末尾未满窗截断 {fwd60["n_dropped_tail"]}〔亮灯 {fwd60.get("n_dropped_tail_hot", 0)}〕、缺开盘跳过 {fwd60["n_dropped_nan"]}）。</li>
      <li>策略模拟中遇到开盘缺报价顺延至当天收盘成交次数：<span class="mono">{hyg["n_open_fallback_pit5_t1open"]}</span> 次。</li>
      <li>只读数据库快照指纹：大小 <span class="mono">{_e(db_fp.get("size_bytes", "N/A"))}</span> 字节 · 修改时间纳秒戳 <span class="mono">{_e(db_fp.get("mtime_ns", "N/A"))}</span> · 代码版本：<code class="mono">{_e(meta.get("code_version", "unknown"))}</code> · 导出数据 SHA256：<code class="mono">{_e(meta["data_sha256"])}</code></li>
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
  var RULES = ["BH", "TRIM_WAIT_LOW", "EXIT_RED", "HALF_LAMP", "LADDER", "EXIT_LAMP"];
  var RULE_LABELS = {{
    "BH": "一直拿着不动 (基准)",
    "TRIM_WAIT_LOW": "亮灯减半·等冷清再接回",
    "EXIT_RED": "只有红灯才全卖光",
    "HALF_LAMP": "亮灯减半·灯灭立刻买回",
    "LADDER": "黄灯减半·红灯全卖光",
    "EXIT_LAMP": "一亮灯就全卖光"
  }};
  var RULE_COLORS = {{
    "BH": "#334155",
    "EXIT_LAMP": "#C81E1E",
    "EXIT_RED": "#9333EA",
    "HALF_LAMP": "#1D4ED8",
    "LADDER": "#D97706",
    "TRIM_WAIT_LOW": "#0F766E"
  }};

  var selTarget = document.getElementById("sel-target");
  var selEntry = document.getElementById("sel-entry");
  var selCost = document.getElementById("sel-cost");
  var selCash = document.getElementById("sel-cash");

  function esc(v) {{
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }}

  function fmtPct(v, d, signed) {{
    if (v === null || v === undefined || isNaN(v)) return "—";
    var s = (v * 100).toFixed(d) + "%";
    if (signed && v > 0) s = "+" + s;
    return s;
  }}
  function fmtNum(v, d) {{
    if (v === null || v === undefined || isNaN(v)) return "—";
    return Number(v).toFixed(d);
  }}
  function fmtP(v) {{
    if (v === null || v === undefined || isNaN(v)) return "—";
    return v < 0.001 ? "<0.001" : Number(v).toFixed(3);
  }}

  function drawLines(svgId, dates, seriesByRule, field, isDd) {{
    var svg = document.getElementById(svgId);
    if (!svg) return;
    var W = 600, H = 260, pl = 56, pr = 16, pt = 16, pb = 28;
    var pw = W - pl - pr, ph = H - pt - pb;
    var n = dates.length;
    if (!n) {{ svg.innerHTML = ""; return; }}

    var vmin = isDd ? -0.05 : 0.95;
    var vmax = isDd ? 0.0 : 1.05;
    for (var i = 0; i < RULES.length; i++) {{
      var arr = seriesByRule[RULES[i]][field];
      for (var j = 0; j < arr.length; j++) {{
        var val = arr[j];
        if (val !== null && !isNaN(val)) {{
          if (val < vmin) vmin = val;
          if (val > vmax) vmax = val;
        }}
      }}
    }}
    var span = vmax - vmin;
    if (span < 1e-6) span = 0.1;
    if (!isDd) {{ vmax += 0.05 * span; vmin = Math.max(0, vmin - 0.04 * span); span = vmax - vmin; }}
    else {{ vmin -= 0.06 * span; span = vmax - vmin; }}

    function px(idx) {{ return pl + (idx / Math.max(1, n - 1)) * pw; }}
    function py(val) {{ return pt + (1.0 - (val - vmin) / span) * ph; }}

    var out = ['<rect x="0" y="0" width="' + W + '" height="' + H + '" fill="#FFFFFF"/>'];
    for (var g = 0; g <= 4; g++) {{
      var gv = vmin + (g / 4) * span;
      var gy = py(gv);
      out.push('<line x1="' + pl + '" y1="' + gy.toFixed(1) + '" x2="' + (W - pr) + '" y2="' + gy.toFixed(1) + '" stroke="#ECEAE3"/>');
      var lbl = isDd ? (gv * 100).toFixed(0) + "%" : gv.toFixed(2) + "x";
      out.push('<text x="' + (pl - 6) + '" y="' + (gy + 4).toFixed(1) + '" text-anchor="end" font-size="10.5" fill="#5F6672">' + lbl + '</text>');
    }}

    for (var ri = 0; ri < RULES.length; ri++) {{
      var r = RULES[ri];
      var sArr = seriesByRule[r][field];
      var pts = [];
      for (var k = 0; k < sArr.length; k++) {{
        var v = sArr[k];
        if (v !== null && !isNaN(v)) pts.push(px(k).toFixed(1) + "," + py(v).toFixed(1));
      }}
      var sw = r === "BH" ? "2.0" : (r === "TRIM_WAIT_LOW" || r === "HALF_LAMP" ? "2.5" : "1.8");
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
        pTxt = "Sharpe " + fmtP(pl.p_sharpe_hi) + "(" + fmtP(pl.p_sharpe_hi_sync) + ") / 回撤 " + fmtP(pl.p_mdd_hi) + "(" + fmtP(pl.p_mdd_hi_sync) + ")";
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
