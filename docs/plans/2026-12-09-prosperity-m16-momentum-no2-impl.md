# 景气 M16「动量2号」实现计划（Linear OWE-48）

**Goal:** 在基于 `feat/prosperity-f2-scheme @ 5f6732d8` 的隔离 linked worktree 内，按冻结规格书用 **「动量2号」（`SCORING = 'mom2'`）** 原地取代现行 M16 `udv1`，产出周六单一权威 `selection` JSON，打通周六 Telegram 交付（M13）与周一至周五晨报 `0d`（M14），零触碰 `CODE_VERSION_SOURCES`。
**North Star / Spec:** 对齐 `docs/design/prosperity-engine-north-star.md` §4.4 与冻结规格书 `docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md`。
**Architecture & Tradeoffs（双脑盲写 + 减法合并 + Codex 结构审校收口）:**
- 主控方案 A 与 Fable（`devin/claude-fable-5-2`）方案 B 盲写独立收敛至同一极简主干：零外部 `state.json`、不改 CLI 必填参数（不增 `--pool`）、不做冷/热双路径缓存；每次由 `scripts/momentum_board.py` 沿 `prosperity.db` 当前 `code_version` + `F2` 的 `mode='live'` 周榜键链流式确定性递推（忽略季度 `mode='replay'` 榜），读方（M13 交付、M14 晨报）共用校验函数直读权威 `selection`。
- **减法取舍与审校收口**：
  - 吸收 Fable 3 处纠偏：`SCHEMA_VERSION = 2`、board 显式存 `trend_ok` 与行内 `m2` 原值（供读端重算校验）、`chain: {weeks, first_as_of}` 在首周冷启动明示提示；坚持冻结规格 §2.4 #4，`selected_picks` 严格按 `cap_key` 排序。
  - 全部吸收 Codex（`gpt-6.2-astra`）1 轮只读结构审校的 7 条工程修正（1×P0 / 3×P1 / 3×P2）：① 改读 `stored.board.as_of` / `key.as_of`（修复 `meta.as_of` 不存在的 P0）；② 按 `BoardKey` 逐张流式加载释放（52 周内存从 1.3 GiB 降至单周 ~26 MiB）；③ `deliver_week` 区分错池拒发不记账 vs 缺文件降级并传 `code_version` 与排序 `members`；④ 拆清生产端跨周 `held_prev` 守恒校验与读端单周自洽校验；⑤ 晨报 `0d` 退出名单走两列副表（避免图片副标题超 2,248px 被裁切）；⑥ 真库 5 周对拍直接在内存跑、删掉临时景气库，并用真实种子 `{'AAPL':14,'AMGN':2,'CVX':9,'PLTR':12}` 同拍名单、原因与连持周数；⑦ 修正两处单测前提（`polyfit` 完整公式对照、`seed_market` 交易日数 `>= 120`）。
  - 砍掉持仓缓存、`--prev-out` 续接、缺周逃生开关与旧 `udv1` 残留分支。
**Tech Stack & Constraints:** 云端 Python 3.10 兼容（禁 3.11+ 特性，`date.fromisoformat` 仅 `YYYY-MM-DD`，`datetime.fromisoformat` 需 `.replace('Z', '+00:00')`）；`numpy` + SQLite 只读；`code_version() == '259bbae18813efc7'` 零变动（禁碰 `terminal/prosperity/version.py:CODE_VERSION_SOURCES`）；`market.db` 与 `prosperity.db` 纯只读；`SCORING = 'mom2'` 与晨报 `0d` 文本零裸下划线 `_`（Telegram legacy Markdown `issue 016`）。

---

## 架构与数据流

