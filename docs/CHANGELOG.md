# Changelog — 未来资本 AI 交易台

> 项目发展记录，从 L1 (MEMORY.md) 精简时移出的完整 Phase Status 历史。

---

## Build History

| 里程碑 | 日期 | 增量 |
|--------|------|------|
| **景气动量2号跨周续接** | 2026-12-11 | 按 F2 指纹续接上周持仓，同周冻结后复用。补发正式精选时沿用原文件。冷启动改为显式操作，退出标明数据原因，定向刷新持仓和疑似拆股股票。 |
| **景气 M16 升级「动量2号」（`mom2`，OWE-48）** | 2026-12-09 | 按冻结规格用「动量2号」（`SCORING='mom2'`、`SCHEMA_VERSION=2`）原地取代 `udv1`：`PriceBook.load` 增加点时 `as_of` 截断（同时截断收盘、拆股与日历），`ProsperityStore.list_boards` 增加 `mode` 过滤；`backtest/research/momentum_board.py` 实现 14 周 `trend_ok`（独立于 `U70` 且保留 `volume_missing`）、20/25/30D WLS 加速分 `m2_ens`、UDV 点火 + 双保险锁仓续持 + 10 只封顶状态机 `select_week` 及四合一校验器（`check_header`/`check_board`/`check_pool_binding`/`check_selection`）；`scripts/momentum_board.py` 流式重放 `F2` `live` 连续 7 天周榜链（忽略 `replay`，缺周/池不可重放 fail-closed rc 6，生产端跨周守恒断言）写出单一权威 `selection`；周六 Telegram 投递（M13）与晨报 `0d`（M14）共读权威 `selection` 并强校验 `pool_binding`，周六错池拒发不记账，晨报 `0d` 改第 2 列为"状态·名次"并以 2 列副表展示退出名单，全文无裸 `_`；零触碰 `CODE_VERSION_SOURCES`（`code_version = 259bbae18813efc7` 不变）；真库 5 周只读内存对拍（`2026-11-07..12-05`）名单、退出原因与精确连持周数 0 差异、守恒 0 违例、单周耗时 `~1.0s`（`reports/prosperity/mom2-acceptance-20261209/replay_check.py`）；分支 `feat/prosperity-m16-mom2` |
| **晨报 0d 切换为景气动量精选池** | 2026-11-19 | 晨报 0d 改为"0d. 景气动量精选池（试运行）"（Boss 2026-11-19）：`src/data/prosperity_morning.py` 新增 `load_prosperity_momentum_picks`，读周六 M16 已写出的 `data/prosperity-delivery/out/<as_of>/momentum-<YYYYMMDD>.json`（as_of 取已绑定池文件的，不回退上周），fail-closed 校验（schema、v4、单一 14w 窗口 70 交易日、价格日期滞后 ≤3 天、有限数、代码字符、得分排序、名次连续、合格行涨幅 > 0、分片完整、覆盖率 ≥90%）并按主池只数与 `symbols_sha256` 绑定池文件；0d 只列池 ∩ 动量榜前 30，按动量名次，10 列；EMA30 门仍扫全池（上市不满 127 行的新股只在本行显示 —），小标题计数按入选行重算；未评分成员单列中文原因；删与 Premium 的对比与 Premium 列；第 1/2 段仍按全量景气池分组；周六链路与 `code_version`（13e5f9d5183f1b8e）不变；2026-11-14 真实快照：ABBV #5、V #21、COST #23、MDT #27，14 周涨幅、EMA30、市值独立重算差异 0，第 1/2 段错组 0，输入 SHA256 不变（`reports/prosperity/morning-0d-momentum-20261119/`）；分支 `morning/0d-prosperity-momentum`，未 merge |
| **美股景气引擎 M14 晨报试运行段** | 2026-11-05 | 晨报新增"0d. 景气池（试运行）"：`src/data/prosperity_morning.py` 读池文件并按原榜两步绑定（正向判断 note 以"入池"开头才信），交给 Premium 同一个 `scan_selection_compass`（EMA30 门 + 市值门），列排名、评级、分数、成交额排名、收盘、EMA30、市值、是否在 Premium，并列与 Premium 的交集、新增、移出；Premium 路径不变；计算块与三处显示各自 try/except，失败只让本段显示原因；合格为零与命中为零照常显示；10-31 池真实快照：36 只、EMA30 36/36、命中 9 只、交集 14 / 新增 22 / 移出 33，与独立集合运算一致，两库 SHA256 不变（`reports/prosperity/m14-morning-20261105/`）；`/code-review high` 9 条（修 6，含 0d 文案下划线会让文本版晨报整份发不出）；同时把 M13 绑定判断改为正向；2026-11-05 合并本地 main |
| **美股景气引擎 M13 Telegram 投递** | 2026-11-03 | live 周更发布成功后，`prosperity_weekly.py` 在同一把锁里调用 `src/data/prosperity_delivery.py`：给 `prosperity.db`（需要时加 `market.db`）拍 `.backup` 快照，子进程跑 M11 网页与 M12 体检报告 CLI，发到 Telegram 私聊：网页附件（日期、STRICT/FULL、入池只数）、精选池进出文本、库里出现更新冻结时的 F1 体检报告；每周一份台账按项记录、20:30 只补缺项（至少一次语义），池不可用时只写原因不比较；失败 rc 7 告警；`send_document` 加可选上传超时；`code_version` 不变；本地真实快照验收三项都发出、两库 SHA256 不变（`reports/prosperity/m13-delivery-20261103/`）；第二轮审查修两条（输入库落在投递目录内会被清理删除；同周升级引擎漏发，台账项改绑 `code_version`）；2026-11-05 合并本地 main |
| **美股景气引擎 M11 网页最小版** | 2026-11-03 | 本地 `scripts/prosperity_web.py`：读 `prosperity.db` 自包含快照（拒绝 WAL、读前读后 SHA256、输出不能指向任何输入），把 4 方案的最新周榜和全部季末冻结榜（88 张、72,580 行）写成一个纯静态 HTML：无 JS，页内目录切换方案和期数，STRICT/FULL 展开、其余行折叠；F1 最新周榜按榜级、计数（`board_mismatch`）和逐成员三层绑定标入池，对不上就不标并写原因；`code_version` 不变；10.25 MB（先出 23.4 MB；压缩标记后 11.35 MB；整榜近似 PIT 改为榜头一行后 10.25 MB），独立核对差异 0，入池 36 只，六个负例与三个篡改都被拦；CC `/code-review high` 10 条与 Codex 3 条（符号链接 `--db` 绕过 WAL 与输出守卫、Unicode NFC/NFD 变体、无 live 周榜时静默）已修；云端生成与投递属 M13（`reports/prosperity/m11-web-20261102/`） |
| **景气精选池改为第一档** | 2026-11-02 | `prosperity_pool.json` 选池规则改为 F1 周榜第一档（排名 ≤ ceil(可排名数 / 5)，与 M12 Q1 同切法）∩ STRICT/FULL ∩ 成交额前 100（Boss 2026-11-02；依据：21 张季末榜回看，第一档 ∩ 成交额前 100 3 季超额 +11.3%，原规则池中档外部分 −0.7%）；`criteria` 加 `tier`、`coverage` 加 `tier_cut`，校验器拒收档外成员，旧规则文件按 criteria 不符 fail-closed；新增 `board_mismatch` 供读取端对照原榜核对 as_of、来源哈希、股票池、可排名数、切点与合格数（成员仍由读取端逐个核对）；`code_version` 不变；10-31 池 36 只（原 45），独立核对差异 0，改人数负例（TER）被拦，生产选池复算收益与试算 135 值一致（`reports/prosperity/pool-q1-20261102/`） |
| **美股景气引擎 M12 体检报告** | 2026-11-01 | 本地 `scripts/prosperity_health.py`：读季末冻结榜与 `market.db`（两库只读），每方案一份固定八章 HTML + `summary.json`；价格收益不含分红，拆股三态（调整 / 已复权 / 未决，未决跨窗记收益未知）；Newey-West lag 按实际重叠、ICIR、跨方案 24 项固定族 BH；对照组用共同有效期（动量 Top 40、点时 Premium、扩展池）；`code_version` 不变；F1 独立重算 731 值差异 0，Premium 适配器 10-31 与生产 47 只一致；云端生成与投递并入 M13（`reports/prosperity/m12-health/`） |
| **美股景气引擎 M10 精选池文件** | 2026-11-01 | `data/pool/prosperity_pool.json`：F1 live 周榜 STRICT/FULL ∩ 周榜成员内 30 个交易日平均日成交额前 100，合格的全进池（Boss 2026-11-01，取代"取最多 N 只"；原站对比见北极星 §4.1）；作为 M9 发布挂点随 live 周更发布，校验含新鲜度双看、价格窗口绑定 as_of、覆盖率 ≥0.90，原子替换并定义替换后失败语义；`code_version` 不变；本地验收 10-31 池 45 只独立核对差异 0，云端首发核对（A9）在 2026-11-07（`reports/prosperity/m10-pool-20261101/`） |
| **景气 T7 部署 + 数据修复** | 2026-10-25 | 云端 `run_prosperity.sh` python3 兜底；首次冻结链重建 OK（4818 s，峰值 1.47 GB，21/21 冻结日一致）；修 8 个孤立错财季日期、EQR→VMRK 改名、回放池忽略上市前补出的市值（BMNR、UHAL-B），云端已执行（`docs/audit/2026-10-25-isolated-statement-dates.md`）；10-26 按新 code_version 重建并装周六 cron，10-31 首个自然周六验收（A10）通过 |
| **美股景气引擎 M8 存储 + M9 调度** | 2026-10-24 | M8 `prosperity.db` 九表不可覆盖存储；M9 周更调度（硬门控 + forward 软门控两档过期）、季末冻结链与持久候选证据、计算/发布分状态、gzip 匹配备份、云端只留两个 code_version 的手动归档（D5）；A8 本周 live 四门控 pass、22 批读回一致，云端 Python 3.10 景气全套通过；merge main `f2ff1ee9`，云端 cron 未装（T7）（`reports/prosperity/m9-scheduler-20261024/`） |
| **美股景气引擎 M7 S1 对拍** | 2026-09-30 | 与原站 47 期共有 6 因子逐行比对：2021 年后原站口径 96.0% 达标（门槛 95%），258 条不达标全部归因、原因不明 0，独立抽检 10/10；途中修复可用日期兜底（占位申报日期用同季财报发布日，2024-08-17 回放正式排名 669→755）与一家公司只看一个代码（`reports/prosperity/m7-s1-20260930/`） |
| **美股景气引擎 M0–M6（数据前置 + 点时输入包 + 方案注册表 + 因子与打分内核）** | 2026-09-30 | 替代 Premium 的景气引擎前半段：D9 历史补数与质量护栏、M4 点时输入包、M5 冻结方案注册表（F1 / F1-rank / F1-exfin / F0，scheme_hash + code_version）、M6 纯函数因子与打分内核 + 只读验收 CLI；CC 与 Codex 双独立验收；尚未接 cron，M7 对拍起为 MVP 余下部分（`docs/design/prosperity-engine-north-star.md`） |
| **Extended Primary Universe — Stop A implementation** | 2026-08-19 | Extended `$10B+` 成为唯一默认 base；security master + PIT membership/vintage + coverage/manifest；基本面共享采集内核；价格 FMP-overlay/yfinance-base 双腿；Core 软退役兼容层（待 Stop B–G 独立审批上线） |
| Phase 1: Valuation → Finance 合并 + Desk 骨架 | 2026-02-06 | — |
| Phase 2 P0: 4 desks (92 files, 9006 lines) | 2026-02-07 | +9,006 |
| Terminal 编排层 (7 files, 1462 lines) | 2026-02-07 | +1,462 |
| FRED Macro Pipeline (42 files, 103 tests) | 2026-02-09 | +9,837 |
| P0 FMP Enrichment (13 new tests) | 2026-02-09 | +137 |
| P1 Benchmark + Correlation (14 new tests, 130 total) | 2026-02-09 | +397 |
| Macro Briefing Layer (40 new tests, 179 total) | 2026-02-09 | +773 |
| Alpha Layer (L2) (53 new tests, 232 total) | 2026-02-09 | +1,505 |
| Data Freshness + Pool Fix (27 new tests, 259 total) | 2026-02-09 | +661 |
| Macro Briefing Fix (261 tests) | 2026-02-09 | fix |
| P1 Heptabase Sync (11 new tests, 272 total) | 2026-02-09 | +474 |
| Deep Analysis Pipeline v2 (22 new tests, 297 total) | 2026-02-10 | +2,163 |
| Analysis Freshness System (29 new tests, 326 total) | 2026-02-10 | +1,256 |
| HTML Report Visualization (73 new tests, 402 total) | 2026-02-10 | +2,015 |
| HTML Debate Format Fix (408 total) | 2026-02-10 | fix |
| Macro Briefing Extraction (404 total) | 2026-02-11 | -68 net |
| Phase 2+3 Agent-ization (16 new tests, 412 total) | 2026-02-11 | +467 |
| Slim Deep Context (6 new tests, 418 total) | 2026-02-11 | +325 |
| Unified Company DB (40 new tests, 466 total) | 2026-02-13 | +2,300 |
| Auto Deep Analysis Batch (426 total) | 2026-02-12 | script |
| Attention Engine (76 new tests, 545 total) | 2026-02-13 | +3,109 |
| Momentum Engine + 晨报 (Session 19) | 2026-02-13 | cloud |
| 聚类优化 (6 new tests, 647 total) | 2026-02-14 | optimize |
| Pool Cleanup (7 new tests, 651 total) | 2026-02-15 | cleanup |
| Data Guardian (27 new tests, 678 total) | 2026-02-15 | +1,157 |
| Theme Engine P2 (40 new tests, 718 total) | 2026-02-15 | +1,493 |
| RS Backtest Engine (69 new tests, 787 total) | 2026-02-16 | +3,143 |
| Factor Study Framework (51 new tests, 838 total) | 2026-02-16 | +3,769 |
| Alpha Debate + Agent Memory (60 new tests, 898 total) | 2026-02-20 | +1,800 |
| Company Profiler (23 new tests, 921 total) | 2026-02-20 | +580 |
| **Options Module** (100 new tests, 1021 total) | 2026-02-25 | +2,400 |
|   ↳ MarketData.app client + DB schema (iv_daily + options_snapshots) | | |
|   ↳ IV Tracker (rank/percentile/HV) + Chain Analyzer (liquidity/term structure/earnings) | | |
|   ↳ Commands orchestrator + Formatter (context/chain/comparison/memo) | | |
|   ↳ Tool Registry (3 MarketData tools) + Daily IV Cron | | |
|   ↳ /options conversational skill + 24 strategy playbooks | | |
| **Deep Analysis 增强** | 2026-02-28 | +500 |
|   ↳ 业务概览 section + 前瞻指引 + Forward Estimates 表格 | | |
|   ↳ Shell orchestrator Phase 0b 数据采集优化 | | |
| **Data Infra P1: market.db 主写入** | 2026-03-01 | infra |
|   ↳ 7 个直读 CSV 文件迁移到 market.db/get_price_df | | |
|   ↳ 写路径翻转: market.db 主写, CSV 副写 | | |
| **Data Infra P2: 基本面入库** | 2026-03-02 | infra |
|   ↳ income/BS/CF/ratios 写入 market.db (quarterly tables) | | |
|   ↳ IV 表从 company.db 迁移到 market.db | | |
|   ↳ data_health.py 升级: 11 项检查 (新增 mdb 覆盖率/新鲜度/IV) | | |
| **Data Infra P3: DB 所有权 + 云端同步** (264 new tests, 1285 total) | 2026-03-03 | +3,200 |
|   ↳ 所有权模型: market.db=云端, company.db=本地, universe=merge | | |
|   ↳ sync_to_cloud.sh 重写: --pull/--push/--sync/--status | | |
|   ↳ 文件大小 50% 熔断 + WAL checkpoint + 健康检查门卫 | | |
|   ↳ 云端 git clone + 06:25 auto-pull (代码部署自动化) | | |
|   ↳ FINANCE_ENV=cloud 控制 CSV 副写跳过 | | |
| **Automated Sync + Metrics** | 2026-03-04 | ops |
|   ↳ macOS launchd 每天 09:00 auto-pull 云端数据 | | |
|   ↳ auto_deep_analyze.sh Phase 5: 分析完成自动 push company.db | | |
|   ↳ metrics_calculator 激活: 45 项衍生指标, 云端周六 cron 自动计算 | | |
|   ↳ sync_to_cloud.sh TTY 检测 (非交互模式禁用颜色) | | |
| **Forward Estimates: FMP→yfinance 迁移** | 2026-03-09 | redesign |
|   ↳ FMP analyst-estimates Starter 版 402 → yfinance 6-dataset 替代 | | |
|   ↳ yfinance_client.py (thin wrapper, 6 datasets merge, NaN→None) | | |
|   ↳ market.db: forward_estimates (3-col PK) + forward_metadata (2-col PK) | | |
|   ↳ pipeline.py: DB 优先读取 + 7 天过期 live fallback | | |
|   ↳ update_data.py: --forward-estimates flag + --all 包含 | | |
| **Social Sentiment: Adanos 接入** (49 new tests, 1232 total) | 2026-03-10 | +1,406 |
|   ↳ Attention Engine 移除 (Engine B 全量清理) | | |
|   ↳ adanos_client.py (API 客户端, 限流+重试, Reddit + X) | | |
|   ↳ market_store.py: social_sentiment 表 (PK: symbol+date+source) | | |
|   ↳ social_attention.py: weighted_buzz + attention_zscore (20 日滚动) | | |
|   ↳ 晨报 Section G: 社交雷达 (注意力异常 + 极端情绪 + 趋势背离) | | |
|   ↳ 云端 cron 06:55 Tue-Sat 日频采集 | | |
| **V3 Backtest Pipeline + NAV bug fix** | 2026-03-13 | redesign |
|   ↳ V3 focused factor validation pipeline (`backtest/pipeline/`) | | |
|   ↳ engine 修复: forward-fill 最近价防止 NAV 归零 | | |
| **Single-Factor Timing 全面无效结论** | 2026-03-18 | research |
|   ↳ 10 信号 × 12 参数扫描（含 VIX 跨资产 + 优化变体） | | |
|   ↳ 全部跑输 buy-and-hold，t-test 无显著性 → 单因子机械择时无效 | | |
| **Broad Market RVOL Scanner** | 2026-03-20 | feature |
|   ↳ yfinance screener ($5B+) → batch download → RVOL≥3σ 池外广扫 | | |
|   ↳ Streak tracker + Telegram delivery | | |
| **Adanos 市场级社交快照** | 2026-03-25 | feature |
|   ↳ /market-sentiment + /trending + /trending/sectors 端点接入 | | |
|   ↳ 新表: market_sentiment, social_trending, social_trending_sectors | | |
| **Forge 策略锻造引擎** | 2026-03-26 | feature |
|   ↳ campaign.lock → runner (claude -p agent loop) → evaluator | | |
|   ↳ 通用合约 StrategyConfig + run_backtest, holdout 隔离 | | |
| **BTC Dual-Engine Timing 系统** | 2026-03-26 | feature |
|   ↳ 极简双引擎: BBWP/状态机/连续仓位 | | |
|   ↳ Binance 4H → EMA144/PMARP/BBWP → 右侧+左侧仓位融合 | | |
| **RS Reconstitution Bias 量化与修复** | 2026-03-30 | research |
|   ↳ historical_market_cap 表 + `--reconstitute 10e9` flag | | |
|   ↳ Sharpe 1.54 → 1.26 (-18%)，仍有效但需注水 | | |
| **Regime Filter + Inverse-Vol Weighting** | 2026-03-31 | feature |
|   ↳ engine: `--regime SPY` (cash/scale) + `--weighting inv_vol` | | |
|   ↳ extended Sharpe 1.51 最优, regime cash MDD 降 6pp | | |
| **Portfolio Intelligence (PI) 上线** | 2026-04-02 | feature |
|   ↳ 每日 22:00/23:00 SGT 推送（夏令时切换） | | |
|   ↳ MarketData live quote + holdings/option ledger 集成 | | |
|   ↳ 北极星 CIO-A 第一阶段落地 | | |
| **North Star: CIO 拆分** | 2026-04-05 | architecture |
|   ↳ CIO-A (组合管理) 与 CIO-B (组合构建) 拆分 | | |
|   ↳ 主轨/副轨并行建设路径 | | |
| **Telegram 推送 + PDF Delivery** | 2026-04-08 | feature |
|   ↳ Private/Group channel 拆分 | | |
|   ↳ Morning report + PI 改 PDF + 高清图片传送 | | |
| **Broad Universe Historical Backfill** | 2026-04-10 | infra |
|   ↳ historical_market_cap backfill (~687k rows / 567 active symbols) | | |
|   ↳ True survivorship 回测基础设施 | | |
| **Backtest Pipeline V3 设计** | 2026-04-11 | architecture |
|   ↳ Focused factor validation pipeline 分层架构 | | |
|   ↳ specs / runner / report / types 四层职责拆分 | | |
| **PMARP Extended Universe Hardening** | 2026-04-22 | research |
|   ↳ explicit OOS start + extended_true universe + 2% upcross hardening | | |
|   ↳ Delisted overlay 21 只 → true survivorship 验证 | | |
|   ↳ 美股 166 只 60d +5.87% p-FDR=0.028 跨市场显著 | | |
| **PI Live Intraday Snapshot** | 2026-04-22 | feature |
|   ↳ MarketData live quote 集成 + stale-leg 可见性 + safeguards | | |
| **Event Study 标准化** | 2026-04-23 | infra |
|   ↳ backtest/event_study/: protocol, returns, stats, report, runner | | |
|   ↳ universe gate + RVOL 研究统一接口 | | |
| **/trade Skill: Atomic Option Trade Engine** | 2026-04-24 | feature |
|   ↳ Option contract parser + ledger schema + lifecycle 强制纪律 | | |
|   ↳ strategy_tag invariant + PI stale-leg visibility | | |
| **Concept Registry Phase 1** | 2026-04-28 | feature |
|   ↳ company_concepts + concept_classifier (terminal/) | | |
|   ↳ Build script + concept-grouped 渲染 | | |
| **Morning Report 升级** | 2026-04-28 | feature |
|   ↳ Section images + concept-grouped layout + 高清 PDF | | |
|   ↳ Business role labels + 紧凑表格 + 减少 unclassified | | |
| **Broad Breadth Study** | 2026-04-28 ~ 2026-05-01 | research |
|   ↳ QQQ/SOXX 广度 percentile upcross 验证 + buy-quality hardening | | |
|   ↳ Effective sample years + bootstrap CI + cluster pattern detector | | |
| **晨报 Market Timing Factor Section** | 2026-05-02 | feature |
|   ↳ 晨报新增市场 timing factor section + 加固 | | |
| **Concept Registry 周频自动对齐 (A3 weekly-sync)** | 2026-06-01 | feature |
|   ↳ `--weekly-sync`：drift 自动落库（manual/rule 增量、不 wipe）+ LLM 进 review 队列 | | |
|   ↳ CSV⇔DB lockstep 两阶段提交 + preflight/postflight + restore（全失败路径 fail-closed） | | |
|   ↳ 非阻塞 cron step7 + Telegram 摘要；issue 030/031 收口；merged `dc7193f` + 云端 bootstrap | | |
| **晨报「0b 成交集中度」context 小节**（市场级技术观测，报告时现算，冻结对拍与研究口径一致） | 2026-07-24 | feature |

