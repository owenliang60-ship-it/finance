"""Tests for Task 1: compute_crowding_full, adjusted overnight returns, and parameterized hysteresis."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from backtest.theme_crowding import (
    compute_crowding_full,
    compute_crowding_payload,
    ema_joint_valid,
    run_hysteresis_states,
)


def _trading_dates(n: int, start: date = date(2023, 1, 2)) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def _build_synthetic_market_db(db_path: Path, n_days: int = 740) -> dict:
    """Create a minimal valid SQLite market.db covering all 7 baskets and edge cases."""
    dates = _trading_dates(n_days)
    split_idx = 600
    dirty_open_idx = 650

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE daily_price (
            symbol TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL,
            close REAL, volume REAL, change REAL, change_pct REAL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE income_quarterly (
            date TEXT NOT NULL, symbol TEXT NOT NULL, reported_currency TEXT, cik TEXT,
            filing_date TEXT, accepted_date TEXT, fiscal_year TEXT, period TEXT,
            revenue REAL, net_income REAL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE historical_market_cap (
            symbol TEXT NOT NULL, date TEXT NOT NULL, market_cap REAL NOT NULL,
            PRIMARY KEY (symbol, date)
        );
        CREATE TABLE fmp_earnings (
            symbol TEXT NOT NULL, announce_date TEXT NOT NULL, fiscal_date TEXT,
            PRIMARY KEY (symbol, announce_date)
        );
        CREATE TABLE fmp_etf_holdings_snapshot (
            basket TEXT NOT NULL, snapshot_date TEXT NOT NULL, raw_row_index INTEGER NOT NULL,
            raw_asset TEXT, symbol TEXT, name TEXT, weight_pct REAL, market_value REAL,
            updated_at TEXT, included INTEGER NOT NULL, filter_reason TEXT, covered_by TEXT,
            PRIMARY KEY (basket, snapshot_date, raw_row_index)
        );
        CREATE TABLE security_master (
            symbol TEXT PRIMARY KEY, cik TEXT, company_name TEXT, exchange TEXT,
            is_etf INTEGER NOT NULL DEFAULT 0, is_fund INTEGER NOT NULL DEFAULT 0,
            is_adr INTEGER NOT NULL DEFAULT 0, share_class_of TEXT,
            eligible INTEGER NOT NULL, reason TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE fundamental_vintage (
            symbol TEXT NOT NULL, statement TEXT NOT NULL, fiscal_date TEXT NOT NULL,
            observed_at TEXT NOT NULL, filing_date TEXT, accepted_date TEXT,
            content_hash TEXT NOT NULL, vintage_quality TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY (symbol, statement, fiscal_date, observed_at)
        );
        CREATE TABLE fundamental_current_archive (
            archive_id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL, archived_at TEXT NOT NULL,
            source_table TEXT NOT NULL, symbol TEXT NOT NULL, original_date TEXT NOT NULL,
            reason TEXT NOT NULL, context TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE fmp_fund_disclosure_holdings (
            basket_symbol TEXT NOT NULL, holding_date TEXT NOT NULL, source_kind TEXT NOT NULL,
            raw_row_index INTEGER NOT NULL, rebalance_close_date TEXT NOT NULL,
            composition_effective_date TEXT NOT NULL, composition_available_date TEXT NOT NULL,
            raw_symbol TEXT, symbol TEXT, included INTEGER NOT NULL, filter_reason TEXT,
            PRIMARY KEY (basket_symbol, holding_date, source_kind, raw_row_index)
        );
        CREATE TABLE fx_daily (
            currency TEXT NOT NULL, date TEXT NOT NULL, usd_per_unit REAL NOT NULL,
            source_symbol TEXT NOT NULL, source TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY (currency, date)
        );
        CREATE TABLE fmp_stock_splits (
            symbol TEXT NOT NULL, date TEXT NOT NULL, numerator REAL NOT NULL,
            denominator REAL NOT NULL, split_type TEXT NOT NULL, source TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (symbol, date)
        );
        """
    )

    core_syms = [
        "SPY", "QQQ", "SOXX",
        "MU", "WDC", "STX", "SNDK",
        "ASML", "AMAT", "LRCX", "KLAC", "TER",
        "MSFT", "AMZN", "GOOGL", "GOOG", "META", "ORCL",
        "WBD",
    ]
    filler_syms = [f"F{k:03d}" for k in range(510)]

    sec_rows = []
    for s in core_syms:
        is_etf = 1 if s in {"SPY", "QQQ", "SOXX"} else 0
        sec_rows.append((s, s, "NASDAQ", is_etf, 0, 0, None, 1, "ok", "2026-01-01"))
    for s in filler_syms:
        sec_rows.append((s, s, "NYSE", 0, 0, 0, None, 1, "ok", "2026-01-01"))
    conn.executemany(
        "INSERT INTO security_master(symbol, company_name, exchange, is_etf, is_fund, is_adr, share_class_of, eligible, reason, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        sec_rows,
    )

    # Price series: MSFT has a 2:1 split at split_idx; WBD has dirty open=0.0 at dirty_open_idx
    dp_rows = []
    mc_rows = []
    for idx, d in enumerate(dates):
        drift = 1.0 + 0.0004 * idx + 0.03 * np.sin(idx / 18.0)
        for s in core_syms:
            base = 100.0 * drift * (1.0 + 0.01 * (hash(s) % 7))
            close_p = float(base)
            open_p = float(base * (1.0 + 0.002 * np.cos(idx / 7.0)))
            if s == "MSFT":
                # Raw close drops by 2x at split_idx; pre-split prices are 2x post-split
                if idx < split_idx:
                    close_p = 200.0 * drift
                    open_p = 199.5 * drift
                elif idx == split_idx:
                    close_p = 100.0 * drift
                    open_p = 101.0 * (100.0 * (1.0 + 0.0004 * (idx - 1) + 0.03 * np.sin((idx - 1) / 18.0))) / 100.0
                else:
                    close_p = 100.0 * drift
                    open_p = 100.2 * drift
            if s == "WBD" and idx == dirty_open_idx:
                open_p = 0.0
            vol = 1e6 + 2e5 * (1.0 + np.sin(idx / 11.0))
            dp_rows.append((s, d, open_p, close_p * 1.01, close_p * 0.99, close_p, vol, 0.0, 0.0))
            if s not in {"SPY", "QQQ", "SOXX"}:
                if s == "WBD":
                    mcap = 10e9  # small weight vs MSFT 2000e9 in QQQ, sole member in XLF
                elif s == "MSFT":
                    mcap = 2000e9 * drift
                else:
                    mcap = 100e9 * drift
                mc_rows.append((s, d, float(mcap)))

        # Filler stocks for market_dv >= 500 symbols/day
        for s in filler_syms:
            dp_rows.append((s, d, 10.0, 10.2, 9.8, 10.0, 1e5, 0.0, 0.0))

    conn.executemany("INSERT INTO daily_price VALUES (?,?,?,?,?,?,?,?,?)", dp_rows)
    conn.executemany("INSERT INTO historical_market_cap VALUES (?,?,?)", mc_rows)
    conn.execute(
        "INSERT INTO fmp_stock_splits VALUES (?,?,?,?,?,?,?)",
        ("MSFT", dates[split_idx], 2.0, 1.0, "split", "fmp", "2026-01-01"),
    )

    # Quarterly financials spaced 91 days apart covering 2022 through end of calendar
    q_dates = []
    qd = date(2021, 3, 31)
    end_d = date.fromisoformat(dates[-1])
    while qd <= end_d:
        q_dates.append(qd)
        qd += timedelta(days=91)
    inc_rows = []
    for s in core_syms:
        if s in {"SPY", "QQQ", "SOXX"}:
            continue
        for qd in q_dates:
            f_str = qd.isoformat()
            acc_str = (qd + timedelta(days=25)).isoformat()
            rev = 50e9 if s == "MSFT" else 5e9
            ni = 15e9 if s == "MSFT" else 1e9
            inc_rows.append((f_str, s, "USD", "000", acc_str, acc_str, str(qd.year), "Q1", rev, ni))
    conn.executemany("INSERT INTO income_quarterly VALUES (?,?,?,?,?,?,?,?,?,?)", inc_rows)

    # ETF holdings snapshots & disclosures
    snap_rows = [
        ("SOX", "2026-07-13", 0, "MU", "MU", "Micron", 50.0, 1e9, "2026-07-13", 1, "ok", None),
        ("SOX", "2026-07-13", 1, "ASML", "ASML", "ASML", 50.0, 1e9, "2026-07-13", 1, "ok", None),
        ("IGV", "2026-07-13", 0, "MSFT", "MSFT", "Microsoft", 100.0, 1e9, "2026-07-13", 1, "ok", None),
        ("XLF", "2026-07-13", 0, "WBD", "WBD", "WBD", 100.0, 1e9, "2026-07-13", 1, "ok", None),
        ("QQQ", "2026-07-13", 0, "MSFT", "MSFT", "Microsoft", 95.0, 1e9, "2026-07-13", 1, "ok", None),
        ("QQQ", "2026-07-13", 1, "WBD", "WBD", "WBD", 5.0, 1e9, "2026-07-13", 1, "ok", None),
    ]
    conn.executemany("INSERT INTO fmp_etf_holdings_snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", snap_rows)

    fdh_rows = [
        ("SOXX", "2021-11-01", "disclosure", 0, "2021-10-31", "2021-11-01", "2021-11-15", "MU", "MU", 1, "ok"),
        ("SOXX", "2021-11-01", "disclosure", 1, "2021-10-31", "2021-11-01", "2021-11-15", "ASML", "ASML", 1, "ok"),
        ("QQQ", "2021-05-01", "disclosure", 0, "2021-04-30", "2021-05-01", "2021-05-15", "MSFT", "MSFT", 1, "ok"),
        ("QQQ", "2021-05-01", "disclosure", 1, "2021-04-30", "2021-05-01", "2021-05-15", "WBD", "WBD", 1, "ok"),
    ]
    conn.executemany("INSERT INTO fmp_fund_disclosure_holdings VALUES (?,?,?,?,?,?,?,?,?,?,?)", fdh_rows)
    conn.commit()
    conn.close()

    return {
        "dates": dates,
        "split_idx": split_idx,
        "dirty_open_idx": dirty_open_idx,
    }


