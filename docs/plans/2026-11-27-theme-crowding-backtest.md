# Theme Crowding V2.2 Backtest Implementation Plan

**Goal:** 对美股主题篮子拥挤度指标 V2.2（`backtest/theme_crowding/`，`OWE-28`）执行零调参、防前视、抗重叠与跨篮共振污染的全量历史回测（Track 1 状态分布与脉冲事件研究 + Track 2 实战减仓/清仓/轮动策略模拟 + Track 3 V2.2 机制消融与微扰敏感性），产出独立浅色 HTML 报告、全精度 JSON 与异构独立复算校验器。

**North Star / Spec:** 对齐主北极星 `docs/design/north-star.md`（离线 R&D 回测与情绪/赔率分析层）及 `docs/design/factor-backtest-north-star.md`（统计纪律层：超额收益、抗重叠 HAC、同步平移安慰剂、BH-FDR 多重检验校正）；严格只读 `data/market.db`，不触碰景气引擎 `code_version`（`4c9da30bd5001102`）。

**Architecture & Tradeoffs（Fable 起草 + Carbon 补充定稿）:**
1. **以 Fable 极简四模块方案为基线**：仅在 `engine.py` 纯新增约 60 行 `compute_crowding_full()` 导出 `float64` 全精度序列与复权隔夜收益 `b_on`（保持 `compute_crowding_payload()` 展示 JSON 逐字节兼容），新增 `bt_stats.py`、`bt_strategies.py`、`bt_run.py`、`bt_report.py`、CLI `scripts/theme_crowding_backtest.py` 与独立复算器 `scripts/verify_theme_crowding_backtest.py`。
2. **Carbon 六项关键数学与工程补充纠偏**：
   - **修正面板 HAC 标准误公式（Driscoll-Kraay 1998 残差矩）**：Fable 初稿用 `d_t = T * g_t / sum(D_tilde^2)` 送入 `newey_west_tstat`，在无噪声线性模型（`Y = a_b + 0.03*D`）或子集稀疏日（如 C5–C8 低分区仅 577 个篮子日，空日期 `d_t - beta = -beta != 0`）会产生虚假非零方差与伪自相关。改为先在每篮子共同有效集 `V_b` 内对 `D`、`Y` 同步去均值求 `beta`，再在公共日历轴累加当日残差矩 `h_u = sum_{b: t in V_b} D_tilde_{bt} * (Y_tilde_{bt} - beta * D_tilde_{bt})`（恒满足 `sum(h_u) == 0`，空日期 `h_u == 0`），套用 Bartlett 核 `Omega_hat = sum h_u^2 + 2 * sum_{k=1..L} (1 - k/(L+1)) * sum h_u * h_{u-k}`（Fejér 定理保证恒 `>= 0`），`SE = sqrt(Omega_hat) / Q_XX`。同时满足零噪声 `SE == 0`、空日零污染与复制 5 份篮子 `beta/SE` 严格不变。
   - **修正同步循环平移安慰剂回绕漏洞**：`SEMI_EQUIP` 有效长度为 `594` 天（其余篮子 `758` 天），Fable 初稿平移 `k` 取到 `758 - H - 1` 会使 `SEMI_EQUIP` 在 `k=594` 发生零位移回绕。改为取池内最短有效长度 `n_min = min_b len(valid_idx_b)`，保护带 `G = max(H + 1, 25)`，`k` 遍历 `G .. n_min - G`（`PIT_CORE_5` 下 `H=20` 共 `545` 次确定性平移、`H=60` 共 `473` 次），杜绝任何篮子回绕到原位附近。
   - **实测脏开盘价拦截**：真库查证发现 `WBD` 在 `2026-10-05` 存在 `open = 0.0, close = 30.95` 脏点；锁死 `open is not None and open > 0` 与 `suspect_dates` 双重屏蔽，避免 `-100%` 假隔夜跳空。
   - **补齐策略安慰剂精确定义与双现金利率同屏呈现**：明确定义策略安慰剂 `p`（用同组同步循环平移状态序列重跑策略，比较等权组合相对 `BH` 的 `Delta Sharpe`、`Delta MDD`、`Delta Calmar` 超越真实值的比例）；同时计算并展示 `4.0%`（真实美债货币基金环境主口径）与 `0.0%`（零息保守敏感性）双现金利率口径。
   - **新增第 6 条零调参闭环策略 `TRIM_WAIT_LOW`（亮灯减半·低位接回）**：触发黄/红灯减半至 `0.5`，在 `NEUTRAL` 与 `PULLBACK_HIGHVOL`（放量急跌飞刀）期间维持 `0.5`，仅当进入 `COLD` 或 `LOW_MILD` 时恢复 `1.0`，完整检验六态状态机首尾衔接价值（不改变预注册裁决口径，防多重比较膨胀）。
   - **补齐左尾崩盘概率 `P(MDD <= -15%)` 面板效应检验与消融独立有效掩码**：Track 1 除均值回撤外直接检验 `1{MDD_H <= -0.15}` 崩盘率抬升；Track 3 各变体（含 `VAL500`）按各自非空掩码独立做 `ema_joint_valid`，避免窗口差异引发 `NaN` 错位。
3. **减法裁剪**：不做合成 SQLite 库、不做参数网格寻优、不做做空腿、不做波动率目标叠加、不联网拉外部利率、不改任何生产表或晨报代码。

**Tech Stack & Constraints:**
- Python 解释器：`/Users/owen/CC workspace/Finance/.venv/bin/python`（源码须兼容云端 Python 3.10：启用 `from __future__ import annotations`，禁用 `match/case` 与 f-string 内反斜杠）。
- 核心依赖：仅用标准库 + `numpy` + `pandas` + `scipy.stats`（本机无 `statsmodels`，禁止新增第三方包）。
- 数据库纪律：`data/market.db` 强制 `?mode=ro` 只读打开；CLI 运行前校验 `-wal` 字节数为 `0`，运行前后校验主库 `(st_size, st_mtime_ns)` 未变；输出路径继承 `scripts/theme_crowding_dashboard.py` 的软链解析与 `-wal/-shm/.state` 防覆盖守卫（退出码 `0 / 4 / 6`）。
- 报告视觉与写作铁律（`~/.claude/rules/output.md`）：独立自包含浅色 HTML（`#FAF9F6` 纸白底、`#FFFFFF` 卡片、`#1C1F24` 深色正文，严禁暗色主题、零外部 CDN、零宿主 CSS 变量），八成 STE 平实中文，首次出现的专业术语（PIT、Newey-West/Driscoll-Kraay、BH-FDR、安慰剂检验、最大回撤、Sharpe、Calmar、MDE）必须配一句大白话解释。

---

## 1. 先验封存与预注册判定规则（开箱前冻结）

### 1.1 先验封存（供报告顶部「拍板卡」第 5 栏对照，开箱后严禁篡改）
1. **主流共识 / 初始先验判断**：
   - **先验 A（温度计左尾预警，置信度 60%）**：拥挤度亮灯（`WARM`/`CROWDED`，尤其 `>=8.0`）后，篮子未来 20–60 日前瞻回撤更深、`MDD <= -15%` 左尾概率更高，但在 AI 单边结构牛市（2023.11–2026.11）中前瞻超额收益未必显著转负（高拥挤可伴随趋势延续）。
   - **先验 B（单因子机械清仓择时，置信度 75% 认为跑输或无显著优势）**：对齐本交易台既往择时回测基准率（`project_timing_backtest_conclusion`），亮灯即全退现金（`EXIT_LAMP`）会因牛市早退踏空拖累净值与 CAGR，仅部分减仓收割（`HALF_LAMP` / `LADDER`）有望在不显著牺牲收益的前提下改善最大回撤与 Calmar。
   - **先验 C（低位三态拆分，置信度 40%）**：`<5.0` 低分区内 `PULLBACK_HIGHVOL`（放量下跌换手）短期（20 日）继续波动/回撤风险可能高于 `COLD`（缩量冷清低位），但受限于主池仅 22 段放量回调样本，统计检验功效可能不足。
