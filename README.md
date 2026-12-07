# Finance — 未来资本 AI Trading Desk

Personal US equity & crypto research, risk monitoring, and portfolio analytics infrastructure.

## Layout
- `src/` — market data stores (`market.db` read-only locally), fetchers, indicators, health checks
- `terminal/` — analysis orchestration, macro briefing, options (`vol_scan`), valuation scenarios, prosperity engine
- `knowledge/` — OPRMS (`knowledge/oprms/models.py`), 6-lens prompts, debate/memo/alpha templates, options playbooks
- `portfolio/` — read-only Google Sheet book adapter, exposure & benchmark analytics
- `backtest/` & `forge/` — offline factor/event/timing research and strategy forge
- `scripts/` — CLI entrypoints, cloud cron wrappers, and `scripts/lint_repo_invariants.py`

## Quickstart
```bash
.venv/bin/python scripts/lint_repo_invariants.py
.venv/bin/python -m pytest tests/test_repo_invariants.py
```
