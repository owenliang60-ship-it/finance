# 景气数据清洗、SEC 二次对账与复核校准闭环 Implementation Plan

**Goal:** 用通用确定性规则自动洗净供应商同季 EPS 残留、拆股口径混杂与近日期重述拒写通病；对每周入选候选股（精选池 ∪ 上周动量持仓，约 35–45 只）自动做 SEC EDGAR 三态交叉对账（`verified / mismatch / unverified`）并产出待确认复核工单；用 `disclosed_at <= as_of` 无前视时间规则重刷 `2026-12-12` 干净基线（`APP, AMGN`）并与 `2026-12-19` 无缝续接。

**North Star / Spec:** 对齐 `docs/design/north-star.md` 第一层数据层（严格 PIT / 近似 PIT 边界、六态覆盖语义、外部请求仅跑候选不盲扫全池 877 只）。

**Architecture & Tradeoffs（Fable 77 轮规划 × Codex `gpt-6.3-astra` 落稿前减法审校收口）:**
1. **分支基线**：以 `main` 合入已过审的 `feat/prosperity-mom2-hardening @ 04a86d5e` 为起点，新建隔离 worktree 分支 `feat/prosperity-data-verification`，吸收 `codex/prosperity-quality-20261212 @ 05944eb6` 的有效组件（采集隔离、费用跳变与公告滞后检测、季度/年度预测拆股隔离、红牌渲染），剔除其全部单股硬编码与全局 `VALID_FROM`。
2. **两项关键减法（经 Codex 审校砍掉）**：
   - **砍掉常驻人工补录脚本 `scripts/admit_reviewed_quarter.py`**：打通 `ASML` 类零 CIK 继承 + 近日期重述归档替换后，常规采集自动接管新季入库，无需维护第二套生产三表写入工具，同时彻底消除与 `Wave 2` 删除 `scripts/apply_isolated_date_repair.py` 的语义冲突。
   - **砍掉 `prosperity_run.py` 的 `rebase=True` 时间豁免开关**：自 `2026-12-14`（周一）起，`this_saturday()` 自然推进至 `2026-12-19`，`2026-12-12` 已满足原 `>= 7` 天回放间隔；改为通过 `publication` 表显式登记“已批准发布的回放基线周榜”，使池、动量、晨报、网页、投递、体检统一认读。
3. **机制准入检验（「删掉它会怎样」）**：
   - `C1 撤回行归并 + C2 错配季重配`：删掉则 25 只冲突股永久卡住（21 只真实丢失 SUE，含 `SNDK`、`BRK-B`、`BNY`）。
   - `拆股陈旧行隔离 + 拆股事件触发 100 行深刷`：删掉则 `SITM` 继续静默算出错值 `SUE=4.57` 或拆股股永久缺 SUE。
   - `唯一非零 CIK 继承 + 近日期（<=20d）重述归档替换（含同季成本突变守卫）`：删掉则 `ASML` 每季永远拒写。
   - `校准账本 disclosed_at + 晚采集披露证据注入`：删掉则重刷 `12-12` 时校准失效或被 `packet_leaks` 拒绝落库。
   - `候选股 SEC CompanyFacts 三态对账 + 复核工单 CLI`：删掉则 `MRNA` 类跨期科目错位只能靠人工翻 SEC 10-Q 发现。
4. **明确不做**：不改 F2 10 因子公式/权重/降级门槛与 `mom2` 状态机；不改 `fmp_earnings` 表结构；不建 SEC 数据库表；`prosperity_reconcile.json`（口径豁免与人工核验背书）不进 `CODE_VERSION_SOURCES`，避免每次确认工单都重跑 21 季冻结链。

**Tech Stack & Constraints:**
- Python 3.10 兼容（阿里云 `Python 3.10.12` + `OpenSSL 3.0.2` 已实测直连 `data.sec.gov` HTTP 200；本机 `.venv` `Python 3.13.1`）。
- 影响评分输入的代码与 `config/prosperity_calibrations.json` 必须列入 `terminal/prosperity/version.py:CODE_VERSION_SOURCES`。
- `scripts/lint_repo_invariants.py`（含 `Wave 2` 新增 `L-15..L-18`：`src/` 禁引 `scripts/`、禁裸写 `daily_price` SQL 等）必须 `0 violations`。
- 生产 `market.db` 写入必须持 `market_db_writer` 锁；所有单测只读或使用临时 SQLite。

