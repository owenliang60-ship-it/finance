"""Unit, geometric-layout, WCAG contrast, and privacy tests for ``terminal/unified_morning``."""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path

from terminal.unified_morning.bubble_layout import (
    CROSS_SHORT_ZH,
    L2_SHORT_ZH,
    RET_COLOR_TIERS,
    contrast_ratio,
    layout_bubbles,
    layout_quadrant_labels,
    text_width_units,
)
from terminal.unified_morning.collector import (
    CROWDING_STATE_LABELS,
    collect_crypto_breadth,
    collect_prosperity_momentum,
    collect_theme_bubbles,
    detect_unadjusted_split_gap,
    sanitize_semi_vol_public,
    sanitize_vol_env_public,
)
from terminal.unified_morning.renderer import render_unified_morning_html


def test_wcag_contrast_and_short_label_invariants():
    # Every return palette tier must satisfy WCAG AA (>= 4.5)
    for _thresh, fill, ink in RET_COLOR_TIERS:
        ratio = contrast_ratio(fill, ink)
        assert ratio >= 4.5, f"Contrast failed for {fill}/{ink}: {ratio:.2f}"

    # All 62 L2 short names: unique & width <= 4.0 CJK units
    assert len(L2_SHORT_ZH) == 62
    assert len(set(L2_SHORT_ZH.values())) == 62
    for bid, s in L2_SHORT_ZH.items():
        assert text_width_units(s) <= 4.05, f"{bid} short label '{s}' exceeds 4.0 width"

    # All 12 cross short names unique
    assert len(CROSS_SHORT_ZH) == 12
    assert len(set(CROSS_SHORT_ZH.values())) == 12

    # All 6 crowding states from bt_run.py mapped to Chinese
    for code in ("CROWDED", "WARM", "NEUTRAL", "LOW_MILD", "COLD", "PULLBACK_HIGHVOL"):
        assert code in CROWDING_STATE_LABELS


def test_bubble_layout_zero_overlap_and_bounds_on_62_buckets():
    items = []
    for idx, (bid, sname) in enumerate(L2_SHORT_ZH.items()):
        items.append({
            "basket_id": bid,
            "label_zh": sname,
            "total_dv_usd": 1e9 * (1.0 + (idx % 12) * 4.5),
            "avg_ret_1d_pct": -3.5 + (idx / 61.0) * 6.5,
        })

    for width, aspect, bias, gamma in (
        (1200.0, 2.0, 0.20, 0.35),
        (390.0, 0.52, 0.15, 0.22),
    ):
        res = layout_bubbles(items, width=width, aspect=aspect, bias=bias, gamma=gamma, min_gap=2.0)
        nodes = res["nodes"]
        assert len(nodes) == 62
        assert res["min_gap_actual"] >= 1.95
        # Verify every pair clearance and canvas bounds independently
        for i, a in enumerate(nodes):
            assert a["x"] - a["r"] >= -0.6
            assert a["x"] + a["r"] <= res["width"] + 0.6
            assert a["y"] - a["r"] >= -0.6
            assert a["y"] + a["r"] <= res["height"] + 0.6
            for j in range(i + 1, len(nodes)):
                b = nodes[j]
                gap = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) - a["r"] - b["r"]
                assert gap >= 1.95, f"Overlap between {a['basket_id']} and {b['basket_id']}: {gap:.3f}"


def test_quadrant_labels_have_zero_overlap_on_tight_cluster():
    # Reproduces the exact tight cluster around crowding 3.5..5.0 / CoMo 8.5..9.3
    pts = [
        {"basket_id": "a", "label": "黄金", "x": 215.0, "y": 58.0},
        {"basket_id": "b", "label": "金属矿业", "x": 213.0, "y": 72.0},
        {"basket_id": "c", "label": "油气巨头", "x": 230.0, "y": 62.0},
        {"basket_id": "d", "label": "页岩油气", "x": 244.0, "y": 66.0},
        {"basket_id": "e", "label": "光通信", "x": 255.0, "y": 55.0},
        {"basket_id": "f", "label": "住宅建材", "x": 284.0, "y": 58.0},
        {"basket_id": "g", "label": "区域银行", "x": 248.0, "y": 71.0},
        {"basket_id": "h", "label": "支付金科", "x": 248.0, "y": 32.0},
    ]
    placed = layout_quadrant_labels(pts, plot_left=44.0, plot_right=538.0, plot_top=28.0, plot_bottom=322.0)
    assert len(placed) == len(pts)
    boxes = [p["box"] for p in placed]
    for i in range(len(boxes)):
        b1 = boxes[i]
        assert b1[0] >= 44.0 and b1[2] <= 538.0 and b1[1] >= 28.0 and b1[3] <= 322.0
        for j in range(i + 1, len(boxes)):
            b2 = boxes[j]
            overlap = not (b1[2] <= b2[0] or b2[2] <= b1[0] or b1[3] <= b2[1] or b2[3] <= b1[1])
            assert not overlap, f"Quadrant label overlap between {placed[i]['label']} and {placed[j]['label']}"


