"""M16 momentum board: mom2 (U70 + trend_ok + 20/25/30D WLS acceleration + dual-lock), payload, CLI."""
import copy
import json
import math
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from backtest.research import momentum_board as mb
from src.data.prosperity_pool import POOL_SCHEME_ID
from terminal.prosperity.schemes import SCHEMES, scheme_hash

L = 70                                                              # the 14-week window: L days, L + 1 closes


def _path(start, end, n=L + 1):
    return np.linspace(start, end, n)


def _exp_path(rate, start=100.0, n=L + 1):
    return start * np.exp(rate * np.arange(n, dtype=float))


def _flat(v=5e8, n=L):
    return [v] * n


def _longs(rows):
    return sorted((r for r in rows if r['eligible']), key=lambda r: r['rank'])


def _score(closes, vols=None, **kw):
    return mb.score_window(closes, vols or {s: _flat() for s in closes}, **kw)


def _zigzag():
    """Up 4 on even steps, down 2 on odd steps; the last step is flat (no up, no down)."""
    closes = [100.0 + k + (3 if k % 2 else 0) for k in range(L + 1)]
    closes[L] = closes[L - 1]
    return np.array(closes)


def _attach_meta(payload, pool_symbols, held_prev=None, *, code_version='test-v1',
                 weeks=1, first_as_of=None):
    out = copy.deepcopy(payload)
    out['pool_binding'] = {
        'as_of': out['as_of'],
        'scheme_id': POOL_SCHEME_ID,
        'scheme_hash': scheme_hash(SCHEMES[POOL_SCHEME_ID]),
        'code_version': code_version,
        'pool_symbols': sorted(set(pool_symbols)),
    }
    out['chain'] = {'weeks': weeks, 'first_as_of': first_as_of or out['as_of']}
    out['selection'] = mb.select_week(out['boards']['14w'], pool_symbols, held_prev or {})
    return out


def test_constants_are_the_mom2_frozen_rule():
    assert mb.SCORING == 'mom2' and '_' not in mb.SCORING           # Telegram legacy Markdown: no bare "_"
    assert mb.SCHEMA_VERSION == 2 and mb.WINDOWS == {'14w': 70} and mb.MAX_LAG_DAYS == 3
    assert mb.M2_WINDOWS == (20, 25, 30) and mb.VOL_FLOOR == 0.10 and mb.MAX_HOLDINGS == 10
    assert mb.EXIT_REASONS == ('dropped_from_pool', 'data_unavailable', 'trend_broken', 'cap_evicted')
    assert mb.TOP_VOLUME_RANK == 100 and mb.LONG_DRAWDOWN_LIMIT == 0.30
    assert not hasattr(mb, 'UDV_WEIGHTS')
    assert [mb.min_top_volume_days(n) for n in (70, 71, 2)] == [36, 36, 2]     # a strict majority of days


def test_m2_single_window_analytical_polyfit_and_flat_line():
    exp_c = _exp_path(0.01)
    expected_exp = 252.0 * 0.01 / math.sqrt(0.10)                   # ≈ 7.968939703624316
    for w in mb.M2_WINDOWS:
        assert mb._m2_single_window(exp_c, w) == pytest.approx(expected_exp, rel=1e-12, abs=1e-12)
    assert mb._m2_single_window(exp_c, 20) == pytest.approx(7.968939703624316, abs=1e-12)

    # Cross-check against np.polyfit(x, y, 1, w=np.sqrt(wt)) substituted back into full M2 formula.
    rng = np.random.default_rng(42)
    noisy = 100.0 * np.exp(np.cumsum(0.004 + rng.normal(0.0, 0.018, size=L + 1)))
    for w in mb.M2_WINDOWS:
        cw = noisy[-(w + 1):]
        x = np.arange(w + 1, dtype=float)
        y = np.log(cw)
        wt = 1.0 + x / float(w)
        slp_ref, intercept_ref = np.polyfit(x, y, 1, w=np.sqrt(wt))
        yb = np.average(y, weights=wt)
        sst = float(np.sum(wt * (y - yb) ** 2))
        sse = float(np.sum(wt * (y - (slp_ref * x + intercept_ref)) ** 2))
        r2_ref = max(0.0, min(1.0, 1.0 - sse / sst))
        vol_ref = float(np.std(np.diff(y), ddof=1) * math.sqrt(252.0))
        m2_ref = (252.0 * slp_ref / math.sqrt(max(vol_ref, 0.10))) * r2_ref
        assert abs(mb._m2_single_window(noisy, w) - m2_ref) < 1e-12

    # Flat line: sst == 0 -> M2(w) == 0.0 (no division by zero / NaN).
    flat_c = np.full(L + 1, 50.0)
    for w in mb.M2_WINDOWS:
        assert mb._m2_single_window(flat_c, w) == 0.0


def test_score_window_ranks_e70_with_m2_ens_and_zeroes_the_rest():
    closes = {
        'FAST': _exp_path(0.008),
        'SLOW': _exp_path(0.003),
        'DOWN': _path(100, 60),
        'FLAT': np.full(L + 1, 50.0),
    }
    rows = _score(closes)
    assert [r['symbol'] for r in rows] == ['FAST', 'SLOW', 'DOWN', 'FLAT']
    top = _longs(rows)
    assert [r['symbol'] for r in top] == ['FAST', 'SLOW'] and [r['rank'] for r in top] == [1, 2]
    assert top[0]['score'] == pytest.approx(100.0) and top[1]['score'] == pytest.approx(50.0)
    assert set(top[0]['m2']) == {'20', '25', '30'}
    assert all(r['rank'] is None and r['score'] == 0.0 and r['eligible'] is False
               and r['udv'] is None and r['m2'] is None for r in rows[2:])
    assert set(rows[0]) == {'symbol', 'score', 'return', 'slope', 'drawdown', 'dollar_volume',
                            'udv', 'm2', 'top100_days', 'in_u70', 'trend_ok', 'eligible', 'rank'}
    assert all(r['top100_days'] == L and r['in_u70'] is True for r in rows)


def test_percentiles_are_taken_inside_e70_only_with_exact_integer_ties():
    base = {'A': _exp_path(0.005), 'B': _exp_path(0.005), 'C': _exp_path(0.002)}
    alone = {r['symbol']: r['score'] for r in _score(base)}
    crowded = {r['symbol']: r['score'] for r in _score({**base, 'DOWN': _path(100, 30), 'DOWN2': _path(100, 95)})}
    assert crowded['A'] == alone['A'] == alone['B'] == 100.0        # exact integer-numerator tie
    assert crowded['C'] == alone['C'] == pytest.approx(100.0 / 3.0)
    assert crowded['DOWN'] == crowded['DOWN2'] == 0.0
    rows = _score(base)
    assert [r['symbol'] for r in _longs(rows)] == ['A', 'B', 'C']   # alphabetical tie-break


