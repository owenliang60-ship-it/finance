# 动量2号（M16 `mom2`）状态续接与防雷加固实施计划

**Goal:** 将动量2号从「每周从头按 `daily_price` 重放全链、硬绑 `code_version`、缺周永久死锁」改造为「按 `F2 scheme_hash` 续接上周已生成的 `momentum-<YYYYMMDD>.json` + 同周有效文件即冻结 + 显式 `--chain-start` 冷启动 + 退出原因区分 + 降级不占正式账 + `PriceBook` 非法输入防护」，并明确是否纳入定向拆股刷新；计划于 **2026-12-12 首周冷启动完成后、2026-12-19 第二周运行前** 上线。

**North Star / Spec:** 对齐 `docs/design/prosperity-engine-north-star.md`（M13 投递、M14 晨报、M16 动量）与 `docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md`（§3 第 2 条明确允许接续上周状态文件；新增 `data_unavailable` 退出标签不改变任何选股结果，以文字补充记入规格书）。

**Architecture & Tradeoffs（Fable 独立规划基线 + 主控减法合并 + Codex `gpt-6.2-astra` 审校收口）：**
1. **以现有 `out/<W>/momentum-<YYYYMMDD>.json` 为唯一状态真相源，零新增 `state.json`，零改动 `schema_version=2` 与 `chain={weeks, first_as_of}`**，彻底消除兼容分支，直接无缝续接 `2026-12-12` 现行代码产出的首周文件。
2. **彻底删除 `load_live_keys` 与 `replay_chain`**，杜绝“双路径算状态”与行情事后改写（SITM 真库实证）抹掉锁仓，且计算耗时由 O(N) 降为 O(1)。
3. **采纳 Codex 审校 P1-1（按当周有效文件冻结）**：只要 `out/<as_of>/momentum-<YYYYMMDD>.json` 已存在且通过共享校验并匹配本周 `code_version` 与 `scoring`，后续重跑（如 20:30）直接复用该冻结文件逐条按 `_sent` 补发，不再重跑 `momentum_board.py` 覆盖文件；已有正式回执但文件丢失则 fail-closed 报错；`chain_start_rejected` 必须在 `_complete` 提前返回之前检查。
4. **砍掉的多余机制**：不在 `ledger` 复制持仓副本（防双真相源）；不在 `chain` 加 `mode`/`prev_as_of` 冗余字段；不做“自动探测首周冷启动”（12-12 是最后一次自动首周，之后一切冷启动必须人工传 `--chain-start <本周六>`）；不做“自动跨多周回填”或“自动修池”。
5. **Boss 拍板确认保留 Task 4（2026-12-11）**：虽然 Codex 真库实测表明 `SNDK` 11-21 本身已回撤 66.4% 不在持仓中，Boss 明确拍板**保留 Task 4（`--refresh-held-splits` 定向刷持仓及 `split_suspect`/`split_unresolved` 标的拆股记录，上限 50 只）**一并实施，作为实盘拆股滞后的主动防御层；严格保证零改动 `src/data/market_store.py` 且仅在持有 `market_db_writer` 锁的 `run_prosperity.sh` 中启用。

**Tech Stack & Constraints:**
- 生产运行环境：阿里云 Ubuntu，**Python 3.10.12**（禁止 3.11+ 特性，所有改动须过 `ast.parse(..., feature_version=(3, 10))`）。
- **`CODE_VERSION_SOURCES` 零改动铁律**：绝不修改 `terminal/prosperity/*`、`src/data/market_store.py`、`config/settings.py` 等指纹文件，`code_version()` 恒为 **`259bbae18813efc7`**，`F2 scheme_hash` 恒为 **`ee5218c8b979a1ec`**。
- **12-12 切版向后兼容**：必须能直接消费 `2026-12-12` 现行 `7c539cb8` 产出的 `out/2026-12-12/momentum-20261212.json` 续接 `2026-12-19`；且**严禁早于 2026-12-12 16:30 合并上线**（否则 12-12 首周因无上周文件会报错）。
- **三端校验器同对象不变量**：`check_header` / `check_board` / `check_pool_binding` / `check_selection` 在 CLI、delivery、morning 必须引用同一函数对象（`tests/test_prosperity_morning.py:547-550`）。
- **不迁目录**：本次不将 `momentum_board.py` / `prosperity_health.py` 迁出 `backtest/research/`；全仓通过 `lint_repo_invariants.py` 0 违规。

