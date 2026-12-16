"""Self-contained white-background interactive HTML renderer for the unified morning report.

Zero external CDN dependencies, zero host CSS variables, paper-light editorial theme
(#FAF9F6 canvas / #FFFFFF cards / #1C1F24 ink), interactive circle-packed SVG Bubble Map
for 62 L2 + 12 Cross theme baskets, and strict XSS/JSON escaping.
"""

from __future__ import annotations

import html
import json
from typing import Any, Mapping


def _esc(val: Any) -> str:
    if val is None:
        return "—"
    return html.escape(str(val), quote=True)


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside a <script> tag."""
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


def _render_top_alerts(payload: Mapping[str, Any]) -> str:
    alerts: list[str] = []
    macro = payload.get("module_3_macro") or {}
    for ap in macro.get("active_positions") or []:
        act = ap.get("stop_action") or ""
        if "双破全清" in act or "清一半" in act:
            alerts.append(
                f"<strong>主动进攻仓止损预警</strong>：{_esc(ap.get('ticker'))} 触发 <strong>{_esc(act)}</strong>"
                f"（收盘 {_esc(ap.get('close'))}，ST {_esc((ap.get('summary') or {}).get('st_dir'))} / "
                f"奶牛 {_esc((ap.get('summary') or {}).get('cow_dir'))}）"
            )
    c6 = macro.get("crypto_breadth") or {}
    if c6.get("available") and c6.get("weak_alert"):
        alerts.append(
            f"<strong>Crypto 极弱宽度警报</strong>：全市场极弱占比达到 <strong>{_fmt_pct(c6.get('weak_pct'), signed=False)}</strong>"
            f"（≥ 50% 阈值，1年分位 {_fmt_num(c6.get('weak_percentile'), digits=1, suffix='%')}）"
        )
    if not alerts:
        return ""
    items = "".join(f"<li>{a}</li>" for a in alerts)
    return f'<div class="alert-banner"><ul>{items}</ul></div>'


def _render_module_1(mod1: Mapping[str, Any]) -> str:
    l2 = mod1.get("l2") or []
    ranked_l2 = [b for b in l2 if b.get("avg_ret_1d_pct") is not None]
    top_up = sorted(ranked_l2, key=lambda x: x["avg_ret_1d_pct"], reverse=True)[:5]
    top_dn = sorted(ranked_l2, key=lambda x: x["avg_ret_1d_pct"])[:5]
    crowd_top = sorted(
        [b for b in l2 if b.get("crowd_covered") and b.get("crowding") is not None],
        key=lambda x: x["crowding"],
        reverse=True,
    )[:5]

    def _chips(rows: list[dict], show_crowd: bool = False) -> str:
        if not rows:
            return '<span class="muted">暂无数据</span>'
        parts = []
        for r in rows:
            bid = _esc(r["basket_id"])
            lbl = _esc(r["label_zh"])
            ret = _fmt_pct(r.get("avg_ret_1d_pct"))
            extra = ""
            if show_crowd:
                extra = f" · 拥{_fmt_num(r.get('crowding'), digits=1)} / C{_fmt_num(r.get('s_como'), digits=1)}"
            parts.append(
                f'<button class="mini-chip {_ret_cls(r.get("avg_ret_1d_pct"))}" '
                f'onclick="selectBucketById(\'{bid}\', \'l2\')">{lbl} {ret}{extra}</button>'
            )
        return "".join(parts)

    crowd_note = (
        f"周度拥挤度/CoMo 截至 {_esc(mod1.get('crowding_as_of'))}（覆盖 {mod1.get('l2_crowding_covered', 0)} 个核心桶，其余标未纳入）"
        if mod1.get("crowding_as_of")
        else "周度拥挤度快照未加载"
    )

    return f"""
<section id="mod1" class="card">
  <div class="sec-head">
    <div>
      <h2>1. 主题分类桶涨跌 Bubble Map</h2>
      <p class="sub">交易日 {_esc(mod1.get('as_of'))}（对比 {_esc(mod1.get('prev_date'))}） · 泡泡面积 = 当日总成交额，颜色 = 当日涨跌幅，外圈描边 = 高拥挤警戒 · {crowd_note}</p>
    </div>
    <div class="controls">
      <div class="seg" role="group">
        <button id="btn-l2" class="seg-btn active" onclick="setTier('l2')">62 L2 互斥桶 ({mod1.get('l2_count', 0)})</button>
        <button id="btn-cross" class="seg-btn" onclick="setTier('cross')">12 跨界主题 ({mod1.get('cross_count', 0)})</button>
      </div>
      <div class="seg" role="group">
        <button id="btn-eq" class="seg-btn active" onclick="setWeight('eq')">等权涨跌</button>
        <button id="btn-dv" class="seg-btn" onclick="setWeight('dv')">成交额加权</button>
      </div>
      <label class="chk-wrap"><input id="chk-crowd" type="checkbox" onchange="renderBubbles()"> 仅看有拥挤度</label>
      <input id="search-box" class="search-inp" type="search" placeholder="搜主题或股票代码..." oninput="renderBubbles()">
    </div>
  </div>

  <div class="summary-strip">
    <div><span class="strip-lbl">领涨 Top5：</span>{_chips(top_up)}</div>
    <div><span class="strip-lbl">领跌 Top5：</span>{_chips(top_dn)}</div>
    <div><span class="strip-lbl">高拥挤观察：</span>{_chips(crowd_top, show_crowd=True)}</div>
  </div>

  <div class="bubble-layout">
    <div class="bubble-stage">
      <svg id="bubble-svg" viewBox="0 0 960 560" preserveAspectRatio="xMidYMid meet"></svg>
      <div class="legend-bar">
        <span class="lg-item"><i class="dot" style="background:#dc2626"></i>≤ -3%</span>
        <span class="lg-item"><i class="dot" style="background:#fca5a5"></i>-1%</span>
        <span class="lg-item"><i class="dot" style="background:#e2e8f0"></i>0%</span>
        <span class="lg-item"><i class="dot" style="background:#86efac"></i>+1%</span>
        <span class="lg-item"><i class="dot" style="background:#059669"></i>≥ +3%</span>
        <span class="lg-item"><i class="dot ring"></i>高拥挤/红灯外环</span>
        <span class="lg-item muted">点击任意泡泡展开成分股涨跌与拥挤度详情</span>
      </div>
    </div>
    <aside id="bucket-detail" class="detail-pane">
      <div class="empty-detail">点击左侧任意主题泡泡，查看该桶的<strong>拥挤度 / CoMo_20</strong>与全部成分股涨跌明细。</div>
    </aside>
  </div>
