"""Self-contained paper-light interactive HTML renderer for the unified morning report.

Upgraded jointly with Opus 5.5 (OWE-53 Phase 3):
- Zero external CDN dependencies, zero host CSS variables, #FAF9F6 / #FFFFFF editorial theme.
- Module 1: Python pre-computed zero-overlap Bubble Map (desktop 1200w horizontal ellipse +
  mobile 390w, min_gap >= 2px, chord-verified 1/2/3-line labels, <clipPath>, 9-tier WCAG AA
  palette, Equal / DV-Weighted / vs-SPY color toggle, custom hover tooltip) + L1 Matrix view
  + linked Crowding × CoMo_20 Quadrant Chart + Bucket Detail Panel.
- Module 2: L2 theme distribution comparison bar + Side-by-side Prosperity Pool (35) vs
  Momentum2 Board (with cut line) — every stock tagged with its mutually-exclusive L2 bucket
  (no cross-themes) — converging into the bottom Intersection Card (selected + UDV-filtered).
- Module 3: 4-column macro cards with 28px hero prices, 4 signal tiles, 0-100 percentile bars,
  collapsible details, M2/C6/VolEnv progress bars, and D2/D4 options section at the end.
- Module 4: Directional left stripes, L2 capsule tags, sticky code column & headers.
"""

from __future__ import annotations

import html
import json
from typing import Any, Mapping

from terminal.unified_morning.bubble_layout import (
    L1_COLORS,
    RET_COLOR_TIERS,
    color_for_return,
    layout_bubbles,
    layout_quadrant_labels,
    short_label_for,
)


def _esc(val: Any) -> str:
    if val is None:
        return "—"
    return html.escape(str(val), quote=True)


def _safe_json_for_script(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _fmt_pct(val: float | None, *, signed: bool = True, digits: int = 2) -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:.{digits}f}%"


def _fmt_num(val: float | None, *, signed: bool = False, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:.{digits}f}{suffix}"


def _fmt_dv(val: float | None) -> str:
    if val is None or val <= 0:
        return "—"
    if val >= 1e9:
        return f"${val / 1e9:.2f}B"
    if val >= 1e6:
        return f"${val / 1e6:.1f}M"
    return f"${val / 1e3:.0f}K"


def _ret_cls(val: float | None) -> str:
    if val is None:
        return "muted"
    if val > 0:
        return "pos"
    if val < 0:
        return "neg"
    return "muted"


def _ext_badge_cls(code: int | None) -> str:
    return {
        -3: "b-panic",
        -2: "b-deep",
        -1: "b-warn-dn",
        0: "b-neutral",
        1: "b-fake",
        2: "b-slow",
        3: "b-climax",
    }.get(code, "b-neutral")


def _sync_badge_cls(sync_state: str | None) -> str:
    if sync_state == "双多共振":
        return "b-bull"
    if sync_state == "双空共振":
        return "b-bear"
    return "b-neutral"


def _l2_pill(short_name: str | None, l1_color: str | None = None) -> str:
    col = _esc(l1_color or "#64748B")
    return f'<span class="l2-pill" style="border-left-color:{col}">{_esc(short_name or "未归桶")}</span>'


def _pct_bar(pct: float | None, *, label: str = "", value_txt: str = "") -> str:
    if pct is None:
        return f'<div class="pbar-row"><span class="pbar-lbl">{_esc(label)}</span><span class="muted">—</span></div>'
    clamped = max(0.0, min(100.0, float(pct)))
    return (
        f'<div class="pbar-row">'
        f'<div class="pbar-top"><span>{_esc(label)}</span><span class="pbar-val">{_esc(value_txt or f"{clamped:.0f}%")}</span></div>'
        f'<div class="pbar-track"><div class="pbar-fill" style="width:{clamped:.1f}%"></div>'
        f'<div class="pbar-dot" style="left:{clamped:.1f}%"></div></div>'
        f'</div>'
    )


def _render_top_alerts(payload: Mapping[str, Any]) -> str:
    alerts: list[str] = []
    macro = payload.get("module_3_macro") or {}
    for ap in macro.get("active_positions") or []:
        act = ap.get("stop_action") or ""
        is_new = ap.get("stop_is_new_trigger")
        if is_new is None:
            is_new = "双破全清" in act or "清一半" in act
        if is_new:
            note_txt = f" · {_esc(ap.get('stop_note'))}" if ap.get("stop_note") else ""
            alerts.append(
                f"<strong>主动进攻仓止损预警</strong>：{_esc(ap.get('ticker'))} 触发 <strong>{_esc(act)}</strong>"
                f"（收盘 {_esc(ap.get('close'))}，ST {_esc((ap.get('summary') or {}).get('st_dir'))} / "
                f"奶牛 {_esc((ap.get('summary') or {}).get('cow_dir'))}{note_txt}）"
            )
    c6 = macro.get("crypto_breadth") or {}
    if c6.get("available") and c6.get("weak_alert"):
        alerts.append(
            f"<strong>Crypto 极弱宽度警报</strong>：全市场极弱占比 <strong>{_fmt_pct(c6.get('weak_pct'), signed=False)}</strong>"
            f"（≥ 50% 阈值，1年分位 {_fmt_num(c6.get('weak_percentile'), digits=1, suffix='%')}）"
        )
    if not alerts:
        return ""
    items = "".join(f"<li>{a}</li>" for a in alerts)
    return f'<div class="alert-banner"><ul>{items}</ul></div>'


def _render_bubble_svg(layout: Mapping[str, Any], buckets_by_id: Mapping[str, Mapping[str, Any]], svg_id: str, css_cls: str) -> str:
    W = layout["width"]
    H = layout["height"]
    nodes = layout["nodes"]
    defs_parts: list[str] = []
    node_parts: list[str] = []

    for idx, nd in enumerate(nodes):
        bid = str(nd["basket_id"])
        b = buckets_by_id.get(bid, {})
        cx, cy, r = nd["x"], nd["y"], nd["r"]
        clip_id = f"cp-{svg_id}-{idx}"
        defs_parts.append(f'<clipPath id="{clip_id}"><circle cx="{cx}" cy="{cy}" r="{max(1.0, r - 1.5):.2f}"/></clipPath>')

        crowd_covered = bool(b.get("crowd_covered"))
        crowd_state = str(b.get("crowd_state") or "")
        is_amber = crowd_covered and crowd_state in ("CROWDED", "PULLBACK_HIGHVOL")

        ring_svg = ""
        if is_amber:
            ring_svg = f'<circle class="b-ring" cx="{cx}" cy="{cy}" r="{r + 2.6:.2f}" fill="none" stroke="#D97706" stroke-width="2.4"/>'
        elif crowd_covered:
            ring_svg = f'<circle class="b-ring" cx="{cx}" cy="{cy}" r="{r + 2.2:.2f}" fill="none" stroke="#94A3B8" stroke-width="0.9"/>'

        sel_ring = f'<circle class="b-sel-ring" cx="{cx}" cy="{cy}" r="{r + 3.4:.2f}" fill="none" stroke="#0F172A" stroke-width="2.6" opacity="0"/>'

        texts = []
        for ln in nd["lines"]:
            ly = cy + ln["dy_px"]
            texts.append(
                f'<text class="b-txt b-txt-{ln["kind"]}" x="{cx}" y="{ly:.2f}" dy="0.35em" text-anchor="middle" '
                f'fill="{nd["ink"]}" font-size="{ln["fs"]}" font-weight="{ln["weight"]}" opacity="{ln["opacity"]}">'
                f'{_esc(ln["text"])}</text>'
            )

        node_parts.append(
            f'<g class="b-node" data-bid="{_esc(bid)}" tabindex="0" '
            f'onclick="selectBucket(\'{_esc(bid)}\')" '
            f'onmouseenter="showTip(event, \'{_esc(bid)}\')" onmousemove="moveTip(event)" onmouseleave="hideTip()">'
            f'{ring_svg}{sel_ring}'
            f'<circle class="b-fill" cx="{cx}" cy="{cy}" r="{r}" fill="{nd["fill"]}" stroke="#FFFFFF" stroke-width="1.5"/>'
            f'<g clip-path="url(#{clip_id})">{"".join(texts)}</g>'
            f'</g>'
        )

    return (
        f'<svg id="{svg_id}" class="bubble-svg {css_cls}" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet">'
        f'<defs>{"".join(defs_parts)}</defs>{"".join(node_parts)}</svg>'
    )


