#!/usr/bin/env python3
"""M16 momentum board (mom2): stream live F2 weekly chain -> authoritative selection JSON.

Read-only on both databases; writes only --out (atomically).
Frozen spec: docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md.
Impl plan: docs/plans/2026-12-09-prosperity-m16-momentum-no2-impl.md.
Exit codes: 0 written; 4 invalid --out; 6 anything else (nothing written; last stderr line names reason).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.research.momentum_board import (build_payload, check_board, check_header,  # noqa: E402
                                              check_pool_binding, check_selection,
                                              load_daily_dollar_volumes, select_week)
from backtest.research.prosperity_health import PriceBook  # noqa: E402
from scripts.prosperity_web import _overwrites_input  # noqa: E402  (identity-based, APFS-safe)
from src.data.market_store import MarketStore  # noqa: E402
from src.data.prosperity_pool import (POOL_SCHEME_ID, _day, build_pool,  # noqa: E402
                                      liquidity_top_days, validate_prosperity_pool)
from src.data.prosperity_storage import BoardKey  # noqa: E402
from src.data.prosperity_store import ProsperityStore  # noqa: E402
from terminal.prosperity.schemes import SCHEMES, scheme_hash  # noqa: E402


def load_live_keys(store: ProsperityStore, as_of: str, code_version: str) -> Tuple[BoardKey, ...]:
    """Return contiguous 7-day live weekly F2 BoardKeys up through as_of, or fail closed."""
    _day(as_of)
    keys = store.list_boards(
        scheme_hash=scheme_hash(SCHEMES[POOL_SCHEME_ID]),
        code_version=code_version,
        board_type='weekly',
        through=as_of,
        mode='live',
    )
    if not keys or keys[-1].as_of != as_of:
        raise ValueError('weekly_board_missing')
    for prev_k, curr_k in zip(keys, keys[1:]):
        if (_day(curr_k.as_of) - _day(prev_k.as_of)).days != 7:
            raise ValueError(f'momentum_chain_gap: {prev_k.as_of} -> {curr_k.as_of}')
    return keys


def _assert_cross_week_conservation(held_prev: Dict[str, int], selection: dict, week_as_of: str) -> None:
    locked_map = {x['symbol']: x['streak_weeks'] for x in selection['locked_picks']}
    exited_map = {x['symbol']: x['streak_weeks'] for x in selection['exited_picks']}
    if (not set(locked_map).isdisjoint(exited_map)
            or set(held_prev) != (set(locked_map) | set(exited_map))
            or not all(locked_map[s] == held_prev[s] + 1 for s in locked_map)
            or not all(exited_map[s] == held_prev[s] for s in exited_map)):
        raise ValueError(f'momentum_chain_conservation_failed: {week_as_of}')


def replay_chain(
    keys: Sequence[BoardKey],
    *,
    board_for: Callable[[BoardKey], object],
    payload_for: Callable[[object], dict],
    pool_for: Callable[[object], Sequence[str]],
    code_version: str,
) -> dict:
    """Stream-fold live weekly F2 boards one key at a time into final week's mom2 payload."""
    if not keys:
        raise ValueError('weekly_board_missing')
    for prev_k, curr_k in zip(keys, keys[1:]):
        if (_day(curr_k.as_of) - _day(prev_k.as_of)).days != 7:
            raise ValueError(f'momentum_chain_gap: {prev_k.as_of} -> {curr_k.as_of}')

    held_prev: Dict[str, int] = {}
    final_payload: Optional[dict] = None
    final_pool_symbols: Optional[List[str]] = None
    final_selection: Optional[dict] = None

    for key in keys:
        stored = board_for(key)
        if stored is None or stored.meta.mode != 'live':
            raise ValueError('weekly_board_missing')
        week_as_of = stored.board.as_of
        if week_as_of != key.as_of:
            raise ValueError(f'momentum_chain_week_failed: {key.as_of}')
        try:
            pool_symbols = sorted(set(pool_for(stored)))
        except Exception as exc:
            raise ValueError(f'momentum_pool_unreplayable: {week_as_of}: {exc}') from exc
        try:
            payload = payload_for(stored)
        except Exception as exc:
            raise ValueError(f'momentum_chain_week_failed: {week_as_of}: {exc}') from exc
        selection = select_week(payload['boards']['14w'], pool_symbols, held_prev)
        _assert_cross_week_conservation(held_prev, selection, week_as_of)
        held_prev = {p['symbol']: p['streak_weeks'] for p in selection['selected_picks']}
        final_payload = payload
        final_pool_symbols = pool_symbols
        final_selection = selection

    assert final_payload is not None and final_pool_symbols is not None and final_selection is not None
    final_payload['pool_binding'] = {
        'as_of': final_payload['as_of'],
        'scheme_id': POOL_SCHEME_ID,
        'scheme_hash': scheme_hash(SCHEMES[POOL_SCHEME_ID]),
        'code_version': code_version,
        'pool_symbols': final_pool_symbols,
    }
    final_payload['chain'] = {'weeks': len(keys), 'first_as_of': keys[0].as_of}
    final_payload['selection'] = final_selection

    check_header(final_payload)
    check_board(final_payload)
    check_pool_binding(final_payload, as_of=final_payload['as_of'],
                       pool_symbols=final_pool_symbols, code_version=code_version)
    check_selection(final_payload)
    return final_payload