---

## 架构与数据流简图

```mermaid
flowchart LR
  V["供应商 FMP"] --> W["采集写入守卫<br/>唯一CIK继承 · 近日期重述+成本守卫"]
  W -->|"拒收"| Q["statement-quarantine/<br/>失败批次留证"]
  W --> DB[("market.db<br/>当前表 + vintage + archive")]
  DB --> C["读取端确定性清洗<br/>可见截点过滤 → C1/C2 → 拆股陈旧行隔离"]
  L["prosperity_calibrations.json<br/>disclosed_at <= as_of (进 version hash)"] --> C
  C --> S["F2 计分入池 & mom2 选股<br/>(公式与门槛零改动)"]
  S --> R["候选股 SEC 对账 (池 ∪ 上周持仓)<br/>verified / mismatch / unverified"]
  R --> D["网页 (--reconcile) & Telegram<br/>显式红牌告警 (不改分数/评级)"]
  R --> T["review-YYYYMMDD.{json,md}<br/>待复核工单 + 候选账本条目"]
  Q --> T
  T -->|"AI 核对原文 → Boss 一键确认"| L
```

---

## 不变量与故障边界

| 状态合并 / 对账点 | 真值源 | 合并与校准规则 | 时间轴防前视不变量 | Fail-Closed 方向 |
|---|---|---|---|---|
| **同季 EPS 清洗 (C1/C2)** | 供应商有效刷新批次 | 先按 `announce_date <= as_of` 过滤可见序列，再按覆盖该冲突日期的有效批次做 C1（`<=45d` 撤回旧行归并，保留最早公告日）与 C2（`>45d` 按利润表季末重配未占用季） | 严禁把 `announce_date > as_of` 的未来公告提前混入可见序列（防 `MUFG` 式提前泄露）；整批可见公告行定区间（保 `FER`） | 判不清的（如供应商同批返回双行）保持冲突置空 |
| **拆股 EPS 口径** | `split_events` + `last_updated` | 读取端：拆前公告、`last_updated < split_date`、同股已有拆后刷新行且未带 `eps_split_rescaled` 的季度置空标 `eps_split_unconfirmed`；写入端：先刷拆股表，对近期合格拆股且仍有陈旧行的股票走 100 行深刷（复用 `backfill_street_eps` 财季映射保护） | 与既有拆股诊断一致 | 读取端只隔离置空、绝不按时间戳盲目除比例 |
| **季度/年度预测拆股** | `fmp_estimates` | 仅当存在合格 `split_events` 时分开对 `Q` 与 `FY` 执行 `on_latest_basis`；无拆股事件时走原合并路径（保持 `ARXS/BMRN` 缺失原因 100% 守恒） | 仅使用 `<= cutoff` 快照 | 单侧口径歧义不跨侧污染 |
| **报表写入与重述归档** | 库内已确立单一身份 | ① 零 CIK 继承要求重叠季 `>=4`、同币种、`<=20d` 且库内历史指向**唯一非零 CIK** 并与 `security_master` 不冲突（先于日期修正执行）；② 同 `(fiscal_year, period)`、同 CIK、同币种、`<=20d` 视为近日期重述，**先过同财季成本突变 `>=8%` 守卫**，通过后以 `near_date_alias_restated`（保留 `keep_date`）归档旧行并替换；`config.py` 与 `MarketStore` 共用同一份 `DATE_REMOVING_REPAIRS` | `fundamental_vintage` 只追加；两个读取器在归档前后对历史时点返回无重复季度 | 成本突变、跨年标签偏移（`SONY/NTSK`）、多 CIK 或未来季末整批拒收并落隔离文件 |
| **校准账本与晚采集披露** | `prosperity_calibrations.json` | `kind="statement"`：原字段组精确匹配才替换；已等于新值不动；否则标 `review_changed`。`kind="disclosure"`：在 `visible_statements()` 正常筛选后、`build_quarters()` 前注入已核验三表计分字段（按表核对库内原值），`available_on = disclosed_at`，不写未来 `observed_on`（标证据来源，保持 `packet_leaks()` 原样严格拦截其余 876 只股） | 仅当 `disclosed_at <= as_of` 生效；`reviewed_at` 不参与计分判断 | 缺证据字段保持不可用，原值失配拒绝改写并告警 |
| **已批准回放基线发布** | `prosperity.db:publication` | 普通冻结链回放仍不写 `publication`；仅显式批准的基线重刷写入 `publication`（保留真实 `meta.mode='replay'`，不伪造 `live`），下游消费者统一认 `mode == 'live' or is_published_baseline` | 截点必须已过（`>=7` 天正常回放） | 未发布 replay 周榜一律被生产消费者拒读 |
| **SEC 二次对账** | SEC `CompanyFacts` | 核对当期与上年同季营收、成本、经营现金流、资本开支（同币种、容差 `0.5%`，Q4 用全年减前三季推导，现金流累计相减）；必要字段缺失不得汇总为 `verified`，已有明确偏差保留 `mismatch` | 只取 `filed <= as_of` 的披露事实 | 缺 `SEC_USER_AGENT`、超时（单只 10s / 总预算 120s）、403、缺标签一律标 `unverified`，绝不阻塞投递 |

