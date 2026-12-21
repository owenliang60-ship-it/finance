"""Self-contained paper-light interactive HTML renderer for the US Unified Weekly Report (OWE-56).

Design invariants:
- White / paper-light theme (#FAF9F6 / #FFFFFF + #1C1F24 ink), zero external CDN, zero host CSS vars.
- Module 1 100% replicates unified_morning Bubble Map / L1 Matrix / Crowding×CoMo Quadrant / Detail Panel.
- Lossless presentation-layer JSON compression (shared_dates, single-char state map, compact member tuples,
  multiline formatting) keeps real multi-basket crowding + 62/12-bucket HTML compact and self-contained.
- All embedded JSON escaped via `_safe_json` (prevents `</script>`, `<!--`, U+2028/U+2029 injection).
- Zero personal net worth or dollar position amounts.
- Module 3 `d_vol` strictly labeled "交易量得分" and `crowd_4d_hi` labeled "高位四维综合分".
"""
from __future__ import annotations

from collections import Counter
import html
import json
import re
from typing import Any, Mapping, Sequence

from terminal.unified_morning.bubble_layout import (
    L1_COLORS,
    color_for_return,
    layout_bubbles,
    short_label_for,
)
from terminal.unified_morning.renderer import (
    _render_bubble_svg,
    _render_quadrant_svg,
)

_DEFAULT_STATE_CODES: dict[str, str] = {
    "COLD": "C",
    "NEUTRAL": "N",
    "LOW_MILD": "L",
    "WARM": "W",
    "CROWDED": "R",
    "HOT": "H",
    "PULLBACK_HIGHVOL": "P",
    "E7": "E",
    "UNKNOWN": "U",
    "": "_",
}
_FALLBACK_CODE_POOL = (
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    "!#$%&()*+,-./:;=?@[]^_{|}~"
)


def _esc(val: Any) -> str:
    if val is None:
        return "—"
    return html.escape(str(val), quote=True)


def _escape_script_json(raw: str) -> str:
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _safe_json(obj: Any) -> str:
    return _escape_script_json(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False))


_INLINE_NODE_HANDLERS_RX = re.compile(
    r""" onclick="selectBucket\([^"]*\)" onmouseenter="showTip\([^"]*\)" onmousemove="moveTip\(event\)" onmouseleave="hideTip\(\)" """[:-1]
)


def _compact_bubble_svg(svg_html: str) -> str:
    """Drop repeated per-node inline handlers (handled via #bubble-wrap delegation) and break long lines."""
    stripped = _INLINE_NODE_HANDLERS_RX.sub("", svg_html)
    return stripped.replace("</g><g ", "</g>\n<g ").replace("</clipPath><clipPath ", "</clipPath>\n<clipPath ")


def _encode_delta_fp(vals: Sequence[Any], scale: int) -> list[int | None]:
    """Lossless fixed-point delta encoding (scale=100 for 2dp, scale=10 for 1dp)."""
    out: list[int | None] = []
    prev: int | None = None
    for v in vals:
        if v is None:
            out.append(None)
        else:
            iv = int(round(float(v) * scale))
            out.append(iv if prev is None else (iv - prev))
            prev = iv
    return out


def _round_opt(val: Any, digits: int) -> float | None:
    if val is None:
        return None
    return round(float(val), digits)


def _fmt_pct(val: float | None, *, signed: bool = True, digits: int = 2) -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:.{digits}f}%"


def _fmt_num(val: float | None, *, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}{suffix}"


def _ret_cls(val: float | None) -> str:
    if val is None:
        return "muted"
    if val > 0:
        return "pos"
    if val < 0:
        return "neg"
    return "muted"


def _l2_pill(short_name: str | None, l1_color: str | None = None) -> str:
    col = _esc(l1_color or "#64748B")
    return f'<span class="l2-pill" style="border-left-color:{col}">{_esc(short_name or "未归桶")}</span>'


def _extract_spy_ret_1w(macro_strip: Mapping[str, Any]) -> float | None:
    for it in macro_strip.get("items") or []:
        if str(it.get("symbol") or "") == "SPY" and it.get("available"):
            val = it.get("ret_1w_pct")
            return float(val) if val is not None else None
    return None


def _render_ai_overlay(ai_overlay: Mapping[str, Any] | None) -> str:
    if not ai_overlay or not isinstance(ai_overlay, Mapping):
        return ""
    headline = ai_overlay.get("headline") or ai_overlay.get("title") or ""
    summary = ai_overlay.get("summary") or ""
    bullets = [str(b) for b in (ai_overlay.get("bullets") or []) if b]
    risk_note = ai_overlay.get("risk_note") or ""
    if not (headline or summary or bullets or risk_note):
        return ""
    parts = ['<section id="ai-weekly-card" class="card ai-card">']
    parts.append('<div class="section-kicker">AI 周度复盘</div>')
    if headline:
        parts.append(f'<h2 class="ai-headline">{_esc(headline)}</h2>')
    if summary:
        parts.append(f'<p class="ai-summary">{_esc(summary)}</p>')
    if bullets:
        items_html = "".join(f"<li>{_esc(b)}</li>" for b in bullets)
        parts.append(f'<ul class="ai-bullets">{items_html}</ul>')
    if risk_note:
        parts.append(f'<div class="ai-risk"><strong>下周关注：</strong>{_esc(risk_note)}</div>')
    parts.append("</section>")
    return "\n".join(parts)


def _render_macro_strip(macro_strip: Mapping[str, Any]) -> str:
    items = macro_strip.get("items") or []
    cards = []
    for it in items:
        sym = _esc(it.get("symbol"))
        lbl = _esc(it.get("label"))
        avail = bool(it.get("available"))
        if avail:
            ret_v = it.get("ret_1w_pct")
            cls = _ret_cls(ret_v)
            val_html = f'<div class="macro-ret {cls}">{_esc(_fmt_pct(ret_v))}</div>'
            sub_html = f'<div class="macro-sub">收 {_esc(_fmt_num(it.get("close")))} · 前 {_esc(_fmt_num(it.get("prev_close")))}</div>'
        else:
            tag = "拆股隔离" if it.get("split_suspect") else "暂缺"
            val_html = f'<div class="macro-ret muted">{tag}</div>'
            sub_html = f'<div class="macro-sub" title="{_esc(it.get("reason"))}">{_esc(it.get("reason") or "不可用")}</div>'
        cards.append(
            f'<div class="macro-tile">'
            f'<div class="macro-head"><span class="macro-sym">{sym}</span><span class="macro-lbl">{lbl}</span></div>'
            f'{val_html}{sub_html}'
            f"</div>"
        )
    return f'<div class="macro-strip">{"".join(cards)}</div>'


# ── Module 1: 100% Parity with unified_morning Bubble Map / L1 Matrix / Quadrant / Detail ──


def _map_weekly_bucket_for_morning_views(b: Mapping[str, Any]) -> dict[str, Any]:
    bid = str(b.get("basket_id") or "")
    label_zh = str(b.get("label_zh") or bid)
    avg_1w = b.get("avg_ret_1w_pct")
    dv_1w = b.get("dv_ret_1w_pct")
    dv_usd = b.get("weekly_dv_usd")
    return {
        **b,
        "basket_id": bid,
        "label_zh": label_zh,
        "short_zh": b.get("short_zh") or short_label_for(bid, label_zh),
        "l1_color": b.get("l1_color") or L1_COLORS.get(str(b.get("parent_l1_id") or ""), "#475569"),
        "avg_ret_1d_pct": avg_1w,
        "dv_weighted_ret_1d_pct": dv_1w if dv_1w is not None else avg_1w,
        "total_dv_usd": dv_usd if dv_usd is not None else 0.0,
    }


def _compact_m1_bucket(b: Mapping[str, Any]) -> dict[str, Any]:
    members_compact = [
        [
            str(m.get("symbol") or ""),
            _round_opt(m.get("close"), 2),
            _round_opt(m.get("ret_1w_pct"), 2),
            int(round(float(m.get("weekly_dv_usd") or 0.0))),
            1 if m.get("split_suspect") else 0,
        ]
        for m in (b.get("members") or [])
    ]
    out: dict[str, Any] = {
        "id": str(b["basket_id"]),
        "lbl": str(b["label_zh"]),
        "sh": str(b["short_zh"]),
        "l1": str(b.get("parent_l1") or ""),
        "mc": int(b.get("member_count") or len(members_compact)),
        "up": int(b.get("up_cnt") or 0),
        "dn": int(b.get("dn_cnt") or 0),
        "eq": _round_opt(b.get("avg_ret_1w_pct"), 2),
        "dv": _round_opt(b.get("dv_ret_1w_pct"), 2),
        "vol": int(round(float(b.get("weekly_dv_usd") or 0.0))),
        "cc": 1 if b.get("crowd_covered") else 0,
        "m": members_compact,
    }
    if b.get("crowd_covered"):
        out["cr"] = _round_opt(b.get("crowding"), 2)
        out["co"] = _round_opt(b.get("s_como"), 2)
        out["cs"] = b.get("crowd_state_label")
    return out