def write_json(payload: dict, out: Path) -> None:
    fd, temp = tempfile.mkstemp(prefix='.momentum-', suffix='.tmp', dir=out.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, out)
        temp = None
    finally:
        if temp is not None:
            Path(temp).unlink(missing_ok=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='M16 momentum board (read-only)')
    parser.add_argument('--db', type=Path, required=True, help='prosperity.db (snapshot)')
    parser.add_argument('--market-db', type=Path, required=True, help='market.db, opened read-only')
    parser.add_argument('--code-version', required=True)
    parser.add_argument('--as-of', required=True, help='board Saturday, YYYY-MM-DD')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.is_dir() or not args.out.parent.is_dir():
        print(f'--out must be a file in an existing directory: {args.out}', file=sys.stderr)
        return 4
    out = args.out.parent.resolve() / args.out.name
    if any(_overwrites_input(out, path.resolve(), None) for path in (args.db, args.market_db)):
        print(f'--out would overwrite an input: {args.out}', file=sys.stderr)
        return 4
    try:
        for path in (args.db, args.market_db):
            if not path.is_file():
                raise FileNotFoundError(f'database not found: {path.name}')
        generated_at = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        with ProsperityStore(args.db, read_only=True) as store:
            keys = load_live_keys(store, args.as_of, args.code_version)
            market = MarketStore(db_path=args.market_db, read_only=True)
            try:
                def _pool_for(stored) -> List[str]:
                    members = sorted(stored.meta.members)
                    liq = liquidity_top_days(market, members, stored.board.as_of)
                    pool = build_pool(stored, liq, generated_at=stored.meta.computed_at)
                    validate_prosperity_pool(pool, check_freshness=False)
                    return sorted(m['symbol'] for m in pool['members'])

                def _payload_for(stored) -> dict:
                    week = stored.board.as_of
                    members = sorted(stored.meta.members)
                    return build_payload(
                        book=PriceBook.load(market, members, as_of=week),
                        daily_volumes=lambda days: load_daily_dollar_volumes(market, members, days),
                        symbols=members,
                        as_of=week,
                        generated_at=generated_at,
                    )

                payload = replay_chain(
                    keys,
                    board_for=store.get_board,
                    payload_for=_payload_for,
                    pool_for=_pool_for,
                    code_version=args.code_version,
                )
            finally:
                market.close()
        write_json(payload, out)
    except Exception as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 6
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
