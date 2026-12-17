"""Matrix #7 — the yfinance price line resolves `current base universe − FMP tier`.

Replaces the old `get_extended_only_symbols()` (extended cache − core pool)
default. Acceptance: `targets ∪ FMP tier ⊇ current base universe`.
"""
import sys
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


BASE_UNIVERSE = ["AAPL", "AMD", "CVX", "MSFT", "NVDA", "TSLA", "XOM"]
FMP_TIER = ["NVDA", "QQQ", "SPY", "TSLA"]


class TestYfinancePriceTargets:
    def test_targets_are_pure_base_minus_fmp_tier_without_legacy_core(self):
        from src.data.extended_price_fetcher import get_yfinance_price_targets

        def _forbid_pool():
            raise AssertionError("pool_manager.get_symbols must not be called")

        with patch("src.data.universe_resolver.current_base_universe",
                   return_value=list(BASE_UNIVERSE)), \
             patch("src.data.price_fetcher.get_fmp_price_targets",
                   return_value=list(FMP_TIER)), \
             patch("src.data.pool_manager.get_symbols", side_effect=_forbid_pool):
            targets = get_yfinance_price_targets()

        assert targets == sorted(set(BASE_UNIVERSE) - set(FMP_TIER))
        assert "GOOG" not in targets
        assert "META" not in targets

    def test_targets_union_fmp_tier_cover_the_base_universe(self):
        from src.data.extended_price_fetcher import get_yfinance_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   return_value=list(BASE_UNIVERSE)), \
             patch("src.data.price_fetcher.get_fmp_price_targets",
                   return_value=list(FMP_TIER)):
            targets = get_yfinance_price_targets()

        assert set(BASE_UNIVERSE) <= set(targets) | set(FMP_TIER)

    def test_pre_bootstrap_runtime_error_propagates(self):
        from src.data.extended_price_fetcher import get_yfinance_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=RuntimeError("extended_membership empty — run bootstrap first")):
            with pytest.raises(RuntimeError, match="bootstrap"):
                get_yfinance_price_targets()

    def test_empty_base_universe_raises(self):
        from src.data.extended_price_fetcher import get_yfinance_price_targets

        with patch("src.data.universe_resolver.current_base_universe", return_value=[]):
            with pytest.raises(RuntimeError, match="empty"):
                get_yfinance_price_targets()

    def test_update_extended_prices_default_uses_the_resolver_targets(self):
        from src.data.extended_price_fetcher import update_extended_prices

        with patch("src.data.extended_price_fetcher.get_yfinance_price_targets",
                   return_value=[]) as mock_targets:
            result = update_extended_prices()

        assert mock_targets.called
        assert result["total"] == 0

    def test_database_corruption_propagates(self):
        from src.data.extended_price_fetcher import get_yfinance_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   side_effect=sqlite3.DatabaseError("database disk image malformed")):
            with pytest.raises(sqlite3.DatabaseError):
                get_yfinance_price_targets()

    def test_google_sheet_failure_propagates(self):
        import portfolio.holdings.sheet_book as sb
        from src.data.extended_price_fetcher import get_yfinance_price_targets

        with patch("src.data.universe_resolver.current_base_universe",
                   return_value=list(BASE_UNIVERSE)), \
             patch.object(sb, "load_sheet_book",
                          side_effect=sb.SheetBookError("sheet unavailable")), \
             patch("src.data.overlays.load_watchlist", return_value=[]), \
             patch("src.data.overlays.load_benchmarks", return_value=["SPY", "QQQ"]):
            with pytest.raises(sb.SheetBookError, match="sheet unavailable"):
                get_yfinance_price_targets()


