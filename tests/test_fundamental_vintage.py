"""Tests for MarketStore fundamental vintage: change-only append write +
strict/approximate read interfaces (T5, R7/R8)."""
import json
import sqlite3

import pytest

from src.data.market_store import MarketStore
from terminal.prosperity.config import DATE_REMOVING_REPAIRS


@pytest.fixture
def tmp_store(tmp_path):
    """Create a fresh MarketStore backed by a temp DB."""
    db_path = tmp_path / "test_market.db"
    s = MarketStore(db_path=db_path)
    yield s
    s.close()


def _seed_income_current(store, symbol, fiscal, accepted, revenue, filing=None):
    """走真实 upsert_income 落 income_quarterly（current 表），使 approximate_as_reported
    测试读到的是货真价实的 current-table 内容而非直插桩数据。"""
    store.upsert_income(symbol, [{
        "date": fiscal,
        "acceptedDate": accepted,
        "filingDate": filing,
        "revenue": revenue,
    }])


def test_change_only_append(tmp_store):
    row = {"date": "2026-06-30", "revenue": 100, "acceptedDate": "2026-08-01 16:00:00"}
    assert tmp_store.record_vintage("AAPL", "income", [row], "2026-08-24T10:00:00Z", "latest_known") == 1
    assert tmp_store.record_vintage("AAPL", "income", [row], "2026-08-31T10:00:00Z", "latest_known") == 0


def test_record_vintage_rejects_pure_date_observed_at(tmp_store):
    with pytest.raises(ValueError):
        tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 1}],
                                 "2026-08-24", "latest_known")     # R3-m2：写入侧强制 timestamp


def test_restatement_two_versions_coexist(tmp_store):
    tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 100}], "2026-08-24T10:00:00Z", "latest_known")
    tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 95}], "2026-09-07T10:00:00Z", "revised")
    assert tmp_store.known_as_of("AAPL", "income", "2026-08-30")[0]["revenue"] == 100   # 纯日期→当日 23:59:59.999999Z
    new = tmp_store.known_as_of("AAPL", "income", "2026-09-08")[0]
    assert new["revenue"] == 95 and new["_vintage_quality"] == "revised"


def test_pure_date_asof_includes_same_day_observation(tmp_store):
    # R3-m2 边界：as_of="2026-08-24" 必须包含当日 10:00 的观测（规范化到当日末尾）
    tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 100}], "2026-08-24T10:00:00Z", "latest_known")
    assert tmp_store.known_as_of("AAPL", "income", "2026-08-24")[0]["revenue"] == 100


def test_known_as_of_before_golive_returns_empty_not_fallback(tmp_store):
    tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 100}], "2026-08-24T10:00:00Z", "latest_known")
    assert tmp_store.known_as_of("AAPL", "income", "2026-08-01") == []


def test_same_day_double_revision_both_stored(tmp_store):
    # R2-P2-2：同一天两版不同值 → 两行并存（timestamp 主键不撞）
    tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
                             "2026-09-07T10:00:00Z", "revised")
    n = tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 96}],
                                 "2026-09-07T18:30:00Z", "revised")
    assert n == 1
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-07T12:00:00Z")[0]["revenue"] == 100
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-08")[0]["revenue"] == 96


def test_approximate_reads_current_and_is_tagged(tmp_store):
    _seed_income_current(tmp_store, "AMAT", fiscal="2026-06-30",
                         accepted="2026-08-13 16:03:36", revenue=7)   # helper: 走现有 upsert_income
    out = tmp_store.approximate_as_reported("AMAT", "income", "2026-08-20")
    assert out["approximate"] is True and out["rows"][0]["revenue"] == 7
    assert tmp_store.approximate_as_reported("AMAT", "income", "2026-08-01")["rows"] == []


def test_approximate_uses_filing_date_when_accepted_date_missing(tmp_store):
    _seed_income_current(tmp_store, "AMAT", fiscal="2026-06-30",
                         accepted=None, filing="2026-08-13", revenue=7)
    assert tmp_store.approximate_as_reported(
        "AMAT", "income", "2026-08-20")["rows"][0]["revenue"] == 7
    assert tmp_store.approximate_as_reported(
        "AMAT", "income", "2026-08-01")["rows"] == []


