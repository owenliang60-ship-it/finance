"""Weekly CLI tests use only local fixtures and injected Telegram senders."""
from __future__ import annotations

from datetime import date, datetime
import json
from unittest.mock import Mock

import pytest

from scripts import theme_crowding_weekly as cli
from src.data.prosperity_delivery import read_ledger, write_ledger


AS_OF = "2026-12-11"
SATURDAY = datetime(2026, 12, 12, 21)
WEDNESDAY = datetime(2026, 12, 9, 21)


@pytest.mark.parametrize(("day", "expected"), [
    (datetime(2026, 12, 12, 21), date(2026, 12, 11)),
    (datetime(2026, 12, 13, 21), date(2026, 12, 11)),
    (datetime(2026, 12, 11, 21), date(2026, 12, 4)),
    (WEDNESDAY, date(2026, 12, 4)),
    (datetime(2026, 4, 4, 21), date(2026, 4, 2)),
    (datetime(2027, 3, 27, 21), date(2027, 3, 25)),
    (datetime(2028, 4, 15, 21), date(2028, 4, 13)),
    (datetime(2026, 12, 26, 21), date(2026, 12, 24)),
    (datetime(2026, 11, 28, 21), date(2026, 11, 27)),  # early close is still a session
])
def test_expected_report_week_end(day, expected):
    assert cli.expected_week_end(day) == expected


def _summary(as_of, n_baskets: int = 36):
    return {
        "as_of": as_of,
        "signals": {},
        "baskets": {f"B{i:02d}": {"name": f"B{i:02d}"} for i in range(n_baskets)},
        "members": {},
        "counts": {"unknown_asof": 0, "unadmitted_triggered": 0},
    }


@pytest.fixture
def weekly_run(tmp_path, monkeypatch):
    market_db = tmp_path / "test.db"
    market_db.touch()
    delivery_dir = tmp_path / "delivery"
    archive = delivery_dir / "out" / AS_OF
    html = archive / f"theme_crowding_weekly_{AS_OF}.html"
    get_day = Mock(return_value=AS_OF)
    monkeypatch.setattr(cli, "_latest_trading_day", get_day)

    def compute(db_path, prev_summary_loader):
        assert db_path == market_db
        as_of = get_day.return_value
        return {"as_of": as_of}, _summary(as_of)

    calculator = Mock(side_effect=compute)
    senders = Mock()
    senders.document.return_value = True
    senders.message.return_value = True
    monkeypatch.setattr(cli, "render_dashboard_html", lambda _: "<html>weekly report</html>")

    def run(*args, now=SATURDAY):
        return cli.run(
            ["--market-db", str(market_db), "--delivery-dir", str(delivery_dir), *args],
            now=now, compute=calculator, send_document=senders.document, send_message=senders.message,
        )

    return run, calculator, senders, get_day, delivery_dir, html


@pytest.mark.parametrize(("now", "latest"), [(SATURDAY, "2026-12-10"), (WEDNESDAY, "2026-12-07")])
def test_partial_week_blocks_before_even_a_complete_ledger(weekly_run, now, latest):
    run, compute, senders, get_day, delivery, _ = weekly_run
    get_day.return_value = latest
    write_ledger(delivery, {"as_of": latest, "items": {"document": {"sent_at": "a"}, "message": {"sent_at": "b"}}})
    assert run(now=now) == 3
    compute.assert_not_called()
    assert senders.mock_calls == []


def test_dry_run_allows_partial_week_without_sending_or_writing_ledger(weekly_run, capsys):
    run, compute, senders, get_day, delivery, _ = weekly_run
    get_day.return_value = "2026-12-07"
    assert run("--dry-run", now=WEDNESDAY) == 0
    output = delivery / "dry-run" / get_day.return_value
    assert (output / f"theme_crowding_weekly_{get_day.return_value}.html").is_file()
    assert json.loads((output / "summary.json").read_text()) == _summary(get_day.return_value)
    assert not (delivery / "out").exists() and not (delivery / "ledger").exists()
    assert "expected=2026-12-04" in capsys.readouterr().out
    compute.assert_called_once()
    assert senders.mock_calls == []


def test_explicit_partial_week_override(weekly_run):
    run, _, senders, get_day, delivery, _ = weekly_run
    get_day.return_value = "2026-12-07"
    assert run("--allow-partial-week", now=WEDNESDAY) == 0
    partial_root = delivery / "partial"
    assert (partial_root / "2026-12-07" / "theme_crowding_weekly_2026-12-07.html").is_file()
    assert set(read_ledger(partial_root, get_day.return_value)["items"]) == {"document", "message"}
    assert not (delivery / "out").exists()
    assert not (delivery / "ledger").exists()
    assert len(senders.mock_calls) == 2


