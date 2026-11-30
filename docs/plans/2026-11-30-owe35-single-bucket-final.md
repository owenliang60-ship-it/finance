# OWE-35 单主题拥挤度信号策略定型回测（12%封顶 · 零重叠 20+16 池）实施计划（经 Codex 审校收口版）

**Goal:** 在隔离 worktree 内实现 12% 单票封顶季度漂移权重的单主题拥挤度信号定型回测、从原始库独立重算的零共享内核校验器，并产出首屏含《单主题拥挤度信号实操规则卡》的纸白浅色交互 HTML 报告。
**North Star / Spec:** 对齐 `docs/design/north-star.md` 与冻结交接规格书 `docs/handoffs/2026-11-30-owe35-single-bucket-spec.md`。
**Architecture & Tradeoffs:** 合并 Carbon High 与 Fable (`devin/claude-fable-5-2[1m]`) 双脑方案，并完整吸收 Codex (`gpt-6.2-astra`) 落稿前结构审校全部 P0/P1/P2 修正：① 检出 `41f56b8d` 已拆分的 `engine.py`（`load_shared_market`）与 `bt_stats.py`，以改动前 `043f8853` 输出做回归基线对拍；② 新建 `sb_engine.py`、`sb_study.py`、`sb_report.py`、`scripts/owe35_single_bucket.py` 与零共享内核独立校验器 `scripts/verify_owe35_single_bucket.py`；③ 减法砍掉策略级安慰剂、20 桶等权合成曲线、前端 JS 回测重算及 `S_dvs` 对照口径重跑策略。
**Tech Stack & Constraints:** 主仓 `.venv/bin/python`、`numpy`、`pandas`、`scipy`、原生内联 HTML/CSS/SVG/JS（零外部 CDN）。硬约束：`data/market.db` 解析后真实路径严格 `?mode=ro` 只读且 `-wal` 为 `0` 字节；严禁触碰 `terminal.prosperity.version.CODE_VERSION_SOURCES` 内任何文件，守护 `code_version() == "4c9da30bd5001102"`；统计显著性与规则定型 `100%` 仅在 `MAIN_20`（20 个零重叠桶）上计算。

## 核心不变量与契约（含 Codex 审校收口修正）

1. **I1. 样本池精确身份锁死（修复 Codex P1-5）**：
   - `load_pool(db_path)` 对照冻结清单 `backtest/theme_crowding/owe35_pool_manifest.json` 与实时 `get_basket_members(bid, scope="active", db_path=db_path)` 逐桶比对完整排序 `members` 列表及 `members_sha256`（不仅比数量和零重叠，还锁死精确成分身份）；
   - 对真历史披露指数 `SOX` 与 `QQQ`，断言 `fmp_fund_disclosure_holdings` 历史披露期数 `>= 19` 且存在首个可知披露日 `first_disc_date < "2022-01-01"`，在 `first_disc_date` 之前成员列表强制为空 `[]`（严禁退回 `snaps[0]`）。
