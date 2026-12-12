# 景气引擎主方案升级至 F2（Option B）Implementation Plan

**Goal:** 在隔离 worktree 内于 `terminal/prosperity/schemes.py` 新增生产主方案 `F2`（`rank_z`、预期族 20% = `revision .15 + surprise .05`、8 个财报因子按 `F1` 的 `8/9` 等比缩放），将精选池、静态网页首列与季末投递体检报告切至 `F2`，同时将 `F0` 移出网页目录以守住 4 方案 `< 12 MB` 上限，并完成北极星/文档同步与真库只读快照冒烟验证（今晚不 merge `main`、不推云端）。
**North Star / Spec:** 对齐并同步修订 `docs/design/prosperity-engine-north-star.md`（第二层「方案注册表」、第三层「历史重建」、第四层「精选池 / 网页 / 体检报告 / 动量榜」）
**Architecture & Tradeoffs:**
1. **`EXPECTATION_CAP` 改模块常量 `0.20`，不加 `Scheme` 字段**：`scheme_hash`（`schemes.py:115`）序列化 `asdict(scheme)` 除 `description/changes` 外的全部字段；改模块常量 `EXPECTATION_CAP = 0.20` 只需 1 行且使既有 `F1 / F1-rank / F1-exfin / F0` 的 `scheme_hash` 零变化（`F2` 新哈希为 `ee5218c8b979a1ec`）。
2. **`SCHEMES` 保留 `F0` 共 5 方案，键序锁为 `("F1", "F1-rank", "F1-exfin", "F0", "F2")`**：保留 `F0` 维持 D-4 原站双闸门基线与零预期因子契约测试完整；`"F2"` 追加在末尾保持 `SCHEMES` 首键仍为 `"F1"`（`test_prosperity_storage.py:51,77` 零改动），并对受批长 `4→5` / 冻结批长 `8→10` 影响的全部测试切片补充 `board_type == 'quarter_final'` 前置断言，杜绝防篡改负例假通过。
3. **`WEB_SCHEMES` 与 `DEFAULT_SCHEMES / BH_SCHEMES` 按职责解耦**：`WEB_SCHEMES = ('F2', 'F1', 'F1-rank', 'F1-exfin')` 移出 `'F0'`、置 `'F2'` 于首列，守住 88 节静态 HTML `≈10.25 MB < 12 MB` 硬上限；`scripts/prosperity_health.py` 的 `DEFAULT_SCHEMES = BH_SCHEMES = ('F2', 'F1', 'F1-rank', 'F1-exfin', 'F0')` 覆盖全部 5 个注册方案（`family == 30`），反映同批数据真实多重检验族大小。
4. **砍掉对 `prosperity_gates.py` 与 `prosperity_run.py` 的改动（维持 `'F1'` 作数据门控固定标尺）**：避免与 `prosperity_pool.py` 形成循环导入，且确保首次上云周六 `_previous(store, saturday)` 仍能连续对比上周 `11-21` 的 live 可排名人数而不会跳过旧版周榜回退 9 周；输出层统一跟随既有单点常量 `POOL_SCHEME_ID = 'F2'`。
5. **砍掉本地 60 分钟 21 季全量重算冒烟，改用 `start_quarter='2026Q2'` 真实冻结+周更闭环（约 90 秒）**：跑通 `2026-09-26` 真实冻结包 + `2026-11-21` live 周榜、池发布、网页与体检 CLI 全路径并校验单节体积线性推算 `< 12 MB`，全量 21 季重建留给云端正式上线执行一次。

