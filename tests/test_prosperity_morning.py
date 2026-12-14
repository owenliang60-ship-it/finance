"""Morning section 0d: bound prosperity pool reader and the weekly M16 momentum picks."""
import copy
import json
from datetime import datetime, timezone

import pytest

from src.data import prosperity_morning as pm
from src.data.prosperity_pool import POOL_SCHEME_ID, publish_prosperity_pool
from src.data.prosperity_store import ProsperityStore
from terminal.prosperity.schemes import SCHEMES, scheme_hash
from tests.test_prosperity_web import boards, pool_for

F1 = scheme_hash(SCHEMES[POOL_SCHEME_ID])

NOW = datetime(2026, 10, 3, 9, 30, tzinfo=timezone.utc)


@pytest.fixture()
def env(tmp_path):
    """Two weekly F1 boards (2026-09-26, 2026-10-03) and this week's published pool."""
    from tests.prosperity_fixtures import storage_batch
    db = tmp_path / 'prosperity.db'
    with ProsperityStore(db, read_only=False) as s:
        s.save_batch(storage_batch(count=20))
        s.save_batch(storage_batch(as_of='2026-10-03', count=20))
    with ProsperityStore(db) as s:
        old, stored = boards(s)
    pool = tmp_path / 'pool.json'
    payload = pool_for(stored)
    publish_prosperity_pool(payload, pool, now=NOW)
    return {'db': db, 'pool': pool, 'payload': payload, 'old': old, 'stored': stored,
            'members': sorted(m['symbol'] for m in payload['members'])}


def load(env, **kw):
    return pm.load_bound_prosperity_pool(kw.get('pool', env['pool']), kw.get('db', env['db']), now=NOW)


# --- B1: reading and binding ------------------------------------------------------------------

def test_valid_pool_is_available_with_all_members(env):
    assert POOL_SCHEME_ID == 'F2'
    out = load(env)
    assert out['available'] is True and out['reason'] is None
    assert sorted(m['symbol'] for m in out['members']) == env['members'] and len(env['members']) == 4


@pytest.mark.parametrize('mutate,reason', [
    (lambda p: p.unlink(), 'prosperity_pool_missing'),
    (lambda p: p.write_text('{', encoding='utf-8'), 'prosperity_pool_invalid'),
])
def test_pool_file_problems_pass_through(env, mutate, reason):
    mutate(env['pool'])
    assert load(env) == {'available': False, 'reason': reason, 'members': []}


def test_stale_and_criteria_mismatch_pass_through(env):
    late = pm.load_bound_prosperity_pool(env['pool'], env['db'], now=datetime(2026, 10, 20, tzinfo=timezone.utc))
    assert late['reason'] == 'prosperity_pool_stale'
    payload = copy.deepcopy(env['payload'])
    payload['criteria']['liquidity_top'] = 50
    env['pool'].write_text(json.dumps(payload), encoding='utf-8')
    assert load(env)['reason'] == 'prosperity_pool_criteria_mismatch'


def test_missing_db_is_unavailable(env, tmp_path):
    out = load(env, db=tmp_path / 'nope.db')
    assert out['available'] is False and out['reason'] == 'prosperity_db_unavailable' and out['members'] == []


def test_unreadable_db_is_unavailable(env, tmp_path):
    bad = tmp_path / 'bad.db'
    bad.write_bytes(b'not a database' * 100)
    out = load(env, db=bad)
    assert out['reason'] == 'prosperity_db_unavailable' and 'error' in out


def test_member_grade_tampered_is_board_mismatch(env):
    payload = copy.deepcopy(env['payload'])
    first = payload['members'][0]
    first['grade'] = 'FULL' if first['grade'] == 'STRICT' else 'STRICT'
    env['pool'].write_text(json.dumps(payload), encoding='utf-8')
    out = load(env)
    assert out['available'] is False and out['reason'] == 'prosperity_pool_board_mismatch'
    assert out['binding_note'].startswith('未标入池') and out['members'] == []