2. **I2. 前收盘定股数的季初 12% 封顶与季内无损漂移（修复 Codex P0-1, P1-6）**：
   - **唯一换仓时钟（前收盘定股数指数模型）**：对于新周期首日 `t_r`（36 个主题桶为日历季度首个交易日 `t_q` 外加首个具备合格成分的预热交易日；`SOX/QQQ` 为日历季初 `t_q` ∪ 披露快照在 `calendar[t_r - 1]` 收盘已知且相对 `calendar[t_r - 2]` 成员集合发生变化的交易日——即交易日 `d` 收盘披露的新成分，最早在下一交易日 `i`（满足 `calendar[i - 1] >= d`）生效，绝不提前赚取披露日当天隔夜收益！）。
   - 在 `t_r > 0` 的前收盘 `t_r - 1`，仅读取 `<= t_r - 1` 已知数据筛选合格成分 `E(t_r)`：`causal_cum_bars[i][t_r - 1] >= 30`、`causal_adj_close[i][t_r - 1] > 0`，且在 `[max(0, t_r - 5), t_r - 1]` 内存在正值 `causal_mcap`（同时保留真实未桥接 `raw_mcap_last_date`，距 `calendar[t_r - 1]` 不超过 `15` 自然日）。若 `|E(t_r)| == 0`，该期无有效组合（先于 `1/N` 判断，禁止除零或用 `t_r - 1 = -1` 索引末日）。
   - 封顶投影 `project_capped(mcap, cap=0.12)`：`c = max(0.12, 1.0 / N)`，迭代注水固定超限成分为 `c`，收敛后断言 `|sum(w) - 1.0| < 1e-12` 且 `max(w) <= c + 1e-12`。
   - **季内无损定股数净值漂移（修复 `100 -> NaN -> 120` 复牌丢涨幅问题）**：在 `t_r - 1` 收盘按初始权重建单位市值槽 `v_i(t_r - 1) = w_init[i]`、锚定复权收盘价 `P0_i = causal_adj_close[i][t_r - 1]`。对同周期内任一交易日 `t >= t_r`：
     * 开盘前持有市值即为 `v_i(t - 1)`，当日开盘前权重 `Wo_i(t) = v_i(t - 1) / sum_j v_j(t - 1)`；
     * 若 `causal_adj_close[i][t]` 有限且 `> 0`，更新 `v_i(t) = w_init[i] * (causal_adj_close[i][t] / P0_i)`（精确无路径误差！停牌后复牌 `100 -> NaN -> 120` 自动恢复至 `1.20 * w_init[i]`）；若当日停牌缺收盘价，若有有效隔夜 `on_i(t)` 则暂按 `v_i(t - 1) * (1 + on_i(t))` 估值，否则保留 `v_i(t - 1)`；收盘权重 `Wc_i(t) = v_i(t) / sum_j v_j(t)`。
3. **I3. 5 项子指标统一封顶口径与 `<70%` fail-closed**：
   - `b_ret[t]`：记当日具备有效复权收盘价（或直接由 `v_i(t)` 观测）的成员开盘前权重和 `cov_ret = sum_{i : isfinite(causal_adj_close[i][t])} Wo_i(t)`。若 `cov_ret >= 0.70`，`b_ret[t] = (sum_j v_j(t)) / (sum_j v_j(t - 1)) - 1.0`（严格等于定股数组合单日涨跌幅！）；否则 `NaN`。
   - `b_on[t]`：有效隔夜集合 `V_on = {i : isfinite(on_i(t)) and on_i(t) > -0.99}`，若 `sum_{i in V_on} Wo_i(t) >= 0.70`，`b_on[t] = sum_all Wo_i(t) * (on_i(t) if i in V_on else 0.0)`；否则 `NaN`。
   - `S_trn` 原值：`W_trn = sum_{i in V_trn} Wc_i(t) >= 0.70` 时，`trn_1d[t] = sum_{i in V_trn} (Wc_i(t) / W_trn) * (DV*_i(t) / causal_mcap_i(t))`，否则 `NaN`。
   - `S_val` 原值：`W_val = sum_{i in V_val} Wc_i(t) >= 0.70` 时，`sp_1d[t] = sum_{i in V_val} (Wc_i(t) / W_val) * (TTM_Rev_i(t) / causal_mcap_i(t))`（`strict_pit_disclosures=True`），否则 `NaN`。
   - `S_dvs` 原值：主口径 `dvs_1d[t] = sum_{i : Wo_i(t)>0 and isfinite(DV*_i(t))} DV*_i(t) / mkt_tot_dv[t]`（要求 `W_trn >= 0.70` 且 `mkt_tot_dv[t] > 0`）；对照口径 `dvs_cap_1d[t] = trn_1d[t] * (sum_{i in V_trn} causal_mcap_i(t)) / mkt_tot_dv[t]`。