def test_first_publish_archives_before_sending_and_writes_each_ledger_item(weekly_run):
    run, compute, senders, _, delivery, html = weekly_run

    def send_document(path, *, caption, channel, timeout):
        assert path == str(html) and channel == "group" and timeout == 300
        assert caption == f"主题拥挤度周报 {AS_OF}（36 组）"
        assert html.read_text() == "<html>weekly report</html>"
        assert json.loads(html.with_name("summary.json").read_text()) == _summary(AS_OF)
        assert read_ledger(delivery, AS_OF)["items"] == {}
        return True

    def send_message(text, *, channel):
        assert "本周无重点信号" in text and channel == "group"
        assert set(read_ledger(delivery, AS_OF)["items"]) == {"document"}
        return True

    senders.document.side_effect = send_document
    senders.message.side_effect = send_message
    assert run() == 0
    assert [call[0] for call in senders.mock_calls] == ["document", "message"]
    assert set(read_ledger(delivery, AS_OF)["items"]) == {"document", "message"}
    assert not list(html.parent.parent.glob(".weekly-*"))
    compute.assert_called_once()


@pytest.mark.parametrize("failure", ["document", "message"])
def test_retries_from_archive_only_send_missing_items(weekly_run, failure):
    run, compute, senders, _, delivery, html = weekly_run
    getattr(senders, failure).return_value = False
    assert run() == 7
    assert html.is_file()
    status = read_ledger(delivery, AS_OF)["items"]
    assert set(status) == ({"document"} if failure == "message" else set())
    if failure == "document":
        senders.message.assert_not_called()

    archive_mtime = html.stat().st_mtime_ns
    compute.side_effect = AssertionError("archive must be reused")
    senders.reset_mock()
    getattr(senders, failure).return_value = True
    assert run() == 0
    assert [call[0] for call in senders.mock_calls] == (["message"] if failure == "message" else ["document", "message"])
    assert set(read_ledger(delivery, AS_OF)["items"]) == {"document", "message"}

    senders.reset_mock()
    assert run() == 0
    assert senders.mock_calls == []
    assert html.stat().st_mtime_ns == archive_mtime
    compute.assert_called_once()


def test_force_resends_original_archive_and_preserves_partial_retry(weekly_run):
    run, compute, senders, _, delivery, html = weekly_run
    assert run() == 0
    mtime = html.stat().st_mtime_ns
    senders.reset_mock()
    compute.side_effect = AssertionError("force must reuse the archived report")
    assert run("--force") == 0
    assert [call[0] for call in senders.mock_calls] == ["document", "message"]
    assert html.stat().st_mtime_ns == mtime
    compute.assert_called_once()

    senders.message.return_value = False
    assert run("--force") == 7
    assert set(read_ledger(delivery, AS_OF)["items"]) == {"document"}
    senders.reset_mock()
    senders.message.return_value = True
    assert run() == 0
    assert [call[0] for call in senders.mock_calls] == ["message"]


def test_archive_size_limit_is_bytes_and_stops_before_delivering(weekly_run, monkeypatch):
    run, _, senders, _, delivery, html = weekly_run
    monkeypatch.setattr(cli, "HTML_LIMIT_BYTES", 8)
    monkeypatch.setattr(cli, "render_dashboard_html", lambda _: "测" * 3)
    assert run() == 6
    assert not html.exists() and not (delivery / "ledger").exists()
    assert senders.mock_calls == []


def test_uses_latest_complete_archive_strictly_before_report_date(weekly_run):
    run, compute, _, _, delivery, _ = weekly_run
    for day, complete in [("2026-11-27", True), ("2026-12-04", True), ("2026-12-06", False), ("2026-12-18", True)]:
        folder = delivery / "out" / day
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text(json.dumps(_summary(day)))
        if complete:
            (folder / f"theme_crowding_weekly_{day}.html").touch()

    def inspect_previous(db_path, prev_summary_loader):
        assert prev_summary_loader(AS_OF)["as_of"] == "2026-12-04"
        return {"as_of": AS_OF}, _summary(AS_OF)

    compute.side_effect = inspect_previous
    assert run() == 0


def test_calendar_mismatch_between_preflight_and_computation_blocks_publish(weekly_run):
    run, compute, senders, _, _, html = weekly_run
    compute.side_effect = None
    compute.return_value = {"as_of": "2026-12-10"}, _summary("2026-12-10")
    assert run() == 3
    assert senders.mock_calls == [] and not html.exists()


