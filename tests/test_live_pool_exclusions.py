"""Permanent selection exclusions leave positions and historical membership intact."""
import json
from unittest.mock import Mock

import pytest

from scripts.rs_universe_scan import fetch_universe
from scripts.update_fmp_forward import build_pool_loaders
from src.data import extended_universe_manager as extended, pool_manager as core
from src.data.market_store import MarketStore
from src.data.universe_resolver import current_base_universe, resolve_universe

EXCLUDED = ["AMCR", "CRH", "DRI", "JBS", "MSTR"]
# DELL is excluded by the old Core rules only.
KEEP = ["AAPL", "DELL"]


@pytest.fixture
def store(tmp_path):
    db = MarketStore(db_path=tmp_path / "market.db")
    db.upsert_security_master([
        dict(symbol=s, cik=str(i), company_name=s, exchange="NASDAQ", is_etf=0,
             is_fund=0, is_adr=0, share_class_of=None, eligible=1, reason="ok",
             updated_at="2026-12-01")
        for i, s in enumerate(EXCLUDED + KEEP, 1)
    ])
    db.record_membership_snapshot(EXCLUDED + KEEP, as_of="2026-12-01")
    yield db
    db.close()


def test_stale_membership_and_explicit_holding(store):
    assert current_base_universe(store) == KEEP
    pool = resolve_universe(symbol_loader=store.get_active_members, eligible_only=False,
                            overlays=["holdings"], overlay_loaders={"holdings": lambda: ["mstr"]})
    assert pool.symbols == (*KEEP, "MSTR")
    assert pool.provenance["MSTR"] == "overlay:holdings"
    assert store.get_members_as_of("2026-12-12") == sorted(EXCLUDED + KEEP)


def test_repeated_refresh_closes_only_excluded_and_retains_history(store, tmp_path):
    for day in ("2026-12-13", "2026-12-20"):
        result = extended.refresh_with_snapshot(
            KEEP + [s.lower() for s in EXCLUDED], store=store, cache_dir=tmp_path,
            min_count_floor=7, as_of=day)
        assert result["symbols"] == KEEP
        assert store.get_active_members() == KEEP
        assert store.get_members_as_of("2026-12-12") == sorted(EXCLUDED + KEEP)
        assert store.get_members_as_of(day) == KEEP
    cached = json.loads((tmp_path / "extended_universe.json").read_text())
    assert cached["symbols"] == KEEP and cached["count"] == 2


def test_exclusions_cannot_empty_membership(store, tmp_path):
    with pytest.raises(RuntimeError):
        extended.refresh_with_snapshot(EXCLUDED, store=store, cache_dir=tmp_path,
                                       min_count_floor=1, as_of="2026-12-13")
    assert store.get_active_members() == sorted(EXCLUDED + KEEP)


def test_old_cache_and_forward_fallback(tmp_path, monkeypatch):
    folder = tmp_path / "pool"
    folder.mkdir()
    cache = folder / "extended_universe.json"
    cache.write_text(json.dumps({"count": 7, "symbols": EXCLUDED + KEEP}))
    (folder / "universe.json").write_text(json.dumps([{"symbol": "jbs"}, {"symbol": "AAPL"}]))
    monkeypatch.setattr(extended, "EXTENDED_UNIVERSE_FILE", cache)
    assert extended.get_extended_symbols() == KEEP
    assert extended.load_extended_universe()["count"] == 2
    extras, base = build_pool_loaders(tmp_path)
    assert extras() == ["AAPL"] and base() == KEEP


def test_core_refresh_sync_and_manual_add(tmp_path, monkeypatch):
    target = tmp_path / "universe.json"
    incoming = tmp_path / "incoming.json"
    monkeypatch.setattr(core, "UNIVERSE_FILE", target)
    monkeypatch.setattr(core, "POOL_DIR", tmp_path)
    monkeypatch.setattr(core, "HISTORY_FILE", tmp_path / "history.json")
    client = Mock()
    monkeypatch.setattr(core, "fmp_client", client)
    target.write_text('[{"symbol":"AAPL"},{"symbol":"MSTR"}]')
    incoming.write_text('[{"symbol":"amcr"},{"symbol":"AMD"}]')
    assert core.load_universe() == [{"symbol": "AAPL"}]
    assert core.merge_universe(str(incoming)) == 1
    assert json.loads(target.read_text()) == [{"symbol": "AAPL"}, {"symbol": "AMD"}]
    assert core.ensure_in_pool("jbs") == {}
    assert core.batch_add_to_pool(EXCLUDED)["skipped"] == EXCLUDED
    client.get_profile.assert_not_called()
    assert core._apply_filters([{"symbol": s} for s in EXCLUDED]) == []


def test_rs_screen_respects_exclusions():
    client = Mock()
    client.get_large_cap_stocks.return_value = [{"symbol": s} for s in EXCLUDED + KEEP]
    assert fetch_universe(client, 10) == KEEP


def test_core_first_refresh_records_exit_without_preserving_manual_exclusion(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "POOL_DIR", tmp_path)
    monkeypatch.setattr(core, "UNIVERSE_FILE", tmp_path / "universe.json")
    monkeypatch.setattr(core, "HISTORY_FILE", tmp_path / "history.json")
    monkeypatch.setattr("config.settings.API_CALL_INTERVAL", 0)
    core.UNIVERSE_FILE.write_text('[{"symbol":"MSTR","source":"manual"},{"symbol":"AAPL"}]')
    client = Mock()
    client.get_large_cap_stocks.return_value = [{"symbol": "AAPL", "companyName": "Apple"}]
    monkeypatch.setattr(core, "fmp_client", client)
    assert core.refresh_universe()[2] == ["MSTR"]
    assert core.refresh_universe()[2] == []
    assert [entry["exited"] for entry in core.load_history()] == [["MSTR"]]


def test_outside_scan_cannot_reintroduce_exclusions(tmp_path, monkeypatch):
    from scripts import broad_market_scan as broad

    db = Mock()
    db.get_symbols_with_market_cap_at.return_value = EXCLUDED + KEEP
    db.get_bulk_market_caps_at.return_value = {}
    monkeypatch.setattr("src.data.market_store.get_store", lambda: db)
    monkeypatch.setattr(broad, "BROAD_SCAN_UNIVERSE_SOURCE", "market_db")
    result = broad.fetch_universe_metadata(10, cache_path=tmp_path / "cache.json")
    assert sorted(result["stocks"]) == KEEP