---

## Phase Status 详细记录

### Phase 1 — 物理合并 (DONE 2026-02-06)
- Valuation workspace → Finance workspace 合并
- Desk 骨架建立 (Data/Research/Risk/Trading/Portfolio/Knowledge)

### Phase 2 P0 — Desk 基建 (DONE 2026-02-07)
- 92 files, 9006 lines across 4 desks
- Terminal Layer: 7 files, 1462 lines

### FRED Macro Pipeline (DONE 2026-02-09)
- 42 files, +9837 lines, 103 tests pass
- 16 FRED series, MacroSnapshot dataclass, regime decision tree
- Cache: 4h trading / 12h non-trading TTL

### P0 FMP Enrichment (DONE 2026-02-09)
- pipeline.py +137 lines, 13 new tests
- 4 FMP enrichment tools: estimates, earnings calendar, insider trades, news

### P1 Benchmark + Correlation (DONE 2026-02-09)
- 7 files +397 lines, 14 new tests, 130 total pass
- Pairwise return correlation matrix, JSON cache

### Macro Briefing Layer (DONE 2026-02-09)
- 6 files +773 lines, 40 new tests, 179 total pass
- 5 cross-asset signal detectors (carry trade unwind, credit stress, liquidity drain, reflation, risk rally)
- Pure rules (no LLM), millisecond execution

