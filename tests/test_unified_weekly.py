"""Tests for unified weekly report collector, renderers, and CLI (OWE-56)."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import subprocess
from zoneinfo import ZoneInfo

import pytest

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _create_mini_market_db(db_path: Path) -> None:
    """Create a minimal read-only-compatible market.db fixture with theme tables & daily prices."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE daily_price (
            symbol TEXT NOT NULL,
            date TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE fmp_stock_splits (
            symbol TEXT NOT NULL,
            date TEXT NOT NULL,
            numerator REAL,
            denominator REAL,
            split_type TEXT,
            fetched_at TEXT
        );
        CREATE TABLE theme_baskets (
            basket_id TEXT PRIMARY KEY,
            label_zh TEXT NOT NULL,
            tier TEXT NOT NULL,
            parent_l1_id TEXT,
            sort_order INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1
        );
        CREATE TABLE stock_themes (
            symbol TEXT PRIMARY KEY,
            l2_id TEXT,
            in_us_basket_calc INTEGER DEFAULT 1
        );
        CREATE TABLE stock_cross_themes (
            symbol TEXT NOT NULL,
            theme_id TEXT NOT NULL,
            PRIMARY KEY (symbol, theme_id)
        );
        """
    )

    # Theme metadata
    conn.executemany(
        "INSERT INTO theme_baskets(basket_id, label_zh, tier, parent_l1_id, sort_order, is_active) VALUES (?,?,?,?,?,1)",
        [
            ("l1_semi", "半导体", "l1", None, 1),
            ("l2_gpu", "算力芯片", "l2", "l1_semi", 1),
            ("l2_mem", "存储芯片", "l2", "l1_semi", 2),
            ("cross_ai", "AI 基建", "cross", None, 1),
        ],
    )
    conn.executemany(
        "INSERT INTO stock_themes(symbol, l2_id, in_us_basket_calc) VALUES (?,?,1)",
        [
            ("NVDA", "l2_gpu"),
            ("SPLITX", "l2_gpu"),
            ("MU", "l2_mem"),
        ],
    )
    conn.executemany(
        "INSERT INTO stock_cross_themes(symbol, theme_id) VALUES (?,?)",
        [
            ("NVDA", "cross_ai"),
            ("MU", "cross_ai"),
        ],
    )

    # Dates spanning normal week (2026-12-04..2026-12-11), Christmas week (2026-12-21..2026-12-24),
    # and New Year week (2026-12-28..2026-12-31)
    spy_days = [
        ("2026-12-04", 500.0),
        ("2026-12-07", 502.0),
        ("2026-12-08", 504.0),
        ("2026-12-09", 506.0),
        ("2026-12-10", 508.0),
        ("2026-12-11", 510.0),  # +2.00%
        ("2026-12-18", 515.0),
        ("2026-12-21", 516.0),
        ("2026-12-22", 517.0),
        ("2026-12-23", 518.0),
        ("2026-12-24", 520.0),
        ("2026-12-28", 521.0),
        ("2026-12-29", 522.0),
        ("2026-12-30", 523.0),
        ("2026-12-31", 525.0),
    ]
    rows = []
    for d, c in spy_days:
        rows.append(("SPY", d, c, c, c, c, 1_000_000.0))
        rows.append(("QQQ", d, c * 0.8, c * 0.8, c * 0.8, c * 0.8, 1_000_000.0))
        rows.append(("SOXX", d, c * 0.5, c * 0.5, c * 0.5, c * 0.5, 500_000.0))

    # NVDA: clean +10% across 2026-12-04 -> 2026-12-11, volume 1000/day
    nvda_px = [
        ("2026-12-04", 100.0),
        ("2026-12-07", 102.0),
        ("2026-12-08", 104.0),
        ("2026-12-09", 106.0),
        ("2026-12-10", 108.0),
        ("2026-12-11", 110.0),
    ]
    for d, c in nvda_px:
        rows.append(("NVDA", d, c, c, c, c, 1000.0))

    # SPLITX: unadjusted 10:1 split on Wednesday 2026-12-09 (100 -> 10)
    splitx_px = [
        ("2026-12-04", 100.0),
        ("2026-12-07", 100.0),
        ("2026-12-08", 100.0),
        ("2026-12-09", 10.0),
        ("2026-12-10", 10.2),
        ("2026-12-11", 10.5),
    ]
    for d, c in splitx_px:
        rows.append(("SPLITX", d, c, c, c, c, 500.0))
    conn.execute(
        "INSERT INTO fmp_stock_splits(symbol, date, numerator, denominator, split_type, fetched_at) "
        "VALUES ('SPLITX', '2026-12-09', 10, 1, 'stock-split', '2026-12-12T00:00:00Z')"
    )

    # MU: clean -5% across 2026-12-04 -> 2026-12-11
    mu_px = [
        ("2026-12-04", 100.0),
        ("2026-12-07", 99.0),
        ("2026-12-08", 98.0),
        ("2026-12-09", 97.0),
        ("2026-12-10", 96.0),
        ("2026-12-11", 95.0),
    ]
    for d, c in mu_px:
        rows.append(("MU", d, c, c, c, c, 2000.0))

    conn.executemany(
        "INSERT OR REPLACE INTO daily_price(symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def _sample_pool(as_of: str = "2026-12-12", symbols=("NVDA", "MU"), code_version: str = "54ff40da0c964532") -> dict:
    return {
        "as_of": as_of,
        "source": {"code_version": code_version},
        "criteria": {"scheme_id": "F2"},
        "members": [
            {
                "rank": idx,
                "symbol": sym,
                "grade": "STRICT" if idx == 1 else "FULL",
                "score": 90.0 - idx,
                "family_scores": {"expectation": 85.0},
            }
            for idx, sym in enumerate(symbols, 1)
        ],
    }


def _sample_momentum(
    as_of: str = "2026-12-12",
    price_date: str = "2026-12-11",
    pool_symbols=("MU", "NVDA"),
    cut: int = 15,
    unavailable: dict | None = None,
) -> dict:
    from src.data.prosperity_pool import POOL_SCHEME_ID
    from terminal.prosperity.schemes import SCHEMES, scheme_hash

    sorted_pool = sorted(set(pool_symbols))
    return {
        "as_of": as_of,
        "price_date": price_date,
        "scoring": "mom2",
        "code_version": "54ff40da0c964532",
        "universe": {"count": 100, "symbols": sorted(set(pool_symbols) | {"NVDA", "MU"})},
        "chain": {"weeks": 3, "first_as_of": "2026-11-28", "prev_as_of": "2026-12-05"},
        "pool_binding": {
            "as_of": as_of,
            "scheme_id": POOL_SCHEME_ID,
            "scheme_hash": scheme_hash(SCHEMES[POOL_SCHEME_ID]),
            "code_version": "54ff40da0c964532",
            "pool_symbols": sorted_pool,
        },
        "selection": {
            "cut": cut,
            "max_holdings": 10,
            "selected_picks": [
                {"symbol": "NVDA", "status": "new", "streak_weeks": 1, "rank": 1, "m2_ens": 88.2, "return": 0.25, "in_e70": True},
            ],
            "exited_picks": [
                {"symbol": "OLDX", "reason": "dropped_pool", "streak_weeks": 2},
            ],
        },
        "boards": {
            "14w": {
                "days": 70,
                "scored": [
                    {"rank": 1, "symbol": "NVDA", "score": 88.2, "return": 0.25, "drawdown": -0.04, "udv": 1.32},
                    {"rank": 2, "symbol": "MU", "score": 71.0, "return": 0.10, "drawdown": -0.09, "udv": 1.05},
                ],
                "unavailable": unavailable or {},
            }
        },
    }


def _sample_crowding_summary(as_of: str = "2026-12-11") -> dict:
    return {
        "version": "weekly_v1",
        "as_of": as_of,
        "week_days": ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"],
        "counts": {"unknown_asof": 0, "unadmitted_triggered": 0},
        "signals": {
            "l1_semiconductor": {
                "cls": "HOT",
                "n_hit_days": 2,
                "last_hit_day": as_of,
                "active_at_as_of": True,
                "tags": [],
            },
            "SOXX": {"cls": None, "n_hit_days": 0, "last_hit_day": None, "active_at_as_of": False, "tags": []},
        },
        "admission": {
            "l1_semiconductor": {"quarter": "2026Q4", "status": "ADMITTED", "reason": None, "n_elig": 20, "vol_252": 0.35, "vol_threshold": 0.20},
            "SOXX": {"quarter": "2026Q4", "status": "NA", "reason": None, "n_elig": None, "vol_252": None, "vol_threshold": None},
        },
        "members": {
            "l1_semiconductor": {"n": 2, "sha256": "abc", "symbols": ["NVDA", "MU"]},
        },
        "member_changes": {
            "l1_semiconductor": {"added": ["MU"], "removed": ["INTC"]},
        },
        "stale_members": [],
        "baskets": {
            "l1_semiconductor": {
                "name": "半导体",
                "state_code": "CROWDED",
                "crowding": 8.4,
                "s_como": 8.2,
                "crowd_4d_hi": 8.5,
                "dd60_pct": -2.1,
                "d_vol": 7.6,
            },
            "SOXX": {
                "name": "半导体基准(SOXX)",
                "state_code": "NORMAL",
                "crowding": 5.2,
                "s_como": 4.9,
                "crowd_4d_hi": 5.5,
                "dd60_pct": -5.4,
                "d_vol": 5.1,
            },
        },
    }


def _sample_crowding_series(as_of: str = "2026-12-11") -> dict:
    return {
        "version": "series_2y_v1",
        "as_of": as_of,
        "generated_at": "2026-12-12T10:00:00Z",
        "max_days": 504,
        "partitions": [
            {"id": "MAIN_20", "label": "核心 20 桶", "codes": ["l1_semiconductor"]},
            {"id": "BENCHMARK_7", "label": "原 7 基准", "codes": ["SOXX"]},
        ],
        "admission": _sample_crowding_summary(as_of)["admission"],
        "weekly": {"week_days": _sample_crowding_summary(as_of)["week_days"]},
        "baskets": {
            "l1_semiconductor": {
                "id": "l1_semiconductor",
                "name": "半导体",
                "kind": "main20",
                "n_members": 2,
                "latest": {"date": as_of, "crowding": 8.4, "s_como": 8.2},
                "constituents_top": [{"symbol": "NVDA", "rebalance_weight_pct": 12.0}],
                "constituents_total_count": 2,
                "series": {
                    "d": ["2026-12-09", "2026-12-10", "2026-12-11"],
                    "c": [7.8, 8.1, 8.4],
                    "s_como": [7.5, 7.9, 8.2],
                    "nav_full": [150.0, 152.0, 155.0],
                    "st": ["ELEVATED", "CROWDED", "CROWDED"],
                },
            },
            "SOXX": {
                "id": "SOXX",
                "name": "半导体基准(SOXX)",
                "kind": "official_etf",
                "n_members": 30,
                "latest": {"date": as_of, "crowding": 5.2, "s_como": 4.9},
                "constituents_top": [{"symbol": "NVDA", "rebalance_weight_pct": 8.5}],
                "constituents_total_count": 30,
                "series": {
                    "d": ["2026-12-09", "2026-12-10", "2026-12-11"],
                    "c": [5.0, 5.1, 5.2],
                    "s_como": [4.7, 4.8, 4.9],
                    "nav_full": [120.0, 121.0, 122.0],
                    "st": ["NORMAL", "NORMAL", "NORMAL"],
                },
            },
        },
    }


def _sample_crypto_report(week_end: str = "2026-12-14") -> dict:
    return {
        "schema_version": 4,
        "report_type": "crypto_weekly",
        "week_start": "2026-12-07",
        "week_end": week_end,
        "cutoff_utc": f"{week_end}T00:00:00+00:00",
        "beijing_close": f"{week_end}T08:00:00+08:00",
        "generated_at": f"{week_end}T00:15:00+00:00",
        "top_n": 100,
        "rvol_lookback_weeks": 52,
        "fisher_length": 9,
        "pool_method": "当前可交易合约回看",
        "weights": {"absolute_return": 0.45, "er": 0.125, "r_squared": 0.125, "drawdown": 0.05, "turnover": 0.25},
        "rvol": {
            "valid_count": 98,
            "denominator": 100,
            "unavailable_count": 2,
            "top20": [
                {"rank": 1, "symbol": "BTCUSDT", "score": 96.5, "sigma": 2.41, "quote_volume": 12_500_000_000.0, "turnover_rank": 1},
                {"rank": 2, "symbol": "SOLUSDT", "score": 89.0, "sigma": 1.85, "quote_volume": 4_200_000_000.0, "turnover_rank": 3},
            ],
        },
        "fisher": {
            "denominator": 100,
            "valid_count": 97,
            "unknown_count": 3,
            "up_count": 12,
            "up_rate": 12.0,
            "up_crossings": ["BTCUSDT", "SOLUSDT"],
            "down_count": 5,
            "down_rate": 5.0,
            "down_crossings": ["DOGEUSDT"],
        },
        "trend": {
            "periods": {
                label: {
                    "min_top100_weeks": 4,
                    "pool_size": 50,
                    "valid_count": 49,
                    "uptrend_count": 15,
                    "top10": [
                        {
                            "rank": 1,
                            "symbol": "BTCUSDT",
                            "score": 88.5,
                            "return": 0.42,
                            "er": 0.78,
                            "r_squared": 0.91,
                            "drawdown": 0.06,
                            "quote_volume": 1_800_000_000.0,
                        }
                    ],
                    "ranked": [
                        {
                            "rank": 1,
                            "symbol": "BTCUSDT",
                            "score": 88.5,
                            "return": 0.42,
                            "er": 0.78,
                            "r_squared": 0.91,
                            "drawdown": 0.06,
                            "quote_volume": 1_800_000_000.0,
                        }
                    ],
                }
                for label in ("30w", "14w", "7w")
            }
        },
    }


# ── Task 3: Collector & Strict Week Gate Tests ──────────────────────────────


def test_resolve_us_target_week_normal_holidays_and_missing_db(tmp_path):
    from terminal.unified_weekly.collector import resolve_us_target_week

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        # Normal week: Sat 2026-12-12 -> Fri 2026-12-11, prosperity Sat 2026-12-12
        normal = resolve_us_target_week(conn, now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI))
        assert normal["expected_week_end"] == "2026-12-11"
        assert normal["week_end"] == "2026-12-11"
        assert normal["week_end_in_db"] is True
        assert normal["monday"] == "2026-12-07"
        assert normal["prev_week_end"] == "2026-12-04"
        assert normal["week_dates"] == ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
        assert normal["prosperity_saturday"] == "2026-12-12"
        assert normal["prev_prosperity_saturday"] == "2026-12-05"

        # Christmas week: Fri 2026-12-25 closed -> Thu 2026-12-24, prosperity Sat 2026-12-26
        xmas = resolve_us_target_week(conn, now_shanghai=datetime(2026, 12, 26, 21, tzinfo=SHANGHAI))
        assert xmas["expected_week_end"] == "2026-12-24"
        assert xmas["week_end_in_db"] is True
        assert xmas["prosperity_saturday"] == "2026-12-26"
        assert xmas["prev_prosperity_saturday"] == "2026-12-19"

        # New Year week: Fri 2027-01-01 closed -> Thu 2026-12-31, prosperity Sat 2027-01-02
        ny = resolve_us_target_week(conn, now_shanghai=datetime(2027, 1, 2, 21, tzinfo=SHANGHAI))
        assert ny["expected_week_end"] == "2026-12-31"
        assert ny["week_end_in_db"] is True
        assert ny["prosperity_saturday"] == "2027-01-02"
        assert ny["prev_prosperity_saturday"] == "2026-12-26"

        # Future week not in DB -> week_end_in_db=False
        missing = resolve_us_target_week(conn, now_shanghai=datetime(2027, 1, 9, 21, tzinfo=SHANGHAI))
        assert missing["expected_week_end"] == "2027-01-08"
        assert missing["week_end_in_db"] is False

        # Explicit as_of on Sat 2026-12-12 resolves to Fri 2026-12-11 (in DB)
        explicit = resolve_us_target_week(conn, as_of="2026-12-12")
        assert explicit["week_end"] == "2026-12-11"
        assert explicit["week_end_in_db"] is True
        assert explicit["prosperity_saturday"] == "2026-12-12"

        # Explicit as_of for a missing week must NOT silently fall back to an earlier week
        conn_short = sqlite3.connect(":memory:")
        conn_short.execute("CREATE TABLE daily_price (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)")
        conn_short.execute("INSERT INTO daily_price VALUES ('SPY', '2026-12-04', 500, 500, 500, 500, 1)")
        conn_short.execute("INSERT INTO daily_price VALUES ('SPY', '2026-12-11', 510, 510, 510, 510, 1)")
        missing_asof = resolve_us_target_week(conn_short, as_of="2026-12-18")
        assert missing_asof["expected_week_end"] == "2026-12-18"
        assert missing_asof["week_end"] == "2026-12-18"
        assert missing_asof["week_end_in_db"] is False
        conn_short.close()
    finally:
        conn.close()


def test_sync_cloud_weekly_cache_writes_present_and_unlinks_missing_stale(tmp_path, monkeypatch):
    from terminal.unified_weekly.collector import sync_cloud_weekly_cache

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    # Pre-seed stale files that must be deleted if cloud returns None
    stale_series = cache_dir / "crowding_series.json"
    stale_reconcile = cache_dir / "prosperity_reconcile.json"
    stale_series.write_text('{"as_of": "2026-12-04"}', encoding="utf-8")
    stale_reconcile.write_text('{"OLD": {"status": "verified"}}', encoding="utf-8")

    captured_cmds = []

    def fake_run(cmd, **kw):
        captured_cmds.append(cmd)
        bundle = {
            "prosperity_pool": _sample_pool("2026-12-12"),
            "prosperity_momentum": _sample_momentum("2026-12-12", "2026-12-11"),
            "prosperity_reconcile": None,
            "prosperity_ledger": {"as_of": "2026-12-12", "items": {}},
            "prosperity_prev_ledger": {"as_of": "2026-12-05", "pool_members": ["NVDA"]},
            "crowding_summary": _sample_crowding_summary("2026-12-11"),
            "crowding_series": None,
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(bundle), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    written = sync_cloud_weekly_cache(
        cache_dir,
        kind="us",
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
    )
    assert (cache_dir / "prosperity_pool.json").is_file()
    assert (cache_dir / "crowding_summary.json").is_file()
    assert written["crowding_series"] is None
    assert written["prosperity_reconcile"] is None
    assert not stale_series.exists()
    assert not stale_reconcile.exists()
    # Remote script must target exact dates 2026-12-11, 2026-12-12, and exact prev_sat 2026-12-05 (no glob fallback)
    remote_script = captured_cmds[0][-1]
    assert "2026-12-12" in remote_script and "2026-12-11" in remote_script and "2026-12-05" in remote_script
    assert "ledger_dir.glob" not in remote_script

    # Crypto sync: missing file also deletes stale local crypto_weekly.json
    stale_crypto = cache_dir / "crypto_weekly.json"
    stale_crypto.write_text('{"week_end": "2026-12-07"}', encoding="utf-8")

    crypto_cmds = []

    def fake_crypto_run(cmd, **kw):
        crypto_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"crypto_weekly": None}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_crypto_run)
    # Sunday 2026-12-13 UTC -> Monday 2026-12-14 UTC cutoff filename
    res_c = sync_cloud_weekly_cache(
        cache_dir,
        kind="crypto",
        as_of="2026-12-13",
        now_shanghai=datetime(2026, 12, 14, 10, tzinfo=SHANGHAI),
    )
    assert res_c["crypto_weekly"] is None
    assert not stale_crypto.exists()
    assert "2026-12-14" in crypto_cmds[0][-1]


def test_collect_macro_weekly_strip_returns_and_btc_fail_closed(tmp_path):
    from terminal.unified_weekly.collector import collect_macro_weekly_strip

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    week_dates = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]

    # Without BTC -> fail-closed
    strip = collect_macro_weekly_strip(
        db_path, prev_week_end="2026-12-04", week_end="2026-12-11", week_dates=week_dates, btc_series=None
    )
    by_sym = {it["symbol"]: it for it in strip["items"]}
    assert by_sym["SPY"]["available"] is True and by_sym["SPY"]["ret_1w_pct"] == pytest.approx(2.0)
    assert by_sym["QQQ"]["available"] is True and by_sym["QQQ"]["ret_1w_pct"] == pytest.approx(2.0)
    assert by_sym["SOXX"]["available"] is True and by_sym["SOXX"]["ret_1w_pct"] == pytest.approx(2.0)
    assert by_sym["BTC"]["available"] is False and by_sym["BTC"]["ret_1w_pct"] is None

    # With BTC in {dates, closes} format
    btc_in = {"dates": ["2026-12-04", "2026-12-11"], "closes": [90000.0, 94500.0]}
    strip2 = collect_macro_weekly_strip(
        db_path, prev_week_end="2026-12-04", week_end="2026-12-11", week_dates=week_dates, btc_series=btc_in
    )
    by_sym2 = {it["symbol"]: it for it in strip2["items"]}
    assert by_sym2["BTC"]["available"] is True and by_sym2["BTC"]["ret_1w_pct"] == pytest.approx(5.0)

    # Tier-1 fmp_stock_splits hit on SOXX produces human-readable string reason (not dict repr)
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE daily_price SET open=25.0, high=25.0, low=25.0, close=25.0 WHERE symbol='SOXX' AND date='2026-12-09'")
    conn.execute(
        "INSERT INTO fmp_stock_splits(symbol, date, numerator, denominator, split_type, fetched_at) "
        "VALUES ('SOXX', '2026-12-09', 10, 1, 'stock-split', '2026-12-12T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    strip_sp = collect_macro_weekly_strip(
        db_path, prev_week_end="2026-12-04", week_end="2026-12-11", week_dates=week_dates, btc_series=None
    )
    soxx_sp = next(it for it in strip_sp["items"] if it["symbol"] == "SOXX")
    assert soxx_sp["available"] is False and soxx_sp["split_suspect"] is True
    assert isinstance(soxx_sp["reason"], str) and "fmp_stock_splits" in soxx_sp["reason"]
    assert "{'" not in soxx_sp["reason"]


def test_collect_theme_bubbles_weekly_quarantines_midweek_split(tmp_path):
    from terminal.unified_weekly.collector import collect_theme_bubbles_weekly

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    week_dates = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
    res = collect_theme_bubbles_weekly(
        db_path,
        crowding_summary=_sample_crowding_summary("2026-12-11"),
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
    )
    gpu = next(b for b in res["l2"] if b["basket_id"] == "l2_gpu")
    assert gpu["split_cnt"] == 1
    assert gpu["up_cnt"] == 1 and gpu["dn_cnt"] == 0
    # Only NVDA (+10%) counts; SPLITX split on Wed 12-09 must be isolated
    assert gpu["avg_ret_1w_pct"] == pytest.approx(10.0)
    assert gpu["dv_ret_1w_pct"] == pytest.approx(10.0)
    members_by = {m["symbol"]: m for m in gpu["members"]}
    assert members_by["SPLITX"]["split_suspect"] is True
    assert members_by["SPLITX"]["ret_1w_pct"] is None
    assert members_by["NVDA"]["ret_1w_pct"] == pytest.approx(10.0)
    # Weekly dollar volume sums 5 trading days of NVDA + SPLITX
    expected_nvda_dv = (102 + 104 + 106 + 108 + 110) * 1000.0
    expected_splitx_dv = (100 + 100 + 10 + 10.2 + 10.5) * 500.0
    assert gpu["weekly_dv_usd"] == pytest.approx(expected_nvda_dv + expected_splitx_dv)
    assert len(res["layout_l2"]["nodes"]) == len(res["l2"])


def test_collect_prosperity_momentum_weekly_diff_cut0_unscored_and_gates(tmp_path):
    from terminal.unified_weekly.collector import collect_prosperity_momentum_weekly

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    week_dates = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]

    pool = _sample_pool("2026-12-12", symbols=("NVDA", "MU"))
    mom = _sample_momentum(
        "2026-12-12",
        "2026-12-11",
        pool_symbols=("MU", "NVDA"),
        cut=0,
        unavailable={"MU": "split_suspect"},
    )
    curr_ledger = {"as_of": "2026-12-12", "items": {}, "pool_members": ["NVDA", "MU"]}
    prev_ledger = {"as_of": "2026-12-05", "pool_members": ["NVDA", "OLDX"]}
    reconcile = {
        "NVDA": {"status": "verified", "quality": []},
        "MU": {"status": "mismatch", "quality": ["费用分类待核", "三表冲突"]},
    }

    res = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=pool,
        momentum_data=mom,
        ledger_data=curr_ledger,
        prev_ledger_data=prev_ledger,
        reconcile_data=reconcile,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res["available"] is True
    assert res["cut"] == 0  # MUST preserve real cut=0, never coerce to 15!
    assert res["diff_available"] is True
    assert res["pool_added"] == ["MU"]
    assert res["pool_removed"] == ["OLDX"]
    assert res["reconcile_available"] is True
    assert res["reconcile_summary"]["mismatch_count"] == 1
    assert res["reconcile_summary"]["quality_count"] == 1
    assert res["reconcile_summary"]["quality_flagged"] == {"费用分类待核": ["MU"], "三表冲突": ["MU"]}
    mu_row = next(m for m in res["pool_members"] if m["symbol"] == "MU")
    nvda_row = next(m for m in res["pool_members"] if m["symbol"] == "NVDA")
    assert nvda_row["grade"] == "STRICT" and mu_row["grade"] == "FULL"
    assert mu_row["quality"] == ["费用分类待核", "三表冲突"]
    assert res["unscored_pool"] and res["unscored_pool"][0]["symbol"] == "MU"
    assert "拆股" in res["unscored_pool"][0]["reason_label"]

    # Pool source.code_version mismatch against momentum pool_binding.code_version -> fail closed
    wrong_cv_pool = _sample_pool("2026-12-12", symbols=("NVDA", "MU"), code_version="deadbeef00000000")
    res_cv = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=wrong_cv_pool,
        momentum_data=mom,
        ledger_data=curr_ledger,
        prev_ledger_data=prev_ledger,
        reconcile_data=reconcile,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res_cv["available"] is False and "code_version" in res_cv["reason"]

    # Two-weeks-old prev_ledger (2026-11-28 instead of 2026-12-05) -> MUST be diff_available=False
    res_two_weeks_old = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=pool,
        momentum_data=mom,
        ledger_data=curr_ledger,
        prev_ledger_data={"as_of": "2026-11-28", "pool_members": ["NVDA", "OLDX"]},
        reconcile_data=None,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res_two_weeks_old["available"] is True
    assert res_two_weeks_old["diff_available"] is False

    # Current week ledger missing pool_members -> MUST be diff_available=False
    res_curr_no_members = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=pool,
        momentum_data=mom,
        ledger_data={"as_of": "2026-12-12", "items": {}},
        prev_ledger_data=prev_ledger,
        reconcile_data=None,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res_curr_no_members["available"] is True
    assert res_curr_no_members["diff_available"] is False

    # Missing previous ledger -> diff_available=False (never pretend unchanged)
    res_no_prev = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=pool,
        momentum_data=mom,
        ledger_data=None,
        prev_ledger_data=None,
        reconcile_data=None,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res_no_prev["available"] is True
    assert res_no_prev["diff_available"] is False
    assert res_no_prev["reconcile_available"] is False

    # Stale pool date -> strict gate rejects
    stale_pool = _sample_pool("2026-12-05", symbols=("NVDA", "MU"))
    res_stale = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=stale_pool,
        momentum_data=mom,
        ledger_data=None,
        prev_ledger_data=prev_ledger,
        reconcile_data=None,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res_stale["available"] is False
    assert "2026-12-12" in res_stale["reason"]

    # Binding mismatch -> strict gate rejects
    bad_mom = _sample_momentum("2026-12-12", "2026-12-11", pool_symbols=("NVDA",))
    res_bind = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=pool,
        momentum_data=bad_mom,
        ledger_data=None,
        prev_ledger_data=prev_ledger,
        reconcile_data=None,
        expected_saturday="2026-12-12",
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=week_dates,
        strict_week_gate=True,
    )
    assert res_bind["available"] is False


def test_collect_crowding_como_weekly_gate_dvol_label_and_series_fallback():
    from terminal.unified_weekly.collector import collect_crowding_como_weekly

    summary = _sample_crowding_summary("2026-12-11")
    series = _sample_crowding_series("2026-12-11")

    ok = collect_crowding_como_weekly(
        crowding_summary=summary,
        crowding_series=series,
        expected_week_end="2026-12-11",
        strict_week_gate=True,
    )
    assert ok["available"] is True
    assert ok["charts_available"] is True
    assert ok["d_vol_label"] == "交易量得分"
    assert "波动分位" not in json.dumps(ok, ensure_ascii=False)
    semi = next(b for b in ok["baskets"] if b["code"] == "l1_semiconductor")
    assert semi["dual_action"]["code"] == "HOT_CROWDED_HIGH_COMO"
    assert semi["series"]["d"] == ["2026-12-09", "2026-12-10", "2026-12-11"]
    assert ok["triggered_signals"][0]["cls_label"] == "真过热"

    # Missing series degrades cleanly to table-only
    degraded = collect_crowding_como_weekly(
        crowding_summary=summary,
        crowding_series=None,
        expected_week_end="2026-12-11",
        strict_week_gate=True,
    )
    assert degraded["available"] is True
    assert degraded["charts_available"] is False

    # Stale summary rejected under strict gate
    stale = collect_crowding_como_weekly(
        crowding_summary=_sample_crowding_summary("2026-12-04"),
        crowding_series=None,
        expected_week_end="2026-12-11",
        strict_week_gate=True,
    )
    assert stale["available"] is False


def test_collect_crypto_weekly_payload_and_gate():
    from terminal.unified_weekly.collector import collect_crypto_weekly_payload, summarize_crypto_weekly

    raw = _sample_crypto_report("2026-12-14")
    # Include underscore symbol to prove plain-text HTML label (no Telegram Markdown backslash escape)
    raw["rvol"]["top20"].append(
        {"rank": 3, "symbol": "1000_PEPEUSDT", "score": 80.0, "sigma": 1.2, "quote_volume": 1_000_000.0, "turnover_rank": 9}
    )
    ok = collect_crypto_weekly_payload(raw, expected_cutoff="2026-12-14", strict_week_gate=True)
    assert ok["available"] is True and ok["gate_passed"] is True
    assert ok["as_of"] == "2026-12-14"
    assert len(ok["rvol"]["top20"]) == 3
    assert ok["rvol"]["top20"][2]["label"] == "1000_PEPE"
    assert ok["fisher"]["up_count"] == 12
    assert set(ok["trend"]["periods"].keys()) == {"30w", "14w", "7w"}
    summary = summarize_crypto_weekly(ok)
    assert summary["as_of"] == "2026-12-14"

    stale = collect_crypto_weekly_payload(raw, expected_cutoff="2026-12-21", strict_week_gate=True)
    assert stale["available"] is False and stale["gate_passed"] is False


def test_collect_us_weekly_payload_end_to_end_and_gate_errors(tmp_path):
    from terminal.unified_weekly.collector import collect_us_weekly_payload, summarize_us_weekly

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "prosperity_pool.json").write_text(json.dumps(_sample_pool("2026-12-12")), encoding="utf-8")
    (cache_dir / "prosperity_momentum.json").write_text(json.dumps(_sample_momentum("2026-12-12", "2026-12-11")), encoding="utf-8")
    (cache_dir / "prosperity_ledger.json").write_text(
        json.dumps({"as_of": "2026-12-12", "items": {}, "pool_members": ["NVDA", "MU"]}), encoding="utf-8"
    )
    (cache_dir / "prosperity_prev_ledger.json").write_text(
        json.dumps({"as_of": "2026-12-05", "pool_members": ["NVDA", "OLDX"]}), encoding="utf-8"
    )
    (cache_dir / "crowding_summary.json").write_text(json.dumps(_sample_crowding_summary("2026-12-11")), encoding="utf-8")
    (cache_dir / "crowding_series.json").write_text(json.dumps(_sample_crowding_series("2026-12-11")), encoding="utf-8")

    payload = collect_us_weekly_payload(
        db_path=db_path,
        cache_dir=cache_dir,
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
        strict_week_gate=True,
    )
    assert payload["gate_passed"] is True
    assert payload["gate_errors"] == []
    assert payload["as_of"] == "2026-12-11"
    summary = summarize_us_weekly(payload)
    assert summary["gate_passed"] is True
    assert summary["prosperity"]["pool_added"] == ["MU"]

    # Missing crowding_summary -> gate_passed=False
    (cache_dir / "crowding_summary.json").unlink()
    bad_payload = collect_us_weekly_payload(
        db_path=db_path,
        cache_dir=cache_dir,
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
        strict_week_gate=True,
    )
    assert bad_payload["gate_passed"] is False
    assert any("拥挤度" in e for e in bad_payload["gate_errors"])


# ── Task 4: Renderer Tests (US + Crypto) ────────────────────────────────────


def test_render_us_weekly_html_visual_contract_xss_escape_and_degradation(tmp_path):
    from terminal.unified_weekly.collector import collect_us_weekly_payload
    from terminal.unified_weekly.us_renderer import render_us_weekly_html

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    pool = _sample_pool("2026-12-12")
    mom = _sample_momentum("2026-12-12", "2026-12-11", cut=0, unavailable={"MU": "split_suspect"})
    summary = _sample_crowding_summary("2026-12-11")
    # Inject XSS payload into basket name to prove safe script JSON & HTML escaping
    summary["baskets"]["l1_semiconductor"]["name"] = "半导体</script><!--bad-->"
    series = _sample_crowding_series("2026-12-11")
    series["baskets"]["l1_semiconductor"]["name"] = "半导体</script><!--bad-->"

    (cache_dir / "prosperity_pool.json").write_text(json.dumps(pool), encoding="utf-8")
    (cache_dir / "prosperity_momentum.json").write_text(json.dumps(mom), encoding="utf-8")
    (cache_dir / "prosperity_prev_ledger.json").write_text(
        json.dumps({"as_of": "2026-12-05", "pool_members": ["NVDA", "OLDX"]}), encoding="utf-8"
    )
    (cache_dir / "prosperity_reconcile.json").write_text(
        json.dumps({
            "NVDA": {"status": "unverified", "quality": []},
            "MU": {"status": "mismatch", "quality": ["费用分类待核", "三表冲突"]},
        }),
        encoding="utf-8",
    )
    (cache_dir / "crowding_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (cache_dir / "crowding_series.json").write_text(json.dumps(series), encoding="utf-8")

    # Trigger Tier-1 split on SOXX so macro strip renders human-readable split reason without dict repr
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE daily_price SET open=25.0, high=25.0, low=25.0, close=25.0 WHERE symbol='SOXX' AND date='2026-12-09'")
    conn.execute(
        "INSERT INTO fmp_stock_splits(symbol, date, numerator, denominator, split_type, fetched_at) "
        "VALUES ('SOXX', '2026-12-09', 10, 1, 'stock-split', '2026-12-12T00:00:00Z')"
    )
    conn.commit()
    conn.close()

    payload = collect_us_weekly_payload(
        db_path=db_path,
        cache_dir=cache_dir,
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
        strict_week_gate=True,
    )
    from terminal.unified_weekly.collector import summarize_us_weekly
    us_sum = summarize_us_weekly(payload)
    assert us_sum["prosperity"]["reconcile_summary"]["quality_flagged"] == {"费用分类待核": ["MU"], "三表冲突": ["MU"]}
    assert us_sum["prosperity"]["reconcile_summary"]["unverified_symbols"] == ["NVDA"]

    # Without ai_overlay -> no AI placeholder block
    html_no_ai = render_us_weekly_html(payload, ai_overlay=None)
    assert "#FAF9F6" in html_no_ai and "#1C1F24" in html_no_ai
    assert "http://" not in html_no_ai and "https://" not in html_no_ai
    assert "</script><!--bad-->" not in html_no_ai
    assert "{&#x27;" not in html_no_ai and "{'" not in html_no_ai
    assert "交易量得分" in html_no_ai
    assert "波动分位" not in html_no_ai
    assert "高位四维综合分" in html_no_ai
    assert "4日高点" not in html_no_ai
    assert "暂无走势数据" in html_no_ai
    assert "STRICT" in html_no_ai and "FULL" in html_no_ai
    assert "费用分类待核" in html_no_ai and "三表冲突" in html_no_ai
    assert "待核：NVDA" in html_no_ai
    for token in (
        'id="btn-view-bubble"',
        'id="btn-view-matrix"',
        'id="btn-l2"',
        'id="btn-cross"',
        'id="btn-eq"',
        'id="btn-dv"',
        'id="btn-spy"',
        'id="chk-crowd"',
        'id="search-box"',
        'id="matrix-wrap"',
        'class="quad-pane"',
        'id="bucket-detail"',
        'id="hover-tip"',
        'id="svg-l2-desk"',
        'id="svg-l2-mob"',
        'id="svg-cross-desk"',
        'id="svg-cross-mob"',
        "function setView(",
        "function setTier(",
        "function setColorMode(",
        "function applyFilter(",
        "function selectBucket(",
    ):
        assert token in html_no_ai, f"Missing expected Module 1 parity token: {token}"
    assert 'id="m3-basket-table"' in html_no_ai
    assert 'id="m3-chart-svg"' in html_no_ai
    assert 'id="ai-weekly-card"' not in html_no_ai
    assert "拆股隔离" in html_no_ai

    # With ai_overlay -> renders AI review card
    html_ai = render_us_weekly_html(
        payload,
        ai_overlay={"headline": "本周半导体领涨", "bullets": ["算力链周度放量上行", "注意过热红灯"]},
    )
    assert 'id="ai-weekly-card"' in html_ai
    assert "本周半导体领涨" in html_ai

    # Degraded mode (missing module2 & module3) renders gracefully without crashing
    payload_deg = dict(payload)
    payload_deg["module2_prosperity"] = {"available": False, "reason": "缺少景气缓存"}
    payload_deg["module3_crowding"] = {"available": False, "reason": "缺少拥挤度缓存"}
    html_deg = render_us_weekly_html(payload_deg)
    assert "缺少景气缓存" in html_deg and "缺少拥挤度缓存" in html_deg

    # Module 3 banner includes na badge when tier_counts['na'] > 0
    payload_na = json.loads(json.dumps(payload))
    payload_na["module3_crowding"]["tier_counts"]["na"] = 2
    html_na = render_us_weekly_html(payload_na)
    assert "抱团样本不足" in html_na and "<strong>2</strong>" in html_na
    assert "未准入/待定" not in html_na


def test_us_weekly_compact_encoding_lossless_shared_dates_custom_axis_and_unknown_states():
    import re
    from terminal.unified_weekly.us_renderer import render_us_weekly_html

    shared_d = ["2026-12-09", "2026-12-10", "2026-12-11"]
    custom_d = ["2026-12-10", "2026-12-11"]
    payload = {
        "kind": "us",
        "as_of": "2026-12-11",
        "gate_passed": True,
        "week": {"prev_week_end": "2026-12-04", "week_end": "2026-12-11", "prosperity_saturday": "2026-12-12"},
        "macro_strip": {
            "items": [{"symbol": "SPY", "label": "标普500", "available": True, "close": 510.0, "prev_close": 500.0, "ret_1w_pct": 2.0}]
        },
        "module1_bubbles": {
            "prev_week_end": "2026-12-04",
            "week_end": "2026-12-11",
            "crowding_as_of": "2026-12-11",
            "l2_count": 1,
            "cross_count": 0,
            "l2_crowding_covered": 1,
            "l2": [
                {
                    "basket_id": "l2_gpu",
                    "label_zh": "算力芯片",
                    "short_zh": "算力",
                    "tier": "l2",
                    "parent_l1_id": "l1_semi",
                    "parent_l1": "半导体",
                    "l1_color": "#2563EB",
                    "member_count": 2,
                    "up_cnt": 1,
                    "dn_cnt": 0,
                    "split_cnt": 1,
                    "avg_ret_1w_pct": 10.0,
                    "dv_ret_1w_pct": 10.0,
                    "weekly_dv_usd": 500000.0,
                    "crowd_covered": True,
                    "crowding": 8.4,
                    "s_como": 8.2,
                    "crowd_state": "CROWDED",
                    "crowd_state_label": "高拥挤",
                    "members": [
                        {"symbol": "NVDA", "close": 110.0, "ret_1w_pct": 10.0, "weekly_dv_usd": 400000.0, "split_suspect": False},
                        {"symbol": "SPLITX", "close": 10.5, "ret_1w_pct": None, "weekly_dv_usd": 100000.0, "split_suspect": True},
                    ],
                }
            ],
            "cross": [],
        },
        "module2_prosperity": {"available": False, "reason": "skip"},
        "module3_crowding": {
            "available": True,
            "as_of": "2026-12-11",
            "charts_available": True,
            "tier_counts": {"danger": 1, "opportunity_s": 0, "opportunity_a": 0, "warn": 0, "watch": 0, "normal": 2, "na": 0},
            "triggered_signals": [],
            "member_changes": {},
            "stale_members": [],
            "baskets": [
                {
                    "code": "B1",
                    "name": "桶1",
                    "partition": "MAIN_20",
                    "state_code": "CROWDED",
                    "state_label": "高拥挤",
                    "crowding": 8.4,
                    "s_como": 8.2,
                    "crowd_4d_hi": 8.5,
                    "dd60_pct": -1.2,
                    "d_vol": 7.6,
                    "dual_action": {"code": "HOT_CROWDED_HIGH_COMO", "label": "红灯+高抱团", "tier": "danger"},
                    "admission": {"status": "ADMITTED"},
                    "constituents_top": [{"symbol": "NVDA", "rebalance_weight_pct": 12.34, "extra_unused": "drop"}],
                    "series": {
                        "d": shared_d,
                        "c": [7.812, 8.111, 8.444],
                        "s_como": [7.5, 7.9, 8.2],
                        "nav_full": [150.12, 152.34, 155.56],
                        "st": ["COLD", "CROWDED", "CUSTOM_SURGE"],
                    },
                },
                {
                    "code": "B2",
                    "name": "桶2",
                    "partition": "MAIN_20",
                    "state_code": "NEUTRAL",
                    "state_label": "中性",
                    "crowding": 5.0,
                    "s_como": 4.9,
                    "crowd_4d_hi": 5.2,
                    "dd60_pct": -3.0,
                    "d_vol": 5.1,
                    "dual_action": {"code": "NORMAL", "label": "常态", "tier": "normal"},
                    "admission": {"status": "ADMITTED"},
                    "constituents_top": [],
                    "series": {
                        "d": shared_d,
                        "c": [5.0, 5.0, 5.0],
                        "s_como": [4.8, 4.9, 4.9],
                        "nav_full": [100.0, 101.0, 102.0],
                        "st": ["NEUTRAL", "PULLBACK_HIGHVOL", "WARM"],
                    },
                },
                {
                    "code": "B3",
                    "name": "自定义轴桶",
                    "partition": "BENCHMARK_7",
                    "state_code": "NEUTRAL",
                    "state_label": "中性",
                    "crowding": 4.1,
                    "s_como": 4.0,
                    "crowd_4d_hi": 4.2,
                    "dd60_pct": -2.0,
                    "d_vol": 4.0,
                    "dual_action": {"code": "NORMAL", "label": "常态", "tier": "normal"},
                    "admission": {"status": "NA"},
                    "constituents_top": [],
                    "series": {
                        "d": custom_d,
                        "c": [4.0, 4.1],
                        "s_como": [3.9, 4.0],
                        "nav_full": [98.76, 99.12],
                        "st": ["CUSTOM_SURGE", "COLD"],
                    },
                },
            ],
        },
    }

    html_doc = render_us_weekly_html(payload)
    m = re.search(r'<script id="weekly-us-data" type="application/json">(.*?)</script>', html_doc, re.S)
    assert m is not None
    raw_json = m.group(1)
    assert "\n" in raw_json  # multiline JSON to avoid oversized single line
    bundle = json.loads(raw_json)

    # Module 1 compact members tuple check
    m1_l2 = bundle["m1"]["l2"]
    assert m1_l2[0]["m"] == [["NVDA", 110.0, 10.0, 400000, 0], ["SPLITX", 10.5, None, 100000, 1]]

    # Module 3 shared_dates & custom date axis & lossless st_map decode
    m3 = bundle["m3"]
    assert m3["shared_dates"] == shared_d
    st_map = m3["st_map"]
    by_code = {b["code"]: b for b in m3["baskets"]}
    assert "d" not in by_code["B1"]["series"]
    assert "d" not in by_code["B2"]["series"]
    assert by_code["B3"]["series"]["d"] == custom_d
    assert [st_map[ch] for ch in by_code["B1"]["series"]["st"]] == ["COLD", "CROWDED", "CUSTOM_SURGE"]
    assert [st_map[ch] for ch in by_code["B2"]["series"]["st"]] == ["NEUTRAL", "PULLBACK_HIGHVOL", "WARM"]
    assert [st_map[ch] for ch in by_code["B3"]["series"]["st"]] == ["CUSTOM_SURGE", "COLD"]
    def _dec_delta(arr, scale):
        out, prev, started = [], 0, False
        for v in arr:
            if v is None:
                out.append(None)
            else:
                cur = (prev + v) if started else v
                started, prev = True, cur
                out.append(round(cur / scale, 2))
        return out

    assert m3["series_enc"] == "delta_fp"
    assert _dec_delta(by_code["B1"]["series"]["nav_full"], 100) == [150.12, 152.34, 155.56]
    assert _dec_delta(by_code["B1"]["series"]["c"], 100) == [7.81, 8.11, 8.44]
    assert _dec_delta(by_code["B1"]["series"]["s_como"], 100) == [7.5, 7.9, 8.2]
    assert by_code["B1"]["constituents_top"] == [["NVDA", 12.34]]

    # Direct delta_fp edge cases: leading None, consecutive middle Nones + recovery, empty, single-point
    from terminal.unified_weekly.us_renderer import _encode_delta_fp
    for seq in (
        [],
        [100.05],
        [None],
        [None, 10.25, None, None, 10.75, 9.50],
    ):
        enc = _encode_delta_fp(seq, 100)
        assert _dec_delta(enc, 100) == seq


def test_render_crypto_weekly_html_visual_contract_and_escape():
    from terminal.unified_weekly.collector import collect_crypto_weekly_payload
    from terminal.unified_weekly.crypto_renderer import render_crypto_weekly_html

    raw = _sample_crypto_report("2026-12-14")
    raw["pool_method"] = "说明</script><!--xss-->"
    payload = collect_crypto_weekly_payload(raw, expected_cutoff="2026-12-14", strict_week_gate=True)

    html_doc = render_crypto_weekly_html(payload, ai_overlay={"headline": "BTC 放量领跑", "bullets": ["上穿多于下穿"]})
    assert "#FAF9F6" in html_doc and "#1C1F24" in html_doc
    assert "http://" not in html_doc and "https://" not in html_doc
    assert "</script><!--xss-->" not in html_doc
    assert 'id="ai-weekly-card"' in html_doc
    assert 'id="crypto-rvol-section"' in html_doc
    assert 'id="crypto-fisher-section"' in html_doc
    assert 'id="crypto-trend-section"' in html_doc
    assert 'id="crypto-trend-search"' in html_doc
    assert "BTC 放量领跑" in html_doc
    assert "距高点回撤" in html_doc and "最大回撤" not in html_doc
    assert "fmtPct(r.drawdown_pct, 1, false)" in html_doc

    # Without ai_overlay -> no AI card
    html_plain = render_crypto_weekly_html(payload, ai_overlay=None)
    assert 'id="ai-weekly-card"' not in html_plain

    # Unavailable payload degrades cleanly
    bad = collect_crypto_weekly_payload(None, expected_cutoff="2026-12-14", strict_week_gate=True)
    html_bad = render_crypto_weekly_html(bad)
    assert "缺少 Crypto 周报 JSON 缓存" in html_bad


# ── Task 5: Unified CLI End-to-End Tests ────────────────────────────────────


def test_unified_weekly_cli_us_collect_render_and_strict_gate_exit_3(tmp_path, capsys):
    from scripts import unified_weekly_report as cli

    db_path = tmp_path / "market.db"
    _create_mini_market_db(db_path)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    # 1. Missing cloud caches -> strict gate fails with exit code 3 and no HTML written
    out_html_fail = tmp_path / "us_fail.html"
    rc_fail = cli.main(
        [
            "--kind", "us",
            "--db", str(db_path),
            "--cache-dir", str(cache_dir),
            "--collect",
            "--render",
            "--out-html", str(out_html_fail),
        ],
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
    )
    assert rc_fail == 3
    assert not out_html_fail.exists()
    assert capsys.readouterr().err.strip() != ""

    # 2. Seed valid caches -> collect + summary + render exits 0
    (cache_dir / "prosperity_pool.json").write_text(json.dumps(_sample_pool("2026-12-12")), encoding="utf-8")
    (cache_dir / "prosperity_momentum.json").write_text(json.dumps(_sample_momentum("2026-12-12", "2026-12-11")), encoding="utf-8")
    (cache_dir / "prosperity_ledger.json").write_text(
        json.dumps({"as_of": "2026-12-12", "items": {}, "pool_members": ["NVDA", "MU"]}), encoding="utf-8"
    )
    (cache_dir / "prosperity_prev_ledger.json").write_text(
        json.dumps({"as_of": "2026-12-05", "pool_members": ["NVDA", "OLDX"]}), encoding="utf-8"
    )
    (cache_dir / "crowding_summary.json").write_text(json.dumps(_sample_crowding_summary("2026-12-11")), encoding="utf-8")
    (cache_dir / "crowding_series.json").write_text(json.dumps(_sample_crowding_series("2026-12-11")), encoding="utf-8")

    btc_json = tmp_path / "btc.json"
    btc_json.write_text(json.dumps({"dates": ["2026-12-04", "2026-12-11"], "closes": [90000.0, 94500.0]}), encoding="utf-8")
    out_json = tmp_path / "us_payload.json"
    out_summary = tmp_path / "us_summary.json"
    out_html = tmp_path / "us_report.html"

    rc_ok = cli.main(
        [
            "--kind", "us",
            "--db", str(db_path),
            "--cache-dir", str(cache_dir),
            "--btc-json", str(btc_json),
            "--collect",
            "--out-json", str(out_json),
            "--out-summary", str(out_summary),
            "--render",
            "--out-html", str(out_html),
        ],
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
    )
    assert rc_ok == 0
    assert out_json.is_file() and out_summary.is_file() and out_html.is_file()
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    assert saved["gate_passed"] is True
    assert "美股统一周报" in out_html.read_text(encoding="utf-8")


def test_unified_weekly_cli_crypto_strict_gate_and_render(tmp_path, capsys):
    from scripts import unified_weekly_report as cli

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    # Stale crypto report (2026-12-07 when target cutoff is 2026-12-14)
    (cache_dir / "crypto_weekly.json").write_text(json.dumps(_sample_crypto_report("2026-12-07")), encoding="utf-8")
    out_html = tmp_path / "crypto.html"

    rc_stale = cli.main(
        [
            "--kind", "crypto",
            "--cache-dir", str(cache_dir),
            "--collect",
            "--render",
            "--out-html", str(out_html),
        ],
        now_shanghai=datetime(2026, 12, 14, 10, tzinfo=SHANGHAI),
    )
    assert rc_stale == 3
    assert not out_html.exists()

    # --allow-stale overrides strict gate and renders
    rc_override = cli.main(
        [
            "--kind", "crypto",
            "--cache-dir", str(cache_dir),
            "--collect",
            "--allow-stale",
            "--render",
            "--out-html", str(out_html),
        ],
        now_shanghai=datetime(2026, 12, 14, 10, tzinfo=SHANGHAI),
    )
    assert rc_override == 0
    assert out_html.is_file()

    # Fresh crypto report passes strict gate
    (cache_dir / "crypto_weekly.json").write_text(json.dumps(_sample_crypto_report("2026-12-14")), encoding="utf-8")
    out_json = tmp_path / "crypto_payload.json"
    out_summary = tmp_path / "crypto_summary.json"
    out_html2 = tmp_path / "crypto_fresh.html"
    rc_ok = cli.main(
        [
            "--kind", "crypto",
            "--cache-dir", str(cache_dir),
            "--collect",
            "--out-json", str(out_json),
            "--out-summary", str(out_summary),
            "--render",
            "--out-html", str(out_html2),
        ],
        now_shanghai=datetime(2026, 12, 14, 10, tzinfo=SHANGHAI),
    )
    assert rc_ok == 0
    assert out_json.is_file() and out_summary.is_file() and out_html2.is_file()
    assert "Crypto 统一周报" in out_html2.read_text(encoding="utf-8")


def test_unified_weekly_cli_explicit_as_of_missing_week_exits_3(tmp_path, capsys):
    from scripts import unified_weekly_report as cli

    # DB only goes up to 2026-12-11
    db_path = tmp_path / "short.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE daily_price (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL);
        CREATE TABLE fmp_stock_splits (symbol TEXT, date TEXT, numerator REAL, denominator REAL, split_type TEXT, fetched_at TEXT);
        CREATE TABLE theme_baskets (basket_id TEXT, label_zh TEXT, tier TEXT, parent_l1_id TEXT, sort_order INT, is_active INT);
        CREATE TABLE stock_themes (symbol TEXT, l2_id TEXT, in_us_basket_calc INT);
        CREATE TABLE stock_cross_themes (symbol TEXT, theme_id TEXT);
        INSERT INTO daily_price VALUES ('SPY', '2026-12-04', 500, 500, 500, 500, 100);
        INSERT INTO daily_price VALUES ('SPY', '2026-12-11', 510, 510, 510, 510, 100);
        """
    )
    conn.commit()
    conn.close()

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    out_html = tmp_path / "missing_week.html"
    rc = cli.main(
        [
            "--kind", "us",
            "--db", str(db_path),
            "--cache-dir", str(cache_dir),
            "--as-of", "2026-12-18",
            "--collect",
            "--render",
            "--out-html", str(out_html),
        ]
    )
    assert rc == 3
    assert not out_html.exists()
    assert "2026-12-18" in capsys.readouterr().err