def _render_module1(mod1: Mapping[str, Any], spy_ret_1w: float | None) -> tuple[str, dict[str, Any]]:
    l2 = [_map_weekly_bucket_for_morning_views(b) for b in (mod1.get("l2") or [])]
    cross = [_map_weekly_bucket_for_morning_views(b) for b in (mod1.get("cross") or [])]

    # Exact same zero-overlap layout parameters as unified_morning/renderer.py (desktop 1200 + mobile 390)
    l2_desk = layout_bubbles(l2, width=1200.0, aspect=2.0, bias=0.20, gamma=0.35, min_gap=2.0)
    l2_mob = layout_bubbles(l2, width=390.0, aspect=0.52, bias=0.15, gamma=0.22, min_gap=2.0, padding=6.0)
    cross_desk = layout_bubbles(cross, width=1200.0, aspect=2.3, bias=0.18, gamma=0.32, min_gap=2.5)
    cross_mob = layout_bubbles(cross, width=390.0, aspect=0.80, bias=0.12, gamma=0.22, min_gap=2.0, padding=6.0)

    l2_map = {str(b["basket_id"]): b for b in l2}
    cross_map = {str(b["basket_id"]): b for b in cross}

    svg_l2_d = _compact_bubble_svg(_render_bubble_svg(l2_desk, l2_map, "svg-l2-desk", "tier-l2 view-desk"))
    svg_l2_m = _compact_bubble_svg(_render_bubble_svg(l2_mob, l2_map, "svg-l2-mob", "tier-l2 view-mob"))
    svg_cr_d = _compact_bubble_svg(_render_bubble_svg(cross_desk, cross_map, "svg-cross-desk", "tier-cross view-desk hidden"))
    svg_cr_m = _compact_bubble_svg(_render_bubble_svg(cross_mob, cross_map, "svg-cross-mob", "tier-cross view-mob hidden"))

    ranked_l2 = [b for b in l2 if b.get("avg_ret_1w_pct") is not None]
    top_up = sorted(ranked_l2, key=lambda x: x["avg_ret_1w_pct"], reverse=True)[:5]
    top_dn = sorted(ranked_l2, key=lambda x: x["avg_ret_1w_pct"])[:5]

    def _chips(rows: list[dict[str, Any]]) -> str:
        return "".join(
            f'<button class="mini-chip {_ret_cls(r.get("avg_ret_1w_pct"))}" '
            f'onclick="selectBucket(\'{_esc(r["basket_id"])}\', \'l2\')">'
            f'{_esc(r["short_zh"])} {_fmt_pct(r.get("avg_ret_1w_pct"))}</button>'
            for r in rows
        ) or '<span class="muted">暂无</span>'

    # L1 grouped matrix view HTML (identical structure to unified_morning)
    l1_groups: dict[str, list[dict[str, Any]]] = {}
    for b in l2:
        l1_groups.setdefault(str(b.get("parent_l1") or "其他"), []).append(b)
    matrix_blocks = []
    for l1_name, items in l1_groups.items():
        items_sorted = sorted(
            items,
            key=lambda x: x.get("avg_ret_1w_pct") if x.get("avg_ret_1w_pct") is not None else -999.0,
            reverse=True,
        )
        col = items_sorted[0].get("l1_color", "#475569")
        tiles_list = []
        for it in items_sorted:
            bg, fg = color_for_return(it.get("avg_ret_1w_pct"))
            sub_html = ""
            if it.get("crowd_covered") and it.get("crowding") is not None and it.get("s_como") is not None:
                sub_html = f'<span class="mt-sub">拥{it["crowding"]:.1f}·C{it["s_como"]:.1f}</span>'
            tiles_list.append(
                f'<button class="m-tile" data-bid="{_esc(it["basket_id"])}" '
                f'style="background:{bg};color:{fg}" '
                f'onclick="selectBucket(\'{_esc(it["basket_id"])}\', \'l2\')">'
                f'<span class="mt-name">{_esc(it["short_zh"])}</span>'
                f'<span class="mt-pct">{_fmt_pct(it.get("avg_ret_1w_pct"))}</span>'
                f"{sub_html}</button>"
            )
        matrix_blocks.append(
            f'<div class="m-group"><div class="m-ghead" style="border-left-color:{_esc(col)}">'
            f'{_esc(l1_name)} <span class="muted">({len(items_sorted)})</span></div>'
            f'<div class="m-grid">{"".join(tiles_list)}</div></div>'
        )

    spy_btn_lbl = f"相对 SPY (本周 {_fmt_pct(spy_ret_1w)})" if spy_ret_1w is not None else "相对 SPY"
    quad_svg = _render_quadrant_svg(l2)
    covered_cnt = int(mod1.get("l2_crowding_covered") or sum(1 for b in l2 if b.get("crowd_covered")))
    split_total = int(mod1.get("total_split_quarantined") or 0)
    split_tag = f" · 拆股隔离 {split_total} 只" if split_total > 0 else ""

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
        <h2>主题分类桶周涨跌 Bubble Map</h2>
        <p class="sub">交易周 {_esc(mod1.get('prev_week_end'))} → {_esc(mod1.get('week_end'))} · 左跌右涨 · 面积经周成交额压缩（r ∝ dv^0.35，非线性） · 零重叠精确布局（最小间距 {l2_desk['min_gap_actual']}px）{split_tag}</p>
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
    <div><span class="strip-lbl">周领涨 Top5</span>{_chips(top_up)}</div>
    <div><span class="strip-lbl">周领跌 Top5</span>{_chips(top_dn)}</div>
  </div>

  <div id="bubble-wrap" class="bubble-stage">
    {svg_l2_d}
    {svg_l2_m}
    {svg_cr_d}
    {svg_cr_m}
    <div class="legend-bar">
      {legend_swatches}
      <span class="lg-item"><i class="dot ring-gray"></i>有拥挤度({covered_cnt})</span>
      <span class="lg-item"><i class="dot ring-amber"></i>拥挤红灯/放量回调</span>
      <span class="lg-item muted">悬停看摘要 · 点击任意泡泡或下方象限点查看成分股周涨跌</span>
    </div>
  </div>

  <div id="matrix-wrap" class="matrix-stage hidden">
    {''.join(matrix_blocks)}
  </div>

  <div class="mod1-bottom">
    <div class="quad-pane">
      <div class="pane-head">
        <h3>拥挤度 × CoMo_20 四象限图（周度 {_esc(mod1.get('crowding_as_of'))}）</h3>
        <span class="muted">{covered_cnt} 个核心覆盖桶 · 虚线 5.0 仅作视觉中线 · 点击与泡泡图双向联动</span>
      </div>
      {quad_svg}
    </div>
    <aside id="bucket-detail" class="detail-pane">
      <div class="empty-detail">点击上方任意主题泡泡或左侧四象限圆点，查看该桶<strong>周度拥挤度 / CoMo_20</strong>及全量成分股本周涨跌与周成交额。</div>
    </aside>
  </div>
</section>
"""
    m1_compact = {
        "spy_ret_1w_pct": _round_opt(spy_ret_1w, 2),
        "l2": [_compact_m1_bucket(b) for b in l2],
        "cross": [_compact_m1_bucket(b) for b in cross],
    }
    return section_html, m1_compact


# ── Module 2: Prosperity F2 Pool × Momentum2 ────────────────────────────────


def _render_l2_dist_bars(dist: Mapping[str, Any]) -> str:
    def _row(title: str, items: Sequence[Mapping[str, Any]]) -> str:
        total = sum(int(it.get("count") or 0) for it in items) or 1
        segs = []
        legends = []
        for it in items[:8]:
            cnt = int(it.get("count") or 0)
            pct = cnt / total * 100.0
            col = _esc(it.get("l1_color") or "#64748B")
            lbl = _esc(it.get("l2_short"))
            segs.append(f'<div class="dist-seg" style="width:{pct:.1f}%;background:{col}" title="{lbl}: {cnt}只"></div>')
            legends.append(f'<span class="dist-tag"><i style="background:{col}"></i>{lbl} {cnt}</span>')
        if not items:
            return f'<div class="dist-row"><span class="dist-title">{_esc(title)}</span><span class="muted">无</span></div>'
        return (
            f'<div class="dist-row">'
            f'<div class="dist-top"><span class="dist-title">{_esc(title)}</span><div class="dist-leg">{"".join(legends)}</div></div>'
            f'<div class="dist-track">{"".join(segs)}</div>'
            f"</div>"
        )

    return (
        '<div class="dist-box">'
        + _row("景气精选池 L2 分布", dist.get("pool") or [])
        + _row("动量2号点火区 L2 分布", dist.get("momentum") or [])
        + _row("景气×动量交集 L2 分布", dist.get("picks") or [])
        + "</div>"
    )


def _render_module2(mod2: Mapping[str, Any]) -> str:
    if not mod2.get("available"):
        return f"""
<section id="module-2" class="card degraded-card">
  <div class="section-kicker">模块 2 · 景气精选池 × 动量2号</div>
  <h2>模块暂不可用（目标周门控未通过）</h2>
  <p class="degraded-reason">{_esc(mod2.get("reason") or "缺少周度景气或动量数据")}</p>