</section>
"""


def _render_module_2(mod2: Mapping[str, Any]) -> str:
    if not mod2.get("available"):
        return f"""
<section id="mod2" class="card">
  <h2>2. 景气动量（周度缓存）</h2>
  <p class="warn-box">⚠️ 不可用：{_esc(mod2.get('reason'))}</p>
</section>
"""
    picks = mod2.get("selected_picks") or []
    exits = mod2.get("exited_picks") or []
    pool = mod2.get("pool_members") or []

    pick_rows = ""
    for p in picks:
        st_lbl = "新进" if p.get("status") == "new" else ("锁仓" if p.get("status") == "locked" else _esc(p.get("status")))
        st_cls = "b-bull" if p.get("status") == "new" else "b-neutral"
        ema_str = "✅ 站上" if p.get("above_ema30") is True else ("⚠️ 跌破" if p.get("above_ema30") is False else "—")
        pick_rows += (
            f"<tr>"
            f"<td><strong>{_esc(p.get('symbol'))}</strong></td>"
            f"<td><span class='badge {st_cls}'>{st_lbl}</span></td>"
            f"<td class='num'>{_esc(p.get('streak_weeks'))}周</td>"
            f"<td class='num'>{_fmt_num(p.get('m2_ens'), digits=1)}</td>"
            f"<td class='num {_ret_cls(p.get('return_14w_pct'))}'>{_fmt_pct(p.get('return_14w_pct'), digits=1)}</td>"
            f"<td class='num'>{_fmt_num(p.get('close'))}</td>"
            f"<td class='num {_ret_cls(p.get('ret_1d_pct'))}'>{_fmt_pct(p.get('ret_1d_pct'))}</td>"
            f"<td>{ema_str}</td>"
            f"</tr>"
        )
    if not pick_rows:
        pick_rows = "<tr><td colspan='8' class='muted'>本周无入选标的</td></tr>"

    exit_html = ""
    if exits:
        exit_items = "、".join(
            f"<strong>{_esc(e.get('symbol'))}</strong>({_esc(e.get('reason') or '退出')}, {_fmt_pct(e.get('ret_1d_pct'))})"
            for e in exits
        )
        exit_html = f"<div class='note-line'><strong>本周退出：</strong>{exit_items}</div>"

    added = mod2.get("added_to_pool") or []
    removed = mod2.get("removed_from_pool") or []
    diff_str = (
        f"本周池变动：+{', '.join(added) if added else '无'} / -{', '.join(removed) if removed else '无'}"
    )

    pool_rows = "".join(
        f"<tr>"
        f"<td class='num'>#{_esc(m.get('pool_rank'))}</td>"
        f"<td><strong>{_esc(m.get('symbol'))}</strong>{' <span class=\"badge b-bull\">动量2号</span>' if m.get('in_mom2') else ''}</td>"
        f"<td class='num'>{_fmt_num(m.get('score'))}</td>"
        f"<td class='num'>{_fmt_num(m.get('close'))}</td>"
        f"<td class='num {_ret_cls(m.get('ret_1d_pct'))}'>{_fmt_pct(m.get('ret_1d_pct'))}</td>"
        f"<td>{'✅' if m.get('above_ema30') is True else ('⚠️' if m.get('above_ema30') is False else '—')}</td>"
        f"</tr>"
        for m in pool
    )

    return f"""
<section id="mod2" class="card">
  <div class="sec-head">
    <div>
      <h2>2. 景气动量（直接沿用最新周度数据）</h2>
      <p class="sub">周度基线 {_esc(mod2.get('weekly_as_of'))} · 策略 F2 × {_esc(mod2.get('scoring'))}（上限 {mod2.get('max_holdings', 10)} 只） · 精选池 {mod2.get('pool_size', 0)} 只 · {_esc(diff_str)} · 现价截至 {_esc(mod2.get('price_date'))}</p>
    </div>
    <div class="kpi-pills">
      <span class="kpi-pill">入选 <strong>{len(picks)}</strong> 只</span>
      <span class="kpi-pill">站上 EMA30 <strong>{mod2.get('above_ema30_count', 0)}/{len(picks)}</strong></span>
    </div>
  </div>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>标的</th><th>状态</th><th class="num">连榜</th><th class="num">动量2号分</th><th class="num">14周涨幅</th><th class="num">收盘</th><th class="num">日涨跌</th><th>EMA30</th></tr></thead>
      <tbody>{pick_rows}</tbody>
    </table>
  </div>
  {exit_html}
  <details class="fold">
    <summary>展开完整景气精选池透明视图（{len(pool)} 只）</summary>
    <div class="tbl-wrap">
      <table>
        <thead><tr><th class="num">景气排名</th><th>标的</th><th class="num">景气分</th><th class="num">收盘</th><th class="num">日涨跌</th><th>EMA30</th></tr></thead>
        <tbody>{pool_rows}</tbody>
      </table>
    </div>
  </details>
</section>
"""


def _render_macro_card(item: Mapping[str, Any]) -> str:
    sym = _esc(item.get("symbol"))
    if item.get("status") != "ok":
        return f"""
<div class="macro-card degraded">
  <div class="mc-top"><strong>{sym}</strong><span class="badge b-warn-dn">{_esc(item.get('status'))}</span></div>
  <p class="muted" style="margin-top:8px">⚠️ {_esc(item.get('reason'))}</p>