def test_run_hysteresis_states_custom_thresholds_and_default_compatibility() -> None:
    crowd = np.array([6.0, 7.6, 8.2, 8.6, 7.4, 4.1, 4.2, 4.3])
    dd_gate = np.array([1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0])
    d_vol = np.array([5.0, 5.0, 5.0, 5.0, 5.0, 6.6, 4.3, 5.5])

    # Default thresholds: 7.6 stays NEUTRAL, 8.2 enters WARM, 8.6 stays WARM (<9.0), 7.4 exits to NEUTRAL
    codes_def, labels_def, entries_def = run_hysteresis_states(crowd, dd_gate, d_vol, start_idx=0)
    assert entries_def == [2]
    assert codes_def[:5] == ["NEUTRAL", "NEUTRAL", "WARM", "WARM", "NEUTRAL"]
    assert labels_def[2] == "偏热黄灯 (≥8.0，退<7.5灭)"
    assert codes_def[5:] == ["LOW_MILD", "LOW_MILD", "LOW_MILD"]

    # Custom shifted thresholds: warm_in=7.5/warm_out=7.0, crowd_in=8.5/crowd_out=8.0, vol_hi=6.5, vol_lo=4.5
    codes_cus, _, entries_cus = run_hysteresis_states(
        crowd, dd_gate, d_vol, start_idx=0,
        warm_in=7.5, warm_out=7.0, crowd_in=8.5, crowd_out=8.0, vol_hi=6.5, vol_lo=4.5,
    )
    assert entries_cus == [1]
    assert codes_cus[:5] == ["NEUTRAL", "WARM", "WARM", "CROWDED", "WARM"]
    assert codes_cus[5:] == ["PULLBACK_HIGHVOL", "COLD", "LOW_MILD"]


