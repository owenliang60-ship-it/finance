#!/usr/bin/env python3
"""Read-only offline price audit comparing market.db daily_price against AlphaPilot kline + splits."""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sqlite3
import statistics
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.data.price_split_guard import (
    DEFAULT_REBASE_LOG_TOL,
    _normalize_date_str,
    _parse_positive_close,
)

try:
    from config.settings import MARKET_DB_PATH
except ImportError:
    MARKET_DB_PATH = PROJECT_ROOT / "data" / "market.db"

logger = logging.getLogger(__name__)

_YEAR_FILE_RE = re.compile(r"(?:^|[^0-9])((?:19|20)\d{2})\.parquet$")
_REQUIRED_KLINE_COLS = {"datetime", "coin", "close"}
_REQUIRED_SPLIT_COLS = {"date", "symbol", "numerator", "denominator", "spin"}
_MINOR_SINGLE_DAY_LOG_CAP = 0.15


class AuditInputError(ValueError):
    """Fail-closed error for missing/corrupt input files, schemas, or calendar coverage."""


@dataclass(frozen=True)
class SplitEvent:
    date: str
    numerator: float
    denominator: float
    spin: bool


def _parse_bool_flag(value: Any) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if value is None:
        return False
    if isinstance(value, (int, float, np.number)):
        if isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
            return False
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "t", "yes", "y"}
    return False


def _discover_yearly_parquets(kline_dir: Path) -> Dict[int, Path]:
    if not kline_dir.exists() or not kline_dir.is_dir():
        raise AuditInputError(f"kline directory does not exist or is not a directory: {kline_dir}")

    by_year: Dict[int, Path] = {}
    for entry in sorted(kline_dir.iterdir()):
        if not entry.is_file() or entry.suffix.lower() != ".parquet":
            continue
        m = _YEAR_FILE_RE.search(entry.name)
        if not m:
            continue
        year = int(m.group(1))
        if year in by_year:
            raise AuditInputError(
                f"duplicate kline parquet files for year {year}: {by_year[year].name}, {entry.name}"
            )
        by_year[year] = entry

    if not by_year:
        raise AuditInputError(f"no yearly *.parquet files found in {kline_dir}")
    return by_year


def _load_splits(splits_parquet: Path) -> Tuple[Dict[str, List[SplitEvent]], int]:
    if not splits_parquet.exists() or not splits_parquet.is_file():
        raise AuditInputError(f"splits parquet does not exist: {splits_parquet}")

    try:
        schema_names = set(pq.read_schema(splits_parquet).names)
    except Exception as e:
        raise AuditInputError(f"failed to read splits parquet schema {splits_parquet}: {e}") from e

    missing_cols = sorted(_REQUIRED_SPLIT_COLS - schema_names)
    if missing_cols:
        raise AuditInputError(
            f"splits parquet {splits_parquet} missing required columns: {missing_cols}"
        )

    df = pd.read_parquet(splits_parquet, columns=sorted(_REQUIRED_SPLIT_COLS))
    by_symbol: Dict[str, List[SplitEvent]] = {}
    invalid_rows = 0

    for raw_date, raw_sym, raw_num, raw_den, raw_spin in zip(
        df["date"], df["symbol"], df["numerator"], df["denominator"], df["spin"]
    ):
        d = _normalize_date_str(raw_date)
        sym = str(raw_sym).strip().upper() if raw_sym is not None and not pd.isna(raw_sym) else ""
        num = _parse_positive_close(raw_num)
        den = _parse_positive_close(raw_den)
        if not sym or d is None or num is None or den is None:
            invalid_rows += 1
            continue
        by_symbol.setdefault(sym, []).append(
            SplitEvent(date=d, numerator=num, denominator=den, spin=_parse_bool_flag(raw_spin))
        )

    for sym in by_symbol:
        by_symbol[sym].sort(key=lambda s: s.date)

    if invalid_rows:
        logger.warning("Excluded %d invalid split row(s) from %s", invalid_rows, splits_parquet)
    return by_symbol, invalid_rows


