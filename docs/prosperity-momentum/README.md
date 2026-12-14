# 美股景气动量策略（`F2` 景气底座 × 动量2号 `mom2`）— 完整说明与生产指南

> **先用大白话说清这套策略做什么**：
> 每周六收盘后，从全美约 850–900 只百亿市值美股里做两轮筛选：第一轮用基本面「景气打分 `F2`」挑出业绩加速、质量高且成交额常居全美前 100 的优等生（约 25–36 只）；第二轮用「动量2号 `mom2`」抓近期 20/25/30 天平滑加速且涨日放量的龙头新进，同时对已在手的老仓用“还在景气池 + 14 周大趋势未破”双保险锁仓拿住主升浪，最多持有 10 只。
>
> **生产上线状态（截至 2026-12-14）**：`F2` 景气方案、`mom2` 动量2号、跨版本锁仓加固、以及通用数据清洗 + SEC EDGAR 三态对账闭环均已合入 `main`（`c8f1e2a9`）并完成阿里云上线与 `2026-12-12` 干净基线切换。当前景气引擎指纹 **`code_version = 54ff40da0c964532`**。
>
> **实盘预期锚点（经 2026-12-11 Fable 红队审查校准）**：在贴近个人美股大盘账户口径（单边 10bp 摩擦、**单票仓位上限 ≤15%**）下，历史 270 周冻结点年化 **21.5%–25.6%**、45 组相邻参数均值 **15.7%–18.3%**；实盘保守预期设定为 **年化 16%–22%**（不再按原无上限回测尖峰 33.18% 做预期）。
>
> **关联单号**：Linear `P-OWE-9`（`OWE-29` F2 方案 · `OWE-47` 动量研究 · `OWE-48` 动量2号上线，均已 Done；`OWE-34` 季末自然冻结待 12-26 验收）。

---

## 文档导航

| 文档 | 解决什么问题 |
|---|---|
| **[README.md](README.md)**（本文件） | 策略全貌、两层漏斗、三道数据防线、生产代码地图、运行与实盘红线 |
| **[MOM2_VS_UDV1.md](MOM2_VS_UDV1.md)** | **动量专项**：`mom2`（动量2号）相比旧版 `udv1` 的 10 项改动逐条拆解、公式对照与实证对比 |
| **[BACKTEST_AND_AUDIT.md](BACKTEST_AND_AUDIT.md)** | **回测与红队档案**：4 条被淘汰支线、270 周全量基准表、Fable 53 轮敌对审查结论（0 P0 / 8 P1 / 5 P2） |

---

## 1. 策略总览：两层漏斗 + 三道数据防线

系统每周六（`as_of = YYYY-MM-DD`）使用截至周五收盘（`price_date`，允许最大滞后 3 自然日）的时点（Point-in-Time）数据运行，产出下周唯一权威持仓名单，供周六 Telegram 私聊周报与次周美股晨报 `0d` 共同读取：

```text
美股百亿扩展池（~850–900 只）
        │
        ▼  【底座：三道数据质量防线（2026-12-14 上线）】
  ① 采集写入守卫：唯一非零 CIK 继承 + <=20天近日期重述归档（含同季成本突变>=8%拦截）
  ② 读取端确定性清洗：可见截点过滤 → C1/C2 同季 EPS 冲突消解 → 拆股陈旧行隔离 + 100行深刷
  ③ 校准账本 + SEC 二次对账：disclosed_at <= as_of 防前视校准；候选股（池∪上周持仓）逐只核对 SEC CompanyFacts
        │
        ▼  【第一层：基本面景气底座 F2（scheme_hash = ee5218c8b979a1ec）】
  F2 精选池（F2_pool，约 25–36 只；2026-12-12 干净基线为 35 只）
  = 综合排名第一档（Top 20%） ∩ 状态为 STRICT/FULL ∩ 近 90 交易日 ≥31 天进日成交额前 100
        │
        ▼  【第二层：动量2号（mom2）严进 × 宽留状态机】
  ┌──────────────────────────────────────────────────────────┐
  │ 新进点火（ign）：                                          │
  │   F2_pool ∩ E70（14周大趋势完好 ∩ 70日≥36天进前百成交额）    │
  │   ∩ 70D 涨跌日放量比 UDV >= 1.0                           │
  │   ∩ 20/25/30日三窗 WLS 加速百分位均值排进标准前排 top_cut    │
  ├──────────────────────────────────────────────────────────┤
  │ 老仓锁仓（kept_pre）：                                     │
  │   上周持仓 ∩ 仍在 F2_pool ∩ 14周价格大趋势未破（trend_ok）   │
  │   （不因日成交额暂时滑出 U70 误卖；支持跨 code_version 续接） │
  ├──────────────────────────────────────────────────────────┤
  │ 合并与封顶（MAX_HOLDINGS = 10）：                          │
  │   merged = ign ∪ kept_pre                                 │
  │   超过 10 只时按当周 E70 三窗加速分优胜劣汰，保留前 10 只     │
  └──────────────────────────────────────────────────────────┘
        │
        ▼  【实盘仓位与执行红线（2026-12-11 红队审查新增）】
  • 单票仓位上限 ≤ 15%（当周入选 ≤ 3 只时，余下资金坚决留现金，禁止 1–2 只满仓豪赌）
  • 周一尾盘（收盘前）从容调仓（顺应退出股周一盘中平均反抽 +0.60% 规律，无需开盘抢跑）
```

