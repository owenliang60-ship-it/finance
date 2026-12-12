# 景气 M9 周更运行与恢复（含 M10 精选池发布）

M9 已部署（2026-10-26 装周六 16:30 / 20:30 两条 cron）。M10 精选池随 live 周更发布。

## 入口与所有权

`market.db` 只读；云端 `data/prosperity.db` 是生产结果库。
本地验收使用独立的 `prosperity_research*.db`。每个结果库旁的
`<db_path>.state/` 保存候选证据和运行记录，不能与其他库混用。

云端所有手动与 cron 运行通过 `scripts/run_prosperity.sh`。
该入口检查继承的 job/resource 锁；直接调用时由 `cron_wrapper.sh`
获取 `finance_prosperity` 和 `market_db_writer` 两把锁。
不要直接并发运行写同一结果库的 Python CLI。

```bash
# 云端本周六（默认），只在部署获批后执行
scripts/run_prosperity.sh
# 云端历史重建，默认只到上周六
scripts/run_prosperity.sh --rebuild-chain
# 历史补跑只写库，不发布
scripts/run_prosperity.sh --as-of 2026-10-17
```

cron 使用计划中的周六 16:30 / 20:30 CST 两个条目。所有 replay 入口拒绝
本周和未来日期。`--live` 只接受本周六；不补造已经错过的 live 观察时间。

## 本地真实验收

先确认本周基本面任务结束，再取质量报告，最后 pull 市场快照。
记录快照 SHA256 和 UTC 时刻，确认报告 `after.as_of` 不晚于快照。
以下命令的日期、路径、时间和哈希必须来自本次实际快照，不照抄示例值。

```bash
"/Users/owen/CC workspace/Finance/.venv/bin/python" scripts/prosperity_weekly.py \
  --live --market-db /absolute/path/to/fixed-market.db \
  --observed-at ACTUAL_SNAPSHOT_ISO_UTC --snapshot-sha256 ACTUAL_SHA256 \
  --quality-dir /absolute/path/to/quality --db /tmp/prosperity_research_m9.db
```

验收脚本在 `reports/prosperity/m9-scheduler-20261024/`：
`acceptance.py` 校验每次八榜/四榜落库后读回等于内存结果，记录峰值 RSS、耗时、体积；
`verify_freezes.py` 不导入景气内核，逐季复核候选证据、首次达标日和 60 个源库财季日期。
它不声称独立重做所有 M4 成员资格判定。它按旧规则（第 60 天起覆盖率 ≥95%、第 80 天强制）核对，
只适用于 `code_version` 13e5f9d5 及更早的冻结链。新日历的独立核对用
`reports/prosperity/freeze-calendar-20261113/verify_freezes.py`（只用标准库，不导入引擎；
做法见 `docs/plans/2026-11-13-prosperity-freeze-calendar.md` Task 3）：
`python3 -I reports/prosperity/freeze-calendar-20261113/verify_freezes.py --db <prosperity.db> --market-db <market.db> --version <code_version> --out verify.json`，
通过打印 `PASS: 21 quarters`，任何一季日期、决定、覆盖率或季末榜不符即打印 `FAIL` 并退出 1（注：该历史归档脚本硬编码校验旧 4 方案版本，仅适用于 `4c9da30bd5001102` 及更早的四方案冻结链；5 方案 `F2` 版本每季为 5 周榜 + 5 季末榜）。

## 季末冻结日历（2026-11-13 Boss 拍板，新 `code_version` 起生效）

- 每个自然季度最后一个周六冻结上一财季：2026Q3 → 2026-12-26，2026Q4 → 2027-03-27，
  2027Q1 → 2027-06-26，2027Q2 → 2027-09-25。每季只有这一个候选周六。
- 覆盖率照算，写进候选记录的 `coverage`，不推迟冻结；候选记录的 `decision` 为 `calendar`。
- **漏冻补冻**：冻结周门控不过（rc 3）时这周不出榜，沿用旧榜并标 stale。
  下一个出榜的周六先重建冻结链，把错过的季度按计划日回放冻结（例：12-26 rc 3，
  2027-01-02 live 先补出 12-26 的 5 张 replay 周榜 + 5 张季末榜，`frozen_at` = `2026-12-27T00:00:00Z`），
  再出本周 5 张 live 周榜（用 12-26 的参数包）。不需要人工操作，也不要为补冻删除候选记录。
  补冻的季末榜 mode = replay，体检报告随补冻那一周投递。
- 补冻回放本身输入健康不过时 `rebuild_freeze_chain` 返回 6，之后每周都会先卡在这一季，按下表 6 号处理。

