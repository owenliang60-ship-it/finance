"""Self-contained paper-light interactive HTML renderer for the Crypto Unified Weekly Report (OWE-56).

Design invariants:
- White / paper-light theme (#FAF9F6 / #FFFFFF + #1C1F24 ink), zero external CDN, zero host CSS vars.
- All embedded JSON escaped via `_safe_json` (prevents `</script>`, `<!--`, U+2028/U+2029 injection).
- Zero personal net worth or dollar position amounts.
"""
from __future__ import annotations

import html
import json
import math
from typing import Any, Mapping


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


def _fmt_num(val: float | None, *, digits: int = 2, signed: bool = False, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val > 0) else ""
    return f"{sign}{val:.{digits}f}{suffix}"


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
        parts.append('<ul class="ai-bullets">' + "".join(f"<li>{_esc(b)}</li>" for b in bullets) + "</ul>")
    if risk_note:
        parts.append(f'<div class="ai-risk"><strong>下周关注：</strong>{_esc(risk_note)}</div>')
    parts.append("</section>")
    return "\n".join(parts)


def _render_rvol_section(payload: Mapping[str, Any]) -> str:
    rvol = payload.get("rvol") or {}
    top20 = rvol.get("top20") or []
    max_sigma = max((abs(float(r.get("sigma") or 0.0)) for r in top20), default=1.0) or 1.0
    max_vol = max((float(r.get("quote_volume") or 0.0) for r in top20), default=1.0) or 1.0
    max_log_vol = math.log10(max(max_vol, 10.0))

    rows_html = []
    for r in top20:
        sig = float(r.get("sigma") or 0.0)
        sig_w = min(100.0, max(0.0, (max(sig, 0.0) / max_sigma) * 100.0))
        qv = float(r.get("quote_volume") or 0.0)
        vol_w = min(100.0, max(4.0, (math.log10(max(qv, 10.0)) / max_log_vol) * 100.0)) if qv > 0 else 0.0
        rows_html.append(
            f"<tr>"
            f'<td class="num">#{_esc(r.get("rank"))}</td>'
            f'<td class="sym">{_esc(r.get("label") or r.get("symbol"))}</td>'
            f'<td class="num"><strong>{_esc(_fmt_num(r.get("score"), digits=2))}</strong></td>'
            f'<td class="bar-cell">'
            f'<div class="bar-top"><span>{_esc(_fmt_num(r.get("sigma"), digits=2, signed=True, suffix="σ"))}</span></div>'
            f'<div class="bar-track"><div class="bar-fill bar-rvol" style="width:{sig_w:.1f}%"></div></div>'
            f"</td>"
            f'<td class="bar-cell">'
            f'<div class="bar-top"><span>{_esc(r.get("quote_volume_fmt"))}</span><span class="muted">#{_esc(r.get("turnover_rank"))}</span></div>'
            f'<div class="bar-track"><div class="bar-fill bar-vol" style="width:{vol_w:.1f}%"></div></div>'
            f"</td>"
            f"</tr>"
        )

    unavail = int(rvol.get("unavailable_count") or 0)
    unavail_note = (
        f'<div class="info-strip warn-strip">不可用 {unavail} 个（完整周不足或标准差为零），占位不补位。</div>'
        if unavail > 0
        else ""
    )
    table_body = (
        "".join(rows_html)
        if rows_html
        else '<tr><td colspan="5" class="muted">本周无可用 RVOL 综合分。</td></tr>'
    )
    return f"""
<section id="crypto-rvol-section" class="card">
  <div class="section-head">
    <div>
      <div class="section-kicker">板块 1 · 放量 × 成交额综合分 Top20</div>
      <h2>RVOL{int(payload.get("rvol_lookback_weeks") or 52)} 与周成交额双柱榜</h2>
      <p class="section-sub">综合分 = RVOL排名50% + 成交额排名50% · 有效 {int(rvol.get("valid_count") or 0)}/{int(rvol.get("denominator") or 0)}</p>
    </div>
  </div>
  {unavail_note}
  <div class="table-wrap">
    <table class="data-table">
      <thead>
        <tr><th>排名</th><th>币种</th><th>综合分</th><th>RVOL52（放量倍数）</th><th>周成交额（USDT · 全榜排名）</th></tr>
      </thead>
      <tbody>{table_body}</tbody>
    </table>
  </div>
</section>
"""