---

## 2. 第一层：景气主方案 `F2` 与 12-14 数据防线

### 2.1 `F2` 相比初版 `F1` 的核心升级

源码：`terminal/prosperity/schemes.py`（`scheme_id = "F2"`，`scheme_hash = ee5218c8b979a1ec`）。

1. **标准化改用 `rank_z`（排名正态分位）**：取代 `F1` 的缩尾 z 分数，消除极端财报跳数对全市场排名的扭曲。
2. **预期族权重提升至 20%**：分析师预期修正 `revision` 由 5% 升至 **15%**，业绩超预期 `surprise` 维持 **5%**，其余 8 个财报因子按 `F1` 原权重等比乘以 `8/9`：

| 因子家族 | 因子 | `F1` 权重 | `F2` 权重 |
|---|---|---:|---:|
| 加速（Accel） | `revenue_accel` / `eps_accel` | 22% / 13% | 19.56% / 11.56% |
| 成长（Growth） | `revenue_yoy` / `eps_sue` / `growth_4q` | 10% / 15% / 5% | 8.89% / 13.33% / 4.44% |
| 质量（Quality） | `gm_yoy` / `gm_level` / `fcf_margin_yoy` | 12% / 3% / 10% | 10.67% / 2.67% / 8.89% |
| 预期（Expectation） | `surprise` / `revision` | 5% / 5% | **5.00% / 15.00%** |

3. **精选池筛选规则**：综合排名第一档（Top 20%）∩ 财报覆盖完整度为 `STRICT/FULL` ∩ 近 90 交易日至少 31 天进入扩展池日成交额前 100 名（90D 流动性口径取代旧版静态前 100 截断）。

> **已知盲区披露**：`market.db` 中 `fmp_estimates` 首个快照日期为 `2026-07-13`，此前 254 周历史回放中 `revision` 有效数为 0（自动按其余因子重归一）。`F2` 新增的 15% 预期修正权重自 `2026-07` 起才真正通电，上线后需持续对比 `F2` 与 `F1` 的实盘个股分歧。

### 2.2 数据清洗、SEC 对账与校准闭环（2026-12-14 上线）

为根治第三方供应商财报偶发脏数据（同季双行 EPS 冲突、拆股后陈旧 EPS 混算、近日期重述拒写、跨期科目错位），`main @ c8f1e2a9` 增设三道防线（详见 [2026-12-13-prosperity-data-verification-and-cleaning.md](../plans/2026-12-13-prosperity-data-verification-and-cleaning.md)）：

