"""Test _resolve_target_symbols helper and CLI flags for update_data.py."""
import re
import sys
from unittest.mock import patch
import pytest


@patch("src.data.extended_price_fetcher.get_yfinance_price_targets")
@patch("src.data.price_fetcher.get_fmp_price_targets")
def test_explicit_symbols_bypass_scope(mock_fmp, mock_yf):
    from scripts.update_data import _resolve_target_symbols
    result = _resolve_target_symbols(scope="extended", symbols=["AAPL", "MSFT"])
    assert result == ["AAPL", "MSFT"]
    assert not mock_fmp.called
    assert not mock_yf.called


@patch("src.data.extended_price_fetcher.get_yfinance_price_targets")
@patch("src.data.price_fetcher.get_fmp_price_targets")
def test_scope_overlay_uses_fmp_price_targets(mock_fmp, mock_yf):
    from scripts.update_data import _resolve_target_symbols
    mock_fmp.return_value = ["AAPL", "NVDA", "SPY"]
    dummy_store = object()
    result = _resolve_target_symbols(scope="overlay", symbols=None, store=dummy_store)
    assert result == ["AAPL", "NVDA", "SPY"]
    mock_fmp.assert_called_once_with(store=dummy_store)
    assert not mock_yf.called


@patch("src.data.extended_price_fetcher.get_yfinance_price_targets")
@patch("src.data.price_fetcher.get_fmp_price_targets")
def test_scope_extended_uses_yfinance_price_targets(mock_fmp, mock_yf):
    from scripts.update_data import _resolve_target_symbols
    mock_yf.return_value = ["EXT1", "EXT2", "EXT3"]
    dummy_store = object()
    result = _resolve_target_symbols(scope="extended", symbols=None, store=dummy_store)
    assert result == ["EXT1", "EXT2", "EXT3"]
    assert not mock_fmp.called
    mock_yf.assert_called_once_with(store=dummy_store)


@patch("src.data.pool_manager.get_symbols", side_effect=AssertionError("pool_manager must not be called"))
@patch("src.data.price_fetcher.get_fmp_price_targets")
@patch("src.data.universe_resolver.current_base_universe")
def test_scope_all_returns_base_union_overlay_single_base_call(mock_base, mock_fmp, _forbid_pool):
    from scripts.update_data import _resolve_target_symbols
    mock_base.return_value = ["AAPL", "msft", "SHARED"]
    mock_fmp.return_value = ["SHARED", "CVX", "spy"]
    dummy_store = object()
    result = _resolve_target_symbols(scope="all", symbols=None, store=dummy_store)
    assert result == ["AAPL", "CVX", "MSFT", "SHARED", "SPY"]
    mock_base.assert_called_once_with(store=dummy_store)
    mock_fmp.assert_called_once_with(store=dummy_store, base_symbols=["AAPL", "msft", "SHARED"])


@patch("src.data.universe_resolver.current_base_universe", return_value=[])
def test_scope_all_raises_when_base_empty(_mock_base):
    from scripts.update_data import _resolve_target_symbols
    with pytest.raises(RuntimeError, match="empty"):
        _resolve_target_symbols(scope="all", symbols=None)


def test_scope_core_raises_value_error():
    from scripts.update_data import _resolve_target_symbols
    with pytest.raises(ValueError, match="scope"):
        _resolve_target_symbols(scope="core", symbols=None)


def test_invalid_scope_raises():
    from scripts.update_data import _resolve_target_symbols
    with pytest.raises(ValueError, match="scope"):
        _resolve_target_symbols(scope="garbage", symbols=None)


# ---------------------------------------------------------------------------
# T11: base/events scopes added for --fundamental (R6)
# ---------------------------------------------------------------------------

@patch("src.data.universe_resolver.current_base_universe")
def test_scope_base_uses_current_base_universe(mock_base):
    from scripts.update_data import _resolve_target_symbols
    mock_base.return_value = ["AAA", "BBB"]
    dummy_store = object()
    result = _resolve_target_symbols(scope="base", symbols=None, store=dummy_store)
    assert result == ["AAA", "BBB"]
    mock_base.assert_called_once_with(store=dummy_store)


@patch("src.data.fundamental_events.detect_earnings_targets")
def test_scope_events_uses_detect_earnings_targets(mock_detect):
    from scripts.update_data import _resolve_target_symbols
    mock_detect.return_value = ["AAPL", "MSFT"]
    dummy_store = object()
    result = _resolve_target_symbols(scope="events", symbols=None,
                                     store=dummy_store, as_of="2026-08-24")
    assert result == ["AAPL", "MSFT"]
    mock_detect.assert_called_once_with(dummy_store, as_of="2026-08-24")


@patch("src.data.fundamental_events.detect_earnings_targets")
def test_scope_events_defaults_as_of_to_today(mock_detect):
    """No explicit as_of -> today (UTC), never left None (would blow up the
    window-arithmetic inside detect_earnings_targets)."""
    from scripts.update_data import _resolve_target_symbols
    mock_detect.return_value = []
    dummy_store = object()
    _resolve_target_symbols(scope="events", symbols=None, store=dummy_store, as_of=None)
    called_as_of = mock_detect.call_args.kwargs["as_of"]
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", called_as_of)