```mermaid
flowchart TD
  PDB[(prosperity.db 只读<br/>F2 mode=live BoardKey链)] --> CH[scripts/momentum_board.py<br/>load_live_keys: 校验末日与7天连续]
  MDB[(market.db 只读)] --> PB[PriceBook.load as_of=当周<br/>截断收盘/拆股/日历]
  MDB --> PL[liquidity_top_days + build_pool<br/>+ validate_prosperity_pool]
  CH --> LOOP{逐键 get_board 流式折叠<br/>首周 held_prev=空 · 完即释放}
  PB --> BP[momentum_board.build_payload<br/>U70 · trend_ok · E70 · m2_ens · cut]
  BP --> SW[momentum_board.select_week<br/>点火 · 双保险锁仓 · 10只封顶]
  PL --> SW
  LOOP --> BP
  SW -->|校验跨周守恒后传下周| LOOP
  SW --> JSON[out/as_of/momentum-YYYYMMDD.json<br/>boards + pool_binding + chain + selection]
  JSON --> DEL[prosperity_delivery.py<br/>check_* → momentum_text + combo_text]
  JSON --> MRN[prosperity_morning.py<br/>check_* + pool_binding → 晨报 0d]
  MRN --> MR[morning_report.py<br/>0d 文本 / HTML / 图片]
```

---

## 不变量与故障边界

### 状态合并点
1. **`prosperity.db` `F2` `mode='live'` 周榜键链 → 锁仓状态 `held_prev: Dict[str, int]`**
   - **真值源**：`prosperity.db` 同 `code_version` + `scheme_hash(SCHEMES['F2'])` + `board_type='weekly'` + `mode='live'` 且 `as_of <= target_as_of` 的升序 `BoardKey` 链。
   - **合并规则**：先对 `BoardKey` 序列校验非空、末日 `== target_as_of`、相邻间隔恒等于 `7` 天；再逐键 `get_board(key)`（算完立即释放内存），从 `held_prev = {}` 起逐周调用 `select_week`，**替换 `held_prev` 前由生产端逐周断言跨周守恒**：`set(held_prev) == {p['symbol'] for p in locked_picks} ⊔ {e['symbol'] for e in exited_picks}`、每只 `locked` 周数 `== held_prev[s] + 1`、每只 `exited` 周数 `== held_prev[s]`。
   - **Fail-Closed 方向**：空链或末日非 `target_as_of` → `weekly_board_missing`；相邻周差 `!= 7` 天 → `momentum_chain_gap: <a> -> <b>`；历史池重建/覆盖率校验失败 → `momentum_pool_unreplayable: <as_of>`；单周行情过期/窗短/覆盖率 `< 0.90` → `momentum_chain_week_failed: <as_of>`。全部退出 `rc=6` 且不写输出文件。
   - **单周文件自洽不变量（`check_selection` 读端必验）**：
     - `cut == board_top_cut(board)`，`max_holdings == 10`，`len(selected_picks) <= 10`；
     - `selected_picks` 无重复、全部 `∈ pool_binding.pool_symbols`，严格按 `cap_key(s) = (0, -m2_ens, s) if in_e70 else (1, 0.0, s)` 升序；
     - `selected_picks` 恰拆分为 `new_picks`（`status='new', streak_weeks=1, in_e70=True, rank<=cut, udv_ok=True`）与 `locked_picks`（`status='locked', streak_weeks>=2, symbol in board['trend_ok']`）；
     - `exited_picks` 与 `selected_picks` 不相交、按 `symbol` 升序、`reason ∈ ('dropped_from_pool', 'trend_broken', 'cap_evicted')`、`streak_weeks >= 1`；`cap_evicted` 仅当 `len(selected_picks) == 10`；`dropped_from_pool` 必 `∉ pool_symbols`；`trend_broken` 必 `∈ pool_symbols` 且 `∉ board['trend_ok']`；
     - `chain.weeks == 1` 时 `locked_picks == []` 且 `exited_picks == []`。

2. **`momentum-<YYYYMMDD>.json` ↔ `prosperity_pool.json` 双向绑定**
   - **真值源**：`pool_binding = {'as_of': str, 'scheme_id': 'F2', 'scheme_hash': str, 'code_version': str, 'pool_symbols': List[str]}`（`pool_symbols` 升序去重且为 `universe.symbols` 子集）。
   - **合并规则**：M13 投递与 M14 晨报共用 `check_header` → `check_board` → `check_selection` → `check_pool_binding`，核对 `as_of`、`scheme_id == 'F2'`、`scheme_hash`、`code_version` 与排序 `pool_symbols` 全等后直读 `selection`。
   - **Fail-Closed 方向**：错池或指纹不符（含 `prosperity_pool_criteria_mismatch`、`pool_board_mismatch`、`pool_as_of_mismatch`、`check_pool_binding` 报错）一律拒发不记账（M13 `fail('combo_text')` 使 20:30 可补跑；M14 晨报返回 `prosperity_momentum_pool_mismatch`），绝不降级现算。