## 故障与恢复

| 退出码 | 含义 | 处理 |
|---|---|---|
| 0 | 计算成功并已发布（`published` / `already_published`）；不传 `--pool-path` 时为 `publication_not_configured` | 只有 `published` 或 `already_published` 才表示池文件是本周的 |
| 3 | 输入/基本面硬门控失败 | 修复输入证据后重试，不降低门槛。基本面质量报告按文件名时间戳倒序，取快照前（`after.as_of` 不晚于 cutoff）最新一份判定；更早的通过报告不能掩盖它的失败。倒序扫描中，在定论那份之前遇到损坏报告即为 unknown；比它更旧的损坏报告不影响结果。手工生成的报告必须沿用 `fundamentals-YYYYMMDDTHHMMSSZ.json`（UTC）命名 |
| 4 | 日期、模式或参数错误 | 更正参数；当前周只能 live |
| 5 | 已计算、发布未确认 | 同周重试只发布，不重算。池发布常见原因：`liquidity_window_short` / `liquidity_prices_stale`（SPY 交易日不足 90 天或最后交易日滞后超过 7 天，先查 06:30 价格任务）、`pool_ranked_coverage_below_floor`（周榜可排名覆盖率 <90%；周榜已冻结，**同周重试不会好**，只能等下周或回北极星讨论门槛，不要反复重跑）、`pool_liquidity_coverage_below_floor`（90 日窗口内某一天有合法成交额的成员 <90%；价格缺失导致，**补齐价格后同周重试可以成功**）、磁盘错误。池文件此时是上一版，或本周已校验的新版（`os.replace` 后目录 fsync 或 `mark_published` 失败）；读取端不会看到半写文件 |
| 6 | 重建、空间、证据、恢复或运行故障 | 查 `.state/runs/` 的 error，保留候选记录。stdout 结果含 `backup_error` 时，榜已落库，投递已照常执行（结果里有 `delivery` 段），只是运行后备份失败：看 stderr 的 `post_run_backup_failed`（空间不足时附可归档版本提示），修复后下次运行会补备份。运行后备份失败不覆盖 5 / 7；运行前备份失败仍为 6 且不进入计算 |
| 75 | job/resource 锁忙 | 等待下一次入口，不并发绕过锁 |

候选记录完整且未达标时直接复用。达标但十榜（5 周榜 + 5 季末榜）未提交时，按记录中的原
mode/cutoff/source_evidence 准备十榜，逐榜比 M8 内容哈希。
`recovery_input_changed` 表示输入已改变，停止该季及后续写入。
恢复原始来源后再重试；不能删除候选记录来绕过此检查。

live 冻结周例外：达标但十榜未提交的 live 候选记录，当天重试仍按原 cutoff 恢复。
过了当天（例如下周 live 运行重建冻结链），且该日库内无榜时，
下一次运行自动把它改名为 `<原名>.live-abandoned`，再按 replay 重判该日。
改名文件是无害留痕；按版本归档只搬 `.json`，旧版本移走后它仍留在源状态目录。
`replay` 候选记录永不自动退役，仍禁止删除。

损坏、错版本、错方案或校验失败的候选记录会阻断恢复。
用匹配的备份集合恢复数据库和状态目录。普通发布异常会回滚原副本；
若进程被杀后留下 `<db>.publish-pending`，先读取其中的 stage 路径，
核对保留的 old/new 副本并恢复完整集合，再清除标记，不能仅删标记继续写。

## 备份与拉取

正式入口在运行前、成功计算后制作匹配备份。每个源库按库与候选状态去重，
保留最近两个不同状态的最新一套。状态 = 解压后数据库 SHA256 + `state/candidates/` 文件哈希；
gzip 字节和 `state/runs/` 不计入。所以同周无变化的重跑不会把写入前的恢复点挤掉。
快照使用 SQLite backup API，包含 WAL 已提交内容；每套包含 gzip 压缩的数据库
（`database.sqlite.gz`，约原体积 28%）、状态目录和哈希清单。清单同时记录压缩前的
SHA256，校验和发布时先解压再核对，再跑 quick_check。
候选记录与数据库必须一起恢复。空间不足时不备份也不进入计算。

`sync_to_cloud.sh --pull` 会拉取云端结果库与状态。云端尚无结果库时显式跳过。
下载校验 SHA256、SQLite quick_check 和候选记录后发布；本地库被占用、WAL 非空或
存在未完成发布标记时拒绝替换。旧有效副本保留。

## 按版本归档（D5）