**Tech Stack & Constraints:**
- 开发/测试解释器：`/Users/owen/CC workspace/Finance/.venv/bin/python`（Python 3.13）；云端运行版本：`aliyun` Python `3.10.12`（禁用 `datetime.UTC`、`match/case`、3.12 同引号嵌套 f-string、`StrEnum` 等 3.11+ 语法，以 `ast.parse(..., feature_version=(3, 10))` 硬门控校验）。
- 核心依赖：Python 标准库 + 既有 `numpy` / `scipy` / `pytest`；零新增第三方或跨模块导入。
- 硬约束：
  1. 全程在隔离 worktree `/Users/owen/CC workspace/Finance/.worktrees/prosperity-f2-scheme`（分支 `feat/prosperity-f2-scheme`）内开发；今晚严禁 merge `main`、严禁 push、严禁写入主仓库 `data/market.db` 或 `data/prosperity.db`。
  2. 不改单因子计算公式（`factors.py`）与降级闸门（`kernel.py`），不改 `prosperity_pool.json` 字段 schema，不改晨报 `0d` 样式。
  3. 静态网页 `WEB_SCHEMES` 保持 4 方案（含 `F2`、无 `F0`），22 期（21 季末 + 1 周榜 = 88 节）总字节严格 `< 12,000,000`。

## 模块联动简图

```mermaid
flowchart LR
  S["terminal/prosperity/schemes.py<br/>EXPECTATION_CAP=0.20 + F2 (5 schemes)<br/>moves code_version()"] --> RUN["prosperity_run / store<br/>每批 5 weekly (+ 5 quarter_final)<br/>门控标尺维持 F1"]
  P["src/data/prosperity_pool.py<br/>POOL_SCHEME_ID = 'F2'"] --> M["prosperity_morning.py<br/>momentum_board.py"]
  P --> W["src/data/prosperity_web.py<br/>WEB_SCHEMES=(F2,F1,F1-rank,F1-exfin)"]
  P --> D["src/data/prosperity_delivery.py<br/>web_caption F2 · 冻结投递 F2.html"]
  S --> H["scripts/prosperity_health.py<br/>DEFAULT/BH_SCHEMES = 5 方案 (30 检验)"]
  D --> H
```

## 不变量与故障边界
- **状态合并点与契约不变量**：
  1. **打分内核与冻结参数包（`prosperity.db`）**：真值源为 `(scheme_hash, code_version)`。`F1 / F1-rank / F1-exfin / F0` 的 `scheme_hash` 保持原值不变，`F2` 生成独立 16 位 `scheme_hash`，`code_version()` 确定性进位；`kernel.standardize` 对 `scheme_hash` 或 `code_version` 失配的冻结参数包一律抛 `ValueError`（fail-closed）。同周同版本 5 个方案共享唯一 `input_set`，整批事务原子提交。
  2. **精选池与原榜绑定（`prosperity_pool.json` ↔ `prosperity.db`）**：真值源为 `(weekly, live, scheme_hash(F2), code_version)` 周榜。`criteria.scheme_id == 'F2'`；读取端（`prosperity_web.pool_binding`、`prosperity_morning.load_bound_prosperity_pool`、`prosperity_delivery._trusted_pool`）核对 `criteria`、`code_version`、`content_hash`、`board_mismatch` 及逐成员 `(rank, grade)`，任一失配一律 fail-closed 返回不可用/未标入池。
  3. **只读数据库快照**：`prosperity_web.py` 与 `prosperity_health.py` 读取前后双验 SHA256 与 `wal_bytes == 0`，有 WAL 退 `4`、读取期变动退 `6` 且不写任何文件。
- **故障模型（三档划界）**：
  1. **必须自动处理的单故障**：2026-07 前历史回放 `revision` 缺失时，`F2` 由 `kernel.composite` 自动按覆盖率将权重重摊给其余可用因子；旧 `F1` 池文件遇新代码返回 `prosperity_pool_criteria_mismatch`，网页/晨报/投递优雅降级写明原因；投递台账遇新 `code_version` 自动重发。
  2. **只停机/告警、不自愈的故障**：库内缺少当前 `code_version` 下任一 `BH_SCHEMES` 的 `quarter_final` 榜 → `prosperity_health.py` 退 `3`；网页超出 `45 MB` 发送硬限 → `deliver_week` 记失败退 `7`；存储详情表或 `frozen_at` 遭篡改 → 抛 `ValueError`。
  3. **明确不支持的拓扑**：严禁在云端尚未按新 `code_version` 重建 21 季冻结链并发布 `F2` 池文件前，将代码周中合入上云（云端每日 `06:25` 自动 `git pull` 会导致 `08:00` 晨报 `0d` 触发 `criteria` 失配断流；正式上线须在 `11-28` 周更验收并获 Boss 确认后，于下个窗口一并完成重建与发池）。