---

## 架构流程简图

```mermaid
flowchart TD
    A["周六 W deliver_week 动量阶段"] --> B{"是否传 --chain-start W 且本周已存在冻结文件/正式回执?"}
    B -- 是 --> E1["fail-closed: chain_start_rejected"]
    B -- 否 --> C{"out/W/momentum-W.json 存在且通过校验匹配本周 code_version?"}
    C -- 是 --> D["冻结复用当周文件（零 CLI 调用）→ 仅补发未发送文本"]
    C -- 否 --> F{"台账已有本周正式 momentum/combo 回执?"}
    F -- 是 --> E2["fail-closed: momentum_frozen_file_missing"]
    F -- 否 --> G{"人工显式传 --chain-start W?"}
    G -- 是 --> H["冷启动: held_prev={}, chain={1, W}，私聊+晨报标 ⚠️"]
    G -- 否 --> I["校验 out/(W-7d)/momentum-*.json（按 scheme_hash 续接，不比 code_version）"]
    I -- 缺/坏/隔周/换方案 --> E3["exit 6 告警停发（不静默冷启动）"]
    I -- 通过 --> J["(可选) 定向刷新持仓+split_suspect 拆股"]
    J --> K["算本周 W 一周 O(1) → 写 out/W/momentum-W.json → 投递"]
```

---

## 不变量与故障边界

### 状态合并与持久化契约
1. **真值源**：周 `W` 的持仓状态 = `<delivery_dir>/out/<W>/momentum-<YYYYMMDD>.json` 的 `selection.selected_picks`（`symbol -> streak_weeks`），以文件有效落盘为准、不要求 Telegram 送达。
2. **续接规则（`chain_successor`）**：严格按以下校验顺序执行，避免裸取字典抛出未映射异常或吞掉错误码：
   - 文件不存在 → `ValueError('momentum_chain_prev_missing')`；
   - JSON 解析失败 / 非 dict / 缺核心结构字段 / 日期非法 → `ValueError('momentum_chain_prev_invalid')`；
   - 核验 `pool_binding` 为 dict 且 `scheme_id`/`scheme_hash` 类型合法后，若 `scheme_id != 'F2'` 或 `scheme_hash != current_f2_hash` 或 `scoring != 'mom2'` → `ValueError('momentum_chain_scheme_changed')`；
   - 跑共享 `check_header` + `check_board` + `check_selection`（任意失败 → `ValueError('momentum_chain_prev_invalid')`）；
   - 核验 `(_day(as_of) - _day(prev_as_of)).days == 7`（否则 `ValueError(f'momentum_chain_gap: {prev_as_of} -> {as_of}')`）；
   - **刻意不比较 `prev.pool_binding.code_version`**（换版保留锁仓），但本周输出仍严格绑定并校验本周 `code_version` 与 `pool_symbols`；继续保留 `_assert_cross_week_conservation`。