def test_board_missing_is_its_own_reason(env, tmp_path):
    db = tmp_path / 'other.db'
    from tests.prosperity_fixtures import storage_batch
    with ProsperityStore(db, read_only=False) as s:
        s.save_batch(storage_batch(count=20))                              # only 2026-09-26
    out = load(env, db=db)
    assert out['available'] is False and out['reason'] == 'prosperity_board_missing'


def test_unknown_binding_note_fails_closed(env, monkeypatch):
    """§11 #4: only a note starting with 入池 counts as bound."""
    monkeypatch.setattr(pm, 'pool_binding', lambda pool, stored: ({}, 'something new'))
    assert load(env)['reason'] == 'prosperity_pool_board_mismatch'


def test_empty_pool_is_available_not_unavailable(env, tmp_path):
    """North star §4.1: zero qualifying stocks is a valid result. Real build/publish/bind path, no mocks
    (review #7): a board whose ranked rows are all below FULL publishes an empty pool."""
    from dataclasses import replace
    from src.data.prosperity_pool import build_pool
    from tests.prosperity_fixtures import storage_batch
    from tests.test_prosperity_web import fake_liquidity
    batch = storage_batch(as_of='2026-10-03', count=20)
    batch = tuple(replace(b, board=replace(b.board, rows=tuple(
        replace(r, grade='BELOW') if r.grade in ('STRICT', 'FULL') else r for r in b.board.rows)))
        for b in batch)
    db = tmp_path / 'empty.db'
    with ProsperityStore(db, read_only=False) as s:
        s.save_batch(batch)
    with ProsperityStore(db) as s:
        (stored,) = [s.get_board(k) for k in s.list_boards(scheme_hash=F1, code_version='test-v1',
                                                           board_type='weekly')]
    payload = build_pool(stored, fake_liquidity(stored), generated_at='2026-10-03T09:00:00Z')
    assert payload['members'] == [] and payload['coverage']['eligible'] == 0
    pool = tmp_path / 'empty-pool.json'
    publish_prosperity_pool(payload, pool, now=NOW)
    out = pm.load_bound_prosperity_pool(pool, db, now=NOW)
    assert out['available'] is True and out['reason'] is None and out['members'] == []


def test_db_is_not_modified(env):
    before = env['db'].read_bytes()
    load(env)
    assert env['db'].read_bytes() == before


# --- 2026-12-09: weekly M16 mom2 authoritative selection picks --------------------------------------

from pathlib import Path  # noqa: E402

from backtest.research import momentum_board as mb  # noqa: E402
from src.data import prosperity_delivery as d  # noqa: E402
from src.data.prosperity_pool import _universe  # noqa: E402

AS_OF = '2026-11-14'
CODE_VERSION = 'test-v1'
UNIVERSE = ['U{:02d}'.format(i) for i in range(1, 41)]          # U01 has the best score … U38
INELIGIBLE = {'U03', 'U10'}                                       # scored, not long-eligible: score 0, last
UNAVAILABLE = {'U39': 'split_unresolved', 'U40': 'price_gap'}
DEFAULT_POOL = ('U22', 'U05', 'U11', 'U09', 'U03', 'U40')