## 验收标准
1. `tuple(SCHEMES) == ('F1', 'F1-rank', 'F1-exfin', 'F0', 'F2')`；`F2.transform == 'rank_z'`、`F2.gates == GATES`、`revision == 0.15`、`surprise == 0.05`、8 个财报因子精确等于 `_F1_WEIGHTS` 对应项 `* 8 / 9`、总权重误差 `< 1e-12`；5 方案 `scheme_hash` 互异且既有 4 方案哈希与 `main` 完全一致；`expectation == 0.21` 触发 `validate_scheme` 抛 `ValueError`。
2. `code_version()` 更新为新 16 位哈希（不等于 `'4c9da30bd5001102'`），`test_every_local_import_is_hashed_or_explicitly_excluded` 及引用 `code_version` 的跨模块单测（`test_theme_basket_store.py:1028`、`test_theme_baskets_m1_taxonomy.py:342`）通过；全部改动 `.py` 文件通过 `ast.parse(..., feature_version=(3, 10))`。
3. 全部防篡改、回滚与部分冻结负例测试（`test_prosperity_store.py` `NEW.board_id=8`、`batch[5:]`、`board_id=6`、`keys[5]`、`initial[:5]`；`test_prosperity_run.py` `out.keys[5:]`、`batch[:6]`）附带目标 `board_type == 'quarter_final'` 前置断言并命中原异常路径通过。
4. 全套相关单测（`tests/test_prosperity_*.py`、`tests/test_momentum_board.py`、`tests/test_morning_report.py`、`tests/test_theme_basket*.py`）0 failed。
5. 本地真库只读快照冒烟（`/tmp/f2-smoke/`，主仓库 `data/market.db` 与 `data/prosperity.db` 前后 SHA256 逐字节不变）：
   - `scripts/prosperity_score.py --as-of 2026-11-21 ... --schemes F2` 退出码 `0` 且摘要含 `## F2 前 40`；
   - 预置 `/tmp/f2-smoke/quality/fundamentals-20261121T070000Z.json`（`after.as_of='2026-11-21T07:00:00Z'`, `ratio=0.96`），注入 `now=lambda: datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)` 与 `start_quarter='2026Q2'` 跑通 `2026-09-26` 季末冻结（10 张榜）+ `2026-11-21` live 周更（5 张榜）+ `pool_publisher` 写出 `prosperity_pool.json`（`criteria.scheme_id == 'F2'`，当前 `STALE_FISCAL_DAYS=175/270` 口径下 `ranked == 800`、`tier_cut == 160`、入池 **32 只**含 `ASML`，`load_bound_prosperity_pool` 绑定通过）；
   - 经 `prosperity_delivery.snapshot()` 生成零 WAL（`DELETE` 模式）副本后，运行 `scripts/prosperity_web.py` 退出码 `0`，HTML 含 `F2-w-2026-11-21` 与 `F2 最新周榜`、不含 `F0-`，单文件体积与 88 节外推体积均 `< 12,000,000` 字节；
   - 运行 `scripts/prosperity_health.py` 退出码 `0`，产出 `F2.html..F0.html` 5 份报告且 `summary.json` 中 `bh_family['family'] == 30`。

## 任务拆解（Tasks 1..4）

