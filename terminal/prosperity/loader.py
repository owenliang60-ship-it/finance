"""The engine's only I/O: member resolution and whole-history reads (read-only store)."""
from __future__ import annotations

import json
import math
import sqlite3
from typing import FrozenSet, List, Tuple

from src.data.market_store import MarketStore
from terminal.prosperity.config import BETA_BENCHMARK, DATE_REMOVING_REPAIRS, LIVE_MEMBERSHIP_FROM
from terminal.prosperity.types import SymbolHistory


def resolve_members(store: MarketStore, as_of: str) -> Tuple[List[str], str, FrozenSet[str]]:
    """(symbols, membership_basis, identity_unverified) for `as_of`."""
    if as_of[:10] >= LIVE_MEMBERSHIP_FROM:
        eligible = store.get_security_eligibility()
        symbols = [s for s in store.get_members_as_of(as_of[:10]) if eligible.get(s) is True]
        return sorted(symbols), "extended_membership", frozenset()
    approx = store.approximate_members_as_of(as_of[:10])
    return sorted(approx["symbols"]), "approximate_mcap", frozenset(approx["unverified"])


def _closes(rows, key: str) -> List[Tuple[str, float]]:
    """Finite numbers only (review fix 2: one inf close used to abort the whole week's board)."""
    return sorted((r["date"][:10], r[key]) for r in rows
                  if isinstance(r.get(key), (int, float)) and not isinstance(r.get(key), bool) and math.isfinite(r[key]))


def load_history(store: MarketStore, symbol: str, *, with_vintage: bool) -> SymbolHistory:
    conn = store._get_conn()
    by_date = lambda rows: sorted(rows, key=lambda r: r["date"])
    vintage, removed, restored, renamed = {}, {}, {}, []
    if with_vintage:
        for r in conn.execute("SELECT statement, observed_at, filing_date, accepted_date, payload "
                              "FROM fundamental_vintage WHERE symbol = ? ORDER BY fiscal_date, observed_at",
                              (symbol,)).fetchall():
            table = MarketStore._VINTAGE_STATEMENT_TABLES.get(r["statement"])
            if table is None:
                continue
            row = store._convert_row(json.loads(r["payload"]), table)
            for key in ("filing_date", "accepted_date"):
                if row.get(key) is None:
                    row[key] = r[key]
            row["_observed_at"] = r["observed_at"]
            vintage.setdefault(r["statement"], []).append(row)
        statement_of = {table: name for name, table in MarketStore._VINTAGE_STATEMENT_TABLES.items()}
        marks = ",".join("?" * len(DATE_REMOVING_REPAIRS))
        for r in conn.execute("SELECT source_table, original_date, archived_at, context FROM fundamental_current_archive "
                              f"WHERE symbol = ? AND reason IN ({marks}) ORDER BY archived_at",
                              (symbol, *DATE_REMOVING_REPAIRS)).fetchall():
            if r["source_table"] not in statement_of:
                continue
            stmt = statement_of[r["source_table"]]
            removed.setdefault(stmt, []).append((r["original_date"], r["archived_at"]))
            ctx = json.loads(r["context"]) if r["context"] else {}
            # equivalent_fiscal_alias stores keep_date on top, reviewed_fiscal_repair inside its plan
            keep = ctx.get("keep_date") or (ctx.get("plan") or {}).get("keep_date")
            if isinstance(keep, str) and keep:
                restored.setdefault(stmt, []).append((keep[:10], r["archived_at"]))
        # Reviewed provider-date corrections, dated by when the current table changed (review fix 1:
        # applying REVIEWED_STATEMENT_DATES to every vintage row leaked the 10-10 / 10-25 repairs)
        for r in conn.execute("SELECT source_table, original_date, archived_at, context FROM fundamental_current_archive "
                              "WHERE symbol = ? AND reason = 'reviewed_identity_update' ORDER BY archived_at",
                              (symbol,)).fetchall():
            ctx = json.loads(r["context"]) if r["context"] else {}
            new = ((ctx.get("plan") or {}).get("changes") or {}).get("date")
            if r["source_table"] in statement_of and isinstance(new, str) and new and r["original_date"]:
                renamed.append((r["original_date"][:10], new[:10], r["archived_at"]))
    # Forward is optional: a missing/unreadable manifest must not discard this
    # member's statements. Keep run metadata for per-cutoff filtering in the kernel.
    forward_runs_available = False
    estimates = []
    try:
        forward_runs_available = conn.execute(
            "SELECT 1 FROM fmp_forward_runs WHERE run_kind='weekly' LIMIT 1").fetchone() is not None
        if forward_runs_available:
            estimates = [dict(r) for r in conn.execute(
                "SELECT e.*, r.run_kind AS forward_run_kind, r.status AS forward_run_status, "
                "r.completed_at AS forward_completed_at FROM fmp_estimates e "
                "LEFT JOIN fmp_forward_runs r ON r.snapshot_date=e.snapshot_date AND r.run_kind='weekly' "
                "WHERE e.symbol=? AND e.snapshot_kind='weekly' "
                "ORDER BY e.snapshot_date,e.fiscal_date,e.period_type", (symbol,)).fetchall()]
    except sqlite3.Error:
        forward_runs_available = False
        estimates = []
    caps = [dict(r) for r in conn.execute(
        "SELECT date, market_cap FROM historical_market_cap WHERE symbol = ? ORDER BY date", (symbol,)).fetchall()]
    prof = conn.execute("SELECT payload FROM company_profile WHERE symbol = ?", (symbol,)).fetchone()
    sm = conn.execute("SELECT is_adr FROM security_master WHERE symbol = ?", (symbol,)).fetchone()
    failures = ()
    if not with_vintage:
        try:
            ready = {r[0] for r in conn.execute(
                "SELECT dataset FROM coverage_status WHERE symbol=? AND status='ok'", (symbol,))}
            failures = tuple(sorted(set(MarketStore._VINTAGE_STATEMENT_TABLES.values()) - ready))
        except sqlite3.Error:
            failures = ("coverage_unavailable",)
    return SymbolHistory(
        statement_failures=failures,
        symbol=symbol,
        income=by_date(store.get_income(symbol, limit=0)),
        balance=by_date(store.get_balance_sheet(symbol, limit=0)),
        cashflow=by_date(store.get_cash_flow(symbol, limit=0)),
        vintage=vintage,
        earnings=store.get_fmp_earnings(symbol),
        estimates=estimates,
        splits=store.get_stock_splits(symbol),
        closes=_closes(store.get_daily_prices(symbol), "close"),
        market_caps=_closes(caps, "market_cap"),
        profile=json.loads(prof["payload"]) if prof else None,
        is_adr=bool(sm["is_adr"]) if sm else None,
        removed=removed,
        forward_runs_available=forward_runs_available,
        restored=restored,
        renamed=renamed,
    )


def load_benchmark_closes(store: MarketStore) -> List[Tuple[str, float]]:
    return _closes(store.get_daily_prices(BETA_BENCHMARK), "close")