def test_cli_errors_and_missing_database(weekly_run, tmp_path):
    run, compute, senders, _, _, html = weekly_run
    assert run("--no-such-option") == 4
    assert run("--force") == 4
    assert run("--delivery-dir", str(tmp_path / "test.db")) == 4
    assert run("--market-db", str(tmp_path / "absent.db")) == 6
    assert not html.exists() and senders.mock_calls == []
    compute.assert_not_called()


def test_atomic_archive_discards_staged_files_on_write_error(weekly_run, monkeypatch):
    run, _, senders, _, _, html = weekly_run
    original_sync = cli.os.fsync
    presync = Mock(side_effect=[None, OSError("disk full")])
    monkeypatch.setattr(cli.os, "fsync", presync)
    try:
        assert run() == 6
    finally:
        monkeypatch.setattr(cli.os, "fsync", original_sync)
    assert not html.parent.exists()
    assert not list(html.parent.parent.glob(".weekly-*"))
    assert senders.mock_calls == []


def test_default_senders_loaded_at_runtime_use_group(weekly_run, monkeypatch, tmp_path):
    from src import telegram_bot

    _, compute, senders, _, delivery, _ = weekly_run
    monkeypatch.setattr(telegram_bot, "send_document", senders.document)
    monkeypatch.setattr(telegram_bot, "send_message", senders.message)
    assert cli.run([
        "--market-db", str(tmp_path / "test.db"), "--delivery-dir", str(delivery),
    ], now=SATURDAY, compute=compute) == 0
    assert [call.kwargs["channel"] for call in senders.mock_calls] == ["group", "group"]


def test_dry_run_recomputes_when_preview_exists(weekly_run):
    run, compute, senders, _, _, _ = weekly_run
    assert run("--dry-run") == 0
    assert run("--dry-run") == 0
    assert compute.call_count == 2
    assert senders.mock_calls == []


def test_message_markdown_failure_falls_back_to_plaintext_and_preserves_document_ledger(weekly_run):
    run, _, senders, _, delivery, _ = weekly_run
    calls = []

    def send_msg(text, **kwargs):
        calls.append(kwargs)
        return kwargs.get("parse_mode", "Markdown") is None

    senders.message.side_effect = send_msg
    assert run() == 0
    assert calls == [
        {"channel": "group"},
        {"channel": "group", "parse_mode": None, "max_retries": 1},
    ]
    assert set(read_ledger(delivery, AS_OF)["items"]) == {"document", "message"}
    assert senders.document.call_count == 1

    # When both Markdown and plaintext fail -> exit 7 and keep document ledger without resending document on retry
    senders.reset_mock()
    calls.clear()
    senders.message.side_effect = lambda _t, **kw: (calls.append(kw), False)[1]
    assert run("--force") == 7
    assert calls == [
        {"channel": "group"},
        {"channel": "group", "parse_mode": None, "max_retries": 1},
    ]
    assert set(read_ledger(delivery, AS_OF)["items"]) == {"document"}
    assert senders.document.call_count == 1

    senders.reset_mock()
    senders.message.side_effect = None
    senders.message.return_value = True
    assert run() == 0
    assert senders.document.call_count == 0
    assert senders.message.call_count == 1


def test_partial_week_and_official_week_same_as_of_are_fully_isolated(weekly_run):
    run, compute, senders, get_day, delivery, _ = weekly_run
    # 1. Friday 2026-12-25 (NYSE closed): expected=2026-12-18, as_of=2026-12-24 -> partial run
    get_day.return_value = "2026-12-24"
    assert run("--allow-partial-week", now=datetime(2026, 12, 25, 21)) == 0
    partial_root = delivery / "partial"
    assert (partial_root / "2026-12-24" / "theme_crowding_weekly_2026-12-24.html").is_file()
    assert set(read_ledger(partial_root, "2026-12-24")["items"]) == {"document", "message"}
    assert not (delivery / "out" / "2026-12-24").exists()
    assert not (delivery / "ledger" / "2026-12-24.json").exists()

    # _previous_summary ignores partial/ when out/ has no prior complete archive
    assert cli._previous_summary(delivery / "out", "2026-12-31") is None

    # 2. Saturday 2026-12-26: expected=2026-12-24, as_of=2026-12-24 -> official run MUST NOT skip
    senders.reset_mock()
    assert run(now=datetime(2026, 12, 26, 21)) == 0
    assert (delivery / "out" / "2026-12-24" / "theme_crowding_weekly_2026-12-24.html").is_file()
    assert set(read_ledger(delivery, "2026-12-24")["items"]) == {"document", "message"}
    assert [call[0] for call in senders.mock_calls] == ["document", "message"]
    assert compute.call_count == 2
    assert cli._previous_summary(delivery / "out", "2026-12-31")["as_of"] == "2026-12-24"