3. **同周冻结不变量**：当周有效 `momentum-<YYYYMMDD>.json` 一旦生成且匹配本周 `(as_of, code_version, scoring)`，同周重跑（如 20:30）只读复用、绝不覆写；仅在正式回执均未落账且旧文件为旧 `code_version` 或已损坏时才允许重新生成。
4. **输出清理保护**：`_prune_outputs` 保留最新 `KEEP_OUTPUT_WEEKS = 2` 个周目录，**外加**最新 1 个包含 `momentum-*.json` 的目录（防断链周把最后一份可用历史状态清掉；但只供核对，**绝不允许跳过 7 天缺口自动续接**）。
5. **退出原因不变量**：`EXIT_REASONS = ('dropped_from_pool', 'data_unavailable', 'trend_broken', 'cap_evicted')`；`data_unavailable` 充要条件为 `s in pool_set and s in board['unavailable'] and board['unavailable'][s] != 'volume_missing'`；`trend_broken` 收紧为 `s in pool_set and s not in trend_ok_set and not (上述 data_unavailable)`。JSON `exited_picks` 键集合不变；消费端直接从 `board['unavailable'].get(sym)` 取细因展示。
6. **`combo_text` 降级不变量**：池文件缺失/过期时发送降级文案，**不写入 `items['combo_text']`**，在 `sent` 记录 `'combo_degraded'`，错误记 `combo_text: pool_unavailable: <reason>` 并返回 `status='failed'`（exit 7）；待池恢复后，20:30 复用冻结 JSON 补发正式 `combo_text` 并落账。错池/绑定不符继续拒发不记账。

### 故障模型（三档划界）
1. **必须自动处理**：同周 20:30 复用冻结文件补发；跨周换 `code_version`（同 `F2 scheme_hash`）无缝续持；池恢复后补发正式 `combo_text`；`+inf` 收盘价丢弃为 `price_gap`、非法拆股因子记 `'invalid'` 并落 `split_unresolved`（不拖垮整本 `PriceBook`）。
2. **只报错/告警、不自愈**：上周文件缺失/损坏/隔周/方案变更；已发正式回执但当周冻结文件丢失；已存在冻结文件或正式回执时误传 `--chain-start`；本周 F2 覆盖率 `<90%`；拆股刷新失败（若保留 Task 4，记 `split_refresh` 错误返 exit 7 但继续出动量）。
3. **明确不支持**：任何静默自动冷启动；跨多周自动补算；正式投递后覆写当周状态；从 ledger 恢复持仓；runbook “删当周 JSON 重跑”旧操作（必须同步修改 runbook 禁止直接删文件）。

---

## 验收标准（Pass / Fail）

- **V1（零指纹漂移）**：`code_version() == '259bbae18813efc7'`，`git diff --name-only 7c539cb8` 不含 `CODE_VERSION_SOURCES` 内任何路径。
- **V2（旧生产器 12-12 夹具 + 跨版 + SITM 回归）**：用 `7c539cb8` 生成的首周 JSON 夹具，在“换 `code_version='vB'` + 事后把 W1 窗口历史收盘篡改 10 倍”条件下跑 W2，退出码 0、`chain == {'weeks': 2, 'first_as_of': W1}`、原持仓股按 W2 实盘正确续持/退出、W1 文件字节不变。
- **V3（同周冻结回归）**：16:30 `momentum_text` 成功 + `combo_text` 因缺池降级（或发送失败）→ 恢复池后 20:30 重跑：动量 CLI **零调用**、当周 JSON 字节不变、仅补发正式 `combo_text` 并落账；已有正式回执但删掉当周 JSON 时 fail-closed 报 `momentum_frozen_file_missing`。
- **V4（断链与显式冷启动）**：缺上周文件 / 坏文件 / 隔 14 天 / 改 `scheme_hash` 均返回 exit 6、无输出文件且错误码精准；显式 `--chain-start <本周六>` 成功产出 `weeks == 1`，私聊与晨报 `0d`（含空池首周）均带 `⚠️` 冷启动标识且零未转义 `_`；对已有冻结文件再传 `--chain-start` 报 `chain_start_rejected`。
- **V5（退出原因与 `PriceBook` 防护）**：`split_suspect` 持仓股退出记 `data_unavailable`，私聊与晨报展示 `数据不可用·疑似拆股·非趋势破位`；`+inf` 收盘价与 `inf/nan/0/-2` 拆股因子不抛异常且隔离到单股。
- **V6（12-12 真文件实盘预检，12-13 至 12-18 执行）**：将云端实跑产出的 `out/2026-12-12/momentum-20261212.json` 拷到本地只读运行 `load_prev(path, '2026-12-19')`，确认返回 `chain == {'weeks': 2, 'first_as_of': '2026-12-12'}`。
- **V7（全量回归 + Py3.10 + Lint）**：9 个景气/动量核心测试 + `tests/test_morning_report.py -k Prosperity` 全绿；所有改动 `.py` 通过 `ast.parse(..., feature_version=(3, 10))`；`scripts/lint_repo_invariants.py --root <worktree>` 0 违规。