def test_drawdown_gate_boundary_0_30_vs_0_3001():
    assert mb._is_trend_ok(0.1, 0.001, 0.30) is True
    assert mb._is_trend_ok(0.1, 0.001, 0.3001) is False
    # Build two paths with ret70 > 0, slp70 > 0 and dd70 <= 0.30 vs 0.3001.
    ok_c = np.linspace(100.0, 200.0, L + 1)
    ok_c[-2] = 200.0
    ok_c[-1] = math.nextafter(140.0, 200.0)                         # IEEE-754 largest float <= 0.30 drawdown
    bad_c = np.linspace(100.0, 200.0, L + 1)
    bad_c[-2] = 200.0
    bad_c[-1] = 200.0 * (1.0 - 0.3001)                              # dd = 0.3001 > 0.30
    rows = {r['symbol']: r for r in _score({'OK': ok_c, 'BAD': bad_c})}
    assert rows['OK']['drawdown'] == pytest.approx(0.30, abs=1e-12)
    assert rows['OK']['trend_ok'] is True and rows['OK']['eligible'] is True
    assert rows['BAD']['drawdown'] == pytest.approx(0.3001, abs=1e-12)
    assert rows['BAD']['return'] > 0 and rows['BAD']['slope'] > 0
    assert rows['BAD']['trend_ok'] is False and rows['BAD']['eligible'] is False


def test_udv_values_and_none_on_missing_down_day():
    dvs = [6e8 if k % 2 == 0 else 2e8 for k in range(L)]
    dvs[0] = 1e12                                                   # median, not mean
    dvs[L - 1] = 5e12                                               # flat last step ignored
    row = _score({'X': _zigzag()}, {'X': dvs})[0]
    assert row['udv'] == pytest.approx(3.0) and row['dollar_volume'] == pytest.approx(sum(dvs) / L)
    assert row['eligible'] and row['rank'] == 1

    zero_down = [5e8 if k % 2 == 0 else 0.0 for k in range(L)]
    low_udv = [99.0 if k % 2 == 0 else 100.0 for k in range(L)]
    eq_udv = [100.0 if k % 2 == 0 else 100.0 for k in range(L)]
    rows = {r['symbol']: r for r in _score({'P': _zigzag(), 'LO': _zigzag(), 'EQ': _zigzag()},
                                           {'P': zero_down, 'LO': low_udv, 'EQ': eq_udv})}
    assert rows['P']['udv'] is None
    assert rows['LO']['udv'] == pytest.approx(0.99)
    assert rows['EQ']['udv'] == pytest.approx(1.0)
    assert rows['P']['score'] == rows['LO']['score'] == rows['EQ']['score'] == 100.0  # udv doesn't alter m2_ens
    json.dumps(list(rows.values()), allow_nan=False)


def test_u70_and_trend_ok_are_independent(monkeypatch):
    monkeypatch.setattr(mb, 'TOP_VOLUME_RANK', 1)
    closes = {'A': _path(100, 120), 'B': _path(100, 130)}

    def rows(a_days, a_low=0.5):
        vols = {'A': [2.0] * a_days + [a_low] * (L - a_days), 'B': _flat(1.0)}
        return {r['symbol']: r for r in mb.score_window(closes, vols)}
    r36 = rows(36)
    assert [(r36[s]['top100_days'], r36[s]['in_u70']) for s in 'AB'] == [(36, True), (34, False)]
    assert r36['B']['trend_ok'] is True                             # trend_ok independent of in_u70
    assert r36['B']['eligible'] is False and r36['B']['rank'] is None and r36['B']['score'] == 0.0
    assert r36['A']['rank'] == 1
    r34 = rows(34)
    assert (r34['A']['top100_days'], r34['A']['in_u70'], r34['B']['in_u70']) == (34, False, True)
    tie = rows(0, a_low=1.0)
    assert (tie['A']['top100_days'], tie['B']['top100_days']) == (L, 0)


def test_the_daily_top_is_one_hundred_names():
    names = [f'S{i:03d}' for i in range(101)]
    vols = {s: _flat(1e9 - i) for i, s in enumerate(names)}
    rows = {r['symbol']: r for r in mb.score_window({s: _path(100, 120) for s in names}, vols)}
    assert rows['S099']['top100_days'] == L and rows['S100']['top100_days'] == 0
    assert rows['S100']['in_u70'] is False and rows['S100']['trend_ok'] is True
    assert sum(r['eligible'] for r in rows.values()) == 100


def test_explicit_top100_days_override_the_local_count():
    row = mb.score_window({'A': _path(100, 120)}, {'A': _flat()}, top100_days={'A': 35})[0]
    assert (row['top100_days'], row['in_u70'], row['trend_ok'], row['eligible'], row['rank'], row['score']) == (
        35, False, True, False, None, 0.0)


@pytest.mark.parametrize('vols', [_flat(n=L - 1), [float('nan')] + _flat(n=L - 1), [-1.0] + _flat(n=L - 1)],
                         ids=['short', 'nan', 'negative'])
def test_score_window_refuses_bad_volume_input(vols):
    with pytest.raises(ValueError):
        mb.score_window({'A': _path(100, 120)}, {'A': vols})


def _cut_board(u, e, unavailable_days=35):
    return {'days': L, 'scored': [{'in_u70': i < u, 'eligible': i < e} for i in range(60)],
            'unavailable': {'Z': 'price_gap'}, 'unavailable_top100_days': {'Z': unavailable_days}}


@pytest.mark.parametrize('u, e, cut', [(38, 36, 8), (40, 40, 8), (50, 5, 3), (10, 3, 2), (12, 11, 3),
                                       (1, 1, 1), (20, 0, 0), (0, 0, 0)])
def test_board_top_cut_is_min_of_a_fifth_of_u_and_half_of_e(u, e, cut):
    assert mb.board_top_cut(_cut_board(u, e)) == cut


def test_u70_counts_unavailable_members_from_their_days():
    assert mb.board_u70_count(_cut_board(10, 10)) == 10 and mb.board_top_cut(_cut_board(10, 10)) == 2
    assert mb.board_u70_count(_cut_board(10, 10, 36)) == 11 and mb.board_top_cut(_cut_board(10, 10, 36)) == 3


# --- select_week state machine & validators --------------------------------------------------