def momentum_payload(universe=UNIVERSE, ineligible=INELIGIBLE, *, pool_symbols=DEFAULT_POOL,
                     held_prev=None, weeks=1, first_as_of=None, code_version=CODE_VERSION,
                     unavailable=None, non_u70_trend_ok=()):
    unavail = dict(UNAVAILABLE) if unavailable is None else dict(unavailable)
    names = [u for u in universe if u not in unavail]
    non_u70_set = set(non_u70_trend_ok)
    longs = [s for s in names if s not in ineligible and s not in non_u70_set]
    e_count = len(longs)
    scored = []
    for i, s in enumerate(longs):
        val = float(e_count - i)
        score = (e_count - i) * 100.0 / e_count if e_count else 0.0
        scored.append({
            'symbol': s, 'score': score, 'return': 0.5 - i * 0.01, 'slope': 0.01,
            'drawdown': 0.1, 'dollar_volume': 1e9, 'udv': None if i == 0 else 1.5,
            'm2': {'20': val, '25': val, '30': val},
            'top100_days': 70, 'in_u70': True, 'trend_ok': True, 'eligible': True, 'rank': i + 1,
        })
    for s in names:
        if s in non_u70_set:
            scored.append({
                'symbol': s, 'score': 0.0, 'return': 0.25, 'slope': 0.005,
                'drawdown': 0.08, 'dollar_volume': 1e8, 'udv': None, 'm2': None,
                'top100_days': 10, 'in_u70': False, 'trend_ok': True, 'eligible': False, 'rank': None,
            })
        elif s in ineligible:
            scored.append({
                'symbol': s, 'score': 0.0, 'return': -0.1, 'slope': -0.01,
                'drawdown': 0.35, 'dollar_volume': 1e9, 'udv': None, 'm2': None,
                'top100_days': 70, 'in_u70': True, 'trend_ok': False, 'eligible': False, 'rank': None,
            })
    scored.sort(key=lambda r: (-r['score'], r['symbol']))
    for rank, r in enumerate((r for r in scored if r['eligible']), 1):
        r['rank'] = rank
    unavail_in = {s: w for s, w in sorted(unavail.items()) if s in universe}
    trend_ok = sorted(
        [r['symbol'] for r in scored if r['trend_ok']]
        + [s for s, w in unavail_in.items() if w == 'volume_missing']
    )
    board = {
        'days': 70, 'window': ['2026-08-04', '2026-11-13'], 'scored': scored,
        'trend_ok': trend_ok, 'unavailable': unavail_in,
        'unavailable_top100_days': {s: 0 for s in unavail_in}, 'adjustments': [],
    }
    bound_pool = sorted(set(pool_symbols) & set(universe))
    if first_as_of is None:
        from datetime import date, timedelta
        first_as_of = (date.fromisoformat(AS_OF) - timedelta(days=7 * (weeks - 1))).isoformat()
    return {
        'schema_version': 2, 'as_of': AS_OF, 'generated_at': '2026-11-14T08:58:30Z',
        'price_date': '2026-11-13', 'scoring': 'mom2',
        'universe': {'count': len(universe), 'symbols': list(universe)},
        'boards': {'14w': board},
        'pool_binding': {
            'as_of': AS_OF, 'scheme_id': POOL_SCHEME_ID, 'scheme_hash': F1,
            'code_version': code_version, 'pool_symbols': bound_pool,
        },
        'chain': {'weeks': weeks, 'first_as_of': first_as_of},
        'selection': mb.select_week(board, bound_pool, held_prev or {}),
    }


def momentum_pool(symbols=DEFAULT_POOL, universe=UNIVERSE, as_of=AS_OF, code_version=CODE_VERSION):
    """A bound pool as load_bound_prosperity_pool returns it (fields the momentum reader checks)."""
    return {
        'available': True, 'reason': None, 'as_of': as_of,
        'source': {'code_version': code_version},
        'universe': _universe(universe),
        'members': [{'symbol': s, 'rank': i + 1} for i, s in enumerate(symbols)],
    }


def write_board(root, payload, as_of=AS_OF):
    path = root / 'out' / as_of / 'momentum-{}.json'.format(as_of.replace('-', ''))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding='utf-8')
    return path


def picks(root, pool=None):
    return pm.load_prosperity_momentum_picks(momentum_pool() if pool is None else pool, root)


def test_board_path_follows_the_saturday_delivery_layout(tmp_path):
    assert pm.momentum_board_path(AS_OF, tmp_path) == tmp_path / 'out' / AS_OF / 'momentum-20261114.json'
    with pytest.raises(ValueError):
        pm.momentum_board_path('20261114', tmp_path)