- **通用读取端清洗**：先按 `announce_date <= as_of` 截断防前视，再执行 C1（`<=45d` 撤回旧行归并）与 C2（`>45d` 错配季按利润表季末重配），解除 25 只同季 EPS 冲突且零单股硬编码；对拆前陈旧 EPS 行执行隔离置空（`eps_split_unconfirmed`）并在写入端自动触发 100 行深刷；合格拆股下季度/年度预测分路对齐。
- **采集写入守卫**：同股唯一非零 CIK 继承 + `<=20d` 近日期重述自动归档替换（带同季成本突变 `>=8%` 拦截），打通 `ASML` 等外资股常规采集且异常批次落 `statement-quarantine/`。
- **候选股 SEC EDGAR 三态对账 + 校准账本**：每周对 `F2_pool ∪ 上周动量持仓`（约 35–45 只）自动拉取 SEC `CompanyFacts`（仅取 `filed <= as_of`）核对营收、成本、经营现金流与资本开支，输出 `verified / mismatch / unverified` 红牌展示与复核工单 `review-YYYYMMDD.{json,md}`（绝不阻塞投递、不静默改分）；经人工核验的条目写入带 `disclosed_at <= as_of` 的 `config/prosperity_calibrations.json`（纳入 `CODE_VERSION_SOURCES`）。
- **2026-12-12 干净基线实测结果**：云端重建 21 季冻结链并经 `publication` 批准基线切入生产后，精选池为 35 只（`ASML #4`、`MRNA` 移出、`V`/`AMD` 入池），SEC 对账实测 `verified 17 / unverified 14 / mismatch 4`（`CRWD/CVX/MPC/VRT`），冷启动首周动量2号选中 **`['APP', 'AMGN']`**。

---

## 3. 第二层：动量2号（`mom2`）核心规则与相对 `udv1` 改动速览

> 完整 10 维度对比、公式拆解与淘汰支线论证请读 **[MOM2_VS_UDV1.md](MOM2_VS_UDV1.md)**。

### 3.1 `mom2` 相比旧版 `udv1` 的五大核心变化

1. **打分从「70D 单长窗五因子」改为「20/25/30D 三短窗 WLS 加速分」**：不再在 70 天跨财报长窗上用 `45% return + 12.5% ER + 12.5% R² + 5% drawdown + 25% UDV` 静态加权，改为在 `E70` 内对 `20/25/30D` 做线性递增权重（首日 1.0 → 末日 2.0）对数回归，算 $M_2(w) = \frac{252 \cdot \text{slp}_w}{\sqrt{\max(\text{vol}_w, 0.10)}} \cdot r^2_w$ 并取三窗百分位均值 `m2_ens`，避开跨季跳空误杀与 `udv1` 的 85D 断崖塌方（+15.48%）。
2. **`UDV` 从「25% 连续权重」改为「`UDV >= 1.0` 新进点火硬门槛」**：涨跌日成交额比只卡新股入场放量确认，不再参与老仓去留，避免缩量盘整把主升浪洗下车。
3. **从「无状态每周重排」升级为「双保险锁仓 + 10 只封顶状态机」**：老仓只要仍在 `F2_pool` 且 14 周大趋势 `trend_ok`（`ret70>0, slp70>0, dd70<=30%`）未破即锁仓续持（不再因日成交额暂时跌出前 100 名被误卖），超 10 只按 `m2_ens` 优胜劣汰。真实单边周换手由 **29.81% 降至 17.37%（−42%）**。
4. **退出细化为 4 类可审计归因**：`dropped_from_pool`（掉出景气池）、`trend_broken`（跌破 14 周趋势）、`data_unavailable`（缺价/拆股未决等 7 种细因，标明非趋势破位）、`cap_evicted`（满 10 只优胜劣汰）。
5. **封死三项生产隐患**：`PriceBook.load(..., as_of=as_of)` 逐周截断拆股表防晚登记前视；周六一次性落盘唯一权威 `selection` 与 `pool_binding`（强绑 `F2 scheme_hash` 与 `pool_symbols`），周报与晨报 `0d` 共读；支持 `--prev` 跨 `code_version` 续接锁仓、同周落盘冻结与缺周 fail-closed。

---

## 4. 回测结果与红队审查摘要

> 全量数据表、逐年拆解、45 组参数网格与 0 P0 / 8 P1 / 5 P2 完整审计档案见 **[BACKTEST_AND_AUDIT.md](BACKTEST_AND_AUDIT.md)**。

### 4.1 核心绩效对照（270 周：2021-09-07 → 2026-11-09，单边 10bp）