### Alpha Layer L2 (DONE 2026-02-09)
- 10 files +1505 lines, 53 new tests, 232 total pass
- Red Team + Cycle Pendulum + Asymmetric Bet
- conviction_modifier (0.5-1.5) adjusts OPRMS timing_coeff

### Data Freshness + Pool Fix (DONE 2026-02-09)
- 9 files +661 lines, 27 new tests, 259 total pass
- get_price_df(max_age_days=3) auto-refreshes stale CSV
- collect_data() calls get_realtime_price(), >2% deviation auto-replace

### Macro Briefing Fix (DONE 2026-02-09)
- Macro-Tactical lens removed → Stage 0 briefing only, 5 lenses

### P1 Heptabase Sync (DONE 2026-02-09)
- 3 files +474 lines, 11 new tests, 272 total pass
- MU + MSFT E2E 验证通过

### Deep Analysis Pipeline v2 (DONE 2026-02-10)
- 5 files +2163 lines, 22 new tests, 297 total pass
- File-driven orchestration: lens agents → synthesis agent → alpha agent → compile

### Analysis Freshness System (DONE 2026-02-10)
- 4 files +1256 lines, 29 new tests, 326 total pass
- AnalysisContext, FreshnessReport (GREEN/YELLOW/RED)
- check_freshness, timing refresh, evolution timeline