def test_picks_read_authoritative_selection_including_locked_non_e70_and_exited(tmp_path):
    # U05 (#4) & U09 (#8) ignite as new; U22 (#20, > cut=8) locked; U11 (non-U70) locked;
    # U40 (volume_missing, in trend_ok) locked with rank=None & return=None; U03 (trend_broken) & GONE (dropped_from_pool) exit.
    pool_syms = ('U22', 'U05', 'U11', 'U09', 'U03', 'U40')
    held_prev = {'U22': 2, 'U11': 3, 'U40': 4, 'U03': 5, 'GONE': 6}
    unavail = {'U39': 'split_unresolved', 'U40': 'volume_missing'}
    write_board(tmp_path, momentum_payload(
        pool_symbols=pool_syms, held_prev=held_prev, weeks=7,
        unavailable=unavail, non_u70_trend_ok=('U11',),
    ))
    out = picks(tmp_path, momentum_pool(pool_syms))
    assert out['available'] is True and out['reason'] is None
    assert (out['as_of'], out['price_date'], out['window'], out['days'], out['top_n'], out['chain_weeks']) == (
        AS_OF, '2026-11-13', '14w', 70, 8, 7)
    # Preserves cap_key order: E70 desc score (U05, U09, U22), then non-E70 alpha (U11, U40).
    assert [(p['symbol'], p['status'], p['streak_weeks'], p['momentum_rank']) for p in out['picks']] == [
        ('U05', 'new', 1, 4),
        ('U09', 'new', 1, 8),
        ('U22', 'locked', 3, 19),                                   # rank > cut=8 allowed for locked!
        ('U11', 'locked', 4, None),                                 # non-U70 locked: rank=None, return kept
        ('U40', 'locked', 5, None),                                 # volume_missing locked: rank=None, return=None
    ]
    by_s = {p['symbol']: p for p in out['picks']}
    assert by_s['U11']['momentum_return'] == pytest.approx(0.25)
    assert by_s['U40']['momentum_return'] is None and by_s['U40']['momentum_score'] is None
    assert out['exited'] == [
        {'symbol': 'GONE', 'reason': 'dropped_from_pool', 'streak_weeks': 6},
        {'symbol': 'U03', 'reason': 'trend_broken', 'streak_weeks': 5},
    ]
    assert out['unscored'] == [{'symbol': 'U40', 'reason': 'volume_missing'}]


def test_picks_attach_data_reason_only_to_unavailable_exits(tmp_path):
    pool = ('U03', 'U39')
    write_board(tmp_path, momentum_payload(
        pool_symbols=pool, held_prev={'U03': 1, 'U39': 1, 'U40': 1}, weeks=2,
        unavailable={'U39': 'split_suspect', 'U40': 'price_gap'},
    ))
    out = picks(tmp_path, momentum_pool(pool))
    assert out['available'] is True
    assert out['exited'] == [
        {'symbol': 'U03', 'reason': 'trend_broken', 'streak_weeks': 1},
        {'symbol': 'U39', 'reason': 'data_unavailable', 'streak_weeks': 1,
         'unavailable_reason': 'split_suspect'},
        {'symbol': 'U40', 'reason': 'dropped_from_pool', 'streak_weeks': 1},
    ]


def test_rank_8_is_in_and_rank_9_is_out(tmp_path):
    write_board(tmp_path, momentum_payload(pool_symbols=('U11', 'U09')))
    out = picks(tmp_path, momentum_pool(('U11', 'U09')))
    assert [(p['symbol'], p['momentum_rank']) for p in out['picks']] == [('U09', 8)]


@pytest.mark.parametrize('ineligible, top_n, hits', [
    (set(UNIVERSE[3:]), 2, [('U02', 2)]),
    (set(UNIVERSE), 0, []),
], ids=['three-rising', 'none-rising'])
def test_top_n_is_the_board_cut_counted_from_the_rows(tmp_path, ineligible, top_n, hits):
    write_board(tmp_path, momentum_payload(ineligible=ineligible, pool_symbols=('U03', 'U02')))
    out = picks(tmp_path, momentum_pool(('U03', 'U02')))
    assert out['available'] is True and out['top_n'] == top_n
    assert [(p['symbol'], p['momentum_rank']) for p in out['picks']] == hits