def test_build_series_2y_payload_slices_columns_and_preserves_metadata():
    from backtest.theme_crowding.weekly import build_series_2y_payload

    rows = [
        {"d": f"2026-12-0{i}", "c": float(i), "s_como": None if i == 3 else float(i) + 0.5,
         "nav_full": 100.0 + i, "st": "NORMAL"}
        for i in range(1, 6)
    ]
    # Remove optional keys on one row to verify None padding and equal length with d
    rows[4].pop("s_como")
    payload = {
        "version": "weekly_v1",
        "as_of": "2026-12-05",
        "generated_at": "2026-12-06T00:00:00Z",
        "partitions": [{"id": "MAIN_20", "codes": ["B1"]}],
        "admission": {"B1": {"status": "ADMITTED"}},
        "weekly": {"week_days": ["2026-12-05"], "members": {"B1": {"n": 12, "symbols": ["A"]}}},
        "baskets": {
            "B1": {
                "name": "测试桶",
                "kind": "main20",
                "latest": {"date": "2026-12-05", "crowding": 5.0},
                "constituents_top": [{"symbol": "A", "rebalance_weight_pct": 12.0}],
                "series": rows,
            }
        },
    }
    compact = build_series_2y_payload(payload, max_days=3)
    assert compact["version"] == "series_2y_v1"
    assert compact["as_of"] == "2026-12-05"
    assert compact["generated_at"] == "2026-12-06T00:00:00Z"
    assert compact["max_days"] == 3
    assert compact["partitions"] == payload["partitions"]
    assert compact["admission"] == payload["admission"]
    assert compact["weekly"] == payload["weekly"]
    b = compact["baskets"]["B1"]
    assert b["id"] == "B1" and b["name"] == "测试桶" and b["kind"] == "main20"
    assert b["n_members"] == 12 and b["constituents_total_count"] == 12
    assert b["latest"] == payload["baskets"]["B1"]["latest"]
    assert b["constituents_top"] == payload["baskets"]["B1"]["constituents_top"]
    s = b["series"]
    assert s["d"] == ["2026-12-03", "2026-12-04", "2026-12-05"]
    assert s["c"] == [3.0, 4.0, 5.0]
    assert s["s_como"] == [None, 4.5, None]
    assert s["nav_full"] == [103.0, 104.0, 105.0]
    assert s["st"] == ["NORMAL", "NORMAL", "NORMAL"]


def test_archive_only_writes_three_files_respects_gate_and_reuses_legacy_archive(weekly_run):
    run, compute, senders, get_day, delivery, html = weekly_run
    # Mutual exclusion with --dry-run and --force
    assert run("--archive-only", "--dry-run") == 4
    assert run("--archive-only", "--force") == 4

    # Partial week still blocked by week gate
    get_day.return_value = "2026-12-10"
    assert run("--archive-only", now=SATURDAY) == 3
    compute.assert_not_called()

    # Valid week writes HTML + summary.json + series_2y.json into official out/<as_of>/ without ledger or Telegram
    get_day.return_value = AS_OF
    assert run("--archive-only", now=SATURDAY) == 0
    archive = delivery / "out" / AS_OF
    assert html.is_file()
    assert (archive / "summary.json").is_file()
    series_path = archive / "series_2y.json"
    assert series_path.is_file()
    series_data = json.loads(series_path.read_text(encoding="utf-8"))
    assert series_data["version"] == "series_2y_v1" and series_data["as_of"] == AS_OF
    assert not (delivery / "ledger").exists()
    assert senders.mock_calls == []

    # Legacy 2-file archive (without series_2y.json) is still considered complete and returns 0 without recomputing
    series_path.unlink()
    assert cli._complete_archive(archive) is True
    compute.side_effect = AssertionError("legacy 2-file archive must be reused without error")
    assert run("--archive-only", now=SATURDAY) == 0
    assert senders.mock_calls == []
    assert not (delivery / "ledger").exists()


@pytest.mark.parametrize("n_baskets", [36, 27])
def test_deliver_caption_uses_dynamic_basket_count(tmp_path, n_baskets):
    delivery = tmp_path / f"delivery_{n_baskets}"
    html = tmp_path / f"weekly_{n_baskets}.html"
    html.write_text("<html>ok</html>", encoding="utf-8")
    ledger = {"as_of": AS_OF, "items": {}}
    captured = {}

    def send_doc(path, *, caption, channel, timeout):
        captured["caption"] = caption
        return True

    def send_msg(text, *, channel):
        return True

    rc = cli._deliver(
        delivery, ledger, html, _summary(AS_OF, n_baskets=n_baskets),
        send_document=send_doc, send_message=send_msg, force=False,
    )
    assert rc == 0
    assert captured["caption"] == f"主题拥挤度周报 {AS_OF}（{n_baskets} 组）"