### 故障模型（三档划界）
1. **必须自动处理的单故障**：
   - 单票缺价 / 停牌 / `split_unresolved` / `split_suspect`（进 `unavailable`，老仓按 `trend_broken` 退出）；
   - 单票 71 日收盘价有效但缺单日成交额（进 `unavailable: 'volume_missing'`，保留在 `board['trend_ok']`，若为老仓可继续锁仓，超 10 只时排末位，晨报显示名次 `—` 与涨幅 `—`）；
   - 70D 无下跌日或下跌日中位数为 0（`udv = None`，视为 `udv_ok = True`）；
   - 周六 20:30 补跑（台账按 `(code_version, scoring='mom2')` 幂等跳过已发项、补发未发或因错池失败的项）；
   - 周六真正缺池文件或池过期（`prosperity_pool_missing` / `prosperity_pool_stale` 等非错绑原因：`momentum_text` 无星标照发，`combo_text` 沿用「池文件不可用」降级文案）。
2. **只停机/告警、不自愈的故障**：
   - `prosperity.db` `live` 周链缺周（间隔 `!= 7` 天）；
   - 任一周历史 `F2` 池不可重放或覆盖率 `< 0.90`；
   - 行情滞后 `> 3` 天、交易日 `< 71`、可评分覆盖率 `< 0.90`、JSON 含 `NaN/Infinity`；
   - 错池（如旧 `F1` 池）或 `pool_binding` 不一致。
3. **明确不支持的拓扑**：
   - 跨 `code_version` 拼接锁仓链（版本升级按新版本首周冷启动并在消息中明示）；
   - 用 `mode='replay'` 季末榜拼接历史持仓；
   - 多实例并发写入同一 `delivery_dir`；
   - 事后修订的历史行情自动回写已发消息。

---

## 验收标准

- **V1（数学、状态机与故障边界单测）**：覆盖 `PriceBook.load(..., as_of=...)` 拆股/价格/日历截断、`M2(20/25/30)` 与 `np.polyfit(x, y, 1, w=np.sqrt(wt))` 完整参考公式误差 `< 1e-12`、`sst=0` 平线、整数分子同分并列、`dd70=0.30` vs `0.3001`、`udv=None/0.99/1.0`、`trend_ok` 独立于 `in_u70` 与 `volume_missing`、双保险退出优先级、超 10 只 `cap_key` 淘汰（含滑出 `E70` 老仓排末位）、生产端跨周守恒校验与读端单周篡改拒收、缺周 `momentum_chain_gap` 退出码 `6` 且不写文件、`deliver_week`「错池→拒发不记账→修池→补发精选」闭环、晨报 `0d` 锁仓股 `rank=None`/`>top_n` 及 3 只退出图片宽度不裁切。
- **V2（真库 5 周内存只读对拍）**：以只读 `data/market.db` 在内存中重放 `2026-09-26` `F2` 冻结参数 + `2026-11-07..12-05` 5 个周六，以真实种子 `{'AAPL': 14, 'AMGN': 2, 'CVX': 9, 'PLTR': 12}` 起步，逐周对拍 `new / locked / exited(reason)` **及精确连持周数**与冻结规格书 §4 / 历史持仓原表 100% 零差异（`2026-12-05` 锁仓 `ABBV/AMGN/APP/CVX/MRNA`），独立手写集合守恒断言 0 违例，实测单周耗时 `t1` 满足 `t1 * 52 <= 600s`。
- **V3（版本与生产库只读零污染）**：`code_version() == '259bbae18813efc7'`，`git diff --name-only 5f6732d8 -- <CODE_VERSION_SOURCES>` 为空；对拍前后生产 `data/market.db` 与 `data/prosperity.db` 字节大小与 mtime 不变。
- **V4（全量回归 + 文本安全 + 兼容性）**：9 个景气/动量核心测试文件 + `tests/test_morning_report.py -k Prosperity` 全绿；两条 TG 文本与晨报 `0d` 渲染样例无未转义 `_`、所有原因全中文；全部改动 `.py` 文件通过 Python 3.10 语法/特性校验与主仓 `scripts/lint_repo_invariants.py` 检查。