### 故障模型（三档划界）
1. **必须自动处理的单故障**：SEC 接口超时/403/未配 `SEC_USER_AGENT`/外资无季度 XBRL 标签 → 自动降级 `unverified`，周榜、池与动量照常投递；供应商改公告日撤回旧行 → C1 自动归并；ASML 类唯一 CIK 清零与 `<=20d` 重述（无成本突变） → 自动继承归档入库；近期合格拆股存在陈旧 EPS 行 → 周更自动触发 100 行深刷。
2. **只告警/隔离、不自愈的故障**：同营收下销售成本清零或跳变 `>=8%`、`SONY/NTSK` 财年标签整体偏移、`BNY` 同日双行/未来季末、`SPOT` 单表币种翻转、深刷失败（靠读取端 `eps_split_unconfirmed` 置空兜底） → 采集拒收落 `statement-quarantine/`，发榜显式挂红牌并产出待复核工单。
3. **明确不支持的拓扑**：全池 877 只实时外部对账；无季度标准字段的外资股自动免核通过（走工单一次确认后按 before-image 精确匹配缓存）；并发多写者同时写 `market.db`。

---

## 可证伪验收标准

1. **同季 EPS 冲突消解**：`2026-12-12` 被 `eps_conflicting_quarter` 拦截的股票从 `62` 降至 `<=37`（解除 `25` 只冲突，其中 `21` 只实际算出 SUE 数值，`AMRZ/HLN/SNDK/QNT` 4 只转入样本或同比不足）；单独启用 Task 1 时其余 `815` 只 `eps_sue` 原始值与 `main` 逐一相等（0 副作用）。
2. **零单股硬编码**：`SNDK` `2026-07-03` 季取值 `4.91`、公告日 `2026-08-05`，季度预测修正恢复（`NTM=30.7803`, `rev=2.5982`），且业务源码中无 `"SNDK"` 专用分支。
3. **拆股混合污染止血与守恒**：`SITM` `eps_sue` 不再等于错值 `4.5655`（深刷前为缺失且原因 `eps_split_unconfirmed`，深刷后窗口内无陈旧行）；`APH`、`MNST` 的 `eps_sue` 及无拆股股（含 `ARXS`、`BMRN`）的 `NTM` 值与缺失原因与 `main` 100% 一致。
4. **ASML 自动入库与护栏不退化**：用 `2026-12-13` ASML 真实供应商返回夹具测试，三表写入通过、新增 `2026-09-27` 季、CIK 保持 `0000937966`，且 `MarketStore.known_as_of` 与景气 `loader` 两个读取器在归档前后均不出现双季重复；同一护栏下 `SONY`、`NTSK`、`BNY` 及同营收成本突变 `>=8%` 的近日期重述仍被拒收并落隔离文件。
5. **时间轴防前视与 `packet_leaks` 严格性**：`EXPD` 校准条目（`disclosed_at=2026-11-03`）在 `as_of=2026-11-02` 不生效、`2026-11-03` 生效；晚采集 `ASML` Q3（`disclosed_at=2026-10-14`）在 `as_of=2026-12-12` 通过 `packet_leaks()` 正常落库，而在 `2026-10-13` 不可见；代码中无全局 `VALID_FROM`。
6. **SEC 三态对账与端到端红牌传递**：候选股三态覆盖率 `100%`（缺字段绝不冒充 `verified`）；校准前 `MRNA 2025-09-30` 检出 `mismatch`（`10.08亿` vs SEC `2.07亿`），`ASML/TSM` 为 `unverified`；网页 CLI `--reconcile` 渲染出的 HTML 与 Telegram `pool_text` 均可见红牌，且增删红牌前后所有股票 `score / rank / grade / status` 零变化；断网或未配 `SEC_USER_AGENT` 时全部降级 `unverified` 且投递成功。
7. **12-12 干净基线重刷与全消费者打通**：重刷并显式发布后的 `2026-12-12` 周榜（保留真实 `meta.mode='replay'` + `publication` 批准基线标记）通过精选池生成（`MRNA` 移出、`ASML` 入池前排）、动量 2 号生成（仅 `APP, AMGN`）、晨报 `0d` 读取、网页生成及 `2026-12-19` 续接演练（`weeks=2`，上周持仓 `{APP:1, AMGN:1}`，池变动相对新 `pool_members` 计算）。
8. **仓库护栏与指纹唯一性**：Python 3.10 AST 全过；`scripts/lint_repo_invariants.py`（含 `L-15..L-18`）输出 `0 violations`；全仓旧指纹 `259bbae18813efc7` 与 `3b072a4ee9ec390f` 有效断言全部同步为唯一新 `code_version`。