2. **最可能让先验出错的变量**：① `MEMORY` / `SOX` 在 2024 夏与 2026 秋两轮剧烈去拥挤回撤幅度极大，可能单凭尾部大跌就让 `EXIT_LAMP` 净 Sharpe 翻正；② 若美股科技龙头“放量急跌即 V 反”，`PULLBACK_HIGHVOL` 后续超额收益可能反超 `COLD`。
3. **改判条件**：以第 1.2–1.3 节预注册的 8 项确认性检验与策略安慰剂 `p` 值为准，如实呈现支持、反驳或证据不足，绝不事后改规则。

### 1.2 分层样本池定义（防幸存者与代理回放污染）
| 池代号 | 包含篮子 | 样本性质与用途 |
|---|---|---|
| `PIT_CORE_5`（**主池**） | `SOX, QQQ, MEMORY, SEMI_EQUIP, HYPERSCALERS` | **全部核心确认性检验与角色裁决的唯一基准池**（无 2026-07-13 前首期快照代理回放） |
| `TIER_A_ETF_PIT_2` | `SOX, QQQ` | 官方季报披露（2021 起）+ 周快照（2026-07-13 起）真 PIT 指数篮子，零事后选股偏差 |
| `TIER_B_CURATED_3` | `MEMORY, SEMI_EQUIP, HYPERSCALERS` | 成分股数据 PIT，但成篮名单为现代龙头固定定义（带事后成篮留存偏差，须单列对照） |
| `ALL_7`（全池对照） | `PIT_CORE_5 + IGV + XLF` | 含 `IGV`/`XLF` 在 `2026-07-13` 前的代理回放，仅作偏差方向对照，不出核心裁决 |

### 1.3 8 项预注册确认性检验（`PIT_CORE_5`，主成交口径 `t1open`）
| 编号 | 样本域 | 二元分组 `D` | 响应变量 `Y` | 周期 `H` | 预期方向 |
|---|---|---|---|---|---|
| `C1` | 全部有效日 | `D=1`: `WARM` 或 `CROWDED`；`D=0`: 其余四态 | 前瞻对 `SPY` 超额收益 `X_20` | 20 | `< 0` |
| `C2` | 全部有效日 | `D=1`: `WARM` 或 `CROWDED`；`D=0`: 其余四态 | 前瞻对 `SPY` 超额收益 `X_60`（已看过窗口） | 60 | `< 0` |
| `C3` | 全部有效日 | `D=1`: `WARM` 或 `CROWDED`；`D=0`: 其余四态 | 前瞻最大回撤 `MDD_20`（负值，越负越深） | 20 | `< 0` |
| `C4` | 全部有效日 | `D=1`: `WARM` 或 `CROWDED`；`D=0`: 其余四态 | 前瞻最大回撤 `MDD_60`（已看过窗口） | 60 | `< 0` |
| `C5` | 仅 `PULLBACK_HIGHVOL ∪ COLD` | `D=1`: `PULLBACK_HIGHVOL`；`D=0`: `COLD` | 前瞻对 `SPY` 超额收益 `X_20` | 20 | 双侧不预设 |
| `C6` | 仅 `PULLBACK_HIGHVOL ∪ COLD` | `D=1`: `PULLBACK_HIGHVOL`；`D=0`: `COLD` | 前瞻对 `SPY` 超额收益 `X_60` | 60 | 双侧不预设 |
| `C7` | 仅 `PULLBACK_HIGHVOL ∪ COLD` | `D=1`: `PULLBACK_HIGHVOL`；`D=0`: `COLD` | 前瞻最大回撤 `MDD_20` | 20 | 双侧不预设 |
| `C8` | 仅 `PULLBACK_HIGHVOL ∪ COLD` | `D=1`: `PULLBACK_HIGHVOL`；`D=0`: `COLD` | 前瞻最大回撤 `MDD_60` | 60 | 双侧不预设 |

**三态判定规则（写死）**：
设 `C1..C8` 原始双侧 p 值经 `bh_adjust` 校正后为 `p_bh`，同步循环平移双侧安慰剂 p 值为 `p_placebo_2s`；设篮子内去均值后的样本标准差为 `sd_within = sqrt(sum_b sum_{t in V_b} Y_tilde_{bt}^2 / max(1, N_obs - N_b_active))`，可忽略效应带 `delta_neg = 0.25 * sd_within`；设同时含 `D=1` 与 `D=0` 观测的可比篮子数为 `n_comp`，其中篮子内均值差与 `beta` 同号的个数为 `n_same_sign`：
1. **`支持`（Supported）**：`p_bh < 0.10` 且 `p_placebo_2s < 0.10` 且（对 `C1..C4` 要求 `beta < 0`；对 `C5..C8` 要求 `beta != 0`）且 `n_comp >= 3` 且 `n_same_sign >= math.ceil(0.8 * n_comp)`（当 `n_comp == 5` 时即至少 `4/5` 同向）。
2. **`反驳`（Refuted）**：不满足`支持`，且满足以下任一：① 90% 置信区间 `[ci90_lo, ci90_hi]` 完整落在 `[-delta_neg, +delta_neg]` 内；② 对单向假说 `C1..C4` 出现反方向显著（`beta > 0` 且 `p_bh < 0.10`）。
3. **`证据不足`（Inconclusive）**：其余全部情形，必须同列报告 80% 把握度最小可测效应 `MDE_80 = (t_{0.975, df} + t_{0.80, df}) * SE` 与 `delta_neg`。

**四项角色级综合裁决**：
1. **情绪/尾部风险温度计（`thermometer`）**：`C3` 或 `C4` 为 `支持` → `支持`；`C3` 与 `C4` 均为 `反驳` → `反驳`；否则 `证据不足`。
2. **低位放量回调 vs 缩量冷清区分（`low_split`）**：`C5..C8` 任一为 `支持` → `支持`；`C5..C8` 全部为 `反驳` → `反驳`；否则 `证据不足`。
3. **单因子机械清仓择时器（`hard_timing`）**：主池等权袖套组合（`PIT_CORE_5`，`t1open`，`10bp`，`cash=4.0%`）下 `EXIT_LAMP` 满足 `Sharpe > Sharpe_BH` 且 `MaxDD > MaxDD_BH`（回撤更浅）且单侧安慰剂 `p_sharpe_hi < 0.10` → `支持`；若净 `CAGR < CAGR_BH - 0.02` 且 `Sharpe <= Sharpe_BH` → `反驳`；否则 `证据不足`。
4. **偏热减半收割风控叠加（`partial_harvest`）**：主池等权袖套组合下 `HALF_LAMP` 满足 `MaxDD > MaxDD_BH`、单侧回撤改善安慰剂 `p_mdd_hi < 0.10` 且 `Calmar > Calmar_BH` → `支持`；若 `Calmar < Calmar_BH` 且 `MaxDD <= MaxDD_BH` → `反驳`；否则 `证据不足`。