def test_unified_weekly_cli_standalone_render_enforces_strict_week_gate(tmp_path):
    from scripts import unified_weekly_report as cli

    # 1. Stale US JSON (as_of=2026-12-04 when target week is 2026-12-11)
    stale_us = tmp_path / "stale_us.json"
    stale_us.write_text(
        json.dumps({"kind": "us", "as_of": "2026-12-04", "gate_passed": True, "week": {"week_end": "2026-12-04"}}),
        encoding="utf-8",
    )
    out_us = tmp_path / "us_standalone.html"
    rc_us_block = cli.main(
        ["--kind", "us", "--render", "--input", str(stale_us), "--out-html", str(out_us)],
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
    )
    assert rc_us_block == 3
    assert not out_us.exists()

    rc_us_allow = cli.main(
        ["--kind", "us", "--render", "--input", str(stale_us), "--allow-stale", "--out-html", str(out_us)],
        now_shanghai=datetime(2026, 12, 12, 21, tzinfo=SHANGHAI),
    )
    assert rc_us_allow == 0
    assert out_us.is_file()

    # 2. Stale Crypto JSON (as_of=2026-12-07 when target cutoff is 2026-12-14)
    stale_crypto = tmp_path / "stale_crypto.json"
    stale_crypto.write_text(
        json.dumps({"kind": "crypto", "available": True, "gate_passed": True, "as_of": "2026-12-07", "week_end": "2026-12-07"}),
        encoding="utf-8",
    )
    out_cr = tmp_path / "crypto_standalone.html"
    rc_cr_block = cli.main(
        ["--kind", "crypto", "--render", "--input", str(stale_crypto), "--out-html", str(out_cr)],
        now_shanghai=datetime(2026, 12, 14, 10, tzinfo=SHANGHAI),
    )
    assert rc_cr_block == 3
    assert not out_cr.exists()

    rc_cr_allow = cli.main(
        ["--kind", "crypto", "--render", "--input", str(stale_crypto), "--allow-stale", "--out-html", str(out_cr)],
        now_shanghai=datetime(2026, 12, 14, 10, tzinfo=SHANGHAI),
    )
    assert rc_cr_allow == 0
    assert out_cr.is_file()


