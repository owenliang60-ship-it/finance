"""Self-contained paper-light interactive HTML renderer for the US Unified Weekly Report (OWE-56).

Design invariants:
- White / paper-light theme (#FAF9F6 / #FFFFFF + #1C1F24 ink), zero external CDN, zero host CSS vars.
- All embedded JSON escaped via `_safe_json` (prevents `</script>`, `<!--`, U+2028/U+2029 injection).
- Zero personal net worth or dollar position amounts.
- Module 3 `d_vol` strictly labeled "交易量得分" (never volatility percentile).
"""
from __future__ import annotations

import html
import json
from typing import Any, Mapping, Sequence


def _esc(val: Any) -> str:
    if val is None:
        return "—"
    return html.escape(str(val), quote=True)


def _safe_json(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _fmt_pct(val: float | None, *, signed: bool = True, digits: int = 2) -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:.{digits}f}%"


def _fmt_num(val: float | None, *, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}{suffix}"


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


def _l2_pill(short_name: str | None, l1_color: str | None = None) -> str:
    col = _esc(l1_color or "#64748B")
    return f'<span class="l2-pill" style="border-left-color:{col}">{_esc(short_name or "未归桶")}</span>'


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


def _render_module1(mod1: Mapping[str, Any]) -> str:
    gainers = mod1.get("top_gainers") or []
    losers = mod1.get("top_losers") or []
    split_total = int(mod1.get("total_split_quarantined") or 0)

    def _chips(rows: Sequence[Mapping[str, Any]], cls: str) -> str:
        if not rows:
            return '<span class="muted">无</span>'
        return "".join(
            f'<button type="button" class="chip-btn {cls}" data-bid="{_esc(r.get("basket_id"))}">'
            f'{_esc(r.get("short_zh"))} <strong>{_esc(_fmt_pct(r.get("avg_ret_1w_pct"), digits=1))}</strong>'
            f"</button>"
            for r in rows
        )

    split_note = (
        f'<span class="badge b-warn">本周拆股隔离 {split_total} 只</span>'
        if split_total > 0
        else '<span class="badge b-ok">本周无未复权拆股断层</span>'
    )
    return f"""
<section id="module-1" class="card">
  <div class="section-head">
    <div>
      <div class="section-kicker">模块 1 · 主题分类桶一周版</div>
      <h2>62 L2 行业桶 / 12 跨界主题 · 周度资金与涨跌气泡图</h2>
      <p class="section-sub">泡泡面积 = 整周总成交额 · 颜色与左右位置 = 等权一周涨跌 · 任意交易日命中拆股断层自动「拆股隔离」</p>
    </div>
    <div class="controls-row">
      {split_note}
      <div class="seg-group" role="tablist">
        <button type="button" id="btn-m1-l2" class="seg-btn active">62 L2 ({int(mod1.get("l2_count") or 0)})</button>
        <button type="button" id="btn-m1-cross" class="seg-btn">12 跨界 ({int(mod1.get("cross_count") or 0)})</button>
      </div>
    </div>
  </div>
  <div class="mover-bar">
    <div class="mover-group"><span class="mover-lbl">周领涨</span>{_chips(gainers, "chip-pos")}</div>
    <div class="mover-group"><span class="mover-lbl">周领跌</span>{_chips(losers, "chip-neg")}</div>
  </div>
  <div class="bubble-stage">
    <svg id="m1-bubble-svg" class="bubble-svg" viewBox="0 0 920 420" preserveAspectRatio="xMidYMid meet"></svg>
  </div>
  <div id="m1-detail-panel" class="detail-panel">
    <div class="muted">点击任意气泡或领涨/领跌标签，查看该主题桶全部成分股的一周涨跌、周成交额与拆股隔离状态。</div>
  </div>
</section>
"""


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

    # Diff banner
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

    # SEC Reconcile strip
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

    # Left column: Pool table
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

    # Right column: Momentum2 board with explicit real cut divider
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

    # Intersection bottom card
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
  <div class="section-head">
    <div>
      <div class="section-kicker">模块 2 · 景气精选池 × 动量2号周度更新</div>
      <h2>F2 景气池（{int(mod2.get("pool_count") or 0)} 只）× 动量2号（cut={cut} · 上限 {int(mod2.get("max_holdings") or 10)} 只）</h2>
      <p class="section-sub">景气日期 {_esc(mod2.get("pool_as_of"))} · 价格截至 {_esc(mod2.get("price_date"))} · 评分口径 {_esc(mod2.get("scoring"))}</p>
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


