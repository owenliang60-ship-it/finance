# 主题拥挤度周报运维手册

周报覆盖核心 20 桶和原 7 个基准。核心桶按本周成员回算，采用 12% 封顶和季度准入。正式发送前检查报告日期。周六和周日预期本周五，工作日预期上周五。遇内置表中的 NYSE 周五休市，预期日期改为周四。[NYSE 交易日历](https://www.nyse.com/trade/hours-calendars)

## 产物与发送记录

| 路径（相对于 `data/theme-crowding-weekly/`） | 内容 |
|---|---|
| `out/<as_of>/theme_crowding_weekly_<as_of>.html` | 可离线打开的 27 组看板 |
| `out/<as_of>/summary.json` | 周信号、末日读数、季度准入、成员名单与变动 |
| `ledger/<as_of>.json` | 入口先记 `items.document`，再记 `items.message` |
| `dry-run/<as_of>/` | 预览 HTML 与 JSON |

报告先归档，再发美股日报群。附件失败时，下次重试附件和文字。文字失败时，下次只用原归档补发文字。两项均已发送时，普通重跑直接退出。日志在 `logs/cron_theme_crowding.log`。

## 预览与手动补跑

本机在 Finance worktree 内预览。日志会打印报告日期、预期周末和门控结果。工作日预览可使用本周最新交易日。预览不触发群发送。

```bash
"/Users/owen/CC workspace/Finance/.venv/bin/python" scripts/theme_crowding_weekly.py \
  --dry-run --delivery-dir /tmp/owe46-dryrun-verify
```

云端经批准后，用同一把 `market_db_writer` 锁预览。使用单独输出目录可生成一份新预览。

```bash
FINANCE_CRON_RESOURCE_KEY=market_db_writer FINANCE_CRON_LOCK_BUSY_RC=75 \
  /root/workspace/Finance/scripts/cron_wrapper.sh finance_theme_crowding cron_theme_crowding.log \
  /usr/bin/time -v /usr/bin/python3 /root/workspace/Finance/scripts/theme_crowding_weekly.py \
  --dry-run --delivery-dir /tmp/owe46-dryrun-verify
```

手动补发时走正式入口。先看日志和该日台账，确认库已更新到预期报告日。

```bash
FINANCE_CRON_RESOURCE_KEY=market_db_writer FINANCE_CRON_LOCK_BUSY_RC=75 \
  /root/workspace/Finance/scripts/cron_wrapper.sh finance_theme_crowding cron_theme_crowding.log \
  /usr/bin/python3 /root/workspace/Finance/scripts/theme_crowding_weekly.py
```

`--force` 重发当前报告日已有归档的两条消息。`--allow-partial-week` 会跳过完整周门控并实际投递，仅在明确要发半周报告时使用。补跑窗口以当前预期周末为准，过期的周报由人工处理。

| 退出码 | 排查 |
|---|---|
| `0` | 查日志区分预览、已投递和已发送跳过。 |
| `3` | 核对行情是否齐备、两个引擎的交易日历和实时成员。维护内置 NYSE 周五休市表，目前覆盖 2026–2028 年。 |
| `4` | 核对参数、输出目录和 `--force` 所需的原归档。 |
| `6` | 检查数据库、计算、磁盘和归档。单份 HTML 上限为 45,000,000 字节。若归档不完整，先人工保留现场再处理。 |
| `7` | 查哪条发送失败，再普通重跑。 |
| `75` | 行情库写入锁忙，等下一次计划运行。 |

## 上线顺序

每一步单独等 Boss 确认。安装定时任务前完成一次完整报告周的真发验证。

1. 合并到 `main`。
2. 推送到远端。
3. 云端更新到已推送的提交。确认该环境已配置 `TELEGRAM_GROUP_CHAT_ID`。
4. 本地和云端各跑一次预览。记录耗时与峰值内存。在同一 `as_of` 对照 27 组的周信号、状态和准入。数值差应在 `1e-6` 以内。
5. 首个完整周五收盘且库已更新后，通过正式入口真发一次。立刻普通重跑，确认退出 0 且群里没有重复消息。用手机打开附件，点切基准、核心桶与末日缺读数的桶。
6. 备份、核对并安装下列两条 cron。时区为北京时间。安装后确认新增两条，其余条目与备份一致。

```text
0 21 * * 6 FINANCE_CRON_RESOURCE_KEY=market_db_writer FINANCE_CRON_LOCK_BUSY_RC=75 /root/workspace/Finance/scripts/cron_wrapper.sh finance_theme_crowding cron_theme_crowding.log /usr/bin/python3 /root/workspace/Finance/scripts/theme_crowding_weekly.py
30 22 * * 6 FINANCE_CRON_RESOURCE_KEY=market_db_writer FINANCE_CRON_LOCK_BUSY_RC=75 /root/workspace/Finance/scripts/cron_wrapper.sh finance_theme_crowding cron_theme_crowding.log /usr/bin/python3 /root/workspace/Finance/scripts/theme_crowding_weekly.py
```

批准后，从备份复制候选文件并只追加上面两行。用 `diff -u` 检查改动，安装前复核线上表仍等于备份，随后用 `crontab "$candidate"` 从文件安装。安装后比较线上表与候选文件，确认 `crontab -l | grep -c finance_theme_crowding` 输出 `2`。

## 回滚

先导出并备份当前 crontab，再在候选文件中移除两条 `finance_theme_crowding`。检查只有这两行被移除，从候选文件安装，确认线上表与候选文件一致且任务条目数为 0。保留既有归档和台账。若需回退代码，按正常发布流程回退相关提交。
