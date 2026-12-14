"""M16 momentum board: mom2 (U70 + trend_ok + 20/25/30D WLS acceleration + dual-lock).

Frozen spec: docs/plans/2026-12-08-prosperity-m16-momentum-no2-frozen-spec.md.
Impl plan: docs/plans/2026-12-09-prosperity-m16-momentum-no2-impl.md.
Read-only on market.db; not part of the engine code_version.
"""
from __future__ import annotations

import bisect
import math
import re
import statistics
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from src.data.prosperity_pool import (COVERAGE_MIN, LIQUIDITY_TOP, POOL_SCHEME_ID, _day, _finite,
                                      _is_int, count_top_days, load_daily_dollar_volumes)
from terminal.prosperity.schemes import SCHEMES, scheme_hash

SCHEMA_VERSION = 2
SCORING = 'mom2'                         # no "_": the delivery text goes out with Telegram legacy Markdown
WINDOWS = {'14w': 70}                    # label → trading days (closes = days + 1)
M2_WINDOWS = (20, 25, 30)                # linear-weight WLS acceleration windows (trading days)
VOL_FLOOR = 0.10                         # annualized log-return volatility floor
MAX_HOLDINGS = 10
EXIT_REASONS = ('dropped_from_pool', 'data_unavailable', 'trend_broken', 'cap_evicted')
EXIT_REASON_LABELS = {
    'dropped_from_pool': '掉出景气池',
    'data_unavailable': '数据不可用',
    'trend_broken': '跌破14周趋势',
    'cap_evicted': '满10只优胜劣汰',
}
UNAVAILABLE_REASON_LABELS = {
    'no_price': '缺价',
    'price_gap': '价格缺口',
    'split_unresolved': '拆股未决',
    'split_suspect': '疑似拆股',
    'volume_missing': '缺成交额',
    'ended_early': '行情提前中止',
    'no_start_price': '缺起始价',
}
MAX_LAG_DAYS = 3
TOP_VOLUME_RANK = LIQUIDITY_TOP          # U70: in each day's dollar-volume top 100 ...
LONG_DRAWDOWN_LIMIT = 0.30
_M2_KEYS = frozenset(str(w) for w in M2_WINDOWS)
_SYMBOL = re.compile(r'[A-Z0-9.-]+')     # no "_": Telegram legacy Markdown (issue 016)


def exit_label(reason: str, unavailable_reason: Optional[str] = None) -> str:
    label = EXIT_REASON_LABELS.get(reason, '原因未知')
    if reason == 'data_unavailable':
        if unavailable_reason is not None:
            label += '·' + UNAVAILABLE_REASON_LABELS.get(unavailable_reason, '原因未知')
        label += '·非趋势破位'
    return label


def min_top_volume_days(days: int) -> int:
    """... on a strict majority of the window's days (36 of 70)."""
    return days // 2 + 1


def board_u70_count(board: Mapping) -> int:
    """|U70| over the whole universe, from the per-member days: unscorable members count too."""
    floor = min_top_volume_days(board['days'])
    return (sum(1 for r in board['scored'] if r['in_u70'])
            + sum(1 for n in board['unavailable_top100_days'].values() if n >= floor))