def _render_quadrant_svg(l2_list: list[dict[str, Any]]) -> str:
    covered = [b for b in l2_list if b.get("crowd_covered") and b.get("crowding") is not None and b.get("s_como") is not None]
    W, H = 560.0, 360.0
    ml, mr, mt, mb = 44.0, 22.0, 28.0, 38.0
    pw, ph = W - ml - mr, H - mt - mb

    def _px(v: float) -> float:
        return ml + (max(0.0, min(10.0, v)) / 10.0) * pw

    def _py(v: float) -> float:
        return mt + (1.0 - max(0.0, min(10.0, v)) / 10.0) * ph

    mid_x, mid_y = _px(5.0), _py(5.0)
    raw_pts = []
    for b in covered:
        bid = str(b["basket_id"])
        sname = b.get("short_zh") or short_label_for(bid, b.get("label_zh", ""))
        raw_pts.append({
            "basket_id": bid,
            "label": sname,
            "x": _px(float(b["crowding"])),
            "y": _py(float(b["s_como"])),
            "ret": b.get("avg_ret_1d_pct"),
        })

    placed = layout_quadrant_labels(
        raw_pts,
        plot_left=ml,
        plot_right=W - mr,
        plot_top=mt,
        plot_bottom=H - mb,
        font_size=10.2,
        dot_radius=6.0,
        pad=2.5,
    )

    leaders = []
    dots = []
    for pt, lb in zip(raw_pts, placed):
        bid = pt["basket_id"]
        fill, _ = color_for_return(pt["ret"])
        if lb["leader"]:
            leaders.append(
                f'<line x1="{lb["dot_x"]}" y1="{lb["dot_y"]}" x2="{lb["lx"]}" y2="{lb["ly"]}" '
                f'stroke="#94A3B8" stroke-width="0.9" stroke-dasharray="2 1.5"/>'
            )
        dots.append(
            f'<g class="q-node" data-bid="{_esc(bid)}" onclick="selectBucket(\'{_esc(bid)}\', \'l2\')" '
            f'onmouseenter="showTip(event, \'{_esc(bid)}\')" onmousemove="moveTip(event)" onmouseleave="hideTip()">'
            f'<circle class="q-sel" cx="{lb["dot_x"]}" cy="{lb["dot_y"]}" r="9.2" fill="none" stroke="#0F172A" stroke-width="2" opacity="0"/>'
            f'<circle class="q-dot" cx="{lb["dot_x"]}" cy="{lb["dot_y"]}" r="5.8" fill="{fill}" stroke="#1C1F24" stroke-width="1"/>'
            f'<text x="{lb["tx"]}" y="{lb["ty"]}" dy="0.35em" text-anchor="{lb["anchor"]}" '
            f'font-size="10.2" fill="#1E293B" font-weight="600">{_esc(lb["label"])}</text>'
            f'</g>'
        )

    grid_lines = []
    for v in (0, 2.5, 5, 7.5, 10):
        gx, gy = _px(v), _py(v)
        grid_lines.append(f'<line x1="{gx:.1f}" y1="{mt}" x2="{gx:.1f}" y2="{H - mb}" stroke="#F1F5F9" stroke-width="1"/>')
        grid_lines.append(f'<line x1="{ml}" y1="{gy:.1f}" x2="{W - mr}" y2="{gy:.1f}" stroke="#F1F5F9" stroke-width="1"/>')
        grid_lines.append(f'<text x="{gx:.1f}" y="{H - mb + 14}" text-anchor="middle" font-size="10" fill="#64748B">{v:g}</text>')
        grid_lines.append(f'<text x="{ml - 8}" y="{gy:.1f}" dy="0.35em" text-anchor="end" font-size="10" fill="#64748B">{v:g}</text>')

    return f"""
<svg id="quad-svg" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet" style="width:100%;height:auto;display:block">
  <rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#FCFCFA" stroke="#E5E7EB" rx="6"/>
  {''.join(grid_lines)}
  <line x1="{mid_x:.1f}" y1="{mt}" x2="{mid_x:.1f}" y2="{H - mb}" stroke="#94A3B8" stroke-dasharray="4 4" stroke-width="1"/>
  <line x1="{ml}" y1="{mid_y:.1f}" x2="{W - mr}" y2="{mid_y:.1f}" stroke="#94A3B8" stroke-dasharray="4 4" stroke-width="1"/>
  <text x="{ml + 4}" y="17" text-anchor="start" font-size="10.5" fill="#64748B" font-weight="600">↖ 低拥挤 · 高抱团</text>
  <text x="{W - mr - 4}" y="17" text-anchor="end" font-size="10.5" fill="#B45309" font-weight="700">高拥挤 · 高抱团 ↗</text>
  <text x="{ml + 6}" y="{H - mb - 7}" text-anchor="start" font-size="10" fill="#94A3B8" font-weight="600">低拥挤 · 分散</text>
  <text x="{W - mr - 6}" y="{H - mb - 7}" text-anchor="end" font-size="10" fill="#94A3B8" font-weight="600">高拥挤 · 分散</text>
  <text x="{ml + pw / 2:.1f}" y="{H - 5}" text-anchor="middle" font-size="11" fill="#475569" font-weight="600">周度拥挤度 (0–10)</text>
  <text x="13" y="{mt + ph / 2:.1f}" text-anchor="middle" font-size="11" fill="#475569" font-weight="600" transform="rotate(-90 13 {mt + ph / 2:.1f})">抱团度 CoMo_20 (0–10)</text>
  {''.join(leaders)}
  {''.join(dots)}
</svg>
"""


def _render_module_1(mod1: Mapping[str, Any], spy_ret_1d: float | None) -> tuple[str, dict[str, Any]]:
    l2 = list(mod1.get("l2") or [])
    cross = list(mod1.get("cross") or [])
    for b in l2 + cross:
        if "short_zh" not in b:
            b["short_zh"] = short_label_for(str(b.get("basket_id", "")), str(b.get("label_zh", "")))
        if "l1_color" not in b:
            b["l1_color"] = L1_COLORS.get(str(b.get("parent_l1_id", "")), "#475569")

    # Pre-compute deterministic zero-overlap layouts (desktop + mobile)
    l2_desk = layout_bubbles(l2, width=1200.0, aspect=2.0, bias=0.20, gamma=0.35, min_gap=2.0)
    l2_mob = layout_bubbles(l2, width=390.0, aspect=0.52, bias=0.15, gamma=0.22, min_gap=2.0, padding=6.0)
    cross_desk = layout_bubbles(cross, width=1200.0, aspect=2.3, bias=0.18, gamma=0.32, min_gap=2.5)
    cross_mob = layout_bubbles(cross, width=390.0, aspect=0.80, bias=0.12, gamma=0.22, min_gap=2.0, padding=6.0)

    l2_map = {str(b["basket_id"]): b for b in l2}
    cross_map = {str(b["basket_id"]): b for b in cross}

    svg_l2_d = _render_bubble_svg(l2_desk, l2_map, "svg-l2-desk", "tier-l2 view-desk")
    svg_l2_m = _render_bubble_svg(l2_mob, l2_map, "svg-l2-mob", "tier-l2 view-mob")
    svg_cr_d = _render_bubble_svg(cross_desk, cross_map, "svg-cross-desk", "tier-cross view-desk hidden")
    svg_cr_m = _render_bubble_svg(cross_mob, cross_map, "svg-cross-mob", "tier-cross view-mob hidden")

    ranked_l2 = [b for b in l2 if b.get("avg_ret_1d_pct") is not None]
    top_up = sorted(ranked_l2, key=lambda x: x["avg_ret_1d_pct"], reverse=True)[:5]
    top_dn = sorted(ranked_l2, key=lambda x: x["avg_ret_1d_pct"])[:5]

    def _chips(rows: list[dict]) -> str:
        return "".join(
            f'<button class="mini-chip {_ret_cls(r.get("avg_ret_1d_pct"))}" '
            f'onclick="selectBucket(\'{_esc(r["basket_id"])}\', \'l2\')">'
            f'{_esc(r["short_zh"])} {_fmt_pct(r.get("avg_ret_1d_pct"))}</button>'
            for r in rows
        ) or '<span class="muted">暂无</span>'

    # L1 grouped matrix view HTML
    l1_groups: dict[str, list[dict]] = {}
    for b in l2:
        l1_groups.setdefault(b.get("parent_l1") or "其他", []).append(b)
    matrix_blocks = []
    for l1_name, items in l1_groups.items():
        items_sorted = sorted(items, key=lambda x: x.get("avg_ret_1d_pct") if x.get("avg_ret_1d_pct") is not None else -999, reverse=True)
        col = items_sorted[0].get("l1_color", "#475569")
        tiles_list = []
        for it in items_sorted:
            bg, fg = color_for_return(it.get("avg_ret_1d_pct"))
            sub_html = ""
            if it.get("crowd_covered") and it.get("crowding") is not None and it.get("s_como") is not None:
                sub_html = f'<span class="mt-sub">拥{it["crowding"]:.1f}·C{it["s_como"]:.1f}</span>'
            tiles_list.append(
                f'<button class="m-tile" data-bid="{_esc(it["basket_id"])}" '
                f'style="background:{bg};color:{fg}" '
                f'onclick="selectBucket(\'{_esc(it["basket_id"])}\', \'l2\')">'
                f'<span class="mt-name">{_esc(it["short_zh"])}</span>'
                f'<span class="mt-pct">{_fmt_pct(it.get("avg_ret_1d_pct"))}</span>'
                f'{sub_html}</button>'
            )
        tiles = "".join(tiles_list)
        matrix_blocks.append(
            f'<div class="m-group"><div class="m-ghead" style="border-left-color:{_esc(col)}">{_esc(l1_name)} <span class="muted">({len(items_sorted)})</span></div>'
            f'<div class="m-grid">{tiles}</div></div>'
        )

    spy_btn_lbl = f"相对 SPY ({_fmt_pct(spy_ret_1d)})" if spy_ret_1d is not None else "相对 SPY"
    quad_svg = _render_quadrant_svg(l2)

    legend_swatches = "".join(
        f'<span class="lg-item"><i class="sw" style="background:{fill}"></i>{lbl}</span>'
        for lbl, fill in [
            ("≤-2.5%", "#B91C1C"), ("-1.5%", "#DC2626"), ("-0.8%", "#F87171"),
            ("0%", "#E5E7EB"), ("+0.8%", "#4ADE80"), ("+1.5%", "#16A34A"), ("≥+2.5%", "#166534"),
        ]
    )

    section_html = f"""
<section id="mod1" class="card">
  <div class="sec-head">
    <div class="sec-title-wrap">
      <span class="sec-num">1</span>
      <div>
        <h2>主题分类桶涨跌 Bubble Map</h2>
        <p class="sub">交易日 {_esc(mod1.get('as_of'))}（对比 {_esc(mod1.get('prev_date'))}） · 左跌右涨 · 面积经成交额压缩（r ∝ dv^0.35，非线性） · 零重叠精确布局（最小间距 {l2_desk['min_gap_actual']}px）</p>
      </div>
    </div>
    <div class="controls">
      <div class="seg" role="group">
        <button id="btn-view-bubble" class="seg-btn active" onclick="setView('bubble')">泡泡图</button>
        <button id="btn-view-matrix" class="seg-btn" onclick="setView('matrix')">L1 板块矩阵</button>
      </div>
      <div class="seg" role="group">
        <button id="btn-l2" class="seg-btn active" onclick="setTier('l2')">62 L2 互斥桶</button>
        <button id="btn-cross" class="seg-btn" onclick="setTier('cross')">12 跨界主题</button>
      </div>
      <div class="seg" role="group">
        <button id="btn-eq" class="seg-btn active" onclick="setColorMode('eq')">等权涨跌</button>
        <button id="btn-dv" class="seg-btn" onclick="setColorMode('dv')">成交额加权</button>
        <button id="btn-spy" class="seg-btn" onclick="setColorMode('spy')">{_esc(spy_btn_lbl)}</button>
      </div>
      <label class="chk-wrap"><input id="chk-crowd" type="checkbox" onchange="applyFilter()"> 仅高光拥挤度</label>
      <input id="search-box" class="search-inp" type="search" placeholder="搜主题或股票代码..." oninput="applyFilter()">
    </div>
  </div>

  <div class="summary-strip">
    <div><span class="strip-lbl">领涨 Top5</span>{_chips(top_up)}</div>
    <div><span class="strip-lbl">领跌 Top5</span>{_chips(top_dn)}</div>
  </div>

  <div id="bubble-wrap" class="bubble-stage">
    {svg_l2_d}{svg_l2_m}{svg_cr_d}{svg_cr_m}
    <div class="legend-bar">
      {legend_swatches}
      <span class="lg-item"><i class="dot ring-gray"></i>有拥挤度(22)</span>
      <span class="lg-item"><i class="dot ring-amber"></i>拥挤红灯/放量回调</span>
      <span class="lg-item muted">悬停看摘要 · 点击任意泡泡或下方象限点查看成分股</span>
    </div>
  </div>

  <div id="matrix-wrap" class="matrix-stage hidden">
    {''.join(matrix_blocks)}
  </div>

  <div class="mod1-bottom">
    <div class="quad-pane">
      <div class="pane-head">
        <h3>拥挤度 × CoMo_20 四象限图（周度 {_esc(mod1.get('crowding_as_of'))}）</h3>
        <span class="muted">22 个核心覆盖桶 · 虚线 5.0 仅作视觉中线 · 点击与泡泡图双向联动</span>
      </div>
      {quad_svg}
    </div>
    <aside id="bucket-detail" class="detail-pane">
      <div class="empty-detail">点击上方任意主题泡泡或左侧四象限圆点，查看该桶<strong>拥挤度 / CoMo_20</strong>及全量成分股涨跌。</div>
    </aside>
  </div>
</section>
"""
    js_payload = {
        "as_of": mod1.get("as_of"),
        "crowding_as_of": mod1.get("crowding_as_of"),
        "spy_ret_1d_pct": spy_ret_1d,
        "l2": l2,
        "cross": cross,
    }
    return section_html, js_payload


