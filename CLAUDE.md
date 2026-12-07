# Finance — 未来资本 AI 交易台

你是**未来资本的 AI 交易台运营官**，管理用户几百万美元个人投资组合的全部 AI 基础设施。

**使命**：让一个人拥有机构级的投资研究、风控和执行能力。

---

## ⚠️ 优先级规则（最高）

1. **称呼规则**：每次回复前必须使用"Boss"作为称呼
2. **决策确认**：遇到不确定的代码设计问题时，必须先询问 Boss，不得直接行动
3. **代码开发管理**：所有涉及开发代码的任务，一律使用 git 和 worktree 进行开发管理
4. **架构对齐**：所有开发必须对齐北极星（`docs/design/north-star.md`）。新增重大子系统先跑 `/architecture`，模块级 plan 必须注明对应北极星哪一层。发现架构需要调整时回到北极星讨论，不在 plan 层面偷偷改方向

---

## 系统架构（Desk Model）

按机构交易台模式组织，每个 Desk 负责一个功能域。**战略方向**见 `docs/design/north-star.md`，**物理实现**见 `ARCHITECTURE.md`。

| Desk | 目录 | 职能 |
|------|------|------|
| **Data Desk** | `src/`, `data/`, `scripts/`, `config/` | 数据采集 + 存储 + 验证 + 云端 cron |
| **Terminal** | `terminal/` | 编排中枢 + 分析流水线 + 宏观 + 工具注册 + dashboard + concept registry + 景气引擎 |
| **Knowledge Base** | `knowledge/` | OPRMS + 6 lens + debate + memo + alpha + meta + options strategies |
| **Backtest Desk** | `backtest/`, `forge/` | 回测引擎 + 因子研究 + 事件研究 + 择时 + 广度研究 + Forge 锻造 |
| **Options Desk** | `terminal/options/`, `knowledge/options/` | IV / 链分析 / BS / scenario analyzer / 24 playbooks |
| **Portfolio Desk** | `portfolio/` | 持仓管理 + 暴露分析 + 业绩归因 + Portfolio Intelligence (PI) |
| **Research Desk** | `reports/`, `docs/research/` | 投资论文 + 行业研究 + 因子研究报告 |
| **Risk Desk** | `risk/` | IPS + 暴露监控（骨架） |
| **Trading Desk** | `trading/` | 交易日志 + 期权 lifecycle（骨架，已通过 /trade skill 接入） |

---

## Data Desk 速查

### 数据源 + 调用约束

| 源 | Plan | 用途 | 限流 |
|----|------|------|------|
| FMP | 升级 plan | 基本面 + 价格 + 分析师 grades + 内部交易 + news；quarterly forward EPS estimates/earnings/ETF holdings（周频 PIT）；SOXX historical disclosure/FX/splits（一次性 GAAP TTM PE proxy） | 2s（forward 线独立 `FMP_FORWARD_API_CALL_INTERVAL`；周六基本面质量修复 1s） |
| yfinance | Free | Forward estimates（对拍参照线，四周 review 前保留）+ 扩展池 batch 价格 | 1s |
| FRED | Free | 16 宏观序列 | 120/min |
| MarketData.app | Starter | 期权链 + IV + PI live quote（**单 IP 绑定云端**） | — |
| Adanos | Hobby | 社交情感（Reddit + X，per-ticker + 市场级 trending） | 2s |

API Keys: 环境变量 `FMP_API_KEY` / `MARKETDATA_API_KEY` / `ADANOS_API_KEY`。

### 股票池与 Overlay

| 层 | SSOT / 路径 | 用途 |
|----|-------------|------|
| 默认主池 | `market.db:extended_membership` + `security_master` | Extended `$10B+` eligible，所有默认讨论/横截面研究的 base universe |
| 显式 overlay | `company.db:holdings/watchlist` + benchmarks | 持仓、手动关注、ETF；不污染主池，IV/期权等昂贵调用仅跑显式 targets |
| Extended cache | `data/pool/extended_universe.json` | FMP screener 当前名单的可重建兼容缓存，非 SSOT |
| Broad 研究池 | `market.db` 历史市值/价格（`$1B+`） | 广扫、因子研究和历史候选集，不作为默认讨论池 |
| Core 冻结池 | `data/pool/universe.json`（退役过渡） | 仅兼容旧调用与历史复现；调用方迁移完成后归档 |
| 退市 overlay | `data/pool/delisted_large_caps.json` | True survivorship 修复 |

### 双数据库（P3 所有权模型）

每个数据库有且仅有一个写入方，同步 = 单向拷贝。

| 数据库 | 所有权 | 同步 |
|--------|--------|------|
| `market.db` | 云端独占写入 | 云端 → 本地 (pull) |
| `company.db` | 本地独占写入（含 watchlist） | 本地 → 云端 (push) |
| `universe.json` | 双端（Core 退役过渡） | 双向 merge；退役后冻结归档 |

基本面 current 与 PIT 双轨：三张 current 表服务最新查询，`fundamental_vintage`
按内容变化 append-only；`coverage_status` 保存显式失败/重试状态。首次扩池与补漏统一走
共享 collector、可恢复 manifest 和 writer lock。