def board_top_cut(board: Mapping) -> int:
    """Rows listed from the long board: min(ceil(|U70| / 5), ceil(|E70| / 2)), counted from the rows."""
    e_count = sum(1 for r in board['scored'] if r['eligible'])
    if e_count == 0:
        return 0
    return min(-(-board_u70_count(board) // 5), -(-e_count // 2))


def top_volume_days(day_volumes: Mapping[str, Mapping], days: Sequence) -> Dict[str, int]:
    """Days each symbol spent in that day's dollar-volume top TOP_VOLUME_RANK; ties go to the symbol."""
    return count_top_days(day_volumes, days, TOP_VOLUME_RANK)


def _udv(closes: np.ndarray, dvs: Sequence[float]) -> Optional[float]:
    """median(up-day dollar volume) / median(down-day dollar volume); None when no down day traded."""
    ups = [v for k, v in enumerate(dvs) if closes[k + 1] > closes[k]]
    dns = [v for k, v in enumerate(dvs) if closes[k + 1] < closes[k]]
    if not ups or not dns or statistics.median(dns) <= 0:
        return None
    udv = float(statistics.median(ups) / statistics.median(dns))
    if not math.isfinite(udv):
        raise ValueError('udv not finite')
    return udv


def _trend_70(closes: np.ndarray) -> Tuple[float, float, float]:
    """Return (ret70, slp70, dd70) over a positive finite close series."""
    c = np.asarray(closes, dtype=float)
    if c.ndim != 1 or len(c) < 2 or not np.all(np.isfinite(c)) or not np.all(c > 0):
        raise ValueError('invalid close series for trend_70')
    ret70 = float(c[-1] / c[0] - 1.0)
    y = np.log(c)
    x = np.arange(len(c), dtype=float)
    dx = x - x.mean()
    dy = y - y.mean()
    slp70 = float(np.dot(dx, dy) / np.dot(dx, dx))
    dd70 = float(1.0 - c[-1] / float(np.max(c)))
    if not (math.isfinite(ret70) and math.isfinite(slp70) and math.isfinite(dd70) and 0.0 <= dd70 <= 1.0):
        raise ValueError('non-finite trend metric')
    return ret70, slp70, dd70


def _is_trend_ok(ret70: float, slp70: float, dd70: float) -> bool:
    return bool(ret70 > 0.0 and slp70 > 0.0 and dd70 <= LONG_DRAWDOWN_LIMIT)


def _m2_single_window(closes: np.ndarray, w: int) -> float:
    """Linear-increasing-weight WLS acceleration score M2(w) on the trailing w+1 closes."""
    if not _is_int(w) or w < 2:
        raise ValueError(f'invalid m2 window: {w!r}')
    c = np.asarray(closes, dtype=float)
    if c.ndim != 1 or len(c) < w + 1:
        raise ValueError(f'short close series for m2({w})')
    cw = c[-(w + 1):]
    if not np.all(np.isfinite(cw)) or not np.all(cw > 0):
        raise ValueError(f'invalid close values for m2({w})')
    y = np.log(cw)
    x = np.arange(w + 1, dtype=float)
    wt = 1.0 + x / float(w)
    wsum = float(np.sum(wt))
    xb = float(np.dot(wt, x) / wsum)
    yb = float(np.dot(wt, y) / wsum)
    dx = x - xb
    dy_y = y - yb
    slp_w = float(np.dot(wt, dx * dy_y) / np.dot(wt, dx * dx))
    sst_w = float(np.dot(wt, dy_y * dy_y))
    if sst_w > 0.0:
        resid = y - (yb + slp_w * dx)
        sse_w = float(np.dot(wt, resid * resid))
        r2_w = max(0.0, min(1.0, 1.0 - sse_w / sst_w))
    else:
        r2_w = 0.0
    vol_w = float(np.std(np.diff(y), ddof=1) * math.sqrt(252.0))
    val = float((252.0 * slp_w / math.sqrt(max(vol_w, VOL_FLOOR))) * r2_w)
    if not math.isfinite(val):
        raise ValueError(f'non-finite m2({w})')
    return val


def score_window(closes: Mapping[str, np.ndarray], daily_volumes: Mapping[str, Sequence[float]], *,
                 top100_days: Optional[Mapping[str, int]] = None) -> List[dict]:
    """Score every symbol of `closes`, best first; only E70 rows get m2/udv/score/rank, the rest score 0."""
    vols: Dict[str, List[float]] = {}
    for s in sorted(closes):
        vols[s] = [float(v) for v in daily_volumes[s]]
        if len(vols[s]) != len(closes[s]) - 1 or not all(math.isfinite(v) and v >= 0 for v in vols[s]):
            raise ValueError(f'invalid daily dollar volume: {s}')
    if top100_days is None:
        span = max((len(v) for v in vols.values()), default=0)
        top100_days = top_volume_days({s: dict(enumerate(v)) for s, v in vols.items()}, range(span))
    rows: List[dict] = []
    for s, dvs in vols.items():
        ret70, slp70, dd70 = _trend_70(closes[s])
        t_ok = _is_trend_ok(ret70, slp70, dd70)
        in_u70 = top100_days[s] >= min_top_volume_days(len(dvs))
        eligible = bool(in_u70 and t_ok)
        udv = _udv(closes[s], dvs) if eligible else None
        m2 = {str(w): _m2_single_window(closes[s], w) for w in M2_WINDOWS} if eligible else None
        rows.append({
            'symbol': s,
            'score': 0.0,
            'return': ret70,
            'slope': slp70,
            'drawdown': dd70,
            'dollar_volume': float(sum(dvs) / len(dvs)),
            'udv': udv,
            'm2': m2,
            'top100_days': int(top100_days[s]),
            'in_u70': in_u70,
            'trend_ok': t_ok,
            'eligible': eligible,
            'rank': None,
        })
    eligible_rows = [r for r in rows if r['eligible']]
    if eligible_rows:
        denom = len(M2_WINDOWS) * len(eligible_rows)     # integer numerator, single division: exact ties
        for r in eligible_rows:
            num = sum(sum(1 for o in eligible_rows if o['m2'][str(w)] <= r['m2'][str(w)])
                      for w in M2_WINDOWS)
            r['score'] = num * 100.0 / denom
    rows.sort(key=lambda r: (-r['score'], r['symbol']))
    for rank, r in enumerate((r for r in rows if r['eligible']), 1):
        r['rank'] = rank
    return rows


def _cap_key(symbol: str, e70_by_sym: Mapping[str, Mapping]) -> Tuple[int, float, str]:
    row = e70_by_sym.get(symbol)
    if row is not None:
        return (0, -float(row['score']), symbol)
    return (1, 0.0, symbol)


def select_week(board: Mapping, pool_symbols: Sequence[str], held_prev: Mapping[str, int]) -> dict:
    """Apply frozen §2.4 ignition, dual-lock retention and 10-stock cap state machine."""
    for sym, weeks in held_prev.items():
        if not isinstance(sym, str) or not _is_int(weeks) or weeks < 1:
            raise ValueError(f'invalid held_prev entry: {sym!r}: {weeks!r}')
    pool_set = set(pool_symbols)
    rows_by_sym = {r['symbol']: r for r in board['scored']}
    e70_by_sym = {r['symbol']: r for r in board['scored'] if r['eligible']}
    trend_ok_set = set(board['trend_ok'])
    cut = board_top_cut(board)
    top_cut_set = {r['symbol'] for r in e70_by_sym.values() if r['rank'] is not None and r['rank'] <= cut}

    ign = {s for s in top_cut_set
           if s in pool_set and (e70_by_sym[s]['udv'] is None or e70_by_sym[s]['udv'] >= 1.0)}

    kept_pre = set()
    unavailable = board['unavailable']
    exited_map: Dict[str, str] = {}
    for s in sorted(held_prev):
        if s not in pool_set:
            exited_map[s] = 'dropped_from_pool'
        elif s in unavailable and unavailable[s] != 'volume_missing':
            exited_map[s] = 'data_unavailable'
        elif s not in trend_ok_set:
            exited_map[s] = 'trend_broken'
        else:
            kept_pre.add(s)

    merged = ign | kept_pre
    ordered_merged = sorted(merged, key=lambda s: _cap_key(s, e70_by_sym))
    if len(ordered_merged) <= MAX_HOLDINGS:
        ordered_curr = ordered_merged
    else:
        ordered_curr = ordered_merged[:MAX_HOLDINGS]
        curr_set = set(ordered_curr)
        for s in sorted(merged - curr_set):
            if s in held_prev:
                exited_map[s] = 'cap_evicted'

    selected_picks: List[dict] = []
    for s in ordered_curr:
        row = rows_by_sym.get(s)
        e_row = e70_by_sym.get(s)
        in_e70 = e_row is not None
        is_locked = s in held_prev
        selected_picks.append({
            'symbol': s,
            'status': 'locked' if is_locked else 'new',
            'streak_weeks': int(held_prev[s]) + 1 if is_locked else 1,
            'in_e70': in_e70,
            'rank': int(e_row['rank']) if in_e70 else None,
            'm2_ens': float(e_row['score']) if in_e70 else None,
            'return': float(row['return']) if row is not None else None,
            'udv': e_row['udv'] if in_e70 else None,
        })
    new_picks = sorted(p['symbol'] for p in selected_picks if p['status'] == 'new')
    locked_picks = sorted(
        ({'symbol': p['symbol'], 'streak_weeks': p['streak_weeks']}
         for p in selected_picks if p['status'] == 'locked'),
        key=lambda x: x['symbol'],
    )
    exited_picks = [
        {'symbol': s, 'reason': exited_map[s], 'streak_weeks': int(held_prev[s])}
        for s in sorted(exited_map)
    ]
    return {
        'cut': cut,
        'max_holdings': MAX_HOLDINGS,
        'selected_picks': selected_picks,
        'new_picks': new_picks,
        'locked_picks': locked_picks,
        'exited_picks': exited_picks,
    }


def reject_non_finite(token: str):
    """json.loads parse_constant: NaN / Infinity never enter a board."""
    raise ValueError(f'non-finite number in momentum board: {token}')


def _unit(value) -> bool:
    return _finite(value) and 0 <= value <= 1


def _opt_close(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return _finite(a) and _finite(b) and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)


def _valid_symbol_list(value) -> bool:
    return (isinstance(value, list) and value == sorted(set(value))
            and all(isinstance(s, str) and bool(_SYMBOL.fullmatch(s)) for s in value))


def check_header(payload) -> List[str]:
    """The universe symbols of a payload whose header this CLI could have written, or ValueError."""
    if (not isinstance(payload, dict) or not _is_int(payload.get('schema_version'))
            or payload['schema_version'] != SCHEMA_VERSION or payload.get('scoring') != SCORING):
        raise ValueError('momentum header invalid')
    boards, universe = payload.get('boards'), payload.get('universe')
    if not isinstance(boards, dict) or set(boards) != set(WINDOWS) or not isinstance(universe, dict):
        raise ValueError('momentum boards or universe invalid')
    _day(payload.get('as_of'))
    symbols = universe.get('symbols')
    if (not _valid_symbol_list(symbols) or not symbols
            or not _is_int(universe.get('count')) or universe['count'] != len(symbols)):
        raise ValueError('momentum universe invalid')
    return symbols


def check_board(payload) -> dict:
    """The one board of a payload passing check_header, if every row matches score_window + trend_ok."""
    (label, days), = WINDOWS.items()
    board, price_day = payload['boards'][label], _day(payload.get('price_date'))
    if not 0 <= (_day(payload['as_of']) - price_day).days <= MAX_LAG_DAYS or not isinstance(board, dict):
        raise ValueError('momentum price_date not bound to as_of')
    window = board.get('window')
    if (not isinstance(window, list) or len(window) != 2 or not _day(window[0]) < _day(window[1]) == price_day
            or not _is_int(board.get('days')) or board['days'] != days):
        raise ValueError('momentum window invalid')
    scored, unavailable, idle = board.get('scored'), board.get('unavailable'), board.get('unavailable_top100_days')
    trend_ok = board.get('trend_ok')
    if (not isinstance(scored, list) or not isinstance(unavailable, dict) or not isinstance(idle, dict)
            or set(idle) != set(unavailable) or not all(_is_int(n) and 0 <= n <= days for n in idle.values())
            or not all(isinstance(s, str) and _SYMBOL.fullmatch(s) and isinstance(why, str) and why
                       for s, why in unavailable.items())):
        raise ValueError('momentum unavailable rows invalid')
    universe_syms = payload['universe']['symbols']
    universe_set = set(universe_syms)
    if not _valid_symbol_list(trend_ok) or not set(trend_ok) <= universe_set:
        raise ValueError('momentum trend_ok invalid')
    trend_ok_set = set(trend_ok)
    for r in scored:
        if (not isinstance(r, dict) or type(r.get('eligible')) is not bool
                or type(r.get('in_u70')) is not bool or type(r.get('trend_ok')) is not bool
                or not all(_finite(r.get(k)) for k in ('score', 'return', 'slope', 'dollar_volume'))
                or not _unit(r.get('drawdown')) or r['dollar_volume'] < 0
                or 'udv' not in r or 'm2' not in r
                or not _is_int(r.get('top100_days')) or not 0 <= r['top100_days'] <= days
                or r['in_u70'] != (r['top100_days'] >= min_top_volume_days(days))
                or r['trend_ok'] != _is_trend_ok(r['return'], r['slope'], r['drawdown'])
                or r['eligible'] != (r['in_u70'] and r['trend_ok'])):
            raise ValueError('momentum scored row invalid')
        if r['eligible']:
            m2 = r['m2']
            if (r['udv'] is not None and not (_finite(r['udv']) and r['udv'] >= 0)
                    or not isinstance(m2, dict) or set(m2) != _M2_KEYS
                    or not all(_finite(v) for v in m2.values())
                    or r['score'] <= 0 or not _is_int(r.get('rank')) or r['rank'] < 1):
                raise ValueError('momentum eligible row invalid')
        else:
            if r['udv'] is not None or r['m2'] is not None or r.get('rank') is not None or r['score'] != 0.0:
                raise ValueError('momentum non-eligible row invalid')
    names = [r.get('symbol') for r in scored]
    if (len(set(names)) != len(names) or not set(names).isdisjoint(unavailable)
            or set(names) | set(unavailable) != universe_set):
        raise ValueError('momentum rows do not partition the universe')
    if len(names) < COVERAGE_MIN * len(universe_syms):
        raise ValueError('momentum coverage below floor')
    for r in scored:
        if (r['symbol'] in trend_ok_set) != r['trend_ok']:
            raise ValueError('momentum trend_ok mismatch with scored rows')
    for s, why in unavailable.items():
        if why != 'volume_missing' and s in trend_ok_set:
            raise ValueError('momentum trend_ok includes non-volume_missing unavailable symbol')
    eligible_rows = [r for r in scored if r['eligible']]
    if eligible_rows:
        denom = len(M2_WINDOWS) * len(eligible_rows)
        for r in eligible_rows:
            expected = sum(sum(1 for o in eligible_rows if o['m2'][str(w)] <= r['m2'][str(w)])
                           for w in M2_WINDOWS) * 100.0 / denom
            if not math.isclose(r['score'], expected, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError('momentum score does not match m2')
    keys = [(-r['score'], r['symbol']) for r in scored]
    ranks = [r['rank'] for r in scored if r['eligible']]
    if keys != sorted(keys) or ranks != list(range(1, len(ranks) + 1)):
        raise ValueError('momentum rows not in score order')
    return board


def _check_pool_binding_structure(payload) -> dict:
    pb = payload.get('pool_binding')
    expected_hash = scheme_hash(SCHEMES[POOL_SCHEME_ID])
    if (not isinstance(pb, dict)
            or pb.get('as_of') != payload['as_of']
            or pb.get('scheme_id') != POOL_SCHEME_ID
            or pb.get('scheme_hash') != expected_hash
            or not isinstance(pb.get('code_version'), str) or not pb['code_version']
            or not _valid_symbol_list(pb.get('pool_symbols'))
            or not set(pb['pool_symbols']) <= set(payload['universe']['symbols'])):
        raise ValueError('momentum pool_binding invalid')
    return pb


def check_pool_binding(payload, *, as_of: str, pool_symbols: Sequence[str],
                       code_version: Optional[str] = None) -> dict:
    """Verify payload's pool_binding matches the caller's F2 pool, as_of and optional code_version."""
    _day(as_of)
    pb = _check_pool_binding_structure(payload)
    if pb['as_of'] != as_of:
        raise ValueError('momentum pool_binding as_of mismatch')
    if code_version is not None and pb['code_version'] != code_version:
        raise ValueError('momentum pool_binding code_version mismatch')
    if not all(isinstance(s, str) for s in pool_symbols) or pb['pool_symbols'] != sorted(set(pool_symbols)):
        raise ValueError('momentum pool_binding symbols mismatch')
    return pb


def check_selection(payload) -> dict:
    """Verify single-week self-consistency of selection, pool_binding and chain metadata."""
    pb = _check_pool_binding_structure(payload)
    chain = payload.get('chain')
    if not isinstance(chain, dict) or not _is_int(chain.get('weeks')) or chain['weeks'] < 1:
        raise ValueError('momentum chain invalid')
    first_day = _day(chain.get('first_as_of'))
    board_day = _day(payload['as_of'])
    if (board_day - first_day).days != 7 * (chain['weeks'] - 1):
        raise ValueError('momentum chain span mismatch')

    sel = payload.get('selection')
    if not isinstance(sel, dict):
        raise ValueError('momentum selection missing')
    (label, _), = WINDOWS.items()
    board = payload['boards'][label]
    expected_cut = board_top_cut(board)
    if (not _is_int(sel.get('cut')) or sel['cut'] != expected_cut
            or not _is_int(sel.get('max_holdings')) or sel['max_holdings'] != MAX_HOLDINGS):
        raise ValueError('momentum selection cut or max_holdings invalid')
    selected = sel.get('selected_picks')
    new_picks = sel.get('new_picks')
    locked_picks = sel.get('locked_picks')
    exited_picks = sel.get('exited_picks')
    if not all(isinstance(x, list) for x in (selected, new_picks, locked_picks, exited_picks)):
        raise ValueError('momentum selection lists invalid')
    if len(selected) > MAX_HOLDINGS:
        raise ValueError('momentum selection exceeds max_holdings')

    rows_by_sym = {r['symbol']: r for r in board['scored']}
    e70_by_sym = {r['symbol']: r for r in board['scored'] if r['eligible']}
    trend_ok_set = set(board['trend_ok'])
    pool_set = set(pb['pool_symbols'])

    sel_syms: List[str] = []
    sel_cap_keys: List[Tuple[int, float, str]] = []
    for p in selected:
        if not isinstance(p, dict):
            raise ValueError('momentum selected_pick invalid')
        s = p.get('symbol')
        status = p.get('status')
        streak = p.get('streak_weeks')
        in_e70 = p.get('in_e70')
        if (not isinstance(s, str) or not _SYMBOL.fullmatch(s) or s not in pool_set
                or status not in ('new', 'locked') or not _is_int(streak) or type(in_e70) is not bool
                or in_e70 != (s in e70_by_sym)):
            raise ValueError('momentum selected_pick fields invalid')
        if in_e70:
            er = e70_by_sym[s]
            if (not _is_int(p.get('rank')) or p['rank'] != er['rank']
                    or not _opt_close(p.get('m2_ens'), er['score'])
                    or not _opt_close(p.get('return'), er['return'])
                    or not _opt_close(p.get('udv'), er['udv'])):
                raise ValueError('momentum selected_pick e70 mismatch')
        else:
            row = rows_by_sym.get(s)
            expected_ret = row['return'] if row is not None else None
            if (p.get('rank') is not None or p.get('m2_ens') is not None or p.get('udv') is not None
                    or not _opt_close(p.get('return'), expected_ret)):
                raise ValueError('momentum selected_pick non-e70 mismatch')
        if status == 'new':
            if (streak != 1 or not in_e70 or p['rank'] > expected_cut
                    or not (p['udv'] is None or p['udv'] >= 1.0)):
                raise ValueError('momentum new pick violates ignition rule')
        else:
            if not 2 <= streak <= chain['weeks'] or s not in trend_ok_set:
                raise ValueError('momentum locked pick violates dual-lock rule')
        sel_syms.append(s)
        sel_cap_keys.append(_cap_key(s, e70_by_sym))

    if len(set(sel_syms)) != len(sel_syms) or sel_cap_keys != sorted(sel_cap_keys):
        raise ValueError('momentum selected_picks order or uniqueness invalid')

    expected_ign = {
        r['symbol'] for r in e70_by_sym.values()
        if r['rank'] <= expected_cut and r['symbol'] in pool_set and (r['udv'] is None or r['udv'] >= 1.0)
    }
    for s in sorted(expected_ign - set(sel_syms)):
        if len(selected) < MAX_HOLDINGS or _cap_key(s, e70_by_sym) <= sel_cap_keys[-1]:
            raise ValueError('momentum selection omitted eligible ignition pick')

    expected_new = sorted(p['symbol'] for p in selected if p['status'] == 'new')
    expected_locked = sorted(
        ({'symbol': p['symbol'], 'streak_weeks': p['streak_weeks']}
         for p in selected if p['status'] == 'locked'),
        key=lambda x: x['symbol'],
    )
    if new_picks != expected_new:
        raise ValueError('momentum new_picks mismatch')
    if (not all(isinstance(x, dict) and set(x) == {'symbol', 'streak_weeks'} and _is_int(x['streak_weeks'])
                for x in locked_picks)
            or locked_picks != expected_locked):
        raise ValueError('momentum locked_picks mismatch')

    exit_syms: List[str] = []
    unavailable = board['unavailable']
    for e in exited_picks:
        if (not isinstance(e, dict) or set(e) != {'symbol', 'reason', 'streak_weeks'}
                or not isinstance(e['symbol'], str) or not _SYMBOL.fullmatch(e['symbol'])
                or e['reason'] not in EXIT_REASONS
                or not _is_int(e['streak_weeks']) or not 1 <= e['streak_weeks'] < chain['weeks']):
            raise ValueError('momentum exited_pick invalid')
        s, reason = e['symbol'], e['reason']
        data_unavailable = s in unavailable and unavailable[s] != 'volume_missing'
        if reason == 'dropped_from_pool':
            if s in pool_set:
                raise ValueError('momentum dropped_from_pool still in pool')
        elif reason == 'data_unavailable':
            if s not in pool_set or not data_unavailable:
                raise ValueError('momentum data_unavailable inconsistent with board')
        elif reason == 'trend_broken':
            if s not in pool_set or s in trend_ok_set or data_unavailable:
                raise ValueError('momentum trend_broken inconsistent with board')
        elif reason == 'cap_evicted':
            if (len(selected) != MAX_HOLDINGS or s not in pool_set or s not in trend_ok_set
                    or _cap_key(s, e70_by_sym) <= sel_cap_keys[-1]):
                raise ValueError('momentum cap_evicted inconsistent with cap rule')
        exit_syms.append(s)

    if exit_syms != sorted(set(exit_syms)) or not set(exit_syms).isdisjoint(sel_syms):
        raise ValueError('momentum exited_picks order or overlap invalid')
    if chain['weeks'] == 1 and (locked_picks or exited_picks):
        raise ValueError('momentum cold-start week cannot have locked or exited picks')
    return sel


def chain_successor(prev_payload: Any, *, as_of: str) -> Tuple[Dict[str, int], dict]:
    """Continue the previous week's selection across engine versions of the same scheme."""
    core = {'as_of', 'price_date', 'schema_version', 'scoring', 'universe',
            'boards', 'pool_binding', 'chain', 'selection'}
    if not isinstance(prev_payload, dict) or not core <= prev_payload.keys():
        raise ValueError('momentum_chain_prev_invalid')
    binding = prev_payload['pool_binding']
    if (not isinstance(binding, dict)
            or not all(isinstance(binding.get(k), str) for k in ('scheme_id', 'scheme_hash'))
            or not isinstance(prev_payload['scoring'], str)):
        raise ValueError('momentum_chain_prev_invalid')
    if (binding['scheme_id'] != POOL_SCHEME_ID
            or binding['scheme_hash'] != scheme_hash(SCHEMES[POOL_SCHEME_ID])
            or prev_payload['scoring'] != SCORING):
        raise ValueError('momentum_chain_scheme_changed')
    try:
        check_header(prev_payload)
        check_board(prev_payload)
        selection = check_selection(prev_payload)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError('momentum_chain_prev_invalid') from exc
    prev_as_of = prev_payload['as_of']
    if (_day(as_of) - _day(prev_as_of)).days != 7:
        raise ValueError(f'momentum_chain_gap: {prev_as_of} -> {as_of}')
    previous_chain = prev_payload['chain']
    held = {p['symbol']: p['streak_weeks'] for p in selection['selected_picks']}
    return held, {'weeks': previous_chain['weeks'] + 1, 'first_as_of': previous_chain['first_as_of']}


def build_payload(*, book, daily_volumes: Callable[[Sequence[str]], Mapping[str, Mapping[str, float]]],
                  symbols: Sequence[str], as_of: str, generated_at: str) -> dict:
    """The board for one universe. Fails closed: stale prices, short calendar, thin coverage."""
    board_day = _day(as_of)
    members = sorted(set(symbols))
    if not members:
        raise ValueError('momentum_no_members')
    calendar = book.calendar
    end_i = bisect.bisect_right(calendar, as_of) - 1
    if end_i < 0:
        raise ValueError(f'momentum_window_short: no trading day on or before {as_of}')
    lag = (board_day - _day(calendar[end_i])).days
    if lag > MAX_LAG_DAYS:
        raise ValueError(f'momentum_prices_stale: last trading day {calendar[end_i]} is {lag} days before {as_of}')
    if end_i < max(WINDOWS.values()):
        raise ValueError(f'momentum_window_short: {end_i + 1} trading days < {max(WINDOWS.values()) + 1}')
    boards = {}
    for label, days in WINDOWS.items():
        start_i = end_i - days
        closes, unavailable = {}, {}
        for symbol in members:
            series, why = book.window_closes(symbol, start_i, end_i)
            if series is None:
                unavailable[symbol] = why
            else:
                closes[symbol] = series
        # Compute trend_ok on all valid 71-day price series BEFORE dropping volume_missing symbols.
        trend_ok = sorted(s for s, series in closes.items() if _is_trend_ok(*_trend_70(series)))
        window_days = calendar[start_i + 1:end_i + 1]
        raw, wanted = daily_volumes(window_days), set(window_days)
        day_volumes = {s: {d: float(v) for d, v in raw[s].items() if d in wanted and math.isfinite(v) and v >= 0}
                       for s in members if s in raw}          # members only: an outsider never takes a top slot
        for symbol in list(closes):
            if not all(d in day_volumes.get(symbol, {}) for d in window_days):
                del closes[symbol]
                unavailable[symbol] = 'volume_missing'
        if len(closes) < COVERAGE_MIN * len(members):
            raise ValueError(f'momentum_coverage_below_floor: {label} {len(closes)}/{len(members)}')
        counts = top_volume_days(day_volumes, window_days)
        scored = score_window(closes, {s: [day_volumes[s][d] for d in window_days] for s in closes},
                              top100_days=counts)
        names = [r['symbol'] for r in scored]
        if sorted([*names, *unavailable]) != members:          # every member exactly once
            raise ValueError(f'momentum_universe_mismatch: {label}')
        first, last = calendar[start_i], calendar[end_i]
        boards[label] = {
            'days': days, 'window': [first, last], 'scored': scored,
            'trend_ok': trend_ok,
            'unavailable': dict(sorted(unavailable.items())),
            'unavailable_top100_days': {s: int(counts.get(s, 0)) for s in sorted(unavailable)},
            'adjustments': [{'symbol': s, 'date': d, 'factor': f} for s, d, f in book.adjustments
                            if s in closes and first < d <= last]}
    return {'schema_version': SCHEMA_VERSION, 'as_of': as_of, 'generated_at': generated_at,
            'price_date': calendar[end_i], 'scoring': SCORING,
            'universe': {'count': len(members), 'symbols': members}, 'boards': boards}
