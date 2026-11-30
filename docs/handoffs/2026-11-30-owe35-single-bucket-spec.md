# OWE-35 交接规格书：单主题拥挤度信号策略定型回测（12%封顶 · 零重叠 20+16 池）

> **交接日期**: 2026-11-30
> **关联 Linear**: `OWE-35`（拥挤度项目 `P-OWE-12`）｜ 跨主题轮动已单独立项为 `OWE-36`（股票策略研究 `P-OWE-3`，本次不做）
> **状态**: 第一阶段（三脑探索盲测 + 最新分类全览 + 桶内权重与零重叠选桶拍板）已完成；**下个对话直接执行第二阶段「单桶信号策略定型回测」**。

---

## 一、Boss 已拍板锁死的全部核心口径（下个对话直接执行，免重问）

1. **只测单桶信号策略，暂缓跨主题轮动**：
   - 跨主题强弱轮动已单独立项至 `OWE-36`（《主题强弱策略研究》）；
   - 本单第二阶段唯一目标：**在锁定的零重叠高波动标准主题桶上，跑出确切、无统计与计算漏洞的《单主题拥挤度实盘信号策略》**。
2. **桶内成分权重：单票 `12%` 封顶市值加权（仿真实 `SOXX`）**：
   - 每季初（日历季度首个交易日，按 `T-1` 清洗后市值）对当日已上市满 `30` 根有效 K 线的活跃成分股做单票上限 `cap = max(0.12, 1/N)` 投影归一化（超出 `12%` 的部分按比例分摊给未超限成分股），季度内随复权日收益自然漂移；
   - **5 项拥挤度子指标同步统一口径**：
     * 篮子复权日收益 `b_ret` / 隔夜收益 `b_on`：按当日生效漂移封顶权重加权（有效覆盖权重 `< 70%` 置 `NaN`）；
     * `S_mom`（`Index / MA200 - 1`）与 `S_vol`（20 日超额波动 × `DD60` 回撤门控）：基于上述 `12%` 封顶篮子净值计算；
     * `S_trn`（换手率）：`sum_i (w_i * DV_i / MCap_i)`（在裸市值权重下恒等于原 `sum(DV)/sum(MCap)`，封顶下消除单只巨无霸扭曲）；
     * `S_val`（市销率倒数 `TTM SP`）：`sum_i (w_i * TTM_Rev_i / MCap_i)`（有效营收覆盖权重 `>= 70%`，`strict_pit_disclosures=True` 严格披露生效日与 `fundamental_vintage` 回放）；
     * `S_dvs`（全市场成交占比）：对比/保持成分股美元成交额加总（或封顶折算，需在引擎单测中锁死定义并在附录做敏感性核对）。
3. **季度滚动事前动态准入门控（严格无前视，剔除慢牛死水桶）**：
   - 每季初 `t_q` 仅使用 `< t_q` 的历史数据判定该主题当季是否准入：
     ① 当季初活跃有效成分股数 `N_elig >= 8`；
     ② 当季初过去 `252` 交易日年化波动率 `Vol_252(basket) >= max(Vol_252(QQQ), 20.0%)`（加 `20%` 绝对底线是为了防止像 2024Q2–Q3 `QQQ` 自身波动短暂掉到 `15.5%` 时让公用事业和 REIT 混入）。
4. **迟滞状态机阈值**：
   - 主口径继续沿用 V2.2 定稿双线：黄灯 **`8.0` 进 / `7.5` 出**，红灯 **`9.0` 进 / `8.5` 出**（`0.5` 分防抖回差）；
   - **稳健性必带一列对照**：直接对比「无 0.5 分回差（即仅靠 `EMA3` 均线平滑，`8.0` 进/`8.0` 出、`9.0` 进/`9.0` 出）」，用真实锯齿次数与净收益回答 Boss 关心的「均线平滑本身是否已足够防抖」。

---

## 二、Boss 最终微调锁定的 `20 + 16` 桶精确名单

> 注：Boss 已审阅确认单并手动将 `factory_automation_instruments`（工业自动化）与 `streaming_gaming_media`（流媒体游戏）改为【不参测】，且暂不纳入 `Cross Core` 跨界桶。

### 1. 主测试池（共 `20` 个桶，彼此之间 **100.0% 完全互斥、共享股票 = 0 只**）

一切统计显著性、转折点胜率与信号规则定型 **100% 仅在这 20 个互斥桶上计算**：

1. `l1_semiconductor` — 半导体与存储（39只，由 7 个 `<10只` 芯片 L2 合并而成，与下述 19 个 L2 严格零重叠）
2. `ipp_nuclear_clean_power` — 独立发电商、核电运营与新型电力装备（11只）
3. `gold_precious_metals` — 黄金与贵金属矿业及流转（12只）
4. `optical_highspeed_interconnect` — 光通信、高速互连与数据中心网络（16只）
5. `cloud_data_ai_platform` — 云数据底座、可观测与基础设施软件（15只）
6. `dc_grid_power_cooling` — 电网电气、数据中心供电与温控（12只）
7. `industrial_metals_mining` — 铜、铁矿、钢铁、铀与特种金属（15只）
8. `enterprise_workflow_saas` — 企业核心工作流与垂直应用SaaS（23只）
9. `asset_wealth_management` — 资产管理与另类投资PE（24只）
10. `shale_ep_natgas` — 北美独立油气勘探与天然气上游（15只）
11. `ecommerce_local_platform` — 电商与本地生活出行平台（11只）
12. `life_sci_tools_diagnostics` — 生命科学工具、分子诊断与CRO（18只）
13. `us_housing_building_materials` — 北美住宅建造、骨料建材与家居修缮（19只）
14. `travel_hospitality_cruise` — 在线旅游、酒店、邮轮与博彩度假（14只）
15. `payments_fintech` — 支付清算、消费信贷与金融科技（20只）
16. `us_regional_commercial_banks` — 北美区域商业银行（17只）
17. `global_integrated_oil` — 国际综合油气巨头（12只）
18. `innovative_biotech` — 创新生物科技（27只）
19. `it_consulting_info_services` — IT咨询集成与商业数据征信（22只）
20. `aerospace_defense_primes` — 航空航天、商业火箭与国防军工（23只）

