# 景气 M16「动量2号」冻结规则与工程设计规格书（取代现行 `udv1`）

- **冻结日期**：2026-12-08（Boss 拍板定名并冻结，下个会话走 `dev-loop` 代码实现取代 `udv1`）
- **关联 Linear**：研究母单 `OWE-47`（已完成定型） → 代码实现待办子单（见 Linear Project `景气`）；前置依赖 `OWE-29`（主方案升级 `F2`，分支 `feat/prosperity-f2-scheme @ 5f6732d8`）
- **硬边界**：绝不触碰 `terminal/prosperity/version.py:CODE_VERSION_SOURCES` 中的任何文件（守住景气引擎 `code_version` 不变）；`market.db` 与 `prosperity.db` 在动量侧保持纯只读。

---

## 1. 为什么用「动量2号」取代现行 `udv1`（Fable × Codex 双脑终审实证锚点）

在完全相同的 270 周因果 `F2` 景气精选池（`2021-09-04 .. 2026-11-07` 出榜，对应 `2021-09-07 .. 2026-11-09` 收盘收益，逐信号日截断拆股记录 + 持仓涨跌漂移权重 + 单边 `10bp` 交易成本从净值实时扣除）上：

| 指标 | 现行 `udv1` (70D) | 原版路线 B (20D 周换) | **动量2号（冻结方案）** |
|---|---:|---:|---:|
| 270 周 `10bp` 净年化 | `+28.23%` | `+22.33%` | **`+33.18%`** (`+4.95pp` vs `udv1`) |
| 270 周 `25bp` 高摩擦净年化 | `+22.38%` | `+14.23%` | **`+29.63%`** (`+7.25pp` vs `udv1`) |
| 270 周净夏普 / 最大回撤 | `0.89` / `32.70%` | `0.80` / `33.97%` | **`1.06` / `31.47%`** |
| 真实单边周换手（`L1 / 2`） | `29.81%` | `43.85%` | **`17.37%`**（新进名字率 `11.87%`） |
| 外窗 `60D..85D` 最低净年化 | `+15.48%`（85D 塌方） | `+13.23%` | **`+23.96% ~ +33.18%`**（全段双半场正 α） |
| `2025H2–2026.12`（74 实盘周）累计净收益 | `+105.19%` (MDD `28.00%`) | — | **`+122.76%`** (MDD **`21.35%`**, Sharpe **`1.69`**) |

---

## 2. 「动量2号」冻结数学规则与状态转移契约（一字不改）

### 2.1 时点与复权输入（含 Codex P1 拆股时点硬约束）
1. **输入全集**：当周 `F2` 景气周榜的扩展池成员 `members = sorted(set(stored.meta.members))`，以及当周 `F2` 景气精选池 `F2_pool`（第一档 `rank <= ceil(n_ranked/5)` ∩ `STRICT/FULL` ∩ 近 90 交易日至少 31 天进日成交额前 100）。
2. **交易日历与新鲜度**：取 `SPY` 正收盘价交易日历中 `<= as_of`（周六 `YYYY-MM-DD`）的子序列 `calendar_pit`，令 `end_i = len(calendar_pit) - 1`，`price_date = calendar_pit[end_i]`。必须满足 `0 <= (date(as_of) - date(price_date)).days <= 3`（`MAX_LAG_DAYS = 3`）且 `end_i >= 70`，否则 fail-closed 报错。
3. **逐周时点拆股截断（Mandatory P1 Fix）**：构造信号侧 `PriceBook` 时，`daily_price`、`fmp_stock_splits` 与搜索日历必须同时截断至 `date <= as_of`（严禁借用 `> as_of` 才入库的拆股记录去消解当周的 `split_suspect` 跳空，例如 `2026-08-29` 对 `2026-09-03` 登记的 `APH` 拆股必须保持 `split_suspect -> None`）。

