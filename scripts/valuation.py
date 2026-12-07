#!/usr/bin/env python3
"""Valuation scenario page: market.db (read-only) + one hand-written ledger → one self-contained HTML.

Plans: docs/plans/2026-11-22-valuation-scenario-workflow.md (v1) and
docs/plans/2026-11-22-valuation-dashboard-v2.md (four-panel dashboard). stdout carries one JSON line.
Exit codes: 0 every gate VERIFIED; 10 degraded (non-VERIFIED items are excluded and listed);
20 page blocked (the HTML holds only the banner and the gate report); 1 hard failure (ledger,
database, symbol mismatch or a non-finite payload: no HTML is written, the reason goes to
stderr); 2 invalid arguments (argparse).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import List

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.data.market_store import MarketStore  # noqa: E402
from terminal.valuation import config as val_config  # noqa: E402
from terminal.valuation.config import VERIFIED  # noqa: E402
from terminal.valuation.engine import build_payload  # noqa: E402
from terminal.valuation.facts import load_facts  # noqa: E402
from terminal.valuation.gates import run_gates, summarize  # noqa: E402
from terminal.valuation import ledger as val_ledger  # noqa: E402
from terminal.valuation.ledger import load_ledger  # noqa: E402
from terminal.valuation.render import render_html  # noqa: E402

DEFAULT_OUT_DIR = PROJECT_ROOT / "reports" / "rendered" / "valuation"
EXIT_HARD = 1


def _day(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value!r}") from None


def build_schema() -> dict:
    """Return the live ledger & gate contract directly from ledger.py and config.py (SSOT)."""
    return {
        "schema_version": 1,
        "top_level": {
            "required": list(val_ledger.REQUIRED),
            "all_keys": list(val_ledger.TOP_KEYS),
            "unknown_keys_rejected": True,
        },
        "sections": {
            sec: {"required": list(req), "optional": list(opt)}
            for sec, (req, opt) in val_ledger.ENTRIES.items()
        },
        "enums": {
            "eps_basis": list(val_ledger.EPS_BASES),
            "period_type": list(val_ledger.PERIOD_TYPES),
            "denominator": list(val_ledger.DENOMINATORS),
            "tone": list(val_ledger.TONES),
            "reserved_scenario_ids": list(val_ledger.RESERVED_SCENARIO_IDS),
            "gate_states": [val_config.VERIFIED, val_config.UNVERIFIED, val_config.CONFLICT],
        },
        "field_types": {
            "date_yyyy_mm_dd": list(val_ledger.DATE_KEYS),
            "finite_number": list(val_ledger.NUM_KEYS),
            "positive_number": list(val_ledger.POSITIVE_KEYS),
            "number_list": list(val_ledger.NUM_LIST_KEYS),
            "bool": list(val_ledger.BOOL_KEYS),
            "name_list": list(val_ledger.NAME_LIST_KEYS),
        },
        "limits_and_tolerances": {
            "g1_tol": val_config.G1_TOL,
            "fx_xvendor_tol": val_config.FX_XVENDOR_TOL,
            "fx_drift_tol": val_config.FX_DRIFT_TOL,
            "share_jump_tol": val_config.SHARE_JUMP_TOL,
            "seg_adj_range": list(val_config.SEG_ADJ_RANGE),
            "max_scenarios": val_config.MAX_SCENARIOS,
            "weight_tol": val_config.WEIGHT_TOL,
            "t1_global_domains": list(val_config.T1_GLOBAL_DOMAINS),
        },
        "exit_codes": {
            "ok": val_config.EXIT_OK,
            "degraded": val_config.EXIT_DEGRADED,
            "blocked": val_config.EXIT_BLOCKED,
            "hard_failure": EXIT_HARD,
            "invalid_args": 2,
        },
    }


def _parse(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render the valuation scenario page for one symbol.")
    parser.add_argument("--schema", action="store_true", help="Print live ledger/gate JSON schema and exit 0")
    parser.add_argument("symbol", nargs="?", default=None)
    parser.add_argument("--ledger", type=Path, default=None, help="terminal/valuation/ledgers/<SYMBOL>/ledger.toml")
    parser.add_argument("--db", type=Path, default=None, help="market.db path (default: MarketStore default)")
    parser.add_argument("--as-of", type=_day, default=None, help="YYYY-MM-DD (default: today)")
    parser.add_argument("--out", type=Path, default=None, help="HTML path (default: reports/rendered/valuation/)")
    args = parser.parse_args(argv)
    if not args.schema:
        if not args.symbol:
            parser.error("the following arguments are required: symbol")
        if args.ledger is None:
            parser.error("the following arguments are required: --ledger")
    return args


def main(argv: list) -> int:
    args = _parse(argv)
    if args.schema:
        print(json.dumps(build_schema(), ensure_ascii=False, indent=2))
        return 0
    symbol = args.symbol.upper()
    as_of = args.as_of or date.today().isoformat()
    out = args.out or DEFAULT_OUT_DIR / f"{symbol}-{as_of}.html"
    try:
        ledger = load_ledger(args.ledger)
        if ledger.symbol != symbol:
            raise ValueError(f"ledger symbol {ledger.symbol} does not match {symbol}")
        store = MarketStore(db_path=args.db, read_only=True)
        try:
            facts = load_facts(store, symbol, as_of)
        finally:
            store.close()
        summary = summarize(run_gates(facts, ledger), facts, ledger)
        page = render_html(build_payload(facts, ledger, summary))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page, encoding="utf-8")
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_HARD
    print(json.dumps({
        "symbol": symbol, "as_of": as_of, "overall": summary.overall, "page_blocked": summary.page_blocked,
        "exit_code": summary.exit_code, "html": str(out),
        "non_verified": [{"id": r.id, "status": r.status, "detail": r.detail}
                         for r in summary.results if r.status != VERIFIED],
        "g4_reextract": list(summary.g4_reextract),
    }, ensure_ascii=False))
    return summary.exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
