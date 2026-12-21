"""Unit, geometric-layout, WCAG contrast, and privacy tests for ``terminal/unified_morning``."""

from __future__ import annotations

from datetime import date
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
    SplitTableContext,
    _compute_weekly_sma50,
    _extract_benchmark_chart_series,
    collect_crypto_breadth,
    collect_prosperity_momentum,
    collect_theme_bubbles,
    detect_unadjusted_split_gap,
    evaluate_active_position_stop,
    evaluate_ohlcv_tv_suite,
    sanitize_semi_vol_public,
    sanitize_vol_env_public,
)
from terminal.unified_morning.renderer import _render_top_alerts, render_unified_morning_html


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


def test_split_gap_plan_a_cross_checks_table_and_overnight_signature():
    split_ctx = SplitTableContext(
        available=True,
        synced_through="2026-12-12",
        records_by_symbol={
            "CTVA": [("2026-10-01", 1333.0, 200.0, "spin-off")],
        },
    )

    # 1. MRNA real biotech rally (2026-08-19: 62.96 -> O=116.02, H=176.66, L=114.46, C=174.38)
    #    Not in fmp_stock_splits + huge intraday rally -> MUST NOT be quarantined
    flagged_mrna, detail_mrna = detect_unadjusted_split_gap(
        ["2026-08-18", "2026-08-19", "2026-08-20"],
        [62.96, 174.38, 133.32],
        opens=[63.04, 116.02, 150.14],
        highs=[64.46, 176.66, 155.00],
        lows=[62.13, 114.46, 128.61],
        symbol="MRNA",
        split_ctx=split_ctx,
    )
    assert flagged_mrna is False
    assert detail_mrna is None

    # 2. CTVA real corporate action confirmed in fmp_stock_splits -> MUST be quarantined
    flagged_ctva, detail_ctva = detect_unadjusted_split_gap(
        ["2026-09-30", "2026-10-01", "2026-10-02"],
        [77.65, 12.57, 12.80],
        opens=[77.00, 14.44, 12.60],
        highs=[78.00, 14.44, 13.00],
        lows=[76.50, 11.84, 12.40],
        symbol="CTVA",
        split_ctx=split_ctx,
    )
    assert flagged_ctva is True
    assert detail_ctva is not None
    assert "fmp_stock_splits" in detail_ctva["reason"]

    # 3. SOXX-like unadjusted 3:1 ETF split missing from fmp_stock_splits inside synced window
    #    Clean overnight 1/3 open jump + calm intraday -> MUST still be quarantined (fail-closed)
    flagged_soxx, detail_soxx = detect_unadjusted_split_gap(
        ["2026-10-29", "2026-10-30", "2026-10-31"],
        [513.86, 157.17, 160.00],
        opens=[510.00, 171.00, 158.00],
        highs=[516.00, 173.00, 162.00],
        lows=[508.00, 156.00, 157.00],
        symbol="SOXX",
        split_ctx=split_ctx,
    )
    assert flagged_soxx is True
    assert detail_soxx is not None
    assert "3:1" in detail_soxx["reason"]

    # 4. Unsynced window (> 2026-12-12) brand-new unadjusted split (e.g. unusual 5:2 -> 0.40x)
    #    Overnight jump + calm intraday -> MUST be quarantined fail-closed
    flagged_new_sp, _ = detect_unadjusted_split_gap(
        ["2026-12-15", "2026-12-16"],
        [100.0, 40.5],
        opens=[99.5, 40.0],
        highs=[101.0, 41.0],
        lows=[99.0, 39.2],
        symbol="NEWSP",
        split_ctx=split_ctx,
    )
    assert flagged_new_sp is True

    # 5. Unsynced window wild intraday surge (CABO-like: flat open, 2.7x intraday explosion)
    #    MUST NOT be quarantined
    flagged_cabo, _ = detect_unadjusted_split_gap(
        ["2026-12-14", "2026-12-15"],
        [1.47, 3.95],
        opens=[1.45, 1.55],
        highs=[1.50, 4.70],
        lows=[1.42, 1.52],
        symbol="CABO",
        split_ctx=split_ctx,
    )
    assert flagged_cabo is False

    # 6. Overnight gap >= 1.85x but wild intraday swing (>22% range) -> genuine event, MUST pass
    flagged_gap_wild, _ = detect_unadjusted_split_gap(
        ["2026-10-10", "2026-10-11"],
        [50.0, 105.0],
        opens=[49.5, 100.0],
        highs=[51.0, 128.0],
        lows=[49.0, 95.0],
        symbol="BIOX",
        split_ctx=split_ctx,
    )
    assert flagged_gap_wild is False

    # 7. Malformed low=0.0 on a real 2:1 mechanical split MUST NOT bypass intraday range check
    flagged_bad_low, _ = detect_unadjusted_split_gap(
        ["2026-10-10", "2026-10-11"],
        [100.0, 50.0],
        opens=[99.0, 50.0],
        highs=[101.0, 52.0],
        lows=[98.0, 0.0],
        symbol="BADLOW",
        split_ctx=split_ctx,
    )
    assert flagged_bad_low is True

    # 8. Future split event date in fmp_stock_splits MUST NOT push synced_through into future
    mem_conn = sqlite3.connect(":memory:")
    mem_conn.execute(
        "CREATE TABLE fmp_stock_splits (symbol TEXT, date TEXT, numerator REAL, denominator REAL, split_type TEXT, source TEXT, fetched_at TEXT)"
    )
    mem_conn.execute(
        "INSERT INTO fmp_stock_splits VALUES ('OTHER', '2027-02-01', 2.0, 1.0, 'stock-split', 'fmp', '2026-12-12T04:00:00Z')"
    )
    from terminal.unified_morning.collector import load_split_table_context
    loaded_ctx = load_split_table_context(mem_conn)
    mem_conn.close()
    assert loaded_ctx.synced_through == "2026-12-12"
    flagged_future_guard, _ = detect_unadjusted_split_gap(
        ["2026-12-15", "2026-12-16"],
        [100.0, 40.5],
        opens=[99.5, 40.0],
        highs=[101.0, 41.0],
        lows=[99.0, 39.2],
        symbol="NEWSP",
        split_ctx=loaded_ctx,
    )
    assert flagged_future_guard is True