@pytest.mark.parametrize('members', [('U11', 'U03'), ()])
def test_no_hit_and_an_empty_pool_are_a_valid_empty_result(tmp_path, members):
    write_board(tmp_path, momentum_payload(pool_symbols=members))
    out = picks(tmp_path, momentum_pool(members))
    assert out['available'] is True and out['picks'] == [] and out['exited'] == [] and out['unscored'] == []


def test_missing_board_is_its_own_reason(tmp_path):
    write_board(tmp_path, momentum_payload(), as_of='2026-11-07')
    assert picks(tmp_path) == {'available': False, 'reason': 'prosperity_momentum_missing',
                               'picks': [], 'exited': [], 'unscored': []}


def test_unavailable_pool_passes_its_reason_through(tmp_path):
    write_board(tmp_path, momentum_payload())
    stale = {'available': False, 'reason': 'prosperity_pool_stale', 'members': []}
    assert picks(tmp_path, stale) == {'available': False, 'reason': 'prosperity_pool_stale',
                                      'picks': [], 'exited': [], 'unscored': []}
    assert picks(tmp_path, {'available': False})['reason'] == 'prosperity_pool_invalid'


@pytest.mark.parametrize('mutate', [
    lambda p: p.pop('universe'),
    lambda p: p['universe'].pop('symbols_sha256'),
    lambda p: p.pop('source'),
    lambda p: p['source'].update(code_version=''),
    lambda p: p.update(members={'U05': {}}),
    lambda p: p['members'].append('U06'),
    lambda p: p['members'].append({'rank': 9}),
    lambda p: p['members'].append({'symbol': 'U05'}),
    lambda p: p['members'].append({'symbol': 'BRK_B'}),
    lambda p: p.update(as_of='20261114'),
    lambda p: p.pop('as_of'),
], ids=['no-universe', 'no-hash', 'no-source', 'empty-code-version', 'members-not-list', 'member-not-dict',
        'member-no-symbol', 'member-duplicate', 'member-underscore', 'compact-as-of', 'no-as-of'])
def test_malformed_pool_is_pool_invalid(tmp_path, mutate):
    write_board(tmp_path, momentum_payload())
    pool = momentum_pool()
    mutate(pool)
    assert picks(tmp_path, pool)['reason'] == 'prosperity_pool_invalid'
    assert pm.load_prosperity_momentum_picks('not a pool', tmp_path)['reason'] == 'prosperity_pool_invalid'


@pytest.mark.parametrize('mutate', [
    lambda p: p.update(as_of='2026-11-07'),
    lambda p: p['universe'].update(count=41, symbols=UNIVERSE + ['U41']),
    lambda p: p['universe'].update(count=39, symbols=UNIVERSE[1:]),
    lambda p: p['pool_binding'].update(pool_symbols=['U01']),
    lambda p: p['pool_binding'].update(code_version='other-v'),
    lambda p: p['pool_binding'].update(scheme_id='F1'),
], ids=['other-week', 'universe-plus-one', 'universe-minus-one', 'binding-pool-symbols',
        'binding-code-version', 'binding-scheme-f1'])
def test_board_of_another_week_universe_or_pool_binding_is_a_pool_mismatch(tmp_path, mutate):
    payload = momentum_payload()
    mutate(payload)
    write_board(tmp_path, payload)
    out = picks(tmp_path)
    assert out['available'] is False and out['reason'] == 'prosperity_momentum_pool_mismatch'
    assert out['picks'] == [] and out['exited'] == [] and out['unscored'] == []


def test_pool_member_outside_the_board_universe_is_a_pool_mismatch(tmp_path):
    write_board(tmp_path, momentum_payload())
    assert picks(tmp_path, momentum_pool(('U05', 'ZZZ')))['reason'] == 'prosperity_momentum_pool_mismatch'


def _board(p):
    return p['boards']['14w']


def _row(p, symbol):
    return next(r for r in _board(p)['scored'] if r['symbol'] == symbol)


