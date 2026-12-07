---
name: vol-scan
description: "确定性期权波动率扫描：在云端只读跑 scripts/vol_scan.py，输出 HV 面板、振幅收缩、逐到期日 ATM IV、期限结构与远期波动率、25Δ Skew、30D IV 分位（带新鲜度门控）、财报与板块事件位置、ATM Calendar 模板与 Mid/Natural 情景盈亏网格。Use when the user runs /vol-scan or asks 扫一下波动率、IV 扫描、期限结构、哪个标的适合做 calendar. Not for 构建交易卡 (options) or 深度研究 (deep-analysis)."
invocation: user
arguments:
  - name: symbols
    required: false
  - name: legs
    required: false
---

# /vol-scan — 确定性期权波动率扫描

入口：`scripts/vol_scan.py`（纯计算与默认标的/数学约定见 `terminal/options/vol_scan.py`）。本 skill 只搬运脚本算出的数字，脚本不打分、不给胜率、不给赔率，你也不给。

## 流程

1. 云端只读运行：`ssh aliyun "cd /root/workspace/Finance && python3 scripts/vol_scan.py --json"`（可加 `--symbols` 或 `--legs "SYM:YYYY-MM-DD:C|P:STRIKE:±N;..."`）。
2. 检查每个标的 `gates`，按下方降级规则处理。
3. 对 35 天内 `earnings.date_status == "ESTIMATED"` 的财报日（自身 + 板块事件）去官方 IR 核对：已公告的通过代码 worktree 写入 `config/earnings_confirmed.json` 后重跑；未公告的一律标「估计日期，未经官方确认」。

## 门控降级与反信口开河红线

- `chain != "LIVE"`：必须标明「非实时」。
- `earnings == "UNKNOWN"`：必须写「财报日未知，需人工核对」，**严禁渲染为安全**；`sector_unknown_events` 非空逐个标未知；`earnings_date_status` 原样标出。
- `iv != "FRESH"`：30D IV 分位写 N/A 并附 `iv_history.reason`；`iv_30d_live == "UNAVAILABLE"` 附原因；`price_data != "FRESH"` 标「数据过期」并写 `latest_price_date`；`split_suspect == true` 列出 `split_anomalies`。
- 只引用 JSON 内存在的字段并标明含义；分位必须写清期限「30D IV 252 日分位」。
- `inversion_source` 只陈述事实（如「近月前有一个已确认/估计财报」），不推断成因；`forward_iv is None` 且 `flag == "BAD_QUOTE"` 写「报价异常，远期方差为负」，不补数。
- 盈亏网格同时报 Mid 与 Natural 原值，注明单位为每股（×100 为每张）及 `model_assumptions`。
- **严禁输出**：综合评分、胜率、赔率、「便宜/贵」「值得做」、交易卡推荐，或 JSON 外任何编造数字。