def _render_fisher_section(payload: Mapping[str, Any]) -> str:
    f = payload.get("fisher") or {}
    denom = max(1, int(f.get("denominator") or 1))
    up_cnt = int(f.get("up_count") or 0)
    dn_cnt = int(f.get("down_count") or 0)
    unk_cnt = int(f.get("unknown_count") or 0)
    no_cnt = int(f.get("no_cross_count") or max(0, denom - up_cnt - dn_cnt - unk_cnt))

    up_w = up_cnt / denom * 100.0
    dn_w = dn_cnt / denom * 100.0
    no_w = no_cnt / denom * 100.0
    unk_w = unk_cnt / denom * 100.0

    up_pills = "".join(
        f'<span class="coin-pill coin-up">{_esc(x.get("label") or x.get("symbol"))}</span>'
        for x in (f.get("up_crossings") or [])
    ) or '<span class="muted">本周无上穿</span>'
    dn_pills = "".join(
        f'<span class="coin-pill coin-dn">{_esc(x.get("label") or x.get("symbol"))}</span>'
        for x in (f.get("down_crossings") or [])
    ) or '<span class="muted">本周无下穿</span>'

    unk_note = (
        f'<div class="info-strip warn-strip">未知历史 {unk_cnt} 个（不视为无交叉，固定分母 {denom}）。</div>'
        if unk_cnt > 0
        else f'<div class="info-strip ok-strip">未知历史 0 个 · 有效 {int(f.get("valid_count") or 0)}/{denom}。</div>'
    )
    return f"""
<section id="crypto-fisher-section" class="card">
  <div class="section-head">
    <div>
      <div class="section-kicker">板块 2 · 周线 Fisher{int(payload.get("fisher_length") or 9)} 新交叉</div>
      <h2>上穿 {up_cnt} 个（{_esc(_fmt_num(f.get("up_rate"), digits=1, suffix="%"))}） · 下穿 {dn_cnt} 个（{_esc(_fmt_num(f.get("down_rate"), digits=1, suffix="%"))}）</h2>
      <p class="section-sub">仅统计最新完整周相对前一周的新交叉 · 固定分母 {denom}</p>
    </div>
  </div>
  <div class="stacked-bar" title="上穿 / 无交叉 / 下穿 / 未知">
    <div class="sb-up" style="width:{up_w:.1f}%"></div>
    <div class="sb-none" style="width:{no_w:.1f}%"></div>
    <div class="sb-dn" style="width:{dn_w:.1f}%"></div>
    <div class="sb-unk" style="width:{unk_w:.1f}%"></div>
  </div>
  <div class="sb-legend">
    <span><i class="dot-up"></i>上穿 {up_cnt}</span>
    <span><i class="dot-none"></i>无新交叉 {no_cnt}</span>
    <span><i class="dot-dn"></i>下穿 {dn_cnt}</span>
    <span><i class="dot-unk"></i>未知 {unk_cnt}</span>
  </div>
  {unk_note}
  <div class="two-col">
    <div class="sub-card">
      <h3>上穿 Trigger（{up_cnt}）</h3>
      <div class="pill-wrap">{up_pills}</div>
    </div>
    <div class="sub-card">
      <h3>下穿 Trigger（{dn_cnt}）</h3>
      <div class="pill-wrap">{dn_pills}</div>
    </div>
  </div>
</section>
"""


