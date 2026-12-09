#!/usr/bin/env python3
"""Read-only 5-week live market.db acceptance replay for M16 mom2 (OWE-48).

Pure in-memory replay: opens market.db strictly read-only, creates NO temporary
prosperity.db, verifies 2026-11-07..2026-12-05 picks/reasons/streaks against the
frozen spec truth anchor with independent conservation assertions, checks DB
size/mtime invariance, and measures single-week momentum latency t1 (t1*52 <= 600s).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.research.momentum_board import (  # noqa: E402
    MAX_HOLDINGS, build_payload, check_board, check_header, check_pool_binding,
    check_selection, load_daily_dollar_volumes, select_week,
)
from backtest.research.prosperity_health import (  # noqa: E402
    BoardView, PriceBook, Row, pool_members,
)
from src.data.market_store import MarketStore  # noqa: E402
from src.data.prosperity_pool import POOL_SCHEME_ID, liquidity_top_days  # noqa: E402
from terminal.prosperity.factors import compute_factor_row  # noqa: E402
from terminal.prosperity.freeze import saturday as parse_saturday  # noqa: E402
from terminal.prosperity.inputs import build_packets  # noqa: E402
from terminal.prosperity.kernel import score_board  # noqa: E402
from terminal.prosperity.schemes import SCHEMES, scheme_hash  # noqa: E402
from terminal.prosperity.version import code_version  # noqa: E402

EXPECTED_CODE_VERSION = '259bbae18813efc7'
FREEZE_WEEK = '2026-09-26'
CHECK_WEEKS = ('2026-11-07', '2026-11-14', '2026-11-21', '2026-11-28', '2026-12-05')
SEED_HELD_PREV: Dict[str, int] = {'AAPL': 14, 'AMGN': 2, 'CVX': 9, 'PLTR': 12}

EXPECTED_TRUTH = {
    '2026-11-07': {
        'new': ['ABBV', 'MRNA'],
        'locked': [('AMGN', 3), ('CVX', 10), ('PLTR', 13)],
        'exited': [('AAPL', 'dropped_from_pool', 14)],
    },
    '2026-11-14': {
        'new': [],
        'locked': [('ABBV', 2), ('AMGN', 4), ('CVX', 11), ('MRNA', 2), ('PLTR', 14)],
        'exited': [],
    },
    '2026-11-21': {
        'new': ['APP'],
        'locked': [('ABBV', 3), ('AMGN', 5), ('CVX', 12), ('MRNA', 3)],
        'exited': [('PLTR', 'trend_broken', 14)],
    },
    '2026-11-28': {
        'new': [],
        'locked': [('ABBV', 4), ('AMGN', 6), ('APP', 2), ('CVX', 13), ('MRNA', 4)],
        'exited': [],
    },
    '2026-12-05': {
        'new': [],
        'locked': [('ABBV', 5), ('AMGN', 7), ('APP', 3), ('CVX', 14), ('MRNA', 5)],
        'exited': [],
    },
}


def _stat_snapshot(market_db: Path) -> Dict[str, Optional[Tuple[int, int]]]:
    targets = [
        market_db,
        Path(str(market_db) + '-wal'),
        market_db.parent / 'prosperity.db',
        market_db.parent / 'prosperity.db-wal',
    ]
    out: Dict[str, Optional[Tuple[int, int]]] = {}
    for p in targets:
        if p.exists():
            st = p.stat()
            out[str(p)] = (st.st_size, st.st_mtime_ns)
        else:
            out[str(p)] = None
    return out


def _replay_cutoff(as_of: str) -> datetime:
    return datetime.combine(parse_saturday(as_of) + timedelta(days=1), datetime.min.time(), timezone.utc)


def _compute_f2_board(market: MarketStore, as_of: str, *, frozen, version: str, cache: dict):
    cutoff = _replay_cutoff(as_of)
    packets, meta = build_packets(market, as_of, mode='replay', cutoff=cutoff, cache=cache)
    errors = dict(meta['errors'])
    good, factors = [], []
    for packet in packets:
        try:
            factors.append(compute_factor_row(packet))
            good.append(packet)
        except Exception as exc:
            errors[packet.symbol] = f'factor: {type(exc).__name__}: {exc}'
    members = sorted({p.symbol for p in good} | set(errors))
    board = score_board(factors, SCHEMES[POOL_SCHEME_ID], frozen=frozen, as_of=as_of, code_version=version)
    return board, members


def _to_board_view(board, as_of: str) -> BoardView:
    rows = tuple(
        Row(
            symbol=r.symbol, status=r.status, grade=r.grade, rank=r.rank, score=r.score,
            sector=None, pit_basis='replay', beta=None, breakdown={},
            family_scores=dict(r.family_scores), badges=tuple(r.badges),
        )
        for r in board.rows
    )
    return BoardView(
        scheme_id=board.scheme_id, scheme_hash=board.scheme_hash, code_version=board.code_version,
        as_of=as_of, quarter_label=None, frozen_at=None, board_type='weekly', mode='replay', rows=rows,
    )


def _independent_conservation_check(
    held_prev: Dict[str, int],
    pool_syms: List[str],
    sel: dict,
    week: str,
) -> None:
    prev_set = set(held_prev)
    pool_set = set(pool_syms)
    selected = sel['selected_picks']
    sel_syms = [p['symbol'] for p in selected]
    sel_set = set(sel_syms)
    new_set = set(sel['new_picks'])
    locked_map = {x['symbol']: x['streak_weeks'] for x in sel['locked_picks']}
    exited_map = {x['symbol']: (x['reason'], x['streak_weeks']) for x in sel['exited_picks']}
    locked_set = set(locked_map)
    exited_set = set(exited_map)

    assert len(sel_syms) == len(sel_set) <= MAX_HOLDINGS, f'{week}: duplicate or >10 selected'
    assert sel_set <= pool_set, f'{week}: selected outside pool'
    assert new_set.isdisjoint(locked_set), f'{week}: new overlaps locked'
    assert sel_set == (new_set | locked_set), f'{week}: selected != new U locked'
    assert new_set.isdisjoint(prev_set), f'{week}: new overlaps held_prev'
    assert locked_set.isdisjoint(exited_set), f'{week}: locked overlaps exited'
    assert prev_set == (locked_set | exited_set), f'{week}: held_prev != locked U exited'
    for s, wk in locked_map.items():
        assert wk == held_prev[s] + 1, f'{week}: locked streak mismatch for {s}'
    for s, (_, wk) in exited_map.items():
        assert wk == held_prev[s], f'{week}: exited streak mismatch for {s}'
    for p in selected:
        if p['status'] == 'new':
            assert p['streak_weeks'] == 1, f'{week}: new streak != 1 for {p["symbol"]}'


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='Read-only 5-week mom2 acceptance replay check')
    parser.add_argument('--market-db', type=Path, required=True)
    args = parser.parse_args(argv)

    version = code_version()
    if version != EXPECTED_CODE_VERSION:
        raise SystemExit(f'FAIL: code_version={version} != {EXPECTED_CODE_VERSION}')

    before_stats = _stat_snapshot(args.market_db)
    market = MarketStore(db_path=args.market_db, read_only=True)
    try:
        cache: dict = {}
        print(f'[1/3] Computing {FREEZE_WEEK} F2 frozen params in memory (code_version={version})...')
        freeze_board, _ = _compute_f2_board(market, FREEZE_WEEK, frozen=None, version=version, cache=cache)
        frozen_params = freeze_board.params

        print('[2/3] Replaying 5 Saturdays (2026-11-07 .. 2026-12-05) with production mom2 path...')
        held_prev = dict(SEED_HELD_PREV)
        f2_hash = scheme_hash(SCHEMES[POOL_SCHEME_ID])
        week_timings: List[float] = []
        diffs = 0
        conservation_violations = 0
        replay_t0 = time.perf_counter()

        for idx, week in enumerate(CHECK_WEEKS):
            f2_board, members = _compute_f2_board(market, week, frozen=frozen_params, version=version, cache=cache)
            view = _to_board_view(f2_board, week)

            t0 = time.perf_counter()
            liq = liquidity_top_days(market, members, week)
            pool_tuple = pool_members(view, dict(liq.top_days))
            if pool_tuple is None:
                raise RuntimeError(f'pool_members returned None for {week}')
            pool_syms = sorted(pool_tuple)
            book = PriceBook.load(market, members, as_of=week)
            payload = build_payload(
                book=book,
                daily_volumes=lambda days: load_daily_dollar_volumes(market, members, days),
                symbols=members,
                as_of=week,
                generated_at=datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
            )
            sel = select_week(payload['boards']['14w'], pool_syms, held_prev)
            dt = time.perf_counter() - t0
            week_timings.append(dt)

            # Attach binding/chain/selection metadata and run all 4 production validators.
            chain_weeks = 15 + idx
            first_as_of = (date.fromisoformat(week) - timedelta(days=7 * (chain_weeks - 1))).isoformat()
            payload['pool_binding'] = {
                'as_of': week, 'scheme_id': POOL_SCHEME_ID, 'scheme_hash': f2_hash,
                'code_version': version, 'pool_symbols': pool_syms,
            }
            payload['chain'] = {'weeks': chain_weeks, 'first_as_of': first_as_of}
            payload['selection'] = sel
            check_header(payload)
            check_board(payload)
            check_pool_binding(payload, as_of=week, pool_symbols=pool_syms, code_version=version)
            check_selection(payload)

            try:
                _independent_conservation_check(held_prev, pool_syms, sel, week)
            except AssertionError as exc:
                conservation_violations += 1
                print(f'  CONSERVATION FAIL {week}: {exc}')

            got_new = sel['new_picks']
            got_locked = [(x['symbol'], x['streak_weeks']) for x in sel['locked_picks']]
            got_exited = [(x['symbol'], x['reason'], x['streak_weeks']) for x in sel['exited_picks']]
            exp = EXPECTED_TRUTH[week]
            ok = (got_new == exp['new'] and got_locked == exp['locked'] and got_exited == exp['exited'])
            if not ok:
                diffs += 1
            status = 'MATCH' if ok else 'DIFF'
            print(f'  {week} [{status}] ({dt:.2f}s) pool={len(pool_syms)} cut={sel["cut"]} '
                  f'new={got_new} locked={got_locked} exited={got_exited}')
            if not ok:
                print(f'    EXPECTED: new={exp["new"]} locked={exp["locked"]} exited={exp["exited"]}')

            held_prev = {p['symbol']: p['streak_weeks'] for p in sel['selected_picks']}
        replay_total = time.perf_counter() - replay_t0
    finally:
        market.close()

    after_stats = _stat_snapshot(args.market_db)
    db_unchanged = (before_stats == after_stats)
    t1_avg = sum(week_timings) / len(week_timings)
    t1_max = max(week_timings)
    est_52w = t1_max * 52.0

    print('[3/3] Summary:')
    print(f'  code_version:           {version} (OK)')
    print(f'  5-week truth diffs:     {diffs}')
    print(f'  conservation violations:{conservation_violations}')
    print(f'  DB size/mtime unchanged:{db_unchanged}')
    print(f'  single-week mom2 compute time (excl. get_board/build_pool DB I/O): '
          f'avg={t1_avg:.2f}s, max={t1_max:.2f}s -> max*52={est_52w:.1f}s (limit 600s)')
    print(f'  full 5-week in-memory replay (incl. F2 scoring + pool): {replay_total:.2f}s')

    if diffs != 0 or conservation_violations != 0 or not db_unchanged or est_52w > 600.0:
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
