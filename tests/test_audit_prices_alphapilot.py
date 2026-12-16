"""Tests for scripts/audit_prices_alphapilot.py."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.audit_prices_alphapilot import AuditInputError, audit_prices, main


def _create_market_db(db_path: Path, rows: list[tuple[str, str, float]]) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE daily_price (
                symbol TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                volume REAL,
                change REAL,
                change_pct REAL,
                PRIMARY KEY (symbol, date)
            )
            """
        )
        conn.executemany(
            "INSERT INTO daily_price (symbol, date, close) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def _write_yearly_parquets(
    kline_dir: Path,
    rows: list[tuple[str, str, float]],
    *,
    prefix: str = "",
) -> None:
    kline_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows, columns=["coin", "datetime", "close"])
    df["year"] = df["datetime"].str.slice(0, 4)
    for year, grp in df.groupby("year"):
        out = grp[["datetime", "coin", "close"]].reset_index(drop=True)
        out.to_parquet(kline_dir / f"{prefix}{year}.parquet", index=False)


def _write_splits(path: Path, rows: list[dict]) -> None:
    if rows:
        df = pd.DataFrame(rows)
    else:
        df = pd.DataFrame(columns=["date", "symbol", "numerator", "denominator", "spin"])
    df.to_parquet(path, index=False)


def _trading_dates(start: str, end: str) -> list[str]:
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, end)]


