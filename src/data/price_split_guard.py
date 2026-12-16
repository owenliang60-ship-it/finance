"""Guardrails for detecting retroactive split/dividend rebases during incremental price updates."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, Optional, Set, Tuple, Union

import numpy as np
import pandas as pd

DEFAULT_REBASE_LOG_TOL = 0.03

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_PREFIX_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T\s].*)?$")


@dataclass(frozen=True)
class RetroAdjustmentEvent:
    """Detected retroactive price-series rebase on an overlapping trading date."""

    symbol: str
    date: str
    stored_close: float
    incoming_close: float
    ratio: float
    log_diff: float
    overlap_count: int


@dataclass(frozen=True)
class OverlapCheckResult:
    """Summary of overlap inspection between stored history and incoming incremental rows."""

    event: Optional[RetroAdjustmentEvent]
    stored_valid_count: int
    overlap_count: int


def _normalize_date_str(value: Any) -> Optional[str]:
    """Normalize a date-like value to 'YYYY-MM-DD', returning None if invalid."""
    if value is None or isinstance(value, (bool, np.bool_)):
        return None

    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        return value.strftime("%Y-%m-%d")

    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")

    if isinstance(value, date):
        return value.isoformat()

    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if _ISO_DATE_RE.match(s):
            try:
                date.fromisoformat(s)
                return s
            except ValueError:
                return None
        if _DATE_PREFIX_RE.match(s):
            try:
                ts = pd.Timestamp(s)
                if pd.isna(ts):
                    return None
                return ts.strftime("%Y-%m-%d")
            except (ValueError, TypeError):
                return None
        return None

    return None


def _parse_positive_close(value: Any) -> Optional[float]:
    """Return a finite positive float close, rejecting bool/None/NaN/Inf/<=0."""
    if value is None or isinstance(value, (bool, np.bool_)):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0.0:
        return None
    return num


def _extract_date_close_map(
    rows_or_df: Union[Sequence[Mapping[str, Any]], pd.DataFrame, None],
) -> Dict[str, float]:
    """Build {YYYY-MM-DD: positive_close} keeping only valid records; later occurrence wins."""
    result: Dict[str, float] = {}
    if rows_or_df is None:
        return result

    if isinstance(rows_or_df, pd.DataFrame):
        if rows_or_df.empty:
            return result
        if "date" not in rows_or_df.columns or "close" not in rows_or_df.columns:
            return result
        for raw_date, raw_close in zip(rows_or_df["date"], rows_or_df["close"]):
            d = _normalize_date_str(raw_date)
            if d is None:
                continue
            c = _parse_positive_close(raw_close)
            if c is None:
                continue
            result[d] = c
        return result

    for row in rows_or_df:
        if not isinstance(row, Mapping):
            continue
        d = _normalize_date_str(row.get("date"))
        if d is None:
            continue
        c = _parse_positive_close(row.get("close"))
        if c is None:
            continue
        result[d] = c
    return result


def inspect_overlap(
    stored: Union[Sequence[Mapping[str, Any]], pd.DataFrame],
    incoming_df: Optional[pd.DataFrame],
    *,
    symbol: str = "",
    threshold: float = DEFAULT_REBASE_LOG_TOL,
) -> OverlapCheckResult:
    """Compare overlapping trading dates between stored prices and incoming rows.

    Returns an OverlapCheckResult containing the latest date whose symmetric log
    close discrepancy exceeds `threshold` (if any), along with valid stored and
    overlap counts.
    """
    if isinstance(threshold, (bool, np.bool_)) or not math.isfinite(threshold) or threshold < 0.0:
        raise ValueError(f"threshold must be a finite non-negative float, got {threshold!r}")

    stored_map = _extract_date_close_map(stored)
    incoming_map = _extract_date_close_map(incoming_df)

    common_dates = sorted(set(stored_map.keys()) & set(incoming_map.keys()))
    overlap_count = len(common_dates)

    latest_event: Optional[RetroAdjustmentEvent] = None
    for d in common_dates:
        old_close = stored_map[d]
        in_close = incoming_map[d]
        ratio = in_close / old_close
        log_diff = abs(math.log(ratio))
        if log_diff > threshold:
            latest_event = RetroAdjustmentEvent(
                symbol=symbol,
                date=d,
                stored_close=old_close,
                incoming_close=in_close,
                ratio=ratio,
                log_diff=log_diff,
                overlap_count=overlap_count,
            )

    return OverlapCheckResult(
        event=latest_event,
        stored_valid_count=len(stored_map),
        overlap_count=overlap_count,
    )


def validate_full_replacement(
    refetch_df: Optional[pd.DataFrame],
    *,
    existing_dates: Set[str],
    incoming_max_date: Optional[str],
    incoming_df: Optional[pd.DataFrame] = None,
    threshold: float = DEFAULT_REBASE_LOG_TOL,
) -> Tuple[bool, str]:
    """Fail-closed gate verifying a full-history replacement before overwriting DB rows."""
    if refetch_df is None or refetch_df.empty:
        return False, "refetch_df is empty"

    if "date" not in refetch_df.columns or "close" not in refetch_df.columns:
        return False, "refetch_df missing required columns ('date', 'close')"

    refetched_dates: Set[str] = set()
    for idx, (raw_date, raw_close) in enumerate(zip(refetch_df["date"], refetch_df["close"])):
        d = _normalize_date_str(raw_date)
        if d is None:
            return False, f"invalid date at row {idx}: {raw_date!r}"
        c = _parse_positive_close(raw_close)
        if c is None:
            return False, f"invalid close at date {d}: {raw_close!r}"
        refetched_dates.add(d)

    norm_existing: Set[str] = set()
    for raw_d in existing_dates:
        nd = _normalize_date_str(raw_d)
        norm_existing.add(nd if nd is not None else str(raw_d))

    missing = sorted(norm_existing - refetched_dates)
    if missing:
        sample = ", ".join(missing[:5])
        return (
            False,
            f"missing {len(missing)} existing trading date(s) (sample: {sample})",
        )

    if incoming_max_date is not None and str(incoming_max_date).strip() != "":
        norm_max = _normalize_date_str(incoming_max_date)
        if norm_max is None:
            return False, f"invalid incoming_max_date: {incoming_max_date!r}"
        refetch_max = max(refetched_dates)
        if refetch_max < norm_max:
            return (
                False,
                f"refetch max date {refetch_max} regressed behind incoming_max_date {norm_max}",
            )

    if incoming_df is not None and not incoming_df.empty:
        incoming_valid = _extract_date_close_map(incoming_df)
        if incoming_valid:
            check = inspect_overlap(refetch_df, incoming_df, threshold=threshold)
            if check.overlap_count < 1:
                return False, "refetch_df has zero date overlap with incoming_df"
            if check.event is not None:
                return (
                    False,
                    f"refetch_df diverges from incoming_df on {check.event.date} "
                    f"(ratio={check.event.ratio:.4f}, log_diff={check.event.log_diff:.4f})",
                )

    return True, ""