### 2.2 第 1 层：14 周（`L = 70` 交易日）流动性台子、大趋势判定与动态切点
1. **窗口定义**：价格窗口取 `71` 个复权收盘价 `c[0..70] = window_closes(s, end_i - 70, end_i)`；成交额窗口取后 `70` 个交易日 `window_days = calendar_pit[end_i - 69 : end_i + 1]` 的原始 `close * volume`（有限且 `>= 0`）。
2. **`U70` 活跃大票计数（与现行 `board_u70_count` 完全一致）**：
   - 在 `window_days` 的每一天，对当日有合法成交额的 `members` 按 `(-dv, symbol)` 排前 `100` 名，累计每只股票进入前 100 名的天数 `top100_days[s]`。
   - `in_u70[s] = (top100_days[s] >= 36)`（严格多数日 `70 // 2 + 1 = 36`）。
   - `|U70|` 统计全部 `members` 中 `top100_days[s] >= 36` 的数量（**包含**价格不可用或某日缺量的成员，保持 `momentum_board.py:board_u70_count` 现行语义不变）。
3. **14 周价格大趋势完好集合 `trend_ok`（对全部 `members` 独立判定，不绑 `in_u70`）**：
   - 凡 `window_closes(s, end_i - 70, end_i)` 返回有效 `71` 个收盘价 `c`（若缺价、停牌或 `split_suspect` 返回 `None`，则 `s not in trend_ok`）：
     - `ret70 = c[70] / c[0] - 1.0`
     - `y = ln(c)`，`x = [0, 1, ..., 70]`，OLS 对数斜率 `slp70 = sum((x - 35) * (y - mean(y))) / sum((x - 35)^2)`
     - `dd70 = 1.0 - c[70] / max(c)`
   - **`s in trend_ok` 当且仅当：`ret70 > 0` 且 `slp70 > 0` 且 `dd70 <= 0.30`**。
   - *(注：覆盖率护栏保持现行语义——`members` 中有完整 71 日收盘价且 70 日成交额齐全的可评分股票占比必须 `>= COVERAGE_MIN (0.90)`，否则整张榜 fail-closed。)*
4. **14 周合格候选集 `E70` 与标准动态切点 `cut`**：
   - `s in E70` 当且仅当：`in_u70[s]` 为真、`window_closes` 有效、`window_days` 全部 70 天成交额齐全，且 `s in trend_ok`。
   - `cut = 0`（若 `|E70| == 0`），否则 `cut = min(ceil(|U70| / 5), ceil(|E70| / 2))`。

### 2.3 第 2 层：70D 涨跌日放量比（`UDV`）与 20/25/30 日三窗加权加速分（`m2_ens`）
仅对 `s in E70` 计算：
1. **70D 涨跌日成交额中位数比 `UDV`**：
   - `ups = [dv[k] for k in 0..69 if c[k+1] > c[k]]`（因 `ret70 > 0`，数学上必非空）
   - `dns = [dv[k] for k in 0..69 if c[k+1] < c[k]]`
   - 若 `dns` 为空或 `median(dns) <= 0`：`udv = None`（JSON 序列化安全，代表无下跌日或零下跌量，视为极强放量 `udv_ok = True`）；否则 `udv = float(median(ups) / median(dns))`，`udv_ok = (udv >= 1.0)`。
2. **单窗线性递增权重 WLS 加速分 `M2(w)`（`w in (20, 25, 30)`）**：
   - 截取末尾 `w + 1` 个复权收盘价 `c_w = c[-(w + 1):]`，`y = ln(c_w)`，`x = [0, 1, ..., w]`。
   - 线性递增权重：`wt[i] = 1.0 + i / w`（首日 `1.0`，末日 `2.0`）。
   - 加权均值：`xb = sum(wt * x) / sum(wt)`，`yb = sum(wt * y) / sum(wt)`。
   - 加权对数斜率：`slp_w = sum(wt * (x - xb) * (y - yb)) / sum(wt * (x - xb)^2)`。
   - 加权拟合优度：`sst_w = sum(wt * (y - yb)^2)`，`sse_w = sum(wt * (y - (yb + slp_w * (x - xb)))^2)`，`r2_w = 1.0 - sse_w / sst_w`（`sst_w > 0` 时，否则 `0.0`，夹紧至 `[0.0, 1.0]`）。
   - 年化对数收益波动率（无权样本标准差，`ddof=1`）：`dy = diff(y)`（长度 `w`），`vol_w = std(dy, ddof=1) * sqrt(252)`。
   - 单窗得分：`M2(w) = (252.0 * slp_w / sqrt(max(vol_w, 0.10))) * r2_w`（波动率 `10%` 保底）。
