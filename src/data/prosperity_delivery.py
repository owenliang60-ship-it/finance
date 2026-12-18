"""M13 Telegram delivery: after a published live week, send the web page and the pool changes.

Plan: docs/plans/2026-11-03-prosperity-m13-delivery.md. Runs after run_week inside the
finance_prosperity job (both locks held). The report CLIs use fresh
`.backup` snapshots. The optional held-stock split refresh writes to market.db under the writer lock. One JSON ledger per week
records each sent item, so a re-run (20:30) sends only what is missing. Not part of the
engine code_version.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Callable, Iterator, List, Optional, Sequence, Tuple

from backtest.research.momentum_board import (SCORING as MOMENTUM_SCORING, UNAVAILABLE_REASON_LABELS,
                                              board_top_cut, board_u70_count, chain_successor, check_board,
                                              check_header, check_pool_binding, check_selection, exit_label,
                                              reject_non_finite)
from src import telegram_bot
from src.data.prosperity_backup import _quick_check, check_space
from src.data.prosperity_pool import POOL_SCHEME_ID, _day, load_prosperity_pool
from src.data.prosperity_storage import BoardKey
from src.data.prosperity_store import ProsperityStore, production_week
from src.data.prosperity_web import QUALITY, pool_binding, quality_badges
from src.data.market_store import MarketStore
from src.data.prosperity_review import write_review
from src.data.sec_reconcile import run_reconcile
from terminal.prosperity.schemes import SCHEMES, scheme_hash

ROOT = Path(__file__).resolve().parents[2]

WEB_BUDGET_BYTES = 12_000_000          # north-star §4.2 page budget: warn, still send
WEB_SEND_LIMIT_BYTES = 45_000_000      # Telegram Bot API caps uploads at 50 MB
CAPTION_LIMIT = 1024
WEB_TIMEOUT_SECONDS = 600
HEALTH_TIMEOUT_SECONDS = 1800
UPLOAD_TIMEOUT_SECONDS = 300
MOMENTUM_TIMEOUT_SECONDS = 600
MESSAGE_LIMIT = 4096                   # Telegram sendMessage text limit
MOMENTUM_WINDOW = '14w'                # the one board the CLI writes (momentum_board.WINDOWS); a test pins the pair
MOMENTUM_LABEL = '14周'
MOMENTUM_ITEMS = ('momentum_text', 'combo_text')
_POOL_MISMATCH_REASONS = frozenset({
    'prosperity_pool_criteria_mismatch',
    'pool_board_mismatch',
    'pool_as_of_mismatch',
})
SPLIT_REFRESH_MAX = 50
SPLIT_REFRESH_TIMEOUT_SECONDS = 300
KEEP_OUTPUT_WEEKS = 2
NEVER = object()                       # last_health_freeze: no report was ever sent or baselined
VERSION_CHANGED = object()             # last_health_freeze: the last sent report used another code_version
OWNER_MARKER = '.prosperity-delivery'  # cleanup only ever touches a directory carrying this file


def ledger_path(delivery_dir, as_of: str) -> Path:
    return Path(delivery_dir) / 'ledger' / f'{as_of}.json'


def _parse_ledger(path: Path) -> dict:
    """A ledger is an object with an `items` object; anything else fails loudly with the file name."""
    try:
        ledger = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'ledger_unreadable: {path.name}: {type(exc).__name__}') from exc
    if not isinstance(ledger, dict) or not isinstance(ledger.get('items'), dict):
        raise ValueError(f'ledger_unreadable: {path.name}: not an object with items')
    return ledger


def read_ledger(delivery_dir, as_of: str) -> dict:
    path = ledger_path(delivery_dir, as_of)
    if not path.is_file():
        return {'as_of': as_of, 'items': {}}
    return _parse_ledger(path)


def write_ledger(delivery_dir, ledger: dict) -> None:
    target = ledger_path(delivery_dir, ledger['as_of'])
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.ledger-', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(ledger, handle, ensure_ascii=False, sort_keys=True, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
        temp = None
        dir_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if temp is not None:
            Path(temp).unlink(missing_ok=True)


def _ledgers_before(delivery_dir, as_of: str) -> Iterator[dict]:
    """Ledgers strictly before as_of, newest first."""
    folder = Path(delivery_dir) / 'ledger'
    if not folder.is_dir():
        return
    for path in sorted(folder.glob('*.json'), reverse=True):
        if path.stem < as_of:
            yield _parse_ledger(path)


def _health_done(health: Optional[dict]) -> bool:
    health = health or {}
    return bool(health.get('sent_at') or health.get('baseline') or health.get('not_due'))


def previous_ledger(delivery_dir, as_of: str) -> Optional[dict]:
    """The latest ledger before as_of that recorded pool members (weeks without a pool text are skipped)."""
    return next((l for l in _ledgers_before(delivery_dir, as_of) if isinstance(l.get('pool_members'), list)), None)


def last_health_freeze(delivery_dir, as_of: str, code_version: str):
    """NEVER, VERSION_CHANGED, or the freeze as_of last sent or baselined (None: baselined with no freeze).

    Newest first, stops at the first `health` that was sent or baselined; failed and `not_due`
    weeks carry no new information and are skipped.
    """
    for ledger in _ledgers_before(delivery_dir, as_of):
        health = ledger['items'].get('health') or {}
        if health.get('sent_at') or health.get('baseline'):
            return VERSION_CHANGED if health.get('code_version') != code_version else health.get('freeze_as_of')
    return NEVER


def pool_diff(previous: Optional[Sequence[str]], current: Sequence[str]) -> Tuple[List[str], List[str]]:
    if previous is None:
        return [], []
    before, now = set(previous), set(current)
    return sorted(now - before), sorted(before - now)


def md_escape(text: str) -> str:
    """Escape Telegram legacy Markdown (send_message always uses parse_mode=Markdown)."""
    for ch in ('\\', '_', '*', '[', '`'):
        text = text.replace(ch, '\\' + ch)
    return text


def web_caption(*, as_of: str, strict: int, full: int, pool_count: Optional[int], size_bytes: int) -> str:
    """Plain-text caption (send_document sends no parse_mode). pool_count None = pool not trusted."""
    pool = '未知' if pool_count is None else str(pool_count)
    caption = f'景气榜 {as_of} · {POOL_SCHEME_ID} STRICT {strict} / FULL {full} · 入池 {pool}'
    if size_bytes > WEB_BUDGET_BYTES:
        caption += f'\n⚠ 网页 {size_bytes / 1e6:.1f} MB，超出 12 MB 预算'
    return caption[:CAPTION_LIMIT]


def pool_text(*, as_of: str, previous_as_of: Optional[str], added: Sequence[str], removed: Sequence[str],
              members: int, reason: Optional[str], current: Sequence[str] = (), reconcile=None, stocks=()) -> str:
    """Markdown message; every variable part is escaped. `current` = members in pool-rank order,
    listed on the last line (Boss 2026-11-09)."""
    lines = [f'*景气精选池 {md_escape(as_of)}*']
    if reason:
        lines.append(f'池文件不可用（{md_escape(reason)}），本周不列进出')
        return '\n'.join(lines)
    lines.append(f'入池 {members} 只')
    if previous_as_of is None:
        lines.append('无上周对比')
    elif not added and not removed:
        lines.append(f'与上周相同（对比 {md_escape(previous_as_of)}）')
    else:
        lines.append(f'对比 {md_escape(previous_as_of)}')
        lines.append(f'新进（{len(added)}）: ' + (', '.join(md_escape(s) for s in added) or '无'))
        lines.append(f'移出（{len(removed)}）: ' + (', '.join(md_escape(s) for s in removed) or '无'))
    checks = reconcile or {}
    summary, details = [], []
    for status, label in (("mismatch", "🔴 SEC偏差"), ("unverified", "SEC待核")):
        affected = [md_escape(x) for x, r in checks.items() if r["status"] == status]
        if affected:
            summary.append(f"{label} {len(affected)}")
            details.append(label + " · " + ", ".join(affected))
    names = set(current) | set(checks)
    badges = {s["symbol"]: quality_badges(s) for s in stocks if s["symbol"] in names}
    for flag, label in QUALITY.items():
        affected = [md_escape(s) for s, tags in badges.items() if flag in tags]
        if affected:
            summary.append(f"{label} {len(affected)}")
            details.append(label + " · " + ", ".join(affected))
    if summary:
        lines.append("核对 · " + "、".join(summary))
        lines.extend(details)
    if current:
        lines.append(f'当前（{len(current)}，按景气排名）: ' + ', '.join(md_escape(s) for s in current))
    text = '\n'.join(lines)
    if len(text) > 1850:
        return '\n'.join([lines[0], lines[1], '核对 · ' + '、'.join(summary), '逐股详情见周榜'])
    return text


def _long_rows(board: dict) -> List[dict]:
    """Long-eligible rows of one window in rank order (M16 payload: every scored row is listed)."""
    return sorted((r for r in board['scored'] if r['eligible']), key=lambda r: r['rank'])


def _top_rows(board: dict) -> List[dict]:
    """The listed top of the long board: momentum_text prints these, combo_text intersects them with the pool.
    The cut is board_top_cut (Boss 2026-11-26): changing it changes a backtested rule."""
    return _long_rows(board)[:board_top_cut(board)]


def _counted(text: str) -> str:
    if len(text) > MESSAGE_LIMIT:
        raise ValueError(f'message_too_long: {len(text)}')
    return text


def _fmt_udv(udv: Optional[float]) -> str:
    return 'UDV 极强' if udv is None else f'UDV {udv:.2f}'


def momentum_text(payload: dict, pool: Optional[Sequence[str]]) -> str:
    """M16 item 1: top rows of the 14-week mom2 long board. pool None = pool not trusted (no stars)."""
    starred = set(pool or ())
    board = payload['boards'][MOMENTUM_WINDOW]
    rows, top = _long_rows(board), _top_rows(board)
    u_count = board_u70_count(board)
    head = (f'*{MOMENTUM_LABEL}*（{board["days"]} 交易日）有效 {len(board["scored"])} · '
            f'不可用 {len(board["unavailable"])} · 上涨合格 {len(rows)}')
    lines = [f'*动量2号榜单 {md_escape(payload["as_of"])}*（价格截至 {md_escape(payload["price_date"])}）',
             f'主池 {payload["universe"]["count"]} 只 · 70日过半Top100 {u_count} 只', '']
    if top:
        lines.append(head + f'，前 {len(top)}：')
        lines.extend(
            f'#{r["rank"]} {md_escape(r["symbol"])} {r["score"]:.1f} {r["return"]:+.0%} {_fmt_udv(r["udv"])}'
            + (' ★' if r['symbol'] in starred else '')
            for r in top
        )
    else:
        lines.append(head + '：无')
    if pool is not None:
        lines += ['', '★ = 景气精选池成员']
    return _counted('\n'.join(lines))


def combo_text(payload: dict, pool: Optional[Sequence[str]], reason: Optional[str], *,
               code_version: Optional[str] = None) -> str:
    """M16 item 2: render authoritative mom2 selection (new/locked/exited) verified against F2 pool."""
    title = f'*景气动量精选 {md_escape(payload["as_of"])}*'
    lines = [title]
    if payload['chain']['weeks'] == 1:
        lines.append(f'⚠️ *冷启动*：自 {payload["as_of"]} 重新起链，此前锁仓不续持')
    if pool is None:
        lines.append(f'池文件不可用（{md_escape(reason or "unknown")}），本周不列名单')
        return _counted('\n'.join(lines))
    members = sorted(set(pool))
    check_pool_binding(payload, as_of=payload['as_of'], pool_symbols=members, code_version=code_version)
    sel = check_selection(payload)
    board = payload['boards'][MOMENTUM_WINDOW]
    selected = sel['selected_picks']
    new_rows = [p for p in selected if p['status'] == 'new']
    locked_rows = [p for p in selected if p['status'] == 'locked']
    exited = sel['exited_picks']

    lines.append(f'动量2号 · 景气精选池 {len(members)} 只 · 动量前 {sel["cut"]} 点火 · '
                 f'最多 {sel["max_holdings"]} 只（价格截至 {md_escape(payload["price_date"])}）')

    new_str = ' · '.join(
        f'{md_escape(p["symbol"])} #{p["rank"]} {p["return"]:+.0%}' for p in new_rows
    ) or '无'
    lines.append(f'*新进点火*（{len(new_rows)}）: {new_str}')

    def _fmt_locked(p: dict) -> str:
        rank_s = f'#{p["rank"]}' if p['rank'] is not None else '非前排'
        ret_s = f' {p["return"]:+.0%}' if p['return'] is not None else ''
        return f'{md_escape(p["symbol"])}（连{p["streak_weeks"]}周 {rank_s}{ret_s}）'

    locked_str = ' · '.join(_fmt_locked(p) for p in locked_rows) or '无'
    lines.append(f'*锁仓续持*（{len(locked_rows)}）: {locked_str}')

    exited_str = ' · '.join(
        f'{md_escape(e["symbol"])}（{exit_label(e["reason"], board["unavailable"].get(e["symbol"]))}'
        f'，原连{e["streak_weeks"]}周）'
        for e in exited
    ) or '无'
    lines.append(f'*本周退出*（{len(exited)}）: {exited_str}')

    member_set = set(members)
    missing = sorted((s, why) for s, why in board['unavailable'].items() if s in member_set)
    if missing:
        miss_str = ', '.join(
            f'{md_escape(s)}（{UNAVAILABLE_REASON_LABELS.get(why, "原因未知")}）'
            for s, why in missing
        )
        lines.append(f'未评分（{len(missing)}）: {miss_str}')
        lines.append('未评分 = 缺价、缺成交额或拆股未决，不代表没涨')

    lines.append(f'#n = {MOMENTUM_LABEL}主战场动量名次 · 共精选 {len(selected)} 只')
    return _counted('\n'.join(lines))


@dataclass(frozen=True)
class DeliveryOutcome:
    status: str                       # 'delivered' | 'already_delivered' | 'failed'
    sent: Tuple[str, ...] = ()
    error: str = ''
    baseline: Optional[str] = None    # freeze as_of recorded as the health baseline this run, if any


def _sent(items: dict, key: str, code_version: str) -> bool:
    """An item counts only for the board version it was sent for.
    The M16 texts also need this momentum scoring: a scoring upgrade keeps code_version, and a V4
    board text must never pair with a udv1 combo text."""
    item = items.get(key)
    if not isinstance(item, dict) or item.get('code_version') != code_version:
        return False
    if key in MOMENTUM_ITEMS and item.get('scoring') != MOMENTUM_SCORING:
        return False
    return _health_done(item) if key == 'health' else True


def _complete(ledger: dict, code_version: str) -> bool:
    return all(_sent(ledger['items'], key, code_version) for key in ('web', 'pool_text', 'health', *MOMENTUM_ITEMS))


def _inputs_outside(delivery_dir: Path, **inputs: Path) -> None:
    """Refuse an input that resolves inside delivery_dir (second review P1).

    tmp/ is removed and old out/ weeks are pruned after every run, and a snapshot onto its own
    source blocks; checked on resolved paths so a symlinked alias counts too.
    """
    root = delivery_dir.resolve()
    for name, path in inputs.items():
        resolved = Path(path).resolve()
        if resolved == root or root in resolved.parents:
            raise ValueError(f'input_inside_delivery_dir: {name}')


def snapshot(src: Path, dst: Path) -> Path:
    """Self-contained copy via the SQLite backup API (source opened read-only).

    backup() copies the WAL journal-mode header too; _quick_check switches the private copy to
    DELETE mode so later read-only opens leave no -wal/-shm (code review #6).
    """
    source = sqlite3.connect(Path(src).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        target = sqlite3.connect(str(dst))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    _quick_check(dst)
    return dst


def _load_board(snap: Path, as_of: str, code_version: str):
    """This week's primary-scheme (F2) live board and the latest quarter-final as_of."""
    h = scheme_hash(SCHEMES[POOL_SCHEME_ID])
    with ProsperityStore(snap, read_only=True) as store:
        stored = store.get_board(BoardKey('weekly', as_of, h, code_version))
        if not production_week(stored):
            raise ValueError('weekly_board_missing')
        frozen = store.list_boards(scheme_hash=h, code_version=code_version, board_type='quarter_final')
    return stored, (frozen[-1].as_of if frozen else None)


def _trusted_pool(pool: dict, stored, as_of: str) -> Tuple[Optional[List[str]], Optional[str]]:
    """(members, None) for a fresh pool bound to this board (north-star §4.1 reader rule), else (None, reason)."""
    if not pool.get('available'):
        return None, pool.get('reason') or 'prosperity_pool_invalid'
    if pool.get('as_of') != as_of:
        return None, 'pool_as_of_mismatch'
    _, note = pool_binding(pool, stored)
    if not note.startswith('入池'):                 # positive check: an unknown note is never trusted
        return None, 'pool_board_mismatch'
    return sorted(m['symbol'] for m in pool['members']), None


def _run_cli(run, script: str, args: Sequence[str], timeout: int) -> None:
    cmd = [sys.executable, str(ROOT / 'scripts' / script), *map(str, args)]
    result = run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        tail = (result.stderr or '').strip().splitlines()[-1:] or ['']
        raise RuntimeError(f'{script} rc={result.returncode}: {tail[0][:200]}')


def _momentum_file(delivery_dir: Path, as_of: str) -> Path:
    return delivery_dir / 'out' / as_of / f'momentum-{as_of.replace("-", "")}.json'


def _split_targets(prev_payload: dict) -> List[str]:
    held = [p['symbol'] for p in prev_payload['selection']['selected_picks']]
    suspect = [s for s, reason in prev_payload['boards'][MOMENTUM_WINDOW]['unavailable'].items()
               if reason in ('split_suspect', 'split_unresolved')]
    targets = list(dict.fromkeys(held + suspect))
    if len(targets) > SPLIT_REFRESH_MAX:
        print(f'split refresh: only the first {SPLIT_REFRESH_MAX} of {len(targets)} symbols will be refreshed',
              file=sys.stderr)
    return targets[:SPLIT_REFRESH_MAX]


def _read_momentum(path: Path, as_of: str, expected_symbols: Optional[Sequence[str]] = None, *,
                   code_version: Optional[str] = None) -> dict:
    """The CLI's JSON for exactly this week and board universe, passing the morning reader's checks
    (review P2), or momentum_payload_invalid."""
    try:
        payload = json.loads(path.read_text(encoding='utf-8'), parse_constant=reject_non_finite)
        symbols = check_header(payload)
        if payload['as_of'] != as_of:
            raise ValueError('momentum board is for another week')
        if expected_symbols is not None and symbols != sorted(set(expected_symbols)):
            raise ValueError('momentum universe differs from the board')
        check_board(payload)
        check_selection(payload)
        if code_version is not None and payload['pool_binding']['code_version'] != code_version:
            raise ValueError('momentum code_version mismatch')
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise ValueError(f'momentum_payload_invalid: {exc}'[:200]) from exc
    return payload


def _stamp(now) -> str:
    return now().astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _prune_outputs(out_root: Path, keep: int = KEEP_OUTPUT_WEEKS) -> None:
    if not out_root.is_dir():
        return
    weeks = sorted(p for p in out_root.iterdir() if p.is_dir() and not p.is_symlink())
    latest_momentum = next((week for week in reversed(weeks)
                            if any(p.is_file() for p in week.glob('momentum-*.json'))), None)
    for old in weeks[:-keep]:
        if old != latest_momentum:
            shutil.rmtree(old)


LAYOUT = frozenset({'ledger', 'out', 'tmp', OWNER_MARKER})


def _claim(delivery_dir: Path) -> None:
    """Mark the directory as ours, or refuse a shared one (code review #8).

    A directory without the marker is accepted only if it holds nothing but this module's layout
    (an operator may pre-seed ledger/ by hand, runbook); anything else (e.g. `--delivery-dir data`)
    is refused before any cleanup can run.
    """
    marker = delivery_dir / OWNER_MARKER
    if (delivery_dir.exists() and not marker.is_file()
            and any(entry.name not in LAYOUT for entry in delivery_dir.iterdir())):
        raise ValueError(f'delivery_dir_not_owned: {delivery_dir}')
    delivery_dir.mkdir(parents=True, exist_ok=True)
    marker.touch()


def _reconcile_week(out, as_of, market_db, by_rank, stocks):
    symbols = set(by_rank)
    prev = _momentum_file(out.parent.parent, (_day(as_of) - timedelta(days=7)).isoformat())
    try:
        previous = json.loads(prev.read_text())
        symbols.update(p["symbol"] for p in previous["selection"]["selected_picks"])
    except (OSError, KeyError, ValueError, TypeError):
        pass  # Momentum CLI owns chain validation.
    results = {s: {"status": "unverified"} for s in sorted(symbols)}
    try:
        market = MarketStore(market_db, read_only=True)
        try:
            results.update(run_reconcile(symbols, market, as_of=as_of))
        finally:
            market.close()
    except Exception as exc:
        for r in results.values():
            r["reason"] = type(exc).__name__
    for stock in stocks:
        if stock["symbol"] in results:
            results[stock["symbol"]]["quality"] = [QUALITY.get(k, k) for k in quality_badges(stock)]
    path = out / f"reconcile-{as_of}.json"
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    try:
        write_review(out, as_of, results, quarantine_dir=Path(market_db).parent / "statement-quarantine")
    except Exception as exc:
        logging.warning("Review ticket unavailable for %s (%s)", as_of, type(exc).__name__)
    return results, ["--reconcile", path]


def deliver_week(*, as_of: str, code_version: str, db: Path, market_db: Path, pool_path: Path,
                 delivery_dir: Path, now: Callable[[], datetime],
                 send_document=None, send_message=None, run=subprocess.run,
                 chain_start: Optional[str] = None, refresh_splits: bool = False,
                 skip_text: bool = False) -> DeliveryOutcome:
    """Send this week's web page, pool changes, (when a newer freeze exists) the F2 health report,
    the M16 momentum board and the prosperity-momentum picks.

    The items are independent: each failure is collected and the others still run
    (code review #4). Each item is recorded in the ledger right after it is sent, so a re-run
    sends only what is missing (at-least-once: a crash between a send and its ledger write
    repeats that item). Every failure, including a ledger write, returns status 'failed';
    nothing raises.
    """
    send_document = send_document or telegram_bot.send_document
    send_message = send_message or telegram_bot.send_message
    delivery_dir = Path(delivery_dir)
    sent: List[str] = []
    errors: List[str] = []
    baseline = None

    def fail(stage, exc):
        errors.append(telegram_bot._sanitize_error_text(f'{stage}: {type(exc).__name__}: {exc}'))

    try:
        _inputs_outside(delivery_dir, db=db, market_db=market_db, pool_path=pool_path)
        _claim(delivery_dir)
        ledger = read_ledger(delivery_dir, as_of)
    except Exception as exc:
        fail('setup', exc)
        return DeliveryOutcome('failed', (), '; '.join(errors))
    items = ledger['items']
    receipt_versions = [item['code_version'] for key in MOMENTUM_ITEMS
                        if isinstance(item := items.get(key), dict) and 'code_version' in item]
    board_file = _momentum_file(delivery_dir, as_of)
    payload = None
    try:
        if chain_start is not None and receipt_versions:
            raise ValueError('chain_start_rejected')
        for receipt_version in receipt_versions:
            if receipt_version != code_version:
                raise ValueError(f'momentum_frozen_version_conflict: {receipt_version} != {code_version}')
        if board_file.is_file():
            stored, _ = _load_board(db, as_of, code_version)
            try:
                payload = _read_momentum(board_file, as_of, stored.meta.members, code_version=code_version)
            except (FileNotFoundError, ValueError):
                pass
        if payload is not None and chain_start is not None:
            raise ValueError('chain_start_rejected')
        if payload is None and receipt_versions:
            raise ValueError('momentum_frozen_file_missing')
    except Exception as exc:
        fail('momentum', exc)
        return DeliveryOutcome('failed', (), '; '.join(errors))
    if _complete(ledger, code_version):
        return DeliveryOutcome('already_delivered')
    tmp = delivery_dir / 'tmp'
    try:
        out = board_file.parent
        out.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            check_space(db)
            snap = snapshot(db, tmp / 'prosperity.db')
            stored, latest_freeze = _load_board(snap, as_of, code_version)
            pool = load_prosperity_pool(pool_path, now=now())
            members, pool_reason = _trusted_pool(pool, stored, as_of)
            # the validator already holds members in strictly increasing rank (review #8: no re-sort)
            by_rank = [m['symbol'] for m in pool['members']] if members is not None else []
        except Exception as exc:
            fail('snapshot', exc)
            return DeliveryOutcome('failed', (), '; '.join(errors))

        try:
            checks, check_args = _reconcile_week(out, as_of, market_db, by_rank, stored.stocks)
        except Exception:
            checks, check_args = {s: {"status": "unverified"} for s in by_rank}, []
        if not _sent(items, 'web', code_version):
            try:
                page = out / f'prosperity-web-{as_of.replace("-", "")}.html'
                _run_cli(run, 'prosperity_web.py', ['--db', snap, '--pool', pool_path, '--code-version',
                                                    code_version, '--out', page, *check_args], WEB_TIMEOUT_SECONDS)
                size = page.stat().st_size
                if size > WEB_SEND_LIMIT_BYTES:
                    raise ValueError(f'web_too_large: {size} bytes')
                ranked = [r for r in stored.board.rows if r.status == 'ranked']
                caption = web_caption(as_of=as_of, strict=sum(r.grade == 'STRICT' for r in ranked),
                                      full=sum(r.grade == 'FULL' for r in ranked),
                                      pool_count=None if members is None else len(members), size_bytes=size)
                if not send_document(str(page), caption=caption, channel='group',
                                     timeout=UPLOAD_TIMEOUT_SECONDS):
                    raise RuntimeError('send_document returned False')
                items['web'] = {'sent_at': _stamp(now), 'bytes': size, 'code_version': code_version}
                write_ledger(delivery_dir, ledger)
                sent.append('web')
            except Exception as exc:
                fail('web', exc)

        if not _sent(items, 'pool_text', code_version):
            try:
                if members is not None:
                    previous = previous_ledger(delivery_dir, as_of)
                    added, removed = pool_diff(previous['pool_members'] if previous else None, members)
                    text = pool_text(as_of=as_of, previous_as_of=previous['as_of'] if previous else None,
                                     added=added, removed=removed, members=len(members), reason=None,
                                     current=by_rank, reconcile=checks, stocks=stored.stocks)
                else:
                    text = pool_text(as_of=as_of, previous_as_of=None, added=[], removed=[], members=0,
                                     reason=pool_reason)
                if skip_text:
                    items['pool_text'] = {'sent_at': _stamp(now), 'code_version': code_version, 'skipped': True}
                else:
                    if not send_message(text, channel='group'):
                        raise RuntimeError('send_message returned False')
                    items['pool_text'] = {'sent_at': _stamp(now), 'code_version': code_version}
                if members is not None:
                    ledger['pool_members'] = members
                else:
                    ledger.pop('pool_members', None)
                write_ledger(delivery_dir, ledger)
                if not skip_text:
                    sent.append('pool_text')
            except Exception as exc:
                fail('pool_text', exc)

        if not _sent(items, 'health', code_version):
            try:
                last = last_health_freeze(delivery_dir, as_of, code_version)
                record = {'freeze_as_of': latest_freeze, 'code_version': code_version}
                if last is NEVER:
                    record['baseline'] = True
                    if latest_freeze is not None:      # never silent (code review #5)
                        notice = (f'*景气体检报告基线：冻结 {md_escape(latest_freeze)}*\n'
                                  f'本次只记起点、不发送；之后出现更新的季末冻结时自动发送 {md_escape(POOL_SCHEME_ID)} 体检报告')
                        if not send_message(notice, channel='group'):
                            raise RuntimeError('send_message returned False')
                        baseline = latest_freeze
                        sent.append('health_baseline')
                elif latest_freeze is None or (last is not VERSION_CHANGED and last is not None
                                               and latest_freeze <= last):
                    record['not_due'] = True
                else:
                    check_space(market_db)
                    msnap = snapshot(market_db, tmp / 'market.db')
                    report_dir = out / 'health'
                    _run_cli(run, 'prosperity_health.py',
                             ['--db', snap, '--market-db', msnap, '--code-version', code_version,
                              '--out', report_dir, '--schemes', POOL_SCHEME_ID], HEALTH_TIMEOUT_SECONDS)
                    attachment = out / f'prosperity-health-{POOL_SCHEME_ID}-{latest_freeze.replace("-", "")}.html'
                    shutil.copyfile(report_dir / f'{POOL_SCHEME_ID}.html', attachment)
                    if not send_document(str(attachment), caption=f'{POOL_SCHEME_ID} 体检报告 · 冻结 {latest_freeze}',
                                         channel='group', timeout=UPLOAD_TIMEOUT_SECONDS):
                        raise RuntimeError('send_document returned False')
                    record['sent_at'] = _stamp(now)
                    sent.append('health')
                items['health'] = record
                write_ledger(delivery_dir, ledger)
            except Exception as exc:
                fail('health', exc)

        if not all(_sent(items, key, code_version) for key in MOMENTUM_ITEMS):
            if payload is None:
                try:
                    if chain_start is not None:
                        chain_args = ['--chain-start', chain_start]
                    else:
                        prev_day = (_day(as_of) - timedelta(days=7)).isoformat()
                        prev_file = _momentum_file(delivery_dir, prev_day)
                        chain_args = ['--prev', prev_file]
                        if refresh_splits:
                            try:
                                previous = json.loads(prev_file.read_text(encoding='utf-8'),
                                                      parse_constant=reject_non_finite)
                                chain_successor(previous, as_of=as_of)
                            except (OSError, ValueError):
                                pass  # The momentum CLI reports the broken chain.
                            else:
                                targets = _split_targets(previous)
                                if targets:
                                    try:
                                        _run_cli(run, 'refresh_stock_splits.py',
                                                 ['--symbols', ','.join(targets), '--market-db', market_db],
                                                 SPLIT_REFRESH_TIMEOUT_SECONDS)
                                    except Exception as exc:
                                        fail('split_refresh', exc)
                    _run_cli(run, 'momentum_board.py',
                             ['--db', snap, '--market-db', market_db, '--code-version', code_version,
                              '--as-of', as_of, '--out', board_file, *chain_args], MOMENTUM_TIMEOUT_SECONDS)
                    payload = _read_momentum(board_file, as_of, stored.meta.members, code_version=code_version)
                except Exception as exc:
                    fail('momentum', exc)
            trusted = by_rank if members is not None else None
            if payload is not None and trusted is not None:
                try:
                    check_pool_binding(payload, as_of=as_of, pool_symbols=sorted(members),
                                       code_version=code_version)
                except ValueError:
                    trusted = None
            if payload is not None and not _sent(items, 'momentum_text', code_version):
                try:
                    mom_msg = momentum_text(payload, trusted)
                    if skip_text:
                        items['momentum_text'] = {'sent_at': _stamp(now), 'code_version': code_version,
                                                  'scoring': MOMENTUM_SCORING, 'skipped': True}
                        write_ledger(delivery_dir, ledger)
                    else:
                        if not send_message(mom_msg, channel='group'):
                            raise RuntimeError('send_message returned False')
                        items['momentum_text'] = {'sent_at': _stamp(now), 'code_version': code_version,
                                                  'scoring': MOMENTUM_SCORING}
                        write_ledger(delivery_dir, ledger)
                        sent.append('momentum_text')
                except Exception as exc:
                    fail('momentum_text', exc)
            if payload is not None and not _sent(items, 'combo_text', code_version):
                try:
                    if members is None and pool_reason in _POOL_MISMATCH_REASONS:
                        raise ValueError(pool_reason)
                    combo_pool = sorted(members) if members is not None else None
                    combo_msg = combo_text(payload, combo_pool, pool_reason, code_version=code_version)
                    if not skip_text:
                        if not send_message(combo_msg, channel='group'):
                            raise RuntimeError('send_message returned False')
                    if combo_pool is None:
                        if not skip_text:
                            sent.append('combo_degraded')
                        raise ValueError(f'pool_unavailable: {pool_reason}')
                    if skip_text:
                        items['combo_text'] = {'sent_at': _stamp(now), 'code_version': code_version,
                                               'scoring': MOMENTUM_SCORING, 'skipped': True}
                        write_ledger(delivery_dir, ledger)
                    else:
                        items['combo_text'] = {'sent_at': _stamp(now), 'code_version': code_version,
                                               'scoring': MOMENTUM_SCORING}
                        write_ledger(delivery_dir, ledger)
                        sent.append('combo_text')
                except Exception as exc:
                    fail('combo_text', exc)
    except Exception as exc:
        fail('setup', exc)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            _prune_outputs(delivery_dir / 'out')
        except OSError:
            pass
    if errors:
        return DeliveryOutcome('failed', tuple(sent), '; '.join(errors), baseline)
    return DeliveryOutcome('delivered', tuple(sent), baseline=baseline)