def _render_module_2(mod2: Mapping[str, Any]) -> str:
    if not mod2.get("available"):
        return f"""
<section id="mod2" class="card">
  <div class="sec-title-wrap"><span class="sec-num">2</span><h2>景气动量（周度缓存）</h2></div>
  <p class="warn-box">⚠️ 不可用：{_esc(mod2.get('reason'))}</p>
</section>
"""
    pool = mod2.get("pool_members") or []
    mom = mod2.get("momentum_board") or []
    raw_inter = mod2.get("raw_intersection") or []
    picks = mod2.get("selected_picks") or []
    exits = mod2.get("exited_picks") or []
    cut = int(mod2.get("cut") or 11)

    def _dist_pills(counts: list[dict], limit: int = 8) -> str:
        parts = [
            f'<span class="l2-pill" style="border-left-color:{_esc(c.get("l1_color"))}">'
            f'{_esc(c.get("l2_short"))} <strong>{c.get("count")}</strong></span>'
            for c in counts[:limit]
        ]
        if len(counts) > limit:
            parts.append(f'<span class="muted">+{len(counts) - limit} 桶</span>')
        return "".join(parts)

    pool_dist = _dist_pills(mod2.get("pool_l2_summary") or [])
    mom_dist = _dist_pills(mod2.get("momentum_l2_summary") or [])

    # Left column: Prosperity Pool (35 stocks with L2 bucket)
    pool_rows = []
    for idx, m in enumerate(pool):
        extra_cls = " class='pool-extra hidden'" if idx >= 15 else ""
        hit_badge = ' <span class="badge b-bull">交集</span>' if m.get("in_intersection") else ""
        ema = "✅" if m.get("above_ema30") is True else ("⚠️" if m.get("above_ema30") is False else "—")
        pool_rows.append(
            f"<tr{extra_cls}>"
            f"<td class='num muted'>#{_esc(m.get('pool_rank'))}</td>"
            f"<td><strong>{_esc(m.get('symbol'))}</strong>{hit_badge}</td>"
            f"<td>{_l2_pill(m.get('l2_short'), m.get('l1_color'))}</td>"
            f"<td class='num'>{_fmt_num(m.get('score'), digits=1)}</td>"
            f"<td class='num {_ret_cls(m.get('ret_1d_pct'))}'>{_fmt_pct(m.get('ret_1d_pct'))}</td>"
            f"<td class='num'>{ema}</td>"
            f"</tr>"
        )
    toggle_pool_btn = (
        f'<button id="btn-pool-more" class="link-btn" onclick="togglePoolRows()">展开全部 {len(pool)} 只 ▾</button>'
        if len(pool) > 15
        else ""
    )

    # Right column: Momentum2 Board (with cut=11 divider & L2 bucket)
    mom_rows = []
    cut_inserted = False
    for r in mom:
        if not cut_inserted and not r.get("within_cut"):
            cut_inserted = True
            mom_rows.append(
                f"<tr class='cut-row'><td colspan='6'>─── 动量2号截断线（cut = {cut}，以下仅供观察）───</td></tr>"
            )
        row_cls = " class='row-dim'" if not r.get("within_cut") else ""
        pool_tag = ' <span class="badge b-pool">◆景气池</span>' if r.get("in_pool") else ""
        udv_val = r.get("udv")
        udv_cls = "neg" if (udv_val is not None and udv_val < 1.0) else "muted"
        mom_rows.append(
            f"<tr{row_cls}>"
            f"<td class='num muted'>#{_esc(r.get('mom_rank'))}</td>"
            f"<td><strong>{_esc(r.get('symbol'))}</strong>{pool_tag}</td>"
            f"<td>{_l2_pill(r.get('l2_short'), r.get('l1_color'))}</td>"
            f"<td class='num'>{_fmt_num(r.get('score'), digits=1)}</td>"
            f"<td class='num {_ret_cls(r.get('return_14w_pct'))}'>{_fmt_pct(r.get('return_14w_pct'), digits=1)}</td>"
            f"<td class='num {udv_cls}'>{_fmt_num(udv_val, digits=2)}</td>"
            f"</tr>"
        )

    # Bottom unified Intersection Card (Raw intersection: Selected + Filtered-out with explicit reason)
    inter_rows = []
    for it in raw_inter:
        is_sel = bool(it.get("selected"))
        row_cls = " class='row-selected'" if is_sel else " class='row-filtered'"
        if is_sel:
            st_lbl = "新进" if it.get("status") == "new" else ("锁仓" if it.get("status") == "locked" else _esc(it.get("status")))
            verdict = f'<span class="badge b-bull">✅ 入选 · {st_lbl}（{it.get("streak_weeks", 1)}周）</span>'
        else:
            verdict = f'<span class="badge b-neutral">⛔ 未入选 · {_esc(it.get("reject_reason"))}</span>'
        ema = "✅ 站上" if it.get("above_ema30") is True else ("⚠️ 跌破" if it.get("above_ema30") is False else "—")
        inter_rows.append(
            f"<tr{row_cls}>"
            f"<td><strong>{_esc(it.get('symbol'))}</strong></td>"
            f"<td>{_l2_pill(it.get('l2_short'), it.get('l1_color'))}</td>"
            f"<td class='num'>景气 #{_esc(it.get('pool_rank'))} · 动量 #{_esc(it.get('rank'))}</td>"
            f"<td class='num {_ret_cls(it.get('return_14w_pct'))}'>{_fmt_pct(it.get('return_14w_pct'), digits=1)}</td>"
            f"<td class='num'>{_fmt_num(it.get('udv'), digits=2)}</td>"
            f"<td class='num {_ret_cls(it.get('ret_1d_pct'))}'>{_fmt_pct(it.get('ret_1d_pct'))}</td>"
            f"<td>{ema}</td>"
            f"<td>{verdict}</td>"
            f"</tr>"
        )
    if not inter_rows:
        inter_rows.append("<tr><td colspan='8' class='muted'>本周景气精选池与动量2号前切点无交集标的</td></tr>")

    added = mod2.get("added_to_pool") or []
    removed = mod2.get("removed_from_pool") or []
    diff_str = f"本周景气池变动：+{', '.join(added) if added else '无'} / -{', '.join(removed) if removed else '无'}"
    exit_html = ""
    if exits:
        exit_items = "、".join(
            f"<strong>{_esc(e.get('symbol'))}</strong>({_esc(e.get('l2_short'))} · {_esc(e.get('reason') or '退出')})"
            for e in exits
        )
        exit_html = f"<div class='note-line'><strong>本周退出组合：</strong>{exit_items}</div>"

    return f"""
<section id="mod2" class="card">
  <div class="sec-head">
    <div class="sec-title-wrap">
      <span class="sec-num">2</span>
      <div>
        <h2>景气动量（周度缓存 · 景气 / 动量 / 交集）</h2>
        <p class="sub">周度基线 {_esc(mod2.get('weekly_as_of'))} · F2 × {_esc(mod2.get('scoring'))}（不每日重算） · {_esc(diff_str)} · 仅标 L2 互斥主题桶（不含跨界）</p>
      </div>
    </div>
    <div class="kpi-pills">
      <span class="kpi-pill">景气池 <strong>{len(pool)}</strong></span>
      <span class="kpi-pill">动量前切 <strong>{mod2.get('momentum_cut_count', cut)}</strong></span>
      <span class="kpi-pill">原始交集 <strong>{len(raw_inter)}</strong></span>
      <span class="kpi-pill">最终入选 <strong>{len(picks)}</strong></span>
    </div>
  </div>

  <div class="dist-box">
    <div class="dist-row"><span class="dist-lbl">景气池主题分布 ({len(pool)})</span><div class="dist-pills">{pool_dist}</div></div>
    <div class="dist-row"><span class="dist-lbl">动量榜主题分布 (前{cut})</span><div class="dist-pills">{mom_dist}</div></div>
  </div>

  <div class="mod2-cols">
    <div class="col-box">
      <div class="pane-head">
        <h3>2a. 最新景气精选池（{len(pool)} 只 · 按景气排名）</h3>
        {toggle_pool_btn}
      </div>
      <div class="tbl-wrap tbl-scroll">
        <table>
          <thead><tr><th class="num">#</th><th>标的</th><th>L2 互斥桶</th><th class="num">景气分</th><th class="num">日涨跌</th><th class="num">EMA30</th></tr></thead>
          <tbody>{''.join(pool_rows)}</tbody>
        </table>
      </div>
    </div>

    <div class="col-box">
      <div class="pane-head">
        <h3>2b. 最新动量2号 14周榜（Top {len(mom)} · cut {cut}）</h3>
        <span class="muted">UDV ≥ 1.0 为放量门槛</span>
      </div>
      <div class="tbl-wrap tbl-scroll">
        <table>
          <thead><tr><th class="num">#</th><th>标的</th><th>L2 互斥桶</th><th class="num">动量分</th><th class="num">14周涨幅</th><th class="num">UDV</th></tr></thead>
          <tbody>{''.join(mom_rows)}</tbody>
        </table>
      </div>
    </div>
  </div>

  <div class="inter-box">
    <div class="pane-head">
      <h3>2c. 最终交集：景气精选池 ∩ 动量2号（原始交集 {len(raw_inter)} 只 → 入选 {len(picks)} 只）</h3>
      <span class="muted">站上 EMA30：{mod2.get('above_ema30_count', 0)}/{len(picks)}</span>
    </div>
    <div class="tbl-wrap">
      <table>
        <thead><tr><th>标的</th><th>L2 互斥桶</th><th class="num">双榜位次</th><th class="num">14周涨幅</th><th class="num">UDV</th><th class="num">日涨跌</th><th>EMA30</th><th>准入裁决</th></tr></thead>
        <tbody>{''.join(inter_rows)}</tbody>
      </table>
    </div>
    {exit_html}
  </div>
</section>
"""