def test_batch_duplicate_fiscal_date_rejected_atomically(tmp_store):
    # Fix-round-1 Finding 1: two rows in the SAME call mapping to the same
    # (symbol, statement, fiscal_date, observed_at) PK must be rejected
    # BEFORE any write — whole batch atomically, not silently resolved by
    # letting the second row clobber the first via INSERT OR REPLACE.
    rows = [
        {"date": "2026-06-30", "revenue": 100},
        {"date": "2026-06-30", "revenue": 200},
    ]
    with pytest.raises(ValueError):
        tmp_store.record_vintage("AAPL", "income", rows, "2026-08-24T10:00:00Z", "latest_known")
    assert tmp_store.known_as_of("AAPL", "income", "2026-08-24") == []


def test_pure_date_asof_boundary_includes_exact_end_of_day_timestamp(tmp_store):
    # Fix-round-1 Finding 2: a vintage observed at exactly "<date>T23:59:59Z"
    # (no fractional seconds) must still be included under a pure-date as_of.
    # The naive inclusive comparison against "<date>T23:59:59.999999Z"
    # excluded it (lexicographically "Z" > "."); the fix compares with an
    # exclusive next-day bound instead.
    tmp_store.record_vintage("AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
                             "2026-08-24T23:59:59Z", "latest_known")
    assert tmp_store.known_as_of("AAPL", "income", "2026-08-24")[0]["revenue"] == 100


def test_batch_identical_duplicate_rows_deduped_not_rejected(tmp_store):
    # Fix-round-2 Finding 1: two BYTE-IDENTICAL rows for the same fiscal_date
    # in one batch (idempotent upstream retry / paginated-response overlap)
    # must NOT hard-fail the whole batch — they fall through to the existing
    # change-only hash-skip and get deduped, counted once. Only a fiscal_date
    # collision with DIFFERING content (see
    # test_batch_duplicate_fiscal_date_rejected_atomically) is an error.
    row = {"date": "2026-06-30", "revenue": 100}
    n = tmp_store.record_vintage("AAPL", "income", [row, dict(row)],
                                 "2026-08-24T10:00:00Z", "latest_known")
    assert n == 1
    assert tmp_store.known_as_of("AAPL", "income", "2026-08-24")[0]["revenue"] == 100


def _seed_archive(store: MarketStore, *, symbol: str, source_table: str,
                  original_date: str, archived_at: str, reason: str,
                  context, operation_id: str = "op-1") -> None:
    ctx_str = context if isinstance(context, str) else json.dumps(context)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO fundamental_current_archive "
            "(operation_id, archived_at, source_table, symbol, original_date, "
            "reason, context, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (operation_id, archived_at, source_table, symbol.upper(),
             original_date, reason, ctx_str, "{}"),
        )


def _insert_raw_vintage(store: MarketStore, *, symbol: str, statement: str,
                        fiscal_date: str, observed_at: str, payload: dict,
                        quality: str = "latest_known") -> None:
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO fundamental_vintage "
            "(symbol, statement, fiscal_date, observed_at, filing_date, "
            "accepted_date, content_hash, vintage_quality, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (symbol.upper(), statement, fiscal_date, observed_at,
             payload.get("filingDate"), payload.get("acceptedDate"),
             f"hash-{observed_at}", quality, payload_json),
        )


# ---- UTC timestamp semantics & boundary tests ----

def test_utc_midnight_plus0000_does_not_leak_into_prior_pure_date(tmp_store):
    # "+00:00" sorts before "Z" byte-wise ('+' 0x2B < 'Z' 0x5A); must compare UTC instants.
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
        "2026-09-20T00:00:00+00:00", "latest_known",
    )
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-19") == []
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-20")[0]["revenue"] == 100


def test_utc_same_day_microsecond_ordering_plus0000_vs_z(tmp_store):
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
        "2026-09-20T10:00:00Z", "latest_known",
    )
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 200}],
        "2026-09-20T10:00:00.500000+00:00", "revised",
    )
    rows = tmp_store.known_as_of("AAPL", "income", "2026-09-20")
    assert len(rows) == 1
    assert rows[0]["revenue"] == 200
    assert rows[0]["_observed_at"] == "2026-09-20T10:00:00.500000+00:00"