---

## 任务拆解（Tasks 0..7，Task 4 为 Boss 可开关项）

### Task 0: 冻结 12-12 格式旧生产器兼容夹具
- **Files:** Create `tests/fixtures/momentum-v2-7c539cb8.json`; Modify `tests/test_momentum_board.py`
- **Contract:** 在改任何源码前，用当前 `7c539cb8` 的 `scripts/momentum_board.py` 跑单周合成样本（`as_of='2026-10-03'`）产出真实旧版首周 JSON 存为只读夹具。
- **TDD Steps:**
  1. 生成夹具文件并提交基线夹具（暂不加引用新函数的测试，待 Task 2 写断言验证 `chain_successor(fixture, as_of='2026-10-10')` 返回 `weeks=2, first_as_of='2026-10-03'`）。
  2. `git add tests/fixtures/momentum-v2-7c539cb8.json && git commit -m "test(momentum): freeze 7c539cb8 first-week compatibility fixture"`。

### Task 1: `PriceBook` 拦截 `+inf` 收盘价与非法拆股因子（P2-8）
- **Files:** Modify `backtest/research/prosperity_health.py`; Test `tests/test_prosperity_health.py`
- **Contract:**
  - `PriceBook.__init__` 收盘过滤改为 `c is not None and math.isfinite(c) and c > 0`；
  - 拆股因子在日历范围检查后增加 `not math.isfinite(f) or f <= 0` 分支：记事件 `(symbol, d, 0.0, 'invalid')` 并登记 `(lo, hi)` 进 `_unresolved[symbol]`，不抛异常；
  - `PriceBook.load` 中 `num / den` 安全防护（非正/非有限传 `float('nan')`）。
- **TDD Steps:**
  1. 在 `tests/test_prosperity_health.py` 新增失败测试：单股单日 `close=float('inf')` 时该股 `window_closes` 返回 `(None, 'price_gap')` 且另一正常股返回 `'ok'`；参数化拆股因子 `inf/nan/0.0/-2.0` 构造不抛异常、`split_events` 标 `'invalid'`、`window_closes` 返回 `(None, 'split_unresolved')`。运行确认 FAIL。
  2. 实现最小改动并确认 PASS。
  3. `git add backtest/research/prosperity_health.py tests/test_prosperity_health.py && git commit -m "fix(prosperity): guard PriceBook against non-finite closes and invalid split factors"`。

### Task 2: `momentum_board.py` 共享 `chain_successor`、区分 `data_unavailable` 退出与统一中文标签（P1-1 / P1-4 / P2-4）
- **Files:** Modify `backtest/research/momentum_board.py`; Test `tests/test_momentum_board.py`
- **Contract:**
  - `EXIT_REASONS = ('dropped_from_pool', 'data_unavailable', 'trend_broken', 'cap_evicted')`；
  - 导出单一权威字典 `EXIT_REASON_LABELS`、`UNAVAILABLE_REASON_LABELS` 与函数 `exit_label(reason: str, unavailable_reason: Optional[str] = None) -> str`（零裸 `_`、未知原因回退 `'原因未知'`）；
  - `select_week` 在 `s in pool_set` 但 `s in board['unavailable']` 且 `why != 'volume_missing'` 时输出 `reason='data_unavailable'`；`check_selection` 同步强校验 `data_unavailable` 与收紧后的 `trend_broken` 互斥完备；
  - 新增 `chain_successor(prev_payload: Any, *, as_of: str) -> Tuple[Dict[str, int], dict]`，严格按「结构/类型 → 方案匹配（`momentum_chain_scheme_changed`，不比 `code_version`）→ 共享三校验（`momentum_chain_prev_invalid`）→ 7 天间隔（`momentum_chain_gap`）」顺序返回 `(held_prev, {'weeks': prev_weeks + 1, 'first_as_of': first_as_of})`。