| 策略 / 口径 | 年化收益 | 年化波动 | 夏普 (0% / 4%) | 最大回撤 | 单边周换手 | 对 QQQ 年化 α (t) |
|---|---:|---:|---:|---:|---:|---:|
| SPY（不含分红） | 10.35% | 16.4% | 0.68 / 0.44 | 24.6% | — | — |
| QQQ（不含分红） | 11.72% | 22.0% | 0.61 / 0.43 | 34.7% | — | — |
| 等权纯 `F2` 景气池（不加动量） | 10.07% | 25.6% | 0.50 / 0.35 | 33.5% | — | −0.79% (−0.14) |
| `F2` 池 ∩ `E70`（14 周趋势 + 百大） | 20.79% | 26.5% | 0.84 / — | — | — | — |
| `F2` + 旧版 `udv1`（周一收盘） | 28.28% | 34.5% | 0.89 / 0.78 | 32.7% | 29.81% | +17.30% (1.48) |
| `F2` + 动量2号 `mom2`（逐周截断拆股 · 等权） | **33.18%** | — | **1.06** / — | 31.47% | **17.37%** | — |
| `F2` + 动量2号 `mom2`（全表复权 · 等权满仓） | **33.63%** | 31.7% | 1.07 / 0.95 | 31.5% | **17.37%** | +21.59% (2.00) |
| **`F2` + 动量2号（周一收盘 · 单票 ≤15%）** | **25.55%** | **26.7%** | **0.98 / 0.83** | **24.0%** | — | **+16.38% (1.75)** |
| `F2` + 动量2号（周一开盘 · 单票 ≤15%） | **21.53%** | — | — | — | — | — |
| 45 组相邻参数均值（周一收盘 / 开盘，单票 ≤15%） | **18.28% / 15.71%** | — | — | — | — | — |

### 4.2 红队审查总裁决（`PARTIALLY_INFLATED` · 0 条 P0 未来函数）

1. **经得起拷打的真优势**：零实锤未来函数或会计造假；周一收盘优于周五收盘（33.63% vs 24.02%）与周一开盘（26.24%）源于**退出股周一盘中平均超跌反抽 +0.60%（胜率 60.3%）**；换手率砍掉 42%（17.37% vs `udv1` 29.81%）是最硬的相对增量（摩擦升至 25bp/50bp 时领先拉大至 +7.25pp / +11.11pp）。
2. **必须清醒打折的 5 项现实约束**：
   - 冻结参数落在 45 组邻域第 **1/45** 名，多吃约 5–9pp 选峰红利；
   - 原等权满仓在 26 周内仅持仓 ≤2 只（14 周仅 1 只），必须靠**单票 ≤15%** 硬红线挤掉豪赌放大；
   - 2022–2023 两年合计 −1.6%，超额高度集中在 2024–2026 AI 大票趋势牛，并非全天候稳赢；
   - `mom2 − udv1` 收益差 Newey-West `t = 0.49`（`p = 0.321`）统计不显著，切换依据是降换手与抗窗口塌方；
   - 历史 270 周均为研发样本内，**`2026-12-12` 起才是首段真正样本外**，且 `F2` 预期修正权重 2026-07 前无快照、37 只历史退市/离池股缺日线。

---

## 5. Repo 代码全地图（`main @ c8f1e2a9` 实测核对）