3. **`E70` 内部三窗百分位均值 `m2_ens`（整数分子一次除法，防浮点同分漂移）**：
   - 对 `s in E70`，令 `cnt_w(s) = sum(1 for o in E70 if M2_o(w) <= M2_s(w))`。
   - `m2_ens(s) = (cnt_20(s) + cnt_25(s) + cnt_30(s)) * 100.0 / (3 * |E70|)`。
   - 将 `E70` 按 `(-m2_ens(s), s)` 排序（`rank = 1 .. |E70|`），前 `cut` 名构成当周纯动量前排 `top_cut_set`。

### 2.4 第 3 层：新进点火、双保险锁仓续持与 10 只封顶状态机
给定当周 `F2_pool` 与上周「动量2号」最终持仓集合 `held_prev`（首周冷启动起点 `held_prev = ∅`）：
1. **本周新进点火（`ign`）**：
   - `ign = { s in top_cut_set | (s in F2_pool) and udv_ok(s) }`
2. **老仓双保险留存判定（`kept_pre`）**：
   - `kept_pre = { s in held_prev | (s in F2_pool) and (s in trend_ok) }`
   - 被淘汰老仓归因：
     - `s not in F2_pool` → `dropped_from_pool`（掉出景气池）
     - `s in F2_pool and s not in trend_ok` → `trend_broken`（跌破 14 周趋势 / 价格未决）
3. **合并与最多 10 只封顶（`MAX_HOLDINGS = 10`）**：
   - `merged = ign | kept_pre`
   - 若 `|merged| <= 10`：`curr = merged`。
   - 若 `|merged| > 10`：按优先级键 `cap_key(s) = (0, -m2_ens(s), s) if s in E70 else (1, 0.0, s)` 升序取前 `10` 只作为 `curr`；凡 `s in (merged - curr) & held_prev`，记录退出归因 `cap_evicted`（超 10 只优胜劣汰）。
4. **最终拆栏输出**：
   - `new_picks = sorted(curr - held_prev)`（本周新进点火）
   - `locked_picks = sorted(curr & held_prev)`（趋势锁仓续持，附连续在榜周数 `streak_weeks`）
   - `exited_picks`（本周退出列表，附 `reason` 与退出前连拿周数）
   - `selected_picks`（`curr` 按 `cap_key` 排序的完整当周精选列表，供下游统一消费）

---

## 3. Codex 终审锁死的 5 条生产架构约束（实现必遵）

1. **周六只写一份权威精选结果，周报与晨报共读同一字段**：
   - 严禁再让 `prosperity_delivery.py:combo_text` 与 `prosperity_morning.py:load_prosperity_momentum_picks` 各自用 `_top_rows(board) ∩ pool` 现算（否则会漏掉不在当周 `top_cut_set` 内的锁仓老股，270 周里占 `241` 周 / `836` 个票周）。
   - 周六生成 `out/<as_of>/momentum-<YYYYMMDD>.json` 时直接写入校验完备的 `selection` 段（含 `selected_picks`、`new_picks`、`locked_picks`、`exited_picks`），周六 TG 消息与周一至周五晨报 `0d` 统一读取该段并清晰展示「新进 / 锁仓（及退出）」。
2. **零新增可变状态库，基于 `prosperity.db` 历史 `F2` 周链确定性重放**：
   - 不建独立易损的 `state.json`。每次运行从 `prosperity.db` 当前 `code_version` + `scheme_id='F2'` 的历史 `weekly` 榜链（起点空仓，或接续已校验同 `SCORING`、同 `code_version`、同 `F2 scheme_hash` 的上一周 `momentum-<prev>.json`）确定性递推到 `as_of`。
   - **Fail-Closed 铁律**：若发现周链存在缺周（`as_of` 与上一张榜间隔 `> 7` 天且非首周起点）或历史池无法重放，必须直接报错置 `0d` / 动量交付为 `unavailable`，**严禁静默当成冷启动空仓重跑**！