def test_utc_same_instant_tiebreak_is_deterministic_across_insert_order(tmp_path):
    s1 = MarketStore(db_path=tmp_path / "m1.db")
    s2 = MarketStore(db_path=tmp_path / "m2.db")
    try:
        r_plus = {"date": "2026-06-30", "revenue": 111}
        r_z = {"date": "2026-06-30", "revenue": 222}
        _insert_raw_vintage(
            s1, symbol="AAPL", statement="income", fiscal_date="2026-06-30",
            observed_at="2026-09-20T10:00:00+00:00", payload=r_plus,
        )
        _insert_raw_vintage(
            s1, symbol="AAPL", statement="income", fiscal_date="2026-06-30",
            observed_at="2026-09-20T10:00:00Z", payload=r_z,
        )
        # Insert in opposite order in s2
        _insert_raw_vintage(
            s2, symbol="AAPL", statement="income", fiscal_date="2026-06-30",
            observed_at="2026-09-20T10:00:00Z", payload=r_z,
        )
        _insert_raw_vintage(
            s2, symbol="AAPL", statement="income", fiscal_date="2026-06-30",
            observed_at="2026-09-20T10:00:00+00:00", payload=r_plus,
        )
        out1 = s1.known_as_of("AAPL", "income", "2026-09-20")
        out2 = s2.known_as_of("AAPL", "income", "2026-09-20")
        assert out1 == out2
        assert len(out1) == 1
    finally:
        s1.close()
        s2.close()


def test_utc_non_utc_offsets_stored_and_queried(tmp_store):
    # 2026-09-20T01:00:00+02:00 == 2026-09-19T23:00:00Z
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-03-31", "revenue": 100}],
        "2026-09-20T01:00:00+02:00", "latest_known",
    )
    # 2026-09-19T22:30:00-02:00 == 2026-09-20T00:30:00Z
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 200}],
        "2026-09-19T22:30:00-02:00", "latest_known",
    )
    # Pure date 2026-09-19 (< 2026-09-20T00:00:00Z) sees only 2026-03-31
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "income", "2026-09-19")] == ["2026-03-31"]
    # Query with -02:00 offset matching exact instant 2026-09-19T23:00:00Z
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "income", "2026-09-19T21:00:00-02:00")] == ["2026-03-31"]
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-19T20:59:59-02:00") == []
    # Query with +02:00 offset matching exact instant 2026-09-20T00:30:00Z
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "income", "2026-09-20T02:30:00+02:00")] == [
        "2026-03-31", "2026-06-30",
    ]
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "income", "2026-09-20T02:29:59+02:00")] == ["2026-03-31"]
    # Lowercase 'z' suffix is also supported
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "income", "2026-09-20T00:30:00z")] == [
        "2026-03-31", "2026-06-30",
    ]


def test_pure_date_exclusive_vs_full_timestamp_inclusive_boundaries(tmp_store):
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
        "2026-09-20T00:00:00Z", "latest_known",
    )
    # Pure date "2026-09-19" uses exclusive < 2026-09-20T00:00:00Z
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-19") == []
    # Full timestamp uses inclusive <=
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-20T00:00:00Z")[0]["revenue"] == 100
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-20T00:00:00+00:00")[0]["revenue"] == 100

    # Same boundary rule applies to archive repair timestamps
    _seed_archive(
        tmp_store, symbol="AAPL", source_table="income_quarterly",
        original_date="2026-06-30", archived_at="2026-09-21T00:00:00+00:00",
        reason="reviewed_fiscal_repair", context={"plan": {"keep_date": "2026-07-01"}},
    )
    # Pure date "2026-09-20" uses exclusive < 2026-09-21T00:00:00Z -> repair not yet effective
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-20")[0]["revenue"] == 100
    # Full timestamp "2026-09-21T00:00:00Z" uses inclusive <= -> repair effective
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-21T00:00:00Z") == []


# ---- Fail-closed validation tests ----

@pytest.mark.parametrize("statement,observed_at", [
    ("metrics", "2026-09-20"),
    ("income", "2026-09-20T10:00:00"),
    ("income", "2026-02-30"),
    ("income", ""),
])
def test_known_as_of_fail_closed_invalid_inputs(tmp_store, statement, observed_at):
    with pytest.raises(ValueError):
        tmp_store.known_as_of("AAPL", statement, observed_at)