</section>
"""

    if mod2.get("diff_available"):
        added = mod2.get("pool_added") or []
        removed = mod2.get("pool_removed") or []
        prev_lbl = _esc(mod2.get("prev_pool_as_of") or "上周")
        add_html = ", ".join(f'<span class="sym-add">+{_esc(s)}</span>' for s in added) or '<span class="muted">无</span>'
        rem_html = ", ".join(f'<span class="sym-rem">-{_esc(s)}</span>' for s in removed) or '<span class="muted">无</span>'
        diff_html = (
            f'<div class="info-strip">'
            f'<strong>本周景气池进出（对比 {prev_lbl}）：</strong>'
            f'新进（{len(added)}）：{add_html} &nbsp;|&nbsp; 移出（{len(removed)}）：{rem_html}'
            f"</div>"
        )
    else:
        diff_html = (
            '<div class="info-strip warn-strip">'
            '<strong>本周景气池进出：</strong>缺少上周 ledger 成员基线，本周标记为「无法比较」（不伪装为无变化）。'
            "</div>"
        )

    if mod2.get("reconcile_available"):
        rec = mod2.get("reconcile_summary") or {}
        mm = rec.get("mismatch_symbols") or []
        uv = rec.get("unverified_symbols") or []
        qf = rec.get("quality_flagged") or {}
        cls = "danger-strip" if mm else ("warn-strip" if (uv or qf) else "ok-strip")
        extras = []
        if mm:
            extras.append(f'偏差：{", ".join(_esc(s) for s in mm)}')
        if uv:
            extras.append(f'待核：{", ".join(_esc(s) for s in uv)}')
        if qf:
            q_parts = [f'{_esc(tag)}: {", ".join(_esc(s) for s in syms)}' for tag, syms in qf.items()]
            extras.append(f'财报质量标记：{"；".join(q_parts)}')
        extra_txt = (" · " + " · ".join(extras)) if extras else ""
        rec_html = (
            f'<div class="info-strip {cls}">'
            f'<strong>SEC 财报核对：</strong>已核实 {int(rec.get("verified_count") or 0)} · '
            f'偏差 {int(rec.get("mismatch_count") or 0)} · 待核 {int(rec.get("unverified_count") or 0)}{extra_txt}'
            f"</div>"
        )
    else:
        rec_html = '<div class="info-strip"><strong>SEC 财报核对：</strong>本周未同步 reconcile 文件（跳过核对标牌）。</div>'

    sec_badge_map = {
        "verified": '<span class="badge b-ok">SEC核实</span>',
        "mismatch": '<span class="badge b-danger">SEC偏差</span>',
        "unverified": '<span class="badge b-warn">SEC待核</span>',
    }
    pool_rows_html = []
    for m in mod2.get("pool_members") or []:
        badges = []
        if m.get("grade"):
            badges.append(f'<span class="badge b-pool">{_esc(m.get("grade"))}</span>')
        if m.get("is_new"):
            badges.append('<span class="badge b-new">新进</span>')
        if m.get("in_intersection"):
            badges.append('<span class="badge b-pick">交集</span>')
        sb = sec_badge_map.get(str(m.get("sec_status") or ""))
        if sb:
            badges.append(sb)
        for qtag in m.get("quality") or []:
            badges.append(f'<span class="badge b-warn">{_esc(qtag)}</span>')
        ret_cell = (
            '<span class="badge b-warn">拆股隔离</span>'
            if m.get("split_suspect")
            else f'<span class="{_ret_cls(m.get("ret_1w_pct"))}">{_esc(_fmt_pct(m.get("ret_1w_pct"), digits=1))}</span>'
        )
        pool_rows_html.append(
            f"<tr>"
            f'<td class="num">#{_esc(m.get("pool_rank"))}</td>'
            f'<td class="sym">{_esc(m.get("symbol"))} {"".join(badges)}</td>'
            f'<td>{_l2_pill(m.get("l2_short"), m.get("l1_color"))}</td>'
            f'<td class="num">{_esc(_fmt_num(m.get("score"), digits=1))}</td>'
            f'<td class="num">{ret_cell}</td>'
            f"</tr>"
        )

    cut = int(mod2.get("cut") if mod2.get("cut") is not None else 0)
    mom_rows_html = []
    divider_inserted = False
    if cut == 0:
        mom_rows_html.append(
            '<tr class="cut-row"><td colspan="6">── 本周点火切点 cut = 0（无新增点火名额，仅锁仓续持）──</td></tr>'
        )
        divider_inserted = True
    for r in mod2.get("momentum_board") or []:
        rk = int(r.get("mom_rank") or 0)
        if not divider_inserted and rk > cut:
            mom_rows_html.append(
                f'<tr class="cut-row"><td colspan="6">── 点火切点 cut = {cut}（以上为点火区，以下为观察区）──</td></tr>'
            )
            divider_inserted = True
        tags = []
        if r.get("in_pool"):
            tags.append('<span class="badge b-pool">★景气池</span>')
        if r.get("in_intersection"):
            tags.append('<span class="badge b-pick">精选</span>')
        ret_cell = (
            '<span class="badge b-warn">拆股隔离</span>'
            if r.get("split_suspect")
            else f'<span class="{_ret_cls(r.get("ret_1w_pct"))}">{_esc(_fmt_pct(r.get("ret_1w_pct"), digits=1))}</span>'
        )
        mom_rows_html.append(
            f'<tr class="{"in-cut" if r.get("within_cut") else "out-cut"}">'
            f'<td class="num">#{rk}</td>'
            f'<td class="sym">{_esc(r.get("symbol"))} {"".join(tags)}</td>'
            f'<td>{_l2_pill(r.get("l2_short"), r.get("l1_color"))}</td>'
            f'<td class="num">{_esc(_fmt_num(r.get("score"), digits=1))}</td>'
            f'<td class="num">{_esc(_fmt_pct(r.get("return_14w_pct"), digits=0))}</td>'
            f'<td class="num">{ret_cell}</td>'
            f"</tr>"
        )

    def _pick_pills(rows: Sequence[Mapping[str, Any]], kind: str) -> str:
        if not rows:
            return '<span class="muted">本周无</span>'
        out = []
        for p in rows:
            if kind == "new":
                rk = f'#{p["rank"]}' if p.get("rank") is not None else "—"
                meta = f'{rk} · 14w {_fmt_pct(p.get("return_14w_pct"), digits=0)}'
            elif kind == "locked":
                rk = f'#{p["rank"]}' if p.get("rank") is not None else "非前排"
                meta = f'连{p.get("streak_weeks")}周 · {rk}'
            else:
                meta = f'{p.get("reason_label") or p.get("reason")} · 原连{p.get("streak_weeks")}周'
            out.append(
                f'<div class="pick-pill pick-{kind}">'
                f'<strong>{_esc(p.get("symbol"))}</strong> '
                f'{_l2_pill(p.get("l2_short"), p.get("l1_color"))} '
                f'<span class="pick-meta">{_esc(meta)}</span>'
                f"</div>"
            )
        return "".join(out)

    unscored = mod2.get("unscored_pool") or []
    unscored_html = (
        "".join(
            f'<span class="badge b-warn">{_esc(u["symbol"])}（{_esc(u["reason_label"])}）</span>'
            for u in unscored
        )
        if unscored
        else '<span class="muted">无（全部景气池成员均完成动量评分）</span>'
    )

    return f"""
<section id="module-2" class="card">
  <div class="sec-head">
    <div class="sec-title-wrap">
      <span class="sec-num">2</span>
      <div>
        <h2>F2 景气池（{int(mod2.get("pool_count") or 0)} 只）× 动量2号（cut={cut} · 上限 {int(mod2.get("max_holdings") or 10)} 只）</h2>
        <p class="sub">景气日期 {_esc(mod2.get("pool_as_of"))} · 价格截至 {_esc(mod2.get("price_date"))} · 评分口径 {_esc(mod2.get("scoring"))}</p>
      </div>
    </div>
  </div>
  {diff_html}
  {rec_html}
  {_render_l2_dist_bars(mod2.get("l2_distribution") or {})}
  <div class="two-col">
    <div class="sub-card">
      <h3>景气精选池（按景气排名）</h3>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>排名</th><th>代码</th><th>L2 桶</th><th>景气分</th><th>本周涨跌</th></tr></thead>
          <tbody>{"".join(pool_rows_html)}</tbody>
        </table>
      </div>
    </div>
    <div class="sub-card">
      <h3>动量2号 14 周 Top 榜（切点 cut = {cut}）</h3>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>名次</th><th>代码</th><th>L2 桶</th><th>动量分</th><th>14周涨</th><th>本周涨跌</th></tr></thead>
          <tbody>{"".join(mom_rows_html)}</tbody>
        </table>
      </div>
    </div>
  </div>
  <div class="intersection-card">
    <h3>景气 × 动量2号 交集精选与退出</h3>
    <div class="pick-grid">
      <div class="pick-col"><div class="pick-title">新进点火（{len(mod2.get("new_picks") or [])}）</div><div class="pick-list">{_pick_pills(mod2.get("new_picks") or [], "new")}</div></div>
      <div class="pick-col"><div class="pick-title">锁仓续持（{len(mod2.get("locked_picks") or [])}）</div><div class="pick-list">{_pick_pills(mod2.get("locked_picks") or [], "locked")}</div></div>
      <div class="pick-col"><div class="pick-title">本周退出（{len(mod2.get("exited_picks") or [])}）</div><div class="pick-list">{_pick_pills(mod2.get("exited_picks") or [], "exit")}</div></div>
    </div>
    <div class="unscored-bar"><strong>未评分景气池成员（{len(unscored)}）：</strong>{unscored_html}</div>
  </div>
</section>
"""


# ── Module 3: Dynamic-Basket Crowding + CoMo_20 & Lossless Compact Encoding ──


def _compact_m3_payload(mod3: Mapping[str, Any]) -> dict[str, Any]:
    if not mod3.get("available"):
        return {"available": False, "charts_available": False, "shared_dates": [], "st_map": {}, "baskets": []}

    raw_baskets = list(mod3.get("baskets") or [])
    # Find most frequent non-empty date axis for lossless deduplication
    axis_counts: Counter[tuple[str, ...]] = Counter()
    for b in raw_baskets:
        ser = b.get("series")
        if isinstance(ser, Mapping) and ser.get("d"):
            axis_counts[tuple(str(x) for x in ser["d"])] += 1
    shared_tuple: tuple[str, ...] = axis_counts.most_common(1)[0][0] if axis_counts else ()
    shared_dates = list(shared_tuple)

    # Collision-free lossless single-char state encoder (handles arbitrary unknown state codes)
    state_to_code: dict[str, str] = {}
    code_to_state: dict[str, str] = {}
    used_codes: set[str] = set()

    def _encode_state(st_val: Any) -> str:
        st_s = "" if st_val is None else str(st_val)
        existing = state_to_code.get(st_s)
        if existing is not None:
            return existing
        pref = _DEFAULT_STATE_CODES.get(st_s)
        if pref and pref not in used_codes:
            ch = pref
        else:
            ch = next(c for c in _FALLBACK_CODE_POOL if c not in used_codes)
        used_codes.add(ch)
        state_to_code[st_s] = ch
        code_to_state[ch] = st_s
        return ch

    compact_baskets: list[dict[str, Any]] = []
    for b in raw_baskets:
        da = b.get("dual_action") or {}
        adm = b.get("admission") or {}
        const_compact = [
            [str(c.get("symbol") or ""), c.get("rebalance_weight_pct")]
            for c in (b.get("constituents_top") or [])[:12]
        ]
        ser = b.get("series")
        compact_ser: dict[str, Any] | None = None
        if isinstance(ser, Mapping) and ser.get("d"):
            d_tuple = tuple(str(x) for x in ser["d"])
            compact_ser = {}
            if d_tuple != shared_tuple:
                compact_ser["d"] = list(d_tuple)
            compact_ser["c"] = _encode_delta_fp(ser.get("c") or [], 100)
            compact_ser["s_como"] = _encode_delta_fp(ser.get("s_como") or [], 100)
            compact_ser["nav_full"] = _encode_delta_fp(ser.get("nav_full") or [], 100)
            compact_ser["st"] = "".join(_encode_state(v) for v in (ser.get("st") or []))

        compact_baskets.append({
            "code": str(b.get("code") or ""),
            "name": str(b.get("name") or ""),
            "partition": str(b.get("partition") or ""),
            "state_label": str(b.get("state_label") or ""),
            "crowding": _round_opt(b.get("crowding"), 2),
            "s_como": _round_opt(b.get("s_como"), 2),
            "crowd_4d_hi": _round_opt(b.get("crowd_4d_hi"), 2),
            "dd60_pct": _round_opt(b.get("dd60_pct"), 1),
            "d_vol": _round_opt(b.get("d_vol"), 2),
            "dual_action": {"label": da.get("label") or "常态", "tier": da.get("tier") or "normal"},
            "admission": {"status": adm.get("status") or "—"},
            "constituents_top": const_compact,
            "series": compact_ser,
        })

    return {
        "available": True,
        "charts_available": bool(mod3.get("charts_available")),
        "series_enc": "delta_fp",
        "shared_dates": shared_dates,
        "st_map": code_to_state,
        "baskets": compact_baskets,
    }


def _render_module3(mod3: Mapping[str, Any]) -> str:
    if not mod3.get("available"):
        return f"""