def _render_module3(mod3: Mapping[str, Any]) -> str:
    if not mod3.get("available"):
        return f"""
<section id="module-3" class="card degraded-card">
  <div class="section-kicker">模块 3 · 主题拥挤度 × CoMo_20</div>
  <h2>模块暂不可用（目标周门控未通过）</h2>
  <p class="degraded-reason">{_esc(mod3.get("reason") or "缺少拥挤度周报缓存")}</p>
</section>
"""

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
        notes.append('<div class="info-strip ok-strip"><strong>本周触发信号：</strong>27 组无重点告警信号。</div>')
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
        <div class="seg-group">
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
        else '<div id="m3-chart-panel" class="info-strip">当前未同步 <code>series_2y.json</code>，已降级仅展示 27 组双轨看板表。</div>'
    )

    return f"""
<section id="module-3" class="card">
  <div class="section-head">
    <div>
      <div class="section-kicker">模块 3 · 主题拥挤度 × CoMo_20 双轨看板</div>
      <h2>27 组双轨行动分级与 2 年互动走势（截至 {_esc(mod3.get("as_of"))}）</h2>
      <p class="section-sub">点击任一篮子行即时切换下方走势图；<code>d_vol</code> 列严格为「交易量得分」</p>
    </div>
    <div class="seg-group">
      <button type="button" id="btn-m3-main" class="seg-btn active">核心 20 桶</button>
      <button type="button" id="btn-m3-bench" class="seg-btn">原 7 基准</button>
      <button type="button" id="btn-m3-all" class="seg-btn">全部 27 组</button>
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


_US_CSS = """
:root {
  --bg: #FAF9F6;
  --surface: #FFFFFF;
  --ink: #1C1F24;
  --muted: #64748B;
  --border: #E5E7EB;
  --pos: #15803D;
  --neg: #B91C1C;
  --accent: #1D4ED8;
  --purple: #7C3AED;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Segoe UI", sans-serif;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
.page { max-width: 1180px; margin: 0 auto; padding: 24px 20px 56px; }
.topbar {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px;
  border-bottom: 2px solid var(--ink); padding-bottom: 14px; margin-bottom: 18px;
}
.brand { font-size: 12px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
.topbar h1 { margin: 4px 0 0; font-size: 26px; font-weight: 800; letter-spacing: -0.02em; }
.meta-pills { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; color: var(--muted); }
.meta-pill { background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 4px 10px; }
.macro-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.macro-tile {
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px;
}
.macro-head { display: flex; justify-content: space-between; align-items: baseline; }
.macro-sym { font-weight: 800; font-size: 15px; }
.macro-lbl { font-size: 12px; color: var(--muted); }
.macro-ret { font-size: 22px; font-weight: 800; margin-top: 4px; font-variant-numeric: tabular-nums; }
.macro-sub { font-size: 11px; color: var(--muted); margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
  padding: 20px; margin-bottom: 20px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}
.ai-card { border-left: 4px solid var(--accent); background: #F8FAFC; }
.ai-headline { margin: 4px 0 8px; font-size: 19px; }
.ai-summary { margin: 0 0 8px; font-size: 14px; }
.ai-bullets { margin: 0; padding-left: 18px; font-size: 14px; }
.ai-bullets li { margin-bottom: 4px; }
.ai-risk { margin-top: 10px; padding-top: 8px; border-top: 1px dashed var(--border); font-size: 13px; color: #7C2D12; }
.degraded-card { border-left: 4px solid #D97706; background: #FFFBEB; }
.degraded-reason { color: #92400E; font-size: 14px; margin: 6px 0 0; }
.section-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 14px; }
.section-kicker { font-size: 11px; font-weight: 700; letter-spacing: 0.06em; color: var(--accent); text-transform: uppercase; }
.card h2 { margin: 2px 0 4px; font-size: 19px; font-weight: 800; }
.card h3 { margin: 0 0 10px; font-size: 15px; font-weight: 700; }
.section-sub { margin: 0; font-size: 13px; color: var(--muted); }
.controls-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.seg-group { display: inline-flex; background: #F1F5F9; border-radius: 8px; padding: 2px; gap: 2px; }
.seg-btn {
  border: 0; background: transparent; color: #334155; font-size: 12px; font-weight: 600;
  padding: 5px 11px; border-radius: 6px; cursor: pointer;
}
.seg-btn.active { background: var(--surface); color: var(--ink); box-shadow: 0 1px 2px rgba(0,0,0,0.08); }
.mover-bar { display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; margin-bottom: 12px; }
.mover-group { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.mover-lbl { font-size: 12px; font-weight: 700; color: var(--muted); }
.chip-btn {
  border: 1px solid var(--border); background: var(--surface); border-radius: 999px;
  padding: 3px 10px; font-size: 12px; cursor: pointer; color: var(--ink);
}
.chip-pos strong { color: var(--pos); }
.chip-neg strong { color: var(--neg); }
.bubble-stage { background: #FCFCFA; border: 1px solid var(--border); border-radius: 12px; padding: 8px; }
.bubble-svg { width: 100%; height: auto; display: block; }
.bubble-node { cursor: pointer; }
.bubble-node circle { transition: stroke-width 0.12s ease; }
.bubble-node:hover circle, .bubble-node.selected circle { stroke: #1C1F24; stroke-width: 2.5; }
.detail-panel {
  margin-top: 12px; padding: 14px; background: #F8FAFC; border: 1px solid var(--border); border-radius: 10px; font-size: 13px;
}
.info-strip {
  padding: 9px 12px; border-radius: 8px; background: #F8FAFC; border: 1px solid var(--border);
  font-size: 13px; margin-bottom: 10px;
}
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
.sub-card { border: 1px solid var(--border); border-radius: 10px; padding: 12px; background: #FCFCFA; }
.table-wrap { overflow-x: auto; }
.data-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.data-table th, .data-table td { padding: 7px 8px; border-bottom: 1px solid #EEF2F7; text-align: left; white-space: nowrap; }
.data-table th { font-size: 11.5px; color: var(--muted); font-weight: 700; background: #F8FAFC; position: sticky; top: 0; }
.data-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
.data-table td.sym { font-weight: 700; }
.cut-row td { text-align: center; font-size: 11.5px; font-weight: 700; color: #9A3412; background: #FFF7ED; }
.out-cut { opacity: 0.72; }
.m3-table tbody tr { cursor: pointer; }
.m3-table tbody tr:hover { background: #F1F5F9; }
.m3-table tbody tr.active-row { background: #EFF6FF; }
.l2-pill {
  display: inline-block; padding: 1px 6px; border-radius: 4px; border: 1px solid var(--border);
  border-left: 3px solid #64748B; background: var(--surface); font-size: 11px; color: #334155;
}
.badge { display: inline-block; padding: 1px 6px; border-radius: 999px; font-size: 11px; font-weight: 700; margin-left: 3px; }
.b-ok { background: #DCFCE7; color: #166534; }
.b-warn { background: #FEF3C7; color: #92400E; }
.b-danger { background: #FEE2E2; color: #991B1B; }
.b-new { background: #DBEAFE; color: #1E40AF; }
.b-pick { background: #EDE9FE; color: #5B21B6; }
.b-pool { background: #FEF9C3; color: #854D0E; }
.pos { color: var(--pos); font-weight: 700; }
.neg { color: var(--neg); font-weight: 700; }
.muted { color: var(--muted); }
.intersection-card { border: 1px solid #DDD6FE; background: #FAF5FF; border-radius: 12px; padding: 14px; }
.pick-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.pick-title { font-size: 12px; font-weight: 800; color: #4C1D95; margin-bottom: 6px; }
.pick-list { display: flex; flex-direction: column; gap: 6px; }
.pick-pill { background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 6px 8px; font-size: 12px; }
.pick-meta { color: var(--muted); font-size: 11.5px; }
.unscored-bar { margin-top: 10px; padding-top: 8px; border-top: 1px dashed #DDD6FE; font-size: 12px; }
.tier-banner { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.tier-pill { padding: 6px 12px; border-radius: 10px; font-size: 12.5px; border: 1px solid var(--border); background: #F8FAFC; }
.t-danger { background: #FEF2F2; border-color: #FECACA; color: #991B1B; }
.t-opps { background: #ECFDF5; border-color: #A7F3D0; color: #065F46; }
.t-oppa { background: #EFF6FF; border-color: #BFDBFE; color: #1E40AF; }
.t-watch { background: #FFFBEB; border-color: #FDE68A; color: #92400E; }
.chart-panel { margin-top: 16px; border: 1px solid var(--border); border-radius: 12px; padding: 14px; background: #FCFCFA; }
.chart-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; }
.chart-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 12px; }
.chk-lbl { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
.chart-stage { position: relative; }
.chart-svg { width: 100%; height: auto; display: block; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; }
.chart-tooltip {
  position: absolute; top: 10px; right: 12px; background: rgba(255,255,255,0.96);
  border: 1px solid #CBD5E1; border-radius: 8px; padding: 8px 10px; font-size: 12px;
  pointer-events: none; box-shadow: 0 4px 10px rgba(15,23,42,0.08);
}
.const-row { margin-top: 10px; display: flex; flex-wrap: wrap; gap: 6px; font-size: 12px; }
.const-pill { background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 2px 9px; }
@media (max-width: 860px) {
  .macro-strip, .two-col, .pick-grid { grid-template-columns: 1fr; }
}
"""


_US_JS = r"""
(function() {
  const DATA = JSON.parse(document.getElementById("weekly-us-data").textContent);

  function fmtPct(v, d) {
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    const s = v > 0 ? "+" : "";
    return s + Number(v).toFixed(d === undefined ? 2 : d) + "%";
  }
  function fmtNum(v, d) {
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    return Number(v).toFixed(d === undefined ? 2 : d);
  }
  function fmtDv(v) {
    if (!v || v <= 0) return "—";
    if (v >= 1e9) return "$" + (v / 1e9).toFixed(2) + "B";
    if (v >= 1e6) return "$" + (v / 1e6).toFixed(1) + "M";
    return "$" + (v / 1e3).toFixed(0) + "K";
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  // ── Module 1: Weekly Bubble Map ──
  const m1 = DATA.module1_bubbles || {};
  const m1Svg = document.getElementById("m1-bubble-svg");
  const m1Detail = document.getElementById("m1-detail-panel");
  const btnL2 = document.getElementById("btn-m1-l2");
  const btnCross = document.getElementById("btn-m1-cross");
  let m1Mode = "l2";
  let selectedBid = null;

  const bucketById = {};
  (m1.l2 || []).concat(m1.cross || []).forEach(function(b) { bucketById[b.basket_id] = b; });

  function renderM1Detail(bid) {
    const b = bucketById[bid];
    if (!b || !m1Detail) return;
    selectedBid = bid;
    const rows = (b.members || []).map(function(m) {
      const retCell = m.split_suspect
        ? '<span class="badge b-warn">拆股隔离</span>'
        : '<span class="' + (m.ret_1w_pct > 0 ? "pos" : (m.ret_1w_pct < 0 ? "neg" : "muted")) + '">' + fmtPct(m.ret_1w_pct, 2) + "</span>";
      return "<tr><td class='sym'>" + esc(m.symbol) + "</td><td class='num'>" + fmtNum(m.close, 2) +
        "</td><td class='num'>" + retCell + "</td><td class='num'>" + fmtDv(m.weekly_dv_usd) + "</td></tr>";
    }).join("");
    const splitTag = b.split_cnt > 0 ? ' <span class="badge b-warn">拆股隔离 ' + b.split_cnt + ' 只</span>' : "";
    m1Detail.innerHTML =
      '<div style="display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;margin-bottom:8px;">' +
      '<div><strong>' + esc(b.label_zh) + '</strong> <span class="muted">(' + esc(b.parent_l1) + ')</span>' + splitTag + '</div>' +
      '<div>等权一周 <strong class="' + (b.avg_ret_1w_pct > 0 ? "pos" : (b.avg_ret_1w_pct < 0 ? "neg" : "muted")) + '">' +
      fmtPct(b.avg_ret_1w_pct, 2) + '</strong> · 额权 ' + fmtPct(b.dv_ret_1w_pct, 2) +
      ' · 周成交额 ' + fmtDv(b.weekly_dv_usd) + ' · 涨/跌 ' + b.up_cnt + '/' + b.dn_cnt + '</div></div>' +
      '<div class="table-wrap"><table class="data-table"><thead><tr><th>代码</th><th>周末收盘</th><th>一周涨跌</th><th>整周成交额</th></tr></thead><tbody>' +
      rows + "</tbody></table></div>";
  }

  function renderM1Bubbles() {
    if (!m1Svg) return;
    const ns = m1Svg.namespaceURI;
    const layout = m1Mode === "l2" ? (m1.layout_l2 || {}) : (m1.layout_cross || {});
    const nodes = layout.nodes || [];
    const w = layout.width || 920;
    const h = layout.height || 360;
    m1Svg.setAttribute("viewBox", "0 0 " + w + " " + h);
    while (m1Svg.firstChild) m1Svg.removeChild(m1Svg.firstChild);

    nodes.forEach(function(n) {
      const g = document.createElementNS(ns, "g");
      g.setAttribute("class", "bubble-node" + (selectedBid === n.basket_id ? " selected" : ""));
      g.setAttribute("transform", "translate(" + n.x + "," + n.y + ")");
      const c = document.createElementNS(ns, "circle");
      c.setAttribute("r", n.r);
      c.setAttribute("fill", n.fill);
      c.setAttribute("stroke", "#FFFFFF");
      c.setAttribute("stroke-width", "1.5");
      g.appendChild(c);
      (n.lines || []).forEach(function(ln) {
        const t = document.createElementNS(ns, "text");
        t.setAttribute("y", ln.dy_px);
        t.setAttribute("text-anchor", "middle");
        t.setAttribute("dominant-baseline", "central");
        t.setAttribute("fill", n.ink);
        t.setAttribute("font-size", ln.fs);
        t.setAttribute("font-weight", ln.weight);
        t.setAttribute("opacity", ln.opacity);
        t.textContent = ln.text;
        g.appendChild(t);
      });
      g.addEventListener("click", function() {
        renderM1Detail(n.basket_id);
        renderM1Bubbles();
      });
      m1Svg.appendChild(g);
    });
  }

  if (btnL2 && btnCross) {
    btnL2.addEventListener("click", function() {
      m1Mode = "l2"; btnL2.classList.add("active"); btnCross.classList.remove("active"); renderM1Bubbles();
    });
    btnCross.addEventListener("click", function() {
      m1Mode = "cross"; btnCross.classList.add("active"); btnL2.classList.remove("active"); renderM1Bubbles();
    });
  }
  document.querySelectorAll(".chip-btn[data-bid]").forEach(function(btn) {
    btn.addEventListener("click", function() { renderM1Detail(btn.getAttribute("data-bid")); });
  });
  renderM1Bubbles();

  // ── Module 3: 27-Basket Table + Native SVG Interactive Dual-Track Chart ──
  const m3 = DATA.module3_crowding || {};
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

  if (m3.available && m3Tbody) {
    let m3Part = "MAIN_20";
    let m3Win = 504;
    let activeCode = (m3.baskets && m3.baskets.length) ? m3.baskets[0].code : null;
    const byCode = {};
    (m3.baskets || []).forEach(function(b) { byCode[b.code] = b; });

    function tierBadge(da) {
      const t = da && da.tier ? da.tier : "normal";
      const cls = t === "danger" ? "b-danger" : (t === "opportunity_s" ? "b-ok" : (t === "opportunity_a" ? "b-new" : (t === "warn" || t === "watch" ? "b-warn" : "")));
      return '<span class="badge ' + cls + '">' + esc(da && da.label ? da.label : "常态") + "</span>";
    }

    function renderM3Table() {
      const rows = (m3.baskets || []).filter(function(b) {
        return m3Part === "ALL" || b.partition === m3Part;
      });
      m3Tbody.innerHTML = rows.map(function(b) {
        const adm = b.admission && b.admission.status ? b.admission.status : "—";
        const activeCls = b.code === activeCode ? "active-row" : "";
        return '<tr class="' + activeCls + '" data-code="' + esc(b.code) + '">' +
          '<td class="sym">' + esc(b.name) + ' <span class="muted" style="font-weight:400">' + esc(b.code) + "</span></td>" +
          "<td>" + esc(b.state_label) + "</td>" +
          "<td>" + tierBadge(b.dual_action) + "</td>" +
          '<td class="num">' + fmtNum(b.crowding, 2) + "</td>" +
          '<td class="num">' + fmtNum(b.s_como, 2) + "</td>" +
          '<td class="num">' + fmtNum(b.crowd_4d_hi, 2) + "</td>" +
          '<td class="num">' + fmtPct(b.dd60_pct, 1) + "</td>" +
          '<td class="num">' + fmtNum(b.d_vol, 2) + "</td>" +
          "<td>" + esc(adm) + "</td></tr>";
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
      if (!raw || !(raw.d || []).length) {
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
      const totalN = raw.d.length;
      const startIdx = Math.max(0, totalN - m3Win);
      const dates = raw.d.slice(startIdx);
      const crowd = (raw.c || []).slice(startIdx);
      const como = (raw.s_como || []).slice(startIdx);
      const nav = (raw.nav_full || []).slice(startIdx);
      const states = (raw.st || []).slice(startIdx);
      const n = dates.length;
      if (m3Sub) m3Sub.textContent = "区间 " + dates[0] + " → " + dates[n - 1] + "（" + n + " 交易日）· 蓝=拥挤度 紫=CoMo_20 灰=净值";

      const W = 920, H = 300, padL = 44, padR = 52, padT = 18, padB = 30;
      const plotW = W - padL - padR, plotH = H - padT - padB;

      function xAt(i) { return padL + (n > 1 ? (i / (n - 1)) * plotW : plotW / 2); }
      function yScore(v) { return padT + (1 - Math.max(0, Math.min(10, v)) / 10) * plotH; }

      // Warning bands: yellow [6.5..8.0], red [8.0..10.0]
      function rect(x, y, rw, rh, fill) {
        const r = document.createElementNS(ns, "rect");
        r.setAttribute("x", x); r.setAttribute("y", y); r.setAttribute("width", rw); r.setAttribute("height", rh);
        r.setAttribute("fill", fill);
        m3Svg.appendChild(r);
      }
      rect(padL, yScore(10), plotW, yScore(8) - yScore(10), "#FEE2E2");
      rect(padL, yScore(8), plotW, yScore(6.5) - yScore(8), "#FEF9C3");

      // Grid lines & Y axis labels (0..10)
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

      // X axis labels
      [0, Math.floor((n - 1) / 2), n - 1].forEach(function(idx) {
        const t = document.createElementNS(ns, "text");
        t.setAttribute("x", xAt(idx)); t.setAttribute("y", H - 8);
        t.setAttribute("text-anchor", idx === 0 ? "start" : (idx === n - 1 ? "end" : "middle"));
        t.setAttribute("font-size", "10"); t.setAttribute("fill", "#64748B");
        t.textContent = dates[idx];
        m3Svg.appendChild(t);
      });

      // Interactive hover crosshair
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
            "<strong>" + esc(dates[idx]) + "</strong> · " + esc(states[idx] || "") + "<br>" +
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
          ? '<span class="muted">重仓成分股：</span>' + topC.slice(0, 12).map(function(c) {
              const wt = c.rebalance_weight_pct != null ? " " + fmtNum(c.rebalance_weight_pct, 1) + "%" : "";
              return '<span class="const-pill"><strong>' + esc(c.symbol) + "</strong>" + wt + "</span>";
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
  }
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

    client_bundle = {
        "as_of": as_of,
        "module1_bubbles": payload.get("module1_bubbles") or {},
        "module3_crowding": payload.get("module3_crowding") or {},
    }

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
  {_render_macro_strip(payload.get("macro_strip") or {})}
  {_render_ai_overlay(ai_overlay)}
  {_render_module1(payload.get("module1_bubbles") or {})}
  {_render_module2(payload.get("module2_prosperity") or {})}
  {_render_module3(payload.get("module3_crowding") or {})}
</main>
<script id="weekly-us-data" type="application/json">{_safe_json(client_bundle)}</script>
<script>{_US_JS}</script>
</body>
</html>
"""
