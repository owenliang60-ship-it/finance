"""Unit and security/privacy tests for ``terminal/unified_morning`` (OWE-53 Phase 3)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from terminal.unified_morning.collector import (
    collect_crypto_breadth,
    collect_theme_bubbles,
    detect_unadjusted_split_gap,
    sanitize_semi_vol_public,
    sanitize_vol_env_public,
)
from terminal.unified_morning.renderer import render_unified_morning_html


def test_detect_unadjusted_split_gap_catches_soxx_like_drop_and_respects_window():
    dates = [f"2025-01-{i + 1:02d}" for i in range(10)]
    closes = [100.0, 102.0, 101.0, 513.86, 157.17, 160.0, 158.0, 161.0, 159.0, 162.0]
    flagged, detail = detect_unadjusted_split_gap(dates, closes, lookback_bars=20)
    assert flagged is True
    assert detail is not None
    assert detail["date"] == "2025-01-05"
    assert detail["ratio"] < 0.52

    # Same gap outside trailing lookback window must not flag
    flagged_short, _ = detect_unadjusted_split_gap(dates, closes, lookback_bars=4)
    assert flagged_short is False

    # Normal 12% move is not flagged
    normal = [100.0, 112.0, 105.0, 115.0]
    flagged_ok, _ = detect_unadjusted_split_gap(dates[:4], normal)
    assert flagged_ok is False


def test_sanitizers_strip_private_nav_and_dollar_amounts():
    semi_raw = {
        "data_source": "local_market_db",
        "effective_dates": {"daily_price_max": "2026-12-15"},
        "is_price_lagging": False,
        "portfolio_nav": {
            "estimated_nav": 9999999.99,
            "max_loss_2pct": 199999.99,
            "nav_source": "whole_port_net_total",
        },
        "symbols": {
            "SOXX": {
                "price_date": "2026-12-15",
                "close": 128.4,
                "ret_5d_pct": -1.95,
                "ret_20d_pct": -9.08,
                "iv_30d": 0.42,
                "hv20_clean": 0.35,
                "hv30_clean": 0.36,
                "iv_minus_hv_pp": 6.0,
                "iv_rank": 55,
                "iv_percentile": 60,
                "iv_status": "FRESH",
                "earnings": {"zone": "CLEAR"},
            }
        },
    }
    pub = sanitize_semi_vol_public(semi_raw)
    assert pub["available"] is True
    assert "portfolio_nav" not in pub
    assert "9999999" not in str(pub)
    assert pub["rows"][0]["iv_30d_pct"] == 42.0

    ve_raw = {
        "generated_at_sg": "2026-12-16 08:05 +08",
        "active_holdings": {
            "status": "ok",
            "items": [{"ticker": "NVDA", "market": "US", "category": "Active", "secret_usd": 123456}],
        },
    }
    ve_pub = sanitize_vol_env_public(ve_raw)
    assert "123456" not in str(ve_pub)
    assert ve_pub["active_holdings_meta"]["items"][0]["ticker"] == "NVDA"


def test_collect_theme_bubbles_supports_l2_cross_aliases_and_split_exclusion(tmp_path: Path):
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
        INSERT INTO theme_baskets VALUES
            ('l1_semi', '半导体', 'l1', NULL, 1, 1),
            ('memory_storage', '存储芯片', 'l2', 'l1_semi', 1, 1),
            ('cross_ai', 'AI算力全链', 'cross', NULL, 1, 1);
        INSERT INTO stock_themes VALUES
            ('MU', 'memory_storage', 'us_equity', 1),
            ('SPLITX', 'memory_storage', 'us_equity', 1);
        INSERT INTO stock_cross_themes VALUES ('MU', 'cross_ai', 'core');
        INSERT INTO daily_price VALUES
            ('SPY', '2026-12-14', 500, 505, 498, 500, 1000000),
            ('SPY', '2026-12-15', 501, 506, 499, 505, 1000000),
            ('MU', '2026-12-14', 100, 102, 99, 100, 500000),
            ('MU', '2026-12-15', 102, 106, 101, 105, 600000),
            ('SPLITX', '2026-12-14', 400, 405, 395, 400, 200000),
            ('SPLITX', '2026-12-15', 100, 102, 99, 100, 800000);
        """
    )
    conn.commit()
    conn.close()

    crowding = {
        "as_of": "2026-12-11",
        "baskets": {
            "MEMORY": {"crowding": 8.4, "s_como": 7.9, "state_code": "RED", "crowd_4d_hi": 8.1},
        },
    }
    res = collect_theme_bubbles(db, crowding_summary=crowding)
    assert res["as_of"] == "2026-12-15"
    assert res["l2_count"] == 1
    assert res["cross_count"] == 1
    mem = res["l2"][0]
    # SPLITX 400->100 must be excluded from bucket average return (only MU +5% counts!)
    assert mem["avg_ret_1d_pct"] == 5.0
    assert mem["split_suspect_count"] == 1
    assert mem["crowd_covered"] is True
    assert mem["crowd_source_key"] == "MEMORY"
    assert mem["crowding"] == 8.4
    assert mem["s_como"] == 7.9