---

## 任务拆解（Tasks 1..6）

### Task 1: `PriceBook.load` 时点截断 + `ProsperityStore.list_boards` `mode` 过滤
- **Files:**
  - Modify: `backtest/research/prosperity_health.py`
  - Modify: `src/data/prosperity_store.py`
  - Test: `tests/test_prosperity_health.py`, `tests/test_prosperity_store.py`
- **Contract:**
  - `PriceBook.load(cls, market, symbols: Iterable[str], as_of: Optional[str] = None) -> 'PriceBook'`：当 `as_of is not None` 时，先经 `prosperity_pool._day(as_of)` 校验 `YYYY-MM-DD`，`calendar = [d for d in load_calendar(market) if d <= as_of]`，`daily_price` 与 `fmp_stock_splits` SQL 均追加 `AND date <= ?`。`as_of is None` 时 SQL 与行为零变化。
  - `ProsperityStore.list_boards(self, *, scheme_hash: str, code_version: str, board_type: str, through: Optional[str] = None, mode: Optional[str] = None) -> Tuple[BoardKey, ...]`：`mode is not None` 时校验 `mode in ('live', 'replay')`（非法抛 `ValueError`）并追加 `AND mode=?`。`mode is None` 时行为零变化。
- **TDD Steps:**
  1. 在 `tests/test_prosperity_health.py` 写失败测试：构造 `as_of` 后 5 天的 `2:1` 拆股记录（模拟 `APH 2026-08-29` vs `2026-09-03`）与未来价格，断言 `PriceBook.load(..., as_of=...)` 的 `calendar[-1] <= as_of`、`adjustments` 不含该未来拆股、`window_closes` 维持 `split_suspect`；`as_of=None` 保持原行为；非法 `as_of='20260829'` 抛 `ValueError`。在 `tests/test_prosperity_store.py` 写失败测试：`list_boards(..., mode='live')` 滤除 `replay` 榜、非法 `mode` 抛 `ValueError`。运行确认 FAIL。
  2. 写最小实现，运行 `test_prosperity_health.py`、`test_prosperity_health_cli.py`、`test_prosperity_store.py` 确认 PASS。
  3. `git add backtest/research/prosperity_health.py src/data/prosperity_store.py tests/test_prosperity_health.py tests/test_prosperity_store.py && git commit -m "feat(prosperity): add PIT as_of truncation to PriceBook.load and mode filter to list_boards"`

### Task 2: 「动量2号」打分核、状态机与统一校验器
- **Files:**
  - Modify: `backtest/research/momentum_board.py`
  - Test: `tests/test_momentum_board.py`