def _render_trend_section() -> str:
    return """
<section id="crypto-trend-section" class="card">
  <div class="section-head">
    <div>
      <div class="section-kicker">板块 3 · 30 周 / 14 周 / 7 周多头趋势榜</div>
      <h2>趋势强度与成交额综合排名</h2>
      <p id="crypto-trend-meta" class="section-sub">权重：绝对涨跌幅 45% / ER 12.5% / R² 12.5% / 回撤 5% / 成交额 25% · 多头需涨跌幅与斜率均正且回撤 ≤ 30%</p>
    </div>
    <div class="controls-row">
      <div class="seg-group" role="tablist">
        <button type="button" id="btn-tr-30w" class="seg-btn active" data-win="30w">30 周</button>
        <button type="button" id="btn-tr-14w" class="seg-btn" data-win="14w">14 周</button>
        <button type="button" id="btn-tr-7w" class="seg-btn" data-win="7w">7 周</button>
      </div>
      <input type="search" id="crypto-trend-search" class="search-input" placeholder="搜索币种代码（如 BTC / SOL）">
    </div>
  </div>
  <div class="table-wrap">
    <table class="data-table">
      <thead>
        <tr>
          <th>排名</th>
          <th>币种</th>
          <th>综合分</th>
          <th>窗口涨幅</th>
          <th>ER</th>
          <th>R²</th>
          <th>距高点回撤</th>
          <th>窗口日均额</th>
        </tr>
      </thead>
      <tbody id="crypto-trend-tbody"></tbody>
    </table>
  </div>
</section>
"""


_CRYPTO_CSS = """
:root {
  --bg: #FAF9F6;
  --surface: #FFFFFF;
  --ink: #1C1F24;
  --muted: #64748B;
  --border: #E5E7EB;
  --pos: #15803D;
  --neg: #B91C1C;
  --accent: #1D4ED8;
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
.page { max-width: 1120px; margin: 0 auto; padding: 24px 20px 56px; }
.topbar {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px;
  border-bottom: 2px solid var(--ink); padding-bottom: 14px; margin-bottom: 18px;
}
.brand { font-size: 12px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
.topbar h1 { margin: 4px 0 0; font-size: 26px; font-weight: 800; letter-spacing: -0.02em; }
.meta-pills { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; color: var(--muted); }
.meta-pill { background: var(--surface); border: 1px solid var(--border); border-radius: 999px; padding: 4px 10px; }
.method-note { font-size: 12.5px; color: var(--muted); margin: 0 0 16px; }
.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
  padding: 20px; margin-bottom: 20px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}
.ai-card { border-left: 4px solid var(--accent); background: #F8FAFC; }
.ai-headline { margin: 4px 0 8px; font-size: 19px; }
.ai-summary { margin: 0 0 8px; font-size: 14px; }
.ai-bullets { margin: 0; padding-left: 18px; font-size: 14px; }
.ai-risk { margin-top: 10px; padding-top: 8px; border-top: 1px dashed var(--border); font-size: 13px; color: #7C2D12; }
.degraded-card { border-left: 4px solid #D97706; background: #FFFBEB; }
.section-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 14px; }
.section-kicker { font-size: 11px; font-weight: 700; letter-spacing: 0.06em; color: var(--accent); text-transform: uppercase; }
.card h2 { margin: 2px 0 4px; font-size: 19px; font-weight: 800; }
.card h3 { margin: 0 0 10px; font-size: 14.5px; font-weight: 700; }
.section-sub { margin: 0; font-size: 13px; color: var(--muted); }
.controls-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.seg-group { display: inline-flex; background: #F1F5F9; border-radius: 8px; padding: 2px; gap: 2px; }
.seg-btn {
  border: 0; background: transparent; color: #334155; font-size: 12px; font-weight: 600;
  padding: 5px 11px; border-radius: 6px; cursor: pointer;
}
.seg-btn.active { background: var(--surface); color: var(--ink); box-shadow: 0 1px 2px rgba(0,0,0,0.08); }
.search-input {
  border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 12.5px; min-width: 260px;
  background: var(--surface); color: var(--ink);
}
.info-strip { padding: 8px 12px; border-radius: 8px; background: #F8FAFC; border: 1px solid var(--border); font-size: 13px; margin-bottom: 12px; }
.warn-strip { background: #FFFBEB; border-color: #FDE68A; color: #92400E; }
.ok-strip { background: #F0FDF4; border-color: #BBF7D0; color: #166534; }
.table-wrap { overflow-x: auto; }
.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.data-table th, .data-table td { padding: 8px 9px; border-bottom: 1px solid #EEF2F7; text-align: left; white-space: nowrap; }
.data-table th { font-size: 12px; color: var(--muted); font-weight: 700; background: #F8FAFC; }
.data-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
.data-table td.sym { font-weight: 800; }
.bar-cell { min-width: 165px; }
.bar-top { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 3px; font-variant-numeric: tabular-nums; }
.bar-track { height: 7px; border-radius: 999px; background: #E2E8F0; overflow: hidden; }
.bar-fill { height: 100%; border-radius: 999px; }
.bar-rvol { background: #2563EB; }
.bar-vol { background: #0D9488; }
.stacked-bar { display: flex; height: 14px; border-radius: 999px; overflow: hidden; background: #E2E8F0; margin-bottom: 8px; }
.sb-up { background: #16A34A; }
.sb-none { background: #CBD5E1; }
.sb-dn { background: #DC2626; }
.sb-unk { background: #F59E0B; }
.sb-legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12.5px; color: var(--muted); margin-bottom: 12px; }
.sb-legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 5px; }
.dot-up { background: #16A34A; }
.dot-none { background: #CBD5E1; }
.dot-dn { background: #DC2626; }
.dot-unk { background: #F59E0B; }
.two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.sub-card { border: 1px solid var(--border); border-radius: 10px; padding: 12px; background: #FCFCFA; }
.pill-wrap { display: flex; flex-wrap: wrap; gap: 6px; }
.coin-pill { padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 700; }
.coin-up { background: #DCFCE7; color: #166534; }
.coin-dn { background: #FEE2E2; color: #991B1B; }
.pos { color: var(--pos); font-weight: 700; }
.neg { color: var(--neg); font-weight: 700; }
.muted { color: var(--muted); }
@media (max-width: 780px) {
  .two-col { grid-template-columns: 1fr; }
}
"""