---

## 任务拆解（Tasks 1–9）

### Task 1: 同季 EPS 冲突确定性清洗（C1 撤回行 + C2 错配季）
- **Files:** Modify `src/data/prosperity_quality.py`, `terminal/prosperity/street_eps.py`, `terminal/prosperity/packet.py`; Test `tests/test_prosperity_quality.py`
- **Contract:** `clean_earnings_rows(rows: list[dict], statement_dates: list[str], *, as_of: str) -> tuple[list[dict], list[dict]]`。先按 `announce_date <= as_of` 截取可见公告行（完整序列仅保留给拆股诊断），按覆盖冲突日期的有效刷新批次执行 C1（`<=45d` 归并撤回旧行、保留最早公告日）与 C2（`>45d` 重配未占用的利润表季末），不修改入参。
- **TDD Steps:**
  1. 写失败测试断言：`SNDK` 双行（39.25/4.91）归并为 `4.91` 且公告日 `2026-08-05`；`BNY` 错配行重配 `2026-03-31`；`MUFG` 在 `as_of=2025-07-15` 不提前看到 `08-04` 的 `0.32`；连续 100 行深刷后再 8 行常刷不退化；`INFY` 同批双行保持冲突 → 运行确认 FAIL。
  2. 实现最小纯函数并接入 `street_eps.py` / `packet.py` → 运行确认 PASS 并做 commit。

### Task 2: 拆股陈旧行读取隔离与写入端前置深刷
- **Files:** Modify `terminal/prosperity/street_eps.py`, `scripts/run_forward_data.sh`, `scripts/update_fmp_forward.py`; Test `tests/test_prosperity_street_eps.py`, `tests/test_update_fmp_forward.py`
- **Contract:** 读取端将拆前公告、`last_updated < split_date`、同股已有拆后刷新行且未获比例确认缩放的季度置空并标 `eps_split_unconfirmed`；写入端调整 `run_forward_data.sh` 使拆股刷新先于 earnings 刷新，在 `update_fmp_forward.py` 对近期合格拆股且存在陈旧行的股票调用 `limit=100` 深刷（复用 `backfill_street_eps.py` 财季映射保护）。
- **TDD Steps:**
  1. 写失败测试断言：`SITM` 真实 18 行夹具窗口内 9 季被置空且 `eps_sue is None`（原因 `eps_split_unconfirmed`）；`APH/MNST` 结果不变；近期合格拆股且含陈旧行时 `update_fmp_forward` 触发 `limit=100` 且不破坏既有 `fiscal_date` → 运行确认 FAIL。
  2. 实现并运行测试确认 PASS → commit。