云端只保留两个 `code_version`：当前版本，和最近写过 live 周榜的另一个版本。
更早的版本归档到本地后再从云端移除。榜单内容不改写，只换存放位置。
cron 和周更入口都不会移除任何数据。空间不足时周更退出 6，日志和 Telegram 报警
列出可归档版本与预计释放空间。

1. 云端导出（只读源库）：
   `python scripts/prosperity_archive.py export --db data/prosperity.db --version <V> --out data/prosperity-archive/<V>`
2. 拉回本地，在本地副本上校验：
   `python scripts/prosperity_archive.py verify --manifest <本地目录>/manifest.json`。
   校验库文件与状态文件 SHA256、各表行数、每张榜经 M8 读回后的 `content_hash`，
   通过后在清单上标 verified。
3. 把已校验的 `manifest.json` 传回云端原目录，**Boss 确认后**执行：
   `python scripts/prosperity_archive.py remove --db data/prosperity.db --manifest data/prosperity-archive/<V>/manifest.json --backup-dir data/prosperity-backups`。
   移除前持 `finance_prosperity` 锁，重新核对云端行与清单一致，并先做一次完整备份。
   然后在单个事务里删除该版本的行，随后执行 VACUUM，再删除该版本的候选和运行记录。
   当前版本和上一个 live 版本会被拒绝。
4. 云端 `data/prosperity-archive/<V>` 在本地归档确认保存后可另行清理，需 Boss 确认。

本地归档库与 M8 同 schema，可用 `ProsperityStore` 只读打开。
实测（21 季单版本，307 MB，M 系列本机）：export 168 s，verify 151 s，remove 156 s，
峰值 RSS 约 0.68 GB；移除后库为 0.1 MB，移除前备份 97 MB。

## 发布边界（M10 起）

- cron 入口 `run_prosperity.sh` 固定传 `--pool-path data/pool/prosperity_pool.json`。
  live 周更算完五张周榜后，发布挂点读 F2 周榜与 `market.db` 价格，生成池文件，
  全部挂点成功后才 `mark_published`。
- `--as-of` 与 `--rebuild-chain` 不调用挂点，不写池文件。
- 直接运行 `scripts/prosperity_weekly.py` 不传 `--pool-path` 时不发布（本地验收即如此）。
- 选池规则：F2 周榜第一档（排名 ≤ ceil(可排名数 / 5)）∩ STRICT/FULL ∩ 近 90 个 SPY 交易日里至少 31 天（超过 30 天）进当期主池成员当日原始成交额前 100，
  合格的全进池（北极星 §4.1，2026-11-27 起）。读取用 `src/data/prosperity_pool.load_prosperity_pool`，
  不可用原因四种：`prosperity_pool_missing` / `_criteria_mismatch` / `_stale` / `_invalid`。
  能读原榜的读取端另调 `board_mismatch(pool, stored)` 核对池文件自报的榜级计数与切点，
  再逐成员对照原榜核对排名和评级（`board_mismatch` 不查成员，北极星 §4.1）。
  2026-11-27 起 `criteria.liquidity` 改为 `top_dollar_volume_days`（90 日 ≥31 天），且生产主方案升至 `F2`；此前按旧规则或旧 `F1` 方案生成的池文件读取时报 `_criteria_mismatch`（预期）。注意区分两类升级：① **同主方案仅改选池规则**：可经 Boss 确认后按下方重建方法对已落库的同方案最新 live 周榜刷新一次池文件；② **首次升级 `F2` 主方案（新 `code_version`）切换**：旧 `code_version` 下库内无 `F2` live 周榜，调新版 `build_pool` 会报 `pool_source_invalid`，且 `--rebuild-chain` 只产出 `replay`/`quarter_final` 榜、不能发布实盘池，必须等新 `code_version` 落库首张 `F2` live 周榜并发布绑定通过的 `F2` 池文件后，晨报 `0d` 才恢复可用。无缝切换窗口为**周六 08:00 晨报发出后、16:20 前**完成云端代码更新（**切勿在周六 09:00–16:15 共锁窗口手动跑 `run_prosperity.sh --rebuild-chain` 抢占 `market_db_writer` 锁**，以免阻塞 14:00 基本面质量报告），直接交由当晚 16:30 `run_prosperity.sh` 在质量门控通过后自动补建 21 季冻结链并产出首张 `F2` live 周榜与池文件（周日/周一无晨报，周二 08:00 零断档）；若提前在周日/周一空闲时段手动预跑 `--rebuild-chain`，则周二至周六 08:00 晨报 `0d` 按设计 fail-closed 显示 `prosperity_pool_criteria_mismatch`，直至周六 16:30 首张 `F2` live 周榜发布（不影响晨报其余段落）。
