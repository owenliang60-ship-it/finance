"""Repository invariant tests — mechanical enforcement of Finance engineering & safety rules.

Covers L-01 through L-12:
- Positive tests against the live repository (code invariants, shell syntax, prosperity code_version).
- Negative synthetic fixture tests proving every rule actually fires on forbidden patterns.
- Executable CLI schema contract for scripts/valuation.py --schema.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import lint_repo_invariants as linter
from terminal.prosperity.version import code_version

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_PROSPERITY_CODE_VERSION = "4c9da30bd5001102"


# ---------------------------------------------------------------------------
# Live repository invariants
# ---------------------------------------------------------------------------

def test_live_repo_invariants_and_docs_pass():
    violations = linter.run_all(REPO_ROOT, check_docs=True, check_skill_sync=False)
    assert violations == [], f"Unexpected repo invariant violations: {violations}"


def test_lint_cli_returns_zero_and_valid_json():
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "lint_repo_invariants.py"), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["count"] == 0


def test_prosperity_code_version_unchanged():
    assert code_version(REPO_ROOT) == EXPECTED_PROSPERITY_CODE_VERSION


def test_valuation_cli_schema_contract():
    res = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "valuation.py"), "--schema"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    schema = json.loads(res.stdout)
    assert schema["schema_version"] == 1
    assert schema["top_level"]["unknown_keys_rejected"] is True
    assert {"schema", "symbol", "reporting_currency", "eps_basis"} <= set(schema["top_level"]["required"])
    assert schema["exit_codes"] == {
        "ok": 0, "degraded": 10, "blocked": 20, "hard_failure": 1, "invalid_args": 2
    }
    assert "scenarios" in schema["sections"]
    assert "acks" in schema["sections"]


# ---------------------------------------------------------------------------
# Negative tests: prove every rule genuinely catches violations
# ---------------------------------------------------------------------------

def test_l01_catches_missing_path_and_missing_symbol(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "real.py").write_text("REAL_CONST = 1\ndef ok_fn(): pass\n", encoding="utf-8")
    (tmp_path / "ARCHITECTURE.md").write_text(
        "Good: `src/real.py:REAL_CONST` and `src/real.py:ok_fn`.\n"
        "Bad path: `src/deleted_module.py`.\n"
        "Bad sym: `src/real.py:MISSING_SYMBOL`.\n",
        encoding="utf-8",
    )
    vs = linter.check_doc_references(tmp_path, ("ARCHITECTURE.md",))
    rules = [(v.rule, v.message) for v in vs]
    assert len(vs) == 2
    assert any("src/deleted_module.py" in m for _, m in rules)
    assert any("MISSING_SYMBOL" in m for _, m in rules)


def test_l02_catches_google_sheets_write(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_sheet.py").write_text(
        "service.spreadsheets().values().update(spreadsheetId='x', range='A1').execute()\n",
        encoding="utf-8",
    )
    vs = linter.check_sheets_readonly(tmp_path)
    assert len(vs) == 1 and vs[0].rule == "L-02"


def test_l03_catches_vacuum_outside_allowlist(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_vac.py").write_text("conn.execute('VACUUM')\n", encoding="utf-8")
    vs = linter.check_no_market_db_vacuum(tmp_path)
    assert len(vs) == 1 and vs[0].rule == "L-03"


def test_l04_catches_shutil_copy2_on_sqlite_db(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_backup.py").write_text(
        "import shutil\nshutil.copy2(market_db_path, '/tmp/out.db')\n",
        encoding="utf-8",
    )
    vs = linter.check_wal_safe_backup(tmp_path)
    assert len(vs) == 1 and vs[0].rule == "L-04"


def test_l05_catches_crontab_pipe(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_cron.sh").write_text(
        "#!/bin/bash\ncrontab -l | sed '/x/d' | crontab -\n",
        encoding="utf-8",
    )
    vs = linter.check_no_crontab_pipe(tmp_path)
    assert len(vs) == 1 and vs[0].rule == "L-05"


def test_l06_catches_root_shell_db_and_bare_connect(tmp_path: Path):
    (tmp_path / "market.db").write_bytes(b"")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_conn.py").write_text(
        "import sqlite3\nsqlite3.connect('market.db')\n",
        encoding="utf-8",
    )
    vs = linter.check_no_root_shell_db(tmp_path, check_fs=True)
    assert len(vs) == 2
    assert all(v.rule == "L-06" for v in vs)


def test_l07_catches_new_fx_daily_and_adanos_refs(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_fx.py").write_text("sql = 'SELECT * FROM fx_daily'\n", encoding="utf-8")
    (tmp_path / "scripts" / "bad_ad.py").write_text("from src.data.adanos_client import adanos_client\n", encoding="utf-8")
    vs = linter.check_retired_deps_freeze(tmp_path)
    assert len(vs) == 2
    assert all(v.rule == "L-07" for v in vs)


def test_l08_catches_unguarded_marketdata_import(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad_md.py").write_text(
        "from src.data.marketdata_client import MarketDataClient\nprint(MarketDataClient)\n",
        encoding="utf-8",
    )
    (tmp_path / "scripts" / "good_md.py").write_text(
        "from src.data.marketdata_client import MarketDataClient\ndef run(allow_local=False): pass\n",
        encoding="utf-8",
    )
    vs = linter.check_marketdata_local_guard(tmp_path)
    assert len(vs) == 1 and vs[0].path == "scripts/bad_md.py"


def test_l09_catches_bad_shell_syntax_and_bare_python(tmp_path: Path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "bad.sh").write_text("#!/bin/bash\npython scripts/foo.py\nif true; then\n", encoding="utf-8")
    vs = linter.check_shell_scripts(tmp_path)
    assert len(vs) == 2
    assert all(v.rule == "L-09" for v in vs)


def test_l10_catches_skill_drift(tmp_path: Path):
    repo_skill = tmp_path / "repo" / "docs" / "skills" / "demo" / "SKILL.md"
    inst_skill = tmp_path / "home_skills" / "demo" / "SKILL.md"
    repo_skill.parent.mkdir(parents=True)
    inst_skill.parent.mkdir(parents=True)
    repo_skill.write_text("v2\n", encoding="utf-8")
    inst_skill.write_text("v1\n", encoding="utf-8")
    vs = linter.check_skill_sync_parity(tmp_path / "repo", installed_root=tmp_path / "home_skills")
    assert len(vs) == 1 and vs[0].rule == "L-10"


def test_l11_catches_fails_open_patterns_in_gate(tmp_path: Path):
    gate = tmp_path / "gate.py"
    gate.write_text(
        "def check(oos_sharpe, is_sharpe):\n"
        "    x = oos_sharpe or is_sharpe\n"
        "    try:\n"
        "        return x\n"
        "    except Exception:\n"
        "        return 'CLEAR'\n",
        encoding="utf-8",
    )
    vs = linter.check_gates_fail_closed(tmp_path, ("gate.py",))
    assert len(vs) == 2
    assert all(v.rule == "L-11" for v in vs)


def test_l13_catches_host_path_leak_in_root_docs(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("Read /Users/owen/.claude/memory/MEMORY.md\n", encoding="utf-8")
    vs = linter.check_no_host_path_in_root_docs(tmp_path)
    assert len(vs) == 1 and vs[0].rule == "L-13"


def test_l14_catches_claude_md_bloat_and_worktree_prose(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text(("x" * 2100) + "\nAlways use git worktree for edits.\n", encoding="utf-8")
    vs = linter.check_root_claude_budget(tmp_path, max_bytes=2000)
    assert len(vs) == 2 and all(v.rule == "L-14" for v in vs)


def test_recurring_failure_vol_scan_num_rejects_bool():
    from terminal.options import vol_scan as vs
    assert vs._num(True) is None
    assert vs._num(False) is None
    assert vs._num(float("nan")) is None
    assert vs._num(0.25) == pytest.approx(0.25)


def test_recurring_failure_data_health_unknown_fails_closed():
    from src.data.data_health import CheckResult, HealthReport
    res = CheckResult("split_guard", "UNKNOWN", "missing table fmp_stock_splits")
    assert "[??]" in str(res)
    rpt = HealthReport()
    rpt.add(CheckResult("ok_check", "PASS", "clean"))
    assert rpt.level == "PASS"
    rpt.add(res)
    assert rpt.level == "WARN"
    assert "UNKNOWN" in res.status and "missing table" in rpt.summary()