### Task 3: 有拆股事件时分开校验季度与年度盈利预测
- **Files:** Modify `terminal/prosperity/consensus.py`; Test `tests/test_prosperity_consensus.py`
- **Contract:** 在 `build_consensus()` 中，当 `events = split_events(...)` 非空时，分别对 `period_type == 'Q'` 与 `'FY'` 调用 `on_latest_basis`（季度修正不受年度异常污染，季度 NTM 缺失时允许合格年度回退）；`events` 为空时完全走原路径。
- **TDD Steps:**
  1. 写失败测试断言：`SNDK` `FY2030` 10.71x 异常下近四季 `Q` 快照保留且修正可算；无拆股事件输入（含 `ARXS/BMRN` 边界夹具）输出及 `missing_reason` 与原路径完全相等 → 运行确认 FAIL。
  2. 实现并运行确认 PASS → commit。

### Task 4: 采集身份继承、近日期重述双端归档同步与隔离留证
- **Files:** Modify `src/data/fiscal_repair.py`, `src/data/fundamental_collector.py`, `src/data/statement_review.py`, `src/data/market_store.py`, `terminal/prosperity/config.py`; Delete `scripts/admit_reviewed_quarter.py`; Test `tests/test_fiscal_repair.py`, `tests/test_statement_review.py`, `tests/test_market_store_pit.py`
- **Contract:**
  - `carry_established_cik(store, symbol, table, rows)`：零 CIK 且重叠季 `>=4`、全同币种、`<=20d`、库内重叠历史指向唯一非零 CIK 且与 `security_master` 不冲突时先继承 CIK。
  - 近日期重述（同财季键、同 CIK、同币种、`<=20d`）：先执行同财季成本突变 `>=8%` 守卫，通过后以 `near_date_alias_restated`（记录 `keep_date` 与变动列）归档删除旧日期行；`MarketStore` 与 `terminal/prosperity/config.py` 共用同一份 `DATE_REMOVING_REPAIRS`；`REVIEWED_STATEMENT_DATES` 补 `ASML 2026-09-30 -> 2026-09-27`；季末晚于观察日整批拒收；失败批次写入 `statement-quarantine/`。
- **TDD Steps:**
  1. 写失败测试断言：`ASML` 12-13 真实三表返回写入成功、CIK 保持 `0000937966`、`MarketStore.known_as_of` 与 `loader` 均无双季重复；借重述改期 2 天但同营收成本突变 `>=8%` 被拒收；多非零 CIK 股票拒绝盲继承；`SONY/NTSK/BNY` 拒收并生成隔离文件 → 运行确认 FAIL。
  2. 实现、删除 `admit_reviewed_quarter.py` 并运行确认 PASS → commit。

### Task 5: `disclosed_at` 校准账本与晚采集披露证据无泄漏注入
- **Files:** Create `config/prosperity_calibrations.json`; Delete `config/prosperity_reviewed_costs.json`; Modify `terminal/prosperity/calibration.py`, `terminal/prosperity/statements.py`, `terminal/prosperity/packet.py`, `terminal/prosperity/version.py`; Test `tests/test_prosperity_calibration.py`
- **Contract:**
  - 账本条目含 `id, kind ("statement" | "disclosure"), symbol, cik, currency, table, fiscal_date, before, after, disclosed_at, source, reviewed_at`（`MRNA 2025-09-30` 使用 2025 首次披露源或对应核准源，支持 SEC 链接与公司官方 IR 链接）。
  - `disclosed_at <= as_of` 时生效；`kind="disclosure"` 在 `visible_statements()` 筛选后按表核对 `before` 并注入已审核三表计分字段，`available_on = disclosed_at`，不设未来 `observed_on`，不放宽 `packet_leaks()`。
- **TDD Steps:**
  1. 写失败测试断言：`EXPD` 在 `2026-11-02` 不生效、`11-03` 生效；晚采集 `ASML 2026-09-27`（`observed_at=2026-12-14`, `disclosed_at=2026-10-14`）在 `as_of=2026-12-12` 通过 `packet_leaks()` 正常建包落库，而在 `2026-10-13` 不可见；未触及股票 10 因子完全守恒 → 运行确认 FAIL。
  2. 实现并迁移全部已核实条目（8 条成本 + MRNA 两季营收 + APP/ASML 现金流 + ASML 季末与 Q3 披露证据） → 运行确认 PASS → commit。