def test_us_weekly_spy_mode_uses_dv_weighted_excess():
    import re
    import shutil
    from terminal.unified_weekly.us_renderer import render_us_weekly_html

    payload = {
        "kind": "us",
        "as_of": "2026-12-11",
        "gate_passed": True,
        "week": {"prev_week_end": "2026-12-04", "week_end": "2026-12-11", "prosperity_saturday": "2026-12-12"},
        "macro_strip": {
            "items": [{"symbol": "SPY", "label": "标普500", "available": True, "close": 502.5, "prev_close": 500.0, "ret_1w_pct": 0.5}]
        },
        "module1_bubbles": {
            "prev_week_end": "2026-12-04",
            "week_end": "2026-12-11",
            "crowding_as_of": "2026-12-11",
            "l2_count": 1,
            "cross_count": 0,
            "l2_crowding_covered": 0,
            "l2": [{
                "basket_id": "l2_gpu",
                "label_zh": "算力芯片",
                "short_zh": "算力",
                "tier": "l2",
                "parent_l1_id": "l1_semi",
                "parent_l1": "半导体",
                "l1_color": "#2563EB",
                "member_count": 2,
                "up_cnt": 2,
                "dn_cnt": 0,
                "split_cnt": 0,
                "avg_ret_1w_pct": 1.0,
                "dv_ret_1w_pct": 3.5,
                "weekly_dv_usd": 500000.0,
                "crowd_covered": False,
                "members": [],
            }],
            "cross": [],
        },
        "module2_prosperity": {"available": False, "reason": "skip"},
        "module3_crowding": {"available": False, "reason": "skip"},
    }
    doc = render_us_weekly_html(payload)
    fn_match = re.search(r"function getBucketPct\(b\)\s*\{[\s\S]*?\n\}", doc)
    assert fn_match is not None
    fn_src = fn_match.group(0)
    assert "b.dv_ret_1w_pct - spy" in fn_src
    assert "b.avg_ret_1w_pct - spy" not in fn_src

    node_bin = shutil.which("node")
    if node_bin:
        bundle_match = re.search(r'<script id="weekly-us-data" type="application/json">(.*?)</script>', doc, re.S)
        decode_match = re.search(r"function _decodeBucket\(raw\)\s*\{[\s\S]*?\n\}", doc)
        assert bundle_match is not None and decode_match is not None
        js = (
            f"const WEEKLY_BUNDLE = {bundle_match.group(1)};\n"
            "const M1_DATA = WEEKLY_BUNDLE.m1 || {};\n"
            f"{decode_match.group(0)}\n"
            "let currentColorMode = 'eq';\n"
            f"{fn_src}\n"
            "const b = _decodeBucket(M1_DATA.l2[0]);\n"
            "const res = {};\n"
            "currentColorMode = 'eq'; res.eq = getBucketPct(b);\n"
            "currentColorMode = 'dv'; res.dv = getBucketPct(b);\n"
            "currentColorMode = 'spy'; res.spy = getBucketPct(b);\n"
            "M1_DATA.spy_ret_1w_pct = null; res.spy_null = getBucketPct(b);\n"
            "res.dv_null = getBucketPct({ avg_ret_1w_pct: 1.0, dv_ret_1w_pct: null });\n"
            "console.log(JSON.stringify(res));\n"
        )
        proc = subprocess.run([node_bin, "-e", js], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)
        assert out["eq"] == pytest.approx(1.0)
        assert out["dv"] == pytest.approx(3.5)
        assert out["spy"] == pytest.approx(3.0)
        assert out["spy_null"] == pytest.approx(3.5)
        assert out["dv_null"] is None