---

## 2. 精确数学公式与不变量契约

### 2.1 复权隔夜收益与三种成交时点前瞻指标
1. **成分股复权开盘价与隔夜收益（`engine.py`）**：
   - 查询 `daily_price` 的 `(symbol, date, open, close, volume)`（过滤 `close > 0`）。
   - 仅当 `open is not None and open > 0 and d not in suspect_dates[sym] and not np.isnan(adj_close_matrix[sym][i])` 时：
     `adj_open_matrix[sym][i] = float(open) * (adj_close_matrix[sym][i] / float(close))`
   - 对 `i >= 1`，仅当 `calendar[i]` 与 `calendar[i-1]` 均不在 `suspect_dates[sym]` 且 `adj_open[i] > 0`、`adj_close[i-1] > 0` 时：
     `on_ret_matrix[sym][i] = adj_open_matrix[sym][i] / adj_close_matrix[sym][i-1] - 1.0`（若 `not math.isfinite(val)` 或 `val <= -0.99` 置 `NaN`）。
   - `spy_on = on_ret_matrix["SPY"]`。
   - 对篮子 `b` 的第 `i >= 1` 日（仅在 `not np.isnan(b_ret[i])` 时计算）：取与 `b_ret[i]` 完全相同的 `members_prev` 与 `mcaps_prev`，令 `valid_on = (~np.isnan(on_rets)) & (~np.isnan(rets)) & has_mc`，`cov_mc_on = sum(mcaps_prev[valid_on])`。若 `tot_mc_prev > 0 and cov_mc_on >= 0.70 * tot_mc_prev`，则 `w_on = mcaps_prev[valid_on] / cov_mc_on`，`cand = sum(w_on * on_rets[valid_on])`；若 `cand > -0.99` 则 `b_on[i] = cand`，否则 `NaN`。
2. **前瞻收益与最大回撤（`bt_stats.forward_metrics(ret, on, horizon, entry)`）**：
   设日收益序列 `ret`（`ret[0] = NaN`，`i >= 1` 为复权日收益）构造累积净值 `N[0] = 1.0`，`N[i] = N[i-1] * (1 + ret[i])`（仅对区间完全无 `NaN` 的窗口计算！窗口所需日收益含任一 `NaN` 时该观测输出 `NaN` 并计入丢弃计数）：
   - `entry == "tclose"`：需 `ret[t+1 .. t+H]` 全部有限（`t + H < n`）。`P0 = N[t]`，路径节点 `P = [N[t], N[t+1], ..., N[t+H]]`。
   - `entry == "t1open"`：需 `t + H < n`、`on[t+1]` 有限且 `> -0.99`、`ret[t+1 .. t+H]` 全部有限。`P0 = N[t] * (1.0 + on[t+1])`，路径节点 `P = [P0, N[t+1], ..., N[t+H]]`。
   - `entry == "t1close"`：需 `t + 1 + H < n`、`ret[t+2 .. t+1+H]` 全部有限（且 `N[t+1]` 有效，即 `ret[t+1]` 在 `t >= first_i` 后或以局部乘积构造：为避免依赖 `t` 之前的历史 `NaN`，统一用**局部相对净值**构造路径！）：
     - `tclose`：令 `rel = cumprod([1.0, 1+ret[t+1], ..., 1+ret[t+H]])`，`P0 = 1.0`，`P = rel`！
     - `t1open`：令 `rel_close = cumprod([1+ret[t+1], ..., 1+ret[t+H]])`，`P0 = 1.0 + on[t+1]`，`P = [P0, *rel_close]`，再整体除以 `P0` 得归一化路径 `[1.0, *(rel_close / P0)]`！
     - `t1close`：令 `rel = cumprod([1.0, 1+ret[t+2], ..., 1+ret[t+1+H]])`，`P = rel`！
     *(注：局部乘积写法在数学上与 `N[j]/P0` 100% 等价，且彻底保证 `t` 及之前任何 `NaN` 绝不污染 `fwd[t]`，严格满足因果性与局部性不变量！)*
   - `fwd_ret[t] = P[-1] / P[0] - 1.0`
   - `fwd_mdd[t] = min(P / np.maximum.accumulate(P) - 1.0)`（恒 `<= min(0.0, fwd_ret[t])`）
   - 前瞻超额收益：`X[t] = fwd_ret_basket[t] - fwd_ret_spy[t]`（两者任一为 `NaN` 则 `X[t] = NaN`）。
   - 左尾指示变量：`I(fwd_mdd[t] <= -0.10)`、`I(fwd_mdd[t] <= -0.15)`、`I(fwd_mdd[t] <= -0.20)`。

### 2.2 面板效应 Driscoll-Kraay HAC 与同步循环平移安慰剂（`bt_stats`）
给定篮子集合 `b in B`、每篮子二元分组数组 `D_b`（取值 `0.0`、`1.0` 或 `NaN` 表示不在比较子集内）与响应数组 `Y_b`（长度均为 `n_days`）：
1. 对每只篮子 `b`，共同有效下标 `V_b = {t : isfinite(D_b[t]) and isfinite(Y_b[t])}`。记录逐篮子原始分组均值差 `diff_b = mean(Y_b[D==1]) - mean(Y_b[D==0])`（若某组为空则 `diff_b = None`）。
2. 若 `|V_b| >= 2` 且 `0 < sum_{t in V_b} D_b[t] < |V_b|`，将该篮子纳入面板回归集 `B_reg`：在 `V_b` 上算 `D_tilde_{bt} = D_b[t] - mean_{V_b}(D_b)`、`Y_tilde_{bt} = Y_b[t] - mean_{V_b}(Y_b)`。
3. `Q_XX = sum_{b in B_reg} sum_{t in V_b} D_tilde_{bt}^2`。若 `Q_XX <= 1e-12`，返回空估计（`beta = None`）。
4. `beta = sum_{b in B_reg} sum_{t in V_b} (D_tilde_{bt} * Y_tilde_{bt}) / Q_XX`。
5. 取所有有效观测覆盖的起止日历区间 `[t_min .. t_max]`（跨度 `T = t_max - t_min + 1`），活跃日期数 `N_active_days = #{t in [t_min..t_max] : exists b in B_reg with t in V_b}`。对 `u = 0 .. T-1`（`t = t_min + u`）：
   `h[u] = sum_{b in B_reg : t in V_b} D_tilde_{bt} * (Y_tilde_{bt} - beta * D_tilde_{bt})`（无观测的日期 `h[u] = 0.0`）。
6. 滞后阶数 `L = min(max(0, horizon - 1), max(0, T - 1))`：
   `omega = dot(h, h) + 2.0 * sum_{k=1..L} (1.0 - k / (L + 1.0)) * dot(h[k:], h[:-k])`
   `se = math.sqrt(max(0.0, omega)) / Q_XX`
   `df = max(1, (N_active_days // max(1, horizon)) - 1)`
7. 若 `se <= 1e-15`：当 `abs(beta) <= 1e-15` 时 `t_stat = 0.0, p_val = 1.0`；否则 `t_stat = math.copysign(1e12, beta), p_val = 0.0`。若 `se > 1e-15`：`t_stat = beta / se`，`p_val = float(2.0 * t_dist.sf(abs(t_stat), df=df))`。
   `ci90_lo = beta - float(t_dist.ppf(0.95, df=df)) * se`，`ci90_hi = beta + float(t_dist.ppf(0.95, df=df)) * se`；
   `mde80 = float(t_dist.ppf(0.975, df=df) + t_dist.ppf(0.80, df=df)) * se`。