class TestAuditPricesAlphaPilot:
    def test_clean_and_multi_split_stocks_pass_with_zero_findings(self, tmp_path):
        dates = _trading_dates("2023-01-03", "2024-12-31")
        s1 = "2023-06-15"  # 2:1 split
        s2 = "2024-06-14"  # 3:1 split

        db_rows = []
        ap_rows = []
        for d in dates:
            # SPY benchmark
            db_rows.append(("SPY", d, 450.0))
            ap_rows.append(("SPY", d, 450.0))
            # CLEAN: no splits
            db_rows.append(("CLEAN", d, 100.0))
            ap_rows.append(("CLEAN", d, 100.5))  # 0.5% diff within 3% tol
            # MULTI: properly adjusted across two splits (total 6x)
            db_rows.append(("MULTI", d, 50.0))
            if d < s1:
                ap_raw = 300.0
            elif d < s2:
                ap_raw = 150.0
            else:
                ap_raw = 50.0
            ap_rows.append(("MULTI", d, ap_raw))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"

        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows, prefix="us_day_")
        _write_splits(splits_path, [
            {"date": s1, "symbol": "MULTI", "numerator": 2.0, "denominator": 1.0, "spin": False},
            {"date": s2, "symbol": "MULTI", "numerator": 3.0, "denominator": 1.0, "spin": False},
        ])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2023-01-03",
        )
        assert report["repair_symbols"] == []
        assert report["spinoff_symbols"] == []
        assert report["anchor_mismatch_symbols"] == []
        assert report["findings"] == []
        assert report["coverage"]["loaded_years"] == [2023, 2024]
        assert report["coverage"]["ap_overlap_symbols"] == 3

        rc = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2023-01-03",
            "--fail-on-findings",
        ])
        assert rc == 0

    def test_detects_unadjusted_split_and_premature_partial_cliff(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-12-31")
        split_aph = "2024-06-12"  # 2:1 split
        split_cliff = "2024-08-19"  # 2:1 split, cliff occurs 10 calendar days early on 2024-08-09

        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))

            # APH: DB never adjusted pre-split (200 before split_aph, 100 from split_aph)
            ap_rows.append(("APH", d, 200.0 if d < split_aph else 100.0))
            db_rows.append(("APH", d, 200.0 if d < split_aph else 100.0))

            # EARLY: DB switched from 200 to 100 on 2024-08-09 (10 calendar days before split_cliff)
            ap_rows.append(("EARLY", d, 200.0 if d < split_cliff else 100.0))
            db_rows.append(("EARLY", d, 200.0 if d < "2024-08-09" else 100.0))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [
            {"date": split_aph, "symbol": "APH", "numerator": 2.0, "denominator": 1.0, "spin": False},
            {"date": split_cliff, "symbol": "EARLY", "numerator": 2.0, "denominator": 1.0, "spin": False},
        ])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
        )
        assert report["repair_symbols"] == ["APH", "EARLY"]
        by_sym = {f["symbol"]: f for f in report["findings"]}
        assert by_sym["APH"]["category"] == "unadjusted_split"
        assert by_sym["EARLY"]["category"] == "premature_partial_cliff"
        assert by_sym["EARLY"]["split_date"] == split_cliff
        assert by_sym["EARLY"]["break_date"] == "2024-08-09"
        assert by_sym["EARLY"]["gap_trading_days"] >= 5

        out_json = tmp_path / "audit.json"
        out_syms = tmp_path / "repair.txt"
        rc = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
            "--output-json", str(out_json),
            "--output-symbols", str(out_syms),
            "--fail-on-findings",
        ])
        assert rc == 1
        assert json.loads(out_json.read_text())["repair_symbols"] == ["APH", "EARLY"]
        assert out_syms.read_text().strip().splitlines() == ["APH", "EARLY"]

        # Simulate repairing both symbols in DB -> rerun exits 0
        conn = sqlite3.connect(str(db_path))
        conn.execute("UPDATE daily_price SET close = 100.0 WHERE symbol IN ('APH', 'EARLY')")
        conn.commit()
        conn.close()

        rc_after = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
            "--fail-on-findings",
        ])
        assert rc_after == 0

    def test_pure_spinoff_vs_mixed_split_and_spinoff_cliff(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-12-31")
        spin_date = "2024-10-01"   # spinoff adjustment factor 1.25 (numerator=1.25, denom=1.0)
        split_date = "2024-05-01"  # 2:1 split

        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))

            # BDX: pure spinoff divergence (DB adjusted for spinoff -> 80 before, 80 after;
            # AP raw is 100 before spin_date, 80 after -> ap_adj_with_spin == 80 everywhere!)
            ap_rows.append(("BDX", d, 100.0 if d < spin_date else 80.0))
            db_rows.append(("BDX", d, 80.0))

            # HON: has spinoff on 2024-10-01 AND unadjusted 2:1 split on 2024-05-01.
            # AP raw: 200 before split_date, 100 in [split_date, spin_date), 80 from spin_date.
            # DB adjusted spinoff properly (80 from split_date onward), but forgot 2:1 split
            # before split_date (160 before split_date).
            # Neither ap_adj_no_spin nor ap_adj_with_spin is 0-breach -> MUST stay in repair_symbols!
            if d < split_date:
                ap_hon = 200.0
                db_hon = 160.0
            elif d < spin_date:
                ap_hon = 100.0
                db_hon = 80.0
            else:
                ap_hon = 80.0
                db_hon = 80.0
            ap_rows.append(("HON", d, ap_hon))
            db_rows.append(("HON", d, db_hon))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [
            {"date": spin_date, "symbol": "BDX", "numerator": 1.25, "denominator": 1.0, "spin": True},
            {"date": split_date, "symbol": "HON", "numerator": 2.0, "denominator": 1.0, "spin": False},
            {"date": spin_date, "symbol": "HON", "numerator": 1.25, "denominator": 1.0, "spin": True},
        ])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
        )
        assert report["spinoff_symbols"] == ["BDX"]
        assert report["repair_symbols"] == ["HON"]
        by_sym = {f["symbol"]: f for f in report["findings"]}
        assert by_sym["BDX"]["category"] == "spinoff_divergence"
        assert by_sym["HON"]["category"] == "unadjusted_split"

        # When filtering to BDX only: default --fail-on-findings exits 0; --include-spinoffs exits 1
        rc_no_spin = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
            "--symbols", "BDX",
            "--fail-on-findings",
        ])
        assert rc_no_spin == 0

        rc_with_spin = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
            "--symbols", "BDX",
            "--fail-on-findings",
            "--include-spinoffs",
        ])
        assert rc_with_spin == 1

    def test_end_date_before_reverse_split_does_not_false_anchor_mismatch(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2025-07-31")
        rev_split_date = "2025-06-10"  # 1:10 reverse split (numerator=1, denominator=10)

        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))
            # Properly adjusted in DB (50 everywhere); AP raw is 5 before split, 50 from split onward
            db_rows.append(("RSPL", d, 50.0))
            ap_rows.append(("RSPL", d, 5.0 if d < rev_split_date else 50.0))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [
            {"date": rev_split_date, "symbol": "RSPL", "numerator": 1.0, "denominator": 10.0, "spin": False},
        ])

        # Truncate --end-date to the day BEFORE the reverse split!
        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
            end_date="2025-06-09",
        )
        assert report["anchor_mismatch_symbols"] == []
        assert report["repair_symbols"] == []
        assert report["findings"] == []

    def test_anchor_mismatch_triggers_exit_1_but_excluded_from_repair_symbols(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-03-29")
        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))
            # Different currency / corporate action mismatch right on anchor date
            db_rows.append(("ADR", d, 200.0))
            ap_rows.append(("ADR", d, 100.0))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
        )
        assert report["anchor_mismatch_symbols"] == ["ADR"]
        assert report["repair_symbols"] == []

        rc = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
            "--fail-on-findings",
        ])
        assert rc == 1

    def test_missing_year_or_spy_trading_days_fails_closed_with_exit_2(self, tmp_path):
        dates_full = _trading_dates("2023-01-03", "2025-06-30")
        db_rows = [("SPY", d, 500.0) for d in dates_full]
        # Drop entire 2024 from AlphaPilot kline!
        ap_rows_missing_year = [
            ("SPY", d, 500.0) for d in dates_full if not d.startswith("2024-")
        ]

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline_missing_year"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows_missing_year)
        _write_splits(splits_path, [])

        with pytest.raises(AuditInputError):
            audit_prices(
                db_path=db_path,
                kline_dir=kline_dir,
                splits_parquet=splits_path,
                start_date="2023-01-03",
            )

        rc = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2023-01-03",
        ])
        assert rc == 2

        # Now provide all 3 years, but truncate 2024 parquet to only H1 2024 (missing H2 SPY days)
        kline_dir_half = tmp_path / "kline_half_year"
        ap_rows_half = [
            ("SPY", d, 500.0)
            for d in dates_full
            if not ("2024-07-01" <= d <= "2024-12-31")
        ]
        _write_yearly_parquets(kline_dir_half, ap_rows_half)

        rc_half = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir_half),
            "--splits-parquet", str(splits_path),
            "--start-date", "2023-01-03",
        ])
        assert rc_half == 2

    def test_nan_split_row_does_not_corrupt_detection_and_is_counted(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-12-31")
        split_date = "2024-06-12"

        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))
            # Unadjusted 2:1 split in DB
            db_rows.append(("BROKEN", d, 200.0 if d < split_date else 100.0))
            ap_rows.append(("BROKEN", d, 200.0 if d < split_date else 100.0))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [
            {"date": "2024-03-01", "symbol": "BROKEN", "numerator": float("nan"), "denominator": 1.0, "spin": False},
            {"date": "2024-04-01", "symbol": "BROKEN", "numerator": 0.0, "denominator": 1.0, "spin": False},
            {"date": split_date, "symbol": "BROKEN", "numerator": 2.0, "denominator": 1.0, "spin": False},
        ])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
        )
        assert report["coverage"]["invalid_split_rows"] == 2
        assert report["repair_symbols"] == ["BROKEN"]
        assert report["findings"][0]["category"] == "unadjusted_split"

    def test_minor_single_day_outlier_reported_transparently_not_repair(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-03-29")
        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))
            # One single day has ~5% deviation (between 0.03 and 0.15)
            db_close = 105.0 if d == "2024-02-15" else 100.0
            db_rows.append(("TINY", d, db_close))
            ap_rows.append(("TINY", d, 100.0))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
        )
        assert report["repair_symbols"] == []
        assert len(report["minor_single_day_outliers"]) == 1
        assert report["minor_single_day_outliers"][0]["symbol"] == "TINY"
        assert report["minor_single_day_outliers"][0]["date"] == "2024-02-15"

    def test_missing_columns_and_missing_spy_fail_closed_exit_2(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-01-31")
        db_path = tmp_path / "no_spy.db"
        _create_market_db(db_path, [("AAPL", d, 180.0) for d in dates])
        kline_dir = tmp_path / "kline"
        _write_yearly_parquets(kline_dir, [("AAPL", d, 180.0) for d in dates])
        splits_path = tmp_path / "splits.parquet"
        _write_splits(splits_path, [])

        # Missing SPY in market.db -> exit 2
        rc_no_spy = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
        ])
        assert rc_no_spy == 2

        # Missing required column in splits.parquet -> exit 2
        bad_splits = tmp_path / "bad_splits.parquet"
        pd.DataFrame({"date": ["2024-01-10"], "symbol": ["AAPL"]}).to_parquet(bad_splits, index=False)
        rc_bad_splits = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(bad_splits),
            "--start-date", "2024-01-02",
        ])
        assert rc_bad_splits == 2

        # Missing required column in kline parquet -> exit 2
        bad_kline_dir = tmp_path / "bad_kline"
        bad_kline_dir.mkdir()
        pd.DataFrame({"datetime": dates, "coin": ["SPY"] * len(dates)}).to_parquet(
            bad_kline_dir / "2024.parquet", index=False
        )
        db_with_spy = tmp_path / "with_spy.db"
        _create_market_db(db_with_spy, [("SPY", d, 500.0) for d in dates])
        rc_bad_kline = main([
            "--db", str(db_with_spy),
            "--kline-dir", str(bad_kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
        ])
        assert rc_bad_kline == 2

    def test_unexplained_scale_mismatch_enters_repair_symbols(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-03-29")
        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 500.0))
            ap_rows.append(("SPY", d, 500.0))
            # Unexplained 2x cliff with NO split record in splits.parquet
            db_rows.append(("MYST", d, 200.0 if d < "2024-02-15" else 100.0))
            ap_rows.append(("MYST", d, 100.0))

        db_path = tmp_path / "test_market.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2024-01-02",
        )
        assert report["repair_symbols"] == ["MYST"]
        assert report["findings"][0]["category"] == "unexplained_scale_mismatch"

    def test_default_end_date_missing_latest_db_spy_year_exits_2(self, tmp_path):
        dates_2025 = _trading_dates("2025-01-02", "2025-12-31")
        dates_2026 = _trading_dates("2026-01-02", "2026-06-30")
        db_rows = [("SPY", d, 500.0) for d in (dates_2025 + dates_2026)]
        # AlphaPilot kline only has 2025.parquet, missing 2026.parquet!
        ap_rows = [("SPY", d, 500.0) for d in dates_2025]

        db_path = tmp_path / "spy_2026.db"
        kline_dir = tmp_path / "kline_2025_only"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [])

        with pytest.raises(AuditInputError):
            audit_prices(
                db_path=db_path,
                kline_dir=kline_dir,
                splits_parquet=splits_path,
                start_date="2025-01-02",
            )

        rc = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2025-01-02",
        ])
        assert rc == 2

    def test_zero_overlap_symbols_fails_closed_with_exit_2(self, tmp_path):
        dates = _trading_dates("2024-01-02", "2024-03-29")
        db_rows = [("SPY", d, 500.0) for d in dates] + [("ONLY_IN_DB", d, 50.0) for d in dates]
        ap_rows = [("SPY", d, 500.0) for d in dates]

        db_path = tmp_path / "zero_overlap.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [])

        with pytest.raises(AuditInputError):
            audit_prices(
                db_path=db_path,
                kline_dir=kline_dir,
                splits_parquet=splits_path,
                start_date="2024-01-02",
                symbols=["ONLY_IN_DB"],
            )

        rc = main([
            "--db", str(db_path),
            "--kline-dir", str(kline_dir),
            "--splits-parquet", str(splits_path),
            "--start-date", "2024-01-02",
            "--symbols", "ONLY_IN_DB",
        ])
        assert rc == 2

    def test_old_split_from_years_ago_does_not_misattribute_recent_cliff(self, tmp_path):
        # Repro of CBSH: 1.05:1 split in 2020-12-01, unexplained 1.05x cliff in 2026-12-01
        dates = _trading_dates("2026-10-01", "2026-12-15")
        db_rows = []
        ap_rows = []
        for d in dates:
            db_rows.append(("SPY", d, 600.0))
            ap_rows.append(("SPY", d, 600.0))
            ap_rows.append(("CBSH", d, 100.0))
            db_rows.append(("CBSH", d, 105.0 if d < "2026-12-01" else 100.0))

        db_path = tmp_path / "cbsh.db"
        kline_dir = tmp_path / "kline"
        splits_path = tmp_path / "splits.parquet"
        _create_market_db(db_path, db_rows)
        _write_yearly_parquets(kline_dir, ap_rows)
        _write_splits(splits_path, [
            {"date": "2020-12-01", "symbol": "CBSH", "numerator": 1.05, "denominator": 1.0, "spin": False},
        ])

        report = audit_prices(
            db_path=db_path,
            kline_dir=kline_dir,
            splits_parquet=splits_path,
            start_date="2026-10-01",
        )
        assert report["repair_symbols"] == ["CBSH"]
        assert len(report["findings"]) == 1
        finding = report["findings"][0]
        assert finding["category"] == "unexplained_scale_mismatch"
        assert finding.get("split_date") is None