def test_known_as_of_fail_closed_naive_stored_vintage_timestamp(tmp_store):
    _insert_raw_vintage(
        tmp_store, symbol="AAPL", statement="income", fiscal_date="2026-06-30",
        observed_at="2026-09-20T10:00:00", payload={"date": "2026-06-30", "revenue": 100},
    )
    with pytest.raises(ValueError, match="UTC offset"):
        tmp_store.known_as_of("AAPL", "income", "2026-09-21")


def test_known_as_of_fail_closed_naive_stored_archive_timestamp(tmp_store):
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
        "2026-09-10T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="AAPL", source_table="income_quarterly",
        original_date="2026-06-30", archived_at="2026-09-15T10:00:00",
        reason="reviewed_fiscal_repair", context={"plan": {}},
    )
    with pytest.raises(ValueError, match="UTC offset"):
        tmp_store.known_as_of("AAPL", "income", "2026-09-20")


def test_known_as_of_fail_closed_missing_archive_table_in_readonly_db(tmp_path):
    db_path = tmp_path / "legacy_no_archive.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE fundamental_vintage ("
        "symbol TEXT NOT NULL, statement TEXT NOT NULL, fiscal_date TEXT NOT NULL, "
        "observed_at TEXT NOT NULL, filing_date TEXT, accepted_date TEXT, "
        "content_hash TEXT NOT NULL, vintage_quality TEXT NOT NULL, payload TEXT NOT NULL, "
        "PRIMARY KEY (symbol, statement, fiscal_date, observed_at))"
    )
    conn.execute(
        "INSERT INTO fundamental_vintage VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?)",
        ("AAPL", "income", "2026-06-30", "2026-09-10T10:00:00Z", "h1", "latest_known",
         json.dumps({"date": "2026-06-30", "revenue": 100})),
    )
    conn.commit()
    conn.close()

    ro = MarketStore(db_path=db_path, read_only=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro.known_as_of("AAPL", "income", "2026-09-20")
    finally:
        ro.close()


@pytest.mark.parametrize("reason,bad_context", [
    ("equivalent_fiscal_alias", ""),
    ("reviewed_fiscal_repair", "{corrupt"),
    ("reviewed_identity_update", ""),
    ("reviewed_identity_update", "{corrupt"),
])
def test_known_as_of_fail_closed_corrupt_archive_context(tmp_store, reason, bad_context):
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2026-06-30", "revenue": 100}],
        "2026-09-10T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="AAPL", source_table="income_quarterly",
        original_date="2026-06-30", archived_at="2026-09-15T10:00:00Z",
        reason=reason, context=bad_context,
    )
    with pytest.raises(json.JSONDecodeError):
        tmp_store.known_as_of("AAPL", "income", "2026-09-20")


# ---- Archive repair replay semantics ----

@pytest.mark.parametrize("reason", [
    "equivalent_fiscal_alias",
    "reviewed_fiscal_repair",
    "reviewed_monthly_row_removed",
])
def test_date_removing_repairs_timing_and_single_table_scope(tmp_store, reason):
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2025-09-30", "revenue": 100}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    tmp_store.record_vintage(
        "AAPL", "balance", [{"date": "2025-09-30", "totalAssets": 500}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="AAPL", source_table="income_quarterly",
        original_date="2025-09-30", archived_at="2026-09-15T12:00:00+00:00",
        reason=reason, context={},
    )
    # Before repair: still visible in income
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "income", "2026-09-15T11:59:59Z")] == ["2025-09-30"]
    # At exact repair timestamp: removed from income
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-15T12:00:00Z") == []
    # After repair (pure date): removed from income
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-16") == []
    # Single-table scope: balance is untouched
    assert [r["date"] for r in tmp_store.known_as_of("AAPL", "balance", "2026-09-16")] == ["2025-09-30"]