### Task 6: SEC CompanyFacts 候选股三态对账模块
- **Files:** Create `src/data/sec_reconcile.py`, `config/prosperity_reconcile.json`; Test `tests/test_sec_reconcile.py`
- **Contract:**
  - `fetch_companyfacts(cik, *, user_agent, cache_dir, timeout=10) -> Optional[dict]`（按 CIK+日期本地缓存，无 `user_agent` 或网络异常返回 `None`）。
  - `reconcile_symbol(db_rows, facts, *, as_of: str, overrides: Mapping) -> dict`：只取 `filed <= as_of` 的同币种事实，核对当期与上年同季营收、成本、经营现金流、资本开支（支持 Q4 = FY − Q1..Q3 及累计现金流相减，容差 `0.5%`）；必要字段缺失不得标 `verified`，存在偏差优先保留 `mismatch`。
  - `run_reconcile(symbols, market, *, as_of: str, budget_seconds=120) -> dict[str, dict]`：覆盖 `当周精选池 ∪ 上周动量 selected_picks`。`prosperity_reconcile.json` 登记已核实行业口径差异（`GS, XOM` 营收）与 before-image 绑定的人工核验背书（不进 `CODE_VERSION_SOURCES`）。
- **TDD Steps:**
  1. 写离线夹具失败测试：`MRNA` 校准前检出 `2025-09-30` 成本 `mismatch`；Q4 推导与累计现金流相减正确得 `verified`；缺成本标签但营收一致不得汇总为 `verified`；`ASML` 20-F 与超时异常均得 `unverified` → 运行确认 FAIL。
  2. 实现并运行确认 PASS → commit。

### Task 7: 网页 CLI、投递红牌与复核工单 / 账本确认一体闭环
- **Files:** Create `src/data/prosperity_review.py`, `scripts/calibration_ledger.py`; Modify `src/data/prosperity_web.py`, `scripts/prosperity_web.py`, `src/data/prosperity_delivery.py`; Test `tests/test_prosperity_web.py`, `tests/test_prosperity_delivery.py`, `tests/test_prosperity_review.py`
- **Contract:**
  - `deliver_week` 在渲染网页前先确定候选集（`by_rank ∪ prev_selected_picks`），执行一次 `run_reconcile` 落盘 `out/<as_of>/reconcile-<as_of>.json` 与复核工单 `out/<as_of>/review-<as_of>.{json,md}`，并通过 `scripts/prosperity_web.py --reconcile <json>` 透传至 `load_pages()` / `board_page()`，同时喂给 `pool_text()`。
  - `prosperity_review.py` 统一负责工单生成与账本校验（遵守 `L-16`：`src/` 不引 `scripts/`）；`scripts/calibration_ledger.py` 薄封装 `validate` 与 `add --ticket <file> --id <id>`。
- **TDD Steps:**
  1. 写失败测试断言：子进程调用 `scripts/prosperity_web.py --reconcile` 产出的 HTML 含对应股票对账红牌/待核徽章；`deliver_week` 在对账抛错时降级 `unverified` 且投递全部成功；增删红牌不改变任何股票分数/名次/评级；`MRNA` 偏差自动生成的工单候选条目可直接通过 `calibration_ledger.py validate` → 运行确认 FAIL。
  2. 实现并运行确认 PASS → commit。

### Task 8: 已批准回放基线发布契约与一次性重刷编排脚本
- **Files:** Create `scripts/rebase_prosperity_week.py`; Modify `src/data/prosperity_store.py`, `src/data/prosperity_pool.py`, `src/data/prosperity_web.py`, `src/data/prosperity_delivery.py`, `scripts/momentum_board.py`, `scripts/prosperity_health.py`; Test `tests/test_prosperity_rebase.py`
- **Contract:**
  - 不加 `rebase=True` 时间豁免；在 `ProsperityStore` 提供显式基线发布接口（保留 `meta.mode='replay'`，在 `publication` 表登记批准基线），将精选池、动量 CLI、晨报绑定、网页、投递、体检的周榜合法性判定统一到“正式 `live` 周榜 **或** 已登记 `publication` 的批准回放基线周榜”（未登记的普通冻结链回放仍严格拒读）。
  - `scripts/rebase_prosperity_week.py` 输出到独立 staging 目录（拒绝直接指向生产投递目录），依次生成回放基线榜、池 JSON、`momentum_board.py --chain-start`、新 ledger（含 `as_of`、原已发回执归档引用与新 `pool_members`，不伪造新消息已发送）、网页与原榜差异报告。