def test_compute_crowding_full_contract_and_dirty_open_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "syn_market.db"
    meta = _build_synthetic_market_db(db_path, n_days=740)
    split_idx = meta["split_idx"]
    dirty_open_idx = meta["dirty_open_idx"]

    payload, full = compute_crowding_full(db_path)
    payload_only = compute_crowding_payload(db_path)

    assert payload["as_of"] == payload_only["as_of"]
    assert payload["baskets"] == payload_only["baskets"]
    assert len(full["calendar"]) == payload["n_trading_days"]
    assert full["spy_on"].shape == (payload["n_trading_days"],)
    assert full["spy_ret"].shape == (payload["n_trading_days"],)

    # Split-adjusted overnight return on IGV (100% MSFT): at split_idx, MSFT had raw close 200->100, open=101*(prev_drift) -> ~ +1% not -50%
    igv_on = full["baskets"]["IGV"]["b_on"]
    assert np.isfinite(igv_on[split_idx])
    assert -0.05 < igv_on[split_idx] < 0.05

    # Dirty open=0.0 on WBD at dirty_open_idx:
    # - XLF (100% WBD) must mask b_on[dirty_open_idx] to NaN rather than -1.0
    xlf_on = full["baskets"]["XLF"]["b_on"]
    assert np.isnan(xlf_on[dirty_open_idx])
    # - QQQ (MSFT ~99.5% + WBD ~0.5%) keeps valid b_on matching MSFT overnight return, unaffected by WBD open=0.0
    qqq_on = full["baskets"]["QQQ"]["b_on"]
    assert np.isfinite(qqq_on[dirty_open_idx])
    assert abs(qqq_on[dirty_open_idx] - igv_on[dirty_open_idx]) < 1e-6

    for code, bf in full["baskets"].items():
        pb = payload["baskets"][code]
        valid = bf["valid"]
        crowd = bf["crowd"]
        b_ret = bf["b_ret"]
        b_on = bf["b_on"]

        # 1. Series 'c' matches round(crowd[i], 2) on every valid day
        valid_idxs = np.flatnonzero(valid)
        assert len(valid_idxs) == len(pb["series"])
        for idx_i, row in zip(valid_idxs, pb["series"]):
            assert full["calendar"][idx_i] == row["d"]
            assert round(float(crowd[idx_i]), 2) == row["c"]

        # 2. Whenever b_on is finite, b_ret must also be finite and b_on > -0.99
        on_ok = np.isfinite(b_on)
        assert np.all(np.isfinite(b_ret[on_ok]))
        assert np.all(b_on[on_ok] > -0.99)

        # 3. Five sub_raw series recombined through EMA3 match crowd within 1e-11
        sub = bf["sub_raw"]
        raw_re = (
            0.5 * (sub["mom"] + sub["exvol"])
            + 0.5 * (sub["dvshare"] + sub["turn"])
            + sub["val"]
        ) / 3.0
        ema_re = ema_joint_valid(raw_re, ~np.isnan(raw_re), span=3)
        assert np.nanmax(np.abs(ema_re[valid] - crowd[valid])) < 1e-11


