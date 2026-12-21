#!/usr/bin/env python3
"""Archive the read-only weekly crowding report and deliver its two Telegram items."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from zoneinfo import ZoneInfo


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.theme_crowding.dashboard import render_dashboard_html  # noqa: E402
from backtest.theme_crowding.engine import _connect_readonly_sqlite  # noqa: E402
from backtest.theme_crowding.weekly import (  # noqa: E402
    WeeklyGateError,
    build_series_2y_payload,
    build_weekly_payload,
    render_weekly_message,
)
from src.data.prosperity_delivery import (  # noqa: E402
    UPLOAD_TIMEOUT_SECONDS,
    WEB_SEND_LIMIT_BYTES,
    read_ledger,
    write_ledger,
)


HTML_LIMIT_BYTES = WEB_SEND_LIMIT_BYTES
SHANGHAI = ZoneInfo("Asia/Shanghai")
# Full Friday closures from https://www.nyse.com/trade/hours-calendars
NYSE_CLOSED_FRIDAYS = {
    "2026-04-03", "2026-06-19", "2026-07-03", "2026-12-25",
    "2027-01-01", "2027-03-26", "2027-06-18", "2027-12-24",
    "2028-04-14",
}


def expected_week_end(now_shanghai: datetime) -> date:
    today = now_shanghai.date()
    weekday = today.weekday()
    monday = today - timedelta(days=weekday)
    friday = monday + timedelta(days=4 if weekday >= 5 else -3)
    return friday - timedelta(days=1) if friday.isoformat() in NYSE_CLOSED_FRIDAYS else friday


def _latest_trading_day(path: Path) -> str:
    with closing(_connect_readonly_sqlite(path)) as conn:
        value = conn.execute("SELECT MAX(date) FROM daily_price WHERE symbol = 'SPY'").fetchone()[0]
    if not value:
        raise ValueError("SPY has no trading dates in market.db")
    return date.fromisoformat(value).isoformat()


def _html_path(archive: Path) -> Path:
    return archive / f"theme_crowding_weekly_{archive.name}.html"


def _complete_archive(archive: Path) -> bool:
    return _html_path(archive).is_file() and (archive / "summary.json").is_file()


def _load_summary(archive: Path) -> dict:
    summary = json.loads((archive / "summary.json").read_text(encoding="utf-8"))
    if summary["as_of"] != archive.name:
        raise ValueError(f"summary.json date does not match archive {archive}")
    return summary


def _previous_summary(out_dir: Path, as_of: str) -> dict | None:
    for archive in sorted(out_dir.glob("????-??-??"), reverse=True):
        if archive.name < as_of and _complete_archive(archive):
            return _load_summary(archive)
    return None


def _checked_html(path: Path, size: int) -> None:
    if size > HTML_LIMIT_BYTES:
        raise ValueError(f"HTML is {size:,} bytes, limit is {HTML_LIMIT_BYTES:,}: {path}")


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_archive(archive: Path, payload: dict, summary: dict) -> None:
    html = render_dashboard_html(payload).encode("utf-8")
    _checked_html(_html_path(archive), len(html))
    summary_json = json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    series_2y = build_series_2y_payload(payload)
    series_json = json.dumps(series_2y, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".weekly-", dir=archive.parent) as staging:
        pending = Path(staging) / archive.name
        pending.mkdir()
        for path, data in (
            (_html_path(pending), html),
            (pending / "summary.json", summary_json),
            (pending / "series_2y.json", series_json),
        ):
            with path.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        _sync_directory(pending)
        os.replace(pending, archive)
        _sync_directory(archive.parent)


def _deliver(delivery_dir, ledger, html, summary, *, send_document, send_message, force) -> int:
    if send_document is None or send_message is None:
        from src import telegram_bot

        if send_document is None:
            send_document = telegram_bot.send_document
        if send_message is None:
            send_message = telegram_bot.send_message

    text = render_weekly_message(summary)
    items = ledger["items"]
    if force and items:
        items.clear()
        write_ledger(delivery_dir, ledger)
    caption = f'主题拥挤度周报 {summary["as_of"]}（{len(summary.get("baskets") or {})} 组）'
    for key, sender, args, keywords in (
        ("document", send_document, (str(html),), {"caption": caption, "timeout": UPLOAD_TIMEOUT_SECONDS}),
        ("message", send_message, (text,), {}),
    ):
        if key in items:
            continue
        try:
            sent = sender(*args, channel="group", **keywords)
            if not sent and key == "message":
                sent = sender(*args, channel="group", parse_mode=None, max_retries=1)
        except Exception as exc:
            print(f"Telegram {key} failed: {type(exc).__name__}", file=sys.stderr)
            return 7
        if not sent:
            print(f"Telegram {key} failed", file=sys.stderr)
            return 7
        items[key] = {"sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        write_ledger(delivery_dir, ledger)
    print(f'Weekly report delivered: {summary["as_of"]}')
    return 0


def run(argv=None, *, now=None, compute=build_weekly_payload, send_document=None, send_message=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-db", type=Path, default=PROJECT_ROOT / "data" / "market.db")
    parser.add_argument("--delivery-dir", type=Path, default=PROJECT_ROOT / "data" / "theme-crowding-weekly")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="archive a preview without delivering or writing a ledger")
    mode.add_argument("--force", action="store_true", help="resend both items from the existing published archive")
    mode.add_argument("--archive-only", action="store_true", help="write official archive without delivering or writing a ledger")
    parser.add_argument("--allow-partial-week", action="store_true", help="override the complete-week delivery gate")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 4
    delivery = args.delivery_dir
    if delivery.exists() and not delivery.is_dir():
        print(f"Delivery path is not a directory: {delivery}", file=sys.stderr)
        return 4
    if not args.market_db.is_file():
        print(f"market.db not found: {args.market_db}", file=sys.stderr)
        return 6

    try:
        as_of = _latest_trading_day(args.market_db)
        clock = now if now is not None else datetime.now(SHANGHAI)
        if clock.tzinfo is not None:
            clock = clock.astimezone(SHANGHAI)
        expected = expected_week_end(clock).isoformat()
        match = as_of == expected
        allowed = match or args.dry_run or args.allow_partial_week
        gate = "PASS" if match else "PARTIAL" if allowed else "BLOCKED"
        print(f"Week gate {gate}: as_of={as_of} expected={expected}")
        if not allowed:
            return 3

        is_partial = (not match) and (not args.dry_run)
        ledger_root = (delivery / "partial") if is_partial else delivery
        if not args.dry_run and not args.archive_only:
            ledger = read_ledger(ledger_root, as_of)
            if not args.force and {"document", "message"} <= ledger["items"].keys():
                print(f"Weekly report already delivered: {as_of}")
                return 0

        out_dir = delivery / "out"
        archive_root = (
            delivery / "dry-run"
            if args.dry_run
            else (delivery / "partial" if is_partial else out_dir)
        )
        archive = archive_root / as_of
        html = _html_path(archive)
        if not args.dry_run and _complete_archive(archive):
            summary = _load_summary(archive)
            _checked_html(html, html.stat().st_size)
        elif not args.dry_run and archive.exists():
            raise ValueError(f"Incomplete weekly archive: {archive}")
        elif args.force:
            print(f"--force requires an existing weekly archive: {archive}", file=sys.stderr)
            return 4
        else:
            payload, summary = compute(args.market_db, prev_summary_loader=lambda day: _previous_summary(out_dir, day))
            if payload["as_of"] != as_of or summary["as_of"] != as_of:
                raise WeeklyGateError(f"Computed calendar as_of {payload['as_of']} does not match preflight {as_of}")
            if args.dry_run and archive.exists():
                shutil.rmtree(archive)
            _write_archive(archive, payload, summary)

        print(f"Weekly archive: {html} ({html.stat().st_size:,} bytes)")
        if args.dry_run or args.archive_only:
            return 0
        return _deliver(
            ledger_root, ledger, html, summary, send_document=send_document, send_message=send_message, force=args.force,
        )
    except WeeklyGateError as exc:
        print(f"Week gate BLOCKED: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"Weekly report failed: {exc}", file=sys.stderr)
        return 6


if __name__ == "__main__":
    raise SystemExit(run())