4. **I4. 严格无前视资金日历、分段拼接记账与半仓零假费初始化（修复 Codex P0-2, P1-1, P1-2, P1-4）**：
   - **季度准入门控（严格对齐规格书 `N_elig >= 8`）**：在 `2024Q1..2026Q4` 每季初 `t_q`，仅用 `< t_q`（切片 `[t_q - 252 : t_q]`）计算：若 `t_q < 252`、或该 252 交易日窗内 `b_ret` 有限值 `< 240`、或 `QQQ` ETF 日收益存在任何缺失/非有限值，则判定 `UNKNOWN`（按不准入处理并单列）；否则正式准入当且仅当 `N_elig(t_q) >= 8` 且 `Vol_252(basket) >= max(Vol_252(QQQ_ETF), 0.20)`。
   - 窄桶参照组（`NARROW_11` + `SEMI_5`）：正式准入列照常套用同一 `N_elig >= 8` 口径（`<8` 只桶如实显示正式准入 0 季），并在独立参照节（§⑪）额外单列清楚标注的**「窄桶全期波动率参照列（豁免 8 只人数下限）」**，绝不混入主池统计。动态导出实际准入桶季分子/分母，不硬编码 `180`。
   - **因果资金应计日掩码 `earn_mask`（绝不用当日收盘 `crowd[t]` 门控当日收益！）**：
     * 记 `first_signal_idx` 为该桶历史上首个 `isfinite(crowd[t0])` 的交易日下标 `t0`。
     * 交易日 `i` 为应计收益日 `earn_mask[i] == True` 当且仅当：`quarter_admitted[q(i)] == True`（在季初 `t_q - 1` 收盘已定）**且** `i >= first_signal_idx + 1`（在 `i - 1` 收盘已知指标完成预热）。
     * 若准入期内某日 `t` 出现 `crowd[t] = NaN`，不影响当日或次日资金记账——原有仓位照常承受涨跌，仅当日无新信号触发（`w*(t)` 保持前值）。在进入记账前硬检查：所有 `earn_mask[i] == True` 的日子必须满足 `isfinite(b_ret[i]) and (1.0 + b_ret[i] > 0.0)`，否则立即 `RuntimeError` 硬停！
   - **分段拼接与半仓初始化**：
     * 将 `earn_mask` 中连续为 `True` 的收益日划分为不相交区间 `[s_k, e_k]`，每段的起算锚点为 `anchor_k = s_k - 1`（段 `k` 实际产生收益的交易日恰好是 `s_k .. e_k`）。
     * 单资产记账函数 `simulate_single_segment(ret_seg, on_seg, target_seg, entry, cost_bps, cash_rate_annual, init_w)` 支持任意 `init_w in [0.0, 1.0]`：锚点初始化 `S = init_w, C = 1.0 - init_w, active_w = init_w`（当 `init_w in (0.0, 1.0)` 时与 `bt_strategies.simulate_portfolio` 逐日误差 `< 1e-12`；当 `BH50 / C_Y / C_R` 传 `init_w = 0.5` 且首目标为 `0.5` 时交易费精确为 `0.0`，若 `w*(anchor_k) != init_w` 则在 `s_k` 真实按 `10bp` 收费追平！）。
     * 多段压缩净值 `eq_comp`：初始化 `[1.0]`，依次追加 `eq_comp[-1] * seg_eq[1:]`（总收益步数 `M = sum_k (e_k - s_k + 1) == len(eq_comp) - 1`），在 `eq_comp` 上一次性计算 `CAGR`、`Sharpe`、`MaxDD`、`Calmar`；`time_in_market` 取全部 `M` 个收益步起始风险敞口的均值（剔除重复锚点）。
