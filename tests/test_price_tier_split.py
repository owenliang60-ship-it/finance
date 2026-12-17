"""Matrix #6 — daily price line splits into an FMP overlay tier + a yfinance batch.

Boss ruling P1: FMP daily price covers ONLY the overlay tier
(holdings ∪ watchlist ∪ benchmarks, ~50 names); everything else in the base
universe is priced by the yfinance batch. `daily_price` schema is unchanged,
and the day's combined coverage must never fall below the status quo.
"""
import sys
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import AUX_SYMBOLS, BENCHMARK_SYMBOLS


BASE_UNIVERSE = ["AAPL", "AMD", "CVX", "MSFT", "NVDA", "TSLA", "XOM"]
HOLDINGS = ["NVDA", "TSLA"]
WATCHLIST = ["AMD"]
LEGACY_CORE = ["AAPL", "AMD", "CVX", "MSFT", "NVDA", "TSLA", "XOM", "GOOG", "META"]


def _patch_overlay_tier(base=BASE_UNIVERSE):
    """Patch the resolver + overlay loaders `get_fmp_price_targets` reads."""
    return (
        patch("src.data.universe_resolver.current_base_universe", return_value=list(base)),
        patch("src.data.overlays.load_holdings", return_value=list(HOLDINGS)),
        patch("src.data.overlays.load_watchlist", return_value=list(WATCHLIST)),
        patch("src.data.overlays.load_benchmarks", return_value=list(BENCHMARK_SYMBOLS)),
    )


class TestFmpPriceTargets:
    def test_default_tier_is_overlays_only(self):
        from src.data.price_fetcher import get_fmp_price_targets

        p_base, p_h, p_w, p_b = _patch_overlay_tier()
        with p_base, p_h, p_w, p_b:
            targets = get_fmp_price_targets()

        assert set(targets) == set(HOLDINGS) | set(WATCHLIST) | set(BENCHMARK_SYMBOLS)
        # Strictly smaller than the legacy Core pool — that is the credit saving.
        assert len(targets) < len(LEGACY_CORE)

    def test_pre_bootstrap_runtime_error_propagates(self):
        """Legacy Core pool is retired: pre-bootstrap RuntimeError must fail loud."""
        from src.data.price_fetcher import get_fmp_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=RuntimeError("extended_membership empty — run bootstrap first")):
            with pytest.raises(RuntimeError, match="bootstrap"):
                get_fmp_price_targets()

    def test_empty_base_universe_raises(self):
        from src.data.price_fetcher import get_fmp_price_targets

        with patch("src.data.universe_resolver.current_base_universe", return_value=[]):
            with pytest.raises(RuntimeError, match="empty"):
                get_fmp_price_targets()

    def test_database_corruption_does_not_fall_back_to_core(self):
        from src.data.price_fetcher import get_fmp_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=sqlite3.DatabaseError("database disk image malformed")):
            with pytest.raises(sqlite3.DatabaseError):
                get_fmp_price_targets()

    def test_google_sheet_failure_propagates(self):
        """Price target resolution must fail loud if Google Sheet holdings fail."""
        import portfolio.holdings.sheet_book as sb
        from src.data.price_fetcher import get_fmp_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   return_value=list(BASE_UNIVERSE)), \
             patch.object(sb, "load_sheet_book",
                          side_effect=sb.SheetBookError("network down")), \
             patch("src.data.overlays.load_watchlist", return_value=list(WATCHLIST)), \
             patch("src.data.overlays.load_benchmarks", return_value=list(BENCHMARK_SYMBOLS)):
            with pytest.raises(sb.SheetBookError, match="network down"):
                get_fmp_price_targets()

    def test_update_all_prices_default_only_calls_fmp_for_the_tier(self):
        from src.data.price_fetcher import update_all_prices

        fetched = []

        def _fake_fetch(symbol, force_full=False):
            fetched.append(symbol)
            return pd.DataFrame({"date": ["2026-08-19"], "close": [1.0]})

        p_base, p_h, p_w, p_b = _patch_overlay_tier()
        with p_base, p_h, p_w, p_b, \
             patch("src.data.price_fetcher.fetch_and_update_price", side_effect=_fake_fetch):
            result = update_all_prices()

        overlay_tier = set(HOLDINGS) | set(WATCHLIST) | set(BENCHMARK_SYMBOLS)
        assert set(fetched) == overlay_tier | set(AUX_SYMBOLS)
        # FMP call count never exceeds the overlay tier (+ the fixed aux symbols).
        assert len(fetched) <= len(overlay_tier) + len(AUX_SYMBOLS)
        assert set(result["success"]) == overlay_tier | set(AUX_SYMBOLS)