def _fake_board(rows, trend_ok=None, unavailable=None, u_days=None):
    scored = []
    for r in rows:
        in_u70 = r.get('in_u70', True)
        t_ok = r.get('trend_ok', True)
        elig = in_u70 and t_ok
        scored.append({
            'symbol': r['symbol'],
            'score': r.get('score', 0.0) if elig else 0.0,
            'return': r.get('return', 0.15 if t_ok else -0.10),
            'slope': r.get('slope', 0.002 if t_ok else -0.002),
            'drawdown': r.get('drawdown', 0.05 if t_ok else 0.35),
            'dollar_volume': 1e9,
            'udv': r.get('udv', 1.2) if elig else None,
            'm2': {'20': 1.0, '25': 1.0, '30': 1.0} if elig else None,
            'top100_days': 70 if in_u70 else 10,
            'in_u70': in_u70,
            'trend_ok': t_ok,
            'eligible': elig,
            'rank': r.get('rank') if elig else None,
        })
    if trend_ok is None:
        trend_ok = sorted(r['symbol'] for r in scored if r['trend_ok'])
    return {
        'days': L,
        'window': ['2026-07-01', '2026-11-06'],
        'scored': scored,
        'unavailable': unavailable or {},
        'unavailable_top100_days': u_days or {s: 0 for s in (unavailable or {})},
        'trend_ok': sorted(trend_ok),
        'adjustments': [],
    }


def test_select_week_all_transitions_and_priorities():
    # 15 U70 + 15 E70 -> cut = min(ceil(15/5), ceil(15/2)) = min(3, 8) = 3.
    rows = [
        {'symbol': 'IGN1', 'score': 95.0, 'rank': 1, 'udv': 1.0},       # exact udv == 1.0 -> ignite
        {'symbol': 'IGN2', 'score': 90.0, 'rank': 2, 'udv': None},      # udv is None -> ignite
        {'symbol': 'LOWU', 'score': 85.0, 'rank': 3, 'udv': 0.99},      # udv < 1.0 -> NO ignite
        {'symbol': 'OUTP', 'score': 80.0, 'rank': 4, 'udv': 2.0},       # rank > cut & not in pool
        {'symbol': 'LK_E', 'score': 60.0, 'rank': 5, 'udv': 0.5},       # held, rank > cut, udv < 1 -> still LOCKED
        {'symbol': 'BRK1', 'score': 0.0, 'trend_ok': False},            # held, in pool, trend broken -> trend_broken
        {'symbol': 'DRP1', 'score': 0.0, 'trend_ok': False},            # held, NOT in pool AND trend broken -> dropped_from_pool
        {'symbol': 'LK_U', 'score': 0.0, 'in_u70': False, 'trend_ok': True, 'return': 0.22},  # held, out of U70, trend ok -> LOCKED
    ] + [{'symbol': f'F{i:02d}', 'score': 50.0 - i, 'rank': 6 + i, 'udv': 1.5} for i in range(10)]
    board = _fake_board(
        rows,
        trend_ok=sorted([r['symbol'] for r in rows if r.get('trend_ok', True)] + ['VMIS']),
        unavailable={'VMIS': 'volume_missing', 'PGAP': 'price_gap'},
        u_days={'VMIS': 69, 'PGAP': 0},
    )
    assert mb.board_top_cut(board) == 4                             # 15 scored in U70 + VMIS(69>=36) = 16 -> ceil(16/5)=4
    # Re-check: OUTP has rank 4 (in top_cut!) and udv=2.0, NOT in pool -> must NOT ignite.
    pool = ['IGN1', 'IGN2', 'LOWU', 'LK_E', 'BRK1', 'LK_U', 'VMIS', 'PGAP']
    held_prev = {'LK_E': 2, 'LK_U': 3, 'VMIS': 4, 'BRK1': 5, 'DRP1': 6, 'PGAP': 7}
    sel = mb.select_week(board, pool, held_prev)
    assert sel['cut'] == 4 and sel['max_holdings'] == 10
    assert sel['new_picks'] == ['IGN1', 'IGN2']
    assert sel['locked_picks'] == [
        {'symbol': 'LK_E', 'streak_weeks': 3},
        {'symbol': 'LK_U', 'streak_weeks': 4},
        {'symbol': 'VMIS', 'streak_weeks': 5},
    ]
    assert sel['exited_picks'] == [
        {'symbol': 'BRK1', 'reason': 'trend_broken', 'streak_weeks': 5},
        {'symbol': 'DRP1', 'reason': 'dropped_from_pool', 'streak_weeks': 6},
        {'symbol': 'PGAP', 'reason': 'data_unavailable', 'streak_weeks': 7},
    ]
    # Selected order: E70 descending score (IGN1 95, IGN2 90, LK_E 60), then non-E70 alphabetical (LK_U, VMIS).
    assert [p['symbol'] for p in sel['selected_picks']] == ['IGN1', 'IGN2', 'LK_E', 'LK_U', 'VMIS']
    by_s = {p['symbol']: p for p in sel['selected_picks']}
    assert by_s['LK_U']['in_e70'] is False and by_s['LK_U']['rank'] is None and by_s['LK_U']['return'] == pytest.approx(0.22)
    assert by_s['VMIS']['in_e70'] is False and by_s['VMIS']['rank'] is None and by_s['VMIS']['return'] is None


def test_select_week_cap_10_evicts_non_e70_first_and_lowest_m2_ens():
    # 55 E70 stocks -> cut = 11. 2 new ignitions + 10 locked (8 E70 + 2 non-E70) = 12 -> cap to 10.
    e70 = [{'symbol': f'E{i:02d}', 'score': 100.0 - i, 'rank': i + 1, 'udv': 1.5} for i in range(55)]
    non_e70 = [
        {'symbol': 'N01', 'in_u70': False, 'trend_ok': True},
        {'symbol': 'N02', 'in_u70': False, 'trend_ok': True},
    ]
    board = _fake_board(e70 + non_e70)
    assert mb.board_top_cut(board) == 11
    # New ignitions: E00 (100), E01 (99), E10 (90). Held: E02..E07 (6) + E20 (80), E21 (79) + N01, N02 (2) = 10 held.
    # Total merged = 13 -> top 10 by cap_key: E00, E01, E02..E07, E10, E20 (10 stocks).
    # Evicted: E21 (held -> cap_evicted), N01 (held -> cap_evicted), N02 (held -> cap_evicted).
    pool = ['E00', 'E01', 'E10', 'E02', 'E03', 'E04', 'E05', 'E06', 'E07', 'E20', 'E21', 'N01', 'N02']
    held_prev = {s: 3 for s in ['E02', 'E03', 'E04', 'E05', 'E06', 'E07', 'E20', 'E21', 'N01', 'N02']}
    sel = mb.select_week(board, pool, held_prev)
    assert len(sel['selected_picks']) == 10
    assert [p['symbol'] for p in sel['selected_picks']] == [
        'E00', 'E01', 'E02', 'E03', 'E04', 'E05', 'E06', 'E07', 'E10', 'E20']
    assert sel['new_picks'] == ['E00', 'E01', 'E10']
    assert sel['exited_picks'] == [
        {'symbol': 'E21', 'reason': 'cap_evicted', 'streak_weeks': 3},
        {'symbol': 'N01', 'reason': 'cap_evicted', 'streak_weeks': 3},
        {'symbol': 'N02', 'reason': 'cap_evicted', 'streak_weeks': 3},
    ]


