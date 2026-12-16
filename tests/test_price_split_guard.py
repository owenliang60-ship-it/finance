"""Tests for src/data/price_split_guard.py and split-guard integration in price fetchers."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.data.price_split_guard import (
    DEFAULT_REBASE_LOG_TOL,
    OverlapCheckResult,
    RetroAdjustmentEvent,
    inspect_overlap,
    validate_full_replacement,
)


class TestInspectOverlap:
    def test_within_threshold_returns_no_event(self):
        stored = [
            {"date": "2026-03-10", "close": 100.0},
            {"date": "2026-03-11", "close": 102.0},
            {"date": "2026-03-12", "close": 105.0},
        ]
        incoming = pd.DataFrame({
            "date": ["2026-03-11", "2026-03-12", "2026-03-13"],
            # ~1% drift, well within 3% default log tol
            "close": [103.0, 104.0, 106.0],
        })
        res = inspect_overlap(stored, incoming, symbol="AAPL")
        assert isinstance(res, OverlapCheckResult)
        assert res.event is None
        assert res.stored_valid_count == 3
        assert res.overlap_count == 2

    def test_forward_split_detects_latest_breach_date(self):
        stored = [
            {"date": "2026-03-09", "close": 200.0},
            {"date": "2026-03-10", "close": 210.0},
            {"date": "2026-03-11", "close": 220.0},
        ]
        # 2:1 forward split rebased incoming closes by 0.5x on all overlapping dates
        incoming = pd.DataFrame({
            "date": pd.to_datetime(["2026-03-10", "2026-03-11", "2026-03-12"]),
            "close": [105.0, 110.0, 112.0],
        })
        res = inspect_overlap(stored, incoming, symbol="APH")
        assert res.event is not None
        assert isinstance(res.event, RetroAdjustmentEvent)
        assert res.event.symbol == "APH"
        assert res.event.date == "2026-03-11"
        assert res.event.stored_close == pytest.approx(220.0)
        assert res.event.incoming_close == pytest.approx(110.0)
        assert res.event.ratio == pytest.approx(0.5)
        assert res.event.log_diff == pytest.approx(abs(math.log(0.5)))
        assert res.event.overlap_count == 2
        assert res.stored_valid_count == 3
        assert res.overlap_count == 2

    def test_reverse_split_detects_upward_rebase(self):
        stored = pd.DataFrame({
            "date": pd.to_datetime(["2026-03-10", "2026-03-11"]),
            "close": [5.0, 5.2],
        })
        # 1:10 reverse split -> 10x incoming close
        incoming = pd.DataFrame({
            "date": ["2026-03-10", "2026-03-11", "2026-03-12"],
            "close": [50.0, 52.0, 51.0],
        })
        res = inspect_overlap(stored, incoming, symbol="REV")
        assert res.event is not None
        assert res.event.date == "2026-03-11"
        assert res.event.ratio == pytest.approx(10.0)
        assert res.event.log_diff > DEFAULT_REBASE_LOG_TOL

    def test_ignores_nan_inf_zero_negative_and_bool_values(self):
        stored = [
            {"date": "2026-03-01", "close": None},
            {"date": "2026-03-02", "close": float("nan")},
            {"date": "2026-03-03", "close": float("inf")},
            {"date": "2026-03-04", "close": 0.0},
            {"date": "2026-03-05", "close": -10.0},
            {"date": "2026-03-06", "close": True},
            {"date": "2026-03-07", "close": np.bool_(True)},
            {"date": "2026-03-08", "close": 100.0},
        ]
        incoming = pd.DataFrame({
            "date": [
                "2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04",
                "2026-03-05", "2026-03-06", "2026-03-07", "2026-03-08",
            ],
            "close": [50.0, 50.0, 50.0, 50.0, 50.0, 50.0, 50.0, 100.5],
        })
        res = inspect_overlap(stored, incoming, symbol="EDGE")
        assert res.stored_valid_count == 1
        assert res.overlap_count == 1
        assert res.event is None

    def test_stored_without_close_field_reports_zero_valid_count(self):
        stored = [{"date": "2026-03-10"}, {"date": "2026-03-11"}]
        incoming = pd.DataFrame({"date": ["2026-03-12"], "close": [100.0]})
        res = inspect_overlap(stored, incoming, symbol="MOCK")
        assert res.stored_valid_count == 0
        assert res.overlap_count == 0
        assert res.event is None

    def test_zero_overlap_with_valid_stored_reports_overlap_zero(self):
        stored = [{"date": "2026-03-01", "close": 100.0}]
        incoming = pd.DataFrame({"date": ["2026-03-10"], "close": [105.0]})
        res = inspect_overlap(stored, incoming, symbol="GAP")
        assert res.stored_valid_count == 1
        assert res.overlap_count == 0
        assert res.event is None

    def test_duplicate_dates_last_occurrence_wins(self):
        stored = [
            {"date": "2026-03-10", "close": 200.0},
            {"date": "2026-03-10", "close": 100.0},
        ]
        incoming = pd.DataFrame({
            "date": ["2026-03-10", "2026-03-10"],
            "close": [50.0, 100.0],
        })
        res = inspect_overlap(stored, incoming, symbol="DUP")
        assert res.stored_valid_count == 1
        assert res.overlap_count == 1
        assert res.event is None


class TestValidateFullReplacement:
    def test_valid_full_replacement_passes(self):
        existing_dates = {"2026-03-01", "2026-03-02", "2026-03-03"}
        refetch_df = pd.DataFrame({
            "date": ["2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04"],
            "close": [50.0, 51.0, 52.0, 53.0],
        })
        incoming_df = pd.DataFrame({
            "date": ["2026-03-03", "2026-03-04"],
            "close": [52.0, 53.0],
        })
        ok, reason = validate_full_replacement(
            refetch_df,
            existing_dates=existing_dates,
            incoming_max_date="2026-03-04",
            incoming_df=incoming_df,
        )
        assert ok is True
        assert reason == ""

    def test_rejects_single_missing_existing_date(self):
        existing_dates = {f"2026-03-{d:02d}" for d in range(1, 21)}
        # Missing just 1 day out of 20 (95% coverage) -> still MUST be rejected
        refetch_dates = sorted(existing_dates - {"2026-03-10"}) + ["2026-03-21"]
        refetch_df = pd.DataFrame({
            "date": refetch_dates,
            "close": [100.0] * len(refetch_dates),
        })
        ok, reason = validate_full_replacement(
            refetch_df,
            existing_dates=existing_dates,
            incoming_max_date="2026-03-21",
        )
        assert ok is False
        assert "2026-03-10" in reason

    def test_rejects_new_listing_missing_one_of_three_days(self):
        existing_dates = {"2026-03-01", "2026-03-02", "2026-03-03"}
        refetch_df = pd.DataFrame({
            "date": ["2026-03-02", "2026-03-03", "2026-03-04"],
            "close": [10.0, 11.0, 12.0],
        })
        ok, reason = validate_full_replacement(
            refetch_df,
            existing_dates=existing_dates,
            incoming_max_date="2026-03-04",
        )
        assert ok is False
        assert "2026-03-01" in reason

    @pytest.mark.parametrize("bad_close", [float("nan"), float("inf"), 0.0, -5.0, True, None])
    def test_rejects_any_invalid_close_in_refetch(self, bad_close):
        existing_dates = {"2026-03-01", "2026-03-02"}
        refetch_df = pd.DataFrame({
            "date": ["2026-03-01", "2026-03-02", "2026-03-03"],
            "close": [100.0, bad_close, 102.0],
        })
        ok, reason = validate_full_replacement(
            refetch_df,
            existing_dates=existing_dates,
            incoming_max_date="2026-03-03",
        )
        assert ok is False
        assert "invalid close" in reason.lower()

    def test_rejects_latest_date_regression(self):
        existing_dates = {"2026-03-01", "2026-03-02"}
        refetch_df = pd.DataFrame({
            "date": ["2026-03-01", "2026-03-02"],
            "close": [100.0, 101.0],
        })
        ok, reason = validate_full_replacement(
            refetch_df,
            existing_dates=existing_dates,
            incoming_max_date="2026-03-05",
        )
        assert ok is False
        assert "2026-03-05" in reason

    def test_rejects_unaligned_scale_against_incoming(self):
        existing_dates = {"2026-03-01", "2026-03-02"}
        # Refetch returned stale pre-split 200.0 while incoming has post-split 100.0
        refetch_df = pd.DataFrame({
            "date": ["2026-03-01", "2026-03-02", "2026-03-03"],
            "close": [200.0, 202.0, 204.0],
        })
        incoming_df = pd.DataFrame({
            "date": ["2026-03-02", "2026-03-03"],
            "close": [101.0, 102.0],
        })
        ok, reason = validate_full_replacement(
            refetch_df,
            existing_dates=existing_dates,
            incoming_max_date="2026-03-03",
            incoming_df=incoming_df,
        )
        assert ok is False
        assert "2026-03-03" in reason

    def test_rejects_empty_or_missing_columns(self):
        ok1, _ = validate_full_replacement(None, existing_dates={"2026-03-01"}, incoming_max_date="2026-03-01")
        ok2, _ = validate_full_replacement(pd.DataFrame(), existing_dates={"2026-03-01"}, incoming_max_date="2026-03-01")
        ok3, _ = validate_full_replacement(
            pd.DataFrame({"date": ["2026-03-01"]}),
            existing_dates={"2026-03-01"},
            incoming_max_date="2026-03-01",
        )
        assert ok1 is False
        assert ok2 is False
        assert ok3 is False