def test_detect_unadjusted_split_gap_catches_soxx_like_drop_and_respects_window():
    dates = [f"2025-01-{i + 1:02d}" for i in range(10)]
    closes = [100.0, 102.0, 101.0, 513.86, 157.17, 160.0, 158.0, 161.0, 159.0, 162.0]
    flagged, detail = detect_unadjusted_split_gap(dates, closes, lookback_bars=20)
    assert flagged is True
    assert detail is not None
    assert detail["date"] == "2025-01-05"
    assert detail["ratio"] < 0.52

    flagged_short, _ = detect_unadjusted_split_gap(dates, closes, lookback_bars=4)
    assert flagged_short is False

    flagged_ok, _ = detect_unadjusted_split_gap(dates[:4], [100.0, 112.0, 105.0, 115.0])
    assert flagged_ok is False


def test_sanitizers_strip_private_nav_and_dollar_amounts():
    semi_raw = {
        "data_source": "local_market_db",
        "effective_dates": {"daily_price_max": "2026-12-15"},
        "is_price_lagging": False,
        "portfolio_nav": {"estimated_nav": 9999999.99, "max_loss_2pct": 199999.99},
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

    ve_raw = {
        "generated_at_sg": "2026-12-16 08:05 +08",
        "active_holdings": {
            "status": "ok",
            "items": [{"ticker": "NVDA", "market": "US", "category": "Active", "secret_usd": 123456}],
        },
    }
    ve_pub = sanitize_vol_env_public(ve_raw)
    assert "123456" not in str(ve_pub)


def test_collect_theme_bubbles_and_prosperity_three_part_intersection(tmp_path: Path):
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
            ('l1_financials', '金融', 'l1', NULL, 2, 1),
            ('memory_storage', '存储芯片', 'l2', 'l1_semi', 1, 1),
            ('payments_fintech', '支付清算', 'l2', 'l1_financials', 2, 1),
            ('cross_ai', 'AI算力全链', 'cross', NULL, 1, 1);
        INSERT INTO stock_themes VALUES
            ('APP', 'memory_storage', 'us_equity', 1),
            ('V', 'payments_fintech', 'us_equity', 1),
            ('SPLITX', 'memory_storage', 'us_equity', 1);
        INSERT INTO stock_cross_themes VALUES ('APP', 'cross_ai', 'core');
        INSERT INTO daily_price VALUES
            ('SPY', '2026-12-14', 500, 505, 498, 500, 1000000),
            ('SPY', '2026-12-15', 501, 506, 499, 505, 1000000),
            ('APP', '2026-12-14', 100, 102, 99, 100, 500000),
            ('APP', '2026-12-15', 102, 106, 101, 105, 600000),
            ('V', '2026-12-14', 300, 302, 298, 300, 400000),
            ('V', '2026-12-15', 299, 301, 295, 297, 450000),
            ('SPLITX', '2026-12-14', 400, 405, 395, 400, 200000),
            ('SPLITX', '2026-12-15', 100, 102, 99, 100, 800000);
        """
    )
    conn.commit()
    conn.close()

    crowding = {
        "as_of": "2026-12-11",
        "baskets": {
            "MEMORY": {"crowding": 8.4, "s_como": 7.9, "state_code": "CROWDED", "crowd_4d_hi": 8.1},
        },
    }
    res = collect_theme_bubbles(db, crowding_summary=crowding)
    mem = [b for b in res["l2"] if b["basket_id"] == "memory_storage"][0]
    assert mem["avg_ret_1d_pct"] == 5.0
    assert mem["split_suspect_count"] == 1
    assert mem["crowd_state_label"] == "拥挤红灯"

    # Module 2 three-part intersection: V in pool & within cut but UDV 0.95 < 1.0 -> filtered with reason
    pool_data = {
        "as_of": "2026-12-12",
        "members": [
            {"symbol": "APP", "rank": 1, "score": 95.0, "grade": "STRICT"},
            {"symbol": "V", "rank": 2, "score": 88.0, "grade": "STRICT"},
        ],
    }
    mom_data = {
        "as_of": "2026-12-12",
        "scoring": "mom2",
        "selection": {
            "cut": 5,
            "max_holdings": 10,
            "selected_picks": [{"symbol": "APP", "status": "new", "streak_weeks": 1, "rank": 1, "m2_ens": 90.0, "return": 0.40}],
            "exited_picks": [],
        },
        "boards": {
            "14w": {
                "scored": [
                    {"symbol": "APP", "rank": 1, "score": 90.0, "return": 0.40, "drawdown": 0.0, "udv": 1.34},
                    {"symbol": "V", "rank": 2, "score": 82.0, "return": 0.13, "drawdown": 0.02, "udv": 0.95},
                ]
            }
        },
    }
    m2 = collect_prosperity_momentum(db, pool_data=pool_data, momentum_data=mom_data)
    assert m2["available"] is True
    assert len(m2["pool_members"]) == 2
    assert m2["pool_members"][0]["l2_short"] == "存储"
    assert len(m2["momentum_board"]) == 2
    assert len(m2["raw_intersection"]) == 2
    v_row = [x for x in m2["raw_intersection"] if x["symbol"] == "V"][0]
    assert v_row["selected"] is False
    assert "UDV 0.95 < 1.0" in v_row["reject_reason"]
    assert v_row["l2_short"] == "支付金科"


def test_collect_crypto_breadth_alert_and_fail_closed():
    ok = collect_crypto_breadth({
        "status": "ok",
        "as_of": "2026-12-15",
        "current": {"valid_count": 500, "eligible_count": 510, "weak_count": 260, "weak_pct": 52.0, "strong_count": 5, "strong_pct": 1.0},
        "weak_percentile": 99.2,
        "strong_percentile": 12.0,
    })
    assert ok["available"] is True and ok["weak_alert"] is True
    assert collect_crypto_breadth({"status": "failed"})["available"] is False


def test_render_unified_html_order_white_theme_zero_cdn_and_xss_safe():
    payload = {
        "as_of": "2026-12-15",
        "generated_at_utc": "2026-12-16T00:00:00Z",
        "module_1_themes": {
            "as_of": "2026-12-15",
            "prev_date": "2026-12-14",
            "crowding_as_of": "2026-12-11",
            "l2_count": 1,
            "cross_count": 0,
            "l2_crowding_covered": 1,
            "l2": [{
                "basket_id": "memory_storage",
                "label_zh": "测试</script>主题",
                "short_zh": "存储",
                "tier": "l2",
                "parent_l1_id": "l1_semiconductor",
                "parent_l1": "半导体",
                "l1_color": "#7C3AED",
                "member_count": 1,
                "up_count": 1,
                "down_count": 0,
                "avg_ret_1d_pct": 2.5,
                "dv_weighted_ret_1d_pct": 2.5,
                "total_dv_usd": 5e9,
                "crowd_covered": True,
                "crowding": 8.1,
                "s_como": 7.2,
                "crowd_state": "CROWDED",
                "crowd_state_label": "拥挤红灯",
                "members": [{"symbol": "MU", "close": 130.0, "ret_1d_pct": 2.5, "dv_usd": 5e9, "split_suspect": False}],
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
    i1, i2, i3, i4 = doc.index('id="mod1"'), doc.index('id="mod2"'), doc.index('id="mod3"'), doc.index('id="mod4"')
    assert i1 < i2 < i3 < i4
    assert "#FAF9F6" in doc
    assert "https://" not in doc and "http://" not in doc
    assert "测试</script>主题" not in doc
    assert "\\u003c/script\\u003e" in doc