# --- payload ---------------------------------------------------------------------------------

from backtest.research.prosperity_health import PriceBook  # noqa: E402
from tests.prosperity_fixtures import seed_db, seed_market, seed_prices, storage_batch, weekdays  # noqa: E402

CAL = weekdays('2026-11-06', 80)
SYMS = [f'S{i:02d}' for i in range(1, 11)]


def _risers():
    return {s: [(d, 100.0 * math.exp(0.002 * k * i)) for i, d in enumerate(CAL)] for k, s in enumerate(SYMS, 1)}


def _vols(symbols, value=1e9):
    return lambda days: {s: {d: value for d in days} for s in symbols}


def test_build_payload_windows_trend_ok_and_unavailable():
    closes = _risers()
    closes['SHORT'] = closes['S01'][-20:]                           # not enough history -> price_gap
    symbols = [*SYMS, 'SHORT']
    out = mb.build_payload(book=PriceBook(closes=closes, splits={}, calendar=CAL), daily_volumes=_vols(symbols),
                           symbols=symbols, as_of='2026-11-07', generated_at='2026-11-07T09:00:00Z')
    assert list(out['boards']) == ['14w'] and out['scoring'] == 'mom2' and out['schema_version'] == 2
    assert 'weights' not in out
    b14 = out['boards']['14w']
    assert out['price_date'] == CAL[-1] and out['universe'] == {'count': 11, 'symbols': sorted(symbols)}
    assert b14['days'] == 70 and b14['window'] == [CAL[-71], CAL[-1]]
    assert b14['unavailable'] == {'SHORT': 'price_gap'} and len(b14['scored']) == 10
    assert b14['unavailable_top100_days'] == {'SHORT': 70}
    assert b14['trend_ok'] == sorted(SYMS)                          # SHORT excluded from trend_ok
    assert len(_longs(b14['scored'])) == 10 and b14['adjustments'] == []
    assert all(r['top100_days'] == 70 and r['in_u70'] is True and r['trend_ok'] is True for r in b14['scored'])
    assert sorted([r['symbol'] for r in b14['scored']] + list(b14['unavailable'])) == sorted(symbols)
    assert not ({'valid', 'long_eligible', 'longs', 'u_count', 'e_count', 'top_n', 'cut'} & set(b14))
    json.dumps(out, allow_nan=False)
    assert mb.check_header(out) == sorted(symbols) and mb.check_board(out) is b14


def test_build_payload_volume_window_is_the_signal_window():
    seen = []
    mb.build_payload(book=PriceBook(closes=_risers(), splits={}, calendar=CAL),
                     daily_volumes=lambda days: seen.append(list(days)) or _vols(SYMS)(days),
                     symbols=SYMS, as_of='2026-11-07', generated_at='x')
    assert seen == [CAL[-70:]]


def test_build_payload_keeps_volume_missing_in_trend_ok():
    def volumes(days):
        out = _vols(SYMS)(days)
        del out['S01'][days[5]]                                     # one missing volume day
        return out
    out = mb.build_payload(book=PriceBook(closes=_risers(), splits={}, calendar=CAL), daily_volumes=volumes,
                           symbols=SYMS, as_of='2026-11-07', generated_at='x')
    b14 = out['boards']['14w']
    assert b14['unavailable'] == {'S01': 'volume_missing'}
    assert b14['unavailable_top100_days'] == {'S01': 69}
    assert 'S01' not in {r['symbol'] for r in b14['scored']}
    assert 'S01' in b14['trend_ok']                                 # valid 71-day closes keep trend_ok!
    assert mb.check_board(out) is b14


def test_unscorable_members_still_compete_for_the_daily_top(monkeypatch):
    monkeypatch.setattr(mb, 'TOP_VOLUME_RANK', 2)
    closes = _risers()
    closes['SHORT'] = closes['S01'][-20:]
    symbols = [*SYMS, 'SHORT']
    big = {'SHORT': 1e12, 'S01': 1e11, 'S02': 1e10}

    def volumes(days):
        return {s: {d: big.get(s, 1e9) for d in days} for s in symbols}
    out = mb.build_payload(book=PriceBook(closes=closes, splits={}, calendar=CAL), daily_volumes=volumes,
                           symbols=symbols, as_of='2026-11-07', generated_at='x')
    rows = {r['symbol']: r for r in out['boards']['14w']['scored']}
    assert out['boards']['14w']['unavailable'] == {'SHORT': 'price_gap'}
    assert out['boards']['14w']['unavailable_top100_days'] == {'SHORT': 70}
    assert (rows['S01']['top100_days'], rows['S02']['top100_days']) == (70, 0)
    assert mb.board_u70_count(out['boards']['14w']) == 2
    assert [r['symbol'] for r in _longs(rows.values())] == ['S01']
    assert rows['S02']['trend_ok'] is True and 'S02' in out['boards']['14w']['trend_ok']


def test_build_payload_reports_split_adjustments():
    split = [(d, 200.0 if i < 60 else 100.0 + (i - 60)) for i, d in enumerate(CAL)]
    book = PriceBook(closes={'S': split, 'T': [(d, 50.0 + i) for i, d in enumerate(CAL)]},
                     splits={'S': [(CAL[60], 2.0)]}, calendar=CAL)
    out = mb.build_payload(book=book, daily_volumes=_vols(['S', 'T']), symbols=['S', 'T'],
                           as_of='2026-11-07', generated_at='x')
    assert out['boards']['14w']['adjustments'] == [{'symbol': 'S', 'date': CAL[60], 'factor': 2.0}]
    assert next(r for r in out['boards']['14w']['scored'] if r['symbol'] == 'S')['return'] > 0