_CRYPTO_JS = r"""
(function() {
  const el = document.getElementById("weekly-crypto-data");
  if (!el) return;
  const DATA = JSON.parse(el.textContent);
  const periods = (DATA.trend && DATA.trend.periods) ? DATA.trend.periods : {};
  const tbody = document.getElementById("crypto-trend-tbody");
  const metaEl = document.getElementById("crypto-trend-meta");
  const searchEl = document.getElementById("crypto-trend-search");
  const tabBtns = document.querySelectorAll("#crypto-trend-section .seg-btn[data-win]");
  if (!tbody) return;

  let curWin = "30w";

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function fmtPct(v, d, signed) {
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    const prefix = (signed !== false && v > 0) ? "+" : "";
    return prefix + Number(v).toFixed(d === undefined ? 1 : d) + "%";
  }
  function fmtNum(v, d) {
    if (v === null || v === undefined || Number.isNaN(v)) return "—";
    return Number(v).toFixed(d === undefined ? 2 : d);
  }

  function renderTrend() {
    const p = periods[curWin] || {};
    const q = (searchEl && searchEl.value ? searchEl.value : "").trim().toUpperCase();
    const allRows = p.ranked || p.top10 || [];
    const rows = q
      ? allRows.filter(function(r) {
          return String(r.label || "").toUpperCase().indexOf(q) >= 0 ||
                 String(r.symbol || "").toUpperCase().indexOf(q) >= 0;
        })
      : allRows;

    if (metaEl) {
      metaEl.textContent = "池 " + (p.pool_size || 0) + " · 有效 " + (p.valid_count || 0) +
        " · 上涨合格 " + (p.uptrend_count || 0) + " · 近" + curWin + "至少 " + (p.min_top100_weeks || "—") +
        " 周进前100 · 显示 " + rows.length + " 条";
    }
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="8" class="muted">无匹配币种</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(function(r) {
      return "<tr>" +
        '<td class="num">#' + esc(r.rank) + "</td>" +
        '<td class="sym">' + esc(r.label || r.symbol) + "</td>" +
        '<td class="num"><strong>' + fmtNum(r.score, 1) + "</strong></td>" +
        '<td class="num ' + (r.return_pct > 0 ? "pos" : (r.return_pct < 0 ? "neg" : "muted")) + '">' + fmtPct(r.return_pct, 1) + "</td>" +
        '<td class="num">' + fmtNum(r.er, 3) + "</td>" +
        '<td class="num">' + fmtNum(r.r_squared, 3) + "</td>" +
        '<td class="num">' + fmtPct(r.drawdown_pct, 1, false) + "</td>" +
        '<td class="num">' + esc(r.quote_volume_fmt || "—") + "</td></tr>";
    }).join("");
  }

  tabBtns.forEach(function(btn) {
    btn.addEventListener("click", function() {
      curWin = btn.getAttribute("data-win") || "30w";
      tabBtns.forEach(function(b) { b.classList.remove("active"); });
      btn.classList.add("active");
      renderTrend();
    });
  });
  if (searchEl) searchEl.addEventListener("input", renderTrend);
  renderTrend();
})();
"""