class TestYfinanceLeg:
    def test_resolves_base_once_and_excludes_legacy_core_only_symbols(self):
        """OWE-54: legacy Core pool is retired; the two price legs resolve
        `base` once and cover `overlay` + `base - overlay` without adding
        legacy Core-only names (`GOOG`/`META`)."""
        from scripts.update_data import _resolve_price_leg_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   return_value=list(BASE_UNIVERSE)) as mock_base, \
             patch("src.data.overlays.load_holdings", return_value=list(HOLDINGS)), \
             patch("src.data.overlays.load_watchlist", return_value=list(WATCHLIST)), \
             patch("src.data.overlays.load_benchmarks", return_value=list(BENCHMARK_SYMBOLS)), \
             patch("src.data.pool_manager.get_symbols",
                   side_effect=AssertionError("pool_manager must not be called")):
            fmp_targets, yf_targets = _resolve_price_leg_targets()

        expected_overlay = sorted(set(HOLDINGS) | set(WATCHLIST) | set(BENCHMARK_SYMBOLS))
        assert mock_base.call_count == 1
        assert fmp_targets == expected_overlay
        assert yf_targets == sorted(set(BASE_UNIVERSE) - set(expected_overlay))
        assert "GOOG" not in yf_targets
        assert "META" not in yf_targets

    def test_leg_targets_are_the_base_universe_minus_the_fmp_tier(self):
        from scripts.update_data import _yfinance_price_leg_targets

        fmp_tier = sorted(set(HOLDINGS) | set(WATCHLIST) | set(BENCHMARK_SYMBOLS))
        with patch("src.data.universe_resolver.current_base_universe",
                   return_value=list(BASE_UNIVERSE)):
            yf_targets = _yfinance_price_leg_targets(fmp_tier)

        assert set(yf_targets) == set(BASE_UNIVERSE) - set(fmp_tier)
        # Daily coverage >= status quo: the two legs together cover the base universe.
        assert set(BASE_UNIVERSE) <= set(fmp_tier) | set(yf_targets)

    def test_leg_runs_inside_the_price_step_for_a_bare_price_run(self):
        """The daily cloud pipeline calls `--price` alone; the leg has to run
        there or the base universe loses its price source."""
        from argparse import Namespace
        from scripts.update_data import _should_run_price_yfinance_leg

        args = Namespace(all=False, price=True, extended_prices=False)
        assert _should_run_price_yfinance_leg(args, symbols=None) is True

    def test_leg_defers_to_the_standalone_extended_prices_step(self):
        """--all and --price --extended-prices both reach update_extended_prices
        with the same targets later in main(); running it twice would double the
        yfinance batch for ~950 symbols."""
        from argparse import Namespace
        from scripts.update_data import _should_run_price_yfinance_leg

        for args in (Namespace(all=True, price=False, extended_prices=False),
                     Namespace(all=False, price=True, extended_prices=True)):
            assert _should_run_price_yfinance_leg(args, symbols=None) is False

    def test_leg_skipped_for_explicit_symbols(self):
        from argparse import Namespace
        from scripts.update_data import _should_run_price_yfinance_leg

        args = Namespace(all=False, price=True, extended_prices=False)
        assert _should_run_price_yfinance_leg(args, symbols=["AAPL"]) is False

    def test_leg_propagates_pre_bootstrap_error(self):
        from scripts.update_data import _yfinance_price_leg_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=RuntimeError("extended_membership empty — run bootstrap first")):
            with pytest.raises(RuntimeError, match="bootstrap"):
                _yfinance_price_leg_targets(HOLDINGS)

    def test_combined_targets_propagate_pre_bootstrap_and_empty_base(self):
        from scripts.update_data import _resolve_price_leg_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=RuntimeError("extended_membership empty — run bootstrap first")):
            with pytest.raises(RuntimeError, match="bootstrap"):
                _resolve_price_leg_targets()

        with patch("src.data.universe_resolver.current_base_universe", return_value=[]):
            with pytest.raises(RuntimeError, match="empty"):
                _resolve_price_leg_targets()

    def test_combined_targets_propagate_database_corruption(self):
        from scripts.update_data import _resolve_price_leg_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=sqlite3.DatabaseError("database disk image malformed")):
            with pytest.raises(sqlite3.DatabaseError):
                _resolve_price_leg_targets()