def _build_crowding_summary_n(as_of: str, core_codes: Sequence[str], bench_codes: Sequence[str]) -> dict:
    baskets = {}
    signals = {}
    admission = {}
    members = {}
    for code in core_codes:
        baskets[code] = {
            "name": f"核心-{code}",
            "state_code": "NORMAL",
            "crowding": 5.1,
            "s_como": 4.8,
            "crowd_4d_hi": 5.0,
            "dd60_pct": -3.0,
            "d_vol": 4.5,
        }
        signals[code] = {"cls": None, "n_hit_days": 0, "last_hit_day": None, "active_at_as_of": False, "tags": []}
        admission[code] = {"quarter": "2026Q4", "status": "ADMITTED", "reason": "pass", "n_elig": 7, "vol_252": 0.30, "vol_threshold": 0.20}
        members[code] = {"n": 7, "sha256": "abc", "symbols": ["NVDA"]}
    for code in bench_codes:
        baskets[code] = {
            "name": f"基准-{code}",
            "state_code": "NORMAL",
            "crowding": 4.5,
            "s_como": 4.2,
            "crowd_4d_hi": 4.4,
            "dd60_pct": -2.0,
            "d_vol": 4.0,
        }
        signals[code] = {"cls": None, "n_hit_days": 0, "last_hit_day": None, "active_at_as_of": False, "tags": []}
        admission[code] = {"quarter": "2026Q4", "status": "NA", "reason": None, "n_elig": None, "vol_252": None, "vol_threshold": None}
    return {
        "version": "weekly_v1",
        "as_of": as_of,
        "week_days": [as_of],
        "counts": {"unknown_asof": 0, "hot_low_como_or_na": 0, "e7_a_or_na": 0, "unadmitted_triggered": 0},
        "signals": signals,
        "admission": admission,
        "members": members,
        "member_changes": {},
        "stale_members": [],
        "baskets": baskets,
    }