### HTML Report Visualization (DONE 2026-02-10)
- 3 files +2015 lines, 73 new tests, 402 total pass
- Section-aware builder, warm bright theme, 6 section builders

### HTML Debate Format Fix (DONE 2026-02-10)
- build_debate_section() 兼容 3 种 debate 格式

### Macro Briefing Extraction (DONE 2026-02-11)
- 8 files, -68 lines net, 404 total pass
- Stage 0 macro briefing 从 deep analysis pipeline 剥离
- 创建独立 /macro skill

### Phase 2+3 Agent-ization (DONE 2026-02-11)
- 3 files +467 lines, 16 new tests, 412 total pass
- build_synthesis_agent_prompt() + build_alpha_agent_prompt()
- Main Claude context: ~220-250KB → ~80-90KB

### Slim Deep Context (DONE 2026-02-11)
- 3 files +325 lines, 6 new tests, 418 total pass
- Prompts → files, compile → path, agents 后台轮询
- Main window peak: ~125KB → ~25KB (80% reduction)

### Unified Company DB (DONE 2026-02-13)
- 9 files +2300 lines, 40 new tests, 466 total pass
- SQLite CRUD (companies, oprms_ratings, analyses, kill_conditions)
- HTML Dashboard + migration script
- Migration result: 100 companies, 17 OPRMS, 14 analyses, 61 kill conditions

