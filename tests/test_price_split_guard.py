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


# ---------------------------------------------------------------------------
# Task 2 Integration Tests — Extended (yfinance) & FMP Price Fetchers
# ---------------------------------------------------------------------------

def _seed_store_prices(store, symbol: str, date_close_pairs):
    rows = [
        {
            "date": d,
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 1_000_000,
        }
        for d, c in date_close_pairs
    ]
    store.upsert_daily_prices(symbol, rows)


def _df_from_pairs(date_close_pairs):
    return pd.DataFrame([
        {
            "date": d,
            "open": c,
            "high": c * 1.01 if pd.notna(c) else c,
            "low": c * 0.99 if pd.notna(c) else c,
            "close": c,
            "volume": 1_000_000,
        }
        for d, c in date_close_pairs
    ])


def _fmp_raw_from_pairs(date_close_pairs):
    return [
        {
            "date": d,
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": 1_000_000,
            "change": 0.0,
            "changePercent": 0.0,
        }
        for d, c in reversed(date_close_pairs)
    ]


class TestExtendedPriceFetcherSplitGuard:
    def test_normalize_ohlcv_drop_invalid_close_flag(self):
        from src.data.extended_price_fetcher import _normalize_ohlcv

        dates = pd.to_datetime(["2026-03-01", "2026-03-02", "2026-03-03"])
        cols = pd.MultiIndex.from_tuples([
            ("Open", "APH"), ("High", "APH"), ("Low", "APH"),
            ("Close", "APH"), ("Volume", "APH"),
        ])
        raw = pd.DataFrame(
            [
                [100.0, 101.0, 99.0, 100.0, 1000],
                [100.0, 101.0, 99.0, float("nan"), 1000],
                [102.0, 103.0, 101.0, 102.0, 1000],
            ],
            index=dates,
            columns=cols,
        )
        dropped = _normalize_ohlcv(raw, ["APH"], drop_invalid_close=True)
        assert len(dropped["APH"]) == 2
        kept = _normalize_ohlcv(raw, ["APH"], drop_invalid_close=False)
        assert len(kept["APH"]) == 3
        assert pd.isna(kept["APH"]["close"].iloc[1])

    def test_yfinance_normal_incremental_does_not_refetch(self, tmp_path):
        from unittest.mock import patch
        from src.data.extended_price_fetcher import update_extended_prices
        from src.data.market_store import MarketStore

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "XOM", [
            ("2026-03-01", 100.0),
            ("2026-03-02", 101.0),
            ("2026-03-03", 102.0),
        ])
        inc_df = _df_from_pairs([
            ("2026-03-02", 101.0),
            ("2026-03-03", 102.0),
            ("2026-03-04", 103.0),
        ])
        calls = []

        def fake_dl(symbols, period=None, start=None, *, drop_invalid_close=True):
            calls.append((list(symbols), period, start, drop_invalid_close))
            return {"XOM": inc_df}

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl):
            stats = update_extended_prices(symbols=["XOM"])

        assert stats["success"] == 1
        assert stats["failed"] == []
        assert stats["refetched"] == []
        assert len(calls) == 1
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("XOM")}
        assert rows["2026-03-04"] == pytest.approx(103.0)
        assert rows["2026-03-01"] == pytest.approx(100.0)

    def test_yfinance_2_to_1_split_triggers_full_self_heal(self, tmp_path):
        from unittest.mock import patch
        from src.data.extended_price_fetcher import update_extended_prices
        from src.data.market_store import MarketStore

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "APH", [
            ("2020-12-31", 180.0),
            ("2026-03-01", 200.0),
            ("2026-03-02", 204.0),
            ("2026-03-03", 210.0),
        ])
        inc_df = _df_from_pairs([
            ("2026-03-02", 102.0),
            ("2026-03-03", 105.0),
            ("2026-03-04", 106.0),
        ])
        full_df = _df_from_pairs([
            ("2020-12-31", 90.0),
            ("2026-03-01", 100.0),
            ("2026-03-02", 102.0),
            ("2026-03-03", 105.0),
            ("2026-03-04", 106.0),
        ])
        calls = []

        def fake_dl(symbols, period=None, start=None, *, drop_invalid_close=True):
            calls.append((list(symbols), period, start, drop_invalid_close))
            if len(calls) == 1:
                return {"APH": inc_df}
            return {"APH": full_df}

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl):
            stats = update_extended_prices(symbols=["APH"])

        assert stats["success"] == 1
        assert stats["failed"] == []
        assert stats["refetched"] == ["APH"]
        assert len(calls) == 2
        # Refetch must start at min(min_existing, EXTENDED_PRICE_BACKFILL_START) = "2020-12-31"
        # and pass drop_invalid_close=False
        assert calls[1] == (["APH"], None, "2020-12-31", False)
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("APH")}
        assert rows["2020-12-31"] == pytest.approx(90.0)
        assert rows["2026-03-01"] == pytest.approx(100.0)
        assert rows["2026-03-04"] == pytest.approx(106.0)

    def test_yfinance_zero_overlap_triggers_full_self_heal(self, tmp_path):
        from unittest.mock import patch
        from src.data.extended_price_fetcher import update_extended_prices
        from src.data.market_store import MarketStore

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "GAP", [
            ("2026-02-01", 200.0),
            ("2026-02-02", 202.0),
        ])
        inc_df = _df_from_pairs([
            ("2026-03-03", 105.0),
            ("2026-03-04", 106.0),
        ])
        full_df = _df_from_pairs([
            ("2026-02-01", 100.0),
            ("2026-02-02", 101.0),
            ("2026-03-03", 105.0),
            ("2026-03-04", 106.0),
        ])
        calls = []

        def fake_dl(symbols, period=None, start=None, *, drop_invalid_close=True):
            calls.append((list(symbols), start, drop_invalid_close))
            return {"GAP": inc_df if len(calls) == 1 else full_df}

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl):
            stats = update_extended_prices(symbols=["GAP"])

        assert stats["success"] == 1
        assert stats["refetched"] == ["GAP"]
        assert stats["failed"] == []
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("GAP")}
        assert rows["2026-02-01"] == pytest.approx(100.0)
        assert rows["2026-03-04"] == pytest.approx(106.0)

    @pytest.mark.parametrize("bad_mode", ["nan_close", "missing_one_day", "empty_return", "stale_scale"])
    def test_yfinance_refetch_failures_are_fail_closed(self, tmp_path, bad_mode):
        from unittest.mock import patch
        from src.data.extended_price_fetcher import update_extended_prices
        from src.data.market_store import MarketStore

        store = MarketStore(db_path=tmp_path / "market.db")
        initial = [
            ("2026-03-01", 200.0),
            ("2026-03-02", 204.0),
            ("2026-03-03", 210.0),
        ]
        _seed_store_prices(store, "FAIL", initial)
        inc_df = _df_from_pairs([
            ("2026-03-02", 102.0),
            ("2026-03-03", 105.0),
            ("2026-03-04", 106.0),
        ])

        def build_bad_refetch():
            if bad_mode == "nan_close":
                return {"FAIL": _df_from_pairs([
                    ("2026-03-01", 100.0),
                    ("2026-03-02", float("nan")),
                    ("2026-03-03", 105.0),
                    ("2026-03-04", 106.0),
                ])}
            if bad_mode == "missing_one_day":
                return {"FAIL": _df_from_pairs([
                    ("2026-03-02", 102.0),
                    ("2026-03-03", 105.0),
                    ("2026-03-04", 106.0),
                ])}
            if bad_mode == "empty_return":
                return {}
            # stale_scale: still 200s, does not align with incoming 105/106
            return {"FAIL": _df_from_pairs([
                ("2026-03-01", 200.0),
                ("2026-03-02", 204.0),
                ("2026-03-03", 210.0),
                ("2026-03-04", 212.0),
            ])}

        step = {"n": 0}

        def fake_dl(symbols, period=None, start=None, *, drop_invalid_close=True):
            step["n"] += 1
            return {"FAIL": inc_df} if step["n"] == 1 else build_bad_refetch()

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl):
            stats = update_extended_prices(symbols=["FAIL"])

        assert stats["success"] == 0
        assert stats["refetched"] == []
        assert stats["failed"] == ["FAIL"]
        # Original DB rows must remain completely untouched (and no partial 2026-03-04 row)
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("FAIL")}
        assert rows == dict(initial)

    def test_yfinance_retry_stale_path_also_guards_splits(self, tmp_path, monkeypatch):
        from datetime import date, timedelta
        from unittest.mock import patch
        import src.data.extended_price_fetcher as fetcher
        from src.data.market_store import MarketStore

        monkeypatch.setattr(fetcher, "STALE_PRICE_RETRY_WEEKDAY", date.today().weekday())
        old1 = (date.today() - timedelta(days=50)).isoformat()
        old2 = (date.today() - timedelta(days=49)).isoformat()
        fresh = (date.today() - timedelta(days=1)).isoformat()

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "HALT", [(old1, 200.0), (old2, 204.0)])
        inc_df = _df_from_pairs([(old2, 102.0), (fresh, 105.0)])
        full_df = _df_from_pairs([(old1, 100.0), (old2, 102.0), (fresh, 105.0)])

        calls = []

        def fake_dl(symbols, period=None, start=None, *, drop_invalid_close=True):
            calls.append((list(symbols), start, drop_invalid_close))
            return {"HALT": inc_df if len(calls) == 1 else full_df}

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl):
            stats = fetcher.update_extended_prices(symbols=["HALT"], start_date=fresh)

        assert stats["success"] == 1
        assert stats["refetched"] == ["HALT"]
        assert stats["failed"] == []
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("HALT")}
        assert rows[old1] == pytest.approx(100.0)
        assert rows[fresh] == pytest.approx(105.0)

    def test_full_backfill_on_existing_symbol_validates_and_fails_closed(self, tmp_path):
        from unittest.mock import patch
        from src.data.extended_price_fetcher import update_extended_prices
        from src.data.market_store import MarketStore

        store = MarketStore(db_path=tmp_path / "market.db")
        dates_20 = [f"2026-03-{d:02d}" for d in range(1, 21)]
        initial = [(d, 200.0 + i) for i, d in enumerate(dates_20)]
        _seed_store_prices(store, "ENLT", initial)

        # Case 1: full_backfill missing first day (only 19 of 20 existing dates) -> fail-closed
        missing_first_df = _df_from_pairs([(d, 100.0 + i) for i, d in enumerate(dates_20[1:], start=1)])
        dl_calls = []

        def fake_dl_missing(symbols, period=None, start=None, *, drop_invalid_close=True):
            dl_calls.append(drop_invalid_close)
            return {"ENLT": missing_first_df}

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl_missing):
            stats_missing = update_extended_prices(full_backfill=True, symbols=["ENLT"])

        assert dl_calls == [False]
        assert stats_missing["success"] == 0
        assert stats_missing["failed"] == ["ENLT"]
        assert {r["date"]: r["close"] for r in store.get_daily_prices("ENLT")} == dict(initial)

        # Case 2: full_backfill contains a NaN close -> fail-closed
        nan_pairs = [(d, 100.0 + i) for i, d in enumerate(dates_20)]
        nan_pairs[5] = (dates_20[5], float("nan"))
        nan_df = _df_from_pairs(nan_pairs)
        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", return_value={"ENLT": nan_df}):
            stats_nan = update_extended_prices(full_backfill=True, symbols=["ENLT"])

        assert stats_nan["success"] == 0
        assert stats_nan["failed"] == ["ENLT"]
        assert {r["date"]: r["close"] for r in store.get_daily_prices("ENLT")} == dict(initial)

        # Case 3: full_backfill complete 21 days rebased -> succeeds and overwrites
        dates_21 = dates_20 + ["2026-03-21"]
        complete_df = _df_from_pairs([(d, 100.0 + i) for i, d in enumerate(dates_21)])
        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", return_value={"ENLT": complete_df}):
            stats_ok = update_extended_prices(full_backfill=True, symbols=["ENLT"])

        assert stats_ok["success"] == 1
        assert stats_ok["failed"] == []
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("ENLT")}
        assert len(rows) == 21
        assert rows["2026-03-01"] == pytest.approx(100.0)
        assert rows["2026-03-21"] == pytest.approx(120.0)

    def test_full_backfill_multi_symbol_drops_pre_ipo_all_nan_but_rejects_partial_nan_close(self, tmp_path):
        from unittest.mock import patch
        from src.data.extended_price_fetcher import _normalize_ohlcv, update_extended_prices
        from src.data.market_store import MarketStore

        store = MarketStore(db_path=tmp_path / "market.db")
        # AESI listed earlier (3 days); AHR listed later (only 2 days)
        _seed_store_prices(store, "AESI", [
            ("2026-03-01", 20.0), ("2026-03-02", 21.0), ("2026-03-03", 22.0),
        ])
        _seed_store_prices(store, "AHR", [
            ("2026-03-02", 40.0), ("2026-03-03", 42.0),
        ])

        dates = pd.to_datetime(["2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04"])
        cols = pd.MultiIndex.from_tuples([
            (f, s)
            for f in ["Open", "High", "Low", "Close", "Volume"]
            for s in ["AESI", "AHR"]
        ])
        # On 2026-03-01 (pre-IPO for AHR), all 5 OHLCV cols for AHR are NaN
        batch_ok = pd.DataFrame(
            [
                [10.0, float("nan"), 11.0, float("nan"), 9.0, float("nan"), 10.0, float("nan"), 1000.0, float("nan")],
                [10.5, 20.0,         11.5, 21.0,         9.5, 19.0,         10.5, 20.0,         1000.0, 2000.0],
                [11.0, 21.0,         12.0, 22.0,         10.0, 20.0,        11.0, 21.0,         1000.0, 2000.0],
                [11.5, 22.0,         12.5, 23.0,         10.5, 21.0,        11.5, 22.0,         1000.0, 2000.0],
            ],
            index=dates,
            columns=cols,
        )

        # Case 1: partial-NaN close (OHLV present, Close is NaN on 2026-03-03 for AHR) -> MUST still reject!
        batch_bad_close = batch_ok.copy()
        batch_bad_close.loc[pd.Timestamp("2026-03-03"), ("Close", "AHR")] = float("nan")

        def fake_dl_bad(symbols, period=None, start=None, *, drop_invalid_close=True):
            return _normalize_ohlcv(batch_bad_close, symbols, drop_invalid_close=drop_invalid_close)

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl_bad):
            stats_bad = update_extended_prices(full_backfill=True, symbols=["AESI", "AHR"])

        assert stats_bad["success"] == 1
        assert stats_bad["failed"] == ["AHR"]
        assert {r["date"]: r["close"] for r in store.get_daily_prices("AHR")} == {
            "2026-03-02": 40.0, "2026-03-03": 42.0,
        }

        # Case 2: clean multi-symbol batch (AHR only has pre-IPO all-NaN row on 2026-03-01) -> MUST pass!
        def fake_dl_ok(symbols, period=None, start=None, *, drop_invalid_close=True):
            return _normalize_ohlcv(batch_ok, symbols, drop_invalid_close=drop_invalid_close)

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.extended_price_fetcher._yf_download_ohlcv", side_effect=fake_dl_ok):
            stats_ok = update_extended_prices(full_backfill=True, symbols=["AESI", "AHR"])

        assert stats_ok["success"] == 2
        assert stats_ok["failed"] == []
        ahr_rows = {r["date"]: r["close"] for r in store.get_daily_prices("AHR")}
        assert "2026-03-01" not in ahr_rows
        assert ahr_rows == {"2026-03-02": 20.0, "2026-03-03": 21.0, "2026-03-04": 22.0}