def test_theme_bubbles_preserves_genuine_rally_while_filtering_unadjusted_split(tmp_path: Path):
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
        CREATE TABLE fmp_stock_splits (
            symbol TEXT, date TEXT, numerator REAL, denominator REAL, split_type TEXT, source TEXT, fetched_at TEXT
        );
        CREATE TABLE daily_price (
            symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL
        );
        INSERT INTO theme_baskets VALUES
            ('l1_bio', '生物医药', 'l1', NULL, 1, 1),
            ('biotech', '创新生物科技', 'l2', 'l1_bio', 1, 1);
        INSERT INTO stock_themes VALUES
            ('MRNA', 'biotech', 'us_equity', 1),
            ('SPLITX', 'biotech', 'us_equity', 1);
        INSERT INTO fmp_stock_splits VALUES
            ('SPLITX', '2026-12-15', 4.0, 1.0, 'stock-split', 'fmp', '2026-12-16T00:00:00Z');
        INSERT INTO daily_price VALUES
            ('SPY', '2026-12-14', 500, 505, 498, 500, 1000000),
            ('SPY', '2026-12-15', 501, 506, 499, 505, 1000000),
            ('MRNA', '2026-12-14', 63.0, 64.5, 62.1, 62.96, 4000000),
            ('MRNA', '2026-12-15', 116.02, 176.66, 114.46, 174.38, 199000000),
            ('SPLITX', '2026-12-14', 400, 405, 395, 400, 200000),
            ('SPLITX', '2026-12-15', 100, 102, 99, 100, 800000);
        """
    )
    conn.commit()
    conn.close()

    res = collect_theme_bubbles(db)
    bio = [b for b in res["l2"] if b["basket_id"] == "biotech"][0]
    assert bio["split_suspect_count"] == 1
    mrna_row = [m for m in bio["members"] if m["symbol"] == "MRNA"][0]
    split_row = [m for m in bio["members"] if m["symbol"] == "SPLITX"][0]
    assert mrna_row["split_suspect"] is False
    assert mrna_row["ret_1d_pct"] > 170.0
    assert split_row["split_suspect"] is True
    assert split_row["ret_1d_pct"] is None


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
            },
            "NVDA": {
                "price_date": "2026-12-15",
                "close": 140.2,
                "ret_5d_pct": 1.2,
                "ret_20d_pct": 5.4,
                "iv_30d": 0.51,
                "hv20_clean": 0.44,
                "hv30_clean": 0.45,
                "iv_minus_hv_pp": 6.0,
                "iv_rank": 62,
                "iv_percentile": 68,
                "iv_freshness": {"status": "FRESH", "age_days": 0},
                "earnings": {"zone": "CLEAR"},
            },
            "AMD": {
                "price_date": "2026-12-15",
                "close": 122.0,
                "iv_30d": 0.48,
                "iv_freshness": {"status": "STALE", "age_days": 5},
                "iv_status": "FRESH",
                "earnings": {"zone": "APPROACHING"},
            },
        },
    }
    pub = sanitize_semi_vol_public(semi_raw)
    assert pub["available"] is True
    assert "portfolio_nav" not in pub
    assert "9999999" not in str(pub)
    by_sym = {r["symbol"]: r for r in pub["rows"]}
    # Nested iv_freshness.status takes precedence; top-level iv_status remains backward-compatible
    assert by_sym["SOXX"]["iv_status"] == "FRESH"
    assert by_sym["NVDA"]["iv_status"] == "FRESH"
    assert by_sym["AMD"]["iv_status"] == "STALE"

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


def _make_summary(
    *,
    bar_date: str = "2026-12-17",
    st_ready: bool = True,
    cow_ready: bool = True,
    st_dir: str | None = "做多",
    cow_dir: str | None = "做多",
    st_val: float | None = 128.57,
    cow_lower: float | None = 132.98,
    trend_events: list[str] | None = None,
) -> dict:
    return {
        "bar_date": bar_date,
        "st_ready": st_ready,
        "cow_ready": cow_ready,
        "st_dir": st_dir,
        "cow_dir": cow_dir,
        "st_val": st_val,
        "cow_lower": cow_lower,
        "trend_events": trend_events if trend_events is not None else [],
    }


def test_active_position_stop_distinguishes_new_break_vs_stale_and_unready():
    now_sg = date(2026, 12, 18)

    # 1. Both bullish -> hold 100%, no trigger
    r_hold = evaluate_active_position_stop(_make_summary(st_dir="做多", cow_dir="做多"), now_sg_date=now_sg)
    assert r_hold["stop_state"] == "hold_100"
    assert r_hold["stop_action"] == "✅ 正常持有 (100%)"
    assert r_hold["stop_is_new_trigger"] is False

    # 2. Stale single bear (exact SOXX 2026-12-17 case: ST bull, Cow bear, events=[])
    r_stale_half = evaluate_active_position_stop(
        _make_summary(st_dir="做多", cow_dir="做空", trend_events=[]),
        now_sg_date=now_sg,
    )
    assert r_stale_half["stop_state"] == "hold_50_stale"
    assert r_stale_half["stop_action"] == "⚠️ 留半仓 (50%)"
    assert r_stale_half["stop_is_new_trigger"] is False
    assert "存量" in r_stale_half["stop_note"]
    assert "128.57" in r_stale_half["stop_note"]

    # 3. Newly broken ST while Cow is bullish -> cut half new trigger
    r_new_st = evaluate_active_position_stop(
        _make_summary(st_dir="做空", cow_dir="做多", trend_events=["ST翻空"]),
        now_sg_date=now_sg,
    )
    assert r_new_st["stop_state"] == "cut_half_new"
    assert r_new_st["stop_action"] == "🚨 清一半 (50%)"
    assert r_new_st["stop_is_new_trigger"] is True
    assert "ST 翻空" in r_new_st["stop_note"]

    # 4. Newly broken Cow while ST is bullish -> cut half new trigger
    r_new_cow = evaluate_active_position_stop(
        _make_summary(st_dir="做多", cow_dir="做空", trend_events=["奶牛翻空"]),
        now_sg_date=now_sg,
    )
    assert r_new_cow["stop_state"] == "cut_half_new"
    assert r_new_cow["stop_action"] == "🚨 清一半 (50%)"
    assert r_new_cow["stop_is_new_trigger"] is True
    assert "奶牛翻空" in r_new_cow["stop_note"]

    # 5. Previously Cow bear, today ST flips bear -> exit all new trigger
    r_new_double = evaluate_active_position_stop(
        _make_summary(st_dir="做空", cow_dir="做空", trend_events=["ST翻空", "双空共振触发"]),
        now_sg_date=now_sg,
    )
    assert r_new_double["stop_state"] == "exit_all_new"
    assert r_new_double["stop_action"] == "🚨 双破全清 (0%)"
    assert r_new_double["stop_is_new_trigger"] is True

    # 6. Stale double bear -> warn stale, NOT new trigger
    r_stale_double = evaluate_active_position_stop(
        _make_summary(st_dir="做空", cow_dir="做空", trend_events=[]),
        now_sg_date=now_sg,
    )
    assert r_stale_double["stop_state"] == "exit_all_stale"
    assert r_stale_double["stop_action"] == "⚠️ 存量双破未清 (0%)"
    assert r_stale_double["stop_is_new_trigger"] is False

    # 7. Cow pending ("待确认") + ST bull -> hold 50% stale, no alert
    r_pending_bull = evaluate_active_position_stop(
        _make_summary(st_dir="做多", cow_dir="待确认", trend_events=[]),
        now_sg_date=now_sg,
    )
    assert r_pending_bull["stop_state"] == "hold_50_stale"
    assert r_pending_bull["stop_action"] == "⚠️ 留半仓 (50%)"
    assert r_pending_bull["stop_is_new_trigger"] is False
    assert "待确认" in r_pending_bull["stop_note"]

    # 8. Cow pending ("待确认") + ST newly bear -> exit all new trigger
    r_pending_new_bear = evaluate_active_position_stop(
        _make_summary(st_dir="做空", cow_dir="待确认", trend_events=["ST翻空"]),
        now_sg_date=now_sg,
    )
    assert r_pending_new_bear["stop_state"] == "exit_all_new"
    assert r_pending_new_bear["stop_action"] == "🚨 双破全清 (0%)"
    assert r_pending_new_bear["stop_is_new_trigger"] is True

    # 9. Cow pending ("待确认") + ST stale bear -> exit all stale, no alert
    r_pending_stale_bear = evaluate_active_position_stop(
        _make_summary(st_dir="做空", cow_dir="待确认", trend_events=[]),
        now_sg_date=now_sg,
    )
    assert r_pending_stale_bear["stop_state"] == "exit_all_stale"
    assert r_pending_stale_bear["stop_action"] == "⚠️ 存量未清 (0%)"
    assert r_pending_stale_bear["stop_is_new_trigger"] is False

    # 10. Holiday / closed-day stale bar_date suppresses repeat alert even if events has ST翻空
    r_holiday = evaluate_active_position_stop(
        _make_summary(bar_date="2026-12-15", st_dir="做空", cow_dir="做多", trend_events=["ST翻空"]),
        now_sg_date=now_sg,
    )
    assert r_holiday["stop_state"] == "hold_50_stale"
    assert r_holiday["stop_is_new_trigger"] is False

    # 11. Unready indicator must fail-closed (never normal hold)
    r_unready = evaluate_active_position_stop(
        _make_summary(st_ready=False, st_dir=None, cow_dir="做多"),
        now_sg_date=now_sg,
    )
    assert r_unready["stop_state"] == "unready"
    assert r_unready["stop_action"] == "⚠️ 指标未就绪"
    assert r_unready["stop_is_new_trigger"] is False


def test_renderer_top_alerts_only_fire_on_new_stop_trigger():
    # Stale single-bear (SOXX) must NOT produce top alert banner
    payload_stale = {
        "module_3_macro": {
            "active_positions": [{
                "ticker": "SOXX",
                "close": 148.78,
                "stop_action": "⚠️ 留半仓 (50%)",
                "stop_state": "hold_50_stale",
                "stop_is_new_trigger": False,
                "stop_note": "单轨已破（存量），剩余 50% 由ST 止损 128.57守护",
                "summary": {"st_dir": "做多", "cow_dir": "做空"},
            }],
            "crypto_breadth": {"available": True, "weak_alert": False, "weak_pct": 1.18},
        }
    }
    assert _render_top_alerts(payload_stale) == ""

    # New trigger MUST produce top alert banner
    payload_new = {
        "module_3_macro": {
            "active_positions": [{
                "ticker": "SOXX",
                "close": 125.0,
                "stop_action": "🚨 清一半 (50%)",
                "stop_state": "cut_half_new",
                "stop_is_new_trigger": True,
                "stop_note": "当日 ST 翻空，剩余 50% 由奶牛下沿 132.98 守护",
                "summary": {"st_dir": "做空", "cow_dir": "做多"},
            }],
            "crypto_breadth": {"available": True, "weak_alert": False, "weak_pct": 1.18},
        }
    }
    banner = _render_top_alerts(payload_new)
    assert "alert-banner" in banner
    assert "SOXX" in banner
    assert "🚨 清一半 (50%)" in banner
    assert "当日 ST 翻空" in banner

    # Explicit stop_is_new_trigger=False must override keyword in stop_action
    payload_override = {
        "module_3_macro": {
            "active_positions": [{
                "ticker": "SOXX",
                "close": 148.78,
                "stop_action": "⚠️ 清一半",
                "stop_is_new_trigger": False,
                "summary": {"st_dir": "做多", "cow_dir": "做空"},
            }],
        }
    }
    assert _render_top_alerts(payload_override) == ""

    # Legacy payload without stop_is_new_trigger falls back to stop_action check
    payload_legacy = {
        "module_3_macro": {
            "active_positions": [{
                "ticker": "NVDA",
                "close": 120.0,
                "stop_action": "🚨 双破全清",
                "summary": {"st_dir": "做空", "cow_dir": "做空"},
            }],
        }
    }
    assert "NVDA" in _render_top_alerts(payload_legacy)

    # Unavailable holding renders neutral badge (never misleading green b-bull)
    from terminal.unified_morning.renderer import _render_module_3
    m3_html = _render_module_3({
        "active_positions": [{
            "ticker": "000660",
            "market": "KR",
            "category": "Fundamental",
            "status": "unavailable",
            "reason": "TradingView 缺失",
        }],
        "benchmarks": [],
        "volume_concentration": {"available": False, "reason": "test"},
        "crypto_breadth": {"available": False, "reason": "test"},
        "vol_env": {"available": False, "reason": "test"},
        "semi_vol": {"available": False, "reason": "test"},
    }, ai_overlay=None)
    assert "b-neutral" in m3_html
    assert "数据不可用" in m3_html
    assert "b-bull" not in m3_html
    assert "<td>— (—)</td>" in m3_html


def test_renderer_spy_mode_uses_dv_weighted_excess():
    import json
    import pytest
    import re
    import shutil
    import subprocess
    from terminal.unified_morning.renderer import render_unified_morning_html

    payload = {
        "as_of": "2026-12-15",
        "prev_date": "2026-12-14",
        "generated_at_utc": "2026-12-16T00:00:00Z",
        "module_1_themes": {
            "as_of": "2026-12-15",
            "prev_date": "2026-12-14",
            "crowding_as_of": "2026-12-11",
            "l2_count": 1,
            "cross_count": 0,
            "l2_crowding_covered": 0,
            "l2": [{
                "basket_id": "memory_storage",
                "label_zh": "存储",
                "short_zh": "存储",
                "tier": "l2",
                "parent_l1_id": "l1_semiconductor",
                "parent_l1": "半导体",
                "l1_color": "#7C3AED",
                "member_count": 2,
                "up_count": 2,
                "down_count": 0,
                "avg_ret_1d_pct": 1.0,
                "dv_weighted_ret_1d_pct": 3.5,
                "total_dv_usd": 5e9,
                "crowd_covered": False,
                "members": [],
            }],
            "cross": [],
        },
        "module_2_prosperity": {"available": False, "reason": "test"},
        "module_3_macro": {
            "active_positions": [],
            "benchmarks": [{"symbol": "SPY", "status": "ok", "ret_1d_pct": 0.5}],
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
    fn_match = re.search(r"function getBucketPct\(b\)\s*\{[\s\S]*?\n\}", doc)
    assert fn_match is not None
    fn_src = fn_match.group(0)
    assert "b.dv_weighted_ret_1d_pct - spy" in fn_src
    assert "b.avg_ret_1d_pct - spy" not in fn_src

    node_bin = shutil.which("node")
    if node_bin:
        data_match = re.search(r"const BUBBLE_DATA = (\{.*?\});", doc)
        assert data_match is not None
        js = (
            f"const BUBBLE_DATA = {data_match.group(1)};\n"
            "let currentColorMode = 'eq';\n"
            f"{fn_src}\n"
            "const b = BUBBLE_DATA.l2[0];\n"
            "const res = {};\n"
            "currentColorMode = 'eq'; res.eq = getBucketPct(b);\n"
            "currentColorMode = 'dv'; res.dv = getBucketPct(b);\n"
            "currentColorMode = 'spy'; res.spy = getBucketPct(b);\n"
            "BUBBLE_DATA.spy_ret_1d_pct = null; res.spy_null = getBucketPct(b);\n"
            "res.dv_null = getBucketPct({ avg_ret_1d_pct: 1.0, dv_weighted_ret_1d_pct: null });\n"
            "console.log(JSON.stringify(res));\n"
        )
        proc = subprocess.run([node_bin, "-e", js], capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout)
        assert out["eq"] == pytest.approx(1.0)
        assert out["dv"] == pytest.approx(3.5)
        assert out["spy"] == pytest.approx(3.0)
        assert out["spy_null"] == pytest.approx(3.5)
        assert out["dv_null"] is None


def test_benchmark_chart_series_export_length_ema20_wsma50_and_events():
    from datetime import timedelta
    import numpy as np
    from src.indicators.tv_suite import _pine_ema

    # 1. _compute_weekly_sma50: <50 ISO weeks -> None; >=50 ISO weeks -> mean of last 50 weekly closes
    start_d = date(2025, 1, 6)  # Monday
    short_dates = []
    short_closes = []
    for w in range(49):
        for dow in range(5):
            short_dates.append((start_d + timedelta(days=w * 7 + dow)).isoformat())
            short_closes.append(100.0 + w)
    assert _compute_weekly_sma50(short_dates, short_closes) is None

    # 60 trading weeks (300 weekday bars) -> last 50 weeks are w=10..59, weekly close = 100 + w + 0.4
    long_dates = []
    long_ts = []
    long_opens = []
    long_highs = []
    long_lows = []
    long_closes = []
    long_vols = []
    for w in range(60):
        for dow in range(5):
            d = start_d + timedelta(days=w * 7 + dow)
            c = 100.0 + w + dow * 0.1
            long_dates.append(d.isoformat())
            long_ts.append(float((d - date(1970, 1, 1)).days * 86400))
            long_opens.append(c - 0.5)
            long_highs.append(c + 1.0)
            long_lows.append(c - 1.2)
            long_closes.append(c)
            long_vols.append(1_000_000.0 + (dow * 50_000.0))

    expected_w_sma50 = round(sum(100.0 + w + 0.4 for w in range(10, 60)) / 50.0, 2)
    assert _compute_weekly_sma50(long_dates, long_closes) == expected_w_sma50

    # 2. evaluate_ohlcv_tv_suite with chart_bars=0 (default) must NOT export chart_series
    res_no_chart = evaluate_ohlcv_tv_suite(
        "QQQ",
        market="equity",
        dates=long_dates,
        timestamps_sec=long_ts,
        opens=long_opens,
        highs=long_highs,
        lows=long_lows,
        closes=long_closes,
        volumes=long_vols,
        source="tradingview",
    )
    assert res_no_chart["status"] == "ok"
    assert "chart_series" not in res_no_chart
    assert "ema20" not in res_no_chart["summary"]
    assert "w_sma50" not in res_no_chart["summary"]

    # 3. evaluate_ohlcv_tv_suite with chart_bars=75 exports 75-bar series + syncs summary ema20/w_sma50
    res_with_chart = evaluate_ohlcv_tv_suite(
        "QQQ",
        market="equity",
        dates=long_dates,
        timestamps_sec=long_ts,
        opens=long_opens,
        highs=long_highs,
        lows=long_lows,
        closes=long_closes,
        volumes=long_vols,
        source="tradingview",
        chart_bars=75,
    )
    assert res_with_chart["status"] == "ok"
    cs = res_with_chart["chart_series"]
    assert cs["bars"] == 75
    assert len(cs["dates"]) == 75
    assert len(cs["o"]) == 75 and len(cs["c"]) == 75
    assert len(cs["st"]) == 75 and len(cs["st_dir"]) == 75
    assert len(cs["cow_u"]) == 75 and len(cs["cow_l"]) == 75
    assert len(cs["ema20"]) == 75 and len(cs["rvol"]) == 75
    expected_ema20_last = round(float(_pine_ema(np.asarray(long_closes, dtype=np.float64), 20)[-1]), 2)
    assert cs["ema20"][-1] == expected_ema20_last
    assert cs["w_sma50"] == expected_w_sma50
    assert res_with_chart["summary"]["ema20"] == expected_ema20_last
    assert res_with_chart["summary"]["w_sma50"] == expected_w_sma50

    # 4. Per-bar red_diamond first-in-30d classification (never inferred from last bar)
    n = 40
    d40 = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]
    px = [100.0 + i * 0.1 for i in range(n)]
    tr = {
        "st_val": np.full(n, 95.0),
        "st_dir": np.full(n, -1.0),
        "st_ready": np.ones(n, dtype=bool),
        "st_flip_long": np.zeros(n, dtype=bool),
        "st_flip_short": np.zeros(n, dtype=bool),
        "cow_upper": np.full(n, 105.0),
        "cow_lower": np.full(n, 95.0),
        "cow_ready": np.ones(n, dtype=bool),
        "cow_flip_long": np.zeros(n, dtype=bool),
        "cow_flip_short": np.zeros(n, dtype=bool),
        "mid_dir": np.full(n, -1, dtype=np.int64),
    }
    # Bull bar at idx=5, then red diamonds at idx=10 (true first) and idx=15 (subsequent),
    # then another bull bar at idx=20, then red diamond at idx=25 (new wave true first)
    tr["mid_dir"][5] = 1
    tr["mid_dir"][20] = 1
    tr["st_flip_long"][8] = True
    tr["cow_flip_short"][12] = True
    ex = {
        "panic_bottom": np.zeros(n, dtype=bool),
        "live": np.ones(n, dtype=bool),
    }
    ex["panic_bottom"][10] = True
    ex["panic_bottom"][15] = True
    ex["panic_bottom"][25] = True
    vr = {
        "rvol": np.full(n, 1.2),
        "ready": np.ones(n, dtype=bool),
        "spike_up": np.zeros(n, dtype=bool),
        "spike_down": np.zeros(n, dtype=bool),
    }
    vr["spike_up"][18] = True
    vr["spike_down"][22] = True

    series, _ema_last, _wsma = _extract_benchmark_chart_series(
        d40, px, [p + 2 for p in px], [p - 2 for p in px], px, tr, ex, vr, bars=35
    )
    # start = 40 - 35 = 5, so idx=10->rel 5, idx=15->rel 10, idx=25->rel 20
    reds = [e for e in series["events"] if e["kind"] == "red_diamond"]
    assert [(e["idx"], e["is_first_30d"]) for e in reds] == [
        (5, True),
        (10, False),
        (20, True),
    ]
    kinds = {e["kind"] for e in series["events"]}
    assert {"st_flip_long", "cow_flip_short", "red_diamond", "spike_up", "spike_down"} <= kinds


def test_render_d2_trend_svg_handles_outlier_wsma50_gaps_and_zero_url():
    from terminal.unified_morning.charts import (
        extract_symbol_tech_levels,
        render_d2_trend_svg,
    )

    n = 20
    dates = [f"2026-11-{i + 1:02d}" for i in range(n)]
    closes = [100.0 + i * 0.5 for i in range(n)]
    opens = [c - 0.3 for c in closes]
    highs = [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    # Deliberate None gaps in st, cow, ema20 and a far-outlier w_sma50 (e.g. BTC style +55%)
    st = [None, None] + [97.0 + i * 0.4 for i in range(2, 10)] + [None] + [102.0 + i * 0.4 for i in range(11, n)]
    st_dir = [None, None] + [-1] * 8 + [None] + [1] * (n - 11)
    cow_u = [None] * 4 + [104.0 + i * 0.4 for i in range(4, 12)] + [None] + [106.0 + i * 0.4 for i in range(13, n)]
    cow_l = [None] * 4 + [96.0 + i * 0.4 for i in range(4, 12)] + [None] + [98.0 + i * 0.4 for i in range(13, n)]
    ema20 = [None] * 5 + [99.0 + i * 0.45 for i in range(5, n)]
    rvol = [None] * 3 + [1.1] * (n - 3)

    bench = {
        "symbol": "BTC",
        "status": "ok",
        "close": closes[-1],
        "summary": {
            "st_val": st[-1],
            "cow_upper": cow_u[-1],
            "cow_lower": cow_l[-1],
            "w_sma50": 168.5,
        },
        "chart_series": {
            "bars": n,
            "dates": dates,
            "o": opens,
            "h": highs,
            "l": lows,
            "c": closes,
            "st": st,
            "st_dir": st_dir,
            "cow_u": cow_u,
            "cow_l": cow_l,
            "ema20": ema20,
            "rvol": rvol,
            "w_sma50": 168.5,
            "events": [
                {"idx": 5, "date": dates[5], "kind": "st_flip_long", "price": lows[5]},
                {"idx": 12, "date": dates[12], "kind": "red_diamond", "price": lows[12], "is_first_30d": True},
                {"idx": 14, "date": dates[14], "kind": "spike_up", "price": closes[14]},
            ],
        },
    }

    svg, js_data = render_d2_trend_svg(bench, chart_id="d2-btc")
    assert svg.startswith("<svg ")
    assert js_data is not None
    # Outlier w_sma50 (168.5 vs ~100-110 candles) must NOT stretch y_max above 130
    assert js_data["y_max"] < 130.0
    assert "50W SMA" in svg
    # Zero URL / zero xmlns / zero NaN / zero None attributes
    low_svg = svg.lower()
    assert "http://" not in low_svg
    assert "https://" not in low_svg
    assert "xmlns" not in low_svg
    assert "nan" not in low_svg
    assert "None" not in svg
    assert 'data-kind="d2"' in svg
    assert 'data-cid="d2-btc"' in svg
    assert "sd" not in js_data
    assert '<text x="398"' not in svg

    # Missing chart_series degrades cleanly
    empty_svg, empty_js = render_d2_trend_svg({"symbol": "QQQ", "status": "ok"}, chart_id="d2-qqq")
    assert empty_svg == ""
    assert empty_js is None

    # Tech levels extraction
    levels = extract_symbol_tech_levels("btc", [bench])
    lbls = [k for k, _ in levels]
    assert lbls == ["ST", "奶牛上", "奶牛下", "50W"]
    assert extract_symbol_tech_levels("UNKNOWN", [bench]) == []


def test_compute_strategy_payoff_vertical_collar_and_diagonal():
    from terminal.unified_morning.charts import compute_strategy_payoff, render_d4_payoff_svg

    # 1. Bull Call Spread (single expiry, defined risk/reward)
    bcs = compute_strategy_payoff(
        [
            {"kind": "call", "side": "long", "strike": 100.0, "dte": 30, "qty": 1},
            {"kind": "call", "side": "short", "strike": 110.0, "dte": 30, "qty": 1},
        ],
        spot=100.0,
        iv_30d_pct=35.0,
        iv_status="FRESH",
    )
    assert bcs is not None
    assert bcs["extrema_scope"] == "theoretical"
    assert bcs["max_profit_unbounded"] is False
    assert bcs["max_loss_unbounded"] is False
    assert bcs["option_net_debit"] > 0
    assert bcs["net_debit"] == bcs["option_net_debit"]
    # Max loss = -option_net_debit, Max profit = 1000 - option_net_debit
    assert abs(bcs["max_loss"] - (-bcs["option_net_debit"])) < 0.05
    assert abs(bcs["max_profit"] - (1000.0 - bcs["option_net_debit"])) < 0.05
    assert len(bcs["breakevens"]) == 1
    assert 100.0 < bcs["breakevens"][0] < 110.0

    # 2. Collar (100 shares stock + 1 long put + 1 short call) -> dual debit reporting + bounded risk/reward
    collar = compute_strategy_payoff(
        [
            {"kind": "stock", "side": "long", "qty": 100},
            {"kind": "put", "side": "long", "strike": 95.0, "dte": 30, "qty": 1},
            {"kind": "call", "side": "short", "strike": 110.0, "dte": 30, "qty": 1},
        ],
        spot=100.0,
        iv_30d_pct=30.0,
        iv_status="FRESH",
    )
    assert collar is not None
    assert collar["has_stock_leg"] is True
    assert collar["extrema_scope"] == "theoretical"
    assert collar["max_profit_unbounded"] is False
    assert collar["max_loss_unbounded"] is False
    # Net debit includes $10,000 stock purchase while option_net_debit is small
    assert abs((collar["net_debit"] - collar["option_net_debit"]) - 10000.0) < 0.05
    assert abs(collar["max_loss"] - (-500.0 - collar["option_net_debit"])) < 0.05
    assert abs(collar["max_profit"] - (1000.0 - collar["option_net_debit"])) < 0.05

    # 3. Short Put (single expiry): true theoretical max loss MUST be at S=0, NOT chart grid S_lo
    sp = compute_strategy_payoff(
        [{"kind": "put", "side": "short", "strike": 100.0, "dte": 30, "qty": 1}],
        spot=105.0,
        iv_30d_pct=30.0,
        iv_status="FRESH",
    )
    assert sp is not None
    assert sp["extrema_scope"] == "theoretical"
    assert sp["max_profit_unbounded"] is False
    assert sp["max_loss_unbounded"] is False
    # Option net debit is negative (credit received); at S=0 loss is -10000 + credit
    credit = -sp["option_net_debit"]
    assert credit > 0
    assert abs(sp["max_profit"] - credit) < 0.05
    assert abs(sp["max_loss"] - (-10000.0 + credit)) < 0.05
    # Verify chart grid min pnl is much smaller in magnitude than true S=0 max loss
    assert min(sp["pnls"]) > sp["max_loss"] + 3000.0

    # 4. Long Diagonal Call (multi-expiry): S=0 analytic limit never triggers log(0), far leg retains positive time value at near expiry
    diag = compute_strategy_payoff(
        [
            {"kind": "call", "side": "long", "strike": 95.0, "dte": 60, "qty": 1},
            {"kind": "call", "side": "short", "strike": 105.0, "dte": 20, "qty": 1},
        ],
        spot=100.0,
        iv_30d_pct=40.0,
        iv_status="FRESH",
    )
    assert diag is not None
    assert diag["is_multi_expiry"] is True
    assert diag["eval_dte"] == 20
    assert diag["extrema_scope"] == "theoretical"
    assert diag["max_profit"] > 0
    assert diag["max_loss"] < 0
    # At S=105 (near strike), far leg has 40 DTE left -> payoff > intrinsic spread width - debit
    idx_105 = min(range(len(diag["prices"])), key=lambda i: abs(diag["prices"][i] - 105.0))
    intrinsic_only_pnl = (105.0 - 95.0) * 100.0 - diag["option_net_debit"]
    assert diag["pnls"][idx_105] > intrinsic_only_pnl + 100.0

    # 5. Complex multi-expiry ratio spread (chart_range): must match plotted range, never S=0 or unbounded
    ratio_multi = compute_strategy_payoff(
        [
            {"kind": "put", "side": "short", "strike": 145.0, "dte": 30, "qty": 2},
            {"kind": "put", "side": "long", "strike": 145.0, "dte": 60, "qty": 1},
        ],
        spot=148.74,
        iv_30d_pct=47.8,
        iv_status="FRESH",
    )
    assert ratio_multi is not None
    assert ratio_multi["extrema_scope"] == "chart_range"
    assert ratio_multi["max_profit_unbounded"] is False
    assert ratio_multi["max_loss_unbounded"] is False
    assert ratio_multi["max_loss"] == round(min(ratio_multi["pnls"]), 2)
    assert ratio_multi["max_profit"] == round(max(ratio_multi["pnls"]), 2)
    assert ratio_multi["breakevens_in_chart"] == ratio_multi["breakevens"]

    # 6. Render payoff SVG with crowded tech levels: compact single-expiry nodes, anti-clip badge, zero URL/NaN
    svg, js_p = render_d4_payoff_svg(
        bcs,
        chart_id="d4-0",
        tech_levels=[("ST", 100.5), ("奶牛上", 101.2), ("奶牛下", 99.8), ("50W", 100.2)],
    )
    assert svg.startswith("<svg ")
    low_svg = svg.lower()
    assert "http://" not in low_svg
    assert "https://" not in low_svg
    assert "xmlns" not in low_svg
    assert "nan" not in low_svg
    assert "None" not in svg
    assert 'data-kind="d4"' in svg
    assert len(js_p["tech_legend"]) >= 1
    assert len(js_p["prices"]) <= 12
    assert 'text-anchor="end"' in svg
    assert "30D 到期理论" in svg

    # 7. Exact js_payoff value alignment on single-expiry Bull Call Spread (150/160) & Collar
    def _lin_interp(xs: list[float], ys: list[float], x: float) -> float:
        if x <= xs[0]:
            return ys[0]
        if x >= xs[-1]:
            return ys[-1]
        for j in range(len(xs) - 1):
            if xs[j] <= x <= xs[j + 1]:
                t = (x - xs[j]) / (xs[j + 1] - xs[j]) if xs[j + 1] > xs[j] else 0.0
                return ys[j] + t * (ys[j + 1] - ys[j])
        return ys[-1]

    soxx_bcs = compute_strategy_payoff(
        [
            {"kind": "call", "side": "long", "strike": 150.0, "dte": 30, "qty": 1},
            {"kind": "call", "side": "short", "strike": 160.0, "dte": 30, "qty": 1},
        ],
        spot=148.74,
        iv_30d_pct=47.8,
        iv_status="FRESH",
    )
    assert soxx_bcs is not None
    _s_svg, soxx_js = render_d4_payoff_svg(soxx_bcs, chart_id="d4-soxx-bcs")
    assert abs(_lin_interp(soxx_js["prices"], soxx_js["pnls"], 150.0) - soxx_bcs["max_loss"]) < 1.0
    assert abs(_lin_interp(soxx_js["prices"], soxx_js["pnls"], 160.0) - soxx_bcs["max_profit"]) < 1.0
    assert abs(_lin_interp(soxx_js["prices"], soxx_js["pnls"], 155.0) - (soxx_bcs["max_loss"] + 500.0)) < 1.0

    _c_svg, collar_js = render_d4_payoff_svg(collar, chart_id="d4-collar")
    assert abs(_lin_interp(collar_js["prices"], collar_js["pnls"], 110.0) - collar["max_profit"]) < 1.0
    assert abs(_lin_interp(collar_js["prices"], collar_js["pnls"], 95.0) - collar["max_loss"]) < 1.0


def test_compute_strategy_payoff_fail_closed_on_missing_or_invalid_inputs():
    from terminal.unified_morning.charts import compute_strategy_payoff

    valid_leg = [{"kind": "call", "side": "long", "strike": 100.0, "dte": 30}]
    # Non-FRESH iv_status must ALWAYS fail closed
    for bad_status in (None, "STALE", "MISSING", ""):
        assert compute_strategy_payoff(valid_leg, spot=100.0, iv_30d_pct=35.0, iv_status=bad_status) is None
    # Invalid spot / iv / legs
    assert compute_strategy_payoff([], spot=100.0, iv_30d_pct=35.0, iv_status="FRESH") is None
    assert compute_strategy_payoff([{"kind": "stock", "side": "long", "qty": 100}], spot=100.0, iv_30d_pct=35.0, iv_status="FRESH") is None
    assert compute_strategy_payoff(valid_leg, spot=None, iv_30d_pct=35.0, iv_status="FRESH") is None
    assert compute_strategy_payoff(valid_leg, spot=0.0, iv_30d_pct=35.0, iv_status="FRESH") is None
    for bad_iv in (None, 0.0, -5.0, 600.0, float("nan")):
        assert compute_strategy_payoff(valid_leg, spot=100.0, iv_30d_pct=bad_iv, iv_status="FRESH") is None
    assert compute_strategy_payoff([{"kind": "future", "side": "long", "strike": 100.0, "dte": 30}], spot=100.0, iv_30d_pct=35.0, iv_status="FRESH") is None
    assert compute_strategy_payoff([{"kind": "call", "side": "hold", "strike": 100.0, "dte": 30}], spot=100.0, iv_30d_pct=35.0, iv_status="FRESH") is None
    assert compute_strategy_payoff([{"kind": "call", "side": "long", "strike": 100.0, "dte": 0}], spot=100.0, iv_30d_pct=35.0, iv_status="FRESH") is None
    assert compute_strategy_payoff([{"kind": "call", "side": "long", "strike": -10.0, "dte": 30}], spot=100.0, iv_30d_pct=35.0, iv_status="FRESH") is None


def test_render_d2_d4_backward_compat_xss_zero_privacy_and_size_budget():
    from datetime import timedelta
    import re

    def _make_base_payload(benchmarks, semi_rows):
        return {
            "as_of": "2026-12-15",
            "generated_at_utc": "2026-12-16T00:00:00Z",
            "module_1_themes": {
                "as_of": "2026-12-15",
                "prev_date": "2026-12-14",
                "crowding_as_of": "2026-12-11",
                "l2_count": 0,
                "cross_count": 0,
                "l2_crowding_covered": 0,
                "l2": [],
                "cross": [],
            },
            "module_2_prosperity": {"available": False, "reason": "test"},
            "module_3_macro": {
                "active_positions": [],
                "benchmarks": benchmarks,
                "volume_concentration": {"available": False, "reason": "test"},
                "crypto_breadth": {"available": False, "reason": "test"},
                "vol_env": {"available": False, "reason": "test"},
                "semi_vol": {"available": bool(semi_rows), "rows": semi_rows},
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

    # 1. Legacy payload + legacy 3-string ai_overlay with XSS attempt
    legacy_payload = _make_base_payload([], [])
    legacy_ai = {
        "d2_commentary": {
            "verdict": "偏谨慎</script><img src=x onerror=alert(1)>\n维持底仓观察",
            "trader_readings": "奶牛：慢层中性\n余人：筹码偏松",
            "risk_note": "跌破 50W 减仓",
        },
        "d4_options": {
            "stance": "🟡 精选结构",
            "summary": "半导体验证期权思路",
            "ideas": [
                {"title": "SOXX 温和看多", "symbol": "SOXX", "thesis": "回调企稳", "structure": "Call Spread"},
            ],
            "avoid": "财报前裸卖 Put",
        },
    }
    legacy_doc = render_unified_morning_html(legacy_payload, ai_overlay=legacy_ai)
    assert "</script><img" not in legacy_doc
    assert "&lt;/script&gt;" in legacy_doc
    assert "偏谨慎" in legacy_doc
    assert "维持底仓观察" in legacy_doc
    assert "奶牛：慢层中性" in legacy_doc
    assert "未生成理论曲线" in legacy_doc

    # 2. Upgraded payload with 4 x 75-bar chart_series + structured D2 + 3 D4 ideas (2 FRESH + 1 STALE)
    start_d = date(2026, 9, 1)
    d75 = [(start_d + timedelta(days=i)).isoformat() for i in range(75)]
    bench_specs = [
        ("BTC", 92000.0, 71322.0),
        ("QQQ", 510.0, 495.0),
        ("SOXX", 220.0, 212.0),
        ("SPY", 600.0, 580.0),
    ]
    benchmarks_no_chart = []
    benchmarks_with_chart = []
    for sym, base_p, w50 in bench_specs:
        closes = [round(base_p * (0.94 + 0.0012 * i + 0.005 * math.sin(i * 0.3)), 2) for i in range(75)]
        opens = [round(c * 0.996, 2) for c in closes]
        highs = [round(c * 1.008, 2) for c in closes]
        lows = [round(c * 0.991, 2) for c in closes]
        st_vals = [round(c * 0.96, 2) for c in closes]
        cow_u = [round(c * 1.03, 2) for c in closes]
        cow_l = [round(c * 0.97, 2) for c in closes]
        ema20 = [round(c * 0.995, 2) for c in closes]
        base_item = {
            "symbol": sym,
            "market": "crypto" if sym == "BTC" else "equity",
            "status": "ok",
            "source": "tradingview",
            "close": closes[-1],
            "ret_1d_pct": 0.65,
            "summary": {
                "bar_date": d75[-1],
                "sync_state": "双多共振",
                "st_dir": "做多",
                "cow_dir": "做多",
                "st_val": st_vals[-1],
                "st_lower": st_vals[-1],
                "st_upper": round(closes[-1] * 1.04, 2),
                "cow_upper": cow_u[-1],
                "cow_lower": cow_l[-1],
                "ext_state_code": 0,
                "ext_state_label": "常态",
                "vol_rvol": 1.1,
                "vol_is_spike": False,
                "d_val": 0.4,
                "d_pct": 55.0,
                "z_sigma_signed": 0.3,
                "z_rank": 58.0,
                "ema20": ema20[-1],
                "w_sma50": w50,
            },
            "red_diamond": {"status": "none"},
        }
        benchmarks_no_chart.append(base_item)
        with_cs = dict(base_item)
        with_cs["chart_series"] = {
            "bars": 75,
            "dates": d75,
            "o": opens,
            "h": highs,
            "l": lows,
            "c": closes,
            "st": st_vals,
            "st_dir": [-1] * 75,
            "cow_u": cow_u,
            "cow_l": cow_l,
            "ema20": ema20,
            "rvol": [1.05] * 75,
            "w_sma50": w50,
            "events": [
                {"idx": 15, "date": d75[15], "kind": "st_flip_long", "price": lows[15]},
                {"idx": 45, "date": d75[45], "kind": "spike_up", "price": closes[45]},
            ],
        }
        benchmarks_with_chart.append(with_cs)

    semi_rows = [
        {"symbol": "SOXX", "close": 225.0, "ret_5d_pct": 1.2, "ret_20d_pct": 4.0, "iv_30d_pct": 34.0, "hv_20d_pct": 28.0, "iv_minus_hv_pp": 6.0, "iv_rank": 45, "iv_percentile": 50, "iv_status": "FRESH", "earnings_zone": "CLEAR"},
        {"symbol": "NVDA", "close": 140.0, "ret_5d_pct": 2.1, "ret_20d_pct": 7.5, "iv_30d_pct": 48.0, "hv_20d_pct": 42.0, "iv_minus_hv_pp": 6.0, "iv_rank": 52, "iv_percentile": 58, "iv_status": "FRESH", "earnings_zone": "CLEAR"},
        {"symbol": "MU", "close": 105.0, "ret_5d_pct": 1.5, "ret_20d_pct": 5.0, "iv_30d_pct": 52.0, "hv_20d_pct": 46.0, "iv_minus_hv_pp": 6.0, "iv_rank": 48, "iv_percentile": 52, "iv_status": "FRESH", "earnings_zone": "CLEAR"},
        {"symbol": "TSM", "close": 195.0, "ret_5d_pct": 0.9, "ret_20d_pct": 3.1, "iv_30d_pct": 38.0, "hv_20d_pct": 33.0, "iv_minus_hv_pp": 5.0, "iv_rank": 44, "iv_percentile": 49, "iv_status": "FRESH", "earnings_zone": "CLEAR"},
        {"symbol": "AMD", "close": 125.0, "ret_5d_pct": -1.0, "ret_20d_pct": -3.2, "iv_30d_pct": 46.0, "hv_20d_pct": 40.0, "iv_minus_hv_pp": 6.0, "iv_rank": 40, "iv_percentile": 44, "iv_status": "STALE", "earnings_zone": "CLEAR"},
    ]
    structured_ai = {
        "d2_commentary": {
            "headline": "大盘趋势完整，维持高胜率顺势持有",
            "benchmarks": [
                {"symbol": "BTC", "stance": "多转空", "key_trigger": "守住 ST", "action_note": "不追高"},
                {"symbol": "QQQ", "stance": "双多", "key_trigger": "回踩 EMA20", "action_note": "持有底仓"},
                {"symbol": "SOXX", "stance": "强势", "key_trigger": "放量突破", "action_note": "关注期权增强"},
                {"symbol": "SPY", "stance": "稳健", "key_trigger": "奶牛下沿", "action_note": "维持配置"},
            ],
            "gauges": {
                "cow_iv": {"reading": "偏温和", "detail": "VIX 处于中位区间"},
                "yuren_flow": "未见连续放量杀跌",
            },
            "risk_checks": ["若 SOXX 跌破奶牛下沿则降风险预算", "严禁财报周裸卖腿"],
        },
        "d4_options": {
            "stance": "🟢 顺势有限风险",
            "summary": "IV 略高于 HV，优先构建有限风险借方与领口结构。",
            "ideas": [
                {
                    "title": "SOXX 30D 牛市看涨价差",
                    "symbol": "SOXX",
                    "strategy_type": "Bull Call Spread",
                    "thesis": "顺趋势控制权利金成本",
                    "structure": "Long 225C / Short 240C (30D)",
                    "risk_budget_note": "单笔风险可控",
                    "invalidation": "收盘跌破 212",
                    "legs": [
                        {"kind": "call", "side": "long", "strike": 225.0, "dte": 30, "qty": 1},
                        {"kind": "call", "side": "short", "strike": 240.0, "dte": 30, "qty": 1},
                    ],
                },
                {
                    "title": "NVDA 30D 领口保护",
                    "symbol": "NVDA",
                    "thesis": "锁住浮盈同时保留上行空间",
                    "structure": "Long 100sh + Long 130P + Short 155C (30D)",
                    "legs": [
                        {"kind": "stock", "side": "long", "qty": 100},
                        {"kind": "put", "side": "long", "strike": 130.0, "dte": 30, "qty": 1},
                        {"kind": "call", "side": "short", "strike": 155.0, "dte": 30, "qty": 1},
                    ],
                },
                {
                    "title": "MU 45D 牛市看跌价差",
                    "symbol": "MU",
                    "thesis": "收权利金押注支撑",
                    "structure": "Short 100P / Long 90P (45D)",
                    "legs": [
                        {"kind": "put", "side": "short", "strike": 100.0, "dte": 45, "qty": 1},
                        {"kind": "put", "side": "long", "strike": 90.0, "dte": 45, "qty": 1},
                    ],
                },
                {
                    "title": "TSM 60D/25D 看涨对角",
                    "symbol": "TSM",
                    "thesis": "利用期限结构滚动增厚",
                    "structure": "Long 60D 190C / Short 25D 210C",
                    "legs": [
                        {"kind": "call", "side": "long", "strike": 190.0, "dte": 60, "qty": 1},
                        {"kind": "call", "side": "short", "strike": 210.0, "dte": 25, "qty": 1},
                    ],
                },
                {
                    "title": "AMD 对角价差（STALE 应降级）",
                    "symbol": "AMD",
                    "thesis": "IV 过期应拒绝定价",
                    "structure": "Long 60D 120C / Short 20D 135C",
                    "legs": [
                        {"kind": "call", "side": "long", "strike": 120.0, "dte": 60, "qty": 1},
                        {"kind": "call", "side": "short", "strike": 135.0, "dte": 20, "qty": 1},
                    ],
                },
            ],
            "avoid": "避免裸卖短期 Put",
        },
    }

    doc_no_chart = render_unified_morning_html(_make_base_payload(benchmarks_no_chart, semi_rows), ai_overlay=None)
    doc_full = render_unified_morning_html(_make_base_payload(benchmarks_with_chart, semi_rows), ai_overlay=structured_ai)

    assert len(re.findall(r'class="d2-svg"', doc_full)) == 4
    assert len(re.findall(r'class="d4-svg"', doc_full)) == 4
    # Free-text D2 stance like "多转空" must use neutral badge (never substring-guessed b-bull)
    assert '<span class="badge b-neutral">多转空</span>' in doc_full
    assert '<span class="badge b-bull">多转空</span>' not in doc_full
    # Sidecar gauge keys (cow_iv / yuren_flow) must map to Chinese titles and proper badge classes
    assert "奶牛隐波慢层" in doc_full
    assert "余人筹码清算" in doc_full
    assert ">cow_iv<" not in doc_full
    assert ">yuren_flow<" not in doc_full
    assert '<span class="badge b-neutral">偏温和</span>' in doc_full
    # Sidecar strategy_type must render in idea header
    assert "Bull Call Spread" in doc_full
    assert "展开 8 项精确点位" in doc_full
    assert "未生成理论曲线" in doc_full
    assert "STALE" in doc_full
    assert "BS 理论参考" in doc_full
    assert "含正股建仓参考" in doc_full
    assert "D2_CHARTS" in doc_full
    assert "D4_PAYOFFS" in doc_full

    low_full = doc_full.lower()
    assert "http://" not in low_full
    assert "https://" not in low_full
    assert "xmlns" not in low_full
    assert '="nan"' not in low_full
    assert '="None"' not in doc_full
    assert "NaN" not in doc_full
    assert "None" not in doc_full
    assert "portfolio_nav" not in doc_full

    delta_bytes = len(doc_full.encode("utf-8")) - len(doc_no_chart.encode("utf-8"))
    assert delta_bytes < 120_000, f"HTML size delta too large: {delta_bytes} bytes"

    # Verify embedded JS syntax and D4 true-price linear interpolation via node if installed
    import json
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if node_bin:
        script_m = re.search(r"<script>([\s\S]*?)</script>", doc_full)
        assert script_m is not None
        fn_m = re.search(r"function interpPayoff\([\s\S]*?\n  \}", script_m.group(1))
        assert fn_m is not None
        # Also verify full <script> parses cleanly (syntax check via new Function)
        js_check = (
            f"new Function({json.dumps(script_m.group(1))});\n"
            f"{fn_m.group(0)}\n"
            "const out = {\n"
            "  mid: interpPayoff([100, 110, 120], [-200, 0, 800], 115),\n"
            "  left: interpPayoff([100, 110], [-200, 0], 90),\n"
            "  right: interpPayoff([100, 110], [-200, 0], 130)\n"
            "};\n"
            "console.log(JSON.stringify(out));\n"
        )
        proc = subprocess.run([node_bin, "-e", js_check], capture_output=True, text=True, check=True)
        res = json.loads(proc.stdout)
        assert res["mid"] == 400.0
        assert res["left"] == -200.0
        assert res["right"] == 0.0


def test_unified_morning_dynamic_crowding_covered_count_and_generic_uncovered_copy():
    payload = {
        "as_of": "2026-12-15",
        "generated_at_utc": "2026-12-16T00:00:00Z",
        "module_1_themes": {
            "as_of": "2026-12-15",
            "prev_date": "2026-12-14",
            "crowding_as_of": "2026-12-11",
            "l2_count": 1,
            "cross_count": 0,
            "l2_crowding_covered": 30,
            "l2": [{
                "basket_id": "hyperscale_ai_cloud",
                "label_zh": "超大规模云厂",
                "short_zh": "云厂",
                "tier": "l2",
                "parent_l1_id": "l1_cloud",
                "parent_l1": "云计算",
                "l1_color": "#2563EB",
                "member_count": 1,
                "up_count": 1,
                "down_count": 0,
                "avg_ret_1d_pct": 1.5,
                "dv_weighted_ret_1d_pct": 1.5,
                "total_dv_usd": 5e9,
                "crowd_covered": True,
                "crowding": 7.5,
                "s_como": 6.4,
                "crowd_state": "ELEVATED",
                "crowd_state_label": "升温观察",
                "members": [{"symbol": "MSFT", "close": 412.0, "ret_1d_pct": 1.5, "dv_usd": 5e9, "split_suspect": False}],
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
    assert "有拥挤度(30)" in doc
    assert "30 个核心覆盖桶" in doc
    assert "有拥挤度(22)" not in doc
    assert "22 个核心覆盖桶" not in doc
    assert "未纳入周度27组" not in doc
    assert "未纳入周度拥挤度覆盖" in doc

    # When l2_crowding_covered is None, falls back to counting crowd_covered items in l2
    payload["module_1_themes"]["l2_crowding_covered"] = None
    doc_fallback = render_unified_morning_html(payload)
    assert "有拥挤度(1)" in doc_fallback
    assert "1 个核心覆盖桶" in doc_fallback


def test_unified_morning_hyperscale_ai_cloud_exact_match_precedes_alias(tmp_path: Path):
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
            ('l1_cloud', '云计算', 'l1', NULL, 1, 1),
            ('hyperscale_ai_cloud', '超大规模云厂', 'l2', 'l1_cloud', 1, 1);
        INSERT INTO stock_themes VALUES ('MSFT', 'hyperscale_ai_cloud', 'us_equity', 1);
        INSERT INTO daily_price VALUES
            ('SPY', '2026-12-14', 500, 505, 498, 500, 1000000),
            ('SPY', '2026-12-15', 501, 506, 499, 505, 1000000),
            ('MSFT', '2026-12-14', 400, 405, 398, 400, 500000),
            ('MSFT', '2026-12-15', 404, 410, 402, 408, 600000);
        """
    )
    conn.commit()
    conn.close()

    both = collect_theme_bubbles(
        db,
        crowding_summary={
            "as_of": "2026-12-11",
            "baskets": {
                "hyperscale_ai_cloud": {"crowding": 8.8, "s_como": 7.7, "state_code": "CROWDED", "crowd_4d_hi": 8.3},
                "HYPERSCALERS": {"crowding": 3.3, "s_como": 2.2, "state_code": "NORMAL", "crowd_4d_hi": 3.0},
            },
        },
    )
    row_both = next(b for b in both["l2"] if b["basket_id"] == "hyperscale_ai_cloud")
    assert row_both["crowd_covered"] is True
    assert row_both["crowding"] == 8.8
    assert row_both["s_como"] == 7.7

    alias_only = collect_theme_bubbles(
        db,
        crowding_summary={
            "as_of": "2026-12-11",
            "baskets": {
                "HYPERSCALERS": {"crowding": 3.3, "s_como": 2.2, "state_code": "NORMAL", "crowd_4d_hi": 3.0},
            },
        },
    )
    row_alias = next(b for b in alias_only["l2"] if b["basket_id"] == "hyperscale_ai_cloud")
    assert row_alias["crowd_covered"] is True
    assert row_alias["crowding"] == 3.3
    assert row_alias["s_como"] == 2.2