def _move_to_unavailable(p, symbols):
    board = _board(p)
    board['scored'] = [r for r in board['scored'] if r['symbol'] not in symbols]
    board['trend_ok'] = [s for s in board['trend_ok'] if s not in symbols]
    board['unavailable'].update({s: 'no_price' for s in symbols})
    board['unavailable_top100_days'].update({s: 0 for s in symbols})
    # Recompute eligible m2_ens scores & selection so only coverage is tested when called for coverage.
    elig = [r for r in board['scored'] if r['eligible']]
    if elig:
        denom = 3 * len(elig)
        for r in elig:
            r['score'] = sum(sum(1 for o in elig if o['m2'][str(w)] <= r['m2'][str(w)])
                             for w in (20, 25, 30)) * 100.0 / denom
        board['scored'].sort(key=lambda r: (-r['score'], r['symbol']))
        for idx, r in enumerate((r for r in board['scored'] if r['eligible']), 1):
            r['rank'] = idx
    p['selection'] = mb.select_week(board, p['pool_binding']['pool_symbols'], {})


def _swap_scores(p):
    a, b = _board(p)['scored'][:2]
    a['score'], b['score'] = b['score'], a['score']


def _swap_ranks(p):
    a, b = _board(p)['scored'][:2]
    a['rank'], b['rank'] = b['rank'], a['rank']


def _swap_universe(p):
    symbols = p['universe']['symbols']
    symbols[0], symbols[1] = symbols[1], symbols[0]


def _rename_u01(p):
    p['universe']['symbols'][0] = 'BRK_B'
    _row(p, 'U01')['symbol'] = 'BRK_B'


INVALID_TEXT = {
    'corrupt-json': lambda p: '{',
    'not-an-object': lambda p: '[]',
    'nan-score': lambda p: json.dumps(p).replace('"score": 100.0', '"score": NaN', 1),
    'infinity-return': lambda p: json.dumps(p).replace('"return": 0.5,', '"return": Infinity,', 1),
    'overflow-float': lambda p: json.dumps(p).replace('"score": 100.0', '"score": 1e400', 1),
    'deep-nesting': lambda p: '[' * 200000 + ']' * 200000,
    'not-utf8': lambda p: b'\xff\xfe{}',
}