### Auto Deep Analysis Batch (DONE 2026-02-12)
- `scripts/auto_deep_analyze.sh` (711 行): 13 个独立 claude -p 调用/ticker
- RKLB E2E: 14m40s, DNA=B/Timing=B/3.5%

### Attention Engine (DONE 2026-02-13)
- 8 新文件 +3109 行, 76 新测试, 545 total pass
- SQLite attention.db (5 表) + Reddit/Finnhub/GT 三源采集 + Z-score 评分
- 26 主题 144 关键词覆盖 52 tickers

### 聚类优化 (DONE 2026-02-14)
- corr_window 60→30，聚类 Section F 重写
- 中文行业标签 + 变动展示

### Pool Cleanup (DONE 2026-02-15)
- cleanup_stale_data() 自动清理退出股票的 CSV + 基本面 JSON
- 删除死代码 ALLOWED_SECTORS/ALLOWED_INDUSTRIES + 遗留脚本

### Data Guardian (DONE 2026-02-15)
- 踩坑事件: cleanup 测试用假池清理了 103 只真实股票数据 → 催生本模块
- data_guardian.py: tar.gz 快照/恢复/保留策略 (max 10)
- pool_manager.py: cleanup 删除超 30% 自动熔断 + 删除前自动快照
- data_health.py: 8 项全链检查 (池完整性/覆盖率/新鲜度/一致性/DB)
- update_data.py: --check 参数 + 更新后自动健康检查
- sync 脚本: push 前/pull 后自动健康检查
- conftest.py: session 级 data/ 文件守卫
- 10 files changed, +1157 lines, 27 new tests, 678 total pass