def _render_macro_card(item: Mapping[str, Any]) -> str:
    sym = _esc(item.get("symbol"))
    if item.get("status") != "ok":
        return f"""
<div class="macro-card degraded">
  <div class="mc-top"><strong class="mc-sym">{sym}</strong><span class="badge b-warn-dn">{_esc(item.get('status'))}</span></div>
  <p class="muted" style="margin-top:8px">⚠️ {_esc(item.get('reason'))}</p>
</div>
"""
    s = item.get("summary") or {}
    rd = item.get("red_diamond") or {}
    st_bull = s.get("st_dir") == "做多"
    cow_bull = s.get("cow_dir") == "做多"
    ext_code = s.get("ext_state_code")
    vol_sp = s.get("vol_is_spike")

    st_cls = "sig-bull" if st_bull else "sig-bear"
    cow_cls = "sig-bull" if cow_bull else ("sig-bear" if s.get("cow_dir") == "做空" else "sig-neutral")
    ext_cls = _ext_badge_cls(ext_code)
    vol_cls = "sig-hot" if vol_sp else "sig-neutral"

    rd_map = {
        "none": "近30日无红菱形",
        "first_today": "🚨 本波首颗红菱形",
        "subsequent": f"非首枪（首颗 {_esc(rd.get('first_date'))}）",
        "unconfirmed_first": f"首次未确认（最早 {_esc(rd.get('first_date'))}）",
    }
    rd_txt = rd_map.get(rd.get("status", "none"), "—")

    events = s.get("trend_events") or []
    ev_html = "".join(f"<span class='badge b-climax'>🚨 {_esc(e)}</span>" for e in events)
    if s.get("ext_new_panic"):
        ev_html += "<span class='badge b-panic'>🚨 当根新进恐慌急杀</span>"
    if s.get("exit_dn_ext"):
        ev_html += "<span class='badge b-deep'>止跌</span>"
    if s.get("exit_up_ext"):
        ev_html += "<span class='badge b-climax'>退潮</span>"

    return f"""
<div class="macro-card">
  <div class="mc-top">
    <strong class="mc-sym">{sym}</strong>
    <span class="badge {_sync_badge_cls(s.get('sync_state'))}">{_esc(s.get('sync_state') or '历史不足')}</span>
  </div>
  <div class="mc-hero">
    <span class="mc-price">{_fmt_num(item.get('close'))}</span>
    <span class="ret-pill {_ret_cls(item.get('ret_1d_pct'))}">{_fmt_pct(item.get('ret_1d_pct'))}</span>
  </div>
  {f'<div class="mc-events">{ev_html}</div>' if ev_html else ''}
  <div class="sig-row">
    <div class="sig-tile {st_cls}"><small>ST</small><strong>{'▲ 多' if st_bull else '▼ 空'}</strong></div>
    <div class="sig-tile {cow_cls}"><small>奶牛</small><strong>{'▲ 多' if cow_bull else ('▼ 空' if s.get('cow_dir') == '做空' else '—')}</strong></div>
    <div class="sig-tile {ext_cls}"><small>极端</small><strong>{ext_code if ext_code is not None else '—'}</strong></div>
    <div class="sig-tile {vol_cls}"><small>RVOL</small><strong>{_fmt_num(s.get('vol_rvol'), digits=1, suffix='x')}</strong></div>
  </div>
  <div class="pbar-group">
    {_pct_bar(s.get('d_pct'), label='原版偏离 D (2Y分位)', value_txt=f"{_fmt_num(s.get('d_val'), signed=True)} · {_fmt_num(s.get('d_pct'), digits=0, suffix='%')}")}
    {_pct_bar(s.get('z_rank'), label='Extremity Z (2Y分位)', value_txt=f"{_fmt_num(s.get('z_sigma_signed'), signed=True, suffix='σ')} · {_fmt_num(s.get('z_rank'), digits=0, suffix='%')}")}
  </div>
  <details class="mc-fold">
    <summary>展开 7 项精确点位（{_esc(s.get('bar_date'))}）</summary>
    <dl class="kv-grid">
      <dt>ST 逆转价</dt><dd>{_fmt_num(s.get('st_val'))}（下/上 {_fmt_num(s.get('st_lower'))} / {_fmt_num(s.get('st_upper'))}）</dd>
      <dt>奶牛通道</dt><dd>上/下沿 {_fmt_num(s.get('cow_upper'))} / {_fmt_num(s.get('cow_lower'))}</dd>
      <dt>盘面定性</dt><dd>{_esc(s.get('ext_state_label'))}</dd>
      <dt>5日速度 S</dt><dd>{_fmt_num(s.get('s_ext_pct'), signed=True, digits=0, suffix='%极值')}（分位 {_fmt_num(s.get('s_rank'), digits=1, suffix='%')}）</dd>
      <dt>30日红菱形</dt><dd>{rd_txt}</dd>
      <dt>放量 Z-Score</dt><dd>{_fmt_num(s.get('vol_z_score'), signed=True, digits=2, suffix='σ')}</dd>
      <dt>数据源</dt><dd>{_esc(item.get('source'))}</dd>
    </dl>
  </details>
</div>
"""