def _open_readonly_db(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists() or not db_path.is_file():
        raise AuditInputError(f"market.db file does not exist: {db_path}")
    uri = f"file:{db_path.resolve()}?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.Error as e:
        raise AuditInputError(f"failed to open {db_path} read-only: {e}") from e


def _load_db_prices(
    db_path: Path,
    *,
    start_date: str,
    symbols_filter: Optional[Set[str]],
) -> Tuple[Dict[str, Dict[str, float]], Set[str], Set[str]]:
    """Load DB closes from start_date onward (no end_date cap so anchor stays independent)."""
    conn = _open_readonly_db(db_path)
    try:
        cur = conn.cursor()
        # Verify daily_price table exists
        table_row = cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='daily_price'"
        ).fetchone()
        if table_row is None:
            raise AuditInputError(f"daily_price table not found in {db_path}")

        # Always collect SPY trading dates from start_date onward for calendar coverage gate
        spy_rows = cur.execute(
            "SELECT date, close FROM daily_price WHERE UPPER(symbol) = 'SPY' AND date >= ?",
            (start_date,),
        ).fetchall()
        db_spy_dates: Set[str] = set()
        for raw_d, raw_c in spy_rows:
            d = _normalize_date_str(raw_d)
            c = _parse_positive_close(raw_c)
            if d is not None and c is not None:
                db_spy_dates.add(d)

        # Load target symbols
        db_prices: Dict[str, Dict[str, float]] = {}
        all_db_symbols: Set[str] = set()

        if symbols_filter is not None:
            sorted_syms = sorted(symbols_filter)
            if sorted_syms:
                placeholders = ",".join("?" for _ in sorted_syms)
                query = (
                    f"SELECT UPPER(symbol), date, close FROM daily_price "
                    f"WHERE date >= ? AND UPPER(symbol) IN ({placeholders})"
                )
                rows = cur.execute(query, [start_date, *sorted_syms]).fetchall()
            else:
                rows = []
        else:
            rows = cur.execute(
                "SELECT UPPER(symbol), date, close FROM daily_price WHERE date >= ?",
                (start_date,),
            ).fetchall()

        for sym, raw_d, raw_c in rows:
            if not sym:
                continue
            d = _normalize_date_str(raw_d)
            c = _parse_positive_close(raw_c)
            if d is None or c is None:
                continue
            all_db_symbols.add(sym)
            db_prices.setdefault(sym, {})[d] = c

        return db_prices, all_db_symbols, db_spy_dates
    except sqlite3.Error as e:
        raise AuditInputError(f"SQLite error reading {db_path}: {e}") from e
    finally:
        conn.close()


def _load_ap_kline(
    yearly_files: Dict[int, Path],
    *,
    start_year: int,
    required_end_year: Optional[int],
    target_symbols: Set[str],
) -> Tuple[Dict[str, Dict[str, float]], Set[str], List[int]]:
    selected_years = sorted(y for y in yearly_files if y >= start_year)
    if not selected_years:
        raise AuditInputError(
            f"no kline parquet files covering start year {start_year} (found: {sorted(yearly_files)})"
        )

    max_needed_year = max(selected_years)
    if required_end_year is not None and required_end_year > max_needed_year:
        max_needed_year = required_end_year

    expected_years = list(range(start_year, max_needed_year + 1))
    missing_years = [y for y in expected_years if y not in yearly_files]
    if missing_years:
        raise AuditInputError(
            f"missing kline parquet year(s) {missing_years} "
            f"(required {start_year}..{max_needed_year}, found {sorted(yearly_files)})"
        )

    keep_symbols = set(target_symbols) | {"SPY"}
    ap_prices: Dict[str, Dict[str, float]] = {}
    ap_spy_dates: Set[str] = set()

    for year in selected_years:
        path = yearly_files[year]
        try:
            schema_names = set(pq.read_schema(path).names)
        except Exception as e:
            raise AuditInputError(f"failed to read kline schema {path}: {e}") from e

        missing_cols = sorted(_REQUIRED_KLINE_COLS - schema_names)
        if missing_cols:
            raise AuditInputError(
                f"kline parquet {path} missing required columns: {missing_cols}"
            )

        df = pd.read_parquet(path, columns=["datetime", "coin", "close"])
        if df.empty:
            continue

        coins = df["coin"].astype(str).str.strip().str.upper()
        mask = coins.isin(keep_symbols)
        if not mask.any():
            continue

        sub = df.loc[mask, ["datetime", "close"]].copy()
        sub["coin"] = coins.loc[mask]
        dt_series = pd.to_datetime(sub["datetime"], errors="coerce")
        sub["date_str"] = dt_series.dt.strftime("%Y-%m-%d")

        for sym, d, raw_c in zip(sub["coin"], sub["date_str"], sub["close"]):
            if not isinstance(d, str) or len(d) != 10:
                continue
            c = _parse_positive_close(raw_c)
            if c is None:
                continue
            if sym == "SPY":
                ap_spy_dates.add(d)
            if sym in target_symbols:
                ap_prices.setdefault(sym, {})[d] = c

    return ap_prices, ap_spy_dates, selected_years