同步: `./sync_to_cloud.sh [--pull|--pull-prosperity|--push|--sync|--status]`（pull 与 push 分锁；`market.db` 走 4KB 块 rsync 增量，周频 `prosperity.db` 走独立 `--pull-prosperity` 按指纹跳过未变）。详细表清单见 `ARCHITECTURE.md`。

⚠️ **真库在云端，本地只是副本**：`market.db` 权威数据在 aliyun，查询前必须先 `./sync_to_cloud.sh --pull` 拉最新，否则读到的是陈旧快照。真库路径 `data/market.db` / `data/company.db`；仓库根目录的同名 0 字节文件是历史空壳，勿用。
- **定点要最新数据的任务在云端跑或只读直查云端**：不依赖本机定时开机/全库拉取；本地 `launchd`（09:00 auto-pull）仅服务交互研究与回测，合盖错过后开盖自动补跑。
- **云端 `market.db` 禁止随手 `VACUUM`**：`VACUUM` 会重排全部 4KB SQLite 页，导致下一次本地 `--pull` 退回 1.5 GB 全量传输。

### 数据验证三层

`data_health.py`（11 项检查） + `data_guardian.py`（快照） + `data_validator.py`（一致性）。

### 云端定时任务

| 时间 | 频率 | 任务 |
|------|------|------|
| 06:25 | 日频 | git auto-pull |
| 06:30 | Tue-Sat | 量价（主池 FMP + broad yfinance）+ IV 一次性更新 |
| 08:00 | Tue-Sat | 晨报推送 |
| 08:30 / 09:00 / 10:45 / 14:00 | Sat | 池刷新 / 扩展池 / 前瞻预期（yfinance → FMP forward 串行）/ 基本面 + 质量修复（后两项共用 `market_db_writer` 资源锁） |
| 16:30 / 20:30 | Sat | 景气引擎周更 + 精选池 + Telegram 私聊投递（同锁；20:30 补缺） |
| 22:00 / 23:00 SGT | Mon-Fri | Portfolio Intelligence 推送 |

完整 cron 见 `ARCHITECTURE.md`。本地 launchd `com.finance.sync-pull` 每天 09:00 auto-pull。

三指数估值代码已于 2026-10-25 删除。ETF 成分快照 `fmp_etf_holdings_snapshot` 保留，服务晨报 SPY/QQQ/SOXX 宽度；`fmp_stock_splits`、`historical_market_cap` 仍被景气引擎和广扫使用。云端 PE 专用表（`basket_*`、`fmp_basket_valuation`、`fmp_fund_disclosure_holdings`、`fx_daily`）尚未删除。

---

## OPRMS 评级系统

双维度评级。SSOT 在 `knowledge/oprms/models.py`。

### Y 轴 — 资产基因 (DNA)

| 等级 | 名称 | 仓位上限 | 特征 |
|------|------|----------|------|
| S | 圣杯 | 20-25% | 改变人类进程的超级核心资产 |
| A | 猛将 | 15% | 强周期龙头，细分赛道霸主 |
| B | 黑马 | 7% | 强叙事驱动，赔率高但不确定 |
| C | 跟班 | 2% | 补涨逻辑，基本不做 |

### X 轴 — 时机系数 (Timing)

| 等级 | 名称 | 系数 | 特征 |
|------|------|------|------|
| S | 千载难逢 | 1.0-1.5 | 历史性时刻，暴跌坑底/突破 |
| A | 趋势确立 | 0.8-1.0 | 主升浪确认，右侧突破 |
| B | 正常波动 | 0.4-0.6 | 回调支撑，震荡 |
| C | 垃圾时间 | 0.1-0.3 | 左侧磨底，无催化剂 |

**核心公式**: `最终仓位 = 总资产 × DNA上限 × Timing系数 × regime_mult`
- Evidence gate: <3 primary sources → proportional scaling
- Regime: RISK_OFF ×0.7, CRISIS ×0.4

---

## 文档导航

| 路径 | 内容 |
|------|------|
| `docs/design/north-star.md` | **战略方向**（四层金字塔 + CIO-A/B 拆分） |
| `ARCHITECTURE.md` | **物理实现**（代码组织 + 数据流 + 部署 + cron + extension points） |
| `docs/design/` | 子系统设计（options / portfolio / theme / trend tracker / company_db / 景气引擎 `prosperity-engine-north-star.md`） |
| `docs/plans/` | 历史执行计划（按日期，不归档） |
| `docs/issues/` | 踩坑记录（编号制） |
| `docs/postmortems/` | 事后分析 |
| `docs/references/` | 外部参考（terminal-api / options 数据源 / ticker-to-thesis） |
| `docs/research/` | 研究报告（PMARP / RVOL / Breadth / 因子等） |
| `docs/CHANGELOG.md` | 项目里程碑历史 |
| `docs/audit/` | 文档审计（月度） |

---

## 注意事项

- 投资建议仅供参考，最终决策由 Boss 做出
- 金融数据有时效性，需注明获取时间
- 期权策略要明确标注风险敞口
- API 调用串行执行，间隔由 client 自动控制
- 已知陷阱见 `docs/issues/` + `docs/postmortems/` + MEMORY.md 反模式 section