def _render_module_3(mod3: Mapping[str, Any], ai_overlay: Mapping[str, Any] | None) -> str:
    aps = mod3.get("active_positions") or []
    ah_meta = ((mod3.get("vol_env") or {}).get("active_holdings_meta")) or {}
    if aps:
        ap_rows = ""
        state_cls_map = {
            "exit_all_new": "b-panic",
            "cut_half_new": "b-bear",
            "exit_all_stale": "b-climax",
            "hold_50_stale": "b-fake",
            "unready": "b-fake",
            "hold_100": "b-bull",
        }
        for ap in aps:
            s = ap.get("summary") or {}
            is_unavail = ap.get("status") not in (None, "ok") and not ap.get("stop_action")
            act = "数据不可用" if is_unavail else (ap.get("stop_action") or "—")
            state = ap.get("stop_state") or ""
            if is_unavail:
                act_cls = "b-neutral"
            else:
                act_cls = state_cls_map.get(
                    state,
                    "b-panic" if "双破" in act else ("b-climax" if "清一半" in act else "b-bull"),
                )
            note_text = ap.get("stop_note") or (ap.get("reason") if is_unavail else "")
            note_html = (
                f"<div class='muted' style='font-size:11px;margin-top:2px'>{_esc(note_text)}</div>"
                if note_text
                else ""
            )
            ap_rows += (
                f"<tr>"
                f"<td><strong>{_esc(ap.get('ticker'))}</strong> <span class='muted'>{_esc(ap.get('market'))}</span></td>"
                f"<td>{_esc(ap.get('category'))}</td>"
                f"<td><span class='badge {act_cls}'>{_esc(act)}</span>{note_html}</td>"
                f"<td class='num'>{_fmt_num(ap.get('close'))}</td>"
                f"<td class='num {_ret_cls(ap.get('ret_1d_pct'))}'>{_fmt_pct(ap.get('ret_1d_pct'))}</td>"
                f"<td>{_esc(s.get('st_dir'))} ({_fmt_num(s.get('st_val'))})</td>"
                f"<td>{_esc(s.get('cow_dir'))} ({_fmt_num(s.get('cow_lower'))})</td>"
                f"<td>{_esc(s.get('bar_date'))} {_esc(ap.get('bar_note'))}</td>"
                f"</tr>"
            )
        active_html = f"""
<div class="sub-block">
  <h3>3a. 30% 主动进攻仓双轨移动止损台账</h3>
  <div class="tbl-wrap"><table>
    <thead><tr><th>标的</th><th>类别</th><th>执行状态</th><th class="num">收盘</th><th class="num">日涨跌</th><th>Supertrend 止损</th><th>奶牛通道下沿</th><th>K线口径</th></tr></thead>
    <tbody>{ap_rows}</tbody>
  </table></div>
</div>
"""
    else:
        ah_status = ah_meta.get("status", "unavailable")
        ah_items = ah_meta.get("items") or []
        if ah_status == "empty":
            msg = "当前无 30% 主动进攻仓持仓（empty）。"
        elif ah_items:
            names = "、".join(_esc(x.get("ticker")) for x in ah_items)
            msg = f"已识别主动仓候选（{names}），正式 AGY 运行时经 TradingView 拉取已复权 K 线生成双轨止损读数。"
        else:
            msg = f"主动仓台账未加载（status={_esc(ah_status)}）。"
        active_html = f'<div class="sub-block"><h3>3a. 30% 主动进攻仓双轨移动止损台账</h3><p class="muted">{msg}</p></div>'

    benchmarks = mod3.get("benchmarks") or []
    sync_counts: dict[str, list[str]] = {}
    for b in benchmarks:
        if b.get("status") == "ok":
            st = (b.get("summary") or {}).get("sync_state") or "未知"
            sync_counts.setdefault(st, []).append(str(b.get("symbol")))
    summary_bits = [f"{len(v)} {k}（{'/'.join(v)}）" for k, v in sync_counts.items()]
    bench_summary = " · ".join(summary_bits) if summary_bits else "暂无可用大盘读数"
    bench_cards = "".join(_render_macro_card(b) for b in benchmarks)

    # 3c. Market temperature cards with 0-100 progress bars
    m2 = mod3.get("volume_concentration") or {}
    if m2.get("available"):
        m2_status = str(m2.get("status") or "已计算")
        m2_cls = "b-panic" if ("恐慌" in m2_status or "下行" in m2_status) else "b-neutral"
        m2_bars = "".join(
            _pct_bar(
                float(r["pctile"]) if r.get("pctile") is not None else None,
                label=str(r.get("label") or ""),
                value_txt=f"{r.get('value')} · 分位 {r.get('pctile')}%",
            )
            for r in (m2.get("rows") or [])
        )
        m2_html = (
            f"<div class='temp-card'><div class='tc-head'><h4>M2 · 美股成交集中度</h4><span class='badge {m2_cls}'>{_esc(m2_status)}</span></div>"
            f"<div class='pbar-group'>{m2_bars}</div><div class='sub'>截至 {_esc(m2.get('as_of'))}</div></div>"
        )
    else:
        m2_html = f"<div class='temp-card'><h4>M2 · 美股成交集中度</h4><p class='muted'>⚠️ {_esc(m2.get('reason'))}</p></div>"

    c6 = mod3.get("crypto_breadth") or {}
    if c6.get("available"):
        c6_badge = "<span class='badge b-panic'>🚨 极弱 ≥ 50%</span>" if c6.get("weak_alert") else "<span class='badge b-neutral'>常态</span>"
        c6_html = f"""
<div class="temp-card">
  <div class="tc-head"><h4>C6 · Crypto 日线 PMARP 宽度</h4>{c6_badge}</div>
  <div class="pbar-group">
    {_pct_bar(c6.get('weak_percentile'), label='极弱占比（1年分位）', value_txt=f"{_fmt_pct(c6.get('weak_pct'), signed=False)} ({c6.get('weak_count')}只) · {c6.get('weak_percentile')}%")}
    {_pct_bar(c6.get('strong_percentile'), label='极强占比（1年分位）', value_txt=f"{_fmt_pct(c6.get('strong_pct'), signed=False)} ({c6.get('strong_count')}只) · {c6.get('strong_percentile')}%")}
  </div>
  <div class="sub">{_esc(c6.get('as_of'))} UTC · 有效合约 {_esc(c6.get('valid_count'))}/{_esc(c6.get('eligible_count'))}</div>
</div>
"""
    else:
        c6_html = f"<div class='temp-card'><h4>C6 · Crypto 日线 PMARP 宽度</h4><p class='muted'>⚠️ {_esc(c6.get('reason'))}</p></div>"

    ve = mod3.get("vol_env") or {}
    if ve.get("available"):
        vix = ((ve.get("us_equity_vol") or {}).get("vix")) or {}
        fg = ve.get("us_fear_greed") or {}
        btc_v = ve.get("btc_vol") or {}
        soxx_v = ve.get("semi_vol") or {}
        ve_html = f"""
<div class="temp-card">
  <div class="tc-head"><h4>跨市场波动率与恐慌（2Y分位）</h4><span class="badge b-warn-dn">{_esc(fg.get('rating_cn') or '已同步')}</span></div>
  <div class="pbar-group">
    {_pct_bar(vix.get('pct_2y'), label='VIX 恐慌指数', value_txt=f"{_fmt_num(vix.get('value'))} ({_fmt_num(vix.get('chg_1d'), signed=True)}) · {_fmt_num(vix.get('pct_2y'), digits=0, suffix='%')}")}
    {_pct_bar(fg.get('pct_2y'), label='CNN 恐慌贪婪', value_txt=f"{_fmt_num(fg.get('score'), digits=1)} · {_fmt_num(fg.get('pct_2y'), digits=0, suffix='%')}")}
    {_pct_bar(btc_v.get('dvol_2y_pct'), label='BTC DVOL', value_txt=f"{_fmt_num(btc_v.get('dvol'))} ({_fmt_num(btc_v.get('dvol_1d_chg'), signed=True)}) · {_fmt_num(btc_v.get('dvol_2y_pct'), digits=0, suffix='%')}")}
  </div>
  <div class="sub">SOXX HV20 {_fmt_num(soxx_v.get('hv20'), digits=1, suffix='%')}（{_esc(soxx_v.get('as_of_date'))}）</div>
</div>
"""
    else:
        ve_html = f"<div class='temp-card'><h4>跨市场波动率与恐慌</h4><p class='muted'>⚠️ {_esc(ve.get('reason'))}</p></div>"

    # 3d. Strategy Decision (D2) + Semiconductor Options (D4) at the END of Module 3
    semi = mod3.get("semi_vol") or {}
    if semi.get("available"):
        s_rows = ""
        for r in semi.get("rows") or []:
            iv_flag = " ⚠️STALE" if r.get("iv_status") and r.get("iv_status") != "FRESH" else ""
            s_rows += (
                f"<tr>"
                f"<td class='sticky-col'><strong>{_esc(r.get('symbol'))}</strong></td>"
                f"<td class='num col-opt'>{_fmt_num(r.get('close'))}</td>"
                f"<td class='num {_ret_cls(r.get('ret_5d_pct'))}'>{_fmt_pct(r.get('ret_5d_pct'), digits=1)}</td>"
                f"<td class='num {_ret_cls(r.get('ret_20d_pct'))}'>{_fmt_pct(r.get('ret_20d_pct'), digits=1)}</td>"
                f"<td class='num'>{_fmt_num(r.get('iv_30d_pct'), digits=1, suffix='%')}{iv_flag}</td>"
                f"<td class='num'>{_fmt_num(r.get('hv_20d_pct'), digits=1, suffix='%')}</td>"
                f"<td class='num {_ret_cls(r.get('iv_minus_hv_pp'))}'>{_fmt_num(r.get('iv_minus_hv_pp'), signed=True, digits=1, suffix='pp')}</td>"
                f"<td class='num'>{_fmt_num(r.get('iv_rank'), digits=0, suffix='%')} / {_fmt_num(r.get('iv_percentile'), digits=0, suffix='%')}</td>"
                f"<td>{_esc(r.get('earnings_zone') or '—')}</td>"
                f"</tr>"
            )
        semi_tbl = f"""
<div class="tbl-wrap"><table>
  <thead><tr><th class="sticky-col">标的</th><th class="num col-opt">收盘</th><th class="num">5D</th><th class="num">20D</th><th class="num">IV30</th><th class="num">HV20</th><th class="num">IV-HV</th><th class="num">IVR / IVP</th><th>财报窗</th></tr></thead>
  <tbody>{s_rows}</tbody>
</table></div>
"""
    else:
        semi_tbl = f"<p class='muted'>⚠️ 半导体波动率数据未加载：{_esc(semi.get('reason'))}</p>"

    ai = ai_overlay or {}
    d2_ai = ai.get("d2_commentary") or {}
    d4_ai = ai.get("d4_options") or {}

    if d2_ai:
        d2_block = f"""
<div class="ai-box">
  <div class="ai-head"><strong>D2 · IQ150 × 4-3-3 耦合拍板 & 奶牛 / 余人读数</strong><span class="badge b-neutral">AGY 推理</span></div>
  <p><strong>今日定调：</strong>{_esc(d2_ai.get('verdict'))}</p>
  <p><strong>奶牛 / 余人仪表：</strong>{_esc(d2_ai.get('trader_readings'))}</p>
  {f"<p class='muted'>{_esc(d2_ai.get('risk_note'))}</p>" if d2_ai.get('risk_note') else ""}
</div>
"""
    else:
        d2_block = (
            "<div class='ai-box placeholder'><strong>D2 · IQ150 × 4-3-3 耦合拍板 & 奶牛 / 余人读数</strong>"
            "<p class='muted'>正式 AGY 自动化运行时，由大模型读取上方确定性读数与 Playbook 生成当日定调。</p></div>"
        )

    if d4_ai:
        ideas_html = "".join(
            f"<li><strong>{_esc(it.get('title'))}</strong>：{_esc(it.get('thesis'))} — {_esc(it.get('structure'))}</li>"
            for it in (d4_ai.get("ideas") or [])
        )
        d4_block = f"""
<div class="ai-box">
  <div class="ai-head"><strong>D4 · 半导体期权组合思路</strong><span class="badge b-bull">{_esc(d4_ai.get('stance') or '已评估')}</span></div>
  <p>{_esc(d4_ai.get('summary'))}</p>
  <ul class="compact-list">{ideas_html}</ul>
  {f"<p class='muted'><strong>今日明确不做：</strong>{_esc(d4_ai.get('avoid'))}</p>" if d4_ai.get('avoid') else ""}
</div>
"""
    else:
        d4_block = (
            "<div class='ai-box placeholder'><strong>D4 · 半导体期权组合思路</strong>"
            "<p class='muted'>正式 AGY 自动化运行时，结合上方半导体波动率表与 /options 框架生成 🟢/🟡/🔴 结论与 2–4 个组合思路。</p></div>"
        )

    return f"""
<section id="mod3" class="card">
  <div class="sec-head">
    <div class="sec-title-wrap">
      <span class="sec-num">3</span>
      <div>
        <h2>大盘交易指标（D2 + M1 融合 · 含 M2 / C6 / D4 期权）</h2>
        <p class="sub">TradingView 锁定三指标口径 · 期权与策略拍板置于本板块末尾</p>
      </div>
    </div>
  </div>
  {active_html}
  <div class="sub-block">
    <div class="pane-head">
      <h3>3b. 核心大盘标的四维面板（BTC / QQQ / SOXX / SPY）</h3>
      <span class="summary-chip">{_esc(bench_summary)}</span>
    </div>
    <div class="macro-grid">{bench_cards}</div>
  </div>
  <div class="sub-block">
    <h3>3c. 市场温度与集中度（M2 · C6 · 跨市场波动率）</h3>
    <div class="temp-grid">{m2_html}{c6_html}{ve_html}</div>
  </div>
  <div class="sub-block">
    <h3>3d. 策略拍板与半导体期权区（D2 决策 + D4 半导体波动率与期权）</h3>
    {semi_tbl}
    <div class="ai-grid">{d2_block}{d4_block}</div>
  </div>
</section>
"""