8. **同步循环平移安慰剂（`shift_labels` + `placebo_pvalue`）**：
   - 对池内每只篮子 `b`，提取其拥挤度有效区间 `valid_idx_b = np.flatnonzero(basket["valid"])`（长度 `n_b`）。令 `n_min = min_b n_b`，保护带 `G = max(horizon + 1, 25)`。
   - 对每个整数位移 `k in range(G, n_min - G + 1)`：将每只篮子在 `valid_idx_b` 上的状态序列同步循环右移 `k` 位（`shifted_valid = np.roll(state[valid_idx_b], k)`），保持 `Y_b` 不动，重算同口径 `beta^(k)`（跳过极个别 `beta^(k) is None` 的位移）。
   - 双侧安慰剂：`p_placebo_2s = (1 + sum(|beta^(k)| >= |beta_obs| - 1e-15)) / (1 + K_valid)`；单侧负向：`p_placebo_neg = (1 + sum(beta^(k) <= beta_obs + 1e-15)) / (1 + K_valid)`。

### 2.3 去重叠脉冲事件研究（`bt_stats.episode_study`）
- 四类状态切入脉冲事件（在每只篮子有效区间 `i >= first_i` 上识别进入点）：
  1. `enter_lamp`：前一日非热灯（或 `i == first_i` 除外？对齐 `engine.py:run_hysteresis_states` 的 `hyst_entries` 定义：从 `hot_level == 0` 切入 `hot_level in {1, 2}`，与 `hyst_entries` 完全一致！主池共 25 次）。
  2. `enter_crowded`：从 `state != "CROWDED"` 切入 `state == "CROWDED"`（`i == first_i` 若首日即 `CROWDED` 亦计入，或从前一日非红灯切入）。
  3. `enter_cold`：从 `state != "COLD"` 切入 `state == "COLD"`（`i > first_i` 时 `state[i-1] != "COLD" and state[i] == "COLD"`，若 `i == first_i` 且首日为 `COLD` 不作为状态切换脉冲，保证是真实切入事件；同理 `enter_crowded` 也要求 `i == first_i` 时 `hot_level` 从 `0` 起算与 `hyst_entries` 一致，即 `prev_crowded = False` 在 `start_idx` 前成立，故首日若 `>=9.0` 亦算首次切入，与 `run_hysteresis_states` 第 571/594 行 `hot_level=0` 完全对称！为彻底无歧义：统一规定在 `start_idx` 之前虚拟初始态为 `"NEUTRAL"`，凡 `state[i] == target and (i == start_idx or state[i-1] != target)` 记为切入点；`enter_lamp` 直接使用 `target in {"WARM", "CROWDED"}`，验证与 `hyst_entries` 100% 相等！）。
  4. `enter_pullback_highvol`：切入 `"PULLBACK_HIGHVOL"`。
- **同篮子硬窗口去重**：复用 `deoverlap_symbol_events` 语义——按时间升序保留首个事件下标 `idx_0`，丢弃满足 `idx - last_kept_idx <= horizon` 的同篮后续事件（严格要求 `idx - last_kept_idx > horizon` 才保留）。守恒律：`n_raw == n_dedup + n_dropped_overlap`。
- **跨篮子 5 日事件聚簇**：将池内所有篮子保留且前瞻指标有限的事件按日历下标 `idx` 升序排列；相邻两事件日历下标差 `<= 5` 归入同一簇（贪心链式或以簇首锚定？**写死：以当前簇首个事件下标 `cluster_start_idx` 锚定，`idx - cluster_start_idx <= 5` 归入当前簇，超出则开启新簇**，避免无限链式吞并！）。每簇取簇内事件均值 `cluster_mean`。
- 簇数 `n_clusters >= 8` 时用单样本双侧 t 检验（`scipy.stats.ttest_1samp(cluster_means, 0.0)`）给 `t_stat, p_value`；`< 8` 时 `t_stat = None, p_value = None, note = "insufficient_clusters"`。
- 对 `PIT_CORE_5` 的全部 25 次 `enter_lamp`（不经 `H` 去重列全明细表，标注是否被 `H=20/60` 去重合并）输出逐条台账，并计算事件前 `[-20 .. +60]` 交易日相对事件日 `T` 收盘的累积超额净值均值与分位带路径。

### 2.4 可交易策略记账与跨篮子轮动（`bt_strategies`）
1. **单篮子 6 条零调参规则（仅在目标仓位变化时调仓，持仓期间自然漂移不每日再平衡）**：
   - `BH`：恒 `1.0`
   - `EXIT_LAMP`：`WARM/CROWDED -> 0.0`，其余 `1.0`
   - `EXIT_RED`：`CROWDED -> 0.0`，其余 `1.0`
   - `HALF_LAMP`：`WARM/CROWDED -> 0.5`，其余 `1.0`
   - `LADDER`：`WARM -> 0.5`，`CROWDED -> 0.0`，其余 `1.0`
   - `TRIM_WAIT_LOW`（路径依赖目标函数）：初始 `1.0`；遇 `WARM/CROWDED` 设为 `0.5`；遇 `COLD` 或 `LOW_MILD` 恢复 `1.0`；在 `NEUTRAL` 或 `PULLBACK_HIGHVOL` 保持上一日目标不变。
2. **统一 `(S, C)` 份额市值 + 现金记账引擎 `simulate_portfolio`（支持 `N >= 1` 个风险资产袖套）**：
   - 日现金利率：`r_cash = (1.0 + cash_rate_annual) ** (1.0 / 252.0) - 1.0`；单边费率 `c = cost_bps * 1e-4`。
   - 起点下标 `start` 收盘初始化：总权益 `E[start] = 1.0`。单篮子策略初始已满仓持有基准标的（`S = [1.0], C = 0.0, active_target = [1.0]`，使 `BH` 在零交易下与 `b_nav / b_nav[start]` 精确重合）；跨篮子策略初始持有现金 `S = [0..0], C = 1.0, active_target = [0..0]`，在首个调仓信号日 `t = start` 按选定进场口径建仓。
   - 对每个信号日 `t = start .. n_days - 2`（对应收益区间 bar `i = t + 1`），记 `t` 收盘产生的目标权重向量为 `w_req = targets[t]`（若 `targets[t]` 为 `None` 表示非调仓日，不触发交易；单篮子策略仅当 `w_req != active_target` 时触发交易；跨篮子策略仅在每 21 个交易日的调仓日触发交易）：
     - **`tclose`**：在 bar `i` 起点（`t` 收盘价）若需交易，令 `E_pre = sum(S) + C`，`S_new = w_req * E_pre`，`V = sum(|S_new - S|)`，`fee = c * V`，`S = S_new`，`C = E_pre - sum(S_new) - fee`，`active_target = w_req`。随后跨越 bar `i`：`S_k <- S_k * (1 + r_{k,i})`，`C <- C * (1 + r_cash)`，`E[i] = sum(S) + C`。
     - **`t1open`（主口径）**：在 bar `i` 内，若需交易且所有涉及非零持仓/目标的资产 `b_on[i]` 均有限且 `> -0.99`：
       - 隔夜段：`S_open = S * (1 + r_on_i)`，`C_open = C`，`E_open = sum(S_open) + C_open`。
       - 开盘调仓：`S_new = w_req * E_open`，`V = sum(|S_new - S_open|)`，`fee = c * V`，`S_post = S_new`，`C_post = E_open - sum(S_new) - fee`，`active_target = w_req`。
       - 日内段：`r_intra_i = (1 + r_i) / (1 + r_on_i) - 1`，`S = S_post * (1 + r_intra_i)`，`C = C_post * (1 + r_cash)`，`E[i] = sum(S) + C`。
       - 若任一涉及资产 `b_on[i]` 缺失，降级为在该日收盘成交（即按 `t1close` 逻辑执行该步）并递增 `n_open_fallback`。
     - **`t1close`（保守对照）**：先按旧持仓跨越整个 bar `i`：`S <- S * (1 + r_i)`，`C <- C * (1 + r_cash)`，`E_pre = sum(S) + C`；若需交易，在 `i` 收盘执行：`S_new = w_req * E_pre`，`V = sum(|S_new - S|)`，`fee = c * V`，`S = S_new`，`C = E_pre - sum(S_new) - fee`，`active_target = w_req`，`E[i] = sum(S) + C`。
     *(注：单篮子若某日 `r_i` 为 `NaN`，当日收益按 `0.0` 处理与 `engine.py` 第 934 行 `b_nav` 定义严格一致，保证 `BH` 净值与 `b_nav` 误差 `< 1e-14`！)*
   - 每步交易记录单步换手比例 `step_turnover = V / E_before_trade` 与单步成本拖累 `step_cost = fee / E_before_trade`，收盘风险敞口比例 `risky_w[i] = sum(S) / E[i]`。