def test_build_payload_fails_closed():
    book = PriceBook(closes={'A': [(d, 10.0 + i) for i, d in enumerate(CAL)]}, splits={}, calendar=CAL)
    with pytest.raises(ValueError, match='momentum_coverage_below_floor'):
        mb.build_payload(book=book, daily_volumes=lambda days: {}, symbols=['A', 'B', 'C'],
                         as_of='2026-11-07', generated_at='x')
    with pytest.raises(ValueError, match='momentum_prices_stale'):
        mb.build_payload(book=book, daily_volumes=_vols(['A'], 1.0), symbols=['A'],
                         as_of='2026-12-01', generated_at='x')
    with pytest.raises(ValueError, match='momentum_window_short'):
        mb.build_payload(book=PriceBook(closes={'A': [(d, 10.0) for d in CAL[:30]]}, splits={}, calendar=CAL[:30]),
                         daily_volumes=_vols(['A'], 1.0), symbols=['A'], as_of=CAL[29], generated_at='x')
    with pytest.raises(ValueError, match='momentum_no_members'):
        mb.build_payload(book=book, daily_volumes=lambda days: {}, symbols=[], as_of='2026-11-07', generated_at='x')


def test_validators_reject_tampering():
    base = mb.build_payload(book=PriceBook(closes=_risers(), splits={}, calendar=CAL),
                            daily_volumes=_vols(SYMS), symbols=SYMS,
                            as_of='2026-11-07', generated_at='2026-11-07T09:00:00Z')
    good = _attach_meta(base, SYMS[5:])
    assert good['selection']['new_picks'] == ['S09', 'S10']
    assert mb.check_header(good) == sorted(SYMS)
    assert mb.check_board(good) is good['boards']['14w']
    assert mb.check_pool_binding(good, as_of='2026-11-07', pool_symbols=SYMS[5:],
                                 code_version='test-v1') is good['pool_binding']
    assert mb.check_selection(good) is good['selection']

    # NaN in m2 / score
    bad_nan = copy.deepcopy(good)
    bad_nan['boards']['14w']['scored'][0]['m2']['20'] = float('nan')
    with pytest.raises(ValueError):
        mb.check_board(bad_nan)

    # Tampered score vs m2
    bad_score = copy.deepcopy(good)
    bad_score['boards']['14w']['scored'][0]['score'] = 99.0
    with pytest.raises(ValueError, match='m2'):
        mb.check_board(bad_score)

    # Tampered trend_ok
    bad_trend = copy.deepcopy(good)
    bad_trend['boards']['14w']['trend_ok'].pop()
    with pytest.raises(ValueError, match='trend_ok'):
        mb.check_board(bad_trend)

    # Wrong pool_binding (pool_symbols / code_version / scheme_id)
    with pytest.raises(ValueError, match='pool_binding'):
        mb.check_pool_binding(good, as_of='2026-11-07', pool_symbols=SYMS[6:], code_version='test-v1')
    with pytest.raises(ValueError, match='pool_binding'):
        mb.check_pool_binding(good, as_of='2026-11-07', pool_symbols=SYMS[5:], code_version='other-v')
    bad_scheme = copy.deepcopy(good)
    bad_scheme['pool_binding']['scheme_id'] = 'F1'
    with pytest.raises(ValueError, match='pool_binding'):
        mb.check_pool_binding(bad_scheme, as_of='2026-11-07', pool_symbols=SYMS[5:])

    # Unauthorized new pick (rank > cut)
    bad_new = _attach_meta(base, SYMS)
    low_row = next(r for r in bad_new['boards']['14w']['scored'] if r['rank'] > bad_new['selection']['cut'])
    bad_new['selection']['selected_picks'].append({
        'symbol': low_row['symbol'], 'status': 'new', 'streak_weeks': 1, 'in_e70': True,
        'rank': low_row['rank'], 'm2_ens': low_row['score'], 'return': low_row['return'], 'udv': low_row['udv'],
    })
    bad_new['selection']['new_picks'] = sorted([*bad_new['selection']['new_picks'], low_row['symbol']])
    with pytest.raises(ValueError):
        mb.check_selection(bad_new)

    # More than 10 picks
    bad_cap = copy.deepcopy(good)
    bad_cap['selection']['selected_picks'] = bad_cap['selection']['selected_picks'] * 6
    with pytest.raises(ValueError, match='max_holdings'):
        mb.check_selection(bad_cap)

    # Locked pick on cold-start week 1
    bad_cold = _attach_meta(base, SYMS, held_prev={'S01': 1}, weeks=1, first_as_of='2026-11-07')
    with pytest.raises(ValueError):
        mb.check_selection(bad_cold)

    # Same locked pick is valid when weeks == 2 and first_as_of == 7 days earlier
    ok_w2 = _attach_meta(base, SYMS, held_prev={'S01': 1}, weeks=2, first_as_of='2026-10-31')
    assert mb.check_selection(ok_w2) is ok_w2['selection']

    # cap_evicted when len(selected_picks) < 10
    bad_evict = copy.deepcopy(ok_w2)
    bad_evict['selection']['exited_picks'] = [{'symbol': 'S02', 'reason': 'cap_evicted', 'streak_weeks': 1}]
    with pytest.raises(ValueError):
        mb.check_selection(bad_evict)

    # Omitting all or one eligible ignition pick when below cap must be rejected
    bad_wiped = copy.deepcopy(good)
    bad_wiped['selection']['selected_picks'] = []
    bad_wiped['selection']['new_picks'] = []
    with pytest.raises(ValueError, match='omitted eligible ignition'):
        mb.check_selection(bad_wiped)

    bad_drop_one = copy.deepcopy(good)
    bad_drop_one['selection']['selected_picks'] = bad_drop_one['selection']['selected_picks'][:1]
    bad_drop_one['selection']['new_picks'] = [bad_drop_one['selection']['selected_picks'][0]['symbol']]
    with pytest.raises(ValueError, match='omitted eligible ignition'):
        mb.check_selection(bad_drop_one)


@pytest.fixture
def old_first_week():
    return json.loads((Path(__file__).parent / 'fixtures' / 'momentum-v2-7c539cb8.json').read_text())


@pytest.mark.parametrize('version', ['test-v1', 'OLD'])
def test_chain_successor_accepts_old_first_week(old_first_week, version):
    old_first_week['pool_binding']['code_version'] = version
    assert mb.chain_successor(old_first_week, as_of='2026-10-10') == (
        {f'S{i:04d}': 1 for i in range(16, 20)}, {'weeks': 2, 'first_as_of': '2026-10-03'},
    )