</div>
"""
    s = item.get("summary") or {}
    rd = item.get("red_diamond") or {}
    events = s.get("trend_events") or []
    ev_html = "".join(f"<span class='badge b-climax'>🚨 {_esc(e)}</span>" for e in events)
    if s.get("ext_new_panic"):
        ev_html += "<span class='badge b-panic'>🚨 当根新进恐慌急杀</span>"
    if s.get("exit_dn_ext"):
        ev_html += "<span class='badge b-deep'>止跌(-2.5σ防抖)</span>"
    if s.get("exit_up_ext"):
        ev_html += "<span class='badge b-climax'>退潮(+2.5σ防抖)</span>"

    rd_map = {
        "none": "近30日无红菱形",
        "first_today": "🚨 本波首颗红菱形（当根触发）",
        "subsequent": f"非首枪（首颗 {_esc(rd.get('first_date'))}，本波共 {rd.get('count_in_wave')} 颗）",
        "unconfirmed_first": f"首次未确认（窗内无翻多重置，最早 {_esc(rd.get('first_date'))}）",
    }
    rd_txt = rd_map.get(rd.get("status", "none"), "—")
    vol_txt = (
        f"RVOL {_fmt_num(s.get('vol_rvol'))}x ({_fmt_num(s.get('vol_z_score'), signed=True, digits=1, suffix='σ')})"
        + (f" · 🚨 {_esc(s.get('vol_spike_dir'))}" if s.get("vol_is_spike") else "")
        if s.get("vol_ready")
        else "放量基线历史不足"
    )
    return f"""
<div class="macro-card">
  <div class="mc-top">
    <div>
      <strong class="mc-sym">{sym}</strong>
      <span class="mc-px">{_fmt_num(item.get('close'))}</span>
      <span class="mc-ret {_ret_cls(item.get('ret_1d_pct'))}">{_fmt_pct(item.get('ret_1d_pct'))}</span>
    </div>
    <span class="badge {_sync_badge_cls(s.get('sync_state'))}">{_esc(s.get('sync_state') or '历史不足')}</span>
  </div>
  <div class="mc-meta">日期 {_esc(s.get('bar_date'))} · 来源 {_esc(item.get('source'))}</div>
  {f'<div class="mc-events">{ev_html}</div>' if ev_html else ''}
  <dl class="kv-grid">
    <dt>Supertrend</dt><dd>{_esc(s.get('st_dir'))} · 逆转价 {_fmt_num(s.get('st_val'))}</dd>
    <dt>奶牛通道</dt><dd>{_esc(s.get('cow_dir'))} · 上/下沿 {_fmt_num(s.get('cow_upper'))} / {_fmt_num(s.get('cow_lower'))}</dd>
    <dt>原版偏离 D</dt><dd>{_fmt_num(s.get('d_val'), signed=True)}（2Y分位 {_fmt_num(s.get('d_pct'), digits=1, suffix='%')}）</dd>
    <dt>Extremity v6.1</dt><dd><span class="badge {_ext_badge_cls(s.get('ext_state_code'))}">{_esc(s.get('ext_state_label') or '历史不足')}</span></dd>
    <dt>位置 Z / 速度 S</dt><dd>Z {_fmt_num(s.get('z_sigma_signed'), signed=True, suffix='σ')}（分位 {_fmt_num(s.get('z_rank'), digits=1, suffix='%')}） · S {_fmt_num(s.get('s_ext_pct'), signed=True, digits=0, suffix='%极值')}</dd>
    <dt>30日红菱形</dt><dd>{rd_txt}</dd>
    <dt>成交量 RVOL</dt><dd>{vol_txt}</dd>
  </dl>
</div>
"""


def _render_module_3(mod3: Mapping[str, Any], ai_overlay: Mapping[str, Any] | None) -> str:
    # 3a. Active holdings trailing stop
    aps = mod3.get("active_positions") or []
    ah_meta = ((mod3.get("vol_env") or {}).get("active_holdings_meta")) or {}
    if aps:
        ap_rows = ""
        for ap in aps:
            s = ap.get("summary") or {}
            act = ap.get("stop_action") or "—"
            act_cls = "b-panic" if "双破" in act else ("b-climax" if "清一半" in act else "b-bull")
            ap_rows += (
                f"<tr>"
                f"<td><strong>{_esc(ap.get('ticker'))}</strong> <span class='muted'>{_esc(ap.get('market'))}</span></td>"
                f"<td>{_esc(ap.get('category'))}</td>"
                f"<td><span class='badge {act_cls}'>{_esc(act)}</span></td>"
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
            msg = f"已识别主动仓候选（{names}），待 AGY 经 TradingView 拉取已复权 K 线后生成双轨止损读数。"
        else:
            msg = f"主动仓台账未加载（status={_esc(ah_status)} {_esc(ah_meta.get('reason'))}）。"
        active_html = f'<div class="sub-block"><h3>3a. 30% 主动进攻仓双轨移动止损台账</h3><p class="muted">{msg}</p></div>'

    # 3b. Macro 4 benchmarks
    bench_cards = "".join(_render_macro_card(b) for b in (mod3.get("benchmarks") or []))

    # 3c. Market temperature: M2 + C6 + Vol Env
    m2 = mod3.get("volume_concentration") or {}
    if m2.get("available"):
        m2_rows = "".join(
            f"<li><strong>{_esc(r.get('label') or r.get('metric'))}</strong>：{_esc(r.get('value'))} <span class='muted'>{_esc(r.get('note') or r.get('pctile') or '')}</span></li>"
            for r in (m2.get("rows") or [])
        )
        m2_html = (
            f"<div class='temp-card'><h4>M2 · 美股成交集中度（截至 {_esc(m2.get('as_of'))}）</h4>"
            f"<div class='regime-tag'>{_esc(m2.get('regime') or m2.get('headline') or '已计算')}</div>"
            f"<ul class='compact-list'>{m2_rows or '<li class=muted>见底层明细</li>'}</ul></div>"
        )
    else:
        m2_html = f"<div class='temp-card'><h4>M2 · 美股成交集中度</h4><p class='muted'>⚠️ {_esc(m2.get('reason'))}</p></div>"

    c6 = mod3.get("crypto_breadth") or {}
    if c6.get("available"):
        c6_badge = "<span class='badge b-panic'>🚨 极弱 ≥ 50%</span>" if c6.get("weak_alert") else "<span class='badge b-neutral'>常态</span>"
        c6_html = f"""
