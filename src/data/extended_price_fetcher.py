"""
Extended Price Fetcher — yfinance batch download for the bulk of the universe.

Downloads OHLCV daily prices for `get_yfinance_price_targets()` (matrix #7):
the current base universe minus the FMP overlay tier that
`price_fetcher.get_fmp_price_targets()` covers. Stores in market.db
daily_price table (schema unchanged by the migration).

Usage:
    from src.data.extended_price_fetcher import update_extended_prices
    result = update_extended_prices()                # Incremental (daily)
    result = update_extended_prices(full_backfill=True)  # 5-year backfill
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from src.data.price_split_guard import (
    OverlapCheckResult,
    _normalize_date_str,
    inspect_overlap,
    validate_full_replacement,
)

logger = logging.getLogger(__name__)

try:
    from config.settings import (
        EXTENDED_PRICE_BACKFILL_START,
        EXTENDED_PRICE_CHUNK_SIZE,
        EXTENDED_PRICE_INCREMENTAL_PERIOD,
    )
except ImportError:
    EXTENDED_PRICE_CHUNK_SIZE = 200
    EXTENDED_PRICE_BACKFILL_START = "2021-02-01"
    EXTENDED_PRICE_INCREMENTAL_PERIOD = "5d"


def _extract_field_frame(
    data: pd.DataFrame, field: str, symbols: List[str],
) -> pd.DataFrame:
    """Extract a single field from yf.download MultiIndex DataFrame.

    Reuses the proven pattern from broad_market_scan.py.
    """
    if data is None or data.empty:
        return pd.DataFrame()

    if isinstance(data.columns, pd.MultiIndex):
        level0 = set(data.columns.get_level_values(0))
        level1 = set(data.columns.get_level_values(1))

        if field in level0:
            frame = data[field]
        elif field in level1:
            frame = data.xs(field, axis=1, level=1)
        else:
            return pd.DataFrame()

        if isinstance(frame, pd.Series):
            name = symbols[0] if len(symbols) == 1 else str(frame.name)
            return frame.to_frame(name=name)
        return frame.copy()

    if field not in data.columns:
        return pd.DataFrame()

    series = data[field]
    if isinstance(series, pd.Series):
        name = symbols[0] if len(symbols) == 1 else str(series.name or field)
        return series.to_frame(name=name)
    return series.copy()


def _normalize_ohlcv(
    data: pd.DataFrame,
    symbols: List[str],
    *,
    drop_invalid_close: bool = True,
) -> Dict[str, pd.DataFrame]:
    """Normalize yf.download result into {symbol: DataFrame(date, open, high, low, close, volume)}.

    Extends broad_market_scan's normalize_downloaded_frames to extract full OHLCV.
    """
    fields = ["Open", "High", "Low", "Close", "Volume"]
    frames = {}
    for field in fields:
        frames[field] = _extract_field_frame(data, field, symbols)

    close_frame = frames["Close"]
    if close_frame.empty:
        return {}

    available = [
        sym for sym in symbols
        if sym in close_frame.columns
        and sym in frames["Volume"].columns
    ]

    normalized = {}
    for sym in available:
        try:
            parts = []
            for field, col_name in [
                ("Open", "open"),
                ("High", "high"),
                ("Low", "low"),
                ("Close", "close"),
                ("Volume", "volume"),
            ]:
                if sym in frames[field].columns:
                    series = pd.to_numeric(frames[field][sym], errors="coerce")
                    parts.append(series.rename(col_name))

            if len(parts) < 5:
                continue

            df = pd.concat(parts, axis=1)
            if drop_invalid_close:
                df = df.dropna(subset=["close"])
            else:
                df = df.dropna(how="all")
            if df.empty:
                continue

            df = df.sort_index()
            # Convert index to date strings
            df.index = pd.to_datetime(df.index)
            df["date"] = df.index.strftime("%Y-%m-%d")
            df = df.reset_index(drop=True)
            normalized[sym] = df
        except Exception as e:
            logger.debug("Failed to normalize %s: %s", sym, e)

    return normalized


def _yf_download_ohlcv(
    symbols: List[str],
    period: Optional[str] = None,
    start: Optional[str] = None,
    *,
    drop_invalid_close: bool = True,
) -> Dict[str, pd.DataFrame]:
    """Batch download OHLCV data via yfinance.

    Args:
        symbols: List of ticker symbols.
        period: yfinance period string (e.g., "5d", "1y"). Mutually exclusive with start.
        start: Start date string "YYYY-MM-DD". If given, downloads from start to today.

    Returns:
        {symbol: DataFrame(date, open, high, low, close, volume)}
    """
    import yfinance as yf

    if not symbols:
        return {}

    chunk_size = EXTENDED_PRICE_CHUNK_SIZE
    total_chunks = (len(symbols) + chunk_size - 1) // chunk_size
    all_frames = {}

    for i in range(0, len(symbols), chunk_size):
        chunk = symbols[i:i + chunk_size]
        chunk_no = i // chunk_size + 1
        logger.info(
            "Downloading chunk %d/%d (%d symbols)...",
            chunk_no, total_chunks, len(chunk),
        )

        download_kwargs = {
            "interval": "1d",
            "auto_adjust": False,
            "progress": False,
            "group_by": "column",
            "threads": True,
            "timeout": 30,
        }
        if start:
            download_kwargs["start"] = start
        elif period:
            download_kwargs["period"] = period
        else:
            download_kwargs["period"] = EXTENDED_PRICE_INCREMENTAL_PERIOD

        for attempt in range(2):
            try:
                data = yf.download(chunk, **download_kwargs)
                chunk_frames = _normalize_ohlcv(
                    data, chunk, drop_invalid_close=drop_invalid_close,
                )
                all_frames.update(chunk_frames)
                break
            except Exception as e:
                if attempt == 0:
                    logger.warning(
                        "Chunk %d failed (attempt 1), retrying in 5s: %s",
                        chunk_no, e,
                    )
                    time.sleep(5)
                else:
                    logger.error("Chunk %d failed permanently, skipping: %s", chunk_no, e)

        if i + chunk_size < len(symbols):
            time.sleep(1)

    return all_frames


def _legacy_extended_only_targets() -> List[str]:
    """Pre-bootstrap fallback list: extended cache − core pool.

    The formula is spelled out here rather than delegating to
    `extended_universe_manager.get_extended_only_symbols()` for two reasons:
    that function forwards to `get_yfinance_price_targets()` from matrix #8
    onward (delegating would recurse), and Stop G phase 2 deletes it — the
    fallback must not disappear with it.
    """
    from src.data.extended_universe_manager import get_extended_symbols
    from src.data.pool_manager import get_symbols as get_pool_symbols

    return sorted(set(get_extended_symbols()) - set(get_pool_symbols()))


def get_yfinance_price_targets(store=None) -> List[str]:
    """yfinance daily-price targets = current base universe − FMP tier (matrix #7).

    The complement of `price_fetcher.get_fmp_price_targets()` (matrix #6, P1):
    together the two legs cover the whole base universe, with FMP credits spent
    only on the overlay tier.

    Pre-bootstrap (`extended_membership` still empty between the Stop B merge
    and the Stop C bootstrap run) the FMP leg is itself still on its legacy
    Core targets, so this degrades to the pre-migration `extended − core` list
    with a logged warning. Semantics switch by themselves once membership
    exists.

    Args:
        store: **MarketStore** — forwarded to the resolver and to
            `get_fmp_price_targets()`. The overlay loaders behind the FMP tier
            read company.db through their own default store; do not pass a
            CompanyStore here.
    """
    from src.data.universe_resolver import current_base_universe

    try:
        base = current_base_universe(store=store)
    except Exception as e:
        from src.data.universe_resolver import is_prebootstrap_universe_error
        if not is_prebootstrap_universe_error(e):
            raise
        logger.warning(
            "current_base_universe unavailable, yfinance price targets stay on "
            "the legacy extended-minus-core list: %s", e
        )
        return _legacy_extended_only_targets()

    from src.data.price_fetcher import get_fmp_price_targets

    fmp_tier = {s.upper() for s in get_fmp_price_targets(
        store=store, base_symbols=base)}
    from src.data.pool_manager import get_symbols as get_pool_symbols
    legacy_core = {s.upper() for s in get_pool_symbols()}
    return sorted(({s.upper() for s in base} | legacy_core) - fmp_tier)


# Incremental runs skip symbols whose newest price is older than this; they are
# almost always delisted and only add "possibly delisted" errors (2026-10-25:
# 82 of 2938 broad symbols). Every Monday they are retried from their last price,
# so a long halt or outage heals within a week. full_backfill still tries them.
STALE_PRICE_SKIP_DAYS = 30
STALE_PRICE_RETRY_WEEKDAY = 0  # Monday


def _max_valid_date(df: Optional[pd.DataFrame]) -> Optional[str]:
    if df is None or df.empty or "date" not in df.columns:
        return None
    dates = [
        d for raw in df["date"]
        if (d := _normalize_date_str(raw)) is not None
    ]
    return max(dates) if dates else None


def _refetch_and_replace_symbol(
    store: Any,
    sym: str,
    incoming_df: pd.DataFrame,
    check: OverlapCheckResult,
) -> Tuple[bool, int]:
    """Fail-closed full-history refetch and atomic overwrite for one symbol."""
    try:
        existing_rows = store.get_daily_prices(sym)
    except Exception as e:
        logger.error("Split guard failed reading existing rows for %s: %s", sym, e)
        return False, 0

    existing_dates = {
        d for r in existing_rows
        if (d := _normalize_date_str(r.get("date"))) is not None
    }
    if not existing_dates:
        logger.error(
            "Split guard aborted full refetch for %s: no valid existing dates in store",
            sym,
        )
        return False, 0

    refetch_start = min(min(existing_dates), EXTENDED_PRICE_BACKFILL_START)
    if check.event is not None:
        logger.warning(
            "Retroactive rebase detected for %s on %s "
            "(stored=%.4f, incoming=%.4f, ratio=%.4f, log_diff=%.4f); "
            "refetching full history from %s",
            sym,
            check.event.date,
            check.event.stored_close,
            check.event.incoming_close,
            check.event.ratio,
            check.event.log_diff,
            refetch_start,
        )
    else:
        logger.warning(
            "Zero overlap detected for %s (stored_valid=%d, incoming_rows=%d); "
            "refetching full history from %s",
            sym,
            check.stored_valid_count,
            len(incoming_df),
            refetch_start,
        )

    try:
        frames = _yf_download_ohlcv(
            [sym], start=refetch_start, drop_invalid_close=False,
        )
    except Exception as e:
        logger.error("Full-history download failed for %s: %s", sym, e)
        return False, 0

    full_df = frames.get(sym)
    incoming_max_date = _max_valid_date(incoming_df)
    ok, reason = validate_full_replacement(
        full_df,
        existing_dates=existing_dates,
        incoming_max_date=incoming_max_date,
        incoming_df=incoming_df,
    )
    if not ok:
        logger.error(
            "Full-history replacement rejected for %s (%s); keeping existing DB rows untouched",
            sym,
            reason,
        )
        return False, 0

    try:
        n = store.upsert_daily_prices_df(sym, full_df)
        logger.info(
            "Full-history self-heal succeeded for %s (%d rows from %s)",
            sym,
            n,
            refetch_start,
        )
        return True, n
    except Exception as e:
        logger.error("Failed to upsert full-history replacement for %s: %s", sym, e)
        return False, 0


def update_extended_prices(
    full_backfill: bool = False,
    symbols: Optional[List[str]] = None,
    start_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Update yfinance-sourced daily prices in market.db.

    Args:
        full_backfill: Force 5-year backfill for all symbols.
        symbols: Override symbol list (default: get_yfinance_price_targets()).
        start_date: Optional incremental start date for symbols with existing history.
            With it set, symbols whose newest stored price is older than
            STALE_PRICE_SKIP_DAYS before today are skipped and reported in "stale".

    Returns:
        Stats dict with total, success, failed, rows_inserted.
    """
    from src.data.market_store import get_store

    if symbols is None:
        symbols = get_yfinance_price_targets()

    if not symbols:
        logger.warning("No yfinance price targets to update")
        return {"total": 0, "success": 0, "failed": [], "rows_inserted": 0}

    store = get_store()
    logger.info("Extended price update: %d symbols", len(symbols))

    # Partition symbols into backfill vs incremental
    backfill_symbols = []
    incremental_symbols = []
    stale_symbols = []
    retry_symbols = []
    stored_recent: Dict[str, List[Dict[str, Any]]] = {}
    stale_before = None
    if start_date:
        from datetime import date, timedelta
        stale_before = (date.today() - timedelta(days=STALE_PRICE_SKIP_DAYS)).isoformat()
        retry_stale = date.today().weekday() == STALE_PRICE_RETRY_WEEKDAY

    if full_backfill:
        backfill_symbols = symbols
    else:
        for sym in symbols:
            rows = store.get_daily_prices(sym, limit=15)
            if not rows:
                backfill_symbols.append(sym)
            elif stale_before and str(rows[0].get("date", "")) < stale_before:
                if retry_stale:
                    retry_symbols.append((sym, str(rows[0]["date"])))
                    stored_recent[sym] = rows
                else:
                    stale_symbols.append(sym)
            else:
                incremental_symbols.append(sym)
                stored_recent[sym] = rows

    logger.info(
        "Backfill: %d symbols, Incremental: %d symbols, Skipped stale: %d",
        len(backfill_symbols), len(incremental_symbols), len(stale_symbols),
    )
    if stale_symbols:
        logger.warning("Skipped stale (no price for %d+ days): %d symbols %s",
                       STALE_PRICE_SKIP_DAYS, len(stale_symbols), stale_symbols[:20])

    all_frames = {}
    stats = {
        "total": len(symbols),
        "success": 0,
        "failed": [],
        "rows_inserted": 0,
        "stale": stale_symbols,
        "refetched": [],
    }

    # Backfill batch (5-year history)
    if backfill_symbols:
        logger.info("Starting backfill from %s...", EXTENDED_PRICE_BACKFILL_START)
        dl_kwargs = {"drop_invalid_close": False} if full_backfill else {}
        frames = _yf_download_ohlcv(backfill_symbols, start=EXTENDED_PRICE_BACKFILL_START, **dl_kwargs)
        all_frames.update(frames)
        failed = set(backfill_symbols) - set(frames.keys())
        if failed:
            logger.warning("Backfill failed for %d symbols: %s", len(failed), sorted(failed)[:10])

    # Incremental batch (last 5 days)
    if incremental_symbols:
        if start_date:
            logger.info("Starting incremental update from %s...", start_date)
        else:
            logger.info("Starting incremental update (%s)...", EXTENDED_PRICE_INCREMENTAL_PERIOD)
        frames = _yf_download_ohlcv(
            incremental_symbols,
            period=None if start_date else EXTENDED_PRICE_INCREMENTAL_PERIOD,
            start=start_date,
        )
        all_frames.update(frames)
        failed = set(incremental_symbols) - set(frames.keys())
        if failed:
            logger.warning("Incremental failed for %d symbols: %s", len(failed), sorted(failed)[:10])

    # Weekly retry of stale symbols from their own last stored date
    if retry_symbols:
        retry_start = min(d for _, d in retry_symbols)
        names = [sym for sym, _ in retry_symbols]
        logger.info("Retrying %d stale symbols from %s", len(names), retry_start)
        frames = _yf_download_ohlcv(names, period=None, start=retry_start)
        all_frames.update(frames)
        stale_symbols.extend(sorted(set(names) - set(frames.keys())))

    # Upsert to market.db
    for sym, df in all_frames.items():
        if sym in stored_recent:
            check = inspect_overlap(stored_recent[sym], df, symbol=sym)
            needs_refetch = (
                check.event is not None
                or (
                    check.stored_valid_count > 0
                    and df is not None
                    and not df.empty
                    and check.overlap_count == 0
                )
            )
            if needs_refetch:
                ok, n = _refetch_and_replace_symbol(store, sym, df, check)
                if ok:
                    stats["success"] += 1
                    stats["rows_inserted"] += n
                    stats["refetched"].append(sym)
                else:
                    stats["failed"].append(sym)
                continue
        if full_backfill:
            try:
                existing_rows = store.get_daily_prices(sym)
            except Exception as e:
                logger.error("Full backfill failed reading existing rows for %s: %s", sym, e)
                stats["failed"].append(sym)
                continue
            existing_dates = {
                d for r in existing_rows
                if isinstance(r, Mapping) and (d := _normalize_date_str(r.get("date"))) is not None
            } if isinstance(existing_rows, (list, tuple)) else set()
            if existing_dates:
                ok, reason = validate_full_replacement(
                    df, existing_dates=existing_dates, incoming_max_date=max(existing_dates),
                )
                if not ok:
                    logger.error("Full backfill rejected for %s (%s); keeping DB untouched", sym, reason)
                    stats["failed"].append(sym)
                    continue
            elif df is not None and "close" in df.columns:
                df = df.dropna(subset=["close"])
                if df.empty:
                    stats["failed"].append(sym)
                    continue
        try:
            n = store.upsert_daily_prices_df(sym, df)
            stats["success"] += 1
            stats["rows_inserted"] += n
        except Exception as e:
            logger.error("Failed to upsert %s: %s", sym, e)
            stats["failed"].append(sym)

    stats["failed"].extend(sorted(
        set(symbols) - set(all_frames.keys()) - set(stats["failed"]) - set(stale_symbols)))

    logger.info(
        "Extended price update complete: %d/%d success, %d failed, %d rows",
        stats["success"], stats["total"], len(stats["failed"]), stats["rows_inserted"],
    )
    return stats