def test_compute_crowding_full_strict_pit_disclosures_and_frozen_t1_weights(tmp_path: Path) -> None:
    # Build synthetic DB where SOX/QQQ first disclosures fall INSIDE the calendar (index 25),
    # and SOX has a missing open on index 650 for one of its members.
    db_path = tmp_path / "strict_pit_market.db"
    meta = _build_synthetic_market_db(db_path, n_days=740)
    dates = meta["dates"]
    dirty_open_idx = meta["dirty_open_idx"]
    first_disc_sox = dates[45]
    first_disc_qqq = dates[45]

    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM fmp_fund_disclosure_holdings")
    conn.executemany(
        "INSERT INTO fmp_fund_disclosure_holdings VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("SOXX", "2023-03-01", "disclosure", 0, "2023-02-28", first_disc_sox, first_disc_sox, "MU", "MU", 1, "ok"),
            ("SOXX", "2023-03-01", "disclosure", 1, "2023-02-28", first_disc_sox, first_disc_sox, "ASML", "ASML", 1, "ok"),
            ("QQQ", "2023-03-01", "disclosure", 0, "2023-02-28", first_disc_qqq, first_disc_qqq, "MSFT", "MSFT", 1, "ok"),
            ("QQQ", "2023-03-01", "disclosure", 1, "2023-02-28", first_disc_qqq, first_disc_qqq, "WBD", "WBD", 1, "ok"),
        ],
    )
    conn.commit()
    conn.close()

    # Legacy mode clamps k < 0 -> k = 0 (so index 35 after 30-bar IPO warmup ALREADY has b_ret!)
    legacy_payload, legacy_full = compute_crowding_full(db_path, strict_pit_disclosures=False)
    assert legacy_full["strict_pit_disclosures"] is False
    assert np.isfinite(legacy_full["baskets"]["QQQ"]["b_on"][dirty_open_idx])
    assert np.isfinite(legacy_full["baskets"]["SOX"]["b_ret"][35])

    # Strict PIT mode:
    # 1) Pre-disclosure dates have empty members (b_ret / b_on are NaN) and first_disclosure_date <= valid_start
    strict_payload, strict_full = compute_crowding_full(db_path, strict_pit_disclosures=True)
    assert strict_full["strict_pit_disclosures"] is True
    assert strict_payload["as_of"] == legacy_payload["as_of"]

    sox_b = strict_full["baskets"]["SOX"]
    qqq_b = strict_full["baskets"]["QQQ"]
    assert sox_b["first_disclosure_date"] == first_disc_sox
    assert qqq_b["first_disclosure_date"] == first_disc_qqq
    assert first_disc_sox <= strict_full["calendar"][sox_b["first_i"]]
    assert first_disc_qqq <= strict_full["calendar"][qqq_b["first_i"]]
    assert np.all(np.isnan(sox_b["b_ret"][:46]))
    assert np.all(np.isnan(qqq_b["b_ret"][:46]))

    # 2) Partial open quote on WBD at dirty_open_idx forces QQQ b_on[dirty_open_idx] -> NaN (never reweights ex-post!)
    assert np.isnan(qqq_b["b_on"][dirty_open_idx])
    assert strict_full["hygiene"]["n_partial_open_deferred_days"] >= 1
    assert "n_partial_close_carry_days" in strict_full["hygiene"]
    assert legacy_full["baskets"]["IGV"]["has_pre2026_pit_holdings"] is False
    assert strict_full["baskets"]["IGV"]["has_pre2026_pit_holdings"] is False