class TestUpdateExtendedPricesScript:
    def test_extended_branch_targets_come_from_the_resolver(self, monkeypatch):
        import scripts.update_extended_prices as mod

        expected = sorted(set(BASE_UNIVERSE) - set(FMP_TIER))
        captured = {}

        def _fake_update(full_backfill=False, symbols=None, start_date=None):
            captured["symbols"] = symbols
            return {"total": len(symbols or []), "success": 0,
                    "failed": [], "rows_inserted": 0}

        monkeypatch.setattr(sys, "argv", ["update_extended_prices.py", "--universe", "extended"])
        monkeypatch.setattr("src.data.extended_price_fetcher.update_extended_prices",
                            _fake_update)
        monkeypatch.setattr("src.data.extended_price_fetcher.get_yfinance_price_targets",
                            lambda *a, **k: list(expected))
        mod.main()

        assert captured["symbols"] == expected

    def test_broad_normal_excludes_fmp_tier_without_pool_manager(self, monkeypatch):
        import scripts.update_extended_prices as mod

        captured = {}

        def _fake_update(full_backfill=False, symbols=None, start_date=None):
            captured.update(full_backfill=full_backfill, symbols=symbols, start_date=start_date)
            return {"total": len(symbols or []), "success": 0, "failed": [], "rows_inserted": 0}

        def _forbid_pool():
            raise AssertionError("pool_manager.get_symbols must not be called")

        monkeypatch.setattr(sys, "argv", ["update_extended_prices.py", "--universe", "broad"])
        monkeypatch.setattr("src.data.pool_manager.get_symbols", _forbid_pool)
        monkeypatch.setattr("src.data.price_fetcher.get_fmp_price_targets", lambda: ["NVDA", "SPY"])
        monkeypatch.setattr("src.data.broad_universe_manager.get_broad_symbols",
                            lambda: ["AAPL", "NVDA", "MSFT", "SPY"])
        monkeypatch.setattr("src.data.extended_price_fetcher.update_extended_prices", _fake_update)

        mod.main()

        assert captured["symbols"] == ["AAPL", "MSFT"]
        assert captured["full_backfill"] is False
        assert captured["start_date"] is None

    def test_broad_incremental_excludes_fmp_tier_with_start_date(self, monkeypatch):
        import scripts.update_extended_prices as mod

        captured = {}

        def _fake_update(full_backfill=False, symbols=None, start_date=None):
            captured.update(full_backfill=full_backfill, symbols=symbols, start_date=start_date)
            return {"total": len(symbols or []), "success": 0, "failed": [], "rows_inserted": 0}

        monkeypatch.setattr(
            sys, "argv",
            ["update_extended_prices.py", "--universe", "broad", "--incremental", "--incremental-days", "5"],
        )
        monkeypatch.setattr("src.data.price_fetcher.get_fmp_price_targets", lambda: ["NVDA"])
        monkeypatch.setattr("src.data.broad_universe_manager.get_broad_symbols",
                            lambda: ["AAPL", "NVDA", "XOM"])
        monkeypatch.setattr("src.data.extended_price_fetcher.update_extended_prices", _fake_update)

        mod.main()

        assert captured["symbols"] == ["AAPL", "XOM"]
        assert captured["start_date"] is not None

    def test_broad_incremental_new_symbols_excludes_fmp_tier(self, monkeypatch):
        import scripts.update_extended_prices as mod

        captured = {}

        def _fake_update(full_backfill=False, symbols=None, start_date=None):
            captured.update(full_backfill=full_backfill, symbols=symbols, start_date=start_date)
            return {"total": len(symbols or []), "success": 0, "failed": [], "rows_inserted": 0}

        monkeypatch.setattr(
            sys, "argv",
            ["update_extended_prices.py", "--universe", "broad", "--incremental-new-symbols"],
        )
        monkeypatch.setattr("src.data.price_fetcher.get_fmp_price_targets", lambda: ["NVDA"])
        monkeypatch.setattr("src.data.broad_universe_manager.get_new_symbols_vs_price",
                            lambda: ["NEW1", "NVDA", "NEW2"])
        monkeypatch.setattr("src.data.extended_price_fetcher.update_extended_prices", _fake_update)

        mod.main()

        assert captured["symbols"] == ["NEW1", "NEW2"]
        assert captured["full_backfill"] is True

    def test_broad_aborts_before_fetching_when_fmp_targets_fail(self, monkeypatch):
        import portfolio.holdings.sheet_book as sb
        import scripts.update_extended_prices as mod

        called = False

        def _forbid_update(**kwargs):
            nonlocal called
            called = True
            return {"total": 0, "success": 0, "failed": [], "rows_inserted": 0}

        monkeypatch.setattr(sys, "argv", ["update_extended_prices.py", "--universe", "broad"])
        monkeypatch.setattr(
            "src.data.price_fetcher.get_fmp_price_targets",
            lambda: (_ for _ in ()).throw(sb.SheetBookError("sheet down")),
        )
        monkeypatch.setattr("src.data.extended_price_fetcher.update_extended_prices", _forbid_update)

        with pytest.raises(sb.SheetBookError, match="sheet down"):
            mod.main()

        assert called is False