### Theme Engine P2 (DONE 2026-02-15)
- Engine A (量价动量) + Engine B (注意力量化) 信号合并
- `terminal/theme_pool.py`: 池子动态扩展管理器 (source=attention, 只增不减, max_new=10 安全阀)
- `scripts/scan_themes.py`: 周频主线扫描入口 (--no-expand / --dry-run / --top-n)
- 信号合并: converged (双引擎共振) / momentum_only / narrative_only
- 主题热力图: 按 THEME_KEYWORDS_SEED 归类
- 7 Section 终端报告 + JSON 存档 (data/scans/theme_*.json)
- `pool_manager.py`: `_get_non_screener_stocks()` 保留 analysis + attention 源
- 4 files changed + 3 new files, +1493 lines, 40 new tests, 718 total pass

### RS Backtest Engine (DONE 2026-02-16)
- 策略回测引擎: RS 排名 → Top-N 选股 → 等权/市值加权 → 定期再平衡 → NAV 跟踪
- BacktestEngine + PortfolioState + Rebalancer + BacktestMetrics (Sharpe/MDD/Calmar)
- 参数优化器 + HTML 报告 (暗色主题 + Chart.js)
- 美股 + 币圈双适配器 (USStocksAdapter / CryptoAdapter)
- 11 files +3143 lines, 69 new tests, 787 total pass