### 2. 窄桶与指数参照池（共 `16` 个 `<10只` 窄桶 + 真 PIT `SOX / QQQ`，**绝不混入主池统计分母**）

- **2A. 与主池完全互斥的 11 个非芯片高波窄桶参照**：
  `ai_server_enterprise_hardware` (9)、`digital_ads_social` (5)、`cybersecurity` (9)、`airlines_airport_services` (6)、`apparel_luxury_brands` (9)、`refining_oilfield_services` (9)、`autos_ev_manufacturers` (9)、`hyperscale_ai_cloud` (7)、`smart_terminals_electronics` (5)、`heavy_equipment_rental` (9)、`digital_infra_reits` (6)。
- **2B. 半导体内部子赛道显微镜（5 个，系 `l1_semiconductor` 子集，专用于对比 39只整桶 vs 细分小桶特点）**：
  `memory_storage` (6)、`semi_equipment_materials` (8)、`analog_power_mcu` (9)、`foundry_osat` (5)、`eda_fpga_test` (4)。
- **2C. 真历史披露 PIT 指数锚点（2 个）**：
  `SOX`（同步测试 12% 封顶对拍 `l1_semiconductor`）与 `QQQ`（宽基基准）。

---

## 三、第二阶段必须保留与深化的核心研究模块

1. **全周期 8 个转折点全景拆解（继承并加固 Opus 5.5 框架）**：
   - 8 个相位拐点：① 首次进黄灯（破 8.0）、② 首次进红灯（破 9.0）、③ 本轮首次退红（破 8.5）、④ 同轮未灭灯二次冲红、⑤ 同轮二次退红（破 8.5 顶背离）、⑥ 彻底灭灯（破 7.5）、⑦ 低分区（`<5.0`）放量急跌（`d_vol >= 7.0`）、⑧ 低分区缩量冷清（`d_vol <= 4.0`）。
   - **必修正细节**：修复「有效首日即处于亮灯态时漏记第 1 轮」的计数边界，分别展示大波段轮次数、冲红/退红总次数、亮灯天数占比；所有前瞻 `5/10/20/40/60` 日收益必须减去**同桶同准入窗口自身平均收益**，附触发率、漏报率、5 日跨桶日期聚簇 `t` 检验、循环平移安慰剂与 BH-FDR。
2. **单桶实战信号规则正面对决（继承并加固 Astra 6.2 同日起算与季度门控框架）**：
   - 全部策略在同一准入季度集合、同日起算 `(S, C)` 份额+现金记账引擎（`T+1 Open` 主口径 + `T+1 Close` 对照、`10bp` 单边成本、`4% / 0%` 现金利率）下与同桶 `BH` 对拍：
     * **高位卖出/减仓对比**：`首次退红减半` vs `首次退红不动·同轮二次退红减半/清仓` vs `彻底灭灯(<7.5)减半` vs `静态见红/见灯减仓（反例）`；
     * **减仓后接回时机对比**：`进低分区(<5.0)即接回` vs `等低分放量急跌接回` vs `等缩量冷清接回` vs `固定躲 20 交易日接回`；
     * **低位买点/加仓价值**：单独测试 `低分放量急跌` 左侧买入/加仓策略；
     * **防抖回差消融**：对比 `0.5 分回差 (8.0/7.5, 9.0/8.5)` vs `零回差仅靠 EMA3 (8.0/8.0, 9.0/9.0)`；
     * **前后半段样本外检验 + 逐桶剔除（Leave-One-Out）稳健性**。
3. **最终交付物**：
   - 独立复算校验器全绿 + Codex (`gpt-6.2-astra`) 代码审核通过；
   - 一份白底浅色大白话独立 HTML 报告（首屏直接给出确切的**《单主题拥挤度信号实操规则卡》**）。

---

## 四、本轮已产出的参考文件与保留的隔离 Worktrees

- **确认单与全景页**：
  - `/Users/owen/CC workspace/Finance/notes/2026-11-30_回测选桶确认单_12pct封顶零重叠.html`
  - `/Users/owen/CC workspace/Finance/notes/2026-11-30_最新主题分类全景与选桶方案.html`
- **三脑首轮探索盲测报告与各自 Worktree（均保持干净未动，可参考底层算子实现）**：
  - Opus 5.5：`.worktrees/owe35-crowding-opus55`（`exp/owe35-crowding-opus55 @ 41f56b8d`）· `notes/2026-11-29_主题拥挤度跨桶择时回测_opus55.html`
  - Astra 6.2：`.worktrees/owe35-crowding-astra62`（`exp/owe35-crowding-astra62 @ a2401d95`）· `notes/2026-11-29_主题拥挤度跨桶择时回测_astra62.html`
  - Neon xhigh：`.worktrees/owe35-crowding-neon-xhigh`（`exp/owe35-crowding-neon-xhigh @ 449c3dcf`）· `notes/2026-11-29_主题拥挤度跨桶择时回测_neon_xhigh.html`