3. **等权袖套组合（Equal-Sleeve Composite）与策略安慰剂**：
   - 对池内各篮子单策略净值序列 `E_b`，每交易日 `i` 取所有满足 `i > start_b` 的篮子日收益率算术均值 `r_comp[i] = mean_b(E_b[i] / E_b[i-1] - 1.0)`，累乘得组合净值 `E_comp`；组合在场率、年化换手率与总成本取各袖套对应序列均值。
   - 在主口径（`PIT_CORE_5`, `t1open`, `10bp`, `cash=4.0%`）下，用与 2.2 完全相同的同步循环平移集合 `k in G .. n_min - G`（固定 `G = 25`，共 `545` 次平移）重跑 `EXIT_LAMP`、`EXIT_RED`、`HALF_LAMP`、`LADDER`、`TRIM_WAIT_LOW` 的等权袖套组合，计算相对 `BH` 的 `Delta Sharpe`、`Delta MaxDD`（`MDD_strat - MDD_BH`，正值代表回撤减轻）、`Delta Calmar`，单侧安慰剂 p 值为 `p_hi = (1 + sum(delta^(k) >= delta_obs - 1e-15)) / (1 + K)`。
4. **跨篮子月度轮动（每 21 个交易日调仓，描述性对照）**：
   - 起点 `xs_start` 为池内至少 3 只篮子有效之首日（`2023-11-17`）；调仓信号日满足 `(t - xs_start) % 21 == 0`。
   - 动量信号：`mom126[b, t] = b_nav[t] / b_nav[t - 126] - 1.0`（用 `b_ret` 全历史累积净值算，因 `2023-11-17` 前已有 500+ 日净值，首日即有效）。
   - 选篮数 `K`：`PIT_CORE_5` 取 `K = 2`，`ALL_7` 取 `K = 3`（并列按篮子代码字母升序破平局）。
   - 四条规则：`XS_EW`（当日有效篮子 `1/N_valid` 等权）、`XS_MOM`（动量前 `K` 各配 `1/K`）、`XS_MOM_NOLAMP`（剔除 `WARM/CROWDED` 后取动量前 `K`，每只配 `1/K`，不足 `K` 只则剩余配现金）、`XS_LOWCROWD`（拥挤度最低的 `K` 只各配 `1/K`）。

### 2.5 Track 3：机制消融与双参数微扰（`bt_run`）
1. **8 个机制变体（全部基于 `compute_crowding_full` 导出的子序列合成，不改底层百分位窗）**：
   - `V22`：定稿版 `crowd`
   - `NO_EMA`：未平滑 `crowd_raw`
   - `NO_GATE`：将 `s_exvol_raw` 替换为未乘回撤门控的 `s_exvol_ug`，重算合成均分并在该非空掩码上套 `EMA3`
   - `VAL500`：将 `s_val_raw` 替换为固定 500 日窗口的 `sub_raw["val500"]`，重算合成均分并在其自身非空掩码上套 `EMA3`
   - `V1`：`crowd_v1`（旧版未平滑）
   - `D_RET` / `D_VOL` / `D_VAL`：三个独立维度得分（`d_ret`, `d_vol`, `d_val`）
   - 评估维度（`PIT_CORE_5`，`t1open`）：① 篮子内信号对 `X_20`、`X_60`、`MDD_20`、`MDD_60` 的 Spearman 秩相关跨篮均值；② 年均穿越 `8.0` 次数、迟滞亮灯次数、平均单次亮灯持续天数；③ 熊市假警报统计（当 `dd60 > 0.05` 及 `dd60 >= 0.20` 时，得分 `>= 8.0` 的总天数与新触发亮灯次数）；④ 套用 `EXIT_LAMP` 与 `HALF_LAMP` 后的年化换手率、净 CAGR、净 Sharpe 与 MaxDD。
2. **Top-2 关键门限微扰检验（严禁寻优，只报结论稳健性/是否翻转）**：
   - 微扰 1（高温迟滞阈值整体平移 `±0.5`）：`(-0.5: warm 7.5/7.0, crowd 8.5/8.0)` vs `(基准: 8.0/7.5, 9.0/8.5)` vs `(+0.5: 8.5/8.0, 9.5/9.0)`，查看 `C1..C4` 及 `thermometer / hard_timing / partial_harvest` 裁决是否翻转。
   - 微扰 2（低位量能切点收放 `±0.5`）：`(6.5, 4.5)` vs `(基准: 7.0, 4.0)` vs `(7.5, 3.5)`，查看 `C5..C8` 及 `low_split` 裁决是否翻转。

---

## 3. 工程模块、CLI 契约与独立复算器

### 3.1 文件清单
- 修改：
  - `backtest/theme_crowding/engine.py`：新增 `compute_crowding_full(db_path: Path) -> Tuple[dict, dict]`；`compute_crowding_payload(db_path)` 直接返回 `compute_crowding_full(db_path)[0]`；`run_hysteresis_states` 增加默认关键字参数 `warm_in, warm_out, crowd_in, crowd_out, vol_hi=7.0, vol_lo=4.0`。
  - `backtest/theme_crowding/__init__.py`：追加导出 `compute_crowding_full`。
  - `backtest/theme_crowding/README.md`：补充回测 CLI、独立校验器与回测边界说明段落。
- 新增：
  - `backtest/theme_crowding/bt_stats.py`
  - `backtest/theme_crowding/bt_strategies.py`
  - `backtest/theme_crowding/bt_run.py`
  - `backtest/theme_crowding/bt_report.py`
  - `scripts/theme_crowding_backtest.py`
  - `scripts/verify_theme_crowding_backtest.py`
  - `tests/test_theme_crowding_full.py`
  - `tests/test_theme_crowding_bt_core.py`
  - `tests/test_theme_crowding_bt_cli.py`
  - `tests/test_theme_crowding_bt_verify.py`
- 严禁修改：`terminal/prosperity/*`、`config/settings.py`、`backtest/research/prosperity_health.py`、`backtest/theme_crowding/dashboard.py`、`scripts/theme_crowding_dashboard.py`、`tests/test_theme_crowding.py`。

