# Finance — 未来资本 AI Trading Desk

- Runtime: `.venv/bin/python` (tests: `.venv/bin/python -m pytest <target>`)
- Repo invariants lint: `.venv/bin/python scripts/lint_repo_invariants.py` (must exit 0)
- Layout: `src/` (data, indicators, health), `terminal/` (orchestration, options, valuation, prosperity), `knowledge/` (OPRMS SSOT in `knowledge/oprms/models.py`), `portfolio/`, `backtest/`, `forge/`, `scripts/`, `config/`, `tests/`.
- Data ownership: `market.db` is cloud-write / local read-only (`./sync_to_cloud.sh --pull`); `company.db` is local-write; `PORTFOLIO_SHEET_ID` Google Sheet is strictly read-only.
- Prosperity hash guard: do not touch files in `terminal/prosperity/version.py:CODE_VERSION_SOURCES` for unrelated work.
- Architecture & domain workflows (read on demand only): new subsystems align with `docs/design/north-star.md`; domain SOPs live in `docs/skills/valuation/SKILL.md`, `docs/skills/vol-scan/SKILL.md`, `docs/skills/technical-analysis/SKILL.md`.