def render_crypto_weekly_html(payload: Mapping[str, Any], *, ai_overlay: Mapping[str, Any] | None = None) -> str:
    """Render the self-contained paper-light interactive Crypto unified weekly HTML report."""
    if not payload.get("available"):
        reason = _esc(payload.get("reason") or "Crypto 周报数据不可用")
        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Crypto 统一周报 · 不可用</title>
<style>{_CRYPTO_CSS}</style>
</head>
<body>
<main class="page">
  <header class="topbar">
    <div><div class="brand">未来资本 · Crypto 统一周报</div><h1>周报目标周门控未通过</h1></div>
  </header>
  <section class="card degraded-card">
    <h2>数据不可用</h2>
    <p>{reason}</p>
  </section>
</main>
</body>
</html>
"""

    week_start = str(payload.get("week_start") or "")
    week_end = str(payload.get("week_end") or payload.get("as_of") or "")
    bj = str(payload.get("beijing_close") or "")
    bj_label = f"{bj[:10]} {bj[11:16]}" if len(bj) >= 16 else bj
    client_bundle = {"trend": payload.get("trend") or {}}

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Crypto 统一周报 · {_esc(week_end)}</title>
<style>{_CRYPTO_CSS}</style>
</head>
<body>
<main class="page">
  <header class="topbar">
    <div>
      <div class="brand">未来资本 · Crypto 统一周报</div>
      <h1>币安永续周度全景 · {_esc(week_end)}</h1>
    </div>
    <div class="meta-pills">
      <span class="meta-pill">UTC 完整周：{_esc(week_start)} → {_esc(week_end)}</span>
      <span class="meta-pill">北京收盘：{_esc(bj_label)}</span>
      <span class="meta-pill">前 {int(payload.get("top_n") or 100)} USDT 成交额池</span>
    </div>
  </header>
  <p class="method-note">{_esc(payload.get("pool_method"))}</p>
  {_render_ai_overlay(ai_overlay)}
  {_render_rvol_section(payload)}
  {_render_fisher_section(payload)}
  {_render_trend_section()}
</main>
<script id="weekly-crypto-data" type="application/json">{_safe_json(client_bundle)}</script>
<script>{_CRYPTO_JS}</script>
</body>
</html>
"""