def _render_module_4(mod4: Mapping[str, Any]) -> str:
    trends = list(mod4.get("trend_triggered") or [])
    exts = list(mod4.get("extremity_active") or [])
    splits = mod4.get("split_flagged") or []
    shorts = mod4.get("unready_short") or []

    # Sort trend triggers by event type (dual resonance first, then flip), then dv_rank
    def _tr_sort_key(r: dict) -> tuple:
        evs = r.get("trend_events") or []
        prio = 0 if any("双多" in e for e in evs) else (1 if any("双空" in e for e in evs) else (2 if any("多" in e for e in evs) else 3))
        return (prio, r.get("dv_rank", 999))

    trends.sort(key=_tr_sort_key)

    tr_rows = ""
    for r in trends:
        evs = r.get("trend_events") or []
        is_bull_ev = any("多" in e for e in evs)
        stripe = "stripe-bull" if is_bull_ev else "stripe-bear"
        ev_badges = " ".join(
            f"<span class='badge {'b-bull' if '多' in e else 'b-bear'}'>{_esc(e)}</span>" for e in evs
        )
        vol_tag = (
            f"🚨 {_esc(r.get('vol_spike_dir'))} ({_fmt_num(r.get('vol_z_score'), signed=True, digits=1, suffix='σ')})"
            if r.get("vol_is_spike")
            else (f"{_fmt_num(r.get('vol_rvol'))}x" if r.get("vol_rvol") is not None else "—")
        )
        tr_rows += (
            f"<tr class='{stripe}'>"
            f"<td class='sticky-col'><strong>{_esc(r.get('symbol'))}</strong> <span class='muted'>#{_esc(r.get('dv_rank'))}</span></td>"
            f"<td>{_l2_pill(r.get('l2_short') or r.get('l2_label'), r.get('l1_color'))}</td>"
            f"<td>{ev_badges}</td>"
            f"<td><span class='badge {_sync_badge_cls(r.get('sync_state'))}'>{_esc(r.get('sync_state') or '—')}</span></td>"
            f"<td class='num {_ret_cls(r.get('ret_1d_pct'))}'>{_fmt_pct(r.get('ret_1d_pct'))}</td>"
            f"<td class='num col-opt'>{_fmt_num(r.get('close'))}</td>"
            f"<td class='num col-opt'>{_fmt_num(r.get('st_val'))}</td>"
            f"<td class='num col-opt'>{_fmt_dv(r.get('dv_usd'))}</td>"
            f"<td>{vol_tag}</td>"
            f"</tr>"
        )
    if not tr_rows:
        tr_rows = "<tr><td colspan='9' class='muted'>当日 Top 100 活跃美股无新触发趋势事件</td></tr>"

    ext_rows = ""
    for r in exts:
        code = r.get("ext_state_code")
        stripe = "stripe-panic" if code == -3 else ("stripe-bull" if (code is not None and code > 1) else ("stripe-bear" if (code is not None and code < 0) else "stripe-warn"))
        tags = []
        if r.get("ext_new_panic"):
            tags.append("<span class='badge b-panic'>🚨新进</span>")
        if r.get("exit_dn_ext"):
            tags.append("<span class='badge b-deep'>止跌</span>")
        if r.get("exit_up_ext"):
            tags.append("<span class='badge b-climax'>退潮</span>")
        vol_tag = (
            f"🚨 {_fmt_num(r.get('vol_z_score'), signed=True, digits=1, suffix='σ')}"
            if r.get("vol_is_spike")
            else (f"{_fmt_num(r.get('vol_rvol'))}x" if r.get("vol_rvol") is not None else "—")
        )
        ext_rows += (
            f"<tr class='{stripe}'>"
            f"<td class='sticky-col'><strong>{_esc(r.get('symbol'))}</strong> <span class='muted'>#{_esc(r.get('dv_rank'))}</span></td>"
            f"<td>{_l2_pill(r.get('l2_short') or r.get('l2_label'), r.get('l1_color'))}</td>"
            f"<td><span class='badge {_ext_badge_cls(code)}'>{_esc(r.get('ext_state_label'))}</span> {' '.join(tags)}</td>"
            f"<td class='num'>{_fmt_num(r.get('z_sigma_signed'), signed=True, suffix='σ')}</td>"
            f"<td class='num'>{_fmt_num(r.get('z_rank'), digits=1, suffix='%')}</td>"
            f"<td class='num'>{_fmt_num(r.get('s_ext_pct'), signed=True, digits=0, suffix='%')}</td>"
            f"<td class='num {_ret_cls(r.get('ret_1d_pct'))}'>{_fmt_pct(r.get('ret_1d_pct'))}</td>"
            f"<td class='num col-opt'>{_fmt_dv(r.get('dv_usd'))}</td>"
            f"<td>{vol_tag}</td>"
            f"</tr>"
        )
    if not ext_rows:
        ext_rows = "<tr><td colspan='9' class='muted'>当日 Top 100 活跃美股全部处于常态区间（定性码 = 0）</td></tr>"

    gate_items = []
    for sp in splits:
        gate_items.append(
            f"<li><strong>{_esc(sp.get('symbol'))}</strong>（额排 #{_esc(sp.get('dv_rank'))}）："
            f"⚠️ 已隔离（{_esc(sp.get('date'))} {_esc(sp.get('reason'))}，不报假信号）</li>"
        )
    for sh in shorts:
        gate_items.append(
            f"<li><strong>{_esc(sh.get('symbol'))}</strong>（额排 #{_esc(sh.get('dv_rank'))}）："
            f"ℹ️ {_esc(sh.get('reason'))}</li>"
        )
    gate_html = ""
    if gate_items:
        gate_html = (
            f"<details class='fold'><summary>数据门控与短历史透明清单（拆股隔离 {len(splits)} 只 · 短历史 {len(shorts)} 只）</summary>"
            f"<ul class='compact-list'>{''.join(gate_items)}</ul></details>"
        )

    return f"""
<section id="mod4" class="card">
  <div class="sec-head">
    <div class="sec-title-wrap">
      <span class="sec-num">4</span>
      <div>
        <h2>个股交易指标（当日美股成交额前 {mod4.get('universe_size', 100)} 正股）</h2>
        <p class="sub">交易日 {_esc(mod4.get('as_of'))} · 已剔除 ETF · 与 D2 同口径 · 已过未复权拆股断层门控</p>
      </div>
    </div>
    <div class="kpi-pills">
      <span class="kpi-pill">有效扫描 <strong>{mod4.get('clean_scanned', 0)}</strong></span>
      <span class="kpi-pill">趋势当日触发 <strong>{len(trends)}</strong></span>
      <span class="kpi-pill">极端态(≠0) <strong>{len(exts)}</strong></span>
      <span class="kpi-pill">拆股隔离 <strong>{len(splits)}</strong></span>
    </div>
  </div>

  <div class="sub-block">
    <h3>4a. 趋势当日新触发事件（Supertrend / 奶牛通道翻向与共振）</h3>
    <div class="tbl-wrap"><table>
      <thead><tr><th class="sticky-col">标的</th><th>L2 互斥桶</th><th>当日触发事件</th><th>当前共振</th><th class="num">日涨跌</th><th class="num col-opt">收盘</th><th class="num col-opt">ST逆转价</th><th class="num col-opt">成交额</th><th>放量</th></tr></thead>
      <tbody>{tr_rows}</tbody>
    </table></div>
  </div>

  <div class="sub-block">
    <h3>4b. 极端状态列表（Extremity v6.1 盘面定性码 ≠ 0）</h3>
    <div class="tbl-wrap"><table>
      <thead><tr><th class="sticky-col">标的</th><th>L2 互斥桶</th><th>盘面定性</th><th class="num">位置 Z(σ)</th><th class="num">2Y分位</th><th class="num">速度 S(%极值)</th><th class="num">日涨跌</th><th class="num col-opt">成交额</th><th>放量</th></tr></thead>
      <tbody>{ext_rows}</tbody>
    </table></div>
  </div>

  {gate_html}
</section>
"""


