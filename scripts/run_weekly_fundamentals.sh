#!/usr/bin/env bash
# Saturday sequence: Overlay fundamental refresh -> quality repair/re-audit.
# OWE-53 (2026-12-16): Retired legacy Premium 🔴 pool builder (build_premium_pool.py);
# unified morning report uses Prosperity Pool + Momentum2 exclusively.
set -euo pipefail

PROJECT_DIR="${FINANCE_PROJECT_DIR:-/root/workspace/Finance}"
RUN_UPDATE_DATA="${FINANCE_RUN_UPDATE_DATA:-$PROJECT_DIR/scripts/run_update_data.sh}"
PYTHON="${FINANCE_PYTHON:-$PROJECT_DIR/.venv/bin/python}"
QUALITY_CHECKER="${FINANCE_QUALITY_CHECKER:-$PROJECT_DIR/scripts/check_fundamental_quality.py}"
QUALITY_REPORT="${FINANCE_QUALITY_REPORT:-$PROJECT_DIR/data/quality/fundamentals-$(date -u +%Y%m%dT%H%M%SZ).json}"
# Repair starts no new symbol 125 minutes after this job starts (about 16:05
# for the 14:00 cron), so market_db_writer is free before the 16:30 prosperity run.
REPAIR_DEADLINE_EPOCH=$(( $(date +%s) + 125 * 60 ))

if [ ! -x "$PYTHON" ]; then
  PYTHON="python3"
fi

cd "$PROJECT_DIR"
"$RUN_UPDATE_DATA" --fundamental --scope=overlay
quality_rc=0
"$PYTHON" "$QUALITY_CHECKER" --repair --no-lock --max-targets 1000 --call-interval 1 \
  --deadline-epoch "$REPAIR_DEADLINE_EPOCH" --report "$QUALITY_REPORT" || quality_rc=$?
if [ "$quality_rc" -eq 1 ]; then
  echo "Fundamental quality unresolved rc=$quality_rc report=$QUALITY_REPORT"
fi
exit "$quality_rc"