def test_strict_pit_on_ret_invariant_to_same_day_eod_close(tmp_path: Path) -> None:
    """R2-P1-1: Under strict_pit_disclosures=True, day-i b_on[i] & elig_prev must be invariant to day-i EOD close."""
    base_db = tmp_path / "base_invariance.db"
    meta = _build_synthetic_market_db(base_db, n_days=740)
    dates = meta["dates"]
    spike_idx = 80
    norm_idx = 75

    def _run_variant(tag: str, spike_close_mode: str, norm_close_mode: str) -> tuple[dict, Path]:
        import shutil

        db_p = tmp_path / f"var_{tag}.db"
        shutil.copy2(base_db, db_p)
        conn = sqlite3.connect(db_p)
        prev_wbd_c = conn.execute(
            "SELECT close FROM daily_price WHERE symbol='WBD' AND date=?",
            (dates[spike_idx - 1],),
        ).fetchone()[0]
        # Fix open[spike_idx] at +100% overnight jump (> 1.80) regardless of close[spike_idx]
        if spike_close_mode == "spiked":
            sc_val = prev_wbd_c * 2.02
        elif spike_close_mode == "normal":
            sc_val = prev_wbd_c
        else:
            sc_val = 0.0
        conn.execute(
            "UPDATE daily_price SET open=?, close=? WHERE symbol='WBD' AND date=?",
            (prev_wbd_c * 2.0, sc_val, dates[spike_idx]),
        )

        # At norm_idx, fix open[norm_idx] at +2.5% while changing close[norm_idx] to normal / bad-jump / NULL
        prev_norm_c = conn.execute(
            "SELECT close FROM daily_price WHERE symbol='WBD' AND date=?",
            (dates[norm_idx - 1],),
        ).fetchone()[0]
        if norm_close_mode == "normal":
            nc_val: float | None = prev_norm_c * 1.02
        elif norm_close_mode == "bad_jump":
            nc_val = prev_norm_c * 2.5
        else:
            nc_val = None
        conn.execute(
            "UPDATE daily_price SET open=?, close=? WHERE symbol='WBD' AND date=?",
            (prev_norm_c * 1.025, nc_val, dates[norm_idx]),
        )
        conn.commit()
        conn.close()
        _, full = compute_crowding_full(db_p, strict_pit_disclosures=True)
        return full, db_p

    f_a, _ = _run_variant("a", "spiked", "normal")
    f_b, db_b = _run_variant("b", "normal", "bad_jump")
    f_c, _ = _run_variant("c", "zero", "null")

    # Legacy mode on normal close[spike_idx] lets the +100% open leak through; strict mode blocks it everywhere
    _, legacy_b = compute_crowding_full(db_b, strict_pit_disclosures=False)
    assert np.isfinite(legacy_b["baskets"]["XLF"]["b_on"][spike_idx])

    for f in (f_a, f_b, f_c):
        assert np.isnan(f["baskets"]["XLF"]["b_on"][spike_idx])
        assert np.isnan(f["baskets"]["QQQ"]["b_on"][spike_idx])
        assert np.isfinite(f["baskets"]["XLF"]["b_on"][norm_idx])
        assert abs(float(f["baskets"]["XLF"]["b_on"][norm_idx]) - 0.025) < 1e-12
    assert float(f_a["baskets"]["QQQ"]["b_on"][norm_idx]) == pytest.approx(
        float(f_b["baskets"]["QQQ"]["b_on"][norm_idx]), abs=1e-15
    )
    assert float(f_a["baskets"]["QQQ"]["b_on"][norm_idx]) == pytest.approx(
        float(f_c["baskets"]["QQQ"]["b_on"][norm_idx]), abs=1e-15
    )