class TestFmpPriceFetcherSplitGuard:
    def test_fmp_3_to_1_split_beyond_5y_window_calls_range_api(self, tmp_path):
        from unittest.mock import MagicMock, patch
        from src.data.market_store import MarketStore
        from src.data.price_fetcher import fetch_and_update_price

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "OLD3", [
            ("2021-02-01", 300.0),
            ("2026-03-02", 330.0),
            ("2026-03-03", 336.0),
        ])
        # Default 5y window misses 2021-02-01, has 3:1 split rebased prices
        rolling_5y = _fmp_raw_from_pairs([
            ("2026-03-02", 110.0),
            ("2026-03-03", 112.0),
            ("2026-03-04", 115.0),
        ])
        full_range = _fmp_raw_from_pairs([
            ("2021-02-01", 100.0),
            ("2026-03-02", 110.0),
            ("2026-03-03", 112.0),
            ("2026-03-04", 115.0),
        ])
        fake_fmp = MagicMock()
        fake_fmp.get_historical_price.return_value = rolling_5y
        fake_fmp.get_historical_price_range.return_value = full_range

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            df = fetch_and_update_price("OLD3")

        assert df is not None
        fake_fmp.get_historical_price.assert_called_once_with("OLD3")
        fake_fmp.get_historical_price_range.assert_called_once()
        args = fake_fmp.get_historical_price_range.call_args.args
        assert args[0] == "OLD3"
        assert args[1] == "2021-02-01"
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("OLD3")}
        assert rows["2021-02-01"] == pytest.approx(100.0)
        assert rows["2026-03-04"] == pytest.approx(115.0)

    def test_fmp_recent_ipo_split_reuses_default_response_without_range_call(self, tmp_path):
        from unittest.mock import MagicMock, patch
        from src.data.market_store import MarketStore
        from src.data.price_fetcher import fetch_and_update_price

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "NEWIPO", [
            ("2025-06-02", 200.0),
            ("2026-03-02", 220.0),
            ("2026-03-03", 224.0),
        ])
        rolling_5y = _fmp_raw_from_pairs([
            ("2025-06-02", 100.0),
            ("2026-03-02", 110.0),
            ("2026-03-03", 112.0),
            ("2026-03-04", 114.0),
        ])
        fake_fmp = MagicMock()
        fake_fmp.get_historical_price.return_value = rolling_5y

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            df = fetch_and_update_price("NEWIPO")

        assert df is not None
        fake_fmp.get_historical_price.assert_called_once_with("NEWIPO")
        fake_fmp.get_historical_price_range.assert_not_called()
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("NEWIPO")}
        assert rows["2025-06-02"] == pytest.approx(100.0)
        assert rows["2026-03-04"] == pytest.approx(114.0)

    @pytest.mark.parametrize("range_payload", [
        [],
        _fmp_raw_from_pairs([("2026-03-02", 110.0), ("2026-03-03", 112.0), ("2026-03-04", 115.0)]),
    ])
    def test_fmp_range_failure_is_fail_closed_and_returns_none(self, tmp_path, range_payload):
        from unittest.mock import MagicMock, patch
        from src.data.market_store import MarketStore
        from src.data.price_fetcher import fetch_and_update_price

        store = MarketStore(db_path=tmp_path / "market.db")
        initial = [
            ("2021-02-01", 300.0),
            ("2026-03-02", 330.0),
            ("2026-03-03", 336.0),
        ]
        _seed_store_prices(store, "TRUNC", initial)
        rolling_5y = _fmp_raw_from_pairs([
            ("2026-03-02", 110.0),
            ("2026-03-03", 112.0),
            ("2026-03-04", 115.0),
        ])
        fake_fmp = MagicMock()
        fake_fmp.get_historical_price.return_value = rolling_5y
        fake_fmp.get_historical_price_range.return_value = range_payload

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            df = fetch_and_update_price("TRUNC")

        assert df is None
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("TRUNC")}
        assert rows == dict(initial)

    def test_fmp_force_full_calls_range_directly_and_fails_closed_on_empty(self, tmp_path):
        from unittest.mock import MagicMock, patch
        from src.data.market_store import MarketStore
        from src.data.price_fetcher import fetch_and_update_price

        store = MarketStore(db_path=tmp_path / "market.db")
        initial = [
            ("2020-01-02", 200.0),
            ("2026-03-03", 220.0),
        ]
        _seed_store_prices(store, "FF", initial)
        fake_fmp = MagicMock()
        fake_fmp.get_historical_price_range.return_value = []

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            res_empty = fetch_and_update_price("FF", force_full=True)

        assert res_empty is None
        fake_fmp.get_historical_price.assert_not_called()
        fake_fmp.get_historical_price_range.assert_called_once()
        assert fake_fmp.get_historical_price_range.call_args.args[1] == "2020-01-02"
        assert {r["date"]: r["close"] for r in store.get_daily_prices("FF")} == dict(initial)

        # Now succeed with complete rebased history
        fake_fmp.get_historical_price_range.reset_mock()
        fake_fmp.get_historical_price_range.return_value = _fmp_raw_from_pairs([
            ("2020-01-02", 100.0),
            ("2026-03-03", 110.0),
            ("2026-03-04", 111.0),
        ])
        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            res_ok = fetch_and_update_price("FF", force_full=True)

        assert res_ok is not None
        fake_fmp.get_historical_price.assert_not_called()
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("FF")}
        assert rows["2020-01-02"] == pytest.approx(100.0)
        assert rows["2026-03-04"] == pytest.approx(111.0)

    @pytest.mark.parametrize("force_full", [False, True])
    def test_fmp_db_read_error_fails_closed_without_writing(self, force_full):
        import sqlite3
        from unittest.mock import MagicMock, patch
        from src.data.price_fetcher import fetch_and_update_price

        broken_store = MagicMock()
        broken_store.get_daily_prices_df.side_effect = sqlite3.OperationalError("database is locked")
        fake_fmp = MagicMock()
        fake_fmp.get_historical_price.return_value = _fmp_raw_from_pairs([("2026-03-04", 100.0)])
        fake_fmp.get_historical_price_range.return_value = _fmp_raw_from_pairs([("2026-03-04", 100.0)])

        with patch("src.data.market_store.get_store", return_value=broken_store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            res = fetch_and_update_price("LOCKED", force_full=force_full)

        assert res is None
        broken_store.upsert_daily_prices_df.assert_not_called()
        fake_fmp.get_historical_price.assert_not_called()
        fake_fmp.get_historical_price_range.assert_not_called()

    def test_fmp_duplicate_date_keeps_last_consistent_with_guard(self, tmp_path):
        from unittest.mock import MagicMock, patch
        from src.data.market_store import MarketStore
        from src.data.price_fetcher import fetch_and_update_price

        store = MarketStore(db_path=tmp_path / "market.db")
        _seed_store_prices(store, "DUPF", [
            ("2026-03-01", 200.0),
            ("2026-03-02", 210.0),
        ])
        # Duplicate date "2026-03-02" with conflicting prices [210.0, 105.0] in order:
        # inspect_overlap uses last occurrence (105.0 -> 2:1 split detected vs 210.0),
        # and persisted DB must also keep last (105.0), NOT first (210.0)!
        raw_with_dup = [
            {"date": "2026-03-01", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000},
            {"date": "2026-03-02", "open": 210.0, "high": 211.0, "low": 209.0, "close": 210.0, "volume": 1000},
            {"date": "2026-03-02", "open": 105.0, "high": 106.0, "low": 104.0, "close": 105.0, "volume": 1000},
            {"date": "2026-03-03", "open": 106.0, "high": 107.0, "low": 105.0, "close": 106.0, "volume": 1000},
        ]
        fake_fmp = MagicMock()
        fake_fmp.get_historical_price.return_value = raw_with_dup

        with patch("src.data.market_store.get_store", return_value=store), \
             patch("src.data.price_fetcher.fmp_client", fake_fmp):
            df = fetch_and_update_price("DUPF")

        assert df is not None
        rows = {r["date"]: r["close"] for r in store.get_daily_prices("DUPF")}
        assert rows["2026-03-02"] == pytest.approx(105.0)
        assert rows["2026-03-01"] == pytest.approx(100.0)
        assert rows["2026-03-03"] == pytest.approx(106.0)