- 周榜一旦标记已发布，同周再跑只返回 `already_published`，**不会检查或重写池文件**。
  发布后池文件被删或损坏，读取端会报 `prosperity_pool_missing` / `_invalid`（fail-closed，不会读到错数据）；
  手动重建方法（仅适用于**本周 `F2` live 周榜已落库后**池文件丢失或损坏的补救）：在云端用 `liquidity_top_days` + `build_pool` + `publish_prosperity_pool` 对本周已落库的 `F2` live 周榜手动重建，需 Boss 确认。
- 前 100 天数（`top100_days`）在发布时读当时的 `market.db`，不随周榜冻结。同一天内重试结果相同（正常周六与同次运行的 M16 动量榜读同一份行情，恒满足 `U70 ⊆ 选池准入`）；
  隔几天手动重建或事后核对时，若期间 `as_of` 之前的价格被回补或修正，成员或天数可能与当周已写出的文件略有不同。
- M13 起，live 周发布成功后在同一次运行里投递网页到 Telegram 私聊，见文末「Telegram 投递（M13）」。

### 首次发布核对（2026-11-07，M10 A9 + 第一档规则）

main `1d35d702`（2026-11-02 push）第一次把发布挂点和第一档规则带到云端。云端此前停在 `ab572de`。全部只读：

1. 11-03 06:25 自动 pull 之后：`git log -1` 为 `1d35d702` 或更新；`code_version` 仍为 `13e5f9d5183f1b8e`；`bash -n scripts/run_prosperity.sh` 无输出。
2. 11-07 16:30 之后：`logs/cron_prosperity.log` 当次 OK；`prosperity_weekly.py` 打印的 JSON 里 `"detail": {"publication": "published"}`（`src/data/prosperity_run.py:332`）。
3. `load_prosperity_pool()` 返回 `available=True`；`criteria.tier == {'tiers': 5}`；`coverage.tier_cut == ceil(coverage.ranked.covered / 5)`；`selected` 约 20–35（10-31 回放为 36）。
4. `data/prosperity.db` 里 `publication` 表有 as_of 2026-11-07 的四张周榜（`SELECT COUNT(*) FROM publication p JOIN board b ON b.board_id=p.board_id WHERE b.as_of='2026-11-07' AND b.board_type='weekly'` = 4）。
5. 20:30 那次运行的 JSON 是 `"publication": "already_published"`（`prosperity_run.py:325`）。

任一项不符：不重跑、不手动发布，先记录现象再报 Boss。

## 体检报告（M12，本地）

每个方案一份固定格式 HTML（北极星 §4.3 八章 + 附录）和一份 `summary.json`。两个库只读，
只写 `--out` 目录。不进 `code_version`，不装 cron，不发 Telegram（云端生成与投递属 M13）。

```bash
PY="/Users/owen/CC workspace/Finance/.venv/bin/python"
mkdir -p /tmp/health
(cd "/Users/owen/CC workspace/Finance" && ./sync_to_cloud.sh --pull)  # 先拉云端 market.db（本地只是副本）
"$PY" scripts/sync_prosperity.py --db /tmp/health/prosperity.db        # 云端结果库快照（约 170 MB 压缩包）
sqlite3 "/Users/owen/CC workspace/Finance/data/market.db" ".backup /tmp/health/market.db"   # WAL 安全副本，固定输入
"$PY" scripts/prosperity_health.py --db /tmp/health/prosperity.db \
  --market-db /tmp/health/market.db --out /tmp/health/out            # 默认 F2,F1,F1-rank,F1-exfin,F0
```

| 退出码 | 含义 |
|---|---|
| 0 | 已写 `<方案>.html` 与 `summary.json` |
| 3 | 库文件不存在、某方案在该 `code_version` 下没有季末冻结榜，或 `market.db` 没有 SPY 价格（不写任何文件） |
| 4 | 方案名不在注册表，`--out` 是已存在的非目录，或输入库带非空 WAL（传 `sqlite3 .backup` 做的自包含快照） |
| 6 | 运行期间某个输入库被改写（运行前后 SHA256 不同），不写任何文件；对固定副本重跑 |

怎么读：
- 头部三条说明固定：不作上线门槛；价格收益不含分红；期数约 20、区间宽。先看头部的已满期数和收益覆盖率。
- 第 1 章五档超额与 Q1−Q5 的区间用 Newey-West，lag 按实际重叠期数算（真实数据 1/2/3 季 = 1/2/3）。
  `p_bh` 是跨方案 BH-FDR，检验族固定 30 项（5 方案 × 3 持有期 × 价差与 IC），没有 p 值的项按 1 计入并显示 UNKNOWN。
  `--schemes` 只决定输出哪几份 HTML，检验族始终包含全部 5 个方案，所以单出 F2 的 `p_bh` 与全量运行相同。