def test_collect_crypto_breadth_alert_and_fail_closed():
    ok = collect_crypto_breadth({
        "status": "ok",
        "as_of": "2026-12-15",
        "current": {"valid_count": 500, "eligible_count": 510, "weak_count": 260, "weak_pct": 52.0, "strong_count": 5, "strong_pct": 1.0},
        "weak_percentile": 99.2,
        "strong_percentile": 12.0,
    })
    assert ok["available"] is True
    assert ok["weak_alert"] is True

    bad = collect_crypto_breadth({"status": "failed", "as_of": "2026-12-15"})
    assert bad["available"] is False


def test_render_unified_html_order_white_theme_zero_cdn_and_xss_safe():
    payload = {
        "as_of": "2026-12-15",
        "generated_at_utc": "2026-12-16T00:00:00Z",
        "module_1_themes": {
            "as_of": "2026-12-15",
            "prev_date": "2026-12-14",
            "crowding_as_of": "2026-12-11",
            "l2_count": 1,
            "cross_count": 1,
            "l2_crowding_covered": 1,
            "l2": [{
                "basket_id": "test_l2",
                "label_zh": "测试</script>主题",
                "tier": "l2",
                "parent_l1": "测试",
                "member_count": 1,
                "up_count": 1,
                "down_count": 0,
                "avg_ret_1d_pct": 2.5,
                "dv_weighted_ret_1d_pct": 2.5,
                "total_dv_usd": 5e9,
                "crowd_covered": True,
                "crowding": 8.1,
                "s_como": 7.2,
                "crowd_state": "RED",
                "crowd_state_label": "红灯",
                "members": [{"symbol": "NVDA", "close": 130.0, "ret_1d_pct": 2.5, "dv_usd": 5e9, "split_suspect": False}],
            }],
            "cross": [],
        },
        "module_2_prosperity": {"available": False, "reason": "test"},
        "module_3_macro": {
            "active_positions": [],
            "benchmarks": [],
            "volume_concentration": {"available": False, "reason": "test"},
            "crypto_breadth": {"available": False, "reason": "test"},
            "vol_env": {"available": False, "reason": "test"},
            "semi_vol": {"available": False, "reason": "test"},
        },
        "module_4_top100": {
            "as_of": "2026-12-15",
            "universe_size": 100,
            "clean_scanned": 95,
            "trend_triggered": [],
            "extremity_active": [],
            "split_flagged": [],
            "unready_short": [],
        },
    }
    doc = render_unified_morning_html(payload)
    # 4 modules appear in exact order
    i1, i2, i3, i4 = doc.index('id="mod1"'), doc.index('id="mod2"'), doc.index('id="mod3"'), doc.index('id="mod4"')
    assert i1 < i2 < i3 < i4
    # White paper-light theme, zero external CDN
    assert "#FAF9F6" in doc
    assert "https://" not in doc and "http://" not in doc
    # Safe JSON/HTML escaping against </script> injection
    assert "测试</script>主题" not in doc
    assert "\\u003c/script\\u003e" in doc