### Task 1: 注册 `F2` 方案并对齐 `code_version` 与五方案批次测试契约
- **Files:**
  - Modify: `terminal/prosperity/schemes.py`
  - Modify: `scripts/prosperity_score.py`
  - Test: `tests/test_prosperity_schemes.py`, `tests/test_prosperity_storage.py`, `tests/test_prosperity_store.py`, `tests/test_prosperity_run.py`, `tests/test_prosperity_archive.py`, `tests/test_prosperity_backup.py`, `tests/test_prosperity_score_cli.py`, `tests/test_theme_basket_store.py`, `tests/test_theme_baskets_m1_taxonomy.py`
- **Contract:**
  - `terminal/prosperity/schemes.py`：
    - `EXPECTATION_CAP = 0.20`（`L23`）
    - `_F2_CHANGES = (("2026-11-27", "生产主方案升级为 F2：rank_z + 预期族 .20（revision .15、surprise .05），8 个财报因子按 F1 的 8/9 等比缩放"),)`
    - `_F2_EXPECTATION = {"surprise": .05, "revision": .15}`
    - `_F2_WEIGHTS = tuple((f, _F2_EXPECTATION[f] if f in _F2_EXPECTATION else w * 8 / 9) for f, w in _F1_WEIGHTS)`
    - `SCHEMES` 保持前 4 键不变，末尾追加 `"F2": Scheme("F2", "融合主方案 v2（排名 z + 预期族 20%）", _F2_WEIGHTS, transform="rank_z", changes=_F2_CHANGES)`
  - `scripts/prosperity_score.py:114-131`：`_markdown(s)` 中 `lead = "F2" if "F2" in s["schemes"] else next(iter(s["schemes"]), "F2")`，覆盖表列头、Top 列表标题与点名样本列跟随 `lead`。
- **TDD Steps:**
  1. 先更新测试断言并运行确认 FAIL：
     - `tests/test_prosperity_schemes.py`：断言 `tuple(SCHEMES) == ("F1", "F1-rank", "F1-exfin", "F0", "F2")`、`F2` 各因子权重/家族和/`rank_z`/既有 4 方案哈希不变/`expectation == .21` 越界抛 `ValueError`；
     - `tests/test_prosperity_storage.py:19`：`len(batch) == 5` 且首尾为 `'F1'` / `'F2'`；
     - `tests/test_prosperity_store.py`：`L70,264,365` `4 → 5`；`L110` 触发器 `NEW.board_id=8`（前置 `assert len(old) == 5`）；`L156` `batch[5:]`（前置校验 5 张 `quarter_final`）；`L168,475` `[5:]`；`L189-190,197,204` `batch[5]` / `(keys[5],)`（前置校验 `quarter_final` & `'F1'`）；`L216,220` `initial[:5]` 与 `board_id=6`（前置校验 `board_id=6` 为 `('quarter_final', 'F1')`）；`L287,299` `initial[:5]` 与 `research_count == 15`；`L385` `initial[:5]`（确保覆盖 `F2` 冻结参数重估）；`L503-504` `5` 与 `10`；`L557` `15`；`L565` `save_batch(batch)[5]`（前置校验 `quarter_final`）；
     - `tests/test_prosperity_run.py`：`L49,78,262,297` `4 → 5`；`L92-93,128,178,212,240,265,300,302` 批长 `8 → 10`、`out.keys[5:]`（前置校验 `quarter_final`）、`len(finals) == 5`；`L148` `batch[:6]`（前置校验含恰好 1 张 `quarter_final`）；
     - `tests/test_prosperity_archive.py:121,137,156,169,177`（`4 → 5`, `8 → 10`）与 `tests/test_prosperity_backup.py:154`（`boards(d) == 5`）；
     - `tests/test_prosperity_score_cli.py:23-30`：断言 5 方案名单、默认输出含 `## F2 前 40`，并补 `--schemes F1` 回退标题断言。
  2. 修改 `terminal/prosperity/schemes.py` 与 `scripts/prosperity_score.py`；读取新 `code_version()` 并同步更新 `tests/test_theme_basket_store.py:1028` 与 `tests/test_theme_baskets_m1_taxonomy.py:342`；运行上述全部测试确认 PASS。
  3. 显式 `git add` 上述文件并 `git commit -m "feat(prosperity): register F2 rank_z scheme with 20% expectation weight"`。

