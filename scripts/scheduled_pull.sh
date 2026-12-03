#!/bin/bash
# launchd 调用入口 — 每日 09:00 自动 pull 云端数据
# 带时间戳日志 + 并发锁 + 日志轮转 + caffeinate 防休眠 + 失败单通道 Telegram 告警

WORK_DIR="${FINANCE_WORK_DIR:-/Users/owen/CC workspace/Finance}"
LOCKDIR="${FINANCE_PULL_LOCKDIR:-/tmp/finance-sync-pull.lock}"
LOG="${FINANCE_PULL_LOG:-logs/launchd_pull.log}"
SYNC_SCRIPT="${FINANCE_SYNC_SCRIPT:-./sync_to_cloud.sh}"
CAFFEINATE_BIN="${FINANCE_CAFFEINATE_BIN:-/usr/bin/caffeinate}"
SSH_BIN="${FINANCE_SSH_BIN:-ssh}"
REMOTE_HOST="${FINANCE_REMOTE_HOST:-aliyun}"

cd "$WORK_DIR" || exit 1

# ── 并发锁 (防止 launchd 补跑与手动执行冲突) ──
if ! mkdir "$LOCKDIR" 2>/dev/null; then
    echo "=== $(date '+%Y-%m-%d %H:%M:%S') skipped — another sync is running ==="
    exit 0
fi
RUN_LOG="$(mktemp /tmp/finance-pull-run.XXXXXX)"
trap 'rm -f "$RUN_LOG"; rmdir "$LOCKDIR" 2>/dev/null' EXIT

# ── 日志轮转 (>1MB 时备份) ──
if [ -f "$LOG" ] && [ "$(stat -f%z "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
    mv "$LOG" "${LOG}.bak"
fi

echo "=== $(date '+%Y-%m-%d %H:%M:%S') scheduled pull ==="
if [ -x "$CAFFEINATE_BIN" ]; then
    "$CAFFEINATE_BIN" -i "$SYNC_SCRIPT" --pull 2>&1 | tee "$RUN_LOG"
else
    "$SYNC_SCRIPT" --pull 2>&1 | tee "$RUN_LOG"
fi
RC="${PIPESTATUS[0]}"
echo "exit=$RC"
echo ""

# ── 失败时经云端发一条纯文本 Telegram 告警（本地无凭证；告警失败不掩盖 RC） ──
if [ "$RC" -ne 0 ]; then
    python3 - "$RUN_LOG" "$RC" <<'PY' | "$SSH_BIN" "$REMOTE_HOST" \
        'cd /root/workspace/Finance && set -a && . ./.env && set +a && [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_CHAT_ID:-}" ] && curl -fsS --max-time 15 "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text@-" >/dev/null' \
        2>/dev/null || true
import datetime, socket, sys
log_path, rc = sys.argv[1], sys.argv[2]
try:
    lines = open(log_path, encoding="utf-8", errors="replace").read().splitlines()
except OSError:
    lines = []
tail = "\n".join(lines[-25:]).strip()
if len(tail) > 1200:
    tail = "…\n" + tail[-1200:]
ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
header = f"[Finance Sync Failed]\nTime: {ts}\nHost: {socket.gethostname()}\nExit Code: {rc}"
sys.stdout.write(f"{header}\n\n{tail}" if tail else header)
PY
fi

exit "$RC"