- **TDD Steps:**
  1. 写失败测试断言：普通未发布 `replay` 周榜仍被 `build_pool` 与 `momentum_board.py` 拒绝；经显式批准发布的重刷基线榜可完整跑通 `build_pool`、`momentum_board.py`、`prosperity_morning`、`prosperity_web`、`prosperity_health` 及下一周 `12-19` 的 `load_prev` + `previous_ledger` 池对比 → 运行确认 FAIL。
  2. 实现并运行确认 PASS → commit。

### Task 9: 版本指纹全仓同步、Py3.10 语法与真库只读总验收
- **Files:** Modify `tests/test_repo_invariants.py`, `scripts/owe35_single_bucket.py`, `scripts/verify_owe35_single_bucket.py` 及全仓搜索 `259bbae18813efc7` / `3b072a4ee9ec390f` 命中的有效代码与测试断言（不动历史归档报告）。
- **Verification Steps:**
  1. 运行全量相关单测 + `scripts/lint_repo_invariants.py`（必须 0 violations）+ 全部改动文件 Python 3.10 AST 检查。
  2. 在本机 `data/market.db` 只读副本上演练验收标准 1–8，确认重刷 `2026-12-12` 动量名单恰为 `APP, AMGN`、`MRNA` 移出、`ASML` 入池前排、`12-19` 续接 `weeks=2` 无误 → commit。

---

## 生产上线与 12-12 干净基线重刷 Runbook（每步独立等 Boss 确认）

1. **分支按序合入 `main`**：先合入 `feat/prosperity-mom2-hardening` → 再合入 `Wave 1` / `Wave 2` → 最后合入本分支（经 Codex 代码审核与 Carbon High 最终整体 Review 全过），确保只产生一次最终 `code_version` 变更。
2. **云端全量备份**：在阿里云备份 `market.db`（WAL 安全在线备份）、`prosperity.db`、`data/pool/prosperity_pool.json`、`data/prosperity-delivery/` 并校验 SHA256。
3. **部署代码与配置 `SEC_USER_AGENT`**：云端拉取最新 `main`，在云端 `.env` 配置 `SEC_USER_AGENT`。
4. **持锁执行 66 只深刷与 ASML 常规采集**：在非 cron 窗口持 `market_db_writer` 锁，对 4 只拆股股 + 62 只同季冲突股跑一次 `limit=100` EPS 深刷（约 66 次 FMP 请求），并对 `ASML` 跑常规单股三表采集（单事务原子验证三表新增 `2026-09-27` 且 CIK 仍为 `0000937966`）。
5. **生成并切换 `2026-12-12` 干净基线**（2026-12-14 周一起至 12-19 周六 16:30 前执行）：
   - 避开 08:00 晨报窗口，持有 `finance_prosperity` 作业锁。用 `backup_bundle(prod_db, backup_dir)` 一致备份生产 `prosperity.db` 和 `prosperity.db.state/`，保留返回的原始备份包。
   - 用 `publish_bundle(原始备份包, staging_db)` 初始化独立目录，其中 `staging_db` 为 `<staging>/prosperity.db`。执行 `scripts/rebase_prosperity_week.py --as-of 2026-12-12 --staging <staging>`，核对 `MRNA` 移出、`ASML` 前排、动量仅 `APP, AMGN`。
   - 确认回放周榜已登记 `publication`，用 `backup_bundle(staging_db, backup_dir)` 打包新库和状态目录。确认生产库无读者且 WAL 为空后，先用 `publish_bundle(新备份包, prod_db)` 成对切回生产。
   - 确认生产库可查到新 `code_version` 的已发布周榜。将旧池、当周输出和账本归档至 `archive/2026-12-12-original/`，再整组切换 `prosperity_pool.json`、`out/2026-12-12/`（含 `momentum-20261212.json`）和 `ledger/2026-12-12.json`。
   - 用生产路径只读核对晨报 `0d`、网页和体检均采用该基线，再释放作业锁。不重发 Telegram。
6. **`2026-12-19 16:30` 自然运行验收**：确认 `chain.weeks == 2`、锁仓承接 `{APP:1, AMGN:1}`、池进出对比基于新 `pool_members`、SEC 对账与 `review-2026-12-19.md` 正常落盘。