3. **强绑定 `F2` 精选池指纹**：
   - `F1` 与 `F2` 共享同一个扩展池 `members`，仅校验 `universe.symbols` 无法区分二者（错绑 `F1` 会改掉 `222/270` 周持仓）。`momentum-<YYYYMMDD>.json` 必须写入并双向校验 `pool_binding: {as_of, scheme_id: "F2", scheme_hash, pool_symbols}`。
4. **`SCORING` 标识禁含下划线 `_`**：
   - 因 Telegram 旧版 Markdown 解析限制（`issue 016`），新 `SCORING` 常量命名为 `'mom2'`（全小写字母数字，无 `_`），同步升级 `check_header`、`check_board`、发送账本 `_sent` 的 `scoring` 校验与晨报 `0d` 校验。
5. **分支基底与景气 `code_version` 零污染**：
   - 开工前先检查 `OWE-29`（`feat/prosperity-f2-scheme @ 5f6732d8`）是否已合入 `main`：若已合入，从最新 `main` 建 worktree；若尚未合入，从 `feat/prosperity-f2-scheme` 建 worktree（并提醒 Boss 合入顺序：`OWE-29` 先、本分支后或一并验收）。
   - 全程不改 `terminal/prosperity/version.py:CODE_VERSION_SOURCES` 所列任何文件；若 `PriceBook` 需加 `as_of` 时点截断参数，核对 `prosperity_health.py` 不在 `CODE_VERSION_SOURCES` 内（它属于 `backtest/research/`，不在引擎 hash 源中）并保持默认参数 `as_of=None` 100% 向后兼容。

---

**2026-12-11 对第 2 条的补充**。生产端从相隔 7 天的上周 `momentum-*.json` 读取持仓和连续周数，只算本周。续接按 F2 方案指纹和 `scoring` 校验，跨 `code_version` 继续锁仓。本周有效文件落盘即冻结。断链先恢复原件或顺序补缺，冷启动须显式传 `--chain-start`。池内老仓因价格或拆股数据不可用而退出时记 `data_unavailable`，周报与晨报展示细因。仅缺成交额仍按价格趋势判断。出入选规则及 10 只上限沿用 §2.4。

## 4. 对拍回归测试真值锚点（实现后单测必验）

实现完成后，除常规边界与 fail-closed 单测外，只读真库回归须 100% 命中最近 5 周名单：

- `2026-11-07`: `new = ['ABBV', 'MRNA']`, `locked = ['AMGN', 'CVX', 'PLTR']`, `exited = ['AAPL (dropped_from_pool)']`
- `2026-11-14`: `new = []`, `locked = ['ABBV', 'AMGN', 'CVX', 'MRNA', 'PLTR']`, `exited = []`
- `2026-11-21`: `new = ['APP']`, `locked = ['ABBV', 'AMGN', 'CVX', 'MRNA']`, `exited = ['PLTR (trend_broken)']`
- `2026-11-28`: `new = []`, `locked = ['ABBV', 'AMGN', 'APP', 'CVX', 'MRNA']`, `exited = []`
- `2026-12-05`: `new = []`, `locked = ['ABBV', 'AMGN', 'APP', 'CVX', 'MRNA']`, `exited = []`

参考可视化与审计报告（`Finance/notes/`）：
- `Finance/notes/2026-12-08_景气到动量双保险版完整机制图解.html`
- `Finance/notes/2026-12-08_动量2号_2025H2至今周度持仓与净值全记录.html`
- `Finance/notes/2026-12-08_景气M16_Codex终审与三路线对比卡.html`
- `Finance/notes/2026-12-08_景气M16双脑盲区审计与甲乙双方案实测报告.html`