### Task 2: 切换 `POOL_SCHEME_ID`、静态网页 `WEB_SCHEMES`、投递与体检报告主方案指针至 `F2`
- **Files:**
  - Modify: `src/data/prosperity_pool.py`
  - Modify: `src/data/prosperity_web.py`
  - Modify: `src/data/prosperity_delivery.py`
  - Modify: `scripts/prosperity_health.py`
  - Test: `tests/test_prosperity_pool.py`, `tests/test_prosperity_web.py`, `tests/test_prosperity_web_cli.py`, `tests/test_prosperity_morning.py`, `tests/test_prosperity_delivery.py`, `tests/test_prosperity_health.py`, `tests/test_prosperity_health_cli.py`
- **Contract:**
  - `src/data/prosperity_pool.py:30`：`POOL_SCHEME_ID = 'F2'`（同步模块 docstring）。
  - `src/data/prosperity_web.py`：`WEB_SCHEMES = ('F2', 'F1', 'F1-rank', 'F1-exfin')`（`L19`，同步行尾注释说明移出 `'F0'` 保 4 方案体积）；`_pool_list` 链接文案改为 `{escape(page.scheme_id)} 最新周榜`（`L299`）；无榜提示改为 `未标入池：库中无 {escape(POOL_SCHEME_ID)} live 周榜`（`L333`）。
  - `src/data/prosperity_delivery.py`：`web_caption` 改为 `景气榜 {as_of} · {POOL_SCHEME_ID} STRICT {strict} / FULL {full} · 入池 {pool}`（`L145`）；基线通知改为 `自动发送 {md_escape(POOL_SCHEME_ID)} 体检报告`（`L471`）；冻结体检调用与发送改为 `'--schemes', POOL_SCHEME_ID`、`prosperity-health-{POOL_SCHEME_ID}-{date}.html`、`report_dir / f'{POOL_SCHEME_ID}.html'`、`{POOL_SCHEME_ID} 体检报告 · 冻结 {latest_freeze}`（`L485-488`）。
  - `scripts/prosperity_health.py`：更新 `L12` docstring 为全部 5 个注册方案；`DEFAULT_SCHEMES = ('F2', 'F1', 'F1-rank', 'F1-exfin', 'F0')`，`BH_SCHEMES = DEFAULT_SCHEMES`（`L39-42`）。
- **TDD Steps:**
  1. 先更新上述 7 个测试文件断言并运行确认 FAIL：
     - `tests/test_prosperity_pool.py`：榜夹具切到 `'F2'`，断言拒收 `'F1'` 与 `'F0'` 周榜；
     - `tests/test_prosperity_web.py`（`L26-28,82,104-110,169,264-272,304-306,378,416`）与 `tests/test_prosperity_web_cli.py:38`（补 `id="F2-w-2026-10-03"` 与 `'F0-' not in html`）：切 `'F2'`、用 `dataclasses.replace` 保留缺失家族 `'—'` 测试；
     - `tests/test_prosperity_morning.py:14,118-120`：切 `scheme_hash(SCHEMES[POOL_SCHEME_ID])`；
     - `tests/test_prosperity_delivery.py`：`L112` 切 `SCHEMES[POOL_SCHEME_ID]`、`L169` `FakeRun` 写 `F2.html`、`L219` 验 `'自动发送 F2 体检报告'`、`L226` 验 `'景气榜 2026-10-03 · F2 STRICT 3 / FULL 6 · 入池 4'`、`L272,275` 验 `'F2'`；
     - `tests/test_prosperity_health.py:268,637-639,657,663,722-723`（`_f1_weekly` 切 `POOL_SCHEME_ID`，补 `SCHEMES['F2']` `short_history` 与 5 方案 `family == 30`）与 `tests/test_prosperity_health_cli.py:43-44,70-73`（5 方案顺序、`family == 30`、`--schemes F2` 子集运行）。
  2. 修改上述 4 个生产/脚本文件，确认 `code_version()` 未二次改变，运行全套景气/动量/晨报/主题篮子单测确认 PASS。
  3. 显式 `git add` 上述文件并 `git commit -m "feat(prosperity): switch pool, web and health delivery pointers to F2"`。