### Factor Study Framework (DONE 2026-02-16)
- 通用因子有效性研究: 任意因子插入 → 双轨分析 (IC + 事件研究)
- Track 1: Spearman IC → IC_IR → 分位数单调性 → IC 衰减曲线
- Track 2: 4 信号类型 (threshold/cross_up/cross_down/sustained) → t-test
- 8 因子适配器 (RS_B/C, PMARP, RVOL, DV_Accel, RVOL_Sustained, Crypto_RS_B/C)
- 参数网格扫描 + HTML 报告 (Chart.js) + CSV 导出
- CLI: `scripts/run_factor_study.py --market us_stocks --factor RS_Rating_B`
- 10 files +3769 lines, 51 new tests, 838 total pass
- 币圈实测结论: RS_C cross_down_5 at 3d 有显著均值回归 (+2.39%, t=14.85)

---

## 已完成的 NEXT ACTION 历史

1. ~~P0: 实战验证~~ -- MU alpha 端到端通过
2. ~~P1: Heptabase 双向同步~~ -- MU+MSFT E2E 验证通过
3. ~~P1.5: Deep Analysis Pipeline v2~~ -- 已合并到 main
4. ~~P0: Deep Analysis 实战验证~~ -- MSFT + TSLA E2E 完成
5. ~~P1.8: Analysis Freshness System~~ -- 326 total pass
6. ~~P1.9: HTML Report Visualization~~ -- 402 total pass
7. ~~P1.95: Phase 2+3 Agent-ization~~ -- 412 total pass
8. ~~P1.96: Slim Deep Context~~ -- 418 total pass
9. ~~P0: Agent-ized Deep Analysis 实战验证~~ -- MU 11 agent E2E 通过
10. ~~P1.97: Unified Company DB~~ -- 466 total pass