INVALID = {
    'missing-as-of': lambda p: p.pop('as_of'),
    'compact-as-of': lambda p: p.update(as_of='20261114'),
    'schema-version-old': lambda p: p.update(schema_version=1),
    'schema-version-bool': lambda p: p.update(schema_version=True),
    'scoring-udv1': lambda p: p.update(scoring='udv1'),
    'boards-not-dict': lambda p: p.update(boards=[]),
    'extra-7w-window': lambda p: p['boards'].update({'7w': copy.deepcopy(_board(p))}),
    'days-35': lambda p: _board(p).update(days=35),
    'days-float': lambda p: _board(p).update(days=70.0),
    'price-date-lag-4': lambda p: (p.update(price_date='2026-11-10'), _board(p)['window'].__setitem__(1, '2026-11-10')),
    'price-date-future': lambda p: (p.update(price_date='2026-11-15'), _board(p)['window'].__setitem__(1, '2026-11-15')),
    'window-end-not-price-date': lambda p: _board(p)['window'].__setitem__(1, '2026-11-12'),
    'window-not-ascending': lambda p: _board(p).update(window=['2026-11-13', '2026-11-13']),
    'window-one-date': lambda p: _board(p).update(window=['2026-11-13']),
    'universe-count-inconsistent': lambda p: p['universe'].update(count=41),
    'universe-empty': lambda p: p['universe'].update(count=0, symbols=[]),
    'universe-duplicate': lambda p: p['universe'].update(count=41, symbols=UNIVERSE + ['U01']),
    'universe-unsorted': _swap_universe,
    'underscore-symbol': _rename_u01,
    'scored-not-list': lambda p: _board(p).update(scored={}),
    'unavailable-not-dict': lambda p: _board(p).update(unavailable=[]),
    'unavailable-empty-reason': lambda p: _board(p)['unavailable'].update(U40=''),
    'row-not-dict': lambda p: _board(p)['scored'].append('U39'),
    'score-string': lambda p: _row(p, 'U01').update(score='90'),
    'eligible-not-bool': lambda p: _row(p, 'U01').update(eligible=1),
    'partition-missing-member': lambda p: _board(p).update(scored=_board(p)['scored'][:-1]),
    'partition-overlap': lambda p: _board(p)['scored'].append({**_row(p, 'U03'), 'symbol': 'U39'}),
    'duplicate-scored-row': lambda p: _board(p)['scored'].append(copy.deepcopy(_board(p)['scored'][-1])),
    'coverage-below-90': lambda p: _move_to_unavailable(p, {'U36', 'U37', 'U38'}),
    'rank-gap': lambda p: _row(p, 'U38').update(rank=37),
    'rank-duplicate': lambda p: _row(p, 'U02').update(rank=1),
    'rank-bool': lambda p: _row(p, 'U01').update(rank=True),
    'eligible-return-zero': lambda p: _row(p, 'U01').update(**{'return': 0.0}),
    'ineligible-with-rank': lambda p: _row(p, 'U03').update(rank=3),
    'ineligible-positive-score': lambda p: _row(p, 'U03').update(score=0.5),
    'eligible-outside-u70': lambda p: _row(p, 'U01').update(in_u70=False, top100_days=35),
    'in-u70-missing': lambda p: _row(p, 'U03').pop('in_u70'),
    'in-u70-not-bool': lambda p: _row(p, 'U03').update(in_u70=1),
    'in-u70-true-below-majority': lambda p: _row(p, 'U03').update(top100_days=35),
    'in-u70-false-at-majority': lambda p: _row(p, 'U03').update(in_u70=False, top100_days=36),
    'top100-days-missing': lambda p: _row(p, 'U03').pop('top100_days'),
    'top100-days-float': lambda p: _row(p, 'U03').update(top100_days=70.0),
    'top100-days-bool': lambda p: _row(p, 'U03').update(top100_days=True),
    'top100-days-negative': lambda p: _row(p, 'U03').update(in_u70=False, top100_days=-1),
    'top100-days-above-window': lambda p: _row(p, 'U03').update(top100_days=71),
    'udv-missing': lambda p: _row(p, 'U02').pop('udv'),
    'udv-negative': lambda p: _row(p, 'U02').update(udv=-0.5),
    'udv-string': lambda p: _row(p, 'U02').update(udv='1.5'),
    'udv-bool': lambda p: _row(p, 'U02').update(udv=True),
    'm2-missing': lambda p: _row(p, 'U02').pop('m2'),
    'm2-tampered-score': lambda p: _row(p, 'U01').update(score=95.0),
    'trend-ok-tampered': lambda p: _board(p)['trend_ok'].pop(),
    'eligible-out-of-u70-keeps-flag': lambda p: _row(p, 'U01').update(in_u70=False, top100_days=0),
    'eligible-slope-negative': lambda p: _row(p, 'U01').update(slope=-0.1),
    'eligible-drawdown-50': lambda p: _row(p, 'U01').update(drawdown=0.50),
    'rising-row-marked-ineligible': lambda p: _row(p, 'U03').update(**{'return': 0.2, 'slope': 0.01, 'drawdown': 0.1}),
    'slope-missing': lambda p: _row(p, 'U02').pop('slope'),
    'drawdown-negative': lambda p: _row(p, 'U02').update(drawdown=-0.1),
    'dollar-volume-negative': lambda p: _row(p, 'U02').update(dollar_volume=-1.0),
    'dollar-volume-bool': lambda p: _row(p, 'U02').update(dollar_volume=True),
    'unavailable-top100-missing': lambda p: _board(p).pop('unavailable_top100_days'),
    'unavailable-top100-extra-key': lambda p: _board(p)['unavailable_top100_days'].update(U01=0),
    'unavailable-top100-missing-key': lambda p: _board(p)['unavailable_top100_days'].pop('U40'),
    'unavailable-top100-above-window': lambda p: _board(p)['unavailable_top100_days'].update(U40=71),
    'unavailable-top100-negative': lambda p: _board(p)['unavailable_top100_days'].update(U40=-1),
    'unavailable-top100-bool': lambda p: _board(p)['unavailable_top100_days'].update(U40=True),
    'unavailable-top100-float': lambda p: _board(p)['unavailable_top100_days'].update(U40=36.0),
    'scored-out-of-score-order': _swap_scores,
    'ranks-out-of-score-order': _swap_ranks,
    'selection-missing': lambda p: p.pop('selection'),
    'selection-cut-tampered': lambda p: p['selection'].update(cut=99),
    'pool-binding-missing': lambda p: p.pop('pool_binding'),
    'chain-missing': lambda p: p.pop('chain'),
}