<div class="temp-card">
  <h4>C6 · Crypto 日线 PMARP 宽度（{_esc(c6.get('as_of'))} UTC） {c6_badge}</h4>
  <ul class="compact-list">
    <li><strong>有效合约</strong>：{_esc(c6.get('valid_count'))} / {_esc(c6.get('eligible_count'))}</li>
    <li><strong>极弱占比</strong>：{_fmt_pct(c6.get('weak_pct'), signed=False)}（{_esc(c6.get('weak_count'))} 只 · 1年分位 {_fmt_num(c6.get('weak_percentile'), digits=1, suffix='%')}）</li>
    <li><strong>极强占比</strong>：{_fmt_pct(c6.get('strong_pct'), signed=False)}（{_esc(c6.get('strong_count'))} 只 · 1年分位 {_fmt_num(c6.get('strong_percentile'), digits=1, suffix='%')}）</li>
  </ul>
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
  <h4>跨市场波动率与恐慌环境（2Y分位）</h4>
  <ul class="compact-list">
    <li><strong>VIX</strong>：{_fmt_num(vix.get('value'))}（{_fmt_num(vix.get('chg_1d'), signed=True)} · 分位 {_fmt_num(vix.get('pct_2y'), digits=1, suffix='%')}）</li>
    <li><strong>CNN 恐慌贪婪</strong>：{_fmt_num(fg.get('score'), digits=1)} {_esc(fg.get('rating_cn'))}（分位 {_fmt_num(fg.get('pct_2y'), digits=1, suffix='%')}）</li>
    <li><strong>BTC DVOL</strong>：{_fmt_num(btc_v.get('dvol'))}（{_fmt_num(btc_v.get('dvol_1d_chg'), signed=True)} · 分位 {_fmt_num(btc_v.get('dvol_2y_pct'), digits=1, suffix='%')}）</li>
    <li><strong>SOXX HV20</strong>：{_fmt_num(soxx_v.get('hv20'), digits=1, suffix='%')}（{_esc(soxx_v.get('as_of_date'))}）</li>
  </ul>
</div>
"""
    else:
        ve_html = f"<div class='temp-card'><h4>跨市场波动率与恐慌环境</h4><p class='muted'>⚠️ {_esc(ve.get('reason'))}</p></div>"

    # 3d. Strategy Decision (D2) + Semiconductor Options (D4) at the END of Module 3
    semi = mod3.get("semi_vol") or {}
    if semi.get("available"):
        s_rows = ""
        for r in semi.get("rows") or []:
            iv_flag = " ⚠️STALE" if r.get("iv_status") and r.get("iv_status") != "FRESH" else ""
            s_rows += (
                f"<tr>"
                f"<td><strong>{_esc(r.get('symbol'))}</strong></td>"
                f"<td class='num'>{_fmt_num(r.get('close'))}</td>"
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
  <thead><tr><th>标的</th><th class="num">收盘</th><th class="num">5D</th><th class="num">20D</th><th class="num">IV30</th><th class="num">HV20</th><th class="num">IV-HV</th><th class="num">IVR / IVP</th><th>财报窗</th></tr></thead>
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
            "<p class='muted'>（纯 Python 试跑模式；正式 AGY 晨报运行时将由大模型结合上方确定性指标自动生成拍板与奶牛/余人读数。）</p></div>"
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
            "<p class='muted'>（纯 Python 试跑模式；正式 AGY 晨报运行时将结合上方波动率表与 /options 框架生成 🟢/🟡/🔴 结论与 2–4 个期权组合思路。）</p></div>"
        )

    return f"""