@pytest.mark.parametrize('field,value,reason', [
    ('pool_binding', [], 'prev_invalid'),
    ('selection', None, 'prev_invalid'),
    ('as_of', '2026-10-99', 'prev_invalid'),
    ('scheme_id', 1, 'prev_invalid'),
    ('scheme_hash', None, 'prev_invalid'),
    ('scoring', None, 'prev_invalid'),
    ('scheme_id', 'F1', 'scheme_changed'),
    ('scheme_hash', 'changed', 'scheme_changed'),
    ('scoring', 'udv1', 'scheme_changed'),
    ('streak_weeks', 2, 'prev_invalid'),
])
def test_chain_successor_rejects_invalid_payload(old_first_week, field, value, reason):
    if field in ('scheme_id', 'scheme_hash'):
        old_first_week['pool_binding'][field] = value
    elif field == 'streak_weeks':
        old_first_week['selection']['selected_picks'][0][field] = value
    else:
        old_first_week[field] = value
    with pytest.raises(ValueError, match=f'^momentum_chain_{reason}$'):
        mb.chain_successor(old_first_week, as_of='2026-10-10')


@pytest.mark.parametrize('status,streak', [('locked', 99), ('exited', 99), ('exited', 2)])
def test_selection_rejects_streak_beyond_chain(old_first_week, status, streak):
    payload = _attach_meta(old_first_week, old_first_week['pool_binding']['pool_symbols'],
                           held_prev={'S0019': 1, 'GONE': 1}, weeks=2, first_as_of='2026-09-26')
    assert mb.chain_successor(payload, as_of='2026-10-10')[0]['S0019'] == 2

    selection = payload['selection']
    selection[f'{status}_picks'][0]['streak_weeks'] = streak
    if status == 'locked':
        pick = next(p for p in selection['selected_picks'] if p['symbol'] == 'S0019')
        pick['streak_weeks'] = streak

    with pytest.raises(ValueError, match='locked pick|exited_pick'):
        mb.check_selection(payload)
    with pytest.raises(ValueError, match='^momentum_chain_prev_invalid$'):
        mb.chain_successor(payload, as_of='2026-10-10')


def test_chain_successor_checks_structure_before_scheme_and_requires_consecutive_week(old_first_week):
    with pytest.raises(ValueError, match='^momentum_chain_prev_invalid$'):
        mb.chain_successor([], as_of='2026-10-10')
    with pytest.raises(ValueError, match='^momentum_chain_gap: 2026-10-03 -> 2026-10-17$'):
        mb.chain_successor(old_first_week, as_of='2026-10-17')
    del old_first_week['selection']
    old_first_week['pool_binding']['scheme_hash'] = 'changed'
    with pytest.raises(ValueError, match='^momentum_chain_prev_invalid$'):
        mb.chain_successor(old_first_week, as_of='2026-10-10')


def test_selection_validates_distinct_data_and_trend_exits(old_first_week):
    old_first_week['boards']['14w'] = _fake_board(
        [{'symbol': 'S0002', 'trend_ok': False}],
        unavailable={'S0000': 'split_suspect', 'S0001': 'volume_missing'},
    )
    payload = _attach_meta(
        old_first_week, ['S0000', 'S0001', 'S0002'],
        {f'S{i:04d}': 1 for i in range(4)}, weeks=2, first_as_of='2026-09-26',
    )
    exits = mb.check_selection(payload)['exited_picks']
    assert [p['reason'] for p in exits] == [
        'data_unavailable', 'trend_broken', 'trend_broken', 'dropped_from_pool',
    ]
    for i, new_reason in enumerate(['trend_broken', 'data_unavailable', 'data_unavailable', 'data_unavailable']):
        bad = copy.deepcopy(payload)
        bad['selection']['exited_picks'][i]['reason'] = new_reason
        with pytest.raises(ValueError, match=new_reason):
            mb.check_selection(bad)


def test_exit_labels_cover_known_and_unknown_reasons():
    assert mb.exit_label('data_unavailable', 'split_suspect') == '数据不可用·疑似拆股·非趋势破位'
    assert mb.exit_label('data_unavailable') == '数据不可用·非趋势破位'
    assert mb.exit_label('data_unavailable', 'future_code') == '数据不可用·原因未知·非趋势破位'
    assert mb.exit_label('future_exit') == '原因未知'
    assert set(mb.EXIT_REASON_LABELS) == set(mb.EXIT_REASONS)
    assert all('_' not in label for label in mb.UNAVAILABLE_REASON_LABELS.values())
    assert all('_' not in mb.exit_label(reason) for reason in mb.EXIT_REASONS)


def test_load_daily_dollar_volumes_reads_close_times_volume_per_day(tmp_path):
    from src.data.market_store import MarketStore
    days = CAL[-3:]
    path = seed_prices(seed_db(tmp_path / 'market.db'), {
        'A': [(days[0], 10.0, 100), (days[1], 11.0, 0), (days[2], 12.0, 50)],
        'B': [(days[0], 5.0, 10), (days[2], 6.0, 10)],
        'C': [(CAL[0], 1.0, 1)],
    })
    market = MarketStore(db_path=path, read_only=True)
    try:
        out = mb.load_daily_dollar_volumes(market, ['A', 'B', 'C', 'Z'], days)
    finally:
        market.close()
    assert out == {'A': {days[0]: 1000.0, days[1]: 0.0, days[2]: 600.0}, 'B': {days[0]: 50.0, days[2]: 60.0}}


# --- CLI (real subprocess) -------------------------------------------------------------------

import subprocess
import sys

from src.data.prosperity_store import ProsperityStore

ROOT = Path(__file__).resolve().parents[1]
WEEK = '2026-10-03'


@pytest.fixture()
def dbs(tmp_path):
    db = tmp_path / 'prosperity.db'
    with ProsperityStore(db, read_only=False) as store:
        batch = storage_batch(as_of=WEEK, count=20)
        store.save_batch(batch)
    members = sorted(batch[0].meta.members)
    return db, seed_market(tmp_path / 'market.db', members, '2026-10-02', days=120), members


def _cli(db, market, out, as_of=WEEK, *, code_version='test-v1', chain_args=None):
    if chain_args is None:
        chain_args = ('--chain-start', as_of)
    return subprocess.run([sys.executable, str(ROOT / 'scripts' / 'momentum_board.py'), '--db', str(db),
                           '--market-db', str(market), '--code-version', code_version, '--as-of', as_of,
                           '--out', str(out), *map(str, chain_args)], capture_output=True, text=True, timeout=120)