<section id="module-3" class="card degraded-card">
  <div class="section-kicker">模块 3 · 主题拥挤度 × CoMo_20</div>
  <h2>模块暂不可用（目标周门控未通过）</h2>
  <p class="degraded-reason">{_esc(mod3.get("reason") or "缺少拥挤度周报缓存")}</p>
</section>
"""

    baskets = mod3.get("baskets") or []
    total_cnt = len(baskets)
    main_cnt = sum(1 for b in baskets if b.get("partition") == "MAIN_20")
    bench_cnt = sum(1 for b in baskets if b.get("partition") == "BENCHMARK_7")

    tc = mod3.get("tier_counts") or {}
    sigs = mod3.get("triggered_signals") or []
    mchanges = mod3.get("member_changes") or {}
    stale_m = mod3.get("stale_members") or []
    charts_ok = bool(mod3.get("charts_available"))

    watch_cnt = int(tc.get("warn") or 0) + int(tc.get("watch") or 0)
    na_cnt = int(tc.get("na") or 0)
    na_pill = f'<div class="tier-pill t-na">抱团样本不足 <strong>{na_cnt}</strong></div>' if na_cnt > 0 else ""
    banner = (
        '<div class="tier-banner">'
        f'<div class="tier-pill t-danger">红灯+高抱团 <strong>{int(tc.get("danger") or 0)}</strong></div>'
        f'<div class="tier-pill t-opps">E7 S级错杀 <strong>{int(tc.get("opportunity_s") or 0)}</strong></div>'
        f'<div class="tier-pill t-oppa">E7 A级分化 <strong>{int(tc.get("opportunity_a") or 0)}</strong></div>'
        f'<div class="tier-pill t-watch">升温/观察 <strong>{watch_cnt}</strong></div>'
        f'<div class="tier-pill t-norm">常态 <strong>{int(tc.get("normal") or 0)}</strong></div>'
        f"{na_pill}"
        "</div>"
    )

    notes = []
    if sigs:
        sig_items = " · ".join(
            f'{_esc(s["name"])}（{_esc(s["cls_label"])}，{s.get("n_hit_days")}日）' for s in sigs[:8]
        )
        notes.append(f'<div class="info-strip warn-strip"><strong>本周触发信号（{len(sigs)}）：</strong>{sig_items}</div>')
    else:
        notes.append(f'<div class="info-strip ok-strip"><strong>本周触发信号：</strong>{total_cnt} 组无重点告警信号。</div>')
    if mchanges:
        mc_items = " · ".join(
            f'{_esc(k)}（+{len(v.get("added") or [])}/-{len(v.get("removed") or [])}）'
            for k, v in list(mchanges.items())[:8]
        )
        notes.append(f'<div class="info-strip"><strong>本周成员变动：</strong>{mc_items}</div>')
    if stale_m:
        st_items = "、".join(f'{_esc(m.get("symbol"))}({_esc(m.get("last_date") or "无行情")})' for m in stale_m[:6])
        notes.append(f'<div class="info-strip warn-strip"><strong>行情停更成员（{len(stale_m)}）：</strong>{st_items}</div>')

    chart_body = (
        """
  <div id="m3-chart-panel" class="chart-panel">
    <div class="chart-head">
      <div>
        <h3 id="m3-chart-title">点击上方任一篮子查看双轨走势</h3>
        <div id="m3-chart-sub" class="muted">拥挤度 0–10 蓝线 · CoMo_20 紫线 · 篮子净值灰线 · 警戒带 6.5 / 8.0</div>
      </div>
      <div class="chart-controls">
        <label class="chk-lbl"><input type="checkbox" id="m3-toggle-como" checked> CoMo_20 紫线</label>
        <label class="chk-lbl"><input type="checkbox" id="m3-toggle-nav" checked> 篮子净值灰线</label>
        <div class="seg">
          <button type="button" id="m3-win-1y" class="seg-btn">1Y</button>
          <button type="button" id="m3-win-2y" class="seg-btn active">2Y</button>
        </div>
      </div>
    </div>
    <div class="chart-stage">
      <svg id="m3-chart-svg" class="chart-svg" viewBox="0 0 920 300" preserveAspectRatio="xMidYMid meet"></svg>
      <div id="m3-tooltip" class="chart-tooltip" style="display:none"></div>
    </div>
    <div id="m3-constituents" class="const-row"></div>
  </div>
"""
        if charts_ok
        else f'<div id="m3-chart-panel" class="info-strip">当前未同步 <code>series_2y.json</code>，已降级仅展示 {total_cnt} 组双轨看板表。</div>'
    )

    return f"""
<section id="module-3" class="card">
  <div class="sec-head">
    <div class="sec-title-wrap">
      <span class="sec-num">3</span>
      <div>
        <h2>{total_cnt} 组双轨行动分级与 2 年互动走势（截至 {_esc(mod3.get("as_of"))}）</h2>
        <p class="sub">点击任一篮子行即时切换下方走势图；<code>d_vol</code> 列严格为「交易量得分」</p>
      </div>
    </div>
    <div class="seg">
      <button type="button" id="btn-m3-main" class="seg-btn active">核心 {main_cnt} 桶</button>
      <button type="button" id="btn-m3-bench" class="seg-btn">原 {bench_cnt} 基准</button>
      <button type="button" id="btn-m3-all" class="seg-btn">全部 {total_cnt} 组</button>
    </div>
  </div>
  {banner}
  {"".join(notes)}
  <div class="table-wrap">
    <table id="m3-basket-table" class="data-table m3-table">
      <thead>
        <tr>
          <th>主题篮子</th>
          <th>状态</th>
          <th>双轨行动</th>
          <th>拥挤度</th>
          <th>CoMo_20</th>
          <th>高位四维综合分</th>
          <th>60日回撤</th>
          <th>交易量得分</th>
          <th>季度准入</th>
        </tr>
      </thead>
      <tbody id="m3-tbody"></tbody>
    </table>
  </div>
  {chart_body}