def _minimal_us_weekly_payload(mod3: dict, *, l2_covered: int = 0) -> dict:
    return {
        "report_type": "us_weekly",
        "as_of": "2026-12-11",
        "generated_at_utc": "2026-12-12T12:00:00Z",
        "gate_passed": True,
        "gate_errors": [],
        "macro_strip": {"as_of": "2026-12-11", "prev_week_end": "2026-12-04", "items": []},
        "module1_bubbles": {
            "as_of": "2026-12-11",
            "prev_week_end": "2026-12-04",
            "crowding_as_of": "2026-12-11",
            "spy_ret_1w_pct": 0.5,
            "l2_count": 0,
            "cross_count": 0,
            "l2_crowding_covered": l2_covered,
            "l2": [],
            "cross": [],
        },
        "module2_prosperity": {"available": False, "reason": "skip"},
        "module3_crowding": mod3,
    }


def test_us_weekly_dynamic_counts_for_36_new_and_27_legacy_caches():
    from backtest.theme_crowding.weekly import LIVE_CORE_IDS
    from terminal.unified_weekly.collector import collect_crowding_como_weekly
    from terminal.unified_weekly.us_renderer import render_us_weekly_html

    bench_7 = ("SOX", "MEMORY", "SEMI_EQUIP", "HYPERSCALERS", "XBI", "IGV", "XLF")
    summary_36 = _build_crowding_summary_n("2026-12-11", LIVE_CORE_IDS, bench_7)
    series_36 = {
        "version": "series_2y_v1",
        "as_of": "2026-12-11",
        "partitions": [
            {"id": "MAIN_20", "label": "核心 29 桶（季度准入·9 只起单股封顶 12%，不足 9 只等权·按本周成员回算）", "codes": list(LIVE_CORE_IDS)},
            {"id": "BENCHMARK_7", "label": "原 7 基准（V2.2 原口径·不设准入）", "codes": list(bench_7)},
        ],
        "baskets": {
            c: {
                "id": c, "name": summary_36["baskets"][c]["name"], "kind": "main20" if c in LIVE_CORE_IDS else "official_etf",
                "n_members": 7, "latest": {"date": "2026-12-11", "crowding": 5.1, "s_como": 4.8},
                "constituents_top": [], "constituents_total_count": 7,
                "series": {"d": ["2026-12-11"], "c": [5.1], "s_como": [4.8], "nav_full": [100.0], "st": ["NORMAL"]},
            }
            for c in (*LIVE_CORE_IDS, *bench_7)
        },
    }
    mod3_36 = collect_crowding_como_weekly(
        crowding_summary=summary_36,
        crowding_series=series_36,
        expected_week_end="2026-12-11",
        strict_week_gate=True,
    )
    assert len(mod3_36["baskets"]) == 36
    html_36 = render_us_weekly_html(_minimal_us_weekly_payload(mod3_36, l2_covered=30))
    assert "30 个核心覆盖桶" in html_36
    assert "核心 29 桶" in html_36
    assert "原 7 基准" in html_36
    assert "全部 36 组" in html_36
    assert "36 组双轨行动分级" in html_36
    assert "36 组无重点告警信号" in html_36
    assert "未纳入周度27组" not in html_36
    assert "未纳入周度拥挤度覆盖" in html_36

    # 36-basket fallback without series_2y.json builds dynamic partition labels
    mod3_36_noser = collect_crowding_como_weekly(
        crowding_summary=summary_36,
        crowding_series=None,
        expected_week_end="2026-12-11",
        strict_week_gate=True,
    )
    assert mod3_36_noser["partitions"][0]["label"] == "核心 29 桶（季度准入·9 只起单股封顶 12%，不足 9 只等权）"
    assert mod3_36_noser["partitions"][1]["label"] == "原 7 基准（V2.2 原口径·不设准入）"

    # Legacy 27-basket cache without series_2y.json degrades with dynamic 20/7/27 counts
    summary_27 = _build_crowding_summary_n("2026-12-11", LIVE_CORE_IDS[:20], bench_7)
    mod3_27_noser = collect_crowding_como_weekly(
        crowding_summary=summary_27,
        crowding_series=None,
        expected_week_end="2026-12-11",
        strict_week_gate=True,
    )
    assert mod3_27_noser["charts_available"] is False
    assert mod3_27_noser["partitions"][0]["label"] == "核心 20 桶（季度准入·9 只起单股封顶 12%，不足 9 只等权）"
    assert mod3_27_noser["partitions"][1]["label"] == "原 7 基准（V2.2 原口径·不设准入）"
    html_27 = render_us_weekly_html(_minimal_us_weekly_payload(mod3_27_noser, l2_covered=22))
    assert "22 个核心覆盖桶" in html_27
    assert "核心 20 桶" in html_27
    assert "原 7 基准" in html_27
    assert "全部 27 组" in html_27
    assert "27 组双轨行动分级" in html_27
    assert "已降级仅展示 27 组双轨看板表" in html_27
    assert "27 组无重点告警信号" in html_27