- **TDD Steps:**
  1. 在 `tests/test_momentum_board.py` 更新/新增失败测试：断言 4 个 `EXIT_REASONS`；`split_suspect` 持仓退出记 `data_unavailable`、`volume_missing` 不在 `trend_ok` 与有分破趋势均记 `trend_broken`；篡改原因被 `check_selection` 拒收；`chain_successor` 测 Task 0 旧夹具无缝续接、跨 `code_version='OLD'` 放行、缺字段/坏 JSON/篡改 `streak_weeks` 报 `momentum_chain_prev_invalid`、改 `scheme_hash` 报 `momentum_chain_scheme_changed`、隔 14 天报 `momentum_chain_gap`；`exit_label` 含未知回退与零下划线断言。运行确认 FAIL。
  2. 实现最小改动并确认 PASS。
  3. `git add backtest/research/momentum_board.py tests/test_momentum_board.py && git commit -m "feat(momentum): add chain_successor, data_unavailable exit reason, and shared labels"`。

### Task 3: `scripts/momentum_board.py` 切单周 O(1) 续接与显式 `--chain-start`（P1-1 / P1-3 / P1-4）
- **Files:** Modify `scripts/momentum_board.py`; Test `tests/test_momentum_board.py`
- **Contract:**
  - 删除 `load_live_keys` 与 `replay_chain`；保留 `_assert_cross_week_conservation`；
  - 新增 `load_prev(path: Path, as_of: str) -> Tuple[Dict[str, int], dict]`（`FileNotFoundError` 映射为 `ValueError('momentum_chain_prev_missing')`，JSON/UTF-8 损坏映射为 `ValueError('momentum_chain_prev_invalid')`，其余委托 `chain_successor`）与 `build_week(stored, *, held_prev, chain, payload_for, pool_for, code_version) -> dict`；
  - CLI 参数：`--prev PATH` 与 `--chain-start DATE` 互斥且必选其一；`--chain-start != as_of` 返回 exit 4（`chain_start_must_equal_as_of`）；`--prev` 纳入防覆写输入校验；直接按 `store.get_board(BoardKey('weekly', as_of, scheme_hash(SCHEMES['F2']), code_version))` 取当周榜并校验 `stored.meta.mode == 'live'`。
- **TDD Steps:**
  1. 在 `tests/test_momentum_board.py` 更新 `_cli` 助手并写失败测试：两参皆缺/皆传 exit 2；`--chain-start != as_of` exit 4；三周链 W1 冷启动 → W2/W3 `--prev` 续接；**跨 `code_version` 续接（`vA` → `vB`）**；**SITM 回归**（生成 W2 后将 W2 早期价格改 10 倍，跑 W3 仍 `locked` 连 3 周且 W2 文件字节不变）；**SNDK/缺价退出回归**（造未记录 2:1 跳变退出记 `data_unavailable`）；三种断链（missing/invalid/gap）均 exit 6 且不写输出文件。运行确认 FAIL。
  2. 实现最小改动并确认 PASS。
  3. `git add scripts/momentum_board.py tests/test_momentum_board.py && git commit -m "feat(momentum): replace full-history replay with prev-file continuation and explicit chain-start"`。