| 模块路径 | 职责 | 是否在 `CODE_VERSION_SOURCES` 内 |
|---|---|---|
| `terminal/prosperity/` | 景气核心计算内核（`schemes.py`、`factors.py`、`kernel.py`、`consensus.py`、`statements.py`、`street_eps.py`、`calibration.py`、`loader.py`、`packet.py`、`freeze.py`、`version.py` 等） | **是**（改动动量或文档严禁触碰） |
| `config/prosperity_calibrations.json` | 带 `disclosed_at <= as_of` 的人工核验校准账本 | **是** |
| `src/data/prosperity_quality.py` / `prosperity_history.py` | 财报质量守卫与历史时点读取 | **是** |
| `config/prosperity_reconcile.json` | SEC 对账口径豁免与人工核验背书（不改分数） | 否 |
| `src/data/sec_reconcile.py` / `prosperity_review.py` / `statement_review.py` | 候选股 SEC EDGAR 三态对账、复核工单与隔离批次管理 | 否 |
| `src/data/prosperity_store.py` / `prosperity_storage.py` | `prosperity.db` 读写与 `publication` 批准基线表 | 否 |
| `src/data/prosperity_pool.py` | `F2` 精选池生成与 90 日流动性门控（90D ≥31 天前百） | 否 |
| `src/data/prosperity_run.py` / `prosperity_gates.py` / `prosperity_backup.py` | 周更编排、输入硬门控、WAL 安全备份与 `publish_bundle` | 否 |
| `src/data/prosperity_delivery.py` / `prosperity_web.py` | 周六 Telegram 投递（共读权威 `selection` + SEC 红牌）与网页渲染 | 否 |
| `src/data/prosperity_morning.py` | 美股晨报 `0d` 景气动量模块读取器 | 否 |
| `backtest/research/prosperity_health.py` | `PriceBook`（含 `as_of` 时点拆股截断）与景气体检引擎 | 否 |
| `backtest/research/momentum_board.py` | **动量2号核心引擎**（`SCORING='mom2'`、`m2_ens`、双保险状态机、4 类退出归因与契约校验） | 否 |
| `scripts/momentum_board.py` | M16 动量周榜只读 CLI（支持 `--prev` / `--chain-start`、同周冻结） | 否 |
| `scripts/prosperity_weekly.py` / `run_prosperity.sh` | 周六主入口与云端带锁包装器（`finance_prosperity` + `market_db_writer` 锁） | 否 |
| `scripts/rebase_prosperity_week.py` / `calibration_ledger.py` / `refresh_stock_splits.py` | 批准回放基线重刷、校准账本工单 CLI、定向拆股刷新工具 | 否 |
| `scripts/prosperity_health.py` / `prosperity_archive.py` / `sync_prosperity.py` | 季末体检报告生成、D5 按版本归档、云端同步 | 否 |

> **数据权限铁律**：`data/market.db` 在本地与动量侧**严格只读**（云端唯一写入）；`data/prosperity.db` 由云端周六 cron 唯一写入；动量模块严禁触碰 `CODE_VERSION_SOURCES`。

---

## 6. 本地验证与云端生产运行

### 6.1 环境检查与核心单测（Python 3.10 兼容）

```bash
# 1. 仓库不变量守卫（必须 0 violations）
.venv/bin/python scripts/lint_repo_invariants.py

# 2. 核对当前景气引擎 code_version（当前应为 54ff40da0c964532）
.venv/bin/python -c "from pathlib import Path; from terminal.prosperity.version import code_version; print(code_version(Path('.')))"

# 3. 景气动量与数据清洗核心单测
.venv/bin/python -m pytest \
  tests/test_momentum_board.py \
  tests/test_prosperity_delivery.py \
  tests/test_prosperity_morning.py \
  tests/test_prosperity_weekly_cli.py \
  tests/test_prosperity_health.py \
  tests/test_prosperity_schemes.py \
  tests/test_morning_report.py -q
```

### 6.2 本地只读数据同步与试跑

```bash
# 从云端拉取最新 market.db（本地只读）与 prosperity.db（指纹未变自动跳过）
./sync_to_cloud.sh --pull
./sync_to_cloud.sh --pull-prosperity

# 本地只读试跑动量2号（续接上周 JSON，缺周严格 fail-closed）
.venv/bin/python scripts/momentum_board.py \
  --db data/prosperity.db \
  --market-db data/market.db \
  --code-version 54ff40da0c964532 \
  --as-of 2026-12-19 \
  --prev data/prosperity-out/2026-12-12/momentum-20261212.json \
  --out /tmp/momentum-test.json
```

> 注：首周冷启动须显式传 `--chain-start YYYY-MM-DD`，正常周更传 `--prev <上周JSON>`（按 `scoring='mom2'` 与 `F2 scheme_hash` 跨 `code_version` 续接锁仓），严禁静默当空仓重跑。

### 6.3 云端生产调度（阿里云）

- **周六 `16:30 CST`（主跑）& `20:30 CST`（幂等补跑）**：`scripts/run_prosperity.sh`，顺序完成拆股/财报检查 → 景气 `F2` 周榜 → 精选池 → 候选股 SEC 三态对账与工单 → `mom2` 动量榜（续接上周锁仓）→ 季末自然冻结体检 → 网页渲染与 Telegram 私聊投递。
- **周二至周六 `06:30` / `08:00 CST`**：晨报采集与发送，其中 `0d` 段直接消费周六落盘的唯一权威 `selection` 字段，展示「新进 / 锁仓（连拿周数）/ 退出（4 类细因）」。
- 故障退出码、备份、恢复与基线重刷 SOP 见 [docs/runbooks/prosperity-weekly.md](../runbooks/prosperity-weekly.md)。