def _compute_adjusted_series(
    eval_dates: Sequence[str],
    ap_raw_map: Dict[str, float],
    splits: Sequence[SplitEvent],
    *,
    anchor_date: str,
    include_spin: bool,
) -> List[float]:
    """Compute AlphaPilot close adjusted to anchor_date for each date in sorted eval_dates."""
    active_splits = [
        s for s in splits
        if s.date <= anchor_date and (include_spin or not s.spin)
    ]
    n = len(eval_dates)
    adjusted = [0.0] * n
    cum_factor = 1.0
    sp_idx = len(active_splits) - 1

    for i in range(n - 1, -1, -1):
        d = eval_dates[i]
        while sp_idx >= 0 and active_splits[sp_idx].date > d:
            ev = active_splits[sp_idx]
            cum_factor *= ev.denominator / ev.numerator
            sp_idx -= 1
        adjusted[i] = ap_raw_map[d] * cum_factor

    return adjusted


def _find_breaches(
    eval_dates: Sequence[str],
    db_map: Dict[str, float],
    ap_adj: Sequence[float],
    tol: float,
) -> List[Tuple[int, str, float, float, float, float]]:
    """Return list of (idx, date, db_close, adj_close, ratio, log_diff) exceeding tol."""
    breaches: List[Tuple[int, str, float, float, float, float]] = []
    for idx, d in enumerate(eval_dates):
        db_c = db_map[d]
        adj_c = ap_adj[idx]
        if adj_c <= 0.0 or not math.isfinite(adj_c):
            continue
        ratio = db_c / adj_c
        log_diff = abs(math.log(ratio))
        if log_diff > tol:
            breaches.append((idx, d, db_c, adj_c, ratio, log_diff))
    return breaches


def _trailing_contiguous_ratios(
    breaches: Sequence[Tuple[int, str, float, float, float, float]],
) -> List[float]:
    """Extract db/adj ratios from the last contiguous breaching run."""
    if not breaches:
        return []
    ratios = [breaches[-1][4]]
    prev_idx = breaches[-1][0]
    for item in reversed(breaches[:-1]):
        if item[0] == prev_idx - 1:
            ratios.append(item[4])
            prev_idx = item[0]
        else:
            break
    return ratios


def _same_scale_direction(observed_ratio: float, expected_ratio: float) -> bool:
    return (
        (observed_ratio > 1.0 and expected_ratio > 1.0)
        or (observed_ratio < 1.0 and expected_ratio < 1.0)
    )


def _within_pct(observed: float, expected: float, pct: float = 0.10) -> bool:
    if expected <= 0.0:
        return False
    return abs(observed - expected) / expected <= pct