- 第 3 章对照组只用共同有效期（动量从 2022-03 起才有），p 值是描述性的。
- 附录 D 列出每条拆股记录的处理状态；`unresolved` 跨过的收益在附录 A 里记 `split_unresolved`。
- 独立核对与复权敏感性：`reports/prosperity/m12-health/verify_health.py`（不 import 项目代码）。它只对应 2026-11 验收口径，不含后续新增的 `ignored` 状态（比例 < 1.05 的拆股记录）与市值旁证（`historical_market_cap` 识别未记录拆股）。

## 网页榜单（M11，本地）

一个纯静态 HTML：4 个网页方案（`F2 / F1 / F1-rank / F1-exfin`，移出 `F0` 以守住 12 MB 预算）的最新 live 周榜加全部季末冻结榜，所有行都在，约 10 MB。无脚本，用页首目录切换方案和期数。
库只读，只写 `--out`。不进 `code_version`，不装 cron，不发 Telegram（云端生成与投递属 M13）。

```bash
PY="/Users/owen/CC workspace/Finance/.venv/bin/python"
mkdir -p /tmp/web
"$PY" scripts/sync_prosperity.py --db /tmp/web/prosperity.db              # 云端结果库快照，自包含无 WAL
scp aliyun:/root/workspace/Finance/data/pool/prosperity_pool.json /tmp/web/  # 池文件不随任何同步脚本到本地
"$PY" scripts/prosperity_web.py --db /tmp/web/prosperity.db \
  --out /tmp/web/prosperity-web.html --pool /tmp/web/prosperity_pool.json    # --pool 可省略
```

池文件和库快照要在同一次拉取：库里有了新一周的周榜而池文件还是上周的，页面会写"未标入池：池文件与本榜不符（as_of）"，不标入池。

| 退出码 | 含义 |
|---|---|
| 0 | 已写 HTML。`--pool` 读不到或不是合法 JSON 不算错误，F2 最新周榜榜头写原因 |
| 3 | 库文件不存在，或该 `code_version` 下没有任何榜 |
| 4 | `--out` 是目录或父目录不存在；`--out` 是库、库的 `-wal`/`-shm`/`.state` 或 `--pool` 本身（硬链接、大小写或 Unicode 写法不同也算，`--db` 是符号链接时按真实路径判断）；库带非空 WAL（传自包含快照） |
| 6 | 运行期间库被改写（读前读后 SHA256 不同），不写文件 |

怎么读：
- 页首目录之前是"精选池"一节（2026-11-09）：按景气排名列出全部成员，行取自 F2 最新周榜的入池标记。
  池文件没绑定时这一节只写原因；库里没有 F2 live 周榜时没有这一节。
- 只有 F2 最新周榜标入池（✓ 与前100天数 `xx/90`）。池文件必须和这张榜完全对得上：as_of、criteria、code_version、来源哈希、
  股票池、可排名数、第一档切点、合格数，以及每个成员的排名与评级。任一项不符就整张榜不标，榜头写"未标入池：原因"。
- 本地快照常常超过 8 天，所以网页不查池文件新鲜度；入池标记只说明池文件属于这张榜，榜头会写明这一点。
- 库里没有 F2 live 周榜时（例如重建冻结链后、第一个 live 周六前），页首写"未标入池：库中无 F2 live 周榜"。
- 整张榜都是近似 PIT（回放出来的季末榜）时，榜头写"本榜全部为近似 PIT"，行内不再逐行标。
- 独立核对：`/usr/bin/python3 -I reports/prosperity/pool-top100-days-20261127/verify_pool_days.py --db … --market-db … --html … --pool … --code-version <页首的 code_version> [--momentum …]`
  （只用标准库，不 import 项目代码；注：该历史归档脚本仅适用于旧 4 方案 / `F1` 池版本；更早的历史归档脚本 `reports/prosperity/m11-web-20261102/verify_web.py` 仅适用于 `2026-11-21` 及以前旧 30 日规则页面）。
  输出 `checked N rows, M pool days, L pool list rows, U u70 symbols; differences: K`，L 是页首精选池的行数。

## Telegram 投递（M13）

live 周更发布成功后（`publication` 为 `published` 或 `already_published`），`prosperity_weekly.py` 在同一把锁里调用
`src/data/prosperity_delivery.py` 的 `deliver_week`。cron 入口固定传 `--delivery-dir data/prosperity-delivery`。
replay 模式（`--as-of`、`--rebuild-chain`）也接受这个参数，但不投递。