5. **I5. 8 拐点定义、段内截断前瞻检验与事前锁定选优准则（修复 Codex P0-3, P0-4, P1-3, P1-7）**：
   - **8 拐点**：在 `first_signal_idx` 起的完整连续灯序列上识别 `E1`（`0 -> >=1`）、`E2`（本轮 `k_in == 1`）、`E3`（本轮 `k_out == 1`）、`E4`（本轮未灭灯 `k_in == 2`，附 `>=2` 计数）、`E5`（**主列锁死为精确同轮二次退红 `k_out == 2`**，扩展列附 `k_out >= 2`）、`E6`（`>=1 -> 0`）、`E7`（转入 `PULLBACK_HIGHVOL`）、`E8`（转入 `COLD`）；`first_signal_idx` 当天已在灯内时立第 1 轮并标 `born_lit=True`（附录附剔除 `born_lit` 对照行）。缺分日保留状态机前值不伪造跳变。
   - **15% 大跌漏报率确定性算法**：在完整 `b_nav[first_signal_idx:]` 上用双状态机（寻峰态维护局部最高点 `peak_idx`；回撤首次 `<= -0.15` 转寻谷态锁死该次大跌顶点 `p = peak_idx`，寻谷态维护最低点 `v = trough_idx` 直至自谷底反弹 `>= +10%` 或创新高后结案并重回寻峰态；尾段未反弹但已跌超 `15%` 亦结案记最低点 `v`）。仅统计 `earn_mask[p] == True` 的大跌顶点：逃顶事件在 `[p - 20, p + 10]` 内触发算检出，否则记漏报；抄底事件对 `earn_mask[v] == True` 在 `[v - 10, v + 10]` 内触发算检出。
   - **前瞻窗口严格段内截断（修复 P0-3）**：对期限 `h in {5, 10, 20, 40, 60}` 与成交模式 `entry`（`last_bar(t) = t + h` 若 `t1open` 否则 `t + 1 + h`），信号日 `t` 属于合格前瞻起点 `fwd_valid[b, h][t] == True` 当且仅当：`t >= first_signal_idx`、`quarter_admitted[q(t)] == True`、**且从 `t + 1` 到 `last_bar(t)` 的每一个交易日均满足 `earn_mask == True`**、且 `isfinite(fwd_ret[b, h][t])`。事件采样、同桶自身均值 `own_mean[b, h]`、胜率与同步平移安慰剂 `100%` 使用同一 `fwd_valid[b, h]`，绝不跨入非准入季度！
   - **同步循环平移安慰剂顺序（修复 P1-3）**：固定公共日历 `[g0, T - 1]`（长度 `L_cal`），对任意位移 `k`：先在 `[g0, T - 1]` 上对 20 桶原始事件布尔向量同步 `np.roll(..., k)` → 再用 `fwd_valid[b, h]` 过滤 → 排序传入 `deoverlap`（间隔 `> h`）→ 算 5 日跨桶日期聚簇均值 `stat(k)`。断言 `stat(0)` 与观测聚簇均值误差 `< 1e-12`；置换 `p` 值由 `k in shift_k_list(L_cal, h)`（不含 0）计算；40 格 BH-FDR 主表校正 40 个聚簇 `t` 检验 `cluster_p`（记 `cluster_q`），安慰剂 `placebo_p` 亦单独附 40 格 `placebo_q`。
   - **择时贡献 `timing_alpha` 与事前锁定训练/样本外选优（修复 P0-4, P1-7）**：
     * 记每个收益步 `m` 的步前实际风险权重为 `w_m = S_before / E_before`，平均仓位 `w_bar = mean(w_m)`。定义主指标 `timing_alpha = 252 * mean(r_strat_m - (w_bar * r_bh_m + (1 - w_bar) * r_cash))`（同时汇报对同初始比例静态漂移组合 `BH_static(w_bar)` 的年化差及对 `BH` / `BH50` 的 `ΔCAGR, ΔSharpe, ΔMaxDD`）。
     * **严格前六季选优 → 后六季盲测（分割日 `2025-07-01`）**：
       - 在跑数前冻结候选集（卖出 `S1..S4` × 接回 `R_LOW, R_HV, R_COLD, R_F20`、反例 `X1, X2`、加仓 `C_Y, C_R`；其中 `S2/S3` 在同轮 `k_out >= 2` 触发防多顶踏空）与唯一排序准则（按 `MAIN_20` 全桶 `timing_alpha` 中位数降序，并列按 `ΔSharpe` 中位数降序，再并列按简单优先 `S2 > S1 > S3 > S4`、`R_LOW > R_HV > R_COLD > R_F20`）；
       - **IS 训练期（`2024Q1..2025Q2`，事件前瞻要求 `last_bar < split_idx` 不跨分割线）**独立选出最优逃顶+接回组合与加仓规则，原封不动投入 **OOS 样本外（`2025Q3..2026Q4`）**检验！
       - **实操规则卡硬准入判据（事前锁死）**：某动作写入《实操规则卡》“推荐执行”，必须同时满足：① IS 训练期选出的胜出规则在 OOS 样本外 `MAIN_20` 中位数 `timing_alpha > 0`（且触发桶中位数 `> 0`）；② 全样本触发桶数 `>= 8`、全 20 桶均值与触发桶中位数 `timing_alpha > 0`、触发桶胜率 `>= 70%`；③ 20 桶逐桶剔除（固定规则 LOO 与 19 桶重选对留出桶评价双口径）均不变号。未同时满足则如实标为**「证据不足 / 暂不机械启用（仅作主观辅助预警）」**；全样本 `< 0` 且 `>= 70%` 触发桶为负则标为**「绝对别做」**。
