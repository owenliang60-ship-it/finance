#!/usr/bin/env python3
"""M16 momentum board (mom2): continue the previous selection for one live F2 week.

Read-only on both databases; writes only --out (atomically).
Frozen spec: docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md.
Impl plan: docs/plans/2026-12-09-prosperity-m16-momentum-no2-impl.md.
Exit codes: 0 written; 4 invalid --out or --chain-start; 6 anything else (nothing written; last stderr line names reason).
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

from backtest.research.momentum_board import (build_payload, chain_successor, check_board, check_header,  # noqa: E402
                                              check_pool_binding, check_selection,
                                              load_daily_dollar_volumes, reject_non_finite, select_week)
from backtest.research.prosperity_health import PriceBook  # noqa: E402
from scripts.prosperity_web import _overwrites_input  # noqa: E402  (identity-based, APFS-safe)
from src.data.market_store import MarketStore  # noqa: E402
from src.data.prosperity_pool import (POOL_SCHEME_ID, _day, build_pool,  # noqa: E402
                                      liquidity_top_days, validate_prosperity_pool)
from src.data.prosperity_storage import BoardKey  # noqa: E402
from src.data.prosperity_store import ProsperityStore  # noqa: E402
from terminal.prosperity.schemes import SCHEMES, scheme_hash  # noqa: E402


def load_prev(path: Path, as_of: str) -> Tuple[Dict[str, int], dict]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'), parse_constant=reject_non_finite)
    except FileNotFoundError as exc:
        raise ValueError('momentum_chain_prev_missing') from exc
    except ValueError as exc:
        raise ValueError('momentum_chain_prev_invalid') from exc
    return chain_successor(payload, as_of=as_of)


def _assert_cross_week_conservation(held_prev: Dict[str, int], selection: dict, week_as_of: str) -> None:
    locked_map = {x['symbol']: x['streak_weeks'] for x in selection['locked_picks']}
    exited_map = {x['symbol']: x['streak_weeks'] for x in selection['exited_picks']}
    if (not set(locked_map).isdisjoint(exited_map)
            or set(held_prev) != (set(locked_map) | set(exited_map))
            or not all(locked_map[s] == held_prev[s] + 1 for s in locked_map)
            or not all(exited_map[s] == held_prev[s] for s in exited_map)):
        raise ValueError(f'momentum_chain_conservation_failed: {week_as_of}')


def build_week(
    stored,
    *,
    held_prev: Dict[str, int],
    chain: dict,
    payload_for: Callable[[object], dict],
    pool_for: Callable[[object], Sequence[str]],
    code_version: str,
) -> dict:
    week_as_of = stored.board.as_of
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
    payload['pool_binding'] = {
        'as_of': week_as_of,
        'scheme_id': POOL_SCHEME_ID,
        'scheme_hash': scheme_hash(SCHEMES[POOL_SCHEME_ID]),
        'code_version': code_version,
        'pool_symbols': pool_symbols,
    }
    payload['chain'] = chain
    payload['selection'] = selection
    check_header(payload)
    check_board(payload)
    check_pool_binding(payload, as_of=week_as_of, pool_symbols=pool_symbols, code_version=code_version)
    check_selection(payload)
    return payload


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
    chain_args = parser.add_mutually_exclusive_group(required=True)
    chain_args.add_argument('--prev', type=Path, help="previous week's frozen momentum JSON")
    chain_args.add_argument('--chain-start', help='explicit cold start on this board Saturday')
    args = parser.parse_args(argv)
    if args.chain_start is not None and args.chain_start != args.as_of:
        print('chain_start_must_equal_as_of', file=sys.stderr)
        return 4
    if args.out.is_dir() or not args.out.parent.is_dir():
        print(f'--out must be a file in an existing directory: {args.out}', file=sys.stderr)
        return 4
    out = args.out.parent.resolve() / args.out.name
    if any(_overwrites_input(out, path.resolve(), None) for path in (args.db, args.market_db, args.prev) if path is not None):
        print(f'--out would overwrite an input: {args.out}', file=sys.stderr)
        return 4
    try:
        _day(args.as_of)
        if args.prev is None:
            held_prev, chain = {}, {'weeks': 1, 'first_as_of': args.as_of}
        else:
            held_prev, chain = load_prev(args.prev, args.as_of)
        for path in (args.db, args.market_db):
            if not path.is_file():
                raise FileNotFoundError(f'database not found: {path.name}')
        generated_at = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        with ProsperityStore(args.db, read_only=True) as store:
            stored = store.get_board(BoardKey(
                'weekly', args.as_of, scheme_hash(SCHEMES[POOL_SCHEME_ID]), args.code_version,
            ))
            if stored is None or stored.meta.mode != 'live':
                raise ValueError('weekly_board_missing')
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

                payload = build_week(
                    stored,
                    held_prev=held_prev,
                    chain=chain,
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
