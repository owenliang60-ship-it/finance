"""Standalone light-theme HTML dashboard renderer for US Theme Basket Crowding V2.2.

Zero external CDN dependencies, zero host CSS variable dependencies.
"""
from __future__ import annotations

import json

TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>美股主题拥挤度看板 (V2 定稿版)</title>
<style>
  :root {
    --bg: #FAF9F6;
    --panel: #FFFFFF;
    --panel-alt: #F4F3EF;
    --border: #E2E0D8;
    --border-subtle: #ECEAE3;
    --text: #1C1F24;
    --body-text: #2D333B;
    --muted: #5F6672;
    --dim: #8C939E;
    --green: #15803D;
    --green-line: #16A34A;
    --green-soft: rgba(21, 128, 61, 0.09);
    --amber: #B45309;
    --amber-soft: rgba(180, 83, 9, 0.11);
    --red: #C81E1E;
    --red-soft: rgba(200, 30, 30, 0.10);
    --blue: #1D4ED8;
    --blue-soft: rgba(29, 78, 216, 0.08);
    --purple: #7C3AED;
    --purple-soft: rgba(124, 58, 237, 0.09);
    --price-line: #64748B;
  }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  body {
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    line-height: 1.6;
    -webkit-font-smoothing: antialiased;
  }
  .container {
    max-width: 1260px;
    margin: 0 auto;
    padding: 24px 24px 56px;
  }
  h1, h2, h3 { margin: 0; font-weight: 600; letter-spacing: -0.01em; color: var(--text); }
  .mono { font-family: "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace; font-variant-numeric: tabular-nums; }

  .page-header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-end;
    gap: 12px;
    padding-bottom: 16px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 18px;
  }
  .page-title { font-size: 21px; color: var(--text); }
  .page-sub { font-size: 13px; color: var(--muted); margin-top: 4px; }
  .badge {
    display: inline-block;
    padding: 2px 9px;
    border-radius: 4px;
    font-size: 11.5px;
    font-weight: 600;
  }
  .badge-green { background: var(--green-soft); color: var(--green); border: 1px solid rgba(21,128,61,0.25); }
  .badge-amber { background: var(--amber-soft); color: var(--amber); border: 1px solid rgba(180,83,9,0.28); }
  .badge-red { background: var(--red-soft); color: var(--red); border: 1px solid rgba(200,30,30,0.28); }
  .badge-blue { background: var(--blue-soft); color: var(--blue); border: 1px solid rgba(29,78,216,0.22); }
  .badge-purple { background: var(--purple-soft); color: var(--purple); border: 1px solid rgba(124,58,237,0.24); }
  .badge-neutral { background: #F1F0EC; color: #4B5563; border: 1px solid #D8D5CC; }

  /* Dual-Track Action Banner */
  .action-banner {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px 16px;
    margin-bottom: 14px;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.02);
  }
  .action-banner.has-danger { border-left: 3px solid var(--red); }
  .action-banner.has-opp { border-left: 3px solid var(--green); }
  .action-banner.has-warn { border-left: 3px solid var(--amber); }
  .action-banner.is-quiet { border-left: 3px solid #9CA3AF; }
  .action-banner-head {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 6px;
  }
  .action-banner-title { font-size: 13.5px; font-weight: 600; color: var(--text); }
  .action-items { display: flex; flex-direction: column; }
  .action-item {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 7px 6px;
    border-top: 1px solid var(--border-subtle);
    cursor: pointer;
    font-size: 12.5px;
    transition: background 0.12s;
  }
  .action-item:hover { background: #F8F7F3; }
  .action-item-name { font-weight: 600; color: var(--text); min-width: 112px; }
  .action-item-metrics { color: var(--muted); font-size: 12px; }
  .action-item-hint { color: var(--body-text); flex: 1; min-width: 220px; }
  .action-trig {
    display: inline-block;
    padding: 1px 6px;
    border-radius: 3px;
    font-size: 11px;
    font-weight: 600;
  }
  .action-trig-new { background: rgba(200, 30, 30, 0.11); color: var(--red); border: 1px solid rgba(200, 30, 30, 0.25); }
  .action-trig-cont { background: #F1F0EC; color: var(--muted); border: 1px solid #D8D5CC; }
  .action-quiet-line { font-size: 13px; color: var(--body-text); }
  .action-summary {
    margin-top: 8px;
    padding-top: 7px;
    border-top: 1px dashed var(--border-subtle);
    font-size: 12px;
    color: var(--muted);
    display: flex;
    flex-wrap: wrap;
    gap: 6px 14px;
    align-items: center;
  }

  /* 7-Basket Strip */
  .strip-grid {
    display: grid;
    grid-template-columns: repeat(7, minmax(0, 1fr));
    gap: 8px;
    margin-bottom: 18px;
  }
  @media (max-width: 980px) {
    .strip-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  .strip-item {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 10px 12px;
    cursor: pointer;
    transition: border-color 0.15s, background 0.15s, box-shadow 0.15s;
  }
  .strip-item:hover { border-color: #B8B4A8; background: #FDFDFB; }
  .strip-item.active {
    border-color: var(--green);
    background: rgba(21, 128, 61, 0.04);
    box-shadow: 0 0 0 1px var(--green);
  }
  .strip-code { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .strip-score-row { display: flex; align-items: baseline; justify-content: space-between; margin: 3px 0 5px; }
  .strip-score { font-size: 20px; font-weight: 700; }
  .strip-raw { font-size: 11px; color: var(--dim); }
  .strip-bar-bg { height: 5px; background: #EAE8E1; border-radius: 3px; overflow: hidden; }
  .strip-bar-fill { height: 100%; border-radius: 3px; }
  .strip-state { font-size: 11px; margin-top: 6px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 500; }
  .strip-como {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 4px;
    margin-top: 5px;
    padding-top: 4px;
    border-top: 1px dashed var(--border-subtle);
    font-size: 11px;
    color: var(--muted);
  }

  /* Main Dashboard Box */
  .terminal-box {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 18px 20px 14px;
    margin-bottom: 20px;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.03);
  }
  .term-top {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    margin-bottom: 8px;
  }
  .term-title-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .term-title { font-size: 17px; font-weight: 600; color: var(--text); }
  .term-subtitle { font-size: 12.5px; color: var(--muted); margin-top: 3px; }

  .controls-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .btn-group {
    display: inline-flex;
    background: var(--panel-alt);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 2px;
    gap: 2px;
  }
  .btn-toggle {
    background: transparent;
    color: var(--muted);
    border: none;
    border-radius: 4px;
    padding: 4px 10px;
    font-size: 12px;
    cursor: pointer;
  }
  .btn-toggle:hover { color: var(--text); }
  .btn-toggle.active {
    background: var(--panel);
    color: var(--text);
    font-weight: 600;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.07);
  }

  .legend-row {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 16px;
    font-size: 12px;
    color: var(--muted);
    margin: 8px 0;
  }
  .leg-item { display: inline-flex; align-items: center; gap: 6px; }
  .leg-box-price { width: 11px; height: 11px; border: 1.5px solid var(--price-line); background: rgba(100,116,139,0.10); display: inline-block; }
  .leg-box-crowd { width: 11px; height: 11px; border: 1.5px solid var(--green-line); background: rgba(22,163,74,0.15); display: inline-block; }
  .leg-line-raw { width: 16px; border-top: 1.5px solid rgba(22,163,74,0.32); display: inline-block; }
  .leg-line-hot9 { width: 16px; border-top: 1.5px dashed rgba(200,30,30,0.65); display: inline-block; }
  .leg-line-hot8 { width: 16px; border-top: 1.5px dotted rgba(180,83,9,0.7); display: inline-block; }
  .leg-line-mid5 { width: 16px; border-top: 1.5px solid rgba(75,85,99,0.55); display: inline-block; }
  .leg-line-v1 { width: 16px; border-top: 1.5px dashed #9CA3AF; display: inline-block; }
  .leg-line-sub { width: 16px; border-top: 2px solid var(--purple); display: inline-block; }

  .canvas-wrap {
    position: relative;
    width: 100%;
    height: 340px;
    margin-bottom: 12px;
    border-bottom: 1px solid var(--border-subtle);
    padding-bottom: 4px;
  }
  canvas#crowdChart {
    width: 100%;
    height: 100%;
    display: block;
    cursor: crosshair;
  }
  .chart-tooltip {
    position: absolute;
    pointer-events: none;
    background: rgba(255, 255, 255, 0.97);
    border: 1px solid #D0CEC6;
    border-radius: 6px;
    padding: 8px 11px;
    font-size: 12px;
    color: var(--text);
    display: none;
    z-index: 10;
    white-space: nowrap;
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.10);
  }

  .sub-hint {
    font-size: 12px;
    color: var(--muted);
    margin-bottom: 6px;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  table.term-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  table.term-table th {
    background: var(--panel-alt);
    color: var(--muted);
    font-weight: 500;
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }
  table.term-table td {
    padding: 9px 10px;
    border-bottom: 1px solid var(--border-subtle);
    color: var(--body-text);
  }
  table.term-table tr.sub-row {
    cursor: pointer;
    transition: background 0.12s;
  }
  table.term-table tr.sub-row:hover { background: #F8F7F3; }
  table.term-table tr.sub-row.selected-sub { background: rgba(124, 58, 237, 0.07); }
  table.term-table tr.como-row td { border-top: 2px solid var(--border); background: #FCFBF9; }
  table.term-table tr.como-row:hover td { background: #F6F4EE; }
  table.term-table tr.como-row.selected-sub td { background: rgba(124, 58, 237, 0.07); }
  table.term-table th.num, table.term-table td.num { text-align: right; }
  .score-hot { color: var(--red); font-weight: 600; }
  .score-warm { color: var(--amber); font-weight: 600; }
  .score-norm { color: var(--text); font-weight: 500; }

  .section-grid-2 {
    display: grid;
    grid-template-columns: 5fr 7fr;
    gap: 18px;
    margin-bottom: 20px;
  }
  @media (max-width: 960px) {
    .section-grid-2 { grid-template-columns: 1fr; }
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 16px 18px;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.025);
  }
  .card-title {
    font-size: 15px;
    font-weight: 600;
    color: var(--text);
    margin-bottom: 4px;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .card-desc {
    font-size: 12.5px;
    color: var(--muted);
    margin-bottom: 10px;
  }
  table.data-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
  }
  table.data-table th {
    background: var(--panel-alt);
    color: var(--muted);
    font-weight: 500;
    padding: 7px 9px;
    border-bottom: 1px solid var(--border);
    text-align: left;
    position: sticky;
    top: 0;
  }
  table.data-table td {
    padding: 7px 9px;
    border-bottom: 1px solid var(--border-subtle);
    color: var(--body-text);
  }
  table.data-table th.num, table.data-table td.num { text-align: right; }
  .partition-title { grid-column: 1 / -1; color: var(--muted); font-weight: 600; margin: 0; }
  .data-table .partition-title { background: var(--panel-alt); }
  .pos { color: var(--green); font-weight: 500; }
  .neg { color: var(--red); font-weight: 500; }
  .warn { color: var(--amber); font-weight: 500; }
</style>
</head>
<body>
<div class="container">

  <div class="page-header">
    <div>
      <h1 class="page-title" id="pageTitle">美股主题篮子拥挤度看板（双脑终局定稿版）</h1>
      <div class="page-sub">数据截至 <span class="mono" id="hdrAsOf"></span> · 五子项统一 <span class="mono">EMA3</span> 线性平滑 · 量价 500 日窗 + 估值 <span class="mono">500..1000</span> 日封顶窗 · 状态灯 <span class="mono">8.0/7.5</span> 迟滞</div>
    </div>
    <div style="display:flex; gap:8px; align-items:center;">
      <span class="badge badge-green" id="versionBadge">V2.2 终局定稿</span>
      <span class="badge badge-blue" id="hdrSpan"></span>
    </div>
  </div>

  <!-- 双轨重点行动摘要与整体抱团态势 -->
  <div class="action-banner" id="actionBanner"></div>

  <!-- 7大篮子温度条 -->
  <div class="strip-grid" id="basketStrip"></div>

  <!-- 主图 + 五项指标明细 -->
  <div class="terminal-box">
    <div class="term-top">
      <div>
        <div class="term-title-row">
          <div class="term-title" id="termTitle"></div>
          <span id="termStateBadge" class="badge"></span>
        </div>
        <div class="term-subtitle" id="termSubtitle"></div>
      </div>
      <div class="controls-row">
        <div class="btn-group" id="rangeBtns">
          <button class="btn-toggle active" data-range="ytd" id="btnRangeYtd">本年以来</button>
          <button class="btn-toggle" data-range="full" id="btnRangeFull">全区间</button>
        </div>
        <div class="btn-group" id="cmpBtns">
          <button class="btn-toggle active" data-cmp="raw_ref">附浅色未平滑原线</button>
          <button class="btn-toggle" data-cmp="clean">仅看 EMA3 主线</button>
          <button class="btn-toggle" data-cmp="v1_ref">对比原图 V1 旧口径</button>
        </div>
      </div>
    </div>

    <div class="legend-row">
      <span class="leg-item"><span class="leg-box-price"></span> 成分股市值加权复权指数 (右轴，年内以上年末=100)</span>
      <span class="leg-item"><span class="leg-line-hot9"></span> 拥挤线 (9.0进/8.5退)</span>
      <span class="leg-item"><span class="leg-line-hot8"></span> 偏热线 (8.0进/7.5退)</span>
      <span class="leg-item"><span class="leg-line-mid5"></span> 中性线 (5.0)</span>
      <span class="leg-item"><span class="leg-box-crowd"></span> V2.2 拥挤度 EMA3 (左轴 0–10)</span>
      <span class="leg-item" id="rawLegend"><span class="leg-line-raw"></span> 当日未平滑瞬时值</span>
      <span class="leg-item" id="subLegend" style="display:none;"><span class="leg-line-sub"></span> <span id="subLegendName">选中子项</span></span>
      <span class="leg-item" id="v1Legend" style="display:none;"><span class="leg-line-v1"></span> 原图 V1 旧口径</span>
    </div>

    <div class="canvas-wrap">
      <canvas id="crowdChart"></canvas>
      <div class="chart-tooltip" id="chartTooltip"></div>
    </div>

    <div class="sub-hint">
      <span>💡 <strong>提示</strong>：点击下方任意子指标行（含底部独立抱团 <span class="mono">CoMo_20</span>），可在上方走势图中叠加查看该 <span class="mono">EMA3</span> 历史曲线；前三维度均分相加 <strong>100% 严格等于</strong> V2.2 总分，抱团维度独立展示不计入总分。</span>
      <span id="clearSubBtn" style="color:var(--purple);cursor:pointer;display:none;font-weight:500;">✕ 取消子指标叠加</span>
    </div>

    <table class="term-table">
      <thead>
        <tr>
          <th style="width:12%;">维度 (权重)</th>
          <th style="width:27%;">定稿子指标 (回看窗口)</th>
          <th class="num" style="width:24%;">最新原值</th>
          <th class="num" style="width:17%;">分位 / 门控</th>
          <th class="num" style="width:11%;">EMA3得分 (瞬时)</th>
          <th class="num" style="width:9%;">维度均分</th>
        </tr>
      </thead>
      <tbody id="termTableBody"></tbody>
    </table>
  </div>

  <!-- 下方双栏：左=成分股成交额与权重明细；右=该篮子分档历史表现与迟滞灯记录 -->
  <div class="section-grid-2">
    <div class="card">
      <div class="card-title">
        <span id="constTitle">成分股成交额与市值贡献明细</span>
        <span class="badge badge-blue" id="constCountBadge"></span>
      </div>
      <div class="card-desc" id="constDesc">篮子交易量按<strong>全部成分股真实成交额加总</strong>计算（不含 ETF 自身代码），按近 5 日日均成交额排序：</div>
      <div style="max-height: 365px; overflow-y: auto;">
        <table class="data-table">
          <thead>
            <tr>
              <th>代码</th>
              <th class="benchmark-const-col">公司</th>
              <th class="num benchmark-const-col">5日均成交额</th>
              <th class="num benchmark-const-col">占篮子量</th>
              <th class="num" id="constWeightHead">市值权重</th>
            </tr>
          </thead>
          <tbody id="constBody"></tbody>
        </table>
      </div>
    </div>

    <div style="display:flex; flex-direction:column; gap:18px;">
      <div class="card" id="bucketCard">
        <div class="card-title">
          <span id="bucketCardTitle">分档后 60 交易日表现（基于平滑序列重算）</span>
          <span class="badge badge-amber">对比自身基线</span>
        </div>
        <div class="card-desc">在定稿平滑序列上重算各分档随后 60 日描述性统计（注：日频窗口存在重叠；QQQ/SOX 已接入 2021 起季报 PIT 持仓，IGV/XLF 在 2026-07-13 前为首期快照代理回放；财报版本表始于 2026-08-22）：</div>
        <table class="data-table">
          <thead>
            <tr>
              <th>拥挤度区间</th>
              <th class="num">历史天数</th>
              <th class="num">后60日均涨</th>
              <th class="num">相对常态基线</th>
              <th class="num">60日平均最大回撤</th>
              <th class="num">回撤&ge;15%率</th>
            </tr>
          </thead>
          <tbody id="basketBucketBody"></tbody>
        </table>
      </div>

      <div class="card" id="episodeCard">
        <div class="card-title">
          <span id="episodeCardTitle">偏热状态灯亮起事件簿（进 8.0 亮 / 退 7.5 灭）</span>
          <span class="badge badge-green">物理迟滞去重</span>
        </div>
        <div style="max-height: 160px; overflow-y: auto; margin-top:6px;">
          <table class="data-table">
            <thead>
              <tr>
                <th>亮灯日期</th>
                <th class="num">EMA3读数 (瞬时)</th>
                <th class="num">后20日收益</th>
                <th class="num">后60日收益</th>
                <th class="num">60日内最大回撤</th>
              </tr>
            </thead>
            <tbody id="episodeBody"></tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

  <!-- 横向全览对比表 -->
  <div class="card">
    <div class="card-title">
      <span id="overviewTitle">七大主题篮子横向总览（最新定稿读数、状态灯标签 &amp; 偏热区对比）</span>
    </div>
    <table class="data-table" style="margin-top:8px;">
      <thead>
        <tr>
          <th>主题篮子</th>
          <th class="num">最新 EMA3 (瞬时)</th>
          <th>当前状态判定</th>
          <th id="admissionHead" hidden>季度准入</th>
          <th class="num">收益率维</th>
          <th class="num">交易量维</th>
          <th class="num">估值维(SP)</th>
          <th class="num">独立抱团 CoMo_20 (20日相关性)</th>
          <th>高位四维 / 双轨提示</th>
          <th class="num">5日均成交额 (全美股占比)</th>
          <th class="num">&ge;8.0后60日均涨 (vs基线)</th>
        </tr>
      </thead>
      <tbody id="overviewBody"></tbody>
    </table>
  </div>

</div>

<script>
const DATA = __CROWDING_JSON_PAYLOAD__;

const PARTITIONS = DATA.partitions || [
  { codes: ["SEMI_EQUIP", "QQQ", "XLF", "MEMORY", "SOX", "HYPERSCALERS", "IGV"] },
];
const ALL_CODES = PARTITIONS.flatMap(part => part.codes);
const WEEKLY_LABELS = { HOT: "真过热", E7_S: "S 级错杀", EDGE: "擦边放量" };
const WEEKLY_TAGS = {
  deep_dd: "同时深跌放量", e7_a: "同时 E7 A 级", e7_como_na: "同时 E7，抱团未知",
  also_e7_s: "周内也曾命中 S 级错杀", also_edge: "周内也曾命中擦边放量",
};
const SUB_META = {
  s_mom: "MA200年线偏离分(EMA3)",
  s_vol: "门控超额波动分(EMA3)",
  s_dvs: "5日成交占比分(EMA3)",
  s_trn: "5日换手率分(EMA3)",
  s_val: "市销率SP估值分(EMA3)",
  s_como: "抱团维度 CoMo_20 (EMA3 · 独立)"
};

let curBasket = "SOX";
let curRange = "ytd";
let cmpMode = "raw_ref";
let selectedSubKey = null;

function scoreColor(val, stCode) {
  if (stCode === "UNKNOWN" || !isFiniteNum(val)) return "#6B7280";
  if (stCode) {
    if (stCode === "CROWDED") return "#C81E1E";
    if (stCode === "WARM") return "#B45309";
    if (stCode === "PULLBACK_HIGHVOL") return "#9A6700";
    if (stCode === "COLD") return "#1D4ED8";
    if (stCode === "LOW_MILD") return "#475569";
    return "#15803D";
  }
  if (val >= 9.0) return "#C81E1E";
  if (val >= 8.0) return "#B45309";
  if (val < 3.5) return "#1D4ED8";
  return "#15803D";
}

function stateBadgeClass(stCode) {
  if (stCode === "CROWDED") return "badge-red";
  if (stCode === "WARM" || stCode === "PULLBACK_HIGHVOL") return "badge-amber";
  if (stCode === "COLD") return "badge-blue";
  return "badge-neutral";
}

function scoreClass(val) {
  if (val >= 8.0) return "score-hot";
  if (val >= 7.0) return "score-warm";
  return "score-norm";
}

function isFiniteNum(v) {
  return typeof v === "number" && Number.isFinite(v);
}

function fmtNum(v, digits = 2, suffix = "") {
  return isFiniteNum(v) ? v.toFixed(digits) + suffix : "—";
}

function isHighComo(L) {
  if (!L) return false;
  if (L.como_is_high !== undefined) return L.como_is_high === true;
  return isFiniteNum(L.s_como) && L.s_como >= 6.0;
}

function dualTierBadgeClass(tier) {
  if (tier === "danger") return "badge-red";
  if (tier === "opportunity_s") return "badge-green";
  if (tier === "opportunity_a") return "badge-blue";
  if (tier === "warn") return "badge-amber";
  if (tier === "watch") return "badge-purple";
  return "badge-neutral";
}

function fmtSigned(v, digits = 2, suffix = "%") {
  if (!isFiniteNum(v)) return "—";
  return (v >= 0 ? "+" : "") + v.toFixed(digits) + suffix;
}

function escapeHtml(text) {
  const chars = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return String(text).replace(/[&<>"']/g, ch => chars[ch]);
}

function admissionLabel(code) {
  const status = DATA.admission[code].status;
  return { ADMITTED: "已准入", REJECTED: "未准入", UNKNOWN: "准入未知", NA: "不设准入" }[status];
}

function sortedCodes(codes) {
  return codes.slice().sort((a, b) => (DATA.baskets[b].latest.crowding ?? -1) - (DATA.baskets[a].latest.crowding ?? -1));
}

const WEEKLY_TIERS = { HOT: "badge-red", E7_S: "badge-green", EDGE: "badge-amber" };

function renderWeeklyBanner(el) {
  const { signals, counts } = DATA.weekly;
  const rows = Object.keys(WEEKLY_LABELS).flatMap(cls => ALL_CODES.filter(code => signals[code]?.cls === cls).map(code => {
    const hit = signals[code];
    const active = hit.active_at_as_of === null ? "末日未知" : hit.active_at_as_of ? "末日仍命中" : "末日未命中";
    const notes = (hit.tags || []).map(tag => WEEKLY_TAGS[tag]).join(" · ");
    return `<div class="action-item" onclick="selectBasket('${code}')">
      <span class="action-item-name">${escapeHtml(DATA.baskets[code].name)}</span>
      <span class="badge ${WEEKLY_TIERS[cls]}">${WEEKLY_LABELS[cls]}</span>
      <span class="action-item-metrics mono">命中 ${hit.n_hit_days} 日 · 末次 ${hit.last_hit_day} · ${active}</span>
      ${notes ? `<span class="action-item-hint">${notes}</span>` : ""}
    </div>`;
  }));
  const tier = rows.length === 0 ? "is-quiet" :
    Object.values(signals).some(hit => hit.cls === "HOT") ? "has-danger" :
    Object.values(signals).some(hit => hit.cls === "E7_S") ? "has-opp" : "has-warn";
  el.className = `action-banner ${tier}`;
  const summary = [
    counts.unknown_asof ? `末日读数 UNKNOWN ${counts.unknown_asof} 组` : "",
    counts.unadmitted_triggered ? `未准入且曾触发 ${counts.unadmitted_triggered} 组` : "",
  ].filter(Boolean);
  el.innerHTML = rows.length
    ? `<div class="action-banner-head"><span class="action-banner-title">本周重点信号（${rows.length} 组）</span></div><div class="action-items">${rows.join("")}</div>`
    : '<div class="action-quiet-line">本周无重点信号</div>';
  if (summary.length) el.innerHTML += `<div class="action-summary">${summary.join(" · ")}</div>`;
}

function renderActionBanner() {
  const el = document.getElementById("actionBanner");
  if (!el) return;
  if (DATA.partitions) return renderWeeklyBanner(el);
  const codes = ALL_CODES.filter(c => DATA.baskets && DATA.baskets[c]);
  const hasDualTrack = codes.some(c => {
    const L = DATA.baskets[c] && DATA.baskets[c].latest;
    return L && L.dual_action_code !== undefined;
  });
  if (!hasDualTrack) {
    el.className = "action-banner is-quiet";
    el.innerHTML = `<div class="action-quiet-line">旧版快照无抱团双轨数据，请查看下方各篮子 V2.2 状态</div>`;
    return;
  }
  const hasComoPayload = codes.some(c => {
    const L = (DATA.baskets[c] && DATA.baskets[c].latest) || {};
    return L.como20_corr !== undefined || L.s_como !== undefined || L.dual_action_code !== undefined;
  });

  const tierRank = { danger: 0, opportunity_s: 1, opportunity_a: 2, warn: 3, watch: 4, na: 5, normal: 6 };
  const alerts = codes
    .filter(c => DATA.baskets[c].latest && DATA.baskets[c].latest.dual_action_is_alert === true)
    .sort((a, b) => {
      const La = DATA.baskets[a].latest;
      const Lb = DATA.baskets[b].latest;
      const ra = tierRank[La.dual_action_tier] !== undefined ? tierRank[La.dual_action_tier] : 9;
      const rb = tierRank[Lb.dual_action_tier] !== undefined ? tierRank[Lb.dual_action_tier] : 9;
      if (ra !== rb) return ra - rb;
      return (Lb.crowding || 0) - (La.crowding || 0);
    });

  let bannerCls = "action-banner is-quiet";
  let bodyHtml = "";
  if (alerts.length > 0) {
    const topTier = DATA.baskets[alerts[0]].latest.dual_action_tier;
    if (topTier === "danger") bannerCls = "action-banner has-danger";
    else if (topTier === "opportunity_s" || topTier === "opportunity_a") bannerCls = "action-banner has-opp";
    else bannerCls = "action-banner has-warn";

    const rowsHtml = alerts.map(code => {
      const b = DATA.baskets[code];
      const L = b.latest;
      const trigHtml = L.dual_action_is_new
        ? `<span class="action-trig action-trig-new">今日新触发</span>`
        : `<span class="action-trig action-trig-cont">持续中</span>`;
      const comoTxt = isFiniteNum(L.s_como)
        ? fmtNum(L.s_como, 2)
        : (isFiniteNum(L.como20_valid_days) ? `样本不足(${L.como20_valid_days}/500日)` : "—");
      const c4dTxt = isFiniteNum(L.crowd_4d_hi) ? ` · 四维 ${fmtNum(L.crowd_4d_hi, 2)}` : "";
      return `<div class="action-item" onclick="selectBasket('${code}')">
        <span class="action-item-name">${b.name}</span>
        <span class="badge ${dualTierBadgeClass(L.dual_action_tier)}">${L.dual_action_label || L.dual_action_code || "重点关注"}</span>
        ${trigHtml}
        <span class="action-item-metrics mono">V2.2 ${fmtNum(L.crowding, 2)} · 抱团 ${comoTxt}${c4dTxt}</span>
        <span class="action-item-hint">${L.dual_action_hint || ""}</span>
      </div>`;
    }).join("");

    bodyHtml = `
      <div class="action-banner-head">
        <span class="action-banner-title">双轨重点行动摘要（${alerts.length} 个篮子触发）</span>
        <span style="font-size:11.5px;color:var(--muted);">点击任意条目快速跳转对应篮子详情</span>
      </div>
      <div class="action-items">${rowsHtml}</div>
    `;
  } else {
    bodyHtml = `<div class="action-quiet-line">当前 7 大主题均无极端抱团过热或恐慌错杀触发，全部处于常态观察</div>`;
  }

  let summaryHtml = "";
  if (!hasComoPayload) {
    summaryHtml = `<div class="action-summary"><span>整体抱团态势：旧版快照无抱团数据（已按 V2.2 三维模式兼容展示）</span></div>`;
  } else {
    const validComo = codes.filter(c => isFiniteNum(DATA.baskets[c].latest.s_como));
    const naComo = codes.filter(c => !isFiniteNum(DATA.baskets[c].latest.s_como));
    const highCount = validComo.filter(c => isHighComo(DATA.baskets[c].latest)).length;
    const parts = [];
    if (validComo.length > 0) {
      const byComo = validComo.slice().sort((a, b) => DATA.baskets[b].latest.s_como - DATA.baskets[a].latest.s_como);
      const topC = byComo[0];
      const botC = byComo[byComo.length - 1];
      parts.push(`最高 <strong>${DATA.baskets[topC].name}</strong> <span class="mono">${fmtNum(DATA.baskets[topC].latest.s_como, 2)}</span>`);
      parts.push(`最低 <strong>${DATA.baskets[botC].name}</strong> <span class="mono">${fmtNum(DATA.baskets[botC].latest.s_como, 2)}</span>`);
      parts.push(`高抱团(&ge;6.0) <strong class="mono">${highCount}/${validComo.length}</strong> 只`);
    } else {
      parts.push("当前无满足500日样本的抱团分位");
    }
    if (naComo.length > 0) {
      const naDetails = naComo.map(c => {
        const L = DATA.baskets[c].latest;
        if (isFiniteNum(L.como20_valid_days) && L.como20_valid_days < 500) {
          return `${c} ${L.como20_valid_days}/500日`;
        }
        if (isFiniteNum(L.como20_n_valid) && L.como20_n_valid < 4) {
          return `${c} 有效成分${L.como20_n_valid}只`;
        }
        return c;
      });
      parts.push(`<span style="color:var(--amber);font-weight:500;">抱团样本不足 ${naComo.length} 只（${naDetails.join("、")}）</span>`);
    }
    summaryHtml = `<div class="action-summary"><span><strong>整体抱团态势</strong>：${parts.join(" · ")}</span></div>`;
  }

  el.className = bannerCls;
  el.innerHTML = bodyHtml + summaryHtml;
}

function initStatic() {
  document.getElementById("hdrAsOf").textContent = DATA.as_of;
  const b0 = Object.values(DATA.baskets).find(b => b && b.valid_start && b.valid_end);
  const spanStart = b0 ? b0.valid_start : DATA.calendar_start;
  const spanEnd = b0 ? b0.valid_end : DATA.as_of;
  const spanDays = b0 && isFiniteNum(b0.n_valid_days) ? ` (${b0.n_valid_days}日)` : "";
  document.getElementById("hdrSpan").textContent = `${spanStart} ~ ${spanEnd}${spanDays}`;
  const ytdYear = DATA.as_of.slice(0, 4);
  document.getElementById("btnRangeYtd").textContent = `${ytdYear}年以来`;
  document.getElementById("btnRangeFull").textContent = `全区间 (${spanStart.slice(0, 7)}–${spanEnd.slice(0, 7)})`;

  const sumMap = {};
  DATA.equal_basket_regime_summary.forEach(r => { sumMap[r.code] = r; });

  if (DATA.partitions) {
    const title = "美股主题拥挤度周报";
    document.title = title;
    document.getElementById("pageTitle").textContent = title;
    document.getElementById("versionBadge").textContent = `${ALL_CODES.length} 组`;
    document.getElementById("overviewTitle").textContent = "主题篮子周末读数总览";
    document.getElementById("admissionHead").hidden = false;
  }
  const row = code => {
    const b = DATA.baskets[code];
    const L = b.latest;
    const sm = sumMap[code] || {};
    const hotStr = isFiniteNum(sm.hot_r60)
      ? `${fmtSigned(sm.hot_r60)} (<span class="${sm.hot_vs_base >= 0 ? 'pos' : 'neg'}">${fmtSigned(sm.hot_vs_base, 2, 'pp')}</span>)`
      : "—";
    const highComo = isHighComo(L);
    const comoScoreHtml = isFiniteNum(L.s_como)
      ? `<strong style="color:${highComo ? 'var(--purple)' : 'var(--text)'};">${fmtNum(L.s_como, 2)}</strong>`
      : `<span style="color:#8C939E;">—</span>`;
    const corrHtml = isFiniteNum(L.como20_corr)
      ? ` <span style="color:#8C939E;">(r=${fmtNum(L.como20_corr, 3)})</span>`
      : "";
    const progHtml = (!isFiniteNum(L.s_como) && isFiniteNum(L.como20_valid_days) && L.como20_valid_days < 500)
      ? ` <span style="color:#8C939E;font-size:11px;">${L.como20_valid_days}/500日</span>`
      : "";
    const c4dHtml = isFiniteNum(L.crowd_4d_hi)
      ? `<span class="mono" style="margin-right:6px;font-weight:600;color:${L.crowd_4d_hi >= 8.0 ? 'var(--amber)' : 'var(--muted)'};">4D ${fmtNum(L.crowd_4d_hi, 2)}</span>`
      : "";
    const dualBadgeHtml = L.dual_action_label
      ? `<span class="badge ${dualTierBadgeClass(L.dual_action_tier)}">${L.dual_action_label}</span>`
      : `<span style="color:#8C939E;">—</span>`;
    const main = b.kind === "main20";
    const raw = main ? "" : ` <span style="color:#8C939E;">(${fmtNum(L.crowding_raw, 2)})</span>`;
    return `<tr style="cursor:pointer;" onclick="selectBasket('${code}')">
      <td><strong>${escapeHtml(b.name)}</strong></td>
      <td class="num mono"><strong style="color:${scoreColor(L.crowding, L.state_code)};">${fmtNum(L.crowding, 2)}</strong>${raw}</td>
      <td><span class="badge ${stateBadgeClass(L.state_code)}">${L.state_label}</span></td>
      ${DATA.partitions ? `<td>${admissionLabel(code)}</td>` : ""}
      <td class="num mono">${fmtNum(L.d_ret, 2)}</td>
      <td class="num mono ${scoreClass(L.d_vol)}">${fmtNum(L.d_vol, 2)}</td>
      <td class="num mono ${scoreClass(L.d_val)}">${fmtNum(L.d_val, 2)}</td>
      <td class="num mono">${comoScoreHtml}${corrHtml}${progHtml}</td>
      <td>${c4dHtml}${dualBadgeHtml}</td>
      <td class="num mono">${main ? "—" : `$${fmtNum(L.dv5_usd_bn, 1)}B (${fmtNum(L.dv5_share_pct, 2, "%")})`}</td>
      <td class="num mono">${hotStr}</td>
    </tr>`;
  };
  document.getElementById("overviewBody").innerHTML = PARTITIONS.map(part => {
    const heading = part.label ? `<tr class="partition-title"><th colspan="11">${escapeHtml(part.label)}</th></tr>` : "";
    return heading + sortedCodes(part.codes).map(row).join("");
  }).join("");
  renderActionBanner();
}

window.selectBasket = function(code) {
  curBasket = code;
  renderAll();
  window.scrollTo({ top: 0, behavior: "smooth" });
};

function renderStrip() {
  const wrap = document.getElementById("basketStrip");
  const tile = code => {
    const b = DATA.baskets[code];
    const L = b.latest;
    const sc = L.crowding;
    const col = scoreColor(sc, L.state_code);
    const hasComo = isFiniteNum(L.s_como);
    const highComo = isHighComo(L);
    const comoCol = hasComo && highComo ? "var(--purple)" : "var(--muted)";
    let comoMiniTag = "";
    if (DATA.partitions ? DATA.weekly.signals[code]?.cls : L.dual_action_is_alert === true) {
      const badgeCls = DATA.partitions ? WEEKLY_TIERS[DATA.weekly.signals[code].cls] : dualTierBadgeClass(L.dual_action_tier);
      comoMiniTag = `<span class="badge ${badgeCls}" style="padding:0 5px;font-size:10px;">${DATA.partitions ? WEEKLY_LABELS[DATA.weekly.signals[code].cls] : L.dual_action_is_new ? "新触发" : "警报"}</span>`;
    } else if (hasComo && highComo) {
      comoMiniTag = `<span style="color:var(--purple);font-weight:600;">高抱团</span>`;
    } else if (!hasComo && (L.dual_action_code === "COMO_INSUFFICIENT" || L.como20_valid_days !== undefined)) {
      const tipTxt = isFiniteNum(L.como20_valid_days) ? `${L.como20_valid_days}/500日` : "样本不足";
      comoMiniTag = `<span style="color:var(--dim);" title="${tipTxt}">样本不足</span>`;
    } else if (hasComo) {
      comoMiniTag = `<span style="color:var(--dim);">正常</span>`;
    }
    return `<div class="strip-item ${code === curBasket ? 'active' : ''}" data-code="${code}">
      <div class="strip-code" title="${escapeHtml(b.name)}">${escapeHtml(b.name)}</div>
      <div class="strip-score-row mono">
        <span class="strip-score" style="color:${col};">${fmtNum(sc, 2)}</span>
        <span class="strip-raw">${b.kind === "main20" ? admissionLabel(code) : `瞬时 ${fmtNum(L.crowding_raw, 1)}`}</span>
      </div>
      <div class="strip-bar-bg"><div class="strip-bar-fill" style="width:${Math.min(100, (sc ?? 0) * 10)}%;background:${col};"></div></div>
      <div class="strip-state" style="color:${col};" title="${L.state_label}">${L.state_label}</div>
      <div class="strip-como">
        <span class="mono" style="color:${comoCol};font-weight:${hasComo && highComo ? '600' : '500'};">抱团 ${fmtNum(L.s_como, 1)}</span>
        ${comoMiniTag}
      </div>
    </div>`;
  };
  wrap.innerHTML = PARTITIONS.map(part => {
    const heading = part.label ? `<div class="partition-title">${escapeHtml(part.label)}</div>` : "";
    return heading + sortedCodes(part.codes).map(tile).join("");
  }).join("");

  wrap.querySelectorAll(".strip-item").forEach(el => {
    el.addEventListener("click", () => {
      curBasket = el.getAttribute("data-code");
      renderAll();
    });
  });
}

function getActiveSeries(b) {
  if (curRange === "ytd") {
    const ytdStart = `${DATA.as_of.slice(0, 4)}-01-01`;
    const sub = b.series.filter(x => x.d >= ytdStart).map(x => ({ ...x, nav: b.kind === "main20" ? x.nav_ytd : x.nav_2026 }));
    if (sub.length > 0) return sub;
  }
  return b.series.map(x => ({ ...x, nav: x.nav_full }));
}

let currentPts = [];

function drawChart() {
  const b = DATA.baskets[curBasket];
  const ser = getActiveSeries(b);
  currentPts = ser;

  const canvas = document.getElementById("crowdChart");
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = rect.width * dpr;
  canvas.height = rect.height * dpr;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);

  const W = rect.width;
  const H = rect.height;
  const padL = 40, padR = 52, padT = 14, padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  ctx.clearRect(0, 0, W, H);
  if (!ser.length) {
    canvas._chartGeom = null;
    ctx.fillStyle = "#6B7280";
    ctx.font = "14px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("暂无有效读数", W / 2, H / 2);
    return;
  }

  const yOf = v => padT + (1 - v / 10.0) * plotH;
  ctx.fillStyle = "rgba(200, 30, 30, 0.035)";
  ctx.fillRect(padL, yOf(10.0), plotW, yOf(9.0) - yOf(10.0));
  ctx.fillStyle = "rgba(180, 83, 9, 0.035)";
  ctx.fillRect(padL, yOf(9.0), plotW, yOf(8.0) - yOf(9.0));

  const navs = ser.map(x => x.nav);
  let pMin = Math.min(...navs);
  let pMax = Math.max(...navs);
  const pSpan = Math.max(5, pMax - pMin);
  pMin = Math.floor((pMin - pSpan * 0.08) / 5) * 5;
  pMax = Math.ceil((pMax + pSpan * 0.08) / 5) * 5;

  const xOf = i => padL + (ser.length <= 1 ? 0 : (i / (ser.length - 1)) * plotW);
  const yCrowd = yOf;
  const yPrice = v => padT + (1 - (v - pMin) / (pMax - pMin)) * plotH;

  ctx.font = "11px 'SF Mono', Menlo, monospace";
  ctx.textBaseline = "middle";
  for (let lv = 0; lv <= 10; lv += 2) {
    const y = yCrowd(lv);
    ctx.strokeStyle = "#EFECE6";
    ctx.lineWidth = 1;
    ctx.setLineDash([]);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    ctx.fillStyle = "#6B7280";
    ctx.textAlign = "right";
    ctx.fillText(String(lv), padL - 8, y);
  }

  const nTicks = 5;
  for (let k = 0; k <= nTicks; k++) {
    const pv = pMin + (k / nTicks) * (pMax - pMin);
    ctx.fillStyle = "#6B7280";
    ctx.textAlign = "left";
    ctx.fillText(pv.toFixed(0), W - padR + 8, yPrice(pv));
  }

  // Reference lines: 5.0 / 8.0 / 9.0
  ctx.strokeStyle = "rgba(75, 85, 99, 0.45)";
  ctx.lineWidth = 1.2;
  ctx.setLineDash([]);
  ctx.beginPath(); ctx.moveTo(padL, yCrowd(5.0)); ctx.lineTo(W - padR, yCrowd(5.0)); ctx.stroke();

  ctx.strokeStyle = "rgba(180, 83, 9, 0.55)";
  ctx.lineWidth = 1.1;
  ctx.setLineDash([2, 4]);
  ctx.beginPath(); ctx.moveTo(padL, yCrowd(8.0)); ctx.lineTo(W - padR, yCrowd(8.0)); ctx.stroke();

  ctx.strokeStyle = "rgba(200, 30, 30, 0.55)";
  ctx.lineWidth = 1.1;
  ctx.setLineDash([5, 5]);
  ctx.beginPath(); ctx.moveTo(padL, yCrowd(9.0)); ctx.lineTo(W - padR, yCrowd(9.0)); ctx.stroke();
  ctx.setLineDash([]);

  const tickCount = Math.min(7, ser.length);
  ctx.fillStyle = "#6B7280";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let t = 0; t < tickCount; t++) {
    const idx = tickCount === 1 ? 0 : Math.round((t / (tickCount - 1)) * (ser.length - 1));
    ctx.fillText(ser[idx].d, xOf(idx), H - padB + 8);
  }

  // Price index line
  ctx.strokeStyle = "#64748B";
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  ser.forEach((pt, i) => {
    const x = xOf(i), y = yPrice(pt.nav);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  // Faint unsmoothed raw crowding line (default reference)
  if (b.kind !== "main20" && cmpMode === "raw_ref") {
    ctx.strokeStyle = "rgba(22, 163, 74, 0.27)";
    ctx.lineWidth = 1.15;
    ctx.beginPath();
    ser.forEach((pt, i) => {
      const x = xOf(i), y = yCrowd(pt.c_raw);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  // Draw vertical PIT weekly-snapshot boundary marker (2026-07-13) for official ETF baskets
  if (b.weekly_pit_start) {
    const pitIdx = ser.findIndex(pt => pt.d >= b.weekly_pit_start);
    if (pitIdx > 0 && pitIdx < ser.length - 1) {
      const px = xOf(pitIdx);
      ctx.save();
      ctx.strokeStyle = "rgba(29, 78, 216, 0.35)";
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(px, padT);
      ctx.lineTo(px, H - padB);
      ctx.stroke();
      ctx.fillStyle = "rgba(29, 78, 216, 0.72)";
      ctx.font = "10px -apple-system, sans-serif";
      ctx.fillText("周快照PIT起", Math.min(px + 4, W - padR - 64), padT + 11);
      ctx.restore();
    }
  }

  // Optional V1 original overlay
  if (b.kind !== "main20" && cmpMode === "v1_ref") {
    ctx.strokeStyle = "#9CA3AF";
    ctx.lineWidth = 1.35;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    let started = false;
    ser.forEach((pt, i) => {
      if (!isFiniteNum(pt.c_v1)) {
        started = false;
        return;
      }
      const x = xOf(i), y = yCrowd(pt.c_v1);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // Optional selected sub-indicator curve (breaks cleanly on null/non-finite gaps; never plots null as 0)
  if (selectedSubKey) {
    ctx.strokeStyle = "#7C3AED";
    ctx.lineWidth = 1.65;
    ctx.beginPath();
    let started = false;
    ser.forEach((pt, i) => {
      const v = pt[selectedSubKey];
      if (!isFiniteNum(v)) {
        started = false;
        return;
      }
      const x = xOf(i), y = yCrowd(v);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  // Main V2.2 EMA3 Crowding line
  ctx.strokeStyle = "#16A34A";
  ctx.lineWidth = 2.25;
  ctx.beginPath();
  ser.forEach((pt, i) => {
    const x = xOf(i), y = yCrowd(pt.c);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();
  if (ser.length === 1) {
    ctx.fillStyle = "#16A34A";
    ctx.beginPath(); ctx.arc(xOf(0), yCrowd(ser[0].c), 3, 0, Math.PI * 2); ctx.fill();
  }

  canvas._chartGeom = { padL, padR, padT, padB, plotW, plotH, W, H, xOf, yCrowd, yPrice };
}

function toggleSubKey(key) {
  selectedSubKey = (selectedSubKey === key) ? null : key;
  document.getElementById("subLegend").style.display = selectedSubKey ? "inline-flex" : "none";
  document.getElementById("clearSubBtn").style.display = selectedSubKey ? "inline" : "none";
  if (selectedSubKey) {
    document.getElementById("subLegendName").textContent = SUB_META[selectedSubKey];
  }
  renderTerminalTable();
  drawChart();
}

function renderTerminalTable() {
  const b = DATA.baskets[curBasket];
  const ser = getActiveSeries(b);
  const L = b.latest;

  document.getElementById("termTitle").textContent = `${b.name} — 拥挤度走势`;
  const badge = document.getElementById("termStateBadge");
  badge.className = `badge ${stateBadgeClass(L.state_code)}`;
  badge.textContent = L.state_label;

  const main = b.kind === "main20";
  const span = ser.length ? `${ser[0].d} 至 ${ser[ser.length - 1].d} (${ser.length} 个交易日)` : "暂无有效读数";
  const gate = main ? DATA.admission[curBasket] : null;
  const details = main
    ? `${gate.quarter} ${admissionLabel(curBasket)} · 季初合格 ${fmtNum(gate.n_elig, 0)} 只 · 波动率 ${fmtNum(gate.vol_252 == null ? null : gate.vol_252 * 100, 1, "%")} / 门槛 ${fmtNum(gate.vol_threshold == null ? null : gate.vol_threshold * 100, 1, "%")} · 按本周成员回算`
    : `成分 ${b.n_members} 只 · ${b.source_note}`;
  document.getElementById("termSubtitle").textContent =
    `${span} · ${details} · 最新 EMA3 总分 ${fmtNum(L.crowding, 2)}${main ? "" : ` (当日瞬时 ${fmtNum(L.crowding_raw, 2)})`}`;

  const selCls = k => (selectedSubKey === k ? "sub-row selected-sub" : "sub-row");

  document.getElementById("termTableBody").innerHTML = `
    <tr class="${selCls('s_mom')}" data-sub="s_mom">
      <td><strong>收益率 (1/3)</strong></td>
      <td>MA200 年线偏离度 <span style="color:#8C939E;">(500日窗)</span></td>
      <td class="num mono">${fmtSigned(L.bias200_pct, 2, "%")}</td>
      <td class="num mono">${isFiniteNum(L.p_bias200) ? fmtNum(L.p_bias200, 1, "% 分位") : "—"}</td>
      <td class="num mono ${scoreClass(L.s_mom)}">${fmtNum(L.s_mom, 2)} ${main ? "" : `<span style="color:#8C939E;">(${fmtNum(L.s_mom_raw, 1)})</span>`}</td>
      <td class="num mono" rowspan="2" style="vertical-align:middle;font-weight:600;border-left:1px solid var(--border-subtle);">${fmtNum(L.d_ret, 2)}</td>
    </tr>
    <tr class="${selCls('s_vol')}" data-sub="s_vol">
      <td></td>
      <td>20日超额波动率 × 60日回撤门控 <span style="color:#8C939E;">(500日窗)</span></td>
      <td class="num mono">${main ? fmtNum(L.dd60_pct, 1, "%") + " 回撤" : `${fmtNum(L.exvol20_pct, 2)}% <span style="color:#8C939E;">(回撤 -${fmtNum(L.dd60_pct, 1)}%)</span>`}</td>
      <td class="num mono">${main ? "" : fmtNum(L.p_exvol_raw, 1, "%") + " × "}门控 ${fmtNum(L.dd_gate, 2)}</td>
      <td class="num mono ${scoreClass(L.s_exvol)}">${fmtNum(L.s_exvol, 2)} ${main ? "" : `<span style="color:#8C939E;">(${fmtNum(L.s_exvol_raw, 1)})</span>`}</td>
    </tr>
    <tr class="${selCls('s_dvs')}" data-sub="s_dvs">
      <td><strong>交易量 (1/3)</strong></td>
      <td>${main ? "成分股成交额占本库美股普通股比" : "5日均值 · 成分股成交占本库美股普通股比"} <span style="color:#8C939E;">(500日窗)</span></td>
      <td class="num mono">${main ? fmtNum(L.dvs_pct, 2, "%") + "（末日）" : `$${fmtNum(L.dv5_usd_bn, 2)}B/日 (占 ${fmtNum(L.dv5_share_pct, 2)}%)`}</td>
      <td class="num mono">${isFiniteNum(L.p_dvshare) ? fmtNum(L.p_dvshare, 1, "% 分位") : "—"}</td>
      <td class="num mono ${scoreClass(L.s_dvshare)}">${fmtNum(L.s_dvshare, 2)} ${main ? "" : `<span style="color:#8C939E;">(${fmtNum(L.s_dvshare_raw, 1)})</span>`}</td>
      <td class="num mono ${scoreClass(L.d_vol)}" rowspan="2" style="vertical-align:middle;font-weight:600;border-left:1px solid var(--border-subtle);">${fmtNum(L.d_vol, 2)}</td>
    </tr>
    <tr class="${selCls('s_trn')}" data-sub="s_trn">
      <td></td>
      <td>${main ? "成分股合计日换手率" : "5日均值 · 成分股合计日换手率"} <span style="color:#8C939E;">(500日窗)</span></td>
      <td class="num mono">${main ? fmtNum(L.turn_pct, 3, "%") + "（末日）" : fmtNum(L.turn5_pct, 3, "%/日")}</td>
      <td class="num mono">${isFiniteNum(L.p_turn) ? fmtNum(L.p_turn, 1, "% 分位") : "—"}</td>
      <td class="num mono ${scoreClass(L.s_turn)}">${fmtNum(L.s_turn, 2)} ${main ? "" : `<span style="color:#8C939E;">(${fmtNum(L.s_turn_raw, 1)})</span>`}</td>
    </tr>
    <tr class="${selCls('s_val')}" data-sub="s_val">
      <td><strong>估值 (1/3)</strong></td>
      <td>市销率倒数 TTM SP <span style="color:#15803D;font-weight:500;">${main ? "(500–1000 日窗)" : `(有界 ${fmtNum(L.val_window_days, 0)}日窗)`}</span></td>
      <td class="num mono">SP ${fmtNum(L.sp_pct, 2, "%")}${main ? "" : ` <span style="color:#8C939E;">(即 P/S ${fmtNum(L.ps_multiple, 2, "x")})</span>`}</td>
      <td class="num mono">${isFiniteNum(L.p_sp_crowd) ? "昂贵分位 " + fmtNum(L.p_sp_crowd, 1, "%") : "—"}</td>
      <td class="num mono ${scoreClass(L.s_val)}">${fmtNum(L.s_val, 2)} ${main ? "" : `<span style="color:#8C939E;">(${fmtNum(L.s_val_raw, 1)})</span>`}</td>
      <td class="num mono ${scoreClass(L.d_val)}" style="font-weight:600;border-left:1px solid var(--border-subtle);">${fmtNum(L.d_val, 2)}</td>
    </tr>
    <tr class="${selCls('s_como')} como-row" data-sub="s_como">
      <td><strong>抱团</strong> <span style="color:var(--purple);font-size:11.5px;font-weight:500;">(独立·不计总分)</span></td>
      <td>20日剔除SPY残差相关性 <span style="color:#8C939E;">(衡量成分股齐涨齐跌程度)</span></td>
      <td class="num mono">${isFiniteNum(L.como20_corr) ? 'r = ' + fmtNum(L.como20_corr, 3) : '—'}${isFiniteNum(L.como20_n_valid) ? ` <span style="color:#8C939E;">(${L.como20_n_valid}只有效)</span>` : ''}</td>
      <td class="num mono">${isFiniteNum(L.p_como_raw) ? `${fmtNum(L.p_como_raw, 1)}% 分位` + (isFiniteNum(L.s_como_gated) ? ` <span style="color:#8C939E;">(门控 ${fmtNum(L.s_como_gated, 2)})</span>` : '') : (!isFiniteNum(L.s_como) && isFiniteNum(L.como20_valid_days) ? `<span style="color:var(--amber);">历史 ${L.como20_valid_days}/500 日</span>` : '—')}</td>
      <td class="num mono" style="color:${isHighComo(L) ? 'var(--purple)' : 'var(--text)'};font-weight:${isHighComo(L) ? '600' : '500'};">${isFiniteNum(L.s_como) ? `${fmtNum(L.s_como, 2)}${main ? "" : ` <span style="color:#8C939E;">(${fmtNum(L.s_como_raw, 1)})</span>`}` : '<span style="color:#8C939E;">—</span>'}</td>
      <td class="num" style="border-left:1px solid var(--border-subtle);vertical-align:middle;">
        <div class="mono" style="font-weight:600;color:${isFiniteNum(L.crowd_4d_hi) && L.crowd_4d_hi >= 8.0 ? 'var(--amber)' : 'var(--text)'};">${isFiniteNum(L.crowd_4d_hi) ? '4D ' + fmtNum(L.crowd_4d_hi, 2) : '—'}</div>
        <div style="font-size:11px;color:var(--muted);">${L.dual_action_label || '—'}</div>
      </td>
    </tr>
  `;

  document.querySelectorAll("#termTableBody tr.sub-row").forEach(tr => {
    tr.addEventListener("click", () => toggleSubKey(tr.getAttribute("data-sub")));
  });
}

function renderBasketDetails() {
  const b = DATA.baskets[curBasket];

  const topList = b.constituents_top || [];
  const bucketStats = b.bucket_stats || [];
  const episodes = b.episodes_ge8 || [];
  if (DATA.partitions) {
    const main = b.kind === "main20";
    document.getElementById("bucketCard").hidden = !bucketStats.length;
    document.getElementById("episodeCard").hidden = !b.episodes_ge8 || !b.valid_end;
    document.getElementById("constDesc").hidden = main;
    document.getElementById("constWeightHead").textContent = main ? "最近调仓权重" : "市值权重";
    document.querySelectorAll(".benchmark-const-col").forEach(th => { th.hidden = main; });
    if (main) {
      document.getElementById("constTitle").textContent = `${b.name} — 最近调仓成分`;
      const date = b.latest.rebalance_date || "—";
      document.getElementById("constCountBadge").textContent =
        `${date} · 有效 ${fmtNum(b.latest.n_active, 0)} 只 · 展示 ${topList.length} 只`;
      document.getElementById("constBody").innerHTML = topList.map(c => `
        <tr><td class="mono"><strong>${escapeHtml(c.symbol)}</strong></td>
        <td class="num mono">${fmtNum(c.rebalance_weight_pct, 2, "%")}</td></tr>
      `).join("");
      return;
    }
  }
  const hasValidEnd = Boolean(b.valid_end);
  const isLagging = hasValidEnd && b.valid_end < DATA.as_of;
  document.getElementById("constTitle").textContent = isLagging
    ? `${b.name} — 成分股成交额与权重明细（截至 ${b.valid_end}）`
    : `${b.name} — 成分股成交额与权重明细`;
  const countText = b.constituents_total_count > topList.length
    ? `前 ${topList.length} / 共 ${b.constituents_total_count} 只`
    : `共 ${b.constituents_total_count || 0} 只`;
  document.getElementById("constCountBadge").textContent = !hasValidEnd
    ? "无有效数据"
    : (isLagging ? `截至 ${b.valid_end} · ${countText}` : countText);

  document.getElementById("constBody").innerHTML = (!hasValidEnd || !topList.length)
    ? `<tr><td colspan="5" style="color:#8C939E;text-align:center;">无有效数据</td></tr>`
    : topList.map(c => `
    <tr>
      <td class="mono"><strong>${escapeHtml(c.symbol)}</strong></td>
      <td style="color:var(--muted);">${escapeHtml(c.name)}</td>
      <td class="num mono">$${fmtNum(c.dv5_bn, 2)}B</td>
      <td class="num mono">${fmtNum(c.dv_wt_pct, 1)}%</td>
      <td class="num mono">${fmtNum(c.mcap_wt_pct, 1)}%</td>
    </tr>
  `).join("");

  document.getElementById("bucketCardTitle").textContent = `${b.name} — 分档后 60 日表现 (EMA3 序列)`;
  document.getElementById("basketBucketBody").innerHTML = !bucketStats.length
    ? `<tr><td colspan="6" style="color:#8C939E;text-align:center;">无有效数据</td></tr>`
    : bucketStats.map(st => {
    if (!st.n_days) {
      return `<tr><td style="color:#8C939E;">${st.bucket}</td><td class="num mono" style="color:#8C939E;">0</td><td colspan="4" class="num" style="color:#8C939E;">未触发</td></tr>`;
    }
    const rowStyle = st.is_baseline ? 'style="background:#F4F3EF;font-weight:600;"' : '';
    const vsBase = st.is_baseline ? '自身基线' : fmtSigned(st.fwd60_vs_base, 2, 'pp');
    const vsCls = st.is_baseline ? '' : (st.fwd60_vs_base >= 0 ? 'pos' : 'neg');
    return `<tr ${rowStyle}>
      <td>${st.bucket}</td>
      <td class="num mono">${st.n_days}</td>
      <td class="num mono ${st.fwd60_mean >= 0 ? 'pos' : 'neg'}">${fmtSigned(st.fwd60_mean)}</td>
      <td class="num mono ${vsCls}">${vsBase}</td>
      <td class="num mono neg">${fmtNum(st.fwd60_mdd_mean, 2)}%</td>
      <td class="num mono ${st.prob_dd15_60d >= 50 ? 'neg' : ''}">${fmtNum(st.prob_dd15_60d, 1)}%</td>
    </tr>`;
  }).join("");

  document.getElementById("episodeCardTitle").textContent = `${b.name} — 迟滞偏热灯亮起事件 (${episodes.length} 轮)`;
  const eBody = document.getElementById("episodeBody");
  if (!episodes.length) {
    eBody.innerHTML = `<tr><td colspan="5" style="color:#8C939E;text-align:center;">样本期内未亮起偏热灯</td></tr>`;
  } else {
    eBody.innerHTML = episodes.slice().reverse().map(ep => `<tr>
      <td class="mono">${ep.date}</td>
      <td class="num mono warn">${fmtNum(ep.score, 2)} <span style="color:#8C939E;">(${fmtNum(ep.raw_score, 1)})</span></td>
      <td class="num mono ${ep.fwd20_ret !== null ? (ep.fwd20_ret >= 0 ? 'pos' : 'neg') : ''}">${ep.fwd20_ret !== null ? fmtSigned(ep.fwd20_ret) : '未满20日'}</td>
      <td class="num mono ${ep.fwd60_ret !== null ? (ep.fwd60_ret >= 0 ? 'pos' : 'neg') : ''}">${ep.fwd60_ret !== null ? fmtSigned(ep.fwd60_ret) : '未满60日'}</td>
      <td class="num mono neg">${ep.fwd60_mdd !== null ? fmtNum(ep.fwd60_mdd, 2) + '%' : '—'}</td>
    </tr>`).join("");
  }
}

function setupInteractions() {
  document.getElementById("clearSubBtn").addEventListener("click", () => toggleSubKey(selectedSubKey));

  document.querySelectorAll("#rangeBtns .btn-toggle").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#rangeBtns .btn-toggle").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      curRange = btn.getAttribute("data-range");
      renderAll();
    });
  });

  document.querySelectorAll("#cmpBtns .btn-toggle").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#cmpBtns .btn-toggle").forEach(x => x.classList.remove("active"));
      btn.classList.add("active");
      cmpMode = btn.getAttribute("data-cmp");
      document.getElementById("rawLegend").style.display = cmpMode === "raw_ref" ? "inline-flex" : "none";
      document.getElementById("v1Legend").style.display = cmpMode === "v1_ref" ? "inline-flex" : "none";
      drawChart();
    });
  });

  const canvas = document.getElementById("crowdChart");
  const tip = document.getElementById("chartTooltip");

  canvas.addEventListener("mousemove", e => {
    const g = canvas._chartGeom;
    if (!g || !currentPts.length) return;
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    if (mx < g.padL || mx > g.W - g.padR) {
      tip.style.display = "none";
      drawChart();
      return;
    }
    const idx = Math.max(0, Math.min(currentPts.length - 1, Math.round(((mx - g.padL) / g.plotW) * (currentPts.length - 1))));
    const pt = currentPts[idx];

    drawChart();
    const ctx = canvas.getContext("2d");
    const x = g.xOf(idx);
    ctx.save();
    ctx.strokeStyle = "rgba(30, 41, 59, 0.28)";
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(x, g.padT); ctx.lineTo(x, g.H - g.padB); ctx.stroke();

    ctx.fillStyle = "#16A34A";
    ctx.beginPath(); ctx.arc(x, g.yCrowd(pt.c), 4, 0, Math.PI * 2); ctx.fill();

    if (selectedSubKey && isFiniteNum(pt[selectedSubKey])) {
      ctx.fillStyle = "#7C3AED";
      ctx.beginPath(); ctx.arc(x, g.yCrowd(pt[selectedSubKey]), 3.5, 0, Math.PI * 2); ctx.fill();
    }

    ctx.fillStyle = "#475569";
    ctx.beginPath(); ctx.arc(x, g.yPrice(pt.nav), 3.5, 0, Math.PI * 2); ctx.fill();
    ctx.restore();

    const comoTipPart = pt.s_como !== undefined ? ` · 抱团 ${fmtNum(pt.s_como, 1)}` : "";
    tip.innerHTML = `
      <div class="mono" style="font-weight:600;color:#1C1F24;margin-bottom:3px;">${pt.d} · <span style="color:${scoreColor(pt.c, pt.st)};">${pt.st_lbl || pt.st}</span></div>
      <div>EMA3 拥挤度：<strong class="mono" style="color:${scoreColor(pt.c, pt.st)};">${fmtNum(pt.c, 2)}</strong>${isFiniteNum(pt.c_raw) ? ` <span class="mono" style="color:#8C939E;">(瞬时 ${fmtNum(pt.c_raw, 2)})</span>` : ""}</div>
      ${cmpMode === "v1_ref" && isFiniteNum(pt.c_v1) ? `<div style="color:#6B7280;">原图 V1 口径：<span class="mono">${fmtNum(pt.c_v1, 2)}</span></div>` : ''}
      ${selectedSubKey ? `<div style="color:#7C3AED;">${SUB_META[selectedSubKey] || selectedSubKey}：<strong class="mono">${fmtNum(pt[selectedSubKey], 2)}</strong></div>` : ''}
      <div>价格指数：<span class="mono">${fmtNum(pt.nav, 2)}</span></div>
      <div style="color:#5F6672;margin-top:3px;" class="mono">年线 ${fmtNum(pt.s_mom, 1)} · 波动 ${fmtNum(pt.s_vol, 1)} · 占比 ${fmtNum(pt.s_dvs, 1)} · 换手 ${fmtNum(pt.s_trn, 1)} · 估值 ${fmtNum(pt.s_val, 1)}${comoTipPart}</div>
    `;
    tip.style.display = "block";
    const tipW = tip.offsetWidth;
    const leftPos = (x + 16 + tipW > g.W - g.padR) ? Math.max(8, x - tipW - 14) : (x + 14);
    tip.style.left = leftPos + "px";
    tip.style.top = "16px";
  });

  canvas.addEventListener("mouseleave", () => {
    tip.style.display = "none";
    drawChart();
  });

  window.addEventListener("resize", () => drawChart());
}

function renderAll() {
  if (DATA.partitions) {
    const main = DATA.baskets[curBasket].kind === "main20";
    document.getElementById("cmpBtns").hidden = main;
    document.getElementById("rawLegend").style.display = !main && cmpMode === "raw_ref" ? "inline-flex" : "none";
    document.getElementById("v1Legend").style.display = !main && cmpMode === "v1_ref" ? "inline-flex" : "none";
    document.getElementById("chartTooltip").style.display = "none";
  }
  renderStrip();
  renderTerminalTable();
  renderBasketDetails();
  drawChart();
}

initStatic();
setupInteractions();
renderAll();
</script>
</body>
</html>
"""


def render_dashboard_html(payload: dict) -> str:
    """Render self-contained interactive HTML dashboard from crowding payload."""
    compact = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    safe_json = compact.replace("</", "<\\/").replace("<!--", "<\\!--")
    return TEMPLATE.replace("__CROWDING_JSON_PAYLOAD__", safe_json)
