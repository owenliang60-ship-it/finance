---
name: technical-analysis
description: "用 TradingView 官方 MCP 跑 Boss 自研核心技术指标（Supertrend+奶牛通道、Vol+RVOL 放量、双轴极端度 Z+S），按「趋势 / 极端 / 交易量」三板块完整输出面板 table 全部字段与结构化技术面结论。Use when the user runs /technical-analysis SYMBOL or asks 技术分析、看下某票技术面、跑一下技术指标、technical analysis. Not for 基本面深度研究 (deep-analysis)、估值情景 (valuation) 或期权策略 (options)."
invocation: user
arguments:
  - name: symbol
    required: true
  - name: timeframe
    required: false
---

# /technical-analysis — 技术分析工作流（趋势 · 极端 · 交易量）

通过 TradingView 官方 MCP 运行 Boss 自研 3 个 Pine Script 指标，完整输出三板块面板读数与 HTML 报告。

## 外部 Pine Script 指标注册表（SSOT）

| # | 板块 | 指标 | `script_id` | 锁定 `inputs` |
|---|---|---|---|---|
| 1 | 趋势 + 原版偏离 D | `Supertrend + 奶牛趋势通道融合版` | `USER;8dcbfa5121224924a628debb477acdfa` | 全默认（需 ≥ v12.0） |
| 2 | 交易量 | `Vol + RVOL 放量融合版` | `USER;a0bef3508ac84f1aa172f777b42f0e65` | `{"in_0": 20, "in_2": 22, "in_3": "标准差 (均值 + Nσ)", "in_4": 120, "in_5": 2}`（⚠️ `in_4=120` 非默认） |
| 3 | 极端 Z+S | `双轴极端度 Z + S (Extremity v6.0)` | `USER;7f326d06847949d88ec575d7c06df095` | 全默认（需 ≥ v10.0） |

## 执行流程与 Fail-Closed 门控

1. 默认 `timeframe = "1D"`；裸代码先调 `tradingview:mcp-tv-search-symbols` 确认 `EXCHANGE:TICKER`（美股优先 NASDAQ/NYSE/AMEX，加密优先 `BINANCE:xxxUSDT`），禁止猜测。
2. 同轮并行调 `mcp-tv-get-ohlcv`（`count: 10`）+ 上表 3 指标 `mcp-tv-run-pine-indicator`（`return_bars: 10`）；跑 1D 时建议顺带拉 `#1` 的 1W 作大级别背景。
3. **Fail-Closed**：任一 MCP 失败/超时/未授权立即报错停止，不估数填补；用 `metainfo.plots[].title` 匹配 `plot_id`，不硬编码编号；面板隐藏字段缺失显式标降级。
4. 禁止手写 HTML：组装全量 JSON 通过 stdin 调 `/Users/owen/.gemini/config/sidecars/daily-technical-analysis/render_ta_html.py --output "/Users/owen/CC workspace/Finance/notes/ta/YYYY-MM-DD_<SYMBOL>_技术分析.html"`（字段契约直接读该脚本）。

## 判读映射与防误判硬规则

- **统一高亮**：仅最新已收盘当根 K 线新触发翻向（ST/奶牛/双多/双空）、Z 跨过 `±1.5σ/±2.0σ` 轨、或原版偏离 D 跨过 90%/10% 阈值时用 `**🚨 ...**`；近 10 根历史事件用普通文字。
- **`MCP_盘面定性码`**：`-3` 恐慌急杀·慎接飞刀；`-2` 减速超跌·观察企稳；`-1` 超跌警戒；`0` 常态；`1` 急杀回踩·假极端；`2` 慢牛钝化·禁逆势；`3` 喷发过热·止盈警戒。
- **防误判红线**：
  - `-3 恐慌急杀` 禁止给「可抄底」结论，需等进 `-2` 或 `-2σ` 防抖止跌；
  - `2 慢牛钝化` 禁止仅凭高位建议逆势做空；
  - `1 急杀回踩·假极端` 必须明确提示非大级别底部极端；
  - 条件历史基准率仅有真实回测统计时才写，不凭印象估；
  - 翻向与止跌以收盘确认为准；聊天输出一屏 4 句结论 + 1W 背景 + HTML 链接（需接 `/options` 或 `/deep-analysis` 时末尾附 `ta_handoff` YAML，缺失填 `null` 入 `degraded`）。