def test_strict_pit_split_truncation_invariance_before_split_date(tmp_path: Path) -> None:
    """R3-P1: A split dated `sd` must NOT retroactively alter `b_on` on earlier days (< sd) when horizon extends past `sd`."""
    import shutil

    db_long = tmp_path / "split_long.db"
    meta = _build_synthetic_market_db(db_long, n_days=740)
    dates = meta["dates"]
    early_jump_idx = 716
    split_record_idx = 720  # 4 days AFTER early_jump_idx!
    sd = dates[split_record_idx]

    conn = sqlite3.connect(db_long)
    # Use AMZN (HYPERSCALERS member + add to QQQ so both multi-stock baskets stay valid through day 719)
    conn.execute(
        "INSERT INTO fmp_fund_disclosure_holdings VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("QQQ", "2021-05-01", "disclosure", 2, "2021-04-30", "2021-05-01", "2021-05-15", "AMZN", "AMZN", 1, "ok"),
    )
    prev_c = conn.execute(
        "SELECT close FROM daily_price WHERE symbol='AMZN' AND date=?",
        (dates[early_jump_idx - 1],),
    ).fetchone()[0]
    for j in range(early_jump_idx, len(dates)):
        d_j = dates[j]
        drift_j = 1.0 + 0.0004 * j + 0.03 * np.sin(j / 18.0)
        base_j = 100.0 * drift_j * (1.0 + 0.01 * (hash("AMZN") % 7))
        c_new = float(base_j * 0.5)
        o_new = float(prev_c * 0.505) if j == early_jump_idx else float(c_new * 1.001)
        conn.execute(
            "UPDATE daily_price SET open=?, close=? WHERE symbol='AMZN' AND date=?",
            (o_new, c_new, d_j),
        )
    conn.execute(
        "INSERT INTO fmp_stock_splits VALUES (?,?,?,?,?,?,?)",
        ("AMZN", sd, 2.0, 1.0, "stock-split", "fmp", "2026-01-01"),
    )
    conn.commit()
    conn.close()

    # Truncated DB ending on day 719 (strictly before sd = dates[720]), even with the split row present
    db_short = tmp_path / "split_short.db"
    shutil.copy2(db_long, db_short)
    conn_s = sqlite3.connect(db_short)
    conn_s.execute("DELETE FROM daily_price WHERE date >= ?", (sd,))
    conn_s.execute("DELETE FROM historical_market_cap WHERE date >= ?", (sd,))
    conn_s.commit()
    conn_s.close()

    _, full_short = compute_crowding_full(db_short, strict_pit_disclosures=True)
    _, full_long = compute_crowding_full(db_long, strict_pit_disclosures=True)

    assert len(full_short["calendar"]) == split_record_idx
    assert np.isnan(full_short["baskets"]["QQQ"]["b_on"][early_jump_idx])
    assert np.isnan(full_long["baskets"]["QQQ"]["b_on"][early_jump_idx])
    assert np.isnan(full_short["baskets"]["HYPERSCALERS"]["b_on"][early_jump_idx])
    assert np.isnan(full_long["baskets"]["HYPERSCALERS"]["b_on"][early_jump_idx])
    for code in full_short["baskets"]:
        assert np.array_equal(
            full_short["baskets"][code]["b_on"][:split_record_idx],
            full_long["baskets"][code]["b_on"][:split_record_idx],
            equal_nan=True,
        ), f"b_on prefix mismatch on {code}"