### Task 4（可开关项，待 Boss 拍板）: `scripts/refresh_stock_splits.py` 定向单股拆股刷新（P1-2）
- **Files:** Modify `scripts/refresh_stock_splits.py`; Test `tests/test_refresh_stock_splits.py`
- **Contract:**
  - 新增 `refresh_symbols(store, client, symbols: Sequence[str]) -> dict`（逐只调用现有 `_replace(store, client, sym)`，复用现有 `FMPClient` / `.env` / 2s 限速与防丢日期严格保护，不碰 `REVIEWED_GAPS`）；
  - `main` 新增 `--symbols A,B` 与 `--market-db PATH`（须成对出现，在读取主池与 checked 文件之前分流，不读写 `stock_splits_checked.json`）；**严禁触碰 `src/data/market_store.py`**。
- **TDD Steps:**
  1. 在 `tests/test_refresh_stock_splits.py` 写失败测试：定向刷新不调 `get_splits_calendar`、不创建 checked 文件、单票丢历史日期进 `failed` 且其余票正常刷新、单传 `--symbols` 缺 `--market-db` 报 `SystemExit(2)`。运行确认 FAIL。
  2. 实现最小改动并确认 PASS。
  3. `git add scripts/refresh_stock_splits.py tests/test_refresh_stock_splits.py && git commit -m "feat(splits): add targeted --symbols refresh mode for held and suspect stocks"`。

### Task 5: `prosperity_delivery.py`、`prosperity_weekly.py`、`run_prosperity.sh` 同周文件冻结、清理保护与降级不记账（P1-1 / P1-3 / P2-5）
- **Files:** Modify `src/data/prosperity_delivery.py`, `scripts/prosperity_weekly.py`, `scripts/run_prosperity.sh`; Test `tests/test_prosperity_delivery.py`, `tests/test_prosperity_weekly_cli.py`, `tests/test_run_prosperity_wrapper.py`, `tests/test_prosperity_morning.py`
- **Contract:**
  - `deliver_week(..., chain_start: Optional[str] = None, refresh_splits: bool = False)`（若 Boss 砍掉 Task 4 则省略 `refresh_splits`）：
    1. **前置检查 `chain_start_rejected`（位于 `_complete` 提前返回之前！）**：若 `chain_start is not None` 且本周已有冻结文件或正式 `momentum_text`/`combo_text` 回执，立即 fail-closed 报 `chain_start_rejected`；
    2. **按当周有效文件冻结**：检查 `board_file = out/<as_of>/momentum-<YYYYMMDD>.json`；若存在且通过 `_read_momentum` 并匹配本周 `code_version` 与 `scoring`，直接复用（不跑 CLI、不跑拆股刷新）；若不存在但 ledger 已有同 `code_version` 正式回执，fail-closed 报 `momentum_frozen_file_missing`；
    3. 否则传 `--chain-start <as_of>` 或 `--prev <out/(as_of-7d)/momentum-*.json>` 运行 `scripts/momentum_board.py`（若启用 `refresh_splits`，在校验通过 `prev` 后、跑 `momentum_board.py` 前刷新 `selected_picks ∪ split_suspect/split_unresolved`，上限 50 只、超时 300s，失败记 `split_refresh` 错误但继续算动量）；
    4. `_prune_outputs` 保留最新 2 周 + 最新 1 个含 `momentum-*.json` 的周目录；
    5. 删本地两份标签表改用 `momentum_board` 共享标签与 `exit_label`；冷启动（`chain.weeks == 1`）私聊输出 `⚠️ *冷启动*：自 <as_of> 重新起链，此前锁仓不续持`；
    6. `combo_text` 遇池缺失/过期发降级提示、**不写入 `items['combo_text']`**、`sent` 记 `'combo_degraded'`、记录 `combo_text: pool_unavailable: <reason>` 返回 `failed`（exit 7）。
  - `scripts/prosperity_weekly.py:parse_args` 新增 `--chain-start`（要求 `--live` + `--delivery-dir` 且 `== current`，否则 exit 4）与（如保留 Task 4）`--refresh-held-splits`，`_deliver` 透传；`run_prosperity.sh` 透传开关。