- **Contract:**
  - 常量：`SCHEMA_VERSION = 2`、`SCORING = 'mom2'`、`WINDOWS = {'14w': 70}`、`M2_WINDOWS = (20, 25, 30)`、`VOL_FLOOR = 0.10`、`MAX_HOLDINGS = 10`、`EXIT_REASONS = ('dropped_from_pool', 'trend_broken', 'cap_evicted')`。删除 `UDV_WEIGHTS`、`_directed`、`trend_metrics` 导入；保留 `MAX_LAG_DAYS = 3`、`TOP_VOLUME_RANK = LIQUIDITY_TOP`、`LONG_DRAWDOWN_LIMIT = 0.30`、`min_top_volume_days`、`board_u70_count`、`board_top_cut`、`top_volume_days`、`_udv`。
  - `_trend_70(closes) -> Tuple[float, float, float]`、`_is_trend_ok(ret70, slp70, dd70) -> bool`、`_m2_single_window(closes, w) -> float`：严格按冻结规格书 §2.2/§2.3 实现，非有限抛 `ValueError`。
  - `score_window(closes, daily_volumes, *, top100_days=None) -> List[dict]`：行字段 `symbol, score, return, slope, drawdown, dollar_volume, udv, m2, top100_days, in_u70, trend_ok, eligible, rank`；仅 `eligible`（`E70`）计算 `udv`、`m2={'20':..., '25':..., '30':...}` 与整数分子百分位均值 `score = (cnt20+cnt25+cnt30)*100.0 / (3*|E70|)`，非 `E70` 记 `score=0.0, udv=None, m2=None, rank=None`；按 `(-score, symbol)` 排序并赋 `rank=1..|E70|`。
  - `build_payload(*, book, daily_volumes, symbols, as_of, generated_at) -> dict`：在剔除 `volume_missing` 前对全部有效 71 日收盘价算 `trend_ok`，写入 `boards['14w']['trend_ok'] = sorted(...)`；移除顶层 `weights`。
  - `select_week(board: Mapping, pool_symbols: Sequence[str], held_prev: Mapping[str, int]) -> dict`：实现 §2.4 状态机与 `cap_key` 排序，输出 `{cut, max_holdings, selected_picks, new_picks, locked_picks, exited_picks}`（`selected_picks` 每项 `{symbol, status, streak_weeks, in_e70, rank, m2_ens, return, udv}`；`locked_picks` 每项 `{symbol, streak_weeks}`；`exited_picks` 每项 `{symbol, reason, streak_weeks}`）。
  - 统一校验函数：`check_header(payload) -> List[str]`、`check_board(payload) -> dict`（含由行内 `m2` 重算验证 `score` 与 `trend_ok` 集合一致性）、`check_pool_binding(payload, *, as_of: str, pool_symbols: Sequence[str], code_version: Optional[str] = None) -> dict`、`check_selection(payload) -> dict`（单周可证明不变量与 `chain` 校验）。
- **TDD Steps:**
  1. 在 `tests/test_momentum_board.py` 写失败测试：纯指数序列 `c[i]=100*exp(0.01*i)` 解析值（`M2(20)≈7.96894`）、用 `np.polyfit(x, y, 1, w=np.sqrt(wt))` 代回完整公式对比 `_m2_single_window` 误差 `< 1e-12`、平线 `sst=0`、`m2_ens` 整数分子并列、`dd70=0.30` vs `0.3001`、`volume_missing` 保留于 `trend_ok`、`select_week` 全部 9 类转移与超 10 只淘汰、`check_board`/`check_selection`/`check_pool_binding` 对篡改（含 `NaN`、错池、越权 `new`、超 10 只、首周出现 `locked`）均抛 `ValueError`。运行确认 FAIL。
  2. 写最小实现并运行 `tests/test_momentum_board.py`（单元测试段）确认 PASS。
  3. `git add backtest/research/momentum_board.py tests/test_momentum_board.py && git commit -m "feat(momentum): implement mom2 scoring, dual-lock selection state machine and validators"`

### Task 3: `scripts/momentum_board.py` 流式 `BoardKey` 链确定性重放
- **Files:**
  - Modify: `scripts/momentum_board.py`
  - Test: `tests/test_momentum_board.py`
- **Contract:**
  - CLI 参数不变：`--db`, `--market-db`, `--code-version`, `--as-of`, `--out`；退出码 `0 / 4 / 6` 不变。
  - `load_live_keys(store: ProsperityStore, as_of: str, code_version: str) -> Tuple[BoardKey, ...]`：调用 `store.list_boards(scheme_hash=h, code_version=code_version, board_type='weekly', through=as_of, mode='live')`；空链或 `keys[-1].as_of != as_of` 抛 `ValueError('weekly_board_missing')`；相邻间隔 `!= 7` 天抛 `ValueError(f'momentum_chain_gap: {a} -> {b}')`。
  - `replay_chain(keys, *, board_for, payload_for, pool_for, code_version: str) -> dict`：逐键流式取 `stored = board_for(key)`（算完释放），用 `stored.board.as_of`（严禁读不存在的 `meta.as_of`），调 `pool_for(stored)`（异常包 `momentum_pool_unreplayable: <as_of>`）、`payload_for(stored)`（异常包 `momentum_chain_week_failed: <as_of>`）与 `select_week`，**每步替换 `held_prev` 前断言跨周守恒**（`set(held_prev) == locked_syms ⊔ exited_syms` 与周数连续）；末周写入 `pool_binding`、`chain: {'weeks': len(keys), 'first_as_of': keys[0].as_of}`、`selection`，过四项 `check_*` 自检后返回。
  - `main` 中 `pool_for` 调 `liquidity_top_days` → `build_pool(stored, liq, generated_at=stored.meta.computed_at)` → `validate_prosperity_pool(pool, check_freshness=False)`；`payload_for` 调 `PriceBook.load(market, members, as_of=w)` → `build_payload`。