@pytest.mark.parametrize("restore_reason,restore_ctx", [
    ("equivalent_fiscal_alias", {"keep_date": "2024-09-30"}),
    ("reviewed_fiscal_repair", {"plan": {"keep_date": "2024-09-30"}}),
])
def test_keep_date_restores_previously_removed_date(tmp_store, restore_reason, restore_ctx):
    tmp_store.record_vintage(
        "BIP", "income",
        [{"date": "2024-09-30", "revenue": 100}, {"date": "2024-10-01", "revenue": 101}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    # First repair removes 2024-09-30 in favor of 2024-10-01
    _seed_archive(
        tmp_store, symbol="BIP", source_table="income_quarterly",
        original_date="2024-09-30", archived_at="2026-09-10T10:00:00Z",
        reason="equivalent_fiscal_alias", context={"keep_date": "2024-10-01"},
        operation_id="op-1",
    )
    # Later repair flips back: removes 2024-10-01 and keeps 2024-09-30
    _seed_archive(
        tmp_store, symbol="BIP", source_table="income_quarterly",
        original_date="2024-10-01", archived_at="2026-10-10T10:00:00Z",
        reason=restore_reason, context=restore_ctx,
        operation_id="op-2",
    )
    assert [r["date"] for r in tmp_store.known_as_of("BIP", "income", "2026-09-05")] == ["2024-09-30", "2024-10-01"]
    assert [r["date"] for r in tmp_store.known_as_of("BIP", "income", "2026-09-20")] == ["2024-10-01"]
    assert [r["date"] for r in tmp_store.known_as_of("BIP", "income", "2026-10-10")] == ["2024-09-30"]


def test_reobserved_after_removal_resurrects_date(tmp_store):
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2025-09-30", "revenue": 100}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="AAPL", source_table="income_quarterly",
        original_date="2025-09-30", archived_at="2026-09-10T10:00:00Z",
        reason="equivalent_fiscal_alias", context={},
    )
    # Re-observed at exact archived_at instant (seen == gone[day] -> not dropped)
    tmp_store.record_vintage(
        "AAPL", "income", [{"date": "2025-09-30", "revenue": 105}],
        "2026-09-10T10:00:00+00:00", "revised",
    )
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-09")[0]["revenue"] == 100
    assert tmp_store.known_as_of("AAPL", "income", "2026-09-10")[0]["revenue"] == 105
    # Also test strictly later re-observation
    tmp_store.record_vintage(
        "AAPL", "balance", [{"date": "2025-09-30", "totalAssets": 500}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="AAPL", source_table="balance_sheet_quarterly",
        original_date="2025-09-30", archived_at="2026-09-10T10:00:00Z",
        reason="reviewed_fiscal_repair", context={},
    )
    tmp_store.record_vintage(
        "AAPL", "balance", [{"date": "2025-09-30", "totalAssets": 550}],
        "2026-09-20T10:00:00Z", "revised",
    )
    assert tmp_store.known_as_of("AAPL", "balance", "2026-09-15") == []
    assert tmp_store.known_as_of("AAPL", "balance", "2026-09-20")[0]["totalAssets"] == 550


def test_reviewed_identity_update_cross_statement_lowercase_and_filters(tmp_store):
    raw_cf = {
        "date": "2024-10-30",
        "acceptedDate": "2024-11-01 16:00:00",
        "reportedCurrency": "USD",
        "freeCashFlow": 777,
    }
    tmp_store.record_vintage("AEM", "cashflow", [raw_cf], "2026-09-01T10:00:00Z", "latest_known")
    # Archive lives on income_quarterly, yet applies symbol-wide across all 3 statements
    _seed_archive(
        tmp_store, symbol="AEM", source_table="income_quarterly",
        original_date="2024-10-30", archived_at="2026-10-10T07:00:00+00:00",
        reason="reviewed_identity_update",
        context={"plan": {"changes": {"date": "2024-09-30"}}},
        operation_id="op-aem",
    )
    # Period-only update (CRH pattern): must NOT alter date
    tmp_store.record_vintage(
        "CRH", "income", [{"date": "2025-09-30", "period": "Q2", "revenue": 300}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="CRH", source_table="income_quarterly",
        original_date="2025-09-30", archived_at="2026-10-10T07:00:00Z",
        reason="reviewed_identity_update",
        context={"plan": {"changes": {"period": "Q3"}}},
        operation_id="op-crh",
    )
    # Non-statement table (metrics_quarterly) rename must be ignored
    tmp_store.record_vintage(
        "TECK", "income", [{"date": "2025-03-31", "revenue": 400}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="TECK", source_table="metrics_quarterly",
        original_date="2025-03-31", archived_at="2026-10-10T07:00:00Z",
        reason="reviewed_identity_update",
        context={"plan": {"changes": {"date": "2025-04-01"}}},
        operation_id="op-teck-metrics",
    )

    # Before rename: lowercase symbol query returns raw date
    before = tmp_store.known_as_of("aem", "cashflow", "2026-10-09")
    assert len(before) == 1
    assert before[0]["date"] == "2024-10-30"

    # After rename: lowercase symbol query applies cross-statement rename & preserves fields
    after = tmp_store.known_as_of("aem", "cashflow", "2026-10-10")
    assert len(after) == 1
    assert after[0]["date"] == "2024-09-30"
    assert after[0]["acceptedDate"] == "2024-11-01 16:00:00"
    assert after[0]["reportedCurrency"] == "USD"
    assert after[0]["freeCashFlow"] == 777
    assert after[0]["_vintage_quality"] == "latest_known"
    assert after[0]["_observed_at"] == "2026-09-01T10:00:00Z"

    # CRH period-only update leaves date unchanged
    assert tmp_store.known_as_of("crh", "income", "2026-10-11")[0]["date"] == "2025-09-30"
    # metrics_quarterly archive does not affect income
    assert tmp_store.known_as_of("teck", "income", "2026-10-11")[0]["date"] == "2025-03-31"


def test_rename_target_collision_tiebreak_and_delete_before_rename(tmp_store):
    # Case 1: equal seen (Z vs +00:00) -> native target-date row beats renamed row
    # Use a forward rename (2024-08-30 -> 2024-09-30) so the renamed row arrives
    # FIRST in SQL ORDER BY fiscal_date, forcing the tie-break rule to actually fire.
    tmp_store.record_vintage(
        "AEM", "income", [{"date": "2024-08-30", "revenue": 111}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    tmp_store.record_vintage(
        "AEM", "income", [{"date": "2024-09-30", "revenue": 222}],
        "2026-09-01T10:00:00+00:00", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="AEM", source_table="income_quarterly",
        original_date="2024-08-30", archived_at="2026-10-10T07:00:00Z",
        reason="reviewed_identity_update",
        context={"plan": {"changes": {"date": "2024-09-30"}}},
    )
    tie = tmp_store.known_as_of("AEM", "income", "2026-10-10")
    assert len(tie) == 1
    assert tie[0]["date"] == "2024-09-30"
    assert tie[0]["revenue"] == 222

    # Case 2: newer seen on renamed row beats older native target-date row
    tmp_store.record_vintage(
        "AEM", "income", [{"date": "2024-08-30", "revenue": 333}],
        "2026-09-05T10:00:00Z", "revised",
    )
    newer = tmp_store.known_as_of("AEM", "income", "2026-10-10")
    assert len(newer) == 1
    assert newer[0]["date"] == "2024-09-30"
    assert newer[0]["revenue"] == 333

    # Case 3: delete-before-rename — removed raw date is dropped even if renamed
    tmp_store.record_vintage(
        "BIP", "income", [{"date": "2024-10-30", "revenue": 444}],
        "2026-09-01T10:00:00Z", "latest_known",
    )
    _seed_archive(
        tmp_store, symbol="BIP", source_table="income_quarterly",
        original_date="2024-10-30", archived_at="2026-09-15T10:00:00Z",
        reason="reviewed_fiscal_repair", context={},
        operation_id="op-del",
    )
    _seed_archive(
        tmp_store, symbol="BIP", source_table="income_quarterly",
        original_date="2024-10-30", archived_at="2026-10-10T10:00:00Z",
        reason="reviewed_identity_update",
        context={"plan": {"changes": {"date": "2024-09-30"}}},
        operation_id="op-ren",
    )
    assert tmp_store.known_as_of("BIP", "income", "2026-10-15") == []


def test_date_removing_repairs_constant_matches_prosperity_config():
    assert MarketStore._DATE_REMOVING_REPAIRS == DATE_REMOVING_REPAIRS