### Task 3: 同步更新北极星、架构与运行手册文档
- **Files:**
  - Modify: `docs/design/prosperity-engine-north-star.md`
  - Modify: `ARCHITECTURE.md`
  - Modify: `docs/runbooks/prosperity-weekly.md`
- **Contract:**
  - `docs/design/prosperity-engine-north-star.md`（`L102,114,122-129,164,183,208,211,213-214,220,236,316,361,366`）：同步打分流程（缩尾 z / 排名 z）、参数包、方案注册表（`F2` 为主方案、`F1/F1-rank/F1-exfin/F0` 为对照，预期族上限 `≤ .20`）、冻结每季 `5+5` 张榜、精选池/网页（4 方案无 `F0`）/体检（30 项检验，M13 发 `F2`）/动量榜成员来源。
  - `ARCHITECTURE.md:62,202` 与 `docs/runbooks/prosperity-weekly.md`（`L46-49,58-59,74-75,79,131,135,143,172,186,209,222-224,278,310`）：同步当前主方案 `F2`、每批 5/10 张榜、网页 4 方案、体检 5 方案，并按手册既有惯例注明 `verify_freezes.py` 与 `verify_pool_days.py` 两个历史归档脚本仅适用于旧 4 方案 / `F1` 池版本。
- **TDD Steps:**
  1. 按行核对并更新三份文档，保留历史里程碑记录不篡改。
  2. 运行 `tests/test_prosperity_schemes.py` 与 `tests/test_prosperity_archive.py` 确认 PASS 且 `code_version()` 未变。
  3. 显式 `git add docs/design/prosperity-engine-north-star.md ARCHITECTURE.md docs/runbooks/prosperity-weekly.md && git commit -m "docs(prosperity): align north star, architecture and runbook with F2 main scheme"`。

### Task 4: Python 3.10 语法门控与本地真库只读快照全链冒烟验证
- **Files:**
  - Read-only inputs: `/Users/owen/CC workspace/Finance/data/market.db`, `/Users/owen/CC workspace/Finance/data/prosperity.db`
  - Ephemeral output: `/tmp/f2-smoke/`（验证后清理，不入 git、不碰主库）
- **Contract:**
  - 全部被改 `.py` 文件通过 `ast.parse(..., feature_version=(3, 10))`。
  - 主仓库 `data/market.db` 与 `data/prosperity.db` 运行前后 SHA256 完全一致。
- **TDD / Verification Steps:**
  1. 跑 Python 3.10 AST 语法门控确认全过。
  2. 在 `/tmp/f2-smoke/` 经 `prosperity_delivery.snapshot()` 建立零 WAL（`DELETE` 模式）只读副本，预置 `quality/fundamentals-20261121T070000Z.json` 并注入 `now=2026-11-21T09:00:00Z`，跑通 `prosperity_score.py`、`run_week(saturday='2026-11-21', mode='live', start_quarter='2026Q2', publishers=(pool_publisher(...),))`、再经 `snapshot()` 转零 WAL 后跑 `prosperity_web.py`、`prosperity_health.py` 与 `load_bound_prosperity_pool`，逐项核验退出码、入池 32 只名单（含 `ASML`）、网页无 `F0` 且绑定 `F2 最新周榜`、88 节外推体积 `< 12 MB`、`bh_family['family'] == 30`。
  3. 校验主仓库两库 SHA256 未变、清理 `/tmp/f2-smoke/` 并确认 worktree `git status --porcelain`（除已提交计划外）干净。