def test_us_weekly_hyperscale_ai_cloud_prefers_exact_over_alias(tmp_path):
    from terminal.unified_weekly.collector import collect_theme_bubbles_weekly

    db = tmp_path / "market.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE theme_baskets (
            basket_id TEXT PRIMARY KEY, label_zh TEXT, tier TEXT, parent_l1_id TEXT,
            sort_order INT, is_active INT
        );
        CREATE TABLE stock_themes (
            symbol TEXT PRIMARY KEY, l2_id TEXT, asset_kind TEXT, in_us_basket_calc INT
        );
        CREATE TABLE stock_cross_themes (symbol TEXT, theme_id TEXT, role TEXT);
        CREATE TABLE daily_price (
            symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL
        );
        CREATE TABLE fmp_stock_splits (
            symbol TEXT, date TEXT, numerator REAL, denominator REAL, split_type TEXT, source TEXT, fetched_at TEXT
        );
        INSERT INTO theme_baskets VALUES
            ('l1_cloud', '云计算', 'l1', NULL, 1, 1),
            ('hyperscale_ai_cloud', '超大规模云厂', 'l2', 'l1_cloud', 1, 1);
        INSERT INTO stock_themes VALUES ('MSFT', 'hyperscale_ai_cloud', 'us_equity', 1);
        INSERT INTO daily_price VALUES
            ('SPY', '2026-12-04', 500, 502, 499, 500, 1000000),
            ('SPY', '2026-12-11', 505, 507, 504, 505, 1000000),
            ('MSFT', '2026-12-04', 400, 405, 398, 400, 500000),
            ('MSFT', '2026-12-11', 410, 415, 408, 412, 600000);
        """
    )
    conn.commit()
    conn.close()

    # Both exact and alias present -> exact hyperscale_ai_cloud wins
    both = collect_theme_bubbles_weekly(
        db,
        crowding_summary={
            "as_of": "2026-12-11",
            "baskets": {
                "hyperscale_ai_cloud": {"crowding": 7.7, "s_como": 6.6, "state_code": "ELEVATED", "crowd_4d_hi": 7.1},
                "HYPERSCALERS": {"crowding": 2.2, "s_como": 1.1, "state_code": "NORMAL", "crowd_4d_hi": 2.0},
            },
        },
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=["2026-12-11"],
    )
    row_both = next(b for b in both["l2"] if b["basket_id"] == "hyperscale_ai_cloud")
    assert row_both["crowd_covered"] is True
    assert row_both["crowding"] == 7.7
    assert row_both["s_como"] == 6.6

    # Only alias present -> falls back to HYPERSCALERS
    alias_only = collect_theme_bubbles_weekly(
        db,
        crowding_summary={
            "as_of": "2026-12-11",
            "baskets": {
                "HYPERSCALERS": {"crowding": 2.2, "s_como": 1.1, "state_code": "NORMAL", "crowd_4d_hi": 2.0},
            },
        },
        prev_week_end="2026-12-04",
        week_end="2026-12-11",
        week_dates=["2026-12-11"],
    )
    row_alias = next(b for b in alias_only["l2"] if b["basket_id"] == "hyperscale_ai_cloud")
    assert row_alias["crowd_covered"] is True
    assert row_alias["crowding"] == 2.2
    assert row_alias["s_como"] == 1.1
