---
name: valuation
description: "估值情景工作流：用只读 market.db 与手写台账，为单只股票生成四面板实时估值大屏（分部营收 × 净利率 × P/E，含台账参考情景）的交互 HTML，带三态门控与熔断。Use when the user runs /valuation SYMBOL or asks 估值、反推、情景估值、现价隐含了什么. Not for 多 agent 深度研究 (deep-analysis) or 期权策略 (options)."
invocation: user
arguments:
  - name: symbol
    required: true
---

# /valuation — 估值情景工作流

入口：`scripts/valuation.py`（执行 `.venv/bin/python scripts/valuation.py --schema` 获取实时台账字段、门控容差与退出码合约；样例见 `tests/fixtures/valuation/ACME/ledger.toml`）。

## 工作流与判断边界

1. 执行 `./sync_to_cloud.sh --pull` 拉取最新只读 `market.db`。
2. 查 `terminal/valuation/ledgers/<SYMBOL>/ledger.toml`；不存在则新建（台账与 `sources/` 原文属研究资产，可直接落主目录）。仅当一级收入轴有多种合理划分时才问 Boss。
3. 抓取一手披露原文存 `sources/<id>.txt`，填 `sha256` 与逐字 `quote`；指引必须标注 `period_type`、`denominator`、`is_lower_bound`。
4. 运行 `.venv/bin/python scripts/valuation.py <SYMBOL> --ledger terminal/valuation/ledgers/<SYMBOL>/ledger.toml`。
5. 按 stdout JSON 的 `exit_code` 处理：0 直接交付；10 交付并在首行列出全部 `non_verified` 被剔除项；20 整页熔断不交付结论，仅报告阻断原因；1/2 修台账或参数后重跑。
6. 若 `g4_reextract` 非空，换异构模型复抽核对（Antigravity/CC 走 Codex `gpt-6.2-astra`；Codex 主控用全新只读子代理并标「同源降级」）。遇 G3 阻断时向 Boss 说明股本跳变/拆股/分部重述，获确认后再写 `[[acks]]`。
7. 回复仅给一屏纯算术读数（只用 VERIFIED 数字）和 HTML `file://` 链接：现价隐含 EPS 增速 vs 共识、现价隐含 NTM P/E 历史分位、现价距台账各 `[[scenarios]]` 中值价的百分比距离。

## 领域红线（不可违反）

- 严禁输出「低估 / 高估」判词或头寸建议。
- 非 VERIFIED 数字不得引用进正文，只可作为「被剔除项」列出。
- `[[scenarios]]` 与 `consensus_weight` 只能由 Boss 确认，严禁替 Boss 填权重。
- 过门控的指引只作文字备注，不进算术；`run_rate` 或下限指引同样不进算术。