def audit_prices(
    *,
    db_path: Path,
    kline_dir: Path,
    splits_parquet: Path,
    start_date: str = "2021-02-01",
    end_date: Optional[str] = None,
    symbols: Optional[Iterable[str]] = None,
    tol: float = DEFAULT_REBASE_LOG_TOL,
    include_spinoffs: bool = False,
) -> Dict[str, Any]:
    """Run read-only offline price audit against AlphaPilot kline + splits."""
    norm_start = _normalize_date_str(start_date)
    if norm_start is None:
        raise AuditInputError(f"invalid start_date: {start_date!r}")

    norm_end: Optional[str] = None
    if end_date is not None:
        norm_end = _normalize_date_str(end_date)
        if norm_end is None:
            raise AuditInputError(f"invalid end_date: {end_date!r}")
        if norm_end < norm_start:
            raise AuditInputError(f"end_date ({norm_end}) < start_date ({norm_start})")

    if isinstance(tol, (bool, np.bool_)) or not math.isfinite(tol) or tol < 0.0:
        raise AuditInputError(f"invalid tol: {tol!r}")

    symbols_filter: Optional[Set[str]] = None
    if symbols is not None:
        symbols_filter = {s.strip().upper() for s in symbols if s and s.strip()}

    yearly_files = _discover_yearly_parquets(Path(kline_dir))
    splits_by_sym, invalid_split_rows = _load_splits(Path(splits_parquet))
    db_prices, all_db_symbols, db_spy_dates = _load_db_prices(
        Path(db_path), start_date=norm_start, symbols_filter=symbols_filter,
    )

    # SPY calendar coverage gate (strict fail-closed)
    if not db_spy_dates:
        raise AuditInputError(
            f"market.db has no valid SPY trading dates on/after {norm_start}; "
            "cannot verify calendar coverage"
        )

    start_year = int(norm_start[:4])
    required_end_year = (
        int(norm_end[:4]) if norm_end is not None else int(max(db_spy_dates)[:4])
    )
    ap_prices, ap_spy_dates, loaded_years = _load_ap_kline(
        yearly_files,
        start_year=start_year,
        required_end_year=required_end_year,
        target_symbols=all_db_symbols,
    )

    if norm_end is None:
        common_spy = db_spy_dates & ap_spy_dates
        if not common_spy:
            raise AuditInputError(
                f"no overlapping SPY trading dates between market.db and AlphaPilot kline "
                f"on/after {norm_start}"
            )
        resolved_end = max(common_spy)
    else:
        resolved_end = norm_end

    expected_spy = {d for d in db_spy_dates if norm_start <= d <= resolved_end}
    if not expected_spy:
        raise AuditInputError(
            f"market.db has no valid SPY trading dates in [{norm_start}, {resolved_end}]"
        )
    missing_spy = sorted(expected_spy - ap_spy_dates)
    if missing_spy:
        raise AuditInputError(
            f"AlphaPilot kline missing {len(missing_spy)} SPY trading date(s) in "
            f"[{norm_start}, {resolved_end}]: span {missing_spy[0]}..{missing_spy[-1]} "
            f"(sample: {missing_spy[:5]})"
        )

    repair_symbols: List[str] = []
    spinoff_symbols: List[str] = []
    anchor_mismatch_symbols: List[str] = []
    minor_single_day_outliers: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    db_only_symbols: List[str] = []
    overlap_symbols = 0
    counts = {
        "clean": 0,
        "repair_symbols": 0,
        "unadjusted_split": 0,
        "premature_partial_cliff": 0,
        "unexplained_scale_mismatch": 0,
        "spinoff_divergence": 0,
        "anchor_mismatch": 0,
        "minor_single_day_outliers": 0,
    }

    for sym in sorted(all_db_symbols):
        db_map = db_prices.get(sym, {})
        ap_map = ap_prices.get(sym, {})
        all_common = sorted(set(db_map.keys()) & set(ap_map.keys()))
        if not all_common:
            db_only_symbols.append(sym)
            continue

        # Anchor is independent of --end-date: always latest common date across ALL loaded years
        anchor_date = all_common[-1]
        eval_dates = [d for d in all_common if norm_start <= d <= resolved_end]
        if not eval_dates:
            db_only_symbols.append(sym)
            continue

        overlap_symbols += 1

        db_anchor = db_map[anchor_date]
        ap_raw_anchor = ap_map[anchor_date]
        anchor_ratio = db_anchor / ap_raw_anchor
        anchor_log_diff = abs(math.log(anchor_ratio))

        if anchor_log_diff > tol:
            anchor_mismatch_symbols.append(sym)
            counts["anchor_mismatch"] += 1
            findings.append({
                "symbol": sym,
                "category": "anchor_mismatch",
                "anchor_date": anchor_date,
                "db_anchor_close": round(db_anchor, 6),
                "ap_raw_anchor_close": round(ap_raw_anchor, 6),
                "anchor_ratio": round(anchor_ratio, 6),
                "anchor_log_diff": round(anchor_log_diff, 6),
            })
            continue

        sym_splits = splits_by_sym.get(sym, [])
        adj_no_spin = _compute_adjusted_series(
            eval_dates, ap_map, sym_splits, anchor_date=anchor_date, include_spin=False,
        )
        breaches_no_spin = _find_breaches(eval_dates, db_map, adj_no_spin, tol)

        if not breaches_no_spin:
            counts["clean"] += 1
            continue

        active_spins = [s for s in sym_splits if s.spin and s.date <= anchor_date]
        breaches_with_spin: Optional[List[Tuple[int, str, float, float, float, float]]] = None
        if active_spins:
            adj_with_spin = _compute_adjusted_series(
                eval_dates, ap_map, sym_splits, anchor_date=anchor_date, include_spin=True,
            )
            breaches_with_spin = _find_breaches(eval_dates, db_map, adj_with_spin, tol)
            if not breaches_with_spin:
                spinoff_symbols.append(sym)
                counts["spinoff_divergence"] += 1
                findings.append({
                    "symbol": sym,
                    "category": "spinoff_divergence",
                    "anchor_date": anchor_date,
                    "breach_days": len(breaches_no_spin),
                    "max_log_diff": round(max(b[5] for b in breaches_no_spin), 6),
                    "spinoff_dates": [s.date for s in active_spins],
                })
                continue

        # Both tracks have residuals (or no spinoffs exist): pick track with fewer breaches
        # to cleanly isolate the residual cliff without spinoff offset masking it.
        if breaches_with_spin is not None and len(breaches_with_spin) < len(breaches_no_spin):
            active_breaches = breaches_with_spin
            diagnostic_track = "with_spin"
        else:
            active_breaches = breaches_no_spin
            diagnostic_track = "no_spin"

        last_breach = active_breaches[-1]
        last_breach_idx = last_breach[0]
        last_breach_date = last_breach[1]
        break_date = eval_dates[last_breach_idx + 1] if (last_breach_idx + 1 < len(eval_dates)) else None
        pre_cliff_ratios = _trailing_contiguous_ratios(active_breaches)
        pre_cliff_median = statistics.median(pre_cliff_ratios)
        max_log_diff = max(b[5] for b in active_breaches)

        # 1) Check premature_partial_cliff: associated split/spinoff strictly 2..20 calendar days after break_date
        premature_match: Optional[Tuple[int, SplitEvent]] = None
        if break_date is not None:
            bd_obj = date.fromisoformat(break_date)
            for ev in sym_splits:
                if ev.date > anchor_date:
                    continue
                cal_gap = (date.fromisoformat(ev.date) - bd_obj).days
                if 2 <= cal_gap <= 20:
                    expected_ratio = ev.numerator / ev.denominator
                    if _same_scale_direction(pre_cliff_median, expected_ratio):
                        if premature_match is None or cal_gap < premature_match[0]:
                            premature_match = (cal_gap, ev)

        if premature_match is not None:
            _, ev = premature_match
            gap_trading_days = sum(1 for d in all_common if break_date <= d < ev.date)
            repair_symbols.append(sym)
            counts["premature_partial_cliff"] += 1
            findings.append({
                "symbol": sym,
                "category": "premature_partial_cliff",
                "anchor_date": anchor_date,
                "split_date": ev.date,
                "break_date": break_date,
                "gap_trading_days": gap_trading_days,
                "breach_days": len(active_breaches),
                "pre_cliff_median_ratio": round(pre_cliff_median, 6),
                "max_log_diff": round(max_log_diff, 6),
                "diagnostic_track": diagnostic_track,
            })
            continue

        # 2) Check unadjusted_split against spin == False splits within [norm_start, anchor_date]
        non_spin_splits = [
            s for s in sym_splits
            if not s.spin and norm_start <= s.date <= anchor_date
        ]
        matched_split: Optional[SplitEvent] = None
        if break_date is not None:
            bd_obj = date.fromisoformat(break_date)
            for ev in non_spin_splits:
                if abs((date.fromisoformat(ev.date) - bd_obj).days) <= 3:
                    matched_split = ev
                    break

            if matched_split is None:
                for ev in non_spin_splits:
                    if abs((date.fromisoformat(ev.date) - bd_obj).days) <= 14:
                        expected_ratio = ev.numerator / ev.denominator
                        if _within_pct(pre_cliff_median, expected_ratio, 0.10):
                            matched_split = ev
                            break
        else:
            later_splits = [s for s in non_spin_splits if s.date > last_breach_date]
            for ev in later_splits:
                expected_ratio = ev.numerator / ev.denominator
                if _within_pct(pre_cliff_median, expected_ratio, 0.10):
                    matched_split = ev
                    break
            if matched_split is None and later_splits:
                cum_expected = 1.0
                for ev in later_splits:
                    cum_expected *= ev.numerator / ev.denominator
                if _within_pct(pre_cliff_median, cum_expected, 0.10):
                    matched_split = later_splits[0]

        if matched_split is not None:
            repair_symbols.append(sym)
            counts["unadjusted_split"] += 1
            findings.append({
                "symbol": sym,
                "category": "unadjusted_split",
                "anchor_date": anchor_date,
                "split_date": matched_split.date,
                "break_date": break_date,
                "breach_days": len(active_breaches),
                "pre_cliff_median_ratio": round(pre_cliff_median, 6),
                "max_log_diff": round(max_log_diff, 6),
                "diagnostic_track": diagnostic_track,
            })
            continue

        # 3) Unexplained scale mismatch vs minor single-day outlier
        if len(active_breaches) >= 2 or max_log_diff >= _MINOR_SINGLE_DAY_LOG_CAP:
            repair_symbols.append(sym)
            counts["unexplained_scale_mismatch"] += 1
            findings.append({
                "symbol": sym,
                "category": "unexplained_scale_mismatch",
                "anchor_date": anchor_date,
                "split_date": None,
                "break_date": break_date,
                "breach_days": len(active_breaches),
                "pre_cliff_median_ratio": round(pre_cliff_median, 6),
                "max_log_diff": round(max_log_diff, 6),
                "diagnostic_track": diagnostic_track,
            })
        else:
            b = active_breaches[0]
            counts["minor_single_day_outliers"] += 1
            minor_single_day_outliers.append({
                "symbol": sym,
                "date": b[1],
                "db_close": round(b[2], 6),
                "ap_adj_close": round(b[3], 6),
                "ratio": round(b[4], 6),
                "log_diff": round(b[5], 6),
            })

    if overlap_symbols == 0:
        raise AuditInputError(
            f"zero overlapping symbols between market.db ({len(all_db_symbols)} target symbol(s)) "
            f"and AlphaPilot kline in [{norm_start}, {resolved_end}]"
        )

    repair_symbols.sort()
    spinoff_symbols.sort()
    anchor_mismatch_symbols.sort()
    counts["repair_symbols"] = len(repair_symbols)

    return {
        "meta": {
            "db_path": str(Path(db_path).resolve()),
            "kline_dir": str(Path(kline_dir).resolve()),
            "splits_parquet": str(Path(splits_parquet).resolve()),
            "start_date": norm_start,
            "end_date": resolved_end,
            "tol": tol,
            "include_spinoffs": include_spinoffs,
        },
        "coverage": {
            "db_symbols_total": len(all_db_symbols),
            "ap_overlap_symbols": overlap_symbols,
            "db_only_symbols_count": len(db_only_symbols),
            "db_only_symbols_sample": sorted(db_only_symbols)[:20],
            "loaded_years": loaded_years,
            "invalid_split_rows": invalid_split_rows,
            "spy_trading_days_checked": len(expected_spy),
        },
        "counts": counts,
        "repair_symbols": repair_symbols,
        "spinoff_symbols": spinoff_symbols,
        "anchor_mismatch_symbols": anchor_mismatch_symbols,
        "minor_single_day_outliers": minor_single_day_outliers,
        "findings": findings,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only offline audit of market.db daily_price against AlphaPilot kline + splits."
    )
    parser.add_argument("--kline-dir", required=True, help="Directory of yearly AlphaPilot kline parquet files")
    parser.add_argument("--splits-parquet", required=True, help="Path to AlphaPilot splits.parquet")
    parser.add_argument("--db", default=str(MARKET_DB_PATH), help="Path to SQLite market.db (opened read-only)")
    parser.add_argument("--start-date", default="2021-02-01", help="Audit start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", default=None, help="Audit end date (YYYY-MM-DD; default latest common date)")
    parser.add_argument("--symbols", default=None, help="Optional comma-separated symbol filter")
    parser.add_argument("--tol", type=float, default=DEFAULT_REBASE_LOG_TOL, help="Symmetric log close tolerance")
    parser.add_argument("--output-json", default=None, help="Write full audit report JSON to this path")
    parser.add_argument("--output-symbols", default=None, help="Write actionable symbol list (one per line)")
    parser.add_argument(
        "--fail-on-findings",
        action="store_true",
        help="Exit 1 if repair_symbols or anchor_mismatch_symbols (or spinoff_symbols with --include-spinoffs) is non-empty",
    )
    parser.add_argument(
        "--include-spinoffs",
        action="store_true",
        help="Include spinoff_symbols in --fail-on-findings and --output-symbols",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    symbols_list = (
        [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.symbols
        else None
    )

    try:
        report = audit_prices(
            db_path=Path(args.db),
            kline_dir=Path(args.kline_dir),
            splits_parquet=Path(args.splits_parquet),
            start_date=args.start_date,
            end_date=args.end_date,
            symbols=symbols_list,
            tol=args.tol,
            include_spinoffs=args.include_spinoffs,
        )
    except AuditInputError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.output_symbols:
        out_syms = Path(args.output_symbols)
        out_syms.parent.mkdir(parents=True, exist_ok=True)
        sym_set = set(report["repair_symbols"])
        if args.include_spinoffs:
            sym_set |= set(report["spinoff_symbols"])
        lines = sorted(sym_set)
        out_syms.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")

    counts = report["counts"]
    cov = report["coverage"]
    print(
        f"AlphaPilot Price Audit [{report['meta']['start_date']}..{report['meta']['end_date']}] "
        f"overlap={cov['ap_overlap_symbols']}/{cov['db_symbols_total']} "
        f"years={cov['loaded_years']} invalid_splits={cov['invalid_split_rows']} | "
        f"clean={counts['clean']} repair={counts['repair_symbols']} "
        f"(unadj={counts['unadjusted_split']}, cliff={counts['premature_partial_cliff']}, "
        f"unexp={counts['unexplained_scale_mismatch']}) "
        f"spinoff={counts['spinoff_divergence']} anchor_mismatch={counts['anchor_mismatch']} "
        f"minor={counts['minor_single_day_outliers']}"
    )

    if args.fail_on_findings:
        has_findings = bool(report["repair_symbols"] or report["anchor_mismatch_symbols"])
        if args.include_spinoffs and report["spinoff_symbols"]:
            has_findings = True
        if has_findings:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