发到私聊（`TELEGRAM_CHAT_ID`）的内容：
1. 网页附件 `prosperity-web-YYYYMMDD.html`，说明一行：日期、F2 STRICT/FULL 只数、入池只数；超过 12 MB 时加告警，超过 45 MB 不发。
2. 精选池进出文本：与最近一份有成员记录的台账比较；末行 `当前（N，按景气排名）` 列出全部成员（2026-11-09）。
   池文件不可用或不是本周时只写原因，不比较，也不列成员。
3. F2 体检报告 `prosperity-health-F2-<冻结日>.html`：库里 F2 最新季末冻结榜晚于上次发送（或基线）的冻结日时才发，
   包括回放出来的较早冻结和连续失败后的补发。`code_version` 变了就把最新冻结当新的发一次。
4. 动量2号榜单文本（M16，2026-12-08 升级为「动量2号」，`scoring='mom2'`，`schema_version=2`）：14 周（70 交易日）`E70` 按 20/25/30D WLS 加速分 `m2_ens` 排名前 `board_top_cut` 名（`min(ceil(|U70|/5), ceil(|E70|/2))`），行内展示 `#名次 代码 得分 14周涨幅 UDV`，精选池成员标 ★。
   标题行写有效、不可用、上涨合格及 70 日过半 Top100（含不可用成员）的只数。池不可信时不标 ★。
5. 景气动量精选文本（M16）：直读 `momentum-<YYYYMMDD>.json` 的权威 `selection` 段（新进点火 / 锁仓续持 / 本周退出，最多 10 只；首周冷启动明示提示），强校验 `pool_binding` 绑定本周 F2 精选池与 `code_version`。池文件缺失或过期时降级发送"池文件不可用"；若为错池（`criteria_mismatch` / `board_mismatch` / `as_of_mismatch` 或 `pool_binding` 不符），`combo_text` 拒发且不记台账，待换回正确池后 20:30 补发。
   精选池成员无法评分时，单列 `未评分（n）: 代码（中文原因）`，不代表没涨。

台账每一项记 `code_version`（两条动量文本另记 `scoring: 'mom2'`）。同一周升级引擎或升级动量打分口径后，对应项按新版本成对重发一次。
`--db`、`--market-db`、`--pool-path` 不能放在投递目录里（结束时会删 `tmp/` 和旧的 `out/`），否则 rc 4。

投递只读：先给 `prosperity.db`（发体检报告时加 `market.db`）拍 `.backup` 快照，再用子进程调用 M11/M12/M16 三个 CLI。
M16 的动量 CLI 读 `prosperity.db` 快照，对 `market.db` 只读直连、不拍快照（任务持有 `market_db_writer` 锁，没有并发写）。
快照放 `data/prosperity-delivery/tmp/`，用完就删；拍之前跑 `check_space`。

```
data/prosperity-delivery/
  ledger/YYYY-MM-DD.json   每周一份，一直保留：items.web / items.pool_text / items.health / items.momentum_text / items.combo_text、pool_members
  out/YYYY-MM-DD/          生成的网页、体检报告与 momentum-YYYYMMDD.json，只留最近 2 周；
                           晨报 0d 读本周的 momentum-YYYYMMDD.json（只读）
```

| rc | 含义 | 处理 |
|---|---|---|
| 0 | 周榜已发布；投递完成或本周已投递（`delivery.status` = `delivered` / `already_delivered`） | 无 |
| 7 | 周榜已发布，投递失败（`delivery.error` 写阶段和原因，token 已脱敏） | cron 告警。20:30 那次自动补发缺的项。两次都失败：下周会照常发最新网页；进出文本以有成员记录的上一周为准；体检报告下周补发。急用时按上面两节在本地生成 |

投递语义是“至少一次”：发送成功后台账写入失败，或客户端超时而服务器已收到，会重复发一份。

首次投递：台账为空时 `health` 记基线（当前最新冻结日），不发体检报告；JSON 输出的 `delivery.baseline` 写这个日期。
首次投递必须在下一次冻结（新日历下 2026Q3 为 2026-12-26）之前成功。做不到时，在首次投递前手工写 `ledger/<上周六>.json`：
`{"as_of": "<上周六>", "items": {"health": {"freeze_as_of": "<上一个冻结日>", "baseline": true, "code_version": "<当前>"}}}`。

### 动量榜（M16）排查