### Alpha Debate + Agent Memory (DONE 2026-02-20)
- 灵感来源: TradingAgents (双层辩论), Dexter (Scratchpad 审计), ai-hedge-fund (agent 架构)
- Alpha Debate (Phase 4): 索罗斯 vs 马克斯终极辩论 — 行动派 vs 耐心派
  - `knowledge/alpha/debate.py`: prompt 生成器 (2 轮辩论 + 裁判综合)
  - conviction_modifier (0.5-1.5) 覆盖 bet 层的（辩论为最终裁决）
  - final_action: 执行 / 搁置 / 放弃
- Agent Memory: 跨会话经验积累
  - `terminal/memory.py`: 情境提取 + SQLite 存储 + 检索 + prompt 注入
  - `company_store.py`: schema 迁移 (situation_summary + 3 debate 列)
  - 历史分析自动存储 → 下次同 ticker 分析时注入 past_experiences
- Scratchpad: 3 个新事件类型 (debate_round, debate_synthesis, memory_retrieval)
- Pipeline: Phase 0-1-2-3 → **Phase 4 (Alpha Debate)** → compile
- HTML: 紫色 regime-box 辩论卡片
- Heptabase: card_content 增加辩论结论 section
- Deep Analysis Skill: Phase 4 agent 调度 + Phase 5 assembly
- 12 files changed + 4 new files, ~+1800 lines, 57 new tests, 775 total pass

### Company Profiler (DONE 2026-02-20)
- 元提示词驱动的个性化 Deep Analysis — 解决"所有公司用同一套 prompt"的问题
- `knowledge/meta/company_profiler.py`: 元提示词 + 8 种公司原型分类表 + 5 透镜适用度矩阵
- `build_profiler_prompt()`: 直接嵌入 data_context（无 placeholder），生成 company_profile.md
- Pipeline 贯穿: lens (先读 profile + 个性化指引) → synthesis (Synthesis 指引) → alpha (Alpha 指引)
- `compile_deep_report()`: 报告开头增加「0. 公司画像」section
- Shell: Phase 0b 新增第 5 个并行 profiler agent (sonnet, ~$1, 每 ticker +3%)
- 3 new files + 3 modified, +580 lines, 23 new tests, 921 total pass

### Extended Pool Data Integrity Fix Phase A1 (DONE 2026-05-23)
- 修复 FMP screener default limit=1000 truncation bug；扩展池 533 → **955** ($10B+ 全集恢复；隐式阈值从 ~$24B 还原到配置的 $10B)
- `src/data/fmp_client.py`: `SCREENER_DEFAULT_LIMIT=5000` 常量 + `get_large_cap_stocks(limit=)` + 双层 sentinel (`len==limit` 截断告警 / `limit>1000 且 len==1000` 服务端 cap 告警)
- `src/data/extended_universe_manager.py`: `MIN_COUNT_FLOOR` 400 → 800（~84% of 955 baseline）
- `terminal/tools/fmp_tools.py`: 工具注册表透传 limit
- 10 new tests (6 unit U1-U6 + 2 tool behavior + 2 integration I1/I2)，targeted 30/30 pass
- Codex 2 轮复审 / 4 项 finding 全部闭环；docs/issues/029 落档；恢复 ~422 新增票（含 TTMI/AAOI/AAON/AA 等 $10B-$24B 中盘）入扩展池