---

## 7. 实盘风控红线与 26 周样本外验收计划

1. **单票仓位上限 ≤ 15%**；当周入选 ≤ 3 只时，余下资金坚决留现金（如 `2026-12-12` 冷启动仅 `APP, AMGN` 2 只时，总仓位不超过 30%）。
2. **调仓时机**：周六出榜后不急于周一开盘市价抢跑，默认**周一尾盘（收盘前）**执行调仓。
3. **冷启动收敛预期**：`2026-12-12` 新基线首周为空仓冷启动，前 3–4 周持仓只数少于稳态（稳态均值 6–8 只），属锁仓状态机正常收敛。
4. **26 周真样本外影子记账**：自 `2026-12-12` 起按固定口径（10bp + 单票 ≤15%，同时记录周一开盘与周一收盘）跟踪影子净值，并记录 `F2` vs `F1` 个股分歧，满 26 周做首次正式样本外复核。

---

## 8. 完整工程文档与归档 HTML 报告索引

### 工程规格与运维文档
- **动量2号 vs 旧版 `udv1` 专项改动对照**：[MOM2_VS_UDV1.md](MOM2_VS_UDV1.md)
- **回测演进与 2026-12-11 Fable 红队审查档案**：[BACKTEST_AND_AUDIT.md](BACKTEST_AND_AUDIT.md)
- **动量2号冻结规格书**：[docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md](../plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md)
- **动量2号生产实现计划（OWE-48）**：[docs/plans/2026-12-09-prosperity-m16-momentum-no2-impl.md](../plans/2026-12-09-prosperity-m16-momentum-no2-impl.md)
- **动量2号跨版本续接加固计划**：[docs/plans/2026-12-10-prosperity-mom2-hardening.md](../plans/2026-12-10-prosperity-mom2-hardening.md)
- **景气 F2 数据清洗、SEC 对账与校准闭环计划**：[docs/plans/2026-12-13-prosperity-data-verification-and-cleaning.md](../plans/2026-12-13-prosperity-data-verification-and-cleaning.md)
- **景气引擎北极星架构 / 术语表 / 云端周更手册**：[prosperity-engine-north-star.md](../design/prosperity-engine-north-star.md) · [prosperity-engine-glossary.md](../design/prosperity-engine-glossary.md) · [prosperity-weekly.md](../runbooks/prosperity-weekly.md)

### 已归档独立 HTML 可视化与审计报告（`notes/`）
- **旧版 `udv1` 确立基线**：[2026-11-26_景气动量UDV优化270周预注册验证报告.html](../../notes/2026-11-26_景气动量UDV优化270周预注册验证报告.html)
- **锁仓 + UDV 路线 B 融合探索**：[2026-12-08_景气M16锁仓与UDV路线B融合实测报告.html](../../notes/2026-12-08_景气M16锁仓与UDV路线B融合实测报告.html)
- **双脑盲区审计与甲乙双方案实测**：[2026-12-08_景气M16双脑盲区审计与甲乙双方案实测报告.html](../../notes/2026-12-08_景气M16双脑盲区审计与甲乙双方案实测报告.html)
- **Codex 终审与三路线对比卡**：[2026-12-08_景气M16_Codex终审与三路线对比卡.html](../../notes/2026-12-08_景气M16_Codex终审与三路线对比卡.html)
- **完整双保险机制图解**：[2026-12-08_景气到动量双保险版完整机制图解.html](../../notes/2026-12-08_景气到动量双保险版完整机制图解.html)
- **2025H2 至今 74 回测周持仓与净值全记录**：[2026-12-08_动量2号_2025H2至今周度持仓与净值全记录.html](../../notes/2026-12-08_动量2号_2025H2至今周度持仓与净值全记录.html)
- **Fable 53 轮敌对红队审计完整可视化报告**：[2026-12-11_Fable敌对审计_景气动量回测未来函数与过拟合审查.html](../../notes/2026-12-11_Fable敌对审计_景气动量回测未来函数与过拟合审查.html)