两条 M16 文本共用一次 CLI 运行。CLI 失败时两条都不发、不记台账，`delivery.error` 以 `momentum:` 开头，其余三项不受影响。

| `delivery.error` 里的原因 | 含义 | 处理 |
|---|---|---|
| `momentum_prices_stale` | SPY 最后交易日早于榜单日 3 天以上（正常是周五，差 1 天；周四、周五连休差 3 天）。比精选池的 7 天严：周三起价格断更就不出榜 | 先查 06:30 价格任务；价格补齐后 20:30 或手动重跑会补发 |
| `momentum_window_short` | SPY 日历不足 71 个交易日 | 行情库异常，查 `daily_price` |
| `momentum_coverage_below_floor` | 有效股票不足主池 90% | 多为价格缺口；补齐价格后重跑。不要改门槛 |
| `weekly_board_missing` | 快照里没有本周 F2 live 周榜 | 不应出现（投递前已取到周榜）；查 `code_version` |
| `momentum_chain_gap: <a> -> <b>` | 同 `code_version` 的 F2 `live` 周榜链存在间隔 `!= 7` 天的缺周 | 绝不自动空仓冷启动；先核对缺周原因，若因某周停发需按 Boss 确认决定是否升 `code_version` 或补录后再重跑 |
| `momentum_pool_unreplayable: <as_of>` | 链上某历史周的 F2 池覆盖率 `< 90%` 或流动性窗口不足 | 补齐该周行情后重跑；不降级跳过历史周 |
| `momentum_chain_week_failed: <as_of>` | 链上某历史周动量行情过期/窗短/覆盖率不足 | 补齐对应交易日行情后重跑 |
| `momentum_payload_invalid` | JSON 不是本周的或结构/自洽校验失败 | 删 `out/<周六>/momentum-*.json` 后重跑。删后到重跑写出前，晨报 0d 显示"动量榜尚未生成" |
| `prosperity_pool_criteria_mismatch` / `pool_board_mismatch` / `pool_as_of_mismatch` / `momentum pool_binding` | 池文件与本周 F2 榜或动量 JSON 绑定不符 | `momentum_text` 无星标照发，`combo_text` 拒发不记台账；修好池文件后 20:30 或手动重跑仅补发 `combo_text` |
| `message_too_long` | 消息超过 4096 字符 | 当前主池规模下不会出现；若未来主池大幅扩容触发超长，回北极星讨论 |

**冷启动与缺周说明**：不维护外部 `state.json`，每次由 `scripts/momentum_board.py` 从当前 `code_version` 下最早一张 F2 `mode='live'` 周榜开始流式确定性重放（自动忽略 `mode='replay'` 季末榜）。首次升级 `code_version` 时该版本只有本周 1 张 `live` 榜（`chain.weeks == 1`），属于正常首周冷启动（无上周锁仓续持），周六精选消息与晨报 0d 副标题均会明示「首周冷启动」。

消息里"不可用"的股票不参与打分。原因在 JSON 的 `boards.14w.unavailable` 里逐票列出：`price_gap`（窗口内缺收盘价）、
`split_unresolved` / `split_suspect`（拆股三态未决）、`volume_missing`（单日缺成交额，但 71 日收盘价有效时保留在 `trend_ok` 中，老仓可继续锁仓）、`no_price`。

单独运行（本地，两库只读）：

```bash
python scripts/momentum_board.py --db data/prosperity.db --market-db data/market.db \
  --code-version <当前> --as-of <周六> --out /tmp/momentum.json
```

（注：`mom2` 结构、打分、绑定与选择不变量由共享函数 `momentum_board.check_header` / `check_board` / `check_pool_binding` / `check_selection` 校验；5 周真库只读验收脚本见 `reports/prosperity/mom2-acceptance-20261209/replay_check.py`。）

CLI 退出码：0 已写出；4 `--out` 无效（是目录、父目录不存在，或与 `--db` / `--market-db` 及其 `-wal` / `-shm` / `.state` 是同一个文件）；6 其他失败，什么都不写。

## 晨报试运行段（M14）

晨报 08:00 在 0b 成交集中度之后显示"0d. 景气动量精选池（试运行）"。Premium 照旧驱动 🔴；原 0c 选股罗盘已于 2026-11-10 删除（Boss），编号 0d 不变。
2026-12-08 Boss（OWE-48）：动量榜升级为「动量2号」（`scoring='mom2'`，`schema_version=2`），0d 直读周六权威 `selection`。