def test_cli_writes_the_payload_for_the_board_members(dbs, tmp_path):
    db, market, members = dbs
    out = tmp_path / 'momentum.json'
    done = _cli(db, market, out)
    assert done.returncode == 0, done.stderr
    payload = json.loads(out.read_text(encoding='utf-8'), parse_constant=mb.reject_non_finite)
    assert payload['as_of'] == WEEK and payload['price_date'] == '2026-10-02'
    assert mb.check_header(payload) == members and mb.check_board(payload) is payload['boards']['14w']
    assert mb.check_selection(payload) is payload['selection']
    assert payload['universe']['symbols'] == members
    assert payload['chain'] == {'weeks': 1, 'first_as_of': WEEK}
    assert payload['pool_binding']['scheme_id'] == POOL_SCHEME_ID
    assert payload['pool_binding']['code_version'] == 'test-v1'
    assert len(payload['boards']['14w']['scored']) == len(members) and not payload['boards']['14w']['unavailable']
    assert payload['scoring'] == 'mom2' and payload['schema_version'] == 2
    assert all(r['in_u70'] and r['top100_days'] == 70 and r['eligible'] for r in payload['boards']['14w']['scored'])
    assert payload['selection']['locked_picks'] == [] and payload['selection']['exited_picks'] == []
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith('.momentum')] == []     # no temp left


@pytest.mark.parametrize('chain_args,code', [
    ((), 2),
    (('--prev', 'previous.json', '--chain-start', WEEK), 2),
    (('--chain-start', '2026-09-26'), 4),
])
def test_cli_requires_one_valid_chain_argument(dbs, tmp_path, chain_args, code):
    db, market, _ = dbs
    out = tmp_path / 'momentum.json'
    done = _cli(db, market, out, chain_args=chain_args)
    assert done.returncode == code and not out.exists()
    if code == 4:
        assert 'chain_start_must_equal_as_of' in done.stderr


@pytest.mark.parametrize('case,reason', [
    ('missing', 'momentum_chain_prev_missing'),
    ('json', 'momentum_chain_prev_invalid'),
    ('utf8', 'momentum_chain_prev_invalid'),
    ('nonfinite', 'momentum_chain_prev_invalid'),
    ('gap', 'momentum_chain_gap'),
    ('scheme', 'momentum_chain_scheme_changed'),
])
def test_cli_rejects_broken_chain(dbs, old_first_week, tmp_path, case, reason):
    db, market, _ = dbs
    out = tmp_path / 'momentum.json'
    prev = tmp_path / 'prev.json'
    if case == 'gap':
        old_first_week['as_of'] = old_first_week['pool_binding']['as_of'] = '2026-09-19'
        old_first_week['chain']['first_as_of'] = '2026-09-19'
        old_first_week['price_date'] = old_first_week['boards']['14w']['window'][1] = '2026-09-18'
    if case == 'scheme':
        old_first_week['pool_binding']['scheme_hash'] = 'changed'
    if case in ('json', 'utf8', 'nonfinite'):
        prev.write_bytes({'json': b'{', 'utf8': bytes([255]), 'nonfinite': b'{"bad": Infinity}'}[case])
    elif case != 'missing':
        prev.write_text(json.dumps(old_first_week), encoding='utf-8')
    done = _cli(db, market, out, chain_args=('--prev', prev))
    assert done.returncode == 6 and reason in done.stderr and not out.exists()


def test_cli_rejects_replay_board_for_current_week(tmp_path):
    from dataclasses import replace
    db = tmp_path / 'prosperity.db'
    batch = tuple(replace(b, meta=replace(b.meta, mode='replay'))
                  for b in storage_batch(as_of=WEEK, count=20))
    with ProsperityStore(db, read_only=False) as store:
        store.save_batch(batch)
    market = seed_market(tmp_path / 'market.db', batch[0].meta.members, '2026-10-02', days=120)
    out = tmp_path / 'momentum.json'
    done = _cli(db, market, out)
    assert done.returncode == 6 and 'weekly_board_missing' in done.stderr and not out.exists()


def test_cli_continues_old_fixture_after_price_rewrite_and_version_change(tmp_path):
    week = '2026-10-10'
    db = tmp_path / 'prosperity.db'
    batch = storage_batch(as_of=week, count=20, code_version='vB')
    with ProsperityStore(db, read_only=False) as store:
        store.save_batch(batch)
    market_path = seed_market(tmp_path / 'market.db', batch[0].meta.members, '2026-10-09', days=120)
    with sqlite3.connect(market_path) as conn:
        conn.execute("UPDATE daily_price SET close = close * 10 WHERE symbol = ? AND date = ?",
                     ('S0019', weekdays('2026-10-09', 120)[44]))
    prev = Path(__file__).parent / 'fixtures' / 'momentum-v2-7c539cb8.json'
    original = prev.read_bytes()
    out = tmp_path / 'momentum.json'
    done = _cli(db, market_path, out, week, code_version='vB', chain_args=('--prev', prev))
    assert done.returncode == 0, done.stderr
    payload = json.loads(out.read_text())
    assert payload['chain'] == {'weeks': 2, 'first_as_of': WEEK}
    assert payload['pool_binding']['code_version'] == 'vB'
    consumed = {p['symbol'] for key in ('locked_picks', 'exited_picks') for p in payload['selection'][key]}
    assert consumed == {'S0016', 'S0017', 'S0018', 'S0019'}
    assert prev.read_bytes() == original