<section id="mod3" class="card">
  <div class="sec-head">
    <div>
      <h2>3. 大盘交易指标（D2 + M1 融合 · 含 M2 / C6 / D4 期权）</h2>
      <p class="sub">统一采用 TradingView 锁定口径（Supertrend+奶牛通道 v16.0 · Extremity v6.1 · Vol+RVOL 120d/2σ）；期权与决策拍板置于本板块末尾。</p>
    </div>
  </div>
  {active_html}
  <div class="sub-block">
    <h3>3b. 核心大盘标的四维技术面板（BTC / QQQ / SOXX / SPY）</h3>
    <div class="macro-grid">{bench_cards}</div>
  </div>
  <div class="sub-block">
    <h3>3c. 市场温度与集中度（M2 成交集中度 · C6 Crypto 宽度 · 跨市场波动率）</h3>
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
    trends = mod4.get("trend_triggered") or []
    exts = mod4.get("extremity_active") or []
    splits = mod4.get("split_flagged") or []
    shorts = mod4.get("unready_short") or []

    tr_rows = ""
    for r in trends:
        evs = " ".join(f"<span class='badge b-climax'>{_esc(e)}</span>" for e in (r.get("trend_events") or []))
        vol_tag = f"🚨 {_esc(r.get('vol_spike_dir'))} ({_fmt_num(r.get('vol_z_score'), signed=True, digits=1, suffix='σ')})" if r.get("vol_is_spike") else (
            f"{_fmt_num(r.get('vol_rvol'))}x" if r.get("vol_rvol") is not None else "—"
        )
        tr_rows += (
            f"<tr>"
            f"<td class='num'>#{_esc(r.get('dv_rank'))}</td>"
            f"<td><strong>{_esc(r.get('symbol'))}</strong></td>"
            f"<td class='muted'>{_esc(r.get('l2_label'))}</td>"
            f"<td class='num'>{_fmt_num(r.get('close'))}</td>"
            f"<td class='num {_ret_cls(r.get('ret_1d_pct'))}'>{_fmt_pct(r.get('ret_1d_pct'))}</td>"
            f"<td class='num'>{_fmt_dv(r.get('dv_usd'))}</td>"
            f"<td>{evs}</td>"
            f"<td><span class='badge {_sync_badge_cls(r.get('sync_state'))}'>{_esc(r.get('sync_state') or '—')}</span></td>"
            f"<td class='num'>{_fmt_num(r.get('st_val'))}</td>"
            f"<td>{vol_tag}</td>"
            f"</tr>"
        )
    if not tr_rows:
        tr_rows = "<tr><td colspan='10' class='muted'>当日 Top 100 活跃美股无新触发趋势事件</td></tr>"

    ext_rows = ""
    for r in exts:
        tags = []
        if r.get("ext_new_panic"):
            tags.append("<span class='badge b-panic'>🚨新进</span>")
        if r.get("exit_dn_ext"):
            tags.append("<span class='badge b-deep'>止跌</span>")
        if r.get("exit_up_ext"):
            tags.append("<span class='badge b-climax'>退潮</span>")
        vol_tag = f"🚨 {_fmt_num(r.get('vol_z_score'), signed=True, digits=1, suffix='σ')}" if r.get("vol_is_spike") else (
            f"{_fmt_num(r.get('vol_rvol'))}x" if r.get("vol_rvol") is not None else "—"
        )
        ext_rows += (
            f"<tr>"
            f"<td class='num'>#{_esc(r.get('dv_rank'))}</td>"
            f"<td><strong>{_esc(r.get('symbol'))}</strong></td>"
            f"<td class='muted'>{_esc(r.get('l2_label'))}</td>"
            f"<td><span class='badge {_ext_badge_cls(r.get('ext_state_code'))}'>{_esc(r.get('ext_state_label'))}</span> {' '.join(tags)}</td>"
            f"<td class='num'>{_fmt_num(r.get('z_sigma_signed'), signed=True, suffix='σ')}</td>"
            f"<td class='num'>{_fmt_num(r.get('z_rank'), digits=1, suffix='%')}</td>"
            f"<td class='num'>{_fmt_num(r.get('s_ext_pct'), signed=True, digits=0, suffix='%')}</td>"
            f"<td class='num {_ret_cls(r.get('ret_1d_pct'))}'>{_fmt_pct(r.get('ret_1d_pct'))}</td>"
            f"<td>{vol_tag}</td>"
            f"</tr>"
        )
    if not ext_rows:
        ext_rows = "<tr><td colspan='9' class='muted'>当日 Top 100 活跃美股全部处于常态区间（定性码 = 0）</td></tr>"

    gate_items = []
    for sp in splits:
        gate_items.append(
            f"<li><strong>{_esc(sp.get('symbol'))}</strong>（成交额 #{_esc(sp.get('dv_rank'))}）："
            f"⚠️ 已隔离（{_esc(sp.get('date'))} {_esc(sp.get('reason'))}，不报假信号）</li>"
        )
    for sh in shorts:
        gate_items.append(
            f"<li><strong>{_esc(sh.get('symbol'))}</strong>（成交额 #{_esc(sh.get('dv_rank'))}）："
            f"ℹ️ {_esc(sh.get('reason'))}</li>"
        )
    gate_html = ""
    if gate_items:
        gate_html = (
            f"<details class='fold'><summary>数据门控与历史不足透明清单（拆股隔离 {len(splits)} 只 · 短历史 {len(shorts)} 只）</summary>"
            f"<ul class='compact-list'>{''.join(gate_items)}</ul></details>"
        )

    return f"""
<section id="mod4" class="card">
  <div class="sec-head">
    <div>
      <h2>4. 个股交易指标（当日美股成交额前 {mod4.get('universe_size', 100)}）</h2>
      <p class="sub">交易日 {_esc(mod4.get('as_of'))} · 仅含美股正股（已剔除 ETF） · 与 D2 同口径 · 已过未复权拆股断层门控</p>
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
      <thead><tr><th class="num">额排</th><th>标的</th><th>L2 主题</th><th class="num">收盘</th><th class="num">日涨跌</th><th class="num">成交额</th><th>当日触发事件</th><th>当前共振</th><th class="num">ST逆转价</th><th>放量</th></tr></thead>
      <tbody>{tr_rows}</tbody>
    </table></div>
  </div>

  <div class="sub-block">
    <h3>4b. 极端状态列表（Extremity v6.1 盘面定性码 ≠ 0）</h3>
    <div class="tbl-wrap"><table>
      <thead><tr><th class="num">额排</th><th>标的</th><th>L2 主题</th><th>盘面定性</th><th class="num">位置 Z(σ)</th><th class="num">2Y分位</th><th class="num">速度 S(%极值)</th><th class="num">日涨跌</th><th>放量</th></tr></thead>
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

    bubble_data_js = _safe_json_for_script({
        "as_of": mod1.get("as_of"),
        "crowding_as_of": mod1.get("crowding_as_of"),
        "l2": mod1.get("l2") or [],
        "cross": mod1.get("cross") or [],
    })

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
    --line: #E5E7EB;
    --accent: #0F172A;
    --pos: #059669;
    --neg: #DC2626;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 0; background: var(--bg); color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", Arial, sans-serif;
    font-size: 14px; line-height: 1.55;
  }}
  .wrap {{ max-width: 1280px; margin: 0 auto; padding: 18px 20px 56px; }}
  header.topbar {{
    position: sticky; top: 0; z-index: 20;
    background: rgba(250, 249, 246, 0.94); backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--line); padding: 12px 20px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  }}
  .brand {{ font-size: 18px; font-weight: 700; letter-spacing: -0.01em; }}
  .brand small {{ font-weight: 500; color: var(--muted); font-size: 13px; margin-left: 8px; }}
  nav.jump {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  nav.jump a {{
    text-decoration: none; color: var(--ink); background: #FFF; border: 1px solid var(--line);
    padding: 5px 11px; border-radius: 999px; font-size: 12.5px; font-weight: 500;
  }}
  nav.jump a:hover {{ background: #F1F5F9; }}
  .alert-banner {{
    background: #FEF2F2; border: 1px solid #FCA5A5; border-left: 4px solid #DC2626;
    color: #991B1B; border-radius: 10px; padding: 12px 16px; margin-bottom: 16px;
  }}
  .alert-banner ul {{ margin: 0; padding-left: 18px; }}
  .card {{
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 20px 22px; margin-bottom: 18px; box-shadow: 0 1px 2px rgba(15,23,42,0.03);
  }}
  h2 {{ margin: 0 0 4px; font-size: 17px; font-weight: 700; }}
  h3 {{ margin: 16px 0 10px; font-size: 14.5px; font-weight: 700; color: #0F172A; }}
  h4 {{ margin: 0 0 8px; font-size: 13.5px; font-weight: 700; }}
  .sub {{ margin: 0; color: var(--muted); font-size: 12.5px; }}
  .sec-head {{ display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 14px; }}
  .controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
  .seg {{ display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; background: #F8FAFC; }}
  .seg-btn {{
    border: none; background: transparent; padding: 6px 11px; font-size: 12.5px; cursor: pointer;
    color: var(--muted); font-weight: 600;
  }}
  .seg-btn.active {{ background: #0F172A; color: #FFF; }}
  .chk-wrap {{ font-size: 12.5px; color: var(--ink); display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }}
  .search-inp {{
    border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; font-size: 12.5px; width: 175px; background: #FFF;
  }}
  .summary-strip {{
    display: flex; flex-direction: column; gap: 6px; padding: 10px 12px;
    background: #F8FAFC; border: 1px solid var(--line); border-radius: 10px; margin-bottom: 14px;
  }}
  .strip-lbl {{ font-size: 12px; font-weight: 600; color: var(--muted); margin-right: 4px; }}
  .mini-chip {{
    border: 1px solid var(--line); background: #FFF; border-radius: 999px;
    padding: 2px 9px; margin: 2px 4px 2px 0; font-size: 12px; cursor: pointer; font-weight: 500;
  }}
  .mini-chip.pos {{ color: #047857; border-color: #A7F3D0; background: #ECFDF5; }}
  .mini-chip.neg {{ color: #B91C1C; border-color: #FECACA; background: #FEF2F2; }}
  .bubble-layout {{ display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(300px, 1fr); gap: 16px; align-items: start; }}
  @media (max-width: 960px) {{ .bubble-layout {{ grid-template-columns: 1fr; }} }}
  .bubble-stage {{ border: 1px solid var(--line); border-radius: 12px; background: #FCFCFA; padding: 10px; }}
  #bubble-svg {{ width: 100%; height: auto; display: block; }}
  .bubble-node {{ cursor: pointer; transition: opacity 0.12s ease; }}
  .bubble-node:hover {{ opacity: 0.88; }}
  .legend-bar {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-top: 8px; font-size: 11.5px; color: var(--muted); }}
  .lg-item {{ display: inline-flex; align-items: center; gap: 4px; }}
  .dot {{ width: 10px; height: 10px; border-radius: 50%; display: inline-block; }}
  .dot.ring {{ background: transparent; border: 2.5px solid #D97706; }}
  .detail-pane {{
    border: 1px solid var(--line); border-radius: 12px; background: #FFF; padding: 14px;
    max-height: 610px; overflow-y: auto;
  }}
  .empty-detail {{ color: var(--muted); padding: 36px 12px; text-align: center; font-size: 13px; }}
  .kpi-pills {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .kpi-pill {{ background: #F8FAFC; border: 1px solid var(--line); border-radius: 999px; padding: 4px 10px; font-size: 12px; }}
  .tbl-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.8px; font-variant-numeric: tabular-nums; }}
  th, td {{ padding: 7px 9px; border-bottom: 1px solid #F1F5F9; text-align: left; white-space: nowrap; }}
  th {{ font-weight: 600; color: var(--muted); background: #F8FAFC; font-size: 12px; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .pos {{ color: var(--pos); font-weight: 600; }}
  .neg {{ color: var(--neg); font-weight: 600; }}
  .muted {{ color: var(--muted); }}
  .badge {{ display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11.5px; font-weight: 600; }}
  .b-bull {{ background: #ECFDF5; color: #047857; border: 1px solid #A7F3D0; }}
  .b-bear {{ background: #FEF2F2; color: #B91C1C; border: 1px solid #FECACA; }}
  .b-neutral {{ background: #F1F5F9; color: #475569; border: 1px solid #CBD5E1; }}
  .b-panic {{ background: #FFE4E6; color: #BE123C; border: 1px solid #FDA4AF; }}
  .b-deep {{ background: #D1FAE5; color: #047857; border: 1px solid #6EE7B7; }}
  .b-warn-dn {{ background: #ECFEFF; color: #0E7490; border: 1px solid #A5F3FC; }}
  .b-fake {{ background: #FEF3C7; color: #B45309; border: 1px solid #FCD34D; }}
  .b-slow {{ background: #F3E8FF; color: #6D28D9; border: 1px solid #D8B4FE; }}
  .b-climax {{ background: #FFEDD5; color: #C2410C; border: 1px solid #FDBA74; }}
  .macro-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }}
  .macro-card {{ border: 1px solid var(--line); border-radius: 12px; padding: 14px; background: #FCFCFA; }}
  .macro-card.degraded {{ background: #FFFBEB; border-color: #FDE68A; }}
  .mc-top {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }}
  .mc-sym {{ font-size: 16px; margin-right: 6px; }}
  .mc-px {{ font-weight: 600; font-variant-numeric: tabular-nums; margin-right: 5px; }}
  .mc-ret {{ font-size: 12.5px; }}
  .mc-meta {{ font-size: 11.5px; color: var(--muted); margin: 3px 0 8px; }}
  .mc-events {{ display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }}
  .kv-grid {{ display: grid; grid-template-columns: 96px 1fr; gap: 4px 8px; margin: 0; font-size: 12.2px; }}
  .kv-grid dt {{ color: var(--muted); }}
  .kv-grid dd {{ margin: 0; font-variant-numeric: tabular-nums; }}
  .temp-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(270px, 1fr)); gap: 12px; }}
  .temp-card {{ border: 1px solid var(--line); border-radius: 12px; padding: 13px 15px; background: #F8FAFC; }}
  .regime-tag {{ font-weight: 700; color: #0F172A; margin-bottom: 6px; font-size: 13px; }}
  .compact-list {{ margin: 6px 0 0; padding-left: 17px; font-size: 12.5px; }}
  .compact-list li {{ margin-bottom: 4px; }}
  .ai-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; margin-top: 12px; }}
  .ai-box {{ border: 1px solid #CBD5E1; border-left: 4px solid #0F172A; border-radius: 10px; padding: 13px 15px; background: #F8FAFC; }}
  .ai-box.placeholder {{ border-style: dashed; border-left-style: solid; border-left-color: #94A3B8; background: #FAF9F6; }}
  .ai-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }}
  .fold {{ margin-top: 12px; border: 1px solid var(--line); border-radius: 10px; padding: 8px 12px; background: #FAF9F6; }}
  .fold summary {{ cursor: pointer; font-weight: 600; font-size: 12.5px; color: #334155; }}
  .note-line {{ margin-top: 10px; font-size: 12.8px; padding: 8px 11px; background: #FFFBEB; border: 1px solid #FDE68A; border-radius: 8px; }}
  .warn-box {{ background: #FFFBEB; border: 1px solid #FDE68A; padding: 10px 12px; border-radius: 8px; color: #92400E; }}
  footer {{ text-align: center; color: var(--muted); font-size: 12px; margin-top: 24px; }}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">未来资本 · 统一晨报 <small>{_esc(as_of)} · 纯确定性指标 + AGY 策略层</small></div>
  <nav class="jump">
    <a href="#mod1">1. 主题泡泡图</a>
    <a href="#mod2">2. 景气动量</a>
    <a href="#mod3">3. 大盘与期权</a>
    <a href="#mod4">4. Top100 个股</a>
  </nav>
</header>
<main class="wrap">
  {_render_top_alerts(payload)}
  {_render_module_1(mod1)}
  {_render_module_2(mod2)}
  {_render_module_3(mod3, ai_overlay)}
  {_render_module_4(mod4)}
  <footer>生成时间 {_esc(payload.get('generated_at_utc'))} · 仅供量化信号与盘口结构参考，不构成投资建议 · 无私密净值金额</footer>
</main>
<script>
const BUBBLE_DATA = {bubble_data_js};
let currentTier = 'l2';
let currentWeight = 'eq';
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
function retColor(pct) {{
  if (pct == null || !isFinite(pct)) return {{ fill: '#E2E8F0', ink: '#334155' }};
  if (pct >= 3.0) return {{ fill: '#059669', ink: '#FFFFFF' }};
  if (pct >= 1.5) return {{ fill: '#34D399', ink: '#064E3B' }};
  if (pct >= 0.3) return {{ fill: '#BBF7D0', ink: '#065F46' }};
  if (pct > -0.3) return {{ fill: '#F1F5F9', ink: '#334155' }};
  if (pct > -1.5) return {{ fill: '#FECACA', ink: '#7F1D1D' }};
  if (pct > -3.0) return {{ fill: '#F87171', ink: '#FFFFFF' }};
  return {{ fill: '#DC2626', ink: '#FFFFFF' }};
}}

function packCircles(items, W, H) {{
  if (!items.length) return [];
  const maxDv = Math.max(...items.map(d => d.total_dv_usd || 1));
  const minR = items.length <= 16 ? 42 : 24;
  const maxR = items.length <= 16 ? 88 : 58;
  const nodes = items.map((d, idx) => {{
    const ratio = Math.sqrt(Math.max(d.total_dv_usd || 0, 0) / maxDv);
    const r = minR + ratio * (maxR - minR);
    const angle = idx * 2.399963229728653;
    const dist = 12 * Math.sqrt(idx + 1);
    return {{ data: d, r, x: W / 2 + dist * Math.cos(angle), y: H / 2 + dist * Math.sin(angle) }};
  }});
  nodes.sort((a, b) => b.r - a.r);
  const pad = 4;
  for (let iter = 0; iter < 160; iter++) {{
    for (let i = 0; i < nodes.length; i++) {{
      const a = nodes[i];
      a.x += (W / 2 - a.x) * 0.035;
      a.y += (H / 2 - a.y) * 0.055;
      for (let j = i + 1; j < nodes.length; j++) {{
        const b = nodes[j];
        let dx = b.x - a.x, dy = b.y - a.y;
        let dist = Math.hypot(dx, dy) || 0.01;
        const minDist = a.r + b.r + pad;
        if (dist < minDist) {{
          const push = (minDist - dist) * 0.5;
          const ux = dx / dist, uy = dy / dist;
          a.x -= ux * push; a.y -= uy * push;
          b.x += ux * push; b.y += uy * push;
        }}
      }}
    }}
  }}
  // Fit cleanly inside SVG viewBox
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for (const n of nodes) {{
    minX = Math.min(minX, n.x - n.r); maxX = Math.max(maxX, n.x + n.r);
    minY = Math.min(minY, n.y - n.r); maxY = Math.max(maxY, n.y + n.r);
  }}
  const bw = Math.max(1, maxX - minX), bh = Math.max(1, maxY - minY);
  const scale = Math.min((W - 24) / bw, (H - 24) / bh, 1.15);
  const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
  for (const n of nodes) {{
    n.x = W / 2 + (n.x - cx) * scale;
    n.y = H / 2 + (n.y - cy) * scale;
    n.r = Math.max(16, n.r * scale);
  }}
  return nodes;
}}

function setTier(t) {{
  currentTier = t;
  document.getElementById('btn-l2').classList.toggle('active', t === 'l2');
  document.getElementById('btn-cross').classList.toggle('active', t === 'cross');
  selectedId = null;
  renderBubbles();
}}
function setWeight(w) {{
  currentWeight = w;
  document.getElementById('btn-eq').classList.toggle('active', w === 'eq');
  document.getElementById('btn-dv').classList.toggle('active', w === 'dv');
  renderBubbles();
}}
function selectBucketById(bid, tier) {{
  if (tier && tier !== currentTier) setTier(tier);
  selectedId = bid;
  renderBubbles();
  const list = BUBBLE_DATA[currentTier] || [];
  const item = list.find(x => x.basket_id === bid);
  if (item) renderDetail(item);
}}

function renderDetail(b) {{
  const pane = document.getElementById('bucket-detail');
  const pct = currentWeight === 'eq' ? b.avg_ret_1d_pct : b.dv_weighted_ret_1d_pct;
  const crowdStr = b.crowd_covered
    ? `拥挤度 <strong>${{b.crowding != null ? b.crowding.toFixed(2) : '—'}}</strong> · CoMo <strong>${{b.s_como != null ? b.s_como.toFixed(2) : '—'}}</strong> (${{escHtml(b.crowd_state_label || '已覆盖')}})`
    : '<span class="muted">未纳入周度27组拥挤度覆盖</span>';
  const rows = (b.members || []).map(m => {{
    const cls = m.ret_1d_pct > 0 ? 'pos' : (m.ret_1d_pct < 0 ? 'neg' : 'muted');
    const warn = m.split_suspect ? ' <span class="badge b-fake">⚠️拆股待核</span>' : '';
    return `<tr><td><strong>${{escHtml(m.symbol)}}</strong>${{warn}}</td><td class="num">${{m.close != null ? m.close.toFixed(2) : '—'}}</td><td class="num ${{cls}}">${{fmtPct(m.ret_1d_pct)}}</td><td class="num">${{fmtDv(m.dv_usd)}}</td></tr>`;
  }}).join('');
  pane.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px">
      <h3 style="margin:0">${{escHtml(b.label_zh)}}</h3>
      <span class="${{pct > 0 ? 'pos' : (pct < 0 ? 'neg' : 'muted')}}" style="font-size:16px;font-weight:700">${{fmtPct(pct)}}</span>
    </div>
    <div class="sub" style="margin-bottom:8px">${{escHtml(b.parent_l1)}} · 成分 ${{b.member_count}} 只（涨 ${{b.up_count}} / 跌 ${{b.down_count}}） · 总成交额 ${{fmtDv(b.total_dv_usd)}}</div>
    <div style="padding:8px 10px;background:#F8FAFC;border:1px solid #E5E7EB;border-radius:8px;font-size:12.5px;margin-bottom:10px">${{crowdStr}}</div>
    <div class="tbl-wrap"><table>
      <thead><tr><th>成分股</th><th class="num">收盘</th><th class="num">日涨跌</th><th class="num">成交额</th></tr></thead>
      <tbody>${{rows}}</tbody>
    </table></div>`;
}}

function renderBubbles() {{
  const svg = document.getElementById('bubble-svg');
  const onlyCrowd = document.getElementById('chk-crowd').checked;
  const q = (document.getElementById('search-box').value || '').trim().toLowerCase();
  let items = (BUBBLE_DATA[currentTier] || []).slice();
  if (onlyCrowd) items = items.filter(b => b.crowd_covered);
  if (q) {{
    items = items.filter(b =>
      (b.label_zh || '').toLowerCase().includes(q) ||
      (b.basket_id || '').toLowerCase().includes(q) ||
      (b.members || []).some(m => (m.symbol || '').toLowerCase().includes(q))
    );
  }}
  const nodes = packCircles(items, 960, 560);
  if (!nodes.length) {{
    svg.innerHTML = '<text x="480" y="280" text-anchor="middle" fill="#64748B" font-size="15">无匹配主题桶</text>';
    return;
  }}
  const parts = nodes.map(n => {{
    const b = n.data;
    const pct = currentWeight === 'eq' ? b.avg_ret_1d_pct : b.dv_weighted_ret_1d_pct;
    const c = retColor(pct);
    const isSel = selectedId === b.basket_id;
    const isHighCrowd = b.crowd_covered && ((b.crowding != null && b.crowding >= 7.5) || b.crowd_state === 'RED');
    const stroke = isSel ? '#0F172A' : (isHighCrowd ? '#D97706' : 'rgba(15,23,42,0.12)');
    const sw = isSel ? 3.2 : (isHighCrowd ? 2.6 : 1.0);
    const shortName = (b.label_zh || '').replace(/（.*?）/g, '').slice(0, n.r >= 38 ? 8 : 5);
    const fs1 = Math.max(9.5, Math.min(13, n.r * 0.27));
    const fs2 = Math.max(9, Math.min(11.5, n.r * 0.24));
    const crowdSub = (b.crowd_covered && n.r >= 34)
      ? `<text x="${{n.x.toFixed(1)}}" y="${{(n.y + fs2 * 1.45).toFixed(1)}}" text-anchor="middle" fill="${{c.ink}}" opacity="0.88" font-size="${{Math.max(8.5, fs2 - 1.5).toFixed(1)}}">拥${{b.crowding != null ? b.crowding.toFixed(1) : '-'}} · C${{b.s_como != null ? b.s_como.toFixed(1) : '-'}}</text>`
      : '';
    return `<g class="bubble-node" onclick="selectBucketById('${{escHtml(b.basket_id)}}')">
      <title>${{escHtml(b.label_zh)}} | ${{fmtPct(pct)}} | 成交额 ${{fmtDv(b.total_dv_usd)}}${{b.crowd_covered ? ' | 拥挤 ' + b.crowding + ' / CoMo ' + b.s_como : ''}}</title>
      <circle cx="${{n.x.toFixed(1)}}" cy="${{n.y.toFixed(1)}}" r="${{n.r.toFixed(1)}}" fill="${{c.fill}}" stroke="${{stroke}}" stroke-width="${{sw}}" />
      <text x="${{n.x.toFixed(1)}}" y="${{(n.y - (crowdSub ? 4 : 1)).toFixed(1)}}" text-anchor="middle" fill="${{c.ink}}" font-weight="700" font-size="${{fs1.toFixed(1)}}">${{escHtml(shortName)}}</text>
      <text x="${{n.x.toFixed(1)}}" y="${{(n.y + fs1 * 0.95).toFixed(1)}}" text-anchor="middle" fill="${{c.ink}}" font-weight="600" font-size="${{fs2.toFixed(1)}}">${{fmtPct(pct)}}</text>
      ${{crowdSub}}
    </g>`;
  }});
  svg.innerHTML = parts.join('');
  if (!selectedId && nodes.length) {{
    selectedId = nodes[0].data.basket_id;
    renderDetail(nodes[0].data);
  }}
}}

renderBubbles();
</script>
</body>
</html>
"""