### 3.2 CLI 与数据防污染门禁（`scripts/theme_crowding_backtest.py`）
```bash
/Users/owen/CC\ workspace/Finance/.venv/bin/python scripts/theme_crowding_backtest.py \
  --market-db data/market.db \
  --out-html notes/2026-11-27_美股主题拥挤度回测报告.html \
  --out-result notes/2026-11-27_美股主题拥挤度回测_result.json \
  --out-data notes/2026-11-27_美股主题拥挤度回测_data.json \
  [--code-version <git_sha>]
```
- 退出码：
  - `0`：三个文件经暂存 `0644` 原子替换全部落盘成功。
  - `4`：任一输出路径为已存在目录、父目录不存在、与输入库或其 `-wal/-shm/.state`（含软链真实目标）碰撞、或三个输出路径之间存在重复。
  - `6`：输入库不存在；输入库（含软链解析后真实路径）旁存在**非零字节** `-wal` 文件；计算前后主库 `(st_size, st_mtime_ns)` 发生变化；JSON 序列化触发 `NaN/Inf`（强制 `allow_nan=False`）；或计算/写盘异常（异常时必须清理全部临时文件）。
- 确定性要求：`result.json` 与 `data.json` 不写动态当前时间戳（仅记录 `as_of`、`code_version`、输入库 `(size_bytes, mtime_ns)` 指纹与 `data_sha256`），保证同一快照连续运行两次字节级 `100%` 相同。

### 3.3 异构独立复算校验器（`scripts/verify_theme_crowding_backtest.py`）
- **硬隔离铁律**：校验器源码中严禁导入 `backtest.theme_crowding.bt_*`（由单元测试做 AST/文本级强制检查）！
- **异构重算路径**：
  1. **数值合法性与契约完整性**：自定义 `json.loads(..., parse_constant=_reject_non_finite)` 拦截任何 `NaN`/`Infinity`；校验必核字段清单（缺任何字段直接判 FAIL）；校验整数计数字段为真 `int`（非 `bool`/`float`）；校验 `result["meta"]["data_sha256"] == sha256(data_json_bytes)`，且 HTML 内嵌 JSON 解码后与 `result` 完全一致。
  2. **前瞻收益与回撤**：用 `log1p` 累加与显式双层循环求区间峰值回撤，核对 Track 1 全部状态表均值、中位数、左尾概率。
  3. **面板效应与 HAC**：构造显式篮子固定效应哑变量设计矩阵 `X = [FE_dummies, D]`，调用 `np.linalg.lstsq` 求 `beta` 与残差，构造显式 `T x T` Bartlett 权重矩阵 `W` 计算二次型 `h @ W @ h` 重算 `SE / t / p / CI90 / MDE80`，独立排序重算 `BH-FDR`，独立滚动状态重算 `p_placebo_2s`（容差：`beta/SE/CI` `< 1e-9`，`p` `< 1e-7`）。
  4. **单篮子策略闭式分段复算（不写逐日状态循环的同构拷贝）**：将状态序列切分为连续常目标仓位区间（或在调仓点分段），独立重算每段交易扣费与段内股现各自复利增长，核对全部单篮子策略与等权袖套组合的期末净值、CAGR、MaxDD、Sharpe、Calmar、换手率（容差 `< 1e-9`）。
  5. **数据库侧外部锚定**（传入 `--market-db` 时必跑；未传时显式标记 `"status": "UNVERIFIED_NO_DB"`，绝不伪装成 PASS）：只读直连 `market.db` 重查 `SPY` 收盘/开盘并与 `PriceBook` 核对 `spy_ret`；读取 `QQQ` 与 `SOXX` 官方 ETF 自身日收益，核对合成篮子 `QQQ`、`SOX` 在有效期内与对应 ETF 日收益率相关系数均 `> 0.97`。
  6. **内置篡改负例自检（`--self-test`）**：内存构造 10 类篡改样本（① 塞 `NaN`；② 文本塞 `Infinity`；③ 改 `C1.beta` `+1e-5`；④ 改 `C1.ci90_lo` `+1e-4`；⑤ 改 `C1.p_bh` `+1e-4`；⑥ 翻转 `data.json` 一个状态标签；⑦ 删一个必核键；⑧ 篡改 HTML 内嵌 JSON 一处数字；⑨ 翻转角色裁决结论 `hard_timing.verdict`；⑩ 篡改消融 `V22.n_hyst_entries`），10 类必须 `100%` 被拦截判 FAIL，`--self-test` 才返回退出码 `0`（任一漏网返回 `6`）。

### 3.4 独立浅色 HTML 报告结构（`bt_report.py`）
- 配色：纸白背景 `#FAF9F6`、卡片 `#FFFFFF`、边框 `#E3E1DA`、正文 `#1C1F24`、次要字 `#5F6672`；零外链 CDN；所有图形采用原生内嵌 SVG 或 Canvas（若含 `<script>` 交互切换器，必须过 `node --check` 语法校验，且 `<script>` 内嵌 JSON 对 `</` 转义为 `<\/` 防截断）。
- 固定 8 节结构：
  1. **顶部五栏「拍板卡」**（一句话结论 / 置信度与承重依据〔含超额、样本量、最差子期〕 / 对 Boss 的动作含义 / 可观察失效条件 / 研究改变了什么〔先验→后验对照〕）
  2. **四项角色级裁决总表**（情绪/尾部温度计、低位三态区分、单因子机械清仓择时、偏热减半收割 Overlay）+ 术语大白话速查折栏
  3. **样本全景与共振地图**（7 条篮子状态色带时间轴 SVG + 跨篮子同日亮灯重叠与收益相关性矩阵 + 四层样本池边界表）
  4. **Track 1：状态分布与脉冲事件研究**（`C1–C8` 森林区间图含可忽略带与最小可测效应 MDE；主池/A层/B层/全池多周期状态统计表；25 次亮灯前 20 日至后 60 日平均超额路径图；25 次亮灯完整逐笔台账）
  5. **Track 2：实战策略与风控 Overlay 回测**（交互切换器：切换篮子/组合 × 进场口径 `T+1开盘/T+1收盘/T收盘` × 成本 `0/5/10/25/50bp` × 现金利率 `4.0%/0.0%`；净值与水下回撤对比图；单篮子 6 策略绩效表、逐年收益表、最差滚动半年相对差、跨篮子月度轮动对照表）
  6. **Track 3：V2.2 机制消融与门限微扰**（8 变体预警力/换手率/熊市假警报对比表 + 高温/低位双门限 `±0.5` 微扰裁决稳健性表）
  7. **已知局限与防偏差声明**（事后选篮、代理回放、2026-08-22 前财报重述、全样本内无 OOS、60 日窗口已被看板观察、不含分红、近端亮灯未满窗）
  8. **数据卫生与独立复核回执**（丢弃观测统计、输入库指纹、`data_sha256`、独立校验器核对摘要）
- 可见正文与图表标签严禁直接裸露英文内部状态码（统一映射为：`CROWDED -> 拥挤红灯`、`WARM -> 偏热黄灯`、`NEUTRAL -> 常态中性`、`LOW_MILD -> 温和低分`、`COLD -> 缩量冷清`、`PULLBACK_HIGHVOL -> 放量回调`），严禁出现“最优参数”字样。

---

## 4. TDD 任务拆解（Tasks 1..7，供 Neon 严格执行）