6. **I6. 从原始 `market.db` 全量独立复算校验器与渲染后 HTML 门控（修复 Codex P0-5, P1-8）**：
   - `scripts/verify_owe35_single_bucket.py` 不 import `backtest.theme_crowding.*` 与 `PriceBook`，直接用 `sqlite3 (?mode=ro)` 从 `market.db` 独立重算所有 ~450 只相关股票的因果拆股复权价、因果清洗市值、双股权合并成交额、PIT TTM 营收（同时实现季报连续 4 季与半年报连续 2 期逻辑、`fundamental_vintage` 回放、`fmp_earnings` ±21d 与 `period+65d` 披露来源分类标签核对），与 `export.npz` 逐格核对：**缺失掩码、日期、成员、计数、状态码、准入与规则卡判定要求 `0` 差异精确相等**，有限浮点数容差 `<= 1e-9`（废除 `99.5%` 宽松一致率！）。
   - 发布流水线：`run` 生成 `result.json + export.npz` → `verify` 校验数据通过 → `report` 先渲染至临时文件 `.tmp.html` → `verify --html .tmp.html` 核对内嵌数据哈希、首屏规则卡每个展示数字、桶与策略映射及零外链样式全部通过后 → 原子替换至 `notes/2026-11-30_单主题拥挤度信号策略定型回测.html`；`--self-test-tamper` 包含“同步篡改单个季初市值与下游结果（被原库重算层拦截）”“注入 NaN/Inf”“挪拐点”“塞窄桶进主池”“改 HTML 数字”等 13 项负例全拦截。

## 任务拆解（Tasks 1..5）

1. **Task 1 (`sb_engine.py` + `tests/test_owe35_sb_engine.py`)**：检出 `41f56b8d` 的 `engine.py`/`bt_stats.py`（先与 `043f8853` 基线 payload 回归对拍）；TDD 实现名单身份锁死、前收盘定股数 12% 封顶投影、无损复权漂移、5 项子指标、严格 `N>=8` 季度准入及 `SOX/QQQ` 披露次日生效逻辑。
2. **Task 2 (`sb_study.py` + `tests/test_owe35_sb_study.py`)**：TDD 实现 8 拐点（`E5` 主列 `k_out==2` + `>=2` 扩展、`born_lit`）、段内截断前瞻检验与同步平移安慰剂、因果 `earn_mask` 多段压缩净值与 `init_w` 半仓零假费记账、`4×4` 网格 + 反例 + 加仓组、IS→OOS 事前锁定选优与 LOO 双口径稳健性。
3. **Task 3 (`scripts/verify_owe35_single_bucket.py` + `tests/test_owe35_sb_verify.py`)**：TDD 实现从 `market.db` 原表到最终统计与 HTML 的全链路异构复算校验器及 13 项篡改负例自检。
4. **Task 4 (`backtest/theme_crowding/sb_report.py` + `scripts/owe35_single_bucket.py`)**：按 Fable 纸白浅色视觉与交互规范实现单文件 HTML 报告与带渲染后校验门控的 CLI，跑完真库全量定型回测。
5. **Task 5 (主控实测 + Fable 实证会诊 + Browser 验收 + Codex 代码审核 + Carbon High 终审)**：完成三关独立审核与最终交付。