- **TDD Steps:**
  1. 在 `tests/test_momentum_board.py` 扩展夹具 `seed_market` 交易日数至 `>= 120` 天，写失败测试：单周冷启动验证 `chain == {'weeks': 1, 'first_as_of': as_of}`；混入 `mode='replay'` 季末榜自动忽略；两张 `live` 榜差 14 天退出码 `6`、stderr 含 `momentum_chain_gap` 且不写 `--out`；历史周池覆盖率不足退出码 `6` 且 stderr 含 `momentum_pool_unreplayable`；连续 3 周真 CLI 子进程折叠验证 `streak_weeks` 递增与 `exited_picks` 归因。运行确认 FAIL。
  2. 写最小实现并运行 `tests/test_momentum_board.py` 全部 PASS。
  3. `git add scripts/momentum_board.py tests/test_momentum_board.py && git commit -m "feat(momentum): stream live F2 weekly chain replay in momentum_board CLI"`

### Task 4: 周六 Telegram 交付适配（`src/data/prosperity_delivery.py`）
- **Files:**
  - Modify: `src/data/prosperity_delivery.py`
  - Test: `tests/test_prosperity_delivery.py`
- **Contract:**
  - `_read_momentum(path, as_of, expected_symbols=None)` 增加 `check_selection(payload)`。
  - `momentum_text(payload, pool)`：标题改为 `*动量2号榜单 {as_of}*`，行内展示 `#rank SYMBOL score ret70 UDV`（`udv is None` 显示 `UDV 极强`）及 `★`（池内成员）。
  - `combo_text(payload, pool, reason, *, code_version=None)`：直读 `payload['selection']`；`pool is None` 沿用「池文件不可用」文案；否则强制 `check_pool_binding(payload, as_of=payload['as_of'], pool_symbols=sorted(pool), code_version=code_version)`，渲染冷启动提示（`chain.weeks == 1`）、`新进点火`、`锁仓续持（连k周）`、`本周退出（中文原因，原连k周）`、`未评分`。
  - `deliver_week` 的 `combo_text` 分支：新增 `_POOL_MISMATCH_REASONS = frozenset({'prosperity_pool_criteria_mismatch', 'pool_board_mismatch', 'pool_as_of_mismatch'})`——若 `members is None and pool_reason in _POOL_MISMATCH_REASONS`，走 `fail('combo_text', ValueError(pool_reason))`（**拒发不记账**，20:30 换回正确池可补发）；若 `members is not None`，向 `combo_text` 传入排序 `members` 与 `code_version=code_version`。台账 `_sent` 按 `MOMENTUM_SCORING == 'mom2'` 自动重发旧 `udv1` 记录。
- **TDD Steps:**
  1. 在 `tests/test_prosperity_delivery.py` 写失败测试：冷启动文案、新进+锁仓（含滑出 E70 老股）+3 类退出文案、端到端 `deliver_week`「旧 F1 错池 → `combo_text` 失败不记账但 `momentum_text` 发出 → 换回 F2 池 → 仅补发 `combo_text`」、`pool_binding` 不匹配拒发不记账、旧 `udv1` 台账重发、缺池文件降级文案、既有 `board_top_cut`/`MOMENTUM_WINDOW` 钉死测试。运行确认 FAIL。
  2. 写最小实现并运行 `tests/test_prosperity_delivery.py` 全绿。
  3. `git add src/data/prosperity_delivery.py tests/test_prosperity_delivery.py && git commit -m "feat(delivery): render mom2 authoritative selection and fail-closed on pool mismatch"`

### Task 5: 晨报 `0d` 最小精准适配（`prosperity_morning.py` + `morning_report.py`）
- **Files:**
  - Modify: `src/data/prosperity_morning.py`
  - Modify: `scripts/morning_report.py`（仅 `0d` 段 `L506-588, L1723-1860, L2347-2362, L2564-2583`）
  - Test: `tests/test_prosperity_morning.py`, `tests/test_morning_report.py`