> **封箱纪律**：Tasks 1–6 开发期间，Neon 只允许写合成单测与 Task 1 的引擎等价回归测试，**严禁在 Tasks 1–6 完成并 commit 冻结前手写脚本窥探真实回测收益或根据真实回测表现微调任何口径**！所有代码与测试提交冻结后，在 Task 7 一次性跑真实 `data/market.db` 开箱与独立复算校验。

### Task 1: `engine.py` 全精度导出与复权隔夜收益扩展
- **Files:** Modify `backtest/theme_crowding/engine.py`, `backtest/theme_crowding/__init__.py`; Test `tests/test_theme_crowding_full.py`
- **TDD Steps:**
  1. 先写失败测试断言：`compute_crowding_full` 返回 `(payload, full)`；`run_hysteresis_states` 支持自定义阈值且默认行为与原版完全一致；合成/真库下 `round(full["baskets"][c]["crowd"][i], 2) == payload["baskets"][c]["series"][k]["c"]` 逐日成立；`b_on` 非空处 `b_ret` 必非空且 `b_on > -0.99`；`WBD` 类 `open == 0.0` 脏点被屏蔽不产生 `-1.0` 隔夜收益；`sub_raw` 五项重合成 `EMA3` 与 `crowd` 误差 `< 1e-11`。确认 FAIL。
  2. 实现 `compute_crowding_full` 与参数化 `run_hysteresis_states`，验证新旧测试（含 `tests/test_theme_crowding.py` 7 项）全 PASS，且 `scripts/theme_crowding_dashboard.py` 输出 JSON（除 `generated_at`）前后逐字节一致。
  3. 显式 `git add` 并 commit。

### Task 2: `bt_stats.py` 前瞻指标、Driscoll-Kraay 面板效应、同步平移安慰剂与脉冲事件研究
- **Files:** Create `backtest/theme_crowding/bt_stats.py`; Test `tests/test_theme_crowding_bt_core.py`
- **TDD Steps:**
  1. 写失败测试覆盖：
     - `forward_metrics` 三种进场口径手算值、`(1 + R_t1open)*(1 + on[t+1]) == 1 + R_tclose` 恒等式、`R_t1close[t] == R_tclose[t+1]`、`MDD <= min(0, R)`、窗口含 `NaN` 置 `NaN`、严格因果性（改 `<= t` 历史收益不影响 `fwd[t]`）。
     - `panel_effect`：无噪声 `Y = a_b + 0.03 * D` 时 `beta == 0.03` 且 `se == 0.0`；常数响应 `beta == 0, p == 1`；子集含大量空日历日（模拟 C5–C8）不注入虚假方差；**防伪显著守恒**：把同一篮子复制 5 份时 `beta` 与 `se` 完全不变（`< 1e-12`）；蒙特卡洛 200 组持久状态纯噪声（`H=20`）下名义 10% 显著水平的拒绝率 `<= 0.20` 且同步平移安慰剂拒绝率落在 `[0.03, 0.20]`。
     - `shift_labels`：状态计数置换守恒，且不同有效长度（`758` 与 `594`）下位移 `k` 不发生近零回绕。
     - `episode_study`：同篮子 `> H` 硬窗口去重守恒（`raw == dedup + dropped`）、跨篮 5 日簇锚定分簇、`n_clusters < 8` 返回 `None` 标记样本不足。
  2. 最小实现 `bt_stats.py`，运行确认全 PASS。
  3. 显式 `git add` 并 commit。

### Task 3: `bt_strategies.py` 六策略单篮模拟、等权袖套组合与跨篮月度轮动
- **Files:** Create `backtest/theme_crowding/bt_strategies.py`; Append tests to `tests/test_theme_crowding_bt_core.py`
- **TDD Steps:**
  1. 写失败测试覆盖：`BH` 三种进场口径净值均与 `b_nav / b_nav[start]` 精确相等且零费用；全空仓按日利率精确复利；每次调仓前后 `E_after == E_before - fee`；`on == 0` 时 `t1open == tclose`；`on == ret` 且 `cash_rate == 0` 时 `t1open == t1close`；零费零息下单一热灯段 `HALF_LAMP` 段末倍数 `== (M_bh + 1) / 2`；`TRIM_WAIT_LOW` 在 `PULLBACK_HIGHVOL` 不提前加回而在 `COLD` 恢复 `1.0`；费率单调性（费率越高期末净值不升）；未来数据因果隔离；跨篮轮动 `XS_MOM_NOLAMP` 合格篮不足 `K` 只时余量留现金、平局按代码字母序、非调仓日零成交。
  2. 实现 `bt_strategies.py`，运行确认全 PASS。
  3. 显式 `git add` 并 commit。

### Task 4: `bt_run.py` 三轨全流程编排、四层池对照、机制消融与预注册裁决器
- **Files:** Create `backtest/theme_crowding/bt_run.py`; Test `tests/test_theme_crowding_bt_cli.py`
- **TDD Steps:**
  1. 写失败测试（用合成 5+2 篮子 `full` 数据）：六态天数之和 `==` 四档天数之和 `==` 有效天数；变体 `V22 == crowd`、`NO_EMA == crowd_raw`（`< 1e-11`）；`C1..C8` 齐备且三态裁决规则在合成强效应/零效应窄区间/小样本宽区间三组输入下分别准确返回 `支持 / 反驳 / 证据不足`；`result` 与 `data` 通过 `json.dumps(..., allow_nan=False)` 且两次运行逐字节一致。
  2. 实现 `bt_run.py`，运行确认全 PASS。
  3. 显式 `git add` 并 commit。

### Task 5: `bt_report.py` 独立浅色 HTML 报告渲染与 `scripts/theme_crowding_backtest.py` CLI
- **Files:** Create `backtest/theme_crowding/bt_report.py`, `scripts/theme_crowding_backtest.py`, update `backtest/theme_crowding/README.md`; Append tests to `tests/test_theme_crowding_bt_cli.py`
- **TDD Steps:**
  1. 写失败测试：HTML 包含拍板卡固定 5 栏标题、四角色裁决表、术语白话区；背景含 `#FAF9F6`、外部 `http://`/`https://` 脚本样式链接数为 `0`；可见文本无裸露 `CROWDED`/`PULLBACK_HIGHVOL` 状态码且无“最优参数”；内嵌 JSON 提取还原后 `== result`；恶意 `</script>` 注入被安全转义；内嵌 JS 通过 `node --check`；CLI 碰撞输入库/软链目标/`-wal`/目录/重复输出均返回 `4`，缺库或非空 `-wal` 返回 `6` 且不残留临时文件，正常合成运行返回 `0` 且文件权限 `0644`。
  2. 实现 `bt_report.py`、`scripts/theme_crowding_backtest.py` 并更新 `README.md`，运行确认全 PASS。
  3. 显式 `git add` 并 commit。

### Task 6: `scripts/verify_theme_crowding_backtest.py` 异构独立复算校验器与 8 项篡改负例自检
- **Files:** Create `scripts/verify_theme_crowding_backtest.py`; Test `tests/test_theme_crowding_bt_verify.py`
- **TDD Steps:**
  1. 写失败测试：源码 AST/文本断言零引用 `backtest.theme_crowding.bt_`；合成正例返回 `0`；8 类篡改负例（塞 `NaN`、塞 `Infinity`、改 `beta`、改 `CI`、改 `p_bh`、翻状态标签、删必核键、改 HTML 内嵌 JSON）逐一判 FAIL 并精确指认被篡改项；`--self-test` 返回 `0`；未传 `--market-db` 时库侧核对标记为 `UNVERIFIED_NO_DB` 而非伪造通过。
  2. 实现 `scripts/verify_theme_crowding_backtest.py`，运行确认全 PASS。
  3. 显式 `git add` 并 commit（**此 commit 为开箱前代码冻结提交 `code_freeze_sha`**）。