@pytest.mark.parametrize('split', [False, True])
def test_cli_three_week_chain_continues_frozen_streaks(tmp_path, split):
    w1, w2, w3 = '2026-09-19', '2026-09-26', '2026-10-03'
    b1 = storage_batch(as_of=w1, count=20)
    b2 = storage_batch(as_of=w2, count=20)
    b3 = storage_batch(as_of=w3, count=20, code_version='vB')
    db = tmp_path / 'prosperity.db'
    with ProsperityStore(db, read_only=False) as store:
        store.save_batch(b1)
        store.save_batch(b2)
        store.save_batch(b3)
    f2_b1 = next(b for b in b1 if b.board.scheme_id == POOL_SCHEME_ID)
    members = sorted(f2_b1.meta.members)
    ranked_f2 = sorted((r for r in f2_b1.board.rows if r.status == 'ranked' and r.grade in ('STRICT', 'FULL')),
                       key=lambda r: r.rank)
    pool_top = [r.symbol for r in ranked_f2[:2]]                    # top 2 F2 pool members
    assert len(pool_top) == 2
    keep_sym, crash_sym = pool_top[0], pool_top[1]

    cal = weekdays('2026-10-02', 120)
    # Give pool_top the fastest smooth exponential rise through W2; crash `crash_sym` by 45% in W3.
    rows = {'SPY': [(d, 400.0 + k * 0.1, 10**7) for k, d in enumerate(cal)]}
    for idx, sym in enumerate(members):
        if sym == keep_sym:
            rate = 0.009
        elif sym == crash_sym:
            rate = 0.0085
        else:
            rate = 0.001 + 0.0001 * idx
        pts = []
        for k, d in enumerate(cal):
            px = 100.0 * math.exp(rate * k)
            if sym == crash_sym and d > '2026-09-26':
                if split:
                    px *= 0.5
                else:
                    px = 100.0 * math.exp(rate * (k - 5)) * 0.55
            pts.append((d, px, 10**7))
        rows[sym] = pts
    market = seed_prices(seed_db(tmp_path / 'market.db'), rows)

    out1, out2, out3 = tmp_path / 'm1.json', tmp_path / 'm2.json', tmp_path / 'm3.json'
    done = _cli(db, market, out1, w1)
    assert done.returncode == 0, done.stderr
    done = _cli(db, market, out2, w2, chain_args=('--prev', out1))
    assert done.returncode == 0, done.stderr
    frozen = out2.read_bytes()
    # This is W2's first close, outside W3's scoring window.
    with sqlite3.connect(market) as conn:
        conn.execute("UPDATE daily_price SET close = close * 10 WHERE symbol = ? AND date = ?",
                     (keep_sym, cal[-76]))
    done = _cli(db, market, out3, w3, code_version='vB', chain_args=('--prev', out2))
    assert done.returncode == 0, done.stderr
    assert out2.read_bytes() == frozen

    p1 = json.loads(out1.read_text(encoding='utf-8'), parse_constant=mb.reject_non_finite)
    p2 = json.loads(out2.read_text(encoding='utf-8'), parse_constant=mb.reject_non_finite)
    p3 = json.loads(out3.read_text(encoding='utf-8'), parse_constant=mb.reject_non_finite)
    for p in (p1, p2, p3):
        mb.check_header(p)
        mb.check_board(p)
        mb.check_selection(p)

    assert p1['chain'] == {'weeks': 1, 'first_as_of': w1}
    assert set(pool_top) <= set(p1['selection']['new_picks'])
    assert p1['selection']['locked_picks'] == [] and p1['selection']['exited_picks'] == []

    assert p2['chain'] == {'weeks': 2, 'first_as_of': w1}
    locked2 = {x['symbol']: x['streak_weeks'] for x in p2['selection']['locked_picks']}
    assert locked2[keep_sym] == 2 and locked2[crash_sym] == 2

    assert p3['chain'] == {'weeks': 3, 'first_as_of': w1}
    locked3 = {x['symbol']: x['streak_weeks'] for x in p3['selection']['locked_picks']}
    assert locked3[keep_sym] == 3 and crash_sym not in locked3
    reason = 'data_unavailable' if split else 'trend_broken'
    assert {'symbol': crash_sym, 'reason': reason, 'streak_weeks': 2} in p3['selection']['exited_picks']
    if split:
        from src.data.market_store import MarketStore

        assert p3['boards']['14w']['unavailable'][crash_sym] == 'split_suspect'
        ms = MarketStore(db_path=market)
        try:
            ms.replace_stock_splits(crash_sym, [{'date': '2026-09-28', 'numerator': 2, 'denominator': 1,
                                                 'split_type': 'forward'}])
        finally:
            ms.close()
        done = _cli(db, market, out3, w3, code_version='vB', chain_args=('--prev', out2))
        assert done.returncode == 0, done.stderr
        fixed = json.loads(out3.read_text())
        assert {'symbol': crash_sym, 'streak_weeks': 3} in fixed['selection']['locked_picks']
        assert out2.read_bytes() == frozen


def test_cli_fails_closed(dbs, tmp_path):
    db, market, _ = dbs
    out = tmp_path / 'momentum.json'
    missing_week = _cli(db, market, out, as_of='2026-10-10')
    assert missing_week.returncode == 6 and 'weekly_board_missing' in missing_week.stderr and not out.exists()
    empty = tmp_path / 'empty.db'
    empty.write_bytes(b'')
    assert _cli(db, empty, out).returncode == 6 and not out.exists()


def test_prices_must_reach_the_week_before_the_board_date():
    """Code review #2: a Wed–Fri price outage must not produce this week's board."""
    def payload(last_day, as_of):
        cal = weekdays(last_day, 80)
        closes = {'A': [(d, 10.0 + i) for i, d in enumerate(cal)]}
        return mb.build_payload(book=PriceBook(closes=closes, splits={}, calendar=cal),
                                daily_volumes=_vols(['A']), symbols=['A'], as_of=as_of, generated_at='x')
    assert payload('2026-11-06', '2026-11-07')['price_date'] == '2026-11-06'      # Friday close, normal
    assert payload('2026-11-05', '2026-11-07')['price_date'] == '2026-11-05'      # Friday holiday
    assert payload('2026-11-04', '2026-11-07')['price_date'] == '2026-11-04'      # Thu + Fri closed
    with pytest.raises(ValueError, match='momentum_prices_stale'):
        payload('2026-11-03', '2026-11-07')                                       # prices stop on Tuesday
    from src.data import prosperity_pool
    assert mb.COVERAGE_MIN is prosperity_pool.COVERAGE_MIN and mb.MAX_LAG_DAYS == 3


def _is_sqlite(path):
    return path.read_bytes()[:15] == b'SQLite format 3'


@pytest.mark.parametrize('target', ['db', 'market', 'db-wal', 'market-shm', 'db.state', 'db-upper'])
def test_cli_refuses_an_out_path_that_is_an_input(dbs, tmp_path, target):
    """Review P2: os.replace onto --db or --market-db (or a sidecar) would destroy an input."""
    db, market, _ = dbs
    out = {'db': db, 'market': market, 'db-wal': Path(str(db) + '-wal'), 'market-shm': Path(str(market) + '-shm'),
           'db.state': Path(str(db) + '.state'), 'db-upper': db.with_name(db.name.upper())}[target]
    done = _cli(db, market, out)
    assert done.returncode == 4 and 'would overwrite an input' in done.stderr
    assert _is_sqlite(db) and _is_sqlite(market)


def test_cli_refuses_to_overwrite_previous_file(dbs, tmp_path):
    db, market, _ = dbs
    prev = tmp_path / 'prev.json'
    prev.write_bytes(b'keep previous input')
    done = _cli(db, market, prev, chain_args=('--prev', prev))
    assert done.returncode == 4 and 'would overwrite an input' in done.stderr
    assert prev.read_bytes() == b'keep previous input'


def test_cli_refuses_a_directory_or_missing_parent_as_out(dbs, tmp_path):
    db, market, _ = dbs
    assert _cli(db, market, tmp_path).returncode == 4
    assert _cli(db, market, tmp_path / 'nope' / 'momentum.json').returncode == 4