def _mutation_case(mutate):
    def apply(payload):
        mutate(payload)
        return json.dumps(payload)
    return apply


CASES = {**INVALID_TEXT, **{k: _mutation_case(f) for k, f in INVALID.items()}}


@pytest.mark.parametrize('case', CASES.values(), ids=list(CASES))
def test_malformed_board_is_invalid(tmp_path, case):
    content = case(momentum_payload())
    path = write_board(tmp_path, '')
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding='utf-8')
    out = picks(tmp_path)
    assert out['available'] is False and out['reason'] == 'prosperity_momentum_invalid'
    assert out['picks'] == [] and out['exited'] == [] and out['unscored'] == []
    with pytest.raises(ValueError, match='momentum_payload_invalid'):
        d._read_momentum(path, AS_OF)


def test_fixture_coverage_and_lag_edges_are_valid(tmp_path):
    payload = momentum_payload()
    _move_to_unavailable(payload, {'U37', 'U38'})
    payload['price_date'] = _board(payload)['window'][1] = '2026-11-11'
    path = write_board(tmp_path, payload)
    assert picks(tmp_path)['available'] is True
    assert d._read_momentum(path, AS_OF) == payload


@pytest.mark.parametrize('edit', [
    lambda p: _row(p, 'U03').update(in_u70=False, top100_days=35),
    lambda p: _row(p, 'U03').update(top100_days=36),
    lambda p: _row(p, 'U03').update(in_u70=False, top100_days=0),
    lambda p: _row(p, 'U01').update(drawdown=0.30),
    lambda p: _board(p)['unavailable_top100_days'].update(U39=36, U40=70),
], ids=['below-majority', 'at-majority', 'zero-days', 'drawdown-at-limit', 'unavailable-in-u70'])
def test_field_edges_are_valid_for_both_readers(tmp_path, edit):
    payload = momentum_payload()
    edit(payload)
    payload['selection'] = mb.select_week(_board(payload), payload['pool_binding']['pool_symbols'], {})
    path = write_board(tmp_path, payload)
    assert picks(tmp_path)['available'] is True
    assert d._read_momentum(path, AS_OF) == payload


def test_constants_and_validators_match_the_saturday_producer():
    from config.settings import DATA_DIR
    from src.data.prosperity_delivery import MOMENTUM_WINDOW
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'run_prosperity.sh').read_text(encoding='utf-8')
    assert '--delivery-dir "$PROJECT_DIR/data/{}"'.format(
        pm.PROSPERITY_DELIVERY_DIR.relative_to(DATA_DIR).as_posix()) in script
    assert pm.MOMENTUM_WINDOW_DAYS == mb.WINDOWS[MOMENTUM_WINDOW]
    # Single validator SSOT shared across momentum_board, prosperity_delivery and prosperity_morning.
    from scripts import momentum_board as cli
    assert pm.check_header is d.check_header is cli.check_header is mb.check_header
    assert pm.check_board is d.check_board is cli.check_board is mb.check_board
    assert pm.check_selection is d.check_selection is cli.check_selection is mb.check_selection
    assert pm.check_pool_binding is d.check_pool_binding is cli.check_pool_binding is mb.check_pool_binding


def test_board_file_is_not_modified(tmp_path):
    path = write_board(tmp_path, momentum_payload())
    before = path.read_bytes()
    picks(tmp_path)
    assert path.read_bytes() == before