- **Contract:**
  - `prosperity_morning._check_board(payload, as_of, pool_universe, members, code_version)`：调用 `check_header`、`as_of`/universe 校验、`check_pool_binding(..., code_version=code_version)`（不符转 `_MomentumPoolMismatch`）、`check_board`、`check_selection`。
  - `load_prosperity_momentum_picks(pool, delivery_dir=...)`：直读 `payload['selection']`，保留 `selected_picks` 的 `cap_key` 顺序，返回 `{available, reason, as_of, price_date, window, days, top_n, chain_weeks, picks, exited, unscored}`（`momentum_rank` 与 `momentum_return` 可为 `None`）。
  - `scripts/morning_report.py`：
    - `_prosperity_momentum_summary` 透传 `picks`, `exited`, `chain_weeks`, `unscored`；
    - 保持 `PROSPERITY_COMPASS_COLUMNS`（10 列）与 `PROSPERITY_COMPASS_WIDTHS` 不变，第 2 列改名 `"状态·名次"`（`新进 #3` / `锁3周 #18` / `锁4周 —`），`PROSPERITY_MEMBERS_TITLE = "按动量2号优先级排序"`；
    - `_prosperity_compass_display` 保留 `picks` 原顺序，放行 `momentum_rank is None` 或 `>= 1` 及 `momentum_return is None`（显示 `"—"`），副标题仅含统计（避免图片超 2,248px 被裁切），退出名单返回 `exited_rows: [[symbol, "中文原因（原连k周）"], ...]`——文本段另起一行展示，HTML 与图片直接复用与 `unscored_rows` 相同的 2 列副表结构（`[300, 1948]`），全文零裸 `_`。
- **TDD Steps:**
  1. 在 `tests/test_prosperity_morning.py` 与 `tests/test_morning_report.py` 写失败测试：锁仓股 `rank > top_n` 与 `rank = None`、`return = None` 正常渲染、`pool_binding`（错池或错 `code_version`）返 `prosperity_momentum_pool_mismatch`、3 只退出在文本/HTML/图片三面渲染（且副标题不含冗长退出名单、图片生成不裁切）、全文无裸 `_`、跨模块共用 `check_header`/`check_board`/`check_selection`/`check_pool_binding` 同一对象断言。运行确认 FAIL。
  2. 写最小实现并运行 `tests/test_prosperity_morning.py` 与 `tests/test_morning_report.py -k Prosperity` 全绿。
  3. `git add src/data/prosperity_morning.py scripts/morning_report.py tests/test_prosperity_morning.py tests/test_morning_report.py && git commit -m "feat(morning): read authoritative mom2 selection and render exited block in 0d"`

### Task 6: 真库 5 周内存对拍验证 + 文档同步
- **Files:**
  - Create: `reports/prosperity/mom2-acceptance-20261209/replay_check.py`
  - Modify: `docs/design/prosperity-engine-north-star.md`（§4.4、§5 并行期行、模块表行 17）
  - Modify: `docs/runbooks/prosperity-weekly.md`（M16 口径、冷启动与缺周恢复说明）
  - Modify: `docs/CHANGELOG.md`
- **Contract:**
  - `replay_check.py` 对 `data/market.db` 纯只读且不建临时景气库：在内存中按 `5f6732d8` `F2` 引擎算 `2026-09-26` 冻结参数 + `2026-11-07..12-05` 5 个周六周榜，复用 `prosperity_health.pool_members` 取各周 `F2` 池，以真实种子 `{'AAPL': 14, 'AMGN': 2, 'CVX': 9, 'PLTR': 12}` 起步，调生产 `PriceBook.load(..., as_of=w)`、`build_payload`、`select_week` 逐周核对名单、退出原因**及连持周数**（0 差异），跑独立手写集合守恒断言（0 违例），验证生产两库 mtime/size 不变并测单周耗时 `t1`（`t1 * 52 <= 600s`）。
- **Steps:**
  1. 写 `replay_check.py` 并在隔离 worktree 链接只读真库实跑通过 V2 / V3。
  2. 同步北极星、runbook 与 CHANGELOG，跑 Py3.10 AST 检查与 `code_version()` 守恒后提交。