- **TDD Steps:**
  1. 更新/新增失败测试覆盖：默认传 `--prev`；`--chain-start` 冷启动与二次误传 `chain_start_rejected`；**16:30 部分投递 → 20:30 补发（文件字节不变、动量 CLI 零调用）**；已发回执但文件丢报 `momentum_frozen_file_missing`；缺池降级返 `failed` + `'combo_degraded'` + 台账无 `combo_text` → 池恢复后 20:30 复用冻结文件补发正式版；`_prune_outputs` 保护最新状态目录；`prosperity_weekly.py` 参数校验。运行确认 FAIL。
  2. 实现最小改动并确认 PASS。
  3. `git add ... && git commit -m "feat(prosperity): freeze weekly momentum file, add chain-start guard, and keep degraded combo out of ledger"`。

### Task 6: `prosperity_morning.py` + `morning_report.py` 共享标签与冷启动标示（P2-4 / P1-3）
- **Files:** Modify `src/data/prosperity_morning.py`, `scripts/morning_report.py`; Test `tests/test_prosperity_morning.py`, `tests/test_morning_report.py`
- **Contract:**
  - `load_prosperity_momentum_picks` 仅为 `reason == 'data_unavailable'` 的退出项附加 `unavailable_reason = board['unavailable'].get(sym)`；
  - `morning_report.py` 改用 `momentum_board.exit_label` 与 `UNAVAILABLE_REASON_LABELS`（删本地重复字典，保持未知原因 `'原因未知'` 与零裸 `_`）；
  - `chain_weeks == 1` 时（**含空池首周分支**）副标题以 `⚠️ 首周冷启动` 开头（已实测 32px 字体宽 2165px/2248px，无需改视觉图列宽 `[300, 1948]`）。
- **TDD Steps:**
  1. 在 `tests/test_prosperity_morning.py` 与 `tests/test_morning_report.py` 新增失败测试：`data_unavailable` 退出三端（文本/HTML/视觉图）输出 `数据不可用·疑似拆股·非趋势破位`、无 `unavailable_reason` 旧存档回退 `数据不可用·非趋势破位`、空池与非空池 `chain_weeks == 1` 副标题均含 `⚠️ 首周冷启动`、校验器同对象断言不破。运行确认 FAIL。
  2. 实现最小改动并确认 PASS。
  3. `git add src/data/prosperity_morning.py scripts/morning_report.py tests/test_prosperity_morning.py tests/test_morning_report.py && git commit -m "feat(morning): unify mom2 exit labels and render cold-start notice"`。

### Task 7: 更新 Runbook、规格书补充与 CHANGELOG（Codex P1-2 必改）
- **Files:** Modify `docs/runbooks/prosperity-weekly.md`, `docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md`, `docs/CHANGELOG.md`
- **Contract:**
  - **必须重写 `docs/runbooks/prosperity-weekly.md:281,334` 处「删当周 JSON 重跑」旧指令**：明确声明当周 `momentum-*.json` 是唯一持仓状态真值源，严禁随意删除或覆写；补齐 4 类断链报错处置（优先恢复文件/顺序补算缺周，仅确实不可恢复时经锁脚本显式传 `--live --chain-start <本周六>`）。
  - 在 `2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md` 增加 1 段补充说明状态续接与 `data_unavailable` 退出标签；更新 `docs/CHANGELOG.md` 一行。
- **TDD Steps:**
  1. 修改文档并运行全量 V1–V7 验收（含 `lint_repo_invariants.py --root .` 与 Py3.10 AST 全检）。
  2. `git add docs/runbooks/prosperity-weekly.md docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md docs/CHANGELOG.md && git commit -m "docs(prosperity): update runbook and frozen spec for mom2 continuation"`。