def test_scope_choices_default_overlay_and_retire_core():
    from scripts.update_data import FUNDAMENTAL_SCOPE_CHOICES
    assert set(FUNDAMENTAL_SCOPE_CHOICES) == {"overlay", "extended", "all", "base", "events"}
    assert FUNDAMENTAL_SCOPE_CHOICES[0] == "overlay"
    assert "core" not in FUNDAMENTAL_SCOPE_CHOICES


def test_cli_pool_flag_exits_nonzero_with_retirement_hint(monkeypatch, capsys):
    import scripts.update_data as mod
    import src.data.pool_manager as pm

    def _forbid(*args, **kwargs):
        raise AssertionError("refresh_universe must not be called by --pool")

    monkeypatch.setattr(pm, "refresh_universe", _forbid)
    if hasattr(mod, "refresh_universe"):
        monkeypatch.setattr(mod, "refresh_universe", _forbid)

    monkeypatch.setattr(sys, "argv", ["update_data.py", "--pool"])
    with pytest.raises(SystemExit) as excinfo:
        mod.main()

    assert excinfo.value.code != 0
    out = capsys.readouterr().out
    assert "broad_universe_cron_wrapper.sh" in out


def test_cli_all_does_not_touch_pool_manager(monkeypatch):
    from types import SimpleNamespace
    import scripts.update_data as mod
    import src.data.pool_manager as pm

    def _forbid(*args, **kwargs):
        raise AssertionError("pool_manager must not be called by --all")

    monkeypatch.setattr(pm, "refresh_universe", _forbid)
    monkeypatch.setattr(pm, "get_symbols", _forbid)
    monkeypatch.setattr(pm, "print_universe_summary", _forbid)
    for attr in ("refresh_universe", "get_symbols", "print_universe_summary"):
        if hasattr(mod, attr):
            monkeypatch.setattr(mod, attr, _forbid)

    monkeypatch.setattr(sys, "argv", ["update_data.py", "--all", "--symbols", "AAPL"])
    monkeypatch.setattr(mod, "update_all_prices", lambda syms, force_full=False: {"success": syms, "failed": []})
    monkeypatch.setattr(mod, "run_fundamental_update", lambda **kwargs: 0)
    monkeypatch.setattr("src.data.market_store.get_store", lambda: SimpleNamespace(
        upsert_forward_estimates=lambda *a, **k: None,
        upsert_forward_metadata=lambda *a, **k: None,
        upsert_market_sentiment=lambda *a, **k: 0,
        upsert_social_trending=lambda *a, **k: 0,
        upsert_social_trending_sectors=lambda *a, **k: 0,
        upsert_social_sentiment=lambda *a, **k: None,
    ))
    monkeypatch.setattr("src.data.metrics_calculator.compute_all_metrics", lambda syms: syms)
    monkeypatch.setattr("src.data.yfinance_client.yfinance_client.get_forward_estimates", lambda sym: ([], None))
    monkeypatch.setattr("time.sleep", lambda *a: None)
    monkeypatch.setattr("src.data.adanos_client.adanos_client.get_market_sentiment_row", lambda **k: None)
    monkeypatch.setattr("src.data.adanos_client.adanos_client.get_trending_rows", lambda **k: None)
    monkeypatch.setattr("src.data.adanos_client.adanos_client.get_trending_sectors_rows", lambda **k: None)
    monkeypatch.setattr("src.data.adanos_client.adanos_client.get_sentiment_rows", lambda *a, **k: [])
    monkeypatch.setattr("src.data.extended_price_fetcher.update_extended_prices",
                        lambda **k: {"success": 1, "total": 1, "failed": [], "rows_inserted": 0})
    monkeypatch.setattr("src.analysis.correlation.get_correlation_matrix", lambda *a, **k: {})
    monkeypatch.setattr("src.data.data_health.health_check",
                        lambda verbose=False: SimpleNamespace(level="PASS"))

    mod.main()


def test_fund_symbols_reads_security_master_flags(tmp_path):
    import sqlite3
    from scripts.update_data import _fund_symbols

    class Store:
        def __init__(self, path):
            self.conn = sqlite3.connect(path)
        def _get_conn(self):
            return self.conn

    db = tmp_path / "m.db"
    store = Store(str(db))
    store.conn.execute("CREATE TABLE security_master (symbol TEXT, is_etf INT, is_fund INT)")
    store.conn.executemany("INSERT INTO security_master VALUES (?,?,?)",
                           [("SPY", 1, 0), ("VFIAX", 0, 1), ("AAPL", 0, 0)])
    assert _fund_symbols(store) == {"SPY", "VFIAX"}


def test_fund_symbols_is_empty_without_security_master(tmp_path):
    import sqlite3
    from scripts.update_data import _fund_symbols

    class Store:
        def _get_conn(self):
            return sqlite3.connect(str(tmp_path / "empty.db"))

    assert _fund_symbols(Store()) == set()