</section>
"""


def _serialize_multiline_bundle(as_of: str, m1: Mapping[str, Any], m3: Mapping[str, Any]) -> str:
    """Emit valid JSON with per-basket newlines so no single line triggers editor degradation."""
    def _arr_lines(items: Sequence[Any]) -> str:
        if not items:
            return "[]"
        return "[\n" + ",\n".join(_safe_json(it) for it in items) + "\n]"

    m1_json = (
        '{"spy_ret_1w_pct":' + _safe_json(m1.get("spy_ret_1w_pct"))
        + ',\n"l2":' + _arr_lines(m1.get("l2") or [])
        + ',\n"cross":' + _arr_lines(m1.get("cross") or [])
        + "}"
    )
    m3_json = (
        '{"available":' + _safe_json(bool(m3.get("available")))
        + ',"charts_available":' + _safe_json(bool(m3.get("charts_available")))
        + ',"series_enc":' + _safe_json(m3.get("series_enc") or "delta_fp")
        + ',\n"shared_dates":' + _safe_json(m3.get("shared_dates") or [])
        + ',\n"st_map":' + _safe_json(m3.get("st_map") or {})
        + ',\n"baskets":' + _arr_lines(m3.get("baskets") or [])
        + "}"
    )
    return '{\n"as_of":' + _safe_json(as_of) + ',\n"m1":' + m1_json + ',\n"m3":' + m3_json + "\n}"


_US_CSS = """
:root {
  --bg: #FAF9F6;
  --surface: #FFFFFF;
  --ink: #1C1F24;
  --muted: #64748B;
  --line: #E7E5E0;
  --border: #E5E7EB;
  --pos: #15803D;
  --neg: #DC2626;
  --accent: #1D4ED8;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Segoe UI", sans-serif;
  font-size: 14px;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
.hidden { display: none !important; }
.page { max-width: 1320px; margin: 0 auto; padding: 20px 20px 56px; }
.topbar {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px;
  border-bottom: 2px solid var(--ink); padding-bottom: 14px; margin-bottom: 16px;
}
.brand { font-size: 12px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
.topbar h1 { margin: 4px 0 0; font-size: 25px; font-weight: 800; letter-spacing: -0.02em; }
.meta-pills { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; color: var(--muted); }
.meta-pill { background: var(--surface); border: 1px solid var(--line); border-radius: 999px; padding: 4px 10px; }
.macro-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.macro-tile { background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 12px 14px; }
.macro-head { display: flex; justify-content: space-between; align-items: baseline; }
.macro-sym { font-weight: 800; font-size: 15px; }
.macro-lbl { font-size: 12px; color: var(--muted); }
.macro-ret { font-size: 22px; font-weight: 800; margin-top: 4px; font-variant-numeric: tabular-nums; }
.macro-sub { font-size: 11px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.card {
  background: var(--surface); border: 1px solid var(--line); border-radius: 12px;
  padding: 20px 22px; margin-bottom: 20px; box-shadow: 0 1px 2px rgba(15,23,42,0.03);
}
.ai-card { border-left: 4px solid var(--accent); background: #F8FAFC; }
.ai-headline { margin: 4px 0 8px; font-size: 19px; }
.ai-summary { margin: 0 0 8px; font-size: 14px; }
.ai-bullets { margin: 0; padding-left: 18px; font-size: 14px; }
.ai-bullets li { margin-bottom: 4px; }
.ai-risk { margin-top: 10px; padding-top: 8px; border-top: 1px dashed var(--line); font-size: 13px; color: #7C2D12; }
.degraded-card { border-left: 4px solid #D97706; background: #FFFBEB; }
.degraded-reason { color: #92400E; font-size: 14px; margin: 6px 0 0; }
.section-kicker { font-size: 11px; font-weight: 700; letter-spacing: 0.06em; color: var(--accent); text-transform: uppercase; }
.sec-title-wrap { display: flex; align-items: flex-start; gap: 10px; }
.sec-num {
  width: 24px; height: 24px; border-radius: 50%; background: #0F172A; color: #FFF;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 12.5px; font-weight: 700; flex-shrink: 0; margin-top: 2px;
}
h2 { margin: 0 0 2px; font-size: 19px; font-weight: 800; letter-spacing: -0.01em; }
h3 { margin: 0 0 8px; font-size: 14.5px; font-weight: 700; color: #0F172A; }
.sub { margin: 0; color: var(--muted); font-size: 12.5px; }
.sec-head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
.pane-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.seg { display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; background: #F8FAFC; }
.seg-btn {
  border: none; background: transparent; padding: 6px 10px; font-size: 12px; cursor: pointer;
  color: var(--muted); font-weight: 600; white-space: nowrap;
}
.seg-btn.active { background: #0F172A; color: #FFF; }
.chk-wrap { font-size: 12px; color: var(--ink); display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
.search-inp { border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; font-size: 12.5px; width: 170px; background: #FFF; }
.summary-strip {
  display: flex; flex-wrap: wrap; gap: 8px 20px; padding: 9px 12px;
  background: #F8FAFC; border: 1px solid var(--line); border-radius: 10px; margin-bottom: 12px;
}
.strip-lbl { font-size: 12px; font-weight: 700; color: var(--muted); margin-right: 6px; }
.mini-chip {
  border: 1px solid var(--line); background: #FFF; border-radius: 999px;
  padding: 2px 9px; margin: 2px 4px 2px 0; font-size: 12px; cursor: pointer; font-weight: 600;
}
.mini-chip.pos { color: #15803D; border-color: #BBF7D0; background: #F0FDF4; }
.mini-chip.neg { color: #B91C1C; border-color: #FECACA; background: #FEF2F2; }

/* Module 1: Full-width Bubble Map + Matrix + Quadrant + Detail */
.bubble-stage { border: 1px solid var(--line); border-radius: 12px; background: #FCFCFA; padding: 10px 12px; }
.bubble-svg { width: 100%; height: auto; display: block; }
.view-mob { display: none; }
@media (max-width: 720px) { .view-desk { display: none !important; } .view-mob { display: block; } }
.b-node { cursor: pointer; transition: opacity 0.14s ease; }
.b-node.dimmed { opacity: 0.18; }
.b-node:hover .b-fill { filter: brightness(0.95); }
.q-node { cursor: pointer; transition: opacity 0.14s ease; }
.q-node.dimmed { opacity: 0.18; }
.legend-bar { display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; margin-top: 8px; padding-top: 8px; border-top: 1px solid #F1F5F9; font-size: 11.5px; color: var(--muted); }
.lg-item { display: inline-flex; align-items: center; gap: 4px; }
.sw { width: 11px; height: 11px; border-radius: 3px; display: inline-block; }
.dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.dot.ring-gray { background: transparent; border: 1.5px solid #94A3B8; }
.dot.ring-amber { background: transparent; border: 2.5px solid #D97706; }

.matrix-stage { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }
.m-group { border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; background: #FCFCFA; }
.m-ghead { font-size: 13px; font-weight: 700; padding-left: 8px; border-left: 3px solid #475569; margin-bottom: 8px; }
.m-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr)); gap: 6px; }
.m-tile {
  border: none; border-radius: 8px; padding: 7px 6px; cursor: pointer;
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 1px;
  font-family: inherit; transition: transform 0.1s ease;
}
.m-tile:hover { transform: translateY(-1px); }
.mt-name { font-size: 12px; font-weight: 700; }
.mt-pct { font-size: 11.5px; font-weight: 600; font-variant-numeric: tabular-nums; }
.mt-sub { font-size: 10px; opacity: 0.85; }

.mod1-bottom { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 1.15fr); gap: 16px; margin-top: 14px; align-items: start; }
@media (max-width: 920px) { .mod1-bottom { grid-template-columns: 1fr; } }
.quad-pane, .detail-pane { border: 1px solid var(--line); border-radius: 12px; background: #FFF; padding: 14px; }
.detail-pane { max-height: 410px; overflow-y: auto; }
.empty-detail { color: var(--muted); padding: 48px 16px; text-align: center; font-size: 13px; }

#hover-tip {
  position: fixed; z-index: 60; pointer-events: none; display: none;
  background: rgba(15, 23, 42, 0.95); color: #F8FAFC; border-radius: 8px;
  padding: 8px 11px; font-size: 12px; line-height: 1.45; max-width: 260px;
  box-shadow: 0 8px 20px rgba(15,23,42,0.22);
}

/* Module 2 & Module 3 */
.info-strip { padding: 9px 12px; border-radius: 8px; background: #F8FAFC; border: 1px solid var(--line); font-size: 13px; margin-bottom: 10px; }
.warn-strip { background: #FFFBEB; border-color: #FDE68A; color: #92400E; }
.danger-strip { background: #FEF2F2; border-color: #FECACA; color: #991B1B; }
.ok-strip { background: #F0FDF4; border-color: #BBF7D0; color: #166534; }
.sym-add { color: var(--pos); font-weight: 700; }
.sym-rem { color: var(--neg); font-weight: 700; }
.dist-box { margin-bottom: 14px; display: flex; flex-direction: column; gap: 8px; }
.dist-row { font-size: 12px; }
.dist-top { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 6px; margin-bottom: 4px; }
.dist-title { font-weight: 700; }
.dist-leg { display: flex; flex-wrap: wrap; gap: 8px; color: var(--muted); }
.dist-tag i { display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 4px; }
.dist-track { display: flex; height: 8px; border-radius: 999px; overflow: hidden; background: #E2E8F0; }
.two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin-bottom: 14px; }
.sub-card { border: 1px solid var(--line); border-radius: 10px; padding: 12px; background: #FCFCFA; }
.table-wrap, .tbl-wrap { overflow-x: auto; }
.data-table, .detail-pane table { width: 100%; border-collapse: collapse; font-size: 12.5px; font-variant-numeric: tabular-nums; }
.data-table th, .data-table td, .detail-pane th, .detail-pane td { padding: 7px 8px; border-bottom: 1px solid #EEF2F7; text-align: left; white-space: nowrap; }
.data-table th, .detail-pane th { font-size: 11.5px; color: var(--muted); font-weight: 700; background: #F8FAFC; position: sticky; top: 0; }
.num { text-align: right !important; font-variant-numeric: tabular-nums; }
.data-table td.sym { font-weight: 700; }
.cut-row td { text-align: center; font-size: 11.5px; font-weight: 700; color: #9A3412; background: #FFF7ED; }
.out-cut { opacity: 0.72; }
.m3-table tbody tr { cursor: pointer; }
.m3-table tbody tr:hover { background: #F1F5F9; }
.m3-table tbody tr.active-row { background: #EFF6FF; }
.l2-pill {
  display: inline-block; padding: 1px 6px; border-radius: 4px; border: 1px solid var(--line);
  border-left: 3px solid #64748B; background: var(--surface); font-size: 11px; color: #334155;
}
.badge { display: inline-block; padding: 1px 6px; border-radius: 999px; font-size: 11px; font-weight: 700; margin-left: 3px; }
.b-ok { background: #DCFCE7; color: #166534; }
.b-warn { background: #FEF3C7; color: #92400E; }
.b-danger { background: #FEE2E2; color: #991B1B; }
.b-new { background: #DBEAFE; color: #1E40AF; }
.b-pick { background: #EDE9FE; color: #5B21B6; }
.b-pool { background: #FEF9C3; color: #854D0E; }
.b-neutral { background: #F1F5F9; color: #334155; }
.pos { color: var(--pos); font-weight: 700; }
.neg { color: var(--neg); font-weight: 700; }
.muted { color: var(--muted); }
.intersection-card { border: 1px solid #DDD6FE; background: #FAF5FF; border-radius: 12px; padding: 14px; }
.pick-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.pick-title { font-size: 12px; font-weight: 800; color: #4C1D95; margin-bottom: 6px; }
.pick-list { display: flex; flex-direction: column; gap: 6px; }
.pick-pill { background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 6px 8px; font-size: 12px; }
.pick-meta { color: var(--muted); font-size: 11.5px; }
.unscored-bar { margin-top: 10px; padding-top: 8px; border-top: 1px dashed #DDD6FE; font-size: 12px; }
.tier-banner { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.tier-pill { padding: 6px 12px; border-radius: 10px; font-size: 12.5px; border: 1px solid var(--line); background: #F8FAFC; }
.t-danger { background: #FEF2F2; border-color: #FECACA; color: #991B1B; }
.t-opps { background: #ECFDF5; border-color: #A7F3D0; color: #065F46; }
.t-oppa { background: #EFF6FF; border-color: #BFDBFE; color: #1E40AF; }
.t-watch { background: #FFFBEB; border-color: #FDE68A; color: #92400E; }
.t-na { background: #F1F5F9; border-color: #CBD5E1; color: #475569; }
.chart-panel { margin-top: 16px; border: 1px solid var(--line); border-radius: 12px; padding: 14px; background: #FCFCFA; }
.chart-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; }
.chart-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 12px; }
.chk-lbl { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
.chart-stage { position: relative; }
.chart-svg { width: 100%; height: auto; display: block; background: var(--surface); border: 1px solid var(--line); border-radius: 8px; }
.chart-tooltip {
  position: absolute; top: 10px; right: 12px; background: rgba(255,255,255,0.96);
  border: 1px solid #CBD5E1; border-radius: 8px; padding: 8px 10px; font-size: 12px;
  pointer-events: none; box-shadow: 0 4px 10px rgba(15,23,42,0.08);
}
.const-row { margin-top: 10px; display: flex; flex-wrap: wrap; gap: 6px; font-size: 12px; }
.const-pill { background: var(--surface); border: 1px solid var(--line); border-radius: 999px; padding: 2px 9px; }
@media (max-width: 860px) {
  .macro-strip, .two-col, .pick-grid { grid-template-columns: 1fr; }
}
"""


_US_JS = r"""
const WEEKLY_BUNDLE = JSON.parse(document.getElementById("weekly-us-data").textContent);
const M1_DATA = WEEKLY_BUNDLE.m1 || {};
const BUCKET_MAP = {};
function _decodeBucket(raw) {
  return {
    basket_id: raw.id,
    label_zh: raw.lbl,
    short_zh: raw.sh,
    parent_l1: raw.l1,
    member_count: raw.mc,
    up_cnt: raw.up,
    dn_cnt: raw.dn,
    avg_ret_1w_pct: raw.eq,
    dv_ret_1w_pct: raw.dv,
    weekly_dv_usd: raw.vol,
    crowd_covered: Boolean(raw.cc),
    crowding: raw.cr != null ? raw.cr : null,
    s_como: raw.co != null ? raw.co : null,
    crowd_state_label: raw.cs || null,
    members: (raw.m || []).map(function(row) {
      return { symbol: row[0], close: row[1], ret_1w_pct: row[2], weekly_dv_usd: row[3], split_suspect: Boolean(row[4]) };
    })
  };
}
(M1_DATA.l2 || []).forEach(function(r) { const b = _decodeBucket(r); BUCKET_MAP[b.basket_id] = b; });
(M1_DATA.cross || []).forEach(function(r) { const b = _decodeBucket(r); BUCKET_MAP[b.basket_id] = b; });

let currentView = "bubble";
let currentTier = "l2";
let currentColorMode = "eq";
let selectedId = null;

function escHtml(s) {
  return String(s == null ? "—" : s).replace(/[&<>"']/g, function(c) {
    return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];
  });
}
function fmtDv(v) {
  if (!v || v <= 0) return "—";
  if (v >= 1e9) return "$" + (v / 1e9).toFixed(2) + "B";
  if (v >= 1e6) return "$" + (v / 1e6).toFixed(1) + "M";
  return "$" + (v / 1e3).toFixed(0) + "K";
}
function fmtPct(v, d) {
  if (v == null || !isFinite(v)) return "—";
  return (v > 0 ? "+" : "") + Number(v).toFixed(d === undefined ? 2 : d) + "%";
}
function getBucketPct(b) {
  if (!b) return null;
  if (currentColorMode === "dv") return b.dv_ret_1w_pct;
  if (currentColorMode === "spy") {
    const spy = M1_DATA.spy_ret_1w_pct;
    return (b.dv_ret_1w_pct != null && spy != null) ? (b.dv_ret_1w_pct - spy) : b.dv_ret_1w_pct;
  }
  return b.avg_ret_1w_pct;
}
function colorForPct(pct) {
  if (pct == null || !isFinite(pct)) return ["#E5E7EB", "#1C1F24"];
  if (pct <= -2.5) return ["#B91C1C", "#FFFFFF"];
  if (pct <= -1.5) return ["#DC2626", "#FFFFFF"];
  if (pct <= -0.75) return ["#F87171", "#1C1F24"];
  if (pct <= -0.25) return ["#FECACA", "#1C1F24"];
  if (pct < 0.25) return ["#E5E7EB", "#1C1F24"];
  if (pct < 0.75) return ["#BBF7D0", "#1C1F24"];
  if (pct < 1.5) return ["#4ADE80", "#1C1F24"];
  if (pct < 2.5) return ["#16A34A", "#1C1F24"];
  return ["#166534", "#FFFFFF"];
}

function setView(v) {
  currentView = v;
  document.getElementById("btn-view-bubble").classList.toggle("active", v === "bubble");
  document.getElementById("btn-view-matrix").classList.toggle("active", v === "matrix");
  document.getElementById("bubble-wrap").classList.toggle("hidden", v !== "bubble");
  document.getElementById("matrix-wrap").classList.toggle("hidden", v !== "matrix");
}
function setTier(t) {
  currentTier = t;
  document.getElementById("btn-l2").classList.toggle("active", t === "l2");
  document.getElementById("btn-cross").classList.toggle("active", t === "cross");
  document.querySelectorAll(".tier-l2").forEach(function(el) { el.classList.toggle("hidden", t !== "l2"); });
  document.querySelectorAll(".tier-cross").forEach(function(el) { el.classList.toggle("hidden", t !== "cross"); });
  applyFilter();
}
function setColorMode(mode) {
  currentColorMode = mode;
  ["eq", "dv", "spy"].forEach(function(m) {
    document.getElementById("btn-" + m).classList.toggle("active", m === mode);
  });
  document.querySelectorAll(".b-node").forEach(function(g) {
    const b = BUCKET_MAP[g.dataset.bid];
    if (!b) return;
    const pct = getBucketPct(b);
    const pair = colorForPct(pct);
    const circ = g.querySelector(".b-fill");
    if (circ) circ.setAttribute("fill", pair[0]);
    g.querySelectorAll(".b-txt").forEach(function(t) { t.setAttribute("fill", pair[1]); });
    const pctEl = g.querySelector(".b-txt-pct");
    if (pctEl) pctEl.textContent = fmtPct(pct, 2);
  });
  document.querySelectorAll(".q-node").forEach(function(g) {
    const b = BUCKET_MAP[g.dataset.bid];
    if (!b) return;
    const dot = g.querySelector(".q-dot");
    if (dot) dot.setAttribute("fill", colorForPct(getBucketPct(b))[0]);
  });
  document.querySelectorAll(".m-tile").forEach(function(btn) {
    const b = BUCKET_MAP[btn.dataset.bid];
    if (!b) return;
    const pct = getBucketPct(b);
    const pair = colorForPct(pct);
    btn.style.background = pair[0];
    btn.style.color = pair[1];
    const el = btn.querySelector(".mt-pct");
    if (el) el.textContent = fmtPct(pct, 2);
  });
  if (selectedId && BUCKET_MAP[selectedId]) renderDetail(BUCKET_MAP[selectedId]);
}
function applyFilter() {
  const onlyCrowd = document.getElementById("chk-crowd").checked;
  const q = (document.getElementById("search-box").value || "").trim().toLowerCase();
  function matchFn(b) {
    if (!b) return false;
    if (onlyCrowd && !b.crowd_covered) return false;
    if (!q) return true;
    return (b.label_zh || "").toLowerCase().includes(q) ||
      (b.short_zh || "").toLowerCase().includes(q) ||
      (b.basket_id || "").toLowerCase().includes(q) ||
      (b.members || []).some(function(m) { return (m.symbol || "").toLowerCase().includes(q); });
  }
  document.querySelectorAll(".b-node, .q-node").forEach(function(g) {
    g.classList.toggle("dimmed", !matchFn(BUCKET_MAP[g.dataset.bid]));
  });
  document.querySelectorAll(".m-tile").forEach(function(el) {
    el.style.opacity = matchFn(BUCKET_MAP[el.dataset.bid]) ? "1" : "0.18";
  });
}
function selectBucket(bid, forceTier) {
  if (forceTier && forceTier !== currentTier) setTier(forceTier);
  selectedId = bid;
  document.querySelectorAll(".b-sel-ring, .q-sel").forEach(function(r) { r.setAttribute("opacity", "0"); });
  document.querySelectorAll('.b-node[data-bid="' + bid + '"] .b-sel-ring').forEach(function(r) { r.setAttribute("opacity", "1"); });
  document.querySelectorAll('.q-node[data-bid="' + bid + '"] .q-sel').forEach(function(r) { r.setAttribute("opacity", "1"); });
  if (BUCKET_MAP[bid]) renderDetail(BUCKET_MAP[bid]);
}
function renderDetail(b) {
  const pane = document.getElementById("bucket-detail");
  if (!pane) return;
  const pct = getBucketPct(b);
  const modeLbl = currentColorMode === "dv" ? "成交额加权" : (currentColorMode === "spy" ? "相对SPY" : "等权");
  const crowdStr = b.crowd_covered
    ? "周度拥挤度 <strong>" + (b.crowding != null ? b.crowding.toFixed(2) : "—") + "</strong> · CoMo_20 <strong>" +
      (b.s_como != null ? b.s_como.toFixed(2) : "—") + '</strong> · <span class="badge b-neutral">' +
      escHtml(b.crowd_state_label || "已覆盖") + "</span>"
    : '<span class="muted">未纳入周度拥挤度覆盖</span>';
  const rows = (b.members || []).map(function(m) {
    const cls = m.ret_1w_pct > 0 ? "pos" : (m.ret_1w_pct < 0 ? "neg" : "muted");
    const warn = m.split_suspect ? ' <span class="badge b-warn">⚠️拆股隔离</span>' : "";
    return "<tr><td><strong>" + escHtml(m.symbol) + "</strong>" + warn + "</td><td class='num'>" +
      (m.close != null ? m.close.toFixed(2) : "—") + "</td><td class='num " + cls + "'>" +
      fmtPct(m.ret_1w_pct, 2) + "</td><td class='num'>" + fmtDv(m.weekly_dv_usd) + "</td></tr>";
  }).join("");
  pane.innerHTML =
    '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:4px">' +
    '<h3 style="margin:0">' + escHtml(b.label_zh) + '</h3>' +
    '<span class="' + (pct > 0 ? "pos" : (pct < 0 ? "neg" : "muted")) + '" style="font-size:17px;font-weight:800">' +
    fmtPct(pct, 2) + ' <small style="font-size:11px;font-weight:500">(' + modeLbl + ')</small></span></div>' +
    '<div class="sub" style="margin-bottom:8px">' + escHtml(b.parent_l1) + " · 成分 " + b.member_count +
    " 只（涨 " + b.up_cnt + " / 跌 " + b.dn_cnt + "） · 周成交额 " + fmtDv(b.weekly_dv_usd) + "</div>" +
    '<div style="padding:7px 10px;background:#F8FAFC;border:1px solid #E7E5E0;border-radius:8px;font-size:12.2px;margin-bottom:10px">' + crowdStr + "</div>" +
    '<div class="tbl-wrap"><table><thead><tr><th>成分股</th><th class="num">周末收盘</th><th class="num">周涨跌</th><th class="num">周成交额</th></tr></thead>' +
    "<tbody>" + rows + "</tbody></table></div>";
}

const tipEl = document.getElementById("hover-tip");
function showTip(evt, bid) {
  const b = BUCKET_MAP[bid];
  if (!b || !tipEl) return;
  const pct = getBucketPct(b);
  const crowd = b.crowd_covered
    ? "<br>拥挤 " + (b.crowding != null ? b.crowding.toFixed(1) : "—") +
      " · CoMo " + (b.s_como != null ? b.s_como.toFixed(1) : "—") + " (" + escHtml(b.crowd_state_label) + ")"
    : "";
  tipEl.innerHTML = "<strong>" + escHtml(b.label_zh) + "</strong><br>周涨跌 " + fmtPct(pct, 2) +
    " · 周成交额 " + fmtDv(b.weekly_dv_usd) + " · 涨" + b.up_cnt + "/跌" + b.dn_cnt + crowd;
  tipEl.style.display = "block";
  moveTip(evt);
}
function moveTip(evt) {
  if (!tipEl) return;
  const x = Math.min(window.innerWidth - 275, evt.clientX + 14);
  const y = Math.min(window.innerHeight - 100, evt.clientY + 14);
  tipEl.style.left = Math.max(8, x) + "px";
  tipEl.style.top = Math.max(8, y) + "px";
}
function hideTip() { if (tipEl) tipEl.style.display = "none"; }

(function() {
  const wrap = document.getElementById("bubble-wrap");
  if (!wrap) return;
  let hoverBid = null;
  wrap.addEventListener("click", function(ev) {
    const node = ev.target && ev.target.closest ? ev.target.closest(".b-node") : null;
    if (node && node.dataset.bid) selectBucket(node.dataset.bid);
  });
  wrap.addEventListener("mousemove", function(ev) {
    const node = ev.target && ev.target.closest ? ev.target.closest(".b-node") : null;
    const bid = node && node.dataset.bid ? node.dataset.bid : null;
    if (bid) {
      if (bid !== hoverBid) { hoverBid = bid; showTip(ev, bid); }
      else { moveTip(ev); }
    } else if (hoverBid) {
      hoverBid = null; hideTip();
    }
  });
  wrap.addEventListener("mouseleave", function() { hoverBid = null; hideTip(); });
})();

if (M1_DATA.l2 && M1_DATA.l2.length) {
  selectBucket(M1_DATA.l2[0].id);
}

// ── Module 3: Dynamic-Basket Table + Native SVG Interactive Dual-Track Chart ──
(function() {
  const m3 = WEEKLY_BUNDLE.m3 || {};
  const sharedDates = m3.shared_dates || [];
  const stMap = m3.st_map || {};
  const m3Tbody = document.getElementById("m3-tbody");
  const m3Svg = document.getElementById("m3-chart-svg");
  const m3Title = document.getElementById("m3-chart-title");
  const m3Sub = document.getElementById("m3-chart-sub");
  const m3Tooltip = document.getElementById("m3-tooltip");
  const m3Const = document.getElementById("m3-constituents");
  const chkComo = document.getElementById("m3-toggle-como");
  const chkNav = document.getElementById("m3-toggle-nav");
  const btn1y = document.getElementById("m3-win-1y");
  const btn2y = document.getElementById("m3-win-2y");
  const btnMain = document.getElementById("btn-m3-main");
  const btnBench = document.getElementById("btn-m3-bench");
  const btnAll = document.getElementById("btn-m3-all");
  if (!m3.available || !m3Tbody) return;

  function fmtNum(v, d) {
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    return Number(v).toFixed(d === undefined ? 2 : d);
  }
  function decodeStates(stEncoded) {
    if (!stEncoded) return [];
    if (Array.isArray(stEncoded)) return stEncoded;
    return Array.from(String(stEncoded), function(ch) { return stMap[ch] != null ? stMap[ch] : ch; });
  }
  function decodeDelta(arr, scale) {
    if (!arr || !arr.length) return [];
    if (m3.series_enc !== "delta_fp") return arr;
    const out = new Array(arr.length);
    let prev = 0, started = false;
    for (let i = 0; i < arr.length; i++) {
      const v = arr[i];
      if (v === null || v === undefined) { out[i] = null; }
      else {
        const cur = started ? (prev + v) : v;
        started = true; prev = cur;
        out[i] = cur / scale;
      }
    }
    return out;
  }

  let m3Part = "MAIN_20";
  let m3Win = 504;
  let activeCode = (m3.baskets && m3.baskets.length) ? m3.baskets[0].code : null;
  const byCode = {};
  (m3.baskets || []).forEach(function(b) { byCode[b.code] = b; });

  function tierBadge(da) {
    const t = da && da.tier ? da.tier : "normal";
    const cls = t === "danger" ? "b-danger" : (t === "opportunity_s" ? "b-ok" : (t === "opportunity_a" ? "b-new" : (t === "warn" || t === "watch" ? "b-warn" : "")));
    return '<span class="badge ' + cls + '">' + escHtml(da && da.label ? da.label : "常态") + "</span>";
  }

  function renderM3Table() {
    const rows = (m3.baskets || []).filter(function(b) {
      return m3Part === "ALL" || b.partition === m3Part;
    });
    m3Tbody.innerHTML = rows.map(function(b) {
      const adm = b.admission && b.admission.status ? b.admission.status : "—";
      const activeCls = b.code === activeCode ? "active-row" : "";
      return '<tr class="' + activeCls + '" data-code="' + escHtml(b.code) + '">' +
        '<td class="sym">' + escHtml(b.name) + ' <span class="muted" style="font-weight:400">' + escHtml(b.code) + "</span></td>" +
        "<td>" + escHtml(b.state_label) + "</td>" +
        "<td>" + tierBadge(b.dual_action) + "</td>" +
        '<td class="num">' + fmtNum(b.crowding, 2) + "</td>" +
        '<td class="num">' + fmtNum(b.s_como, 2) + "</td>" +
        '<td class="num">' + fmtNum(b.crowd_4d_hi, 2) + "</td>" +
        '<td class="num">' + fmtPct(b.dd60_pct, 1) + "</td>" +
        '<td class="num">' + fmtNum(b.d_vol, 2) + "</td>" +
        "<td>" + escHtml(adm) + "</td></tr>";
    }).join("");
    m3Tbody.querySelectorAll("tr[data-code]").forEach(function(tr) {
      tr.addEventListener("click", function() {
        activeCode = tr.getAttribute("data-code");
        renderM3Table();
        renderM3Chart();
      });
    });
  }

  function renderM3Chart() {
    if (!m3.charts_available || !m3Svg || !activeCode) return;
    const b = byCode[activeCode];
    if (!b) return;
    const ns = m3Svg.namespaceURI;
    if (m3Tooltip) m3Tooltip.style.display = "none";
    if (m3Title) m3Title.textContent = b.name + " (" + b.code + ") · " + (b.dual_action ? b.dual_action.label : "");
    while (m3Svg.firstChild) m3Svg.removeChild(m3Svg.firstChild);

    const raw = b.series;
    const fullDates = raw ? (raw.d || sharedDates) : [];
    if (!raw || !fullDates.length) {
      if (m3Sub) m3Sub.textContent = "暂无走势数据";
      const emptyTxt = document.createElementNS(ns, "text");
      emptyTxt.setAttribute("x", "460"); emptyTxt.setAttribute("y", "155");
      emptyTxt.setAttribute("text-anchor", "middle"); emptyTxt.setAttribute("font-size", "14");
      emptyTxt.setAttribute("fill", "#64748B");
      emptyTxt.textContent = "暂无走势数据";
      m3Svg.appendChild(emptyTxt);
      if (m3Const) m3Const.innerHTML = "";
      return;
    }

    const totalN = fullDates.length;
    const startIdx = Math.max(0, totalN - m3Win);
    const dates = fullDates.slice(startIdx);
    const crowd = decodeDelta(raw.c, 100).slice(startIdx);
    const como = decodeDelta(raw.s_como, 100).slice(startIdx);
    const nav = decodeDelta(raw.nav_full, 100).slice(startIdx);
    const states = decodeStates(raw.st).slice(startIdx);
    const n = dates.length;
    if (m3Sub) m3Sub.textContent = "区间 " + dates[0] + " → " + dates[n - 1] + "（" + n + " 交易日）· 蓝=拥挤度 紫=CoMo_20 灰=净值";

    const W = 920, H = 300, padL = 44, padR = 52, padT = 18, padB = 30;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    function xAt(i) { return padL + (n > 1 ? (i / (n - 1)) * plotW : plotW / 2); }
    function yScore(v) { return padT + (1 - Math.max(0, Math.min(10, v)) / 10) * plotH; }

    function rect(x, y, rw, rh, fill) {
      const r = document.createElementNS(ns, "rect");
      r.setAttribute("x", x); r.setAttribute("y", y); r.setAttribute("width", rw); r.setAttribute("height", rh);
      r.setAttribute("fill", fill);
      m3Svg.appendChild(r);
    }
    rect(padL, yScore(10), plotW, yScore(8) - yScore(10), "#FEE2E2");
    rect(padL, yScore(8), plotW, yScore(6.5) - yScore(8), "#FEF9C3");

    [0, 2, 4, 6.5, 8, 10].forEach(function(lv) {
      const y = yScore(lv);
      const ln = document.createElementNS(ns, "line");
      ln.setAttribute("x1", padL); ln.setAttribute("x2", W - padR);
      ln.setAttribute("y1", y); ln.setAttribute("y2", y);
      ln.setAttribute("stroke", lv === 8 ? "#EF4444" : (lv === 6.5 ? "#D97706" : "#E5E7EB"));
      ln.setAttribute("stroke-dasharray", lv === 8 || lv === 6.5 ? "4 3" : "");
      m3Svg.appendChild(ln);
      const txt = document.createElementNS(ns, "text");
      txt.setAttribute("x", padL - 6); txt.setAttribute("y", y + 4);
      txt.setAttribute("text-anchor", "end"); txt.setAttribute("font-size", "10"); txt.setAttribute("fill", "#64748B");
      txt.textContent = String(lv);
      m3Svg.appendChild(txt);
    });

    function buildPath(arr, yFn) {
      let dStr = "", open = false;
      for (let i = 0; i < n; i++) {
        const v = arr[i];
        if (v === null || v === undefined || Number.isNaN(v)) { open = false; continue; }
        dStr += (open ? "L" : "M") + xAt(i).toFixed(1) + "," + yFn(v).toFixed(1);
        open = true;
      }
      return dStr;
    }

    if (chkNav && chkNav.checked) {
      const validNav = nav.filter(function(v) { return v !== null && v !== undefined; });
      if (validNav.length >= 2) {
        const mn = Math.min.apply(null, validNav), mx = Math.max.apply(null, validNav);
        const span = (mx - mn) || 1;
        const pNav = document.createElementNS(ns, "path");
        pNav.setAttribute("d", buildPath(nav, function(v) { return padT + (1 - (v - mn) / span) * plotH; }));
        pNav.setAttribute("fill", "none"); pNav.setAttribute("stroke", "#94A3B8"); pNav.setAttribute("stroke-width", "1.4");
        m3Svg.appendChild(pNav);
      }
    }
    if (chkComo && chkComo.checked) {
      const pComo = document.createElementNS(ns, "path");
      pComo.setAttribute("d", buildPath(como, yScore));
      pComo.setAttribute("fill", "none"); pComo.setAttribute("stroke", "#7C3AED"); pComo.setAttribute("stroke-width", "1.8");
      m3Svg.appendChild(pComo);
    }
    const pCrowd = document.createElementNS(ns, "path");
    pCrowd.setAttribute("d", buildPath(crowd, yScore));
    pCrowd.setAttribute("fill", "none"); pCrowd.setAttribute("stroke", "#1D4ED8"); pCrowd.setAttribute("stroke-width", "2.2");
    m3Svg.appendChild(pCrowd);

    [0, Math.floor((n - 1) / 2), n - 1].forEach(function(idx) {
      const t = document.createElementNS(ns, "text");
      t.setAttribute("x", xAt(idx)); t.setAttribute("y", H - 8);
      t.setAttribute("text-anchor", idx === 0 ? "start" : (idx === n - 1 ? "end" : "middle"));
      t.setAttribute("font-size", "10"); t.setAttribute("fill", "#64748B");
      t.textContent = dates[idx];
      m3Svg.appendChild(t);
    });

    const cross = document.createElementNS(ns, "line");
    cross.setAttribute("y1", padT); cross.setAttribute("y2", H - padB);
    cross.setAttribute("stroke", "#334155"); cross.setAttribute("stroke-dasharray", "3 3");
    cross.style.display = "none";
    m3Svg.appendChild(cross);

    const overlay = document.createElementNS(ns, "rect");
    overlay.setAttribute("x", padL); overlay.setAttribute("y", padT);
    overlay.setAttribute("width", plotW); overlay.setAttribute("height", plotH);
    overlay.setAttribute("fill", "transparent");
    overlay.addEventListener("mousemove", function(ev) {
      const box = m3Svg.getBoundingClientRect();
      const relX = (ev.clientX - box.left) * (W / box.width);
      const idx = Math.max(0, Math.min(n - 1, Math.round(((relX - padL) / plotW) * Math.max(1, n - 1))));
      const cx = xAt(idx);
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.style.display = "";
      if (m3Tooltip) {
        m3Tooltip.style.display = "block";
        m3Tooltip.innerHTML =
          "<strong>" + escHtml(dates[idx]) + "</strong> · " + escHtml(states[idx] || "") + "<br>" +
          "拥挤度：<strong>" + fmtNum(crowd[idx], 2) + "</strong> · CoMo_20：<strong>" + fmtNum(como[idx], 2) + "</strong><br>" +
          "净值：" + fmtNum(nav[idx], 1);
      }
    });
    overlay.addEventListener("mouseleave", function() {
      cross.style.display = "none";
      if (m3Tooltip) m3Tooltip.style.display = "none";
    });
    m3Svg.appendChild(overlay);

    if (m3Const) {
      const topC = b.constituents_top || [];
      m3Const.innerHTML = topC.length
        ? '<span class="muted">重仓成分股：</span>' + topC.map(function(c) {
            const sym = Array.isArray(c) ? c[0] : c.symbol;
            const wtVal = Array.isArray(c) ? c[1] : c.rebalance_weight_pct;
            const wt = wtVal != null ? " " + fmtNum(wtVal, 1) + "%" : "";
            return '<span class="const-pill"><strong>' + escHtml(sym) + "</strong>" + wt + "</span>";
          }).join("")
        : "";
    }
  }

  function setPart(p, activeBtn) {
    m3Part = p;
    [btnMain, btnBench, btnAll].forEach(function(b) { if (b) b.classList.remove("active"); });
    if (activeBtn) activeBtn.classList.add("active");
    const first = (m3.baskets || []).find(function(b) { return m3Part === "ALL" || b.partition === m3Part; });
    if (first) activeCode = first.code;
    renderM3Table();
    renderM3Chart();
  }
  if (btnMain) btnMain.addEventListener("click", function() { setPart("MAIN_20", btnMain); });
  if (btnBench) btnBench.addEventListener("click", function() { setPart("BENCHMARK_7", btnBench); });
  if (btnAll) btnAll.addEventListener("click", function() { setPart("ALL", btnAll); });
  if (chkComo) chkComo.addEventListener("change", renderM3Chart);
  if (chkNav) chkNav.addEventListener("change", renderM3Chart);
  if (btn1y) btn1y.addEventListener("click", function() {
    m3Win = 252; btn1y.classList.add("active"); if (btn2y) btn2y.classList.remove("active"); renderM3Chart();
  });
  if (btn2y) btn2y.addEventListener("click", function() {
    m3Win = 504; btn2y.classList.add("active"); if (btn1y) btn1y.classList.remove("active"); renderM3Chart();
  });

  renderM3Table();
  renderM3Chart();
})();
"""


def render_us_weekly_html(payload: Mapping[str, Any], *, ai_overlay: Mapping[str, Any] | None = None) -> str:
    """Render the self-contained paper-light interactive US unified weekly HTML report."""
    week = payload.get("week") or {}
    as_of = str(payload.get("as_of") or week.get("week_end") or "")
    prev_end = str(week.get("prev_week_end") or "")
    sat = str(week.get("prosperity_saturday") or "")
    gate_ok = bool(payload.get("gate_passed", True))
    gate_badge = (
        '<span class="meta-pill">目标周校验：通过</span>'
        if gate_ok
        else '<span class="meta-pill" style="color:#991B1B;border-color:#FECACA;background:#FEF2F2;">目标周校验：含降级项</span>'
    )

    macro_strip = payload.get("macro_strip") or {}
    spy_ret_1w = _extract_spy_ret_1w(macro_strip)
    mod1_html, m1_compact = _render_module1(payload.get("module1_bubbles") or {}, spy_ret_1w)
    mod3_raw = payload.get("module3_crowding") or {}
    m3_compact = _compact_m3_payload(mod3_raw)
    bundle_json = _serialize_multiline_bundle(as_of, m1_compact, m3_compact)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>美股统一周报 · {_esc(as_of)}</title>
<style>{_US_CSS}</style>
</head>
<body>
<main class="page">
  <header class="topbar">
    <div>
      <div class="brand">未来资本 · 美股统一周报</div>
      <h1>周度全景复盘 · {_esc(as_of)}</h1>
    </div>
    <div class="meta-pills">
      <span class="meta-pill">周期：{_esc(prev_end)} → {_esc(as_of)}</span>
      <span class="meta-pill">景气周六：{_esc(sat)}</span>
      {gate_badge}
    </div>
  </header>
  {_render_macro_strip(macro_strip)}
  {_render_ai_overlay(ai_overlay)}
  {mod1_html}
  {_render_module2(payload.get("module2_prosperity") or {})}
  {_render_module3(mod3_raw)}
</main>
<div id="hover-tip"></div>
<script id="weekly-us-data" type="application/json">
{bundle_json}
</script>
<script>{_US_JS}</script>
</body>
</html>
"""