- 0d 按动量2号 `cap_key` 优先级顺序展示当周权威精选（最多 10 只，含新进点火与锁仓续持），与周六私聊"景气动量精选"同一份名单。
  10 列：标的、状态·名次（`新进 #n` / `锁k周 #n` / `锁k周 —`）、14周涨幅（缺成交额老仓显示 `—`）、景气排名、评级、景气分、收盘、EMA30、相对EMA30、当前市值。小标题只列统计数字（新/锁/退只数、冷启动标记、EMA30 覆盖与站上只数），绝不把退出名单拼进副标题（防图片 2,248px 裁切）。
- 本周退出标的与未评分标的在文本中各另起一行，在 HTML 与图片中各复用 2 列副表（`[300, 1948]`），所有状态与原因全中文无裸下划线。
- P2-16（2026-11-25）起，EMA30 与 7 天市值只对入选行计算，不再用全量景气池的覆盖率门控：入选行缺价显示 —，缺当前市值显示 N/A，整段照常出表；非入选成员缺数不影响本段。
- 第 1 段 PMARP、第 2 段量能异常先列"▶ 景气精选池（N）"，再列"▶ 其他 Extended（N）"（2026-11-09）。分组用全量景气精选池（约 35 只），
  不是动量精选池。组内排序不变，🔴 仍标 Premium 成员。池不可用时不分组，段首写"景气池不可用（原因），本段不分组"；
  只有动量榜不可用时照常分组。
- 读三个文件，都只读：`data/pool/prosperity_pool.json`（8 天新鲜度）、`data/prosperity.db`（按池文件里的 `as_of` 与
  `source.code_version` 取 F2 live 周榜，做 `pool_binding` 两步核对）、`data/prosperity-delivery/out/<as_of>/momentum-<YYYYMMDD>.json`
  （周六 M16 写出；`as_of` 取池文件的，不回退读上一周；强校验 `pool_binding` 的 `as_of`、`scheme_id='F2'`、`scheme_hash`、`code_version` 与排序池名单，不符报 `prosperity_momentum_pool_mismatch`）。
- 本段显示"不可用（原因）"时，原因与排查：

| 显示 | reason | 查什么 |
|---|---|---|
| 景气池尚未生成 / 已过期 / 条件版本不匹配 / 数据异常 | `prosperity_pool_*` | 上周六 16:30 周更是否发布（`logs/cron_prosperity.log` 的 `publication`） |
| 库中没有对应周榜 | `prosperity_board_missing` | 池文件 `source.code_version` 的版本是否已被归档（D5） |
| 与原榜不符 | `prosperity_pool_board_mismatch` | 晨报 JSON `market_signals.prosperity_compass` 里的 `binding_note` |
| 景气库不可读 | `prosperity_db_unavailable` | 库文件与 `-wal`/`-shm` 权限；`error` 字段 |
| 动量榜尚未生成 | `prosperity_momentum_missing` | 本周 `out/<周六>/` 下没有动量 JSON：查周六投递 `delivery.error` 是否以 `momentum:` 开头（上节排查表），或 `out/` 已被清理 |
| 动量榜数据异常 | `prosperity_momentum_invalid` | JSON 损坏、`scoring != 'mom2'`（如过渡期旧 `udv1` 文件）或结构不符（窗口、交易日数、价格日期、资格推导、名次、覆盖率、`selection` 自洽等）；晨报 JSON `prosperity_compass.momentum.error` |
| 动量榜与景气池不符 | `prosperity_momentum_pool_mismatch` | JSON 的 `as_of` 或主池与池文件不同：多为池文件与动量榜不是同一次周更写出的 |
| EMA30 价格覆盖不足 / 当前市值数据不足 | 同名 | P2-16 起 0d 不再触发这两个门（只对入选行计算、按行显示）；仍出现说明晨报跑的是旧代码或读了旧 JSON，先查部署版本 |
| 计算异常 / 显示异常 | `prosperity_compass_error` / 显示层 | 晨报日志 `prosperity compass unavailable` / `display failed` |

三个动量原因需要补跑时，按上节把 JSON 写到本周位置（两库只读）：

```bash
mkdir -p data/prosperity-delivery/out/<周六>      # CLI 不建目录，父目录不存在时退出码 4
python scripts/momentum_board.py --db data/prosperity.db --market-db data/market.db \
  --code-version <池文件 source.code_version> --as-of <周六> \
  --out data/prosperity-delivery/out/<周六>/momentum-<YYYYMMDD>.json
```

只写 JSON，不补发私聊；私聊要补发时按上节重跑投递。

精选池 0 只（池合格为零，或当周 `selection.selected_picks` 无新进点火且无锁仓续持）照常显示空表，不算不可用。本地没有池文件，本地跑晨报会显示"景气池尚未生成"。