def render_unified_morning_html(
    payload: Mapping[str, Any],
    *,
    ai_overlay: Mapping[str, Any] | None = None,
) -> str:
    """Compile the full self-contained paper-light interactive HTML report."""
    as_of = str(payload.get("as_of") or "unknown")
    mod1 = payload.get("module_1_themes") or {}
    mod2 = payload.get("module_2_prosperity") or {}
    mod3 = payload.get("module_3_macro") or {}
    mod4 = payload.get("module_4_top100") or {}

    spy_ret_1d: float | None = None
    for b in mod3.get("benchmarks") or []:
        if b.get("symbol") == "SPY" and b.get("status") == "ok":
            spy_ret_1d = b.get("ret_1d_pct")
            break

    mod1_html, js_data = _render_module_1(mod1, spy_ret_1d)
    bubble_data_js = _safe_json_for_script(js_data)
    color_tiers_js = _safe_json_for_script([
        [t[0] if t[0] != float("inf") else 1e9, t[1], t[2]] for t in RET_COLOR_TIERS
    ])

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>未来资本统一晨报 · {_esc(as_of)}</title>
<style>
  :root {{
    --bg: #FAF9F6;
    --card: #FFFFFF;
    --ink: #1C1F24;
    --muted: #64748B;
    --line: #E7E5E0;
    --pos: #15803D;
    --neg: #DC2626;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 0; background: var(--bg); color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", Arial, sans-serif;
    font-size: 14px; line-height: 1.5;
  }}
  .hidden {{ display: none !important; }}
  .wrap {{ max-width: 1320px; margin: 0 auto; padding: 16px 20px 56px; }}
  header.topbar {{
    position: sticky; top: 0; z-index: 30; height: 56px;
    background: rgba(250, 249, 246, 0.96); backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--line); padding: 0 20px;
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
  }}
  .brand {{ font-size: 17px; font-weight: 800; letter-spacing: -0.015em; white-space: nowrap; }}
  .brand small {{ font-weight: 500; color: var(--muted); font-size: 12.5px; margin-left: 8px; }}
  nav.jump {{ display: flex; flex-wrap: nowrap; overflow-x: auto; gap: 6px; }}
  nav.jump a {{
    text-decoration: none; color: var(--ink); background: #FFF; border: 1px solid var(--line);
    padding: 5px 11px; border-radius: 999px; font-size: 12.5px; font-weight: 600; white-space: nowrap;
  }}
  nav.jump a:hover {{ background: #F1F5F9; }}
  .alert-banner {{
    background: #FEF2F2; border: 1px solid #FCA5A5; border-left: 4px solid #DC2626;
    color: #991B1B; border-radius: 10px; padding: 12px 16px; margin-bottom: 16px;
  }}
  .alert-banner ul {{ margin: 0; padding-left: 18px; }}
  .card {{
    background: var(--card); border: 1px solid var(--line); border-radius: 12px;
    padding: 20px 22px; margin-bottom: 20px; box-shadow: 0 1px 2px rgba(15,23,42,0.03);
  }}
  .sec-title-wrap {{ display: flex; align-items: flex-start; gap: 10px; }}
  .sec-num {{
    width: 24px; height: 24px; border-radius: 50%; background: #0F172A; color: #FFF;
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 12.5px; font-weight: 700; flex-shrink: 0; margin-top: 2px;
  }}
  h2 {{ margin: 0 0 2px; font-size: 19px; font-weight: 800; letter-spacing: -0.01em; }}
  h3 {{ margin: 0 0 8px; font-size: 14.5px; font-weight: 700; color: #0F172A; }}
  h4 {{ margin: 0; font-size: 13.5px; font-weight: 700; }}
  .sub {{ margin: 0; color: var(--muted); font-size: 12.5px; }}
  .sec-head {{ display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 14px; }}
  .pane-head {{ display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 8px; }}
  .controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
  .seg {{ display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; background: #F8FAFC; }}
  .seg-btn {{
    border: none; background: transparent; padding: 6px 10px; font-size: 12px; cursor: pointer;
    color: var(--muted); font-weight: 600; white-space: nowrap;
  }}
  .seg-btn.active {{ background: #0F172A; color: #FFF; }}
  .chk-wrap {{ font-size: 12px; color: var(--ink); display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }}
  .search-inp {{
    border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; font-size: 12.5px; width: 170px; background: #FFF;
  }}
  .summary-strip {{
    display: flex; flex-wrap: wrap; gap: 8px 20px; padding: 9px 12px;
    background: #F8FAFC; border: 1px solid var(--line); border-radius: 10px; margin-bottom: 12px;
  }}
  .strip-lbl {{ font-size: 12px; font-weight: 700; color: var(--muted); margin-right: 6px; }}
  .mini-chip {{
    border: 1px solid var(--line); background: #FFF; border-radius: 999px;
    padding: 2px 9px; margin: 2px 4px 2px 0; font-size: 12px; cursor: pointer; font-weight: 600;
  }}
  .mini-chip.pos {{ color: #15803D; border-color: #BBF7D0; background: #F0FDF4; }}
  .mini-chip.neg {{ color: #B91C1C; border-color: #FECACA; background: #FEF2F2; }}

  /* Module 1: Full-width Bubble Map + Matrix + Quadrant + Detail */
  .bubble-stage {{ border: 1px solid var(--line); border-radius: 12px; background: #FCFCFA; padding: 10px 12px; }}
  .bubble-svg {{ width: 100%; height: auto; display: block; }}
  .view-mob {{ display: none; }}
  @media (max-width: 720px) {{ .view-desk {{ display: none !important; }} .view-mob {{ display: block; }} }}
  .b-node {{ cursor: pointer; transition: opacity 0.14s ease; }}
  .b-node.dimmed {{ opacity: 0.18; }}
  .b-node:hover .b-fill {{ filter: brightness(0.95); }}
  .q-node {{ cursor: pointer; transition: opacity 0.14s ease; }}
  .q-node.dimmed {{ opacity: 0.18; }}
  .legend-bar {{ display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; margin-top: 8px; padding-top: 8px; border-top: 1px solid #F1F5F9; font-size: 11.5px; color: var(--muted); }}
  .lg-item {{ display: inline-flex; align-items: center; gap: 4px; }}
  .sw {{ width: 11px; height: 11px; border-radius: 3px; display: inline-block; }}
  .dot {{ width: 10px; height: 10px; border-radius: 50%; display: inline-block; }}
  .dot.ring-gray {{ background: transparent; border: 1.5px solid #94A3B8; }}
  .dot.ring-amber {{ background: transparent; border: 2.5px solid #D97706; }}

  .matrix-stage {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }}
  .m-group {{ border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; background: #FCFCFA; }}
  .m-ghead {{ font-size: 13px; font-weight: 700; padding-left: 8px; border-left: 3px solid #475569; margin-bottom: 8px; }}
  .m-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr)); gap: 6px; }}
  .m-tile {{
    border: none; border-radius: 8px; padding: 7px 6px; cursor: pointer;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 1px;
    font-family: inherit; transition: transform 0.1s ease;
  }}
  .m-tile:hover {{ transform: translateY(-1px); }}
  .mt-name {{ font-size: 12px; font-weight: 700; }}
  .mt-pct {{ font-size: 11.5px; font-weight: 600; font-variant-numeric: tabular-nums; }}
  .mt-sub {{ font-size: 10px; opacity: 0.85; }}

  .mod1-bottom {{ display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 1.15fr); gap: 16px; margin-top: 14px; align-items: start; }}
  @media (max-width: 920px) {{ .mod1-bottom {{ grid-template-columns: 1fr; }} }}
  .quad-pane, .detail-pane {{ border: 1px solid var(--line); border-radius: 12px; background: #FFF; padding: 14px; }}
  .detail-pane {{ max-height: 410px; overflow-y: auto; }}
  .empty-detail {{ color: var(--muted); padding: 48px 16px; text-align: center; font-size: 13px; }}

  /* Floating custom tooltip */
  #hover-tip {{
    position: fixed; z-index: 60; pointer-events: none; display: none;
    background: rgba(15, 23, 42, 0.95); color: #F8FAFC; border-radius: 8px;
    padding: 8px 11px; font-size: 12px; line-height: 1.45; max-width: 260px;
    box-shadow: 0 8px 20px rgba(15,23,42,0.22);
  }}

  /* Module 2: Distribution + Two-column Prosperity vs Momentum + Intersection */
  .dist-box {{ background: #F8FAFC; border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; margin-bottom: 14px; display: flex; flex-direction: column; gap: 8px; }}
  .dist-row {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }}
  .dist-lbl {{ font-size: 12px; font-weight: 700; color: var(--muted); min-width: 145px; }}
  .dist-pills {{ display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }}
  .l2-pill {{
    display: inline-block; padding: 2px 7px; border-radius: 5px; font-size: 11.5px; font-weight: 600;
    background: #F8FAFC; border: 1px solid #E2E8F0; border-left: 3px solid #64748B; color: #1E293B;
  }}
  .mod2-cols {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-bottom: 14px; }}
  @media (max-width: 900px) {{ .mod2-cols {{ grid-template-columns: 1fr; }} }}
  .col-box {{ border: 1px solid var(--line); border-radius: 10px; padding: 12px; background: #FCFCFA; }}
  .tbl-scroll {{ max-height: 410px; overflow-y: auto; }}
  .link-btn {{ border: 1px solid var(--line); background: #FFF; color: #0F172A; border-radius: 6px; padding: 3px 9px; font-size: 12px; cursor: pointer; font-weight: 600; }}
  .cut-row td {{ background: #FEF3C7; color: #92400E; text-align: center !important; font-size: 11.5px; font-weight: 700; padding: 5px 8px; }}
  .row-dim {{ opacity: 0.58; }}
  .inter-box {{ border: 1.5px solid #0F172A; border-radius: 10px; padding: 14px; background: #FFFFFF; }}
  .row-selected td {{ background: #F0FDF4; }}
  .row-filtered td {{ background: #F8FAFC; color: #64748B; }}

  /* Shared tables & badges */
  .kpi-pills {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .kpi-pill {{ background: #F8FAFC; border: 1px solid var(--line); border-radius: 999px; padding: 4px 10px; font-size: 12px; }}
  .summary-chip {{ background: #F1F5F9; border: 1px solid #CBD5E1; border-radius: 999px; padding: 3px 10px; font-size: 12px; font-weight: 600; color: #0F172A; }}
  .tbl-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.8px; line-height: 1.35; font-variant-numeric: tabular-nums; }}
  th, td {{ padding: 7px 9px; border-bottom: 1px solid #F1F5F9; text-align: left; white-space: nowrap; }}
  th {{ font-weight: 700; color: var(--muted); background: #F8FAFC; font-size: 11.8px; position: sticky; top: 0; z-index: 2; }}
  .sticky-col {{ position: sticky; left: 0; background: inherit; z-index: 1; }}
  tbody tr {{ background: #FFFFFF; }}
  th.sticky-col {{ background: #F8FAFC; z-index: 3; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .pos {{ color: var(--pos); font-weight: 700; }}
  .neg {{ color: var(--neg); font-weight: 700; }}
  .muted {{ color: var(--muted); }}
  .badge {{ display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11.5px; font-weight: 600; }}
  .b-bull {{ background: #ECFDF5; color: #047857; border: 1px solid #A7F3D0; }}
  .b-bear {{ background: #FEF2F2; color: #B91C1C; border: 1px solid #FECACA; }}
  .b-pool {{ background: #EFF6FF; color: #1D4ED8; border: 1px solid #BFDBFE; }}
  .b-neutral {{ background: #F1F5F9; color: #475569; border: 1px solid #CBD5E1; }}
  .b-panic {{ background: #FFE4E6; color: #BE123C; border: 1px solid #FDA4AF; }}
  .b-deep {{ background: #D1FAE5; color: #047857; border: 1px solid #6EE7B7; }}
  .b-warn-dn {{ background: #ECFEFF; color: #0E7490; border: 1px solid #A5F3FC; }}
  .b-fake {{ background: #FEF3C7; color: #B45309; border: 1px solid #FCD34D; }}
  .b-slow {{ background: #F3E8FF; color: #6D28D9; border: 1px solid #D8B4FE; }}
  .b-climax {{ background: #FFEDD5; color: #C2410C; border: 1px solid #FDBA74; }}

  /* Module 3: 4-col macro cards + signal tiles + percentile bars */
  .sub-block {{ margin-top: 16px; }}
  .macro-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }}
  @media (max-width: 1080px) {{ .macro-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
  @media (max-width: 560px) {{ .macro-grid {{ grid-template-columns: 1fr; }} }}
  .macro-card {{ border: 1px solid var(--line); border-radius: 12px; padding: 14px; background: #FCFCFA; }}
  .macro-card.degraded {{ background: #FFFBEB; border-color: #FDE68A; }}
  .mc-top {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; }}
  .mc-sym {{ font-size: 15px; font-weight: 800; }}
  .mc-hero {{ display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin: 6px 0 10px; }}
  .mc-price {{ font-size: 26px; font-weight: 800; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }}
  .ret-pill {{ padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 700; background: #F1F5F9; }}
  .ret-pill.pos {{ background: #ECFDF5; color: #15803D; }}
  .ret-pill.neg {{ background: #FEF2F2; color: #DC2626; }}
  .mc-events {{ display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }}
  .sig-row {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 5px; margin-bottom: 10px; }}
  .sig-tile {{ border-radius: 7px; padding: 5px 4px; text-align: center; border: 1px solid #E2E8F0; background: #FFF; }}
  .sig-tile small {{ display: block; font-size: 10px; color: var(--muted); font-weight: 600; }}
  .sig-tile strong {{ font-size: 12px; }}
  .sig-bull {{ background: #ECFDF5; border-color: #A7F3D0; color: #047857; }}
  .sig-bear {{ background: #FEF2F2; border-color: #FECACA; color: #B91C1C; }}
  .sig-hot {{ background: #FFEDD5; border-color: #FDBA74; color: #C2410C; }}
  .sig-neutral {{ background: #F8FAFC; color: #334155; }}
  .pbar-group {{ display: flex; flex-direction: column; gap: 7px; margin: 8px 0; }}
  .pbar-top {{ display: flex; justify-content: space-between; font-size: 11.5px; color: #475569; margin-bottom: 3px; }}
  .pbar-val {{ font-weight: 700; color: #0F172A; font-variant-numeric: tabular-nums; }}
  .pbar-track {{ position: relative; height: 6px; background: #E2E8F0; border-radius: 999px; }}
  .pbar-fill {{ height: 100%; background: #94A3B8; border-radius: 999px; }}
  .pbar-dot {{ position: absolute; top: -3px; width: 12px; height: 12px; border-radius: 50%; background: #0F172A; border: 2px solid #FFF; transform: translateX(-50%); box-shadow: 0 1px 2px rgba(0,0,0,0.2); }}
  .mc-fold {{ margin-top: 8px; border-top: 1px solid #E5E7EB; padding-top: 7px; }}
  .mc-fold summary {{ cursor: pointer; font-size: 11.8px; color: var(--muted); font-weight: 600; }}
  .kv-grid {{ display: grid; grid-template-columns: 78px 1fr; gap: 3px 8px; margin: 6px 0 0; font-size: 11.8px; }}
  .kv-grid dt {{ color: var(--muted); }}
  .kv-grid dd {{ margin: 0; font-variant-numeric: tabular-nums; }}

  .temp-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
  @media (max-width: 900px) {{ .temp-grid {{ grid-template-columns: 1fr; }} }}
  .temp-card {{ border: 1px solid var(--line); border-radius: 12px; padding: 13px 15px; background: #FCFCFA; }}
  .tc-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }}
  .ai-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; margin-top: 12px; }}
  .ai-box {{ border: 1px solid #CBD5E1; border-left: 4px solid #0F172A; border-radius: 10px; padding: 13px 15px; background: #F8FAFC; }}
  .ai-box.placeholder {{ border-style: dashed; border-left-style: solid; border-left-color: #94A3B8; background: #FAF9F6; }}
  .ai-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }}

  /* Module 4 directional row stripes & mobile optional columns */
  tr.stripe-bull td:first-child {{ border-left: 3px solid #16A34A; }}
  tr.stripe-bear td:first-child {{ border-left: 3px solid #DC2626; }}
  tr.stripe-panic td:first-child {{ border-left: 3px solid #BE123C; }}
  tr.stripe-warn td:first-child {{ border-left: 3px solid #D97706; }}
  @media (max-width: 720px) {{ .col-opt {{ display: none; }} }}

  .fold {{ margin-top: 12px; border: 1px solid var(--line); border-radius: 10px; padding: 8px 12px; background: #FAF9F6; }}
  .fold summary {{ cursor: pointer; font-weight: 600; font-size: 12.5px; color: #334155; }}
  .compact-list {{ margin: 6px 0 0; padding-left: 17px; font-size: 12.5px; }}
  .compact-list li {{ margin-bottom: 4px; }}
  .note-line {{ margin-top: 10px; font-size: 12.5px; padding: 8px 11px; background: #FFFBEB; border: 1px solid #FDE68A; border-radius: 8px; }}
  .warn-box {{ background: #FFFBEB; border: 1px solid #FDE68A; padding: 10px 12px; border-radius: 8px; color: #92400E; }}
  footer {{ text-align: center; color: var(--muted); font-size: 12px; margin-top: 24px; }}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">未来资本 · 统一晨报 <small>{_esc(as_of)}</small></div>
  <nav class="jump">
    <a href="#mod1">1. 主题泡泡图</a>
    <a href="#mod2">2. 景气动量</a>
    <a href="#mod3">3. 大盘与期权</a>
    <a href="#mod4">4. Top100 个股</a>
  </nav>
</header>
<div id="hover-tip"></div>
<main class="wrap">
  {_render_top_alerts(payload)}
  {mod1_html}
  {_render_module_2(mod2)}
  {_render_module_3(mod3, ai_overlay)}
  {_render_module_4(mod4)}
  <footer>生成时间 {_esc(payload.get('generated_at_utc'))} · 仅供量化信号与盘口结构参考，不构成投资建议 · 无私密净值金额</footer>
</main>
<script>
const BUBBLE_DATA = {bubble_data_js};
const COLOR_TIERS = {color_tiers_js};
const BUCKET_MAP = {{}};
for (const b of (BUBBLE_DATA.l2 || [])) BUCKET_MAP[b.basket_id] = b;
for (const b of (BUBBLE_DATA.cross || [])) BUCKET_MAP[b.basket_id] = b;

let currentView = 'bubble';
let currentTier = 'l2';
let currentColorMode = 'eq';
let selectedId = null;

function escHtml(s) {{
  return String(s == null ? '—' : s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}
function fmtDv(v) {{
  if (!v || v <= 0) return '—';
  if (v >= 1e9) return '$' + (v / 1e9).toFixed(2) + 'B';
  if (v >= 1e6) return '$' + (v / 1e6).toFixed(1) + 'M';
  return '$' + (v / 1e3).toFixed(0) + 'K';
}}
function fmtPct(v) {{
  if (v == null || !isFinite(v)) return '—';
  return (v > 0 ? '+' : '') + v.toFixed(2) + '%';
}}
function getBucketPct(b) {{
  if (!b) return null;
  if (currentColorMode === 'dv') return b.dv_weighted_ret_1d_pct;
  if (currentColorMode === 'spy') {{
    const spy = BUBBLE_DATA.spy_ret_1d_pct;
    return (b.dv_weighted_ret_1d_pct != null && spy != null) ? (b.dv_weighted_ret_1d_pct - spy) : b.dv_weighted_ret_1d_pct;
  }}
  return b.avg_ret_1d_pct;
}}
function colorForPct(pct) {{
  if (pct == null || !isFinite(pct)) return ['#E5E7EB', '#1C1F24'];
  if (pct <= -2.5) return ['#B91C1C', '#FFFFFF'];
  if (pct <= -1.5) return ['#DC2626', '#FFFFFF'];
  if (pct <= -0.75) return ['#F87171', '#1C1F24'];
  if (pct <= -0.25) return ['#FECACA', '#1C1F24'];
  if (pct < 0.25) return ['#E5E7EB', '#1C1F24'];
  if (pct < 0.75) return ['#BBF7D0', '#1C1F24'];
  if (pct < 1.5) return ['#4ADE80', '#1C1F24'];
  if (pct < 2.5) return ['#16A34A', '#1C1F24'];
  return ['#166534', '#FFFFFF'];
}}

function setView(v) {{
  currentView = v;
  document.getElementById('btn-view-bubble').classList.toggle('active', v === 'bubble');
  document.getElementById('btn-view-matrix').classList.toggle('active', v === 'matrix');
  document.getElementById('bubble-wrap').classList.toggle('hidden', v !== 'bubble');
  document.getElementById('matrix-wrap').classList.toggle('hidden', v !== 'matrix');
}}
function setTier(t) {{
  currentTier = t;
  document.getElementById('btn-l2').classList.toggle('active', t === 'l2');
  document.getElementById('btn-cross').classList.toggle('active', t === 'cross');
  document.querySelectorAll('.tier-l2').forEach(el => el.classList.toggle('hidden', t !== 'l2'));
  document.querySelectorAll('.tier-cross').forEach(el => el.classList.toggle('hidden', t !== 'cross'));
  applyFilter();
}}
function setColorMode(mode) {{
  currentColorMode = mode;
  ['eq', 'dv', 'spy'].forEach(m => document.getElementById('btn-' + m).classList.toggle('active', m === mode));
  document.querySelectorAll('.b-node').forEach(g => {{
    const b = BUCKET_MAP[g.dataset.bid];
    if (!b) return;
    const pct = getBucketPct(b);
    const [fill, ink] = colorForPct(pct);
    const circ = g.querySelector('.b-fill');
    if (circ) circ.setAttribute('fill', fill);
    g.querySelectorAll('.b-txt').forEach(t => t.setAttribute('fill', ink));
    const pctEl = g.querySelector('.b-txt-pct');
    if (pctEl) pctEl.textContent = fmtPct(pct);
  }});
  document.querySelectorAll('.q-node').forEach(g => {{
    const b = BUCKET_MAP[g.dataset.bid];
    if (!b) return;
    const [fill] = colorForPct(getBucketPct(b));
    const dot = g.querySelector('.q-dot');
    if (dot) dot.setAttribute('fill', fill);
  }});
  document.querySelectorAll('.m-tile').forEach(btn => {{
    const b = BUCKET_MAP[btn.dataset.bid];
    if (!b) return;
    const pct = getBucketPct(b);
    const [fill, ink] = colorForPct(pct);
    btn.style.background = fill;
    btn.style.color = ink;
    const el = btn.querySelector('.mt-pct');
    if (el) el.textContent = fmtPct(pct);
  }});
  if (selectedId && BUCKET_MAP[selectedId]) renderDetail(BUCKET_MAP[selectedId]);
}}

function applyFilter() {{
  const onlyCrowd = document.getElementById('chk-crowd').checked;
  const q = (document.getElementById('search-box').value || '').trim().toLowerCase();
  const matchFn = (b) => {{
    if (!b) return false;
    if (onlyCrowd && !b.crowd_covered) return false;
    if (!q) return true;
    return (b.label_zh || '').toLowerCase().includes(q) ||
      (b.short_zh || '').toLowerCase().includes(q) ||
      (b.basket_id || '').toLowerCase().includes(q) ||
      (b.members || []).some(m => (m.symbol || '').toLowerCase().includes(q));
  }};
  document.querySelectorAll('.b-node, .q-node').forEach(g => {{
    g.classList.toggle('dimmed', !matchFn(BUCKET_MAP[g.dataset.bid]));
  }});
  document.querySelectorAll('.m-tile').forEach(el => {{
    el.style.opacity = matchFn(BUCKET_MAP[el.dataset.bid]) ? '1' : '0.18';
  }});
}}

function selectBucket(bid, forceTier) {{
  if (forceTier && forceTier !== currentTier) setTier(forceTier);
  selectedId = bid;
  document.querySelectorAll('.b-sel-ring').forEach(r => r.setAttribute('opacity', '0'));
  document.querySelectorAll('.q-sel').forEach(r => r.setAttribute('opacity', '0'));
  document.querySelectorAll(`.b-node[data-bid="${{bid}}"] .b-sel-ring`).forEach(r => r.setAttribute('opacity', '1'));
  document.querySelectorAll(`.q-node[data-bid="${{bid}}"] .q-sel`).forEach(r => r.setAttribute('opacity', '1'));
  if (BUCKET_MAP[bid]) renderDetail(BUCKET_MAP[bid]);
}}

function renderDetail(b) {{
  const pane = document.getElementById('bucket-detail');
  const pct = getBucketPct(b);
  const modeLbl = currentColorMode === 'dv' ? '成交额加权' : (currentColorMode === 'spy' ? '相对SPY' : '等权');
  const crowdStr = b.crowd_covered
    ? `周度拥挤度 <strong>${{b.crowding != null ? b.crowding.toFixed(2) : '—'}}</strong> · CoMo_20 <strong>${{b.s_como != null ? b.s_como.toFixed(2) : '—'}}</strong> · <span class="badge b-neutral">${{escHtml(b.crowd_state_label || '已覆盖')}}</span>`
    : '<span class="muted">未纳入周度27组拥挤度覆盖</span>';
  const rows = (b.members || []).map(m => {{
    const cls = m.ret_1d_pct > 0 ? 'pos' : (m.ret_1d_pct < 0 ? 'neg' : 'muted');
    const warn = m.split_suspect ? ' <span class="badge b-fake">⚠️拆股待核</span>' : '';
    return `<tr><td><strong>${{escHtml(m.symbol)}}</strong>${{warn}}</td><td class="num">${{m.close != null ? m.close.toFixed(2) : '—'}}</td><td class="num ${{cls}}">${{fmtPct(m.ret_1d_pct)}}</td><td class="num">${{fmtDv(m.dv_usd)}}</td></tr>`;
  }}).join('');
  pane.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:4px">
      <h3 style="margin:0">${{escHtml(b.label_zh)}}</h3>
      <span class="${{pct > 0 ? 'pos' : (pct < 0 ? 'neg' : 'muted')}}" style="font-size:17px;font-weight:800">${{fmtPct(pct)}} <small style="font-size:11px;font-weight:500">(${{modeLbl}})</small></span>
    </div>
    <div class="sub" style="margin-bottom:8px">${{escHtml(b.parent_l1)}} · 成分 ${{b.member_count}} 只（涨 ${{b.up_count}} / 跌 ${{b.down_count}}） · 总成交额 ${{fmtDv(b.total_dv_usd)}}</div>
    <div style="padding:7px 10px;background:#F8FAFC;border:1px solid #E7E5E0;border-radius:8px;font-size:12.2px;margin-bottom:10px">${{crowdStr}}</div>
    <div class="tbl-wrap"><table>
      <thead><tr><th>成分股</th><th class="num">收盘</th><th class="num">日涨跌</th><th class="num">成交额</th></tr></thead>
      <tbody>${{rows}}</tbody>
    </table></div>`;
}}

const tipEl = document.getElementById('hover-tip');
function showTip(evt, bid) {{
  const b = BUCKET_MAP[bid];
  if (!b) return;
  const pct = getBucketPct(b);
  const crowd = b.crowd_covered ? `<br>拥挤 ${{b.crowding != null ? b.crowding.toFixed(1) : '—'}} · CoMo ${{b.s_como != null ? b.s_como.toFixed(1) : '—'}} (${{escHtml(b.crowd_state_label)}})` : '';
  tipEl.innerHTML = `<strong>${{escHtml(b.label_zh)}}</strong><br>涨跌 ${{fmtPct(pct)}} · 成交额 ${{fmtDv(b.total_dv_usd)}} · 涨${{b.up_count}}/跌${{b.down_count}}${{crowd}}`;
  tipEl.style.display = 'block';
  moveTip(evt);
}}
function moveTip(evt) {{
  const x = Math.min(window.innerWidth - 275, evt.clientX + 14);
  const y = Math.min(window.innerHeight - 100, evt.clientY + 14);
  tipEl.style.left = Math.max(8, x) + 'px';
  tipEl.style.top = Math.max(8, y) + 'px';
}}
function hideTip() {{ tipEl.style.display = 'none'; }}

function togglePoolRows() {{
  const extras = document.querySelectorAll('.pool-extra');
  const btn = document.getElementById('btn-pool-more');
  const opening = extras.length && extras[0].classList.contains('hidden');
  extras.forEach(tr => tr.classList.toggle('hidden', !opening));
  if (btn) btn.textContent = opening ? '收起至前 15 只 ▴' : '展开全部 ' + (15 + extras.length) + ' 只 ▾';
}}

if (BUBBLE_DATA.l2 && BUBBLE_DATA.l2.length) {{
  selectBucket(BUBBLE_DATA.l2[0].basket_id);
}}
</script>
</body>
</html>
"""