### Task 7: 真库一次性开箱运行与全链路自校验（不改口径）
- 校验 `data/market.db` 软链有效且 `-wal` 为 `0` 字节；记录 `code_freeze_sha = git rev-parse --short HEAD`。
- 运行 `scripts/theme_crowding_backtest.py --code-version <code_freeze_sha>` 生成 `notes/2026-11-27_美股主题拥挤度回测报告.html`、`_result.json`、`_data.json`（`notes/` 不进 git commit，保持仓库干净）。
- 运行 `scripts/verify_theme_crowding_backtest.py`（带 `--market-db data/market.db`）与 `--self-test`，确认全部退出码 `0`。
- 汇总 `HEAD` commit、单测结果、校验器回执与核心实测数据摘要回报主控（Carbon）进入独立审核。

---

## 5. 开箱后工程与审计修订台账（Post-Unseal Audit Trail）

> 以下条目如实记录 `code_freeze_sha` 开箱之后在独立代码审查与对抗审计中暴露的工程缺口与修订过程，不回填篡改 §1–§4 的开箱前预注册原始规则。

1. **未暂存提交补齐（`f8fa1644` -> `b0bc74fd`）**：开箱前核查发现 Task 4 核心编排器 `backtest/theme_crowding/bt_run.py` 漏暂存，已在开箱前补齐并重设 `code_version` 基线。
2. **外部锚定结构性差距披露（`SOX vs SOXX` 实测 `~0.925` vs 预注册 `> 0.97`）**：
   - 真库开箱实测 `QQQ vs QQQ` 相关系数约 `0.984`（通过预注册 `> 0.97`），而 `SOX` 合成篮子与 `SOXX` ETF 在屏蔽 `PriceBook` 标出的 `SOXX 2026-10-30` 未登记 `3:1` 拆股存疑日后，相关系数约为 `0.925`，**未达**原 §3.3.5 写死的 `> 0.97` 门限。
   - **结构性根因**：`engine.py` 按设计对 `SOX` 持仓采用无上限纯市值加权（`NVDA ~31%`），而官方 `SOXX` ETF 遵循指数单股权重上限规则（`NVDA ~6.5%`、`AMD ~10%`），两者权重偏度差异导致真实相关性上限约为 `0.92–0.93`。
   - **双口径留痕**：独立校验器与报告第 8 节同时保留原预注册门限 `0.97`（明确记录 `SOX_vs_SOXX` 未达 `0.97`：`passed_pre_registered: False`）及结构性修订门限 `0.90`（`passed_amended: True`）。
3. **Carbon 独立代码审查修订（`43bb53ae`）**：
   - Track 3 消融 8 变体统一对齐至各篮子公共有效起点（`2024-01-24`，`SEMI_EQUIP` `2024-07-17`），修复 `V1` 比其余变体晚 44 日导致的不等长日历对比偏差。
   - 修正报告样本期文案、表头、共同有效掩码与紧凑 JSON 序列化；扩展独立校验器至角色裁决、左尾、脉冲、策略安慰剂与消融。
4. **Codex R1 -> R2 对抗审计闭环加固（不触碰看板展示口径 `compute_crowding_payload`）**：
   - **严格披露边界与 `T-1` 冻结权重（`engine.py` `strict_pit_disclosures=True`）**：`PIT_CORE_5` 在首份季报披露前返回空持仓而不反推 `k=0`；每日以 `T-1` 已公告成员与 `T-1` 市值冻结权重 `w_prev`，`b_on` 要求 100% `elig_prev` 开盘价有效（缺口记为延迟开盘成交，绝不用盘后 `ret[i]` 事后重加权）。
   - **双重同步安慰剂（`bt_stats.py` / `bt_strategies.py`）**：保留预注册单篮有效区间平移 `p_placebo_2s` 与 `p_sharpe_hi` / `p_mdd_hi`，同时新增严格公共日历交集轴同步平移检验（`p_placebo_sync_2s`、`p_sharpe_hi_sync`、`p_mdd_hi_sync`），完整保留跨篮同日共振。
   - **脉冲基线对照与策略/微扰/校验器严谨化**：脉冲回撤改按主池全有效期均值回撤作原假设对照；Track 3 微扰在全 8 项检验上做 BH-FDR（`m=8`）；多资产模拟器在停牌缺收盘日挂起待交易目标 `pending_w`；独立校验器拦截 `"NaN"` 字符串、`bool`、`1e999` 溢出，覆核全 192 行状态表、`cross_rotation`、`perturbations`、`ablation` 与 `SPY` 掩码对齐（自检扩充至 16 类负例）。
5. **Codex R2 -> R3 闭环收口（不触碰看板展示口径 `compute_crowding_payload`）**：
   - **当日收盘零前视因果隔夜收益与资格门控（`R2-P1-1`）**：`strict_pit_disclosures=True` 下 `on_ret_matrix[sym][i]` 与 `elig_prev` 完全基于 `raw_close[0..i-1]`、`raw_open[i]`、`fmp_stock_splits` 与前向累积复权 `causal_mcap_matrix[0..i-1]`，叠加开盘时 `[0.55, 1.80]` 拆股疑跳过滤，`HON 2026-06-23` 类单日错价不再受当日收盘 `close[i]` 影响；校验器 `_verify_db_anchor` `SPY` 隔夜复算同步切换为同一因果规则。
   - **重复行拦截、同步交集对齐与 `tclose` 当日可交易门（`R2-P1-2`, `R2-P2-1`, `R2-P2-2`, `R2-P2-3`, `R2-P3-1`）**：校验器强检验 `confirmatory_tests` 严格顺序去重、192 格状态表与 `prior_vs_posterior` 键唯一性，强制校验非全零十六进制 `code_version` 及 `strategy_placebo` `delta_sharpe`/`delta_max_dd`（单篮与同步双口径），自检扩充至 18 类负例；`strategy_placebo_test` 同步平移精确对齐逐日 `valid` 交集并掩蔽缺日状态；`tclose` 多资产模拟与校验器改查当日 `t` 收盘可交易性；CLI 回滚二次失败时保留 `.bak` 并告警。
6. **Codex R3 -> R4 终极收口（不触碰看板展示口径 `compute_crowding_payload`）**：
   - **拆股记录发布日因果前视门（`R3-P1`）**：`engine.py`（`strict_pit_disclosures=True`）与校验器 `_verify_db_anchor` 不再以 `calendar[-1]` 过滤拆股表且禁止在拆股记录日期 `sd` 之前（`sd <= calendar[k]` 且 `0 <= k - split_pos <= 5`）回溯匹配先期跳变（如 `MNST 2026-08-05` / `SNDK 2026-11-16`），确保历史窗口截断前瞻严格不变。
   - **`strategy_placebo` 全规则全字段核验（`R3-P2`）**：校验器对全部 5 条非基准策略的 12 项浮点指标与 3 项整数指标（含全部规则的 `delta_*`、`delta_*_sync`、`p_*`、`n_shifts`、`n_shifts_sync`、`common_start_idx` 与精确键集合）逐一核验，自检扩充至 19 类负例。

