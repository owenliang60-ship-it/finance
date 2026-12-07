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
| 3 | 极端 Z+S | `双轴极端度 Z + S (Extremity v6.1)` | `USER;8655a6df5f3341c2b1ce7b0417bb5848` | 全默认（Z警戒 2.0σ / Z极值 2.5σ / S极值 2.0σ，version ≥ 1.0） |

## 执行流程与 Fail-Closed 门控

1. 默认 `timeframe = "1D"`；裸代码先调 `tradingview:mcp-tv-search-symbols` 确认 `EXCHANGE:TICKER`（美股优先 NASDAQ/NYSE/AMEX，加密优先 `BINANCE:xxxUSDT`），禁止猜测。
2. 同轮并行调 `mcp-tv-get-ohlcv`（`count: 11`）+ `#2` `mcp-tv-run-pine-indicator`（`return_bars: 11`）+ `#1` 与 `#3` `mcp-tv-run-pine-indicator`（`timeframe="1D"` 时传 `return_bars: 35`，用于核验近 30 交易日首颗红菱形与翻多重置）；跑 1D 时建议顺带拉 `#1` 的 1W 作大级别背景。
3. **两级已收盘对齐与 Fail-Closed**：若返回序列末根 `last_bar_forming=true`，先剔除未收盘末根；**首颗红菱形与翻多核验只对齐完整的 `#1/#3` 已收盘历史（35 根剔除未收盘末根后约 34 根，不被 11 根的 OHLCV/`#2` 截短）；面板近 10 根展示与 `Y2` 再按 OHLCV 与 `#1/#2/#3` 四路共同已收盘时间戳对齐取末 10 根与末 2 根**。任一 MCP 失败/超时/未授权立即报错停止，不估数填补；用 `metainfo.plots[].title` 匹配 `plot_id`（`#3` 红菱形按云端原 plot title `恐慌急杀 · 慎接飞刀` 或 `MCP_盘面定性码 == -3` 匹配，翻多严格判 `== 1`，严禁把 `null` 当翻多）；v6.1 的 `MCP_Z历史分位 / MCP_S历史分位` 仅计算最后 2 根，更早历史根为 `null` 属正常设计非降级。
4. 禁止手写 HTML：组装全量 JSON（`extremity` 填 `band_p20 / band_m20 / band_p25 / band_m25`）通过 stdin 调 `/Users/owen/.gemini/config/sidecars/daily-technical-analysis/render_ta_html.py --output "/Users/owen/CC workspace/Finance/notes/ta/YYYY-MM-DD_<SYMBOL>_技术分析.html"`（字段契约直接读该脚本）。

## 判读映射与防误判硬规则

- **统一高亮**：仅最新已收盘当根 K 线新触发翻向（ST/奶牛/双多/双空）、Z 跨过 `±2.0σ / ±2.5σ` 轨、当根新进 `-3`（含 Z 已在轨外而 S 新下穿 `-2.0σ` 加速触发本波首颗红菱形）、或原版偏离 D 跨过 90%/10% 阈值时用 `**🚨 ...**`；美股休市续报日沿用上日读数但**不重复标新**；近 10 根历史事件用普通文字。
- **`MCP_盘面定性码`（唯一准绳，正向按 Pine `+3 → +2 → +1` 排他顺序）**：`-3` 恐慌急杀·禁个股/杠杆接刀（`Z ≤ -2.5σ & S ≤ -2.0σ`）；`-2` 减速超跌·观察企稳（`Z ≤ -2.5σ` 且 `S > -2.0σ`）；`-1` 超跌警戒（`-2.5σ < Z ≤ -2.0σ`）；`0` 常态；`3` 喷发过热·止盈警戒（`Z ≥ +2.5σ` 或 `+2.0σ & S ≥ +2.0σ`）；`2` 慢牛钝化·禁逆势（`Z ≥ +2.0σ` 且非 `+3`）；`1` 急杀回踩·假极端（`Z > -1.7σ & S ≤ -1.5σ` 且非 `+2/+3/-1/-2/-3`）。
- **防误判红线**：
  - `-3` 分池施策：**个股（防类型 C 单点坏死）/ 杠杆合约 / 高波近月买权 / 裸卖 Put** 严禁左侧接飞刀；仅 **`QQQ / SOXX / 零杠杆现货 BTC`** 按《自我修养》30% 极端现金池 1234 规则独立报告「本波首颗红菱形日期与是否当根新首枪」（窗口内有翻多起点且仅当根 `-3` 报首颗；已有前颗报前颗日期；左边界无翻多起点报「首次未确认」）；事前死线（闸门 B）、30 天封枪、10 万美元总风险与是否已挂单均标 `【需人工核对】` 并写成条件句，绝不把盘后/08:05 晨报价当作首日开盘 `P1` 追单；撤单/翻多交接提醒独立于当前是否 `-3`（30 交易日从经人工核对的首枪成交日起算）；
  - `-1 / -2` 警戒带：白名单个股 30% 主动进攻池参考 `-2.0σ` 警戒带（未翻多前左侧试探至多 4 成 + `-20%` 硬止损，加仓等奶牛通道翻多双多共振）；
  - `+2 / +3` 顶部镜像防呆：禁追高重仓、禁主观摸顶做空，主动进攻仓底仓交双轨 `trendstop`（40% LTH 不设止损）；
  - `1 急杀回踩·假极端` 必须明确提示非大级别底部极端；
  - 条件历史基准率仅有真实回测统计时才写，不凭印象估；
  - 翻向与止跌以收盘确认为准；聊天输出一屏 4 句结论 + 1W 背景 + HTML 链接（需接 `/options` 或 `/deep-analysis` 时末尾附 `ta_handoff` YAML，缺失填 `null` 入 `degraded`）。