def test_como20_end_to_end_dual_track_and_strict_pit_split_causality(tmp_path: Path) -> None:
    """CoMo_20 integrates without altering V2.2, handles <500d gaps, and has zero split look-ahead under strict PIT."""
    import json
    import shutil

    db_path = tmp_path / "como_e2e.db"
    meta = _build_synthetic_market_db(db_path, n_days=740)
    dates = meta["dates"]
    rng = np.random.default_rng(2026)

    # Give SEMI_EQUIP (5 stocks), HYPERSCALERS (5 stocks), and MEMORY (4 stocks) distinct idiosyncratic returns
    # so SPY OLS residuals are non-zero; also make SNDK IPO late (day 360) so MEMORY has <500 valid como20 days.
    idio_syms = [
        "ASML", "AMAT", "LRCX", "KLAC", "TER",
        "MSFT", "AMZN", "GOOGL", "META", "ORCL",
        "MU", "WDC", "STX", "SNDK",
    ]
    conn = sqlite3.connect(db_path)
    common_theme = rng.normal(0.0, 0.012, size=len(dates))
    for s in idio_syms:
        if s == "MSFT":
            # Keep MSFT split pattern intact; only perturb subtly via cumulative factor
            continue
        eps = rng.normal(0.0, 0.010, size=len(dates))
        mult = np.cumprod(1.0 + 0.5 * common_theme + eps)
        rows = conn.execute(
            "SELECT date, open, high, low, close FROM daily_price WHERE symbol=? ORDER BY date",
            (s,),
        ).fetchall()
        updates = []
        for idx, (d, o, h, l, c) in enumerate(rows):
            if s == "SNDK" and idx < 360:
                continue
            m = float(mult[idx])
            updates.append((o * m, h * m, l * m, c * m, s, d))
        if s == "SNDK":
            conn.execute("DELETE FROM daily_price WHERE symbol='SNDK' AND date < ?", (dates[360],))
            conn.execute("DELETE FROM historical_market_cap WHERE symbol='SNDK' AND date < ?", (dates[360],))
        conn.executemany(
            "UPDATE daily_price SET open=?, high=?, low=?, close=? WHERE symbol=? AND date=?",
            updates,
        )
    conn.commit()
    conn.close()

    payload, full = compute_crowding_full(db_path, strict_pit_disclosures=False)
    # Strict JSON serialization with allow_nan=False
    json.dumps(payload, allow_nan=False)

    # V2.2 sub_raw / sub_ema key sets remain strictly unchanged
    for code, bf in full["baskets"].items():
        assert set(bf["sub_raw"].keys()) == {"mom", "exvol", "exvol_ug", "dvshare", "turn", "val", "val500"}
        assert set(bf["sub_ema"].keys()) == {"mom", "exvol", "dvshare", "turn", "val"}
        for k in ("como20_corr", "como20_n_valid", "s_como_raw", "s_como", "s_como_gated_raw", "s_como_gated", "crowd_4d_hi"):
            assert k in bf
            assert len(bf[k]) == len(dates)

    # SEMI_EQUIP has 5 valid stocks from day 30 -> full 500-day percentile available at end
    se_p = payload["baskets"]["SEMI_EQUIP"]
    se_f = full["baskets"]["SEMI_EQUIP"]
    se_L = se_p["latest"]
    assert se_L["como20_n_valid"] == 5
    assert se_L["como20_valid_days"] >= 500
    assert se_L["como20_corr"] is not None
    assert se_L["s_como"] is not None
    assert se_L["como_is_high"] is (float(se_f["s_como"][se_f["last_i"]]) >= 6.0)
    assert se_L["s_como_gated"] is not None
    assert se_L["crowd_4d_hi"] is not None
    assert se_L["dual_action_code"] in {
        "HOT_CROWDED_HIGH_COMO", "E7_S_PANIC_WASH", "E7_A_SPLIT_WASH",
        "E7_COMO_NA", "WARM_4D", "COMO_INSUFFICIENT", "CROWDED_LOW_COMO", "NORMAL",
    }
    # Verify exact 4D formula wherever both finite
    both_fin = np.isfinite(se_f["crowd"]) & np.isfinite(se_f["s_como_gated"])
    assert np.any(both_fin)
    expected_4d = 0.75 * se_f["crowd"][both_fin] + 0.25 * se_f["s_como_gated"][both_fin]
    assert np.allclose(se_f["crowd_4d_hi"][both_fin], expected_4d, atol=1e-12)
    # Series s_como matches full_b["s_como"] rounded
    valid_idxs = np.flatnonzero(se_f["valid"])
    for idx_i, row in zip(valid_idxs, se_p["series"]):
        exp_sc = None if np.isnan(se_f["s_como"][idx_i]) else round(float(se_f["s_como"][idx_i]), 2)
        assert row["s_como"] == exp_sc

    # MEMORY has SNDK entering at day 360 (+30 IPO warmup +19 como window => ~331 valid days < 500)
    mem_L = payload["baskets"]["MEMORY"]["latest"]
    assert mem_L["como20_n_valid"] == 4
    assert 0 < mem_L["como20_valid_days"] < 500
    assert mem_L["como20_corr"] is not None
    assert mem_L["s_como"] is None
    assert mem_L["como_is_high"] is None
    assert mem_L["crowd_4d_hi"] is None
    assert mem_L["dual_action_code"] in {"COMO_INSUFFICIENT", "E7_COMO_NA"}

    # XLF has only 1 member (< 4) -> fail-closed NaN
    xlf_L = payload["baskets"]["XLF"]["latest"]
    assert xlf_L["como20_n_valid"] < 4
    assert xlf_L["como20_corr"] is None
    assert xlf_L["s_como"] is None

    # Strict PIT zero split look-ahead check on CoMo_20:
    # Insert a delayed 2:1 split for AMAT where raw price drops at day 716 and split is recorded at day 720
    db_long = tmp_path / "como_split_long.db"
    shutil.copy2(db_path, db_long)
    early_jump_idx = 716
    split_record_idx = 720
    sd = dates[split_record_idx]
    conn_l = sqlite3.connect(db_long)
    for j in range(early_jump_idx, len(dates)):
        conn_l.execute(
            "UPDATE daily_price SET open=open*0.5, high=high*0.5, low=low*0.5, close=close*0.5 "
            "WHERE symbol='AMAT' AND date=?",
            (dates[j],),
        )
    conn_l.execute(
        "INSERT INTO fmp_stock_splits VALUES (?,?,?,?,?,?,?)",
        ("AMAT", sd, 2.0, 1.0, "stock-split", "fmp", "2026-01-01"),
    )
    conn_l.commit()
    conn_l.close()

    db_short = tmp_path / "como_split_short.db"
    shutil.copy2(db_long, db_short)
    conn_s = sqlite3.connect(db_short)
    conn_s.execute("DELETE FROM daily_price WHERE date >= ?", (sd,))
    conn_s.execute("DELETE FROM historical_market_cap WHERE date >= ?", (sd,))
    conn_s.commit()
    conn_s.close()

    _, full_short = compute_crowding_full(db_short, strict_pit_disclosures=True)
    _, full_long = compute_crowding_full(db_long, strict_pit_disclosures=True)
    assert np.array_equal(
        full_short["baskets"]["SEMI_EQUIP"]["como20_corr"][:split_record_idx],
        full_long["baskets"]["SEMI_EQUIP"]["como20_corr"][:split_record_idx],
        equal_nan=True,
    )
    assert np.array_equal(
        full_short["baskets"]["SEMI_EQUIP"]["s_como"][:split_record_idx],
        full_long["baskets"]["SEMI_EQUIP"]["s_como"][:split_record_idx],
        equal_nan=True,
    )


