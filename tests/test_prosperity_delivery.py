"""M13 Telegram delivery: ledger, pool diff, message text, deliver_week."""
import json

import pytest

from backtest.research import momentum_board as mb
from src.data import prosperity_delivery as d


# --- T2: ledger -----------------------------------------------------------------------------

def test_missing_ledger_reads_empty(tmp_path):
    assert d.read_ledger(tmp_path, '2026-11-14') == {'as_of': '2026-11-14', 'items': {}}


def test_ledger_round_trip_and_atomic_failure_keeps_old(tmp_path, monkeypatch):
    first = {'as_of': '2026-11-14', 'items': {'web': {'sent_at': '2026-11-14T08:40:00Z'}}}
    d.write_ledger(tmp_path, first)
    assert d.read_ledger(tmp_path, '2026-11-14') == first

    def broken(*a, **kw):
        raise OSError('disk full')
    monkeypatch.setattr(d.os, 'replace', broken)
    with pytest.raises(OSError):
        d.write_ledger(tmp_path, {'as_of': '2026-11-14', 'items': {}})
    assert d.read_ledger(tmp_path, '2026-11-14') == first
    assert [p.name for p in d.ledger_path(tmp_path, 'x').parent.iterdir()] == ['2026-11-14.json']


def test_previous_ledger_is_latest_before_as_of(tmp_path):
    for as_of in ('2026-10-31', '2026-11-07', '2026-11-21'):
        d.write_ledger(tmp_path, {'as_of': as_of, 'items': {}, 'pool_members': [as_of]})
    assert d.previous_ledger(tmp_path, '2026-11-14')['as_of'] == '2026-11-07'
    assert d.previous_ledger(tmp_path, '2026-10-31') is None


def test_previous_ledger_skips_weeks_without_pool_members(tmp_path):
    d.write_ledger(tmp_path, {'as_of': '2026-10-31', 'items': {}, 'pool_members': ['A']})
    d.write_ledger(tmp_path, {'as_of': '2026-11-07', 'items': {}})          # pool text never sent
    assert d.previous_ledger(tmp_path, '2026-11-14')['as_of'] == '2026-10-31'


# --- T2: pool diff and text -----------------------------------------------------------------

def test_pool_diff():
    assert d.pool_diff(None, ['A', 'B']) == ([], [])
    assert d.pool_diff(['A', 'B', 'C'], ['D', 'B', 'A']) == (['D'], ['C'])


def test_md_escape():
    assert d.md_escape('BRK_B *x* [y] `z`') == 'BRK\\_B \\*x\\* \\[y] \\`z\\`'


def test_web_caption_budget_warning():
    ok = d.web_caption(as_of='2026-11-14', strict=55, full=194, pool_count=36, size_bytes=12_000_000)
    assert ok.startswith('景气榜 2026-11-14 · F2 ') and 'STRICT 55' in ok and 'FULL 194' in ok and '入池 36' in ok
    assert '⚠' not in ok
    big = d.web_caption(as_of='2026-11-14', strict=55, full=194, pool_count=36, size_bytes=12_000_001)
    assert '⚠ 网页 12.0 MB，超出 12 MB 预算' in big
    assert len(big) <= 1024


def test_pool_text_lists_changes():
    text = d.pool_text(as_of='2026-11-14', previous_as_of='2026-11-07',
                       added=['BRK_B', 'MU'], removed=['XOM'], members=36, reason=None)
    assert '*景气精选池 2026-11-14*' in text
    assert '入池 36 只' in text
    assert '新进（2）: BRK\\_B, MU' in text and '移出（1）: XOM' in text
    assert '对比 2026-11-07' in text


def test_pool_text_first_week_and_unavailable():
    first = d.pool_text(as_of='2026-11-14', previous_as_of=None, added=[], removed=[], members=36, reason=None)
    assert '无上周对比' in first
    same = d.pool_text(as_of='2026-11-14', previous_as_of='2026-11-07', added=[], removed=[],
                       members=36, reason=None)
    assert '与上周相同' in same
    bad = d.pool_text(as_of='2026-11-14', previous_as_of=None, added=[], removed=[], members=0,
                      reason='prosperity_pool_stale')
    assert '池文件不可用（prosperity\\_pool\\_stale）' in bad and '新进' not in bad


def test_pool_text_lists_the_whole_pool_in_rank_order():
    """Boss 2026-11-09: the weekly text also lists every member, so the phone shows the pool without the page."""
    text = d.pool_text(as_of='2026-11-14', previous_as_of='2026-11-07', added=['MU'], removed=['XOM'],
                       members=3, reason=None, current=['SNDK', 'BRK_B', 'MU'])
    assert text.splitlines()[-1] == '当前（3，按景气排名）: SNDK, BRK\\_B, MU'
    for previous in (None, '2026-11-07'):                                   # first week and "same as last week"
        same = d.pool_text(as_of='2026-11-14', previous_as_of=previous, added=[], removed=[], members=1,
                           reason=None, current=['SNDK'])
        assert same.splitlines()[-1] == '当前（1，按景气排名）: SNDK'
    bad = d.pool_text(as_of='2026-11-14', previous_as_of=None, added=[], removed=[], members=0,
                      reason='prosperity_pool_stale', current=['SNDK'])
    assert '当前' not in bad


# --- T3: deliver_week -----------------------------------------------------------------------

import hashlib
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.data.prosperity_pool import LiquidityResult, POOL_SCHEME_ID, build_pool, publish_prosperity_pool
from src.data.prosperity_store import ProsperityStore
from terminal.prosperity.schemes import SCHEMES, scheme_hash
from tests.prosperity_fixtures import seed_market, storage_batch, weekdays

VERSION = 'test-v1'
WEEK = '2026-10-03'
F1 = scheme_hash(SCHEMES[POOL_SCHEME_ID])
NOW = datetime(2026, 10, 3, 9, 30, tzinfo=timezone.utc)
M16 = ('momentum_text', 'combo_text')        # sent after the M13 items, in this order


def _sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _liquidity(stored):
    as_of = stored.board.as_of
    window = weekdays((date.fromisoformat(as_of) - timedelta(days=1)).isoformat(), 90)
    symbols = sorted(stored.meta.members)
    return LiquidityResult(as_of, tuple(window), {s: 90 - i for i, s in enumerate(symbols)}, len(symbols))


@pytest.fixture()
def env(tmp_path):
    """Two quarter freezes (2026-09-26 Q2, 2026-10-03 Q3) and the live weekly boards of both Saturdays."""
    db = tmp_path / 'prosperity.db'
    with ProsperityStore(db, read_only=False) as s:
        s.save_batch(storage_batch(count=20, freeze=True, quarter_label='2026Q2'))
        s.save_batch(storage_batch(as_of=WEEK, count=20, freeze=True, quarter_label='2026Q3'))
        stored = s.get_board(next(k for k in s.list_boards(scheme_hash=F1, code_version=VERSION,
                                                            board_type='weekly') if k.as_of == WEEK))
    for suffix in ('-wal', '-shm'):
        extra = tmp_path / ('prosperity.db' + suffix)
        if extra.exists() and extra.stat().st_size == 0:
            extra.unlink()
    pool = tmp_path / 'pool.json'
    payload = build_pool(stored, _liquidity(stored), generated_at=WEEK + 'T09:10:00Z')
    publish_prosperity_pool(payload, pool, now=NOW)
    # real prices: test_real_web_cli_integration runs M12 health (90d liquidity) and M16 momentum CLIs
    market = seed_market(tmp_path / 'market.db', stored.meta.members, '2026-10-02', days=100)
    return {'db': db, 'market': market, 'pool': pool, 'dir': tmp_path / 'delivery',
            'members': sorted(m['symbol'] for m in payload['members'])}


class FakeRun:
    """Stands in for subprocess.run: writes the --out file(s) and returns a chosen rc."""
    def __init__(self, web_bytes=1000, web_rc=0, health_rc=0, momentum_rc=0):
        self.calls, self.web_bytes, self.web_rc, self.health_rc = [], web_bytes, web_rc, health_rc
        self.momentum_rc = momentum_rc

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        out = Path(cmd[cmd.index('--out') + 1])
        if cmd[1].endswith('momentum_board.py'):
            if self.momentum_rc == 0:
                out.write_text(json.dumps(_env_payload(as_of=cmd[cmd.index('--as-of') + 1])), encoding='utf-8')
            return subprocess.CompletedProcess(cmd, self.momentum_rc, '', 'momentum stderr')
        if cmd[1].endswith('prosperity_web.py'):
            if self.web_rc == 0:
                out.write_bytes(b'x' * self.web_bytes)
            return subprocess.CompletedProcess(cmd, self.web_rc, '', 'web stderr')
        out.mkdir(parents=True, exist_ok=True)
        if self.health_rc == 0:
            (out / 'F2.html').write_text('<html>health</html>')
        return subprocess.CompletedProcess(cmd, self.health_rc, '', 'health stderr')

    def scripts(self):
        return [Path(cmd[1]).name for cmd, _ in self.calls]


class FakeSend:
    def __init__(self, fail_on=()):
        self.docs, self.msgs, self.fail_on, self.n = [], [], set(fail_on), 0

    def _ok(self):
        self.n += 1
        return self.n not in self.fail_on

    def document(self, path, caption='', channel='group', max_retries=3, timeout=60):
        assert channel == 'private'
        ok = self._ok()
        if ok:
            self.docs.append((Path(path).name, caption, timeout))
        return ok

    def message(self, text, channel='private', max_retries=3):
        assert channel == 'private'
        ok = self._ok()
        if ok:
            self.msgs.append(text)
        return ok


def deliver(env, run, send, as_of=WEEK, now=NOW, version=VERSION):
    return d.deliver_week(as_of=as_of, code_version=version, db=env['db'], market_db=env['market'],
                          pool_path=env['pool'], delivery_dir=env['dir'], now=lambda: now,
                          send_document=send.document, send_message=send.message, run=run)


def seed_previous(env, *, freeze_as_of='2026-09-26', members=None, version=VERSION):
    ledger = {'as_of': '2026-09-26', 'items': {'web': {'sent_at': 'x'}, 'pool_text': {'sent_at': 'x'},
              'health': {'freeze_as_of': freeze_as_of, 'baseline': True, 'code_version': version}}}
    if members is not None:
        ledger['pool_members'] = members
    d.write_ledger(env['dir'], ledger)


def test_first_delivery_sends_web_and_text_and_records_baseline(env):
    run, send = FakeRun(), FakeSend()
    before = _sha(env['db'])
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent == ('web', 'pool_text', 'health_baseline', *M16)
    assert run.scripts() == ['prosperity_web.py', 'momentum_board.py']
    assert '体检报告基线：冻结 2026-10-03' in send.msgs[1]                  # review #5: never silent
    assert '自动发送 F2 体检报告' in send.msgs[1]
    cmd, kw = run.calls[0]
    assert cmd[0] == sys.executable and kw['timeout'] == 600
    assert cmd[cmd.index('--code-version') + 1] == VERSION and cmd[cmd.index('--pool') + 1] == str(env['pool'])
    assert Path(cmd[cmd.index('--db') + 1]) != env['db']                 # a snapshot, never the live db
    name, caption, timeout = send.docs[0]
    assert name == 'prosperity-web-20261003.html' and timeout == 300
    assert caption == f'景气榜 2026-10-03 · F2 STRICT 3 / FULL 6 · 入池 {len(env["members"])}'
    assert '无上周对比' in send.msgs[0]
    ledger = d.read_ledger(env['dir'], WEEK)
    assert set(ledger['items']) == {'web', 'pool_text', 'health', *M16}
    assert ledger['items']['health'] == {'freeze_as_of': WEEK, 'baseline': True, 'code_version': VERSION}
    assert ledger['pool_members'] == env['members']
    assert out.baseline == WEEK
    assert _sha(env['db']) == before
    assert not (env['dir'] / 'tmp').exists()                              # snapshots removed


def test_rerun_is_already_delivered_without_snapshot(env):
    deliver(env, FakeRun(), FakeSend())
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'already_delivered' and out.sent == () and not run.calls and not send.docs


def test_partial_failure_resends_only_missing_items(env):
    send = FakeSend(fail_on={2})                                          # web ok, pool text fails
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and out.sent == ('web', 'health_baseline', *M16) and 'pool_text' in out.error
    assert set(d.read_ledger(env['dir'], WEEK)['items']) == {'web', 'health', *M16}
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent == ('pool_text',) and not run.calls and not send.docs


def test_web_cli_failure_and_size_limits(env):
    out = deliver(env, FakeRun(web_rc=4), FakeSend())
    assert out.status == 'failed' and 'prosperity_web.py rc=4' in out.error
    send = FakeSend()
    out = deliver(env, FakeRun(web_bytes=d.WEB_SEND_LIMIT_BYTES + 1), send)
    assert out.status == 'failed' and 'web_too_large' in out.error and not send.docs
    send = FakeSend()
    assert deliver(env, FakeRun(web_bytes=d.WEB_BUDGET_BYTES + 1), send).status == 'delivered'
    assert '⚠ 网页' in send.docs[0][1]


def test_health_sent_when_freeze_is_newer_than_last(env):
    seed_previous(env, members=env['members'][1:] + ['GONE'])
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent == ('web', 'pool_text', 'health', *M16)
    assert run.scripts() == ['prosperity_web.py', 'prosperity_health.py', 'momentum_board.py']
    cmd, kw = run.calls[1]
    assert kw['timeout'] == 1800 and cmd[cmd.index('--schemes') + 1] == 'F2'
    assert cmd[cmd.index('--code-version') + 1] == VERSION
    assert Path(cmd[cmd.index('--market-db') + 1]) != env['market']
    assert send.docs[1][:2] == ('prosperity-health-F2-20261003.html', 'F2 体检报告 · 冻结 2026-10-03')
    assert f'新进（1）: {d.md_escape(env["members"][0])}' in send.msgs[0] and '移出（1）: GONE' in send.msgs[0]
    health = d.read_ledger(env['dir'], WEEK)['items']['health']
    assert health['freeze_as_of'] == WEEK and health['code_version'] == VERSION and 'sent_at' in health


def test_health_not_due_when_already_sent_and_version_change_sends_once(env):
    seed_previous(env, freeze_as_of=WEEK)
    run = FakeRun()
    assert deliver(env, run, FakeSend()).sent == ('web', 'pool_text', *M16)
    assert d.read_ledger(env['dir'], WEEK)['items']['health'] == {
        'freeze_as_of': WEEK, 'not_due': True, 'code_version': VERSION}
    env['dir'] = env['dir'].parent / 'delivery2'
    seed_previous(env, freeze_as_of=WEEK, version='old-engine')
    run = FakeRun()
    assert deliver(env, run, FakeSend()).sent == ('web', 'pool_text', 'health', *M16)


def test_health_failure_keeps_other_items_and_retries(env):
    seed_previous(env)
    out = deliver(env, FakeRun(health_rc=6), FakeSend())
    assert out.status == 'failed' and out.sent == ('web', 'pool_text', *M16) and 'prosperity_health.py rc=6' in out.error
    assert 'health' not in d.read_ledger(env['dir'], WEEK)['items']
    out = deliver(env, FakeRun(), FakeSend())
    assert out.sent == ('health',)


def test_two_failed_weeks_still_send_the_freeze(env):
    seed_previous(env)
    d.write_ledger(env['dir'], {'as_of': '2026-09-27', 'items': {'web': {'sent_at': 'x'}}})   # failed week
    assert deliver(env, FakeRun(), FakeSend()).sent == ('web', 'pool_text', 'health', *M16)


def test_unavailable_pool_sends_reason_without_members(env):
    seed_previous(env, members=['A'])
    env['pool'].unlink()
    send = FakeSend()
    out = deliver(env, FakeRun(), send)
    assert out.status == 'delivered'
    assert '池文件不可用（prosperity\\_pool\\_missing）' in send.msgs[0]
    assert 'pool_members' not in d.read_ledger(env['dir'], WEEK)


def test_pool_from_another_week_is_not_compared(env):
    with ProsperityStore(env['db']) as s:                                   # last week's F1 board
        stored = s.get_board(next(k for k in s.list_boards(scheme_hash=F1, code_version=VERSION,
                                                            board_type='weekly') if k.as_of != WEEK))
    payload = build_pool(stored, _liquidity(stored), generated_at=WEEK + 'T09:10:00Z')
    publish_prosperity_pool(payload, env['pool'], now=NOW)
    seed_previous(env, members=['A'])
    send = FakeSend()
    assert deliver(env, FakeRun(), send).status == 'delivered'
    assert 'pool\\_as\\_of\\_mismatch' in send.msgs[0] and send.docs[0][1].endswith('入池 未知')
    assert 'pool_members' not in d.read_ledger(env['dir'], WEEK)


def test_missing_weekly_board_fails_before_sending(env):
    send = FakeSend()
    out = deliver(env, FakeRun(), send, as_of='2026-10-10',
                  now=datetime(2026, 10, 10, 9, 0, tzinfo=timezone.utc))
    assert out.status == 'failed' and 'weekly_board_missing' in out.error and not send.docs and not send.msgs


def test_insufficient_space_takes_no_snapshot(env, monkeypatch):
    def full(path):
        raise ValueError('insufficient_space')
    monkeypatch.setattr(d, 'check_space', full)
    run = FakeRun()
    out = deliver(env, run, FakeSend())
    assert out.status == 'failed' and 'insufficient_space' in out.error and not run.calls


def test_errors_never_leak_the_token(env, monkeypatch):
    monkeypatch.setattr('src.telegram_bot.TELEGRAM_BOT_TOKEN', 'secret-token')
    def boom(*a, **kw):
        raise RuntimeError('https://api.telegram.org/botsecret-token/sendDocument failed')
    out = deliver(env, FakeRun(), type('S', (), {'document': staticmethod(boom), 'message': staticmethod(boom)}))
    assert out.status == 'failed' and 'secret-token' not in out.error and '<redacted>' in out.error


def test_out_keeps_two_weeks(env):
    for as_of in ('2026-09-19', '2026-09-26'):
        (env['dir'] / 'out' / as_of).mkdir(parents=True)
    deliver(env, FakeRun(), FakeSend())
    assert sorted(p.name for p in (env['dir'] / 'out').iterdir()) == ['2026-09-26', WEEK]


def test_last_health_freeze_rules(tmp_path):
    assert d.last_health_freeze(tmp_path, WEEK, VERSION) is d.NEVER
    d.write_ledger(tmp_path, {'as_of': '2026-09-19', 'items': {
        'health': {'freeze_as_of': '2026-08-29', 'sent_at': 'x', 'code_version': VERSION}}})
    d.write_ledger(tmp_path, {'as_of': '2026-09-26', 'items': {
        'health': {'freeze_as_of': '2026-08-29', 'not_due': True, 'code_version': VERSION}}})
    assert d.last_health_freeze(tmp_path, WEEK, VERSION) == '2026-08-29'
    assert d.last_health_freeze(tmp_path, WEEK, 'new') is d.VERSION_CHANGED


def test_real_web_cli_integration(env):
    send = FakeSend()
    out = deliver(env, subprocess.run, send)
    assert out.status == 'delivered', out.error
    page = env['dir'] / 'out' / WEEK / 'prosperity-web-20261003.html'
    assert page.is_file() and '<section id=' in page.read_text(encoding='utf-8')
    # M16: the real momentum CLI ran on the seeded market.db (read in place) for the board's members
    board = json.loads((env['dir'] / 'out' / WEEK / 'momentum-20261003.json').read_text(encoding='utf-8'))
    with ProsperityStore(env['db'], read_only=True) as s:
        stored = s.get_board(next(k for k in s.list_boards(scheme_hash=F1, code_version=VERSION,
                                                            board_type='weekly') if k.as_of == WEEK))
    assert board['universe']['symbols'] == sorted(stored.meta.members) and board['price_date'] == '2026-10-02'
    assert out.sent[-2:] == M16 and send.msgs[-2].startswith('*动量榜 2026-10-03*')
    b14 = board['boards']['14w']
    assert board['scoring'] == 'udv1' and mb.board_top_cut(b14) == 4         # 20 rising names: min(ceil(20/5), ceil(20/2))
    top = [r['symbol'] for r in sorted((r for r in b14['scored'] if r['eligible']), key=lambda r: r['rank'])][:4]
    assert all((f'{s} #' in send.msgs[-1]) == (s in top) for s in env['members'])   # pool ∩ the cut, nothing else


# --- code review (high) fixes ----------------------------------------------------------------

def test_pool_not_bound_to_board_is_not_trusted(env):
    """review #1: a self-consistent pool for this Saturday whose members disagree with the board."""
    payload = json.loads(env['pool'].read_text(encoding='utf-8'))
    payload['source']['content_hash'] = 'f' * 64                             # self-consistent, wrong board
    env['pool'].write_text(json.dumps(payload), encoding='utf-8')
    from src.data.prosperity_pool import validate_prosperity_pool
    validate_prosperity_pool(payload, now=NOW)                               # passes the file's own checks
    seed_previous(env, members=['A'])
    send = FakeSend()
    assert deliver(env, FakeRun(), send).status == 'delivered'
    assert 'pool\\_board\\_mismatch' in send.msgs[0] and send.docs[0][1].endswith('入池 未知')
    assert 'pool_members' not in d.read_ledger(env['dir'], WEEK)


def test_web_caption_unknown_pool():
    assert d.web_caption(as_of='2026-11-14', strict=1, full=2, pool_count=None, size_bytes=1).endswith('入池 未知')


def test_unreadable_ledger_names_the_file(env):
    """review #3: a broken hand-written ledger fails loudly with its name; the web page still goes out."""
    seed_previous(env)
    (env['dir'] / 'ledger' / '2026-09-27.json').write_text('{not json', encoding='utf-8')
    send = FakeSend()
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and '2026-09-27.json' in out.error and 'web' in out.sent
    (env['dir'] / 'ledger' / '2026-09-27.json').write_text('{"as_of": "2026-09-27", "items": []}', encoding='utf-8')
    assert '2026-09-27.json' in deliver(env, FakeRun(), FakeSend()).error


def test_web_failure_does_not_block_text_and_health(env):
    """review #4: stages are independent; failures are collected."""
    seed_previous(env)
    send = FakeSend()
    out = deliver(env, FakeRun(web_rc=6), send)
    assert out.status == 'failed' and out.sent == ('pool_text', 'health', *M16) and 'prosperity_web.py rc=6' in out.error
    assert set(d.read_ledger(env['dir'], WEEK)['items']) == {'pool_text', 'health', *M16}
    out = deliver(env, FakeRun(), FakeSend())
    assert out.status == 'delivered' and out.sent == ('web',)


def test_baseline_without_freeze_sends_the_first_freeze(env, tmp_path):
    """review #5: a baseline taken while no freeze existed must not swallow the first freeze."""
    d.write_ledger(env['dir'], {'as_of': '2026-09-26', 'items': {
        'health': {'freeze_as_of': None, 'baseline': True, 'code_version': VERSION}}})
    assert d.last_health_freeze(env['dir'], WEEK, VERSION) is None
    assert 'health' in deliver(env, FakeRun(), FakeSend()).sent


def test_snapshot_is_self_contained(env, tmp_path):
    """review #6: the copy is in DELETE journal mode and leaves no sidecars."""
    snap = d.snapshot(env['db'], tmp_path / 'snap.db')
    header = snap.read_bytes()[:100]
    assert header[18] == 1 and header[19] == 1
    assert not (tmp_path / 'snap.db-wal').exists() and not (tmp_path / 'snap.db-shm').exists()


def test_foreign_delivery_dir_is_refused_untouched(env):
    """review #8: never clean up a directory this module did not create."""
    env['dir'].mkdir()
    (env['dir'] / 'market.db').write_text('not ours')
    (env['dir'] / 'tmp').mkdir()
    (env['dir'] / 'tmp' / 'keep.txt').write_text('x')
    run = FakeRun()
    out = deliver(env, run, FakeSend())
    assert out.status == 'failed' and 'delivery_dir_not_owned' in out.error and not run.calls
    assert (env['dir'] / 'tmp' / 'keep.txt').exists()


# --- second review (2026-11-05) ---------------------------------------------------------------

@pytest.mark.parametrize('which,where', [('db', 'tmp'), ('market', 'tmp'), ('pool', 'out/2026-09-19'),
                                          ('db', 'alias')])
def test_inputs_inside_delivery_dir_are_refused_untouched(env, which, where):
    """review P1: cleanup of tmp/ and old out/ weeks must never be able to reach an input file."""
    folder = env['dir'] / ('tmp' if where == 'alias' else where)
    folder.mkdir(parents=True)
    # not the snapshot names: a regression must fail, not deadlock backing a file up onto itself
    names = {'db': 'input-prosperity.db', 'market': 'input-market.db', 'pool': 'input-pool.json'}
    target = folder / names[which]
    if which == 'pool':
        target.write_bytes(env['pool'].read_bytes())
    else:
        d.snapshot(env['db'], target) if which == 'db' else target.write_bytes(b'')
    if where == 'alias':                                                   # symlinked path into tmp/
        alias = env['dir'].parent / 'alias'
        alias.symlink_to(folder, target_is_directory=True)
        env[which] = alias / names[which]
    else:
        env[which] = target
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'failed' and 'input_inside_delivery_dir' in out.error
    assert target.is_file() and not run.calls and not send.docs and not send.msgs


def test_same_week_engine_upgrade_delivers_the_new_board(env):
    """review P2: a week delivered under one code_version is not 'already delivered' for another."""
    seed_previous(env)
    assert deliver(env, FakeRun(), FakeSend()).status == 'delivered'
    with ProsperityStore(env['db'], read_only=False) as s:
        s.save_batch(storage_batch(as_of=WEEK, count=20, freeze=True, quarter_label='2026Q3',
                                   code_version='test-v2'))
        stored = s.get_board(next(k for k in s.list_boards(scheme_hash=F1, code_version='test-v2',
                                                            board_type='weekly') if k.as_of == WEEK))
    publish_prosperity_pool(build_pool(stored, _liquidity(stored), generated_at=WEEK + 'T09:20:00Z'),
                            env['pool'], now=NOW)
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send, version='test-v2')
    assert out.status == 'delivered' and out.sent == ('web', 'pool_text', 'health', *M16)
    assert run.calls[0][0][run.calls[0][0].index('--code-version') + 1] == 'test-v2'
    assert send.docs[0][1].endswith(f'入池 {len(env["members"])}')
    items = d.read_ledger(env['dir'], WEEK)['items']
    assert {items[k]['code_version'] for k in ('web', 'pool_text', 'health', *M16)} == {'test-v2'}
    assert deliver(env, FakeRun(), FakeSend(), version='test-v2').status == 'already_delivered'


def test_same_week_engine_upgrade_with_invalid_pool_clears_stale_pool_members(env):
    """Codex P2: same-week upgrade with an unbound pool must clear old version's ledger pool_members."""
    seed_previous(env, members=['OLD'])
    assert deliver(env, FakeRun(), FakeSend()).status == 'delivered'
    assert d.read_ledger(env['dir'], WEEK)['pool_members'] == env['members']
    with ProsperityStore(env['db'], read_only=False) as s:
        s.save_batch(storage_batch(as_of=WEEK, count=20, freeze=True, quarter_label='2026Q3',
                                   code_version='test-v2'))
    # env['pool'] still belongs to test-v1, so under test-v2 binding fails (members is None)
    send = FakeSend()
    out = deliver(env, FakeRun(), send, version='test-v2')
    assert out.status == 'delivered' and 'pool_text' in out.sent
    assert '池文件不可用' in send.msgs[0]
    ledger = d.read_ledger(env['dir'], WEEK)
    assert ledger['items']['pool_text']['code_version'] == 'test-v2'
    assert 'pool_members' not in ledger
    prev = d.previous_ledger(env['dir'], '2026-10-10')
    assert prev is not None and prev['as_of'] == '2026-09-26' and prev['pool_members'] == ['OLD']


def test_unknown_binding_note_is_not_trusted(env, monkeypatch):
    """M14 review: only a note starting with 入池 counts as bound; a new failure wording fails closed."""
    monkeypatch.setattr(d, 'pool_binding', lambda pool, stored: ({}, 'some new wording'))
    seed_previous(env, members=['A'])
    send = FakeSend()
    assert deliver(env, FakeRun(), send).status == 'delivered'
    assert 'pool\\_board\\_mismatch' in send.msgs[0] and send.docs[0][1].endswith('入池 未知')
    assert 'pool_members' not in d.read_ledger(env['dir'], WEEK)


def test_delivered_text_lists_members_by_pool_rank(env):
    """Boss 2026-11-09: ranked order comes from the pool file, not the alphabetical ledger list."""
    import json
    members = json.loads(env['pool'].read_text(encoding='utf-8'))['members']
    ranked = [m['symbol'] for m in sorted(members, key=lambda m: (m['rank'], m['symbol']))]
    send = FakeSend()
    assert deliver(env, FakeRun(), send).status == 'delivered'
    assert send.msgs[0].splitlines()[-1] == '当前（{}，按景气排名）: {}'.format(
        len(ranked), ', '.join(d.md_escape(s) for s in ranked))
    assert d.read_ledger(env['dir'], WEEK)['pool_members'] == env['members']       # ledger stays sorted


# --- M16: momentum board and prosperity-momentum picks ---------------------------------------

def _payload(n=40, down=840, symbols=None, as_of='2026-11-07', u=75, unavailable=None):
    """A board that passes the shared checks: n long-eligible rows, then `down` falling ones; the first
    u rows are in U70 (u >= n: E ⊆ U70). Defaults: cut = min(ceil(75 / 5), ceil(40 / 2)) = 15."""
    names = symbols or [f'S{i:02d}' for i in range(1, n + 1)]
    metrics = {'er': 0.2, 'r_squared': 0.5, 'drawdown': 0.1, 'dollar_volume': 1e9, 'udv': 1.5}
    scored = [{'symbol': s, 'rank': i, 'eligible': True, 'score': 90.0 - (i * 0.01 if symbols else i),
               'return': 0.10 + i / 100, 'slope': 0.01, **metrics} for i, s in enumerate(names, 1)]
    scored += [{'symbol': f'D{i:03d}', 'rank': None, 'eligible': False, 'score': 0.0, 'return': -0.1,
                'slope': -0.01, **metrics} for i in range(down)]
    for i, row in enumerate(scored):
        row.update(in_u70=i < u, top100_days=70 if i < u else 0)
    if unavailable is None:
        unavailable = {f'U{i}': 'price_gap' for i in range(8)}
    price_date = (date.fromisoformat(as_of) - timedelta(days=1)).isoformat()
    board = {'days': 70, 'window': ['2026-07-30', price_date], 'scored': scored, 'unavailable': unavailable,
             'unavailable_top100_days': {s: 0 for s in unavailable}, 'adjustments': []}
    universe = sorted([*(r['symbol'] for r in scored), *unavailable])
    return {'schema_version': 1, 'as_of': as_of, 'price_date': price_date, 'scoring': 'udv1',
            'universe': {'count': len(universe), 'symbols': universe}, 'boards': {'14w': board}}


def _env_payload(as_of=WEEK):
    """A valid 20-member momentum board matching the `env` fixture's F1 board universe (S0000..S0019)."""
    return _payload(symbols=[f'S{i:04d}' for i in range(19)], down=0, u=19, as_of=as_of,
                    unavailable={'S0019': 'price_gap'})


def test_momentum_text_lists_the_dynamic_cut_and_stars():
    text = d.momentum_text(_payload(), ['S02', 'S35'])
    lines = text.splitlines()
    assert lines[0] == '*动量榜 2026-11-07*（UDV · 只看上涨 · 价格截至 2026-11-06）'
    assert lines[1] == '主池 888 只 · 70日过半Top100 75 只'               # U70 counted from the rows
    assert '7周' not in text.replace('14周', '') and 'V4' not in text      # one window, the new scoring
    assert '*14周*（70 交易日）有效 880 · 不可用 8 · 上涨合格 40，前 15：' in text
    assert '\n2. S02 88.0 +12% ★\n' in text and '\n15. S15 75.0 +25%\n' in text and 'S16' not in text
    assert 'S35' not in text                                             # a starred member outside the cut
    assert text.rstrip().endswith('★ = 景气精选池成员') and len(text) <= 4096
    plain = d.momentum_text(_payload(), None)                             # pool not trusted: no stars
    assert '★' not in plain and '\n2. S02 88.0 +12%\n' in plain


def test_momentum_text_short_and_empty_boards():
    assert '上涨合格 3，前 2：' in d.momentum_text(_payload(n=3), [])     # min(ceil(75 / 5), ceil(3 / 2)) = 2
    assert '上涨合格 1，前 1：' in d.momentum_text(_payload(n=1), [])
    empty = d.momentum_text(_payload(n=0), [])
    assert '上涨合格 0：无' in empty and '70日过半Top100 75 只' in empty


def test_momentum_text_cut_follows_u70_when_it_is_the_smaller_side():
    text = d.momentum_text(_payload(u=40), [])                           # min(ceil(40 / 5), ceil(40 / 2)) = 8
    assert '70日过半Top100 40 只' in text and '上涨合格 40，前 8：' in text
    assert '\n8. S08 ' in text and 'S09' not in text


def test_u70_and_the_cut_count_an_unscorable_newcomer_in_the_daily_top():
    """Review P1: a newcomer with 69 days of price and volume, in the daily top 100 on all 69, cannot be
    scored (price_gap) but is in U70 (north star §4.4, the 270-week replay): |U70| 11, |E| 10, cut 3 (not 2)."""
    from backtest.research.prosperity_health import PriceBook
    cal = weekdays('2026-11-06', 80)
    longs = [f'S{i:02d}' for i in range(1, 11)]
    closes = {s: [(day, 100.0 + k * (i + 1)) for i, day in enumerate(cal)] for k, s in enumerate(longs, 1)}
    closes['NEW'] = [(day, 50.0 + i) for i, day in enumerate(cal[-69:])]

    def volumes(days):
        return {s: {day: 1e9 for day in days if s != 'NEW' or day >= cal[-69]} for s in closes}
    payload = mb.build_payload(book=PriceBook(closes=closes, splits={}, calendar=cal), daily_volumes=volumes,
                               symbols=list(closes), as_of='2026-11-07', generated_at='x')
    board = payload['boards']['14w']
    assert board['unavailable'] == {'NEW': 'price_gap'} and board['unavailable_top100_days'] == {'NEW': 69}
    assert mb.board_u70_count(board) == 11 and sum(r['eligible'] for r in board['scored']) == 10
    assert mb.board_top_cut(board) == 3
    text = d.momentum_text(payload, None)
    assert '主池 11 只 · 70日过半Top100 11 只' in text and '上涨合格 10，前 3：' in text
    assert '\n3. ' in text and '\n4. ' not in text


def test_combo_text_lists_pool_members_in_the_momentum_cut():
    """Boss 2026-11-26: pool ∩ the long board top board_top_cut, not every eligible member."""
    text = d.combo_text(_payload(), ['S16', 'S15', 'S31', 'S02', 'ZZZ', 'D001'], None)  # D001 falling, ZZZ absent
    lines = text.splitlines()
    assert lines[0] == '*景气动量精选 2026-11-07*'
    assert lines[1] == '景气精选池 6 只 ∩ 14周动量榜前 15（UDV · 价格截至 2026-11-06）'
    assert lines[2] == '*14周*（2）: S02 #2 +12% · S15 #15 +25%'
    assert 'S16' not in text and 'S31' not in text                     # eligible, ranked 16 / 31: not listed
    assert lines[3] == '#n = 14周主战场上涨榜名次' and 'D001' not in text and 'ZZZ' not in text
    assert '两榜' not in text and '7周' not in text.replace('14周', '') and 'V4' not in text


def test_combo_matches_the_starred_rows_of_the_momentum_board():
    pool = ['S02', 'S12', 'S15', 'S16', 'S40', 'D005']
    starred = [l.split('. ')[1].split(' ')[0] for l in d.momentum_text(_payload(), pool).splitlines() if l.endswith('★')]
    line = next(l for l in d.combo_text(_payload(), pool, None).splitlines() if l.startswith('*14周*'))
    assert [t.split(' #')[0] for t in line.split(': ', 1)[1].split(' · ')] == starred == ['S02', 'S12', 'S15']


def test_combo_text_empty_and_untrusted_pool():
    assert '*14周*（0）: 无' in d.combo_text(_payload(), ['ZZZ'], None)
    assert '*14周*（0）: 无' in d.combo_text(_payload(), ['S16', 'S40'], None)   # eligible but outside the cut
    empty = d.combo_text(_payload(n=0), ['S01'], None)
    assert '14周动量榜前 0' in empty and '*14周*（0）: 无' in empty
    text = d.combo_text(_payload(), None, 'prosperity_pool_stale')
    assert '池文件不可用（prosperity\\_pool\\_stale）' in text and '#' not in text


def test_combo_text_fits_one_message_at_the_pool_cap():
    """Widest case under an ~856-stock universe: widest U70 cut listed (39), plus max unscored
    allowed by momentum_board's 90% coverage gate (floor(0.10 × 856) = 85 → 124 pool names).

    At most floor(100 × 70 / 36) = 194 names can spend 36 of 70 days in a daily top 100, so the
    cut is at most ceil(194 / 5) = 39."""
    names = [f'BRK-{i:03d}' for i in range(124)]                   # 7-char symbols: 39 listed + 85 unscored
    payload = _payload(symbols=names[:39] + [f'X{i:02d}' for i in range(39)], down=700, u=194)
    assert mb.board_top_cut(payload['boards']['14w']) == 39
    for row in payload['boards']['14w']['scored'][:39]:
        row['return'] = 12.34                                       # '+1234%'
    payload['boards']['14w']['unavailable'] = {n: 'split_unresolved' for n in names[39:]}
    payload['boards']['14w']['unavailable_top100_days'] = {n: 0 for n in names[39:]}
    text = d.combo_text(payload, names, None)
    assert len(text) <= d.MESSAGE_LIMIT == 4096
    assert all(text.count(n + ' #') == 1 for n in names[:39])       # every listed name once
    assert all(text.count(n + '（') == 1 for n in names[39:])       # every unscored name once
    assert len(d.momentum_text(payload, names)) <= 4096


def test_combo_text_refuses_a_message_that_cannot_fit():
    names = [f'LONGNAME{i:04d}' for i in range(400)]
    payload = _payload(n=0)
    payload['boards']['14w']['unavailable'] = {n: 'split_unresolved' for n in names}
    payload['boards']['14w']['unavailable_top100_days'] = {n: 0 for n in names}
    with pytest.raises(ValueError, match='message_too_long'):
        d.combo_text(payload, names, None)


def test_deliver_sends_momentum_and_combo_last(env):
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent[-2:] == ('momentum_text', 'combo_text')
    assert run.scripts()[-1] == 'momentum_board.py'
    assert send.msgs[-2].startswith('*动量榜 2026-10-03*') and send.msgs[-1].startswith('*景气动量精选 2026-10-03*')
    assert f'景气精选池 {len(env["members"])} 只' in send.msgs[-1] and '★ = 景气精选池成员' in send.msgs[-2]
    cmd, kw = next(c for c in run.calls if c[0][1].endswith('momentum_board.py'))
    assert cmd[cmd.index('--market-db') + 1] == str(env['market'])          # the live path, read-only: no snapshot
    assert Path(cmd[cmd.index('--db') + 1]) != env['db'] and cmd[cmd.index('--as-of') + 1] == WEEK
    assert cmd[cmd.index('--code-version') + 1] == VERSION and kw['timeout'] == d.MOMENTUM_TIMEOUT_SECONDS
    items = d.read_ledger(env['dir'], WEEK)['items']
    assert items['momentum_text']['code_version'] == VERSION and set(items['combo_text']) == {'sent_at', 'code_version',
                                                                                              'scoring'}
    assert items['momentum_text']['scoring'] == items['combo_text']['scoring'] == 'udv1'
    assert deliver(env, FakeRun(), FakeSend()).status == 'already_delivered'


def test_momentum_cli_failure_keeps_other_items_and_retries(env):
    out = deliver(env, FakeRun(momentum_rc=6), FakeSend())
    assert out.status == 'failed' and 'momentum_board.py rc=6' in out.error
    assert 'web' in out.sent and 'momentum_text' not in out.sent and 'combo_text' not in out.sent
    run, send = FakeRun(), FakeSend()
    again = deliver(env, run, send)
    assert again.status == 'delivered' and again.sent == ('momentum_text', 'combo_text')
    assert run.scripts() == ['momentum_board.py'] and not send.docs           # nothing else is redone


def test_momentum_payload_for_another_week_is_refused(env):
    class WrongWeek(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(_payload(as_of='2026-09-26')))
            return done
    out = deliver(env, WrongWeek(), FakeSend())
    assert out.status == 'failed' and 'momentum_payload_invalid' in out.error
    assert not {'momentum_text', 'combo_text'} & set(d.read_ledger(env['dir'], WEEK)['items'])


def test_untrusted_pool_still_sends_board_and_says_why(env):
    env['pool'].unlink()
    send = FakeSend()
    out = deliver(env, FakeRun(), send)
    assert out.sent[-2:] == ('momentum_text', 'combo_text')
    assert '★' not in send.msgs[-2] and '池文件不可用（prosperity\\_pool\\_missing）' in send.msgs[-1]


@pytest.mark.parametrize('old', [None, 'v4'], ids=['no-scoring', 'v4'])
def test_momentum_items_of_another_scoring_are_resent_as_a_pair(env, old):
    """Review P2: the M16 upgrade keeps the F1 code_version. A V4 momentum text sent before the upgrade
    must not pair with a udv1 combo text: both are due again under udv1, the M13 items are not."""
    deliver(env, FakeRun(), FakeSend())
    ledger = d.read_ledger(env['dir'], WEEK)
    ledger['items']['momentum_text'] = {'sent_at': 'x', 'code_version': VERSION,
                                        **({'scoring': old} if old else {})}
    del ledger['items']['combo_text']                                         # the V4 combo send had failed
    d.write_ledger(env['dir'], ledger)
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent == ('momentum_text', 'combo_text')
    assert run.scripts() == ['momentum_board.py'] and not send.docs and len(send.msgs) == 2
    items = d.read_ledger(env['dir'], WEEK)['items']
    assert items['momentum_text']['scoring'] == items['combo_text']['scoring'] == 'udv1'
    assert deliver(env, FakeRun(), FakeSend()).status == 'already_delivered'


def test_momentum_send_failure_does_not_block_combo(env):
    send = FakeSend(fail_on={4})                                              # the momentum board message
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'momentum_text' in out.error and out.sent[-1] == 'combo_text'
    assert deliver(env, FakeRun(), FakeSend()).sent == ('momentum_text',)


# --- code review (high) on M16 -----------------------------------------------------------------

def test_combo_names_pool_members_that_could_not_be_scored():
    """review #1: 'could not be scored' is a third state, never shown as 'not rising'."""
    payload = _payload()
    payload['boards']['14w'] = {**payload['boards']['14w'],
                                'unavailable': {'SCCO': 'split_unresolved', 'U1': 'price_gap'},
                                'unavailable_top100_days': {'SCCO': 0, 'U1': 0}}
    text = d.combo_text(payload, ['S02', 'SCCO', 'ZZZ'], None)
    line = next(l for l in text.splitlines() if l.startswith('*14周*'))
    assert line == '*14周*（1）: S02 #2 +12% · 未评分（1）: SCCO（split\\_unresolved）'
    assert 'U1' not in text                                         # only pool members
    assert '未评分 = 缺价或拆股未决，不代表没涨' in text
    assert '未评分' not in d.combo_text(_payload(), ['S02'], None)


def test_momentum_cut_is_the_board_modules_rule():
    """Pins the combo rule (pool ∩ board_top_cut, Boss 2026-11-26): no fixed top 30 is left behind."""
    assert d.board_top_cut is mb.board_top_cut and not hasattr(d, 'MOMENTUM_TOP')
    assert d.MOMENTUM_SCORING == mb.SCORING == 'udv1'


def test_combo_send_failure_is_retried_alone(env):
    send = FakeSend(fail_on={5})                                              # 1 web, 2 pool, 3 baseline, 4 momentum, 5 combo
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'combo_text' in out.error and out.sent[-1] == 'momentum_text'
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']
    assert deliver(env, FakeRun(), FakeSend()).sent == ('combo_text',)


@pytest.mark.parametrize('scoring', ['v4', None])
def test_payload_of_another_scoring_is_refused(env, scoring):
    """A leftover V4 JSON (or one without scoring) never reaches the text: its rows carry no U70 fields."""
    class Old(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                payload = {**_env_payload(as_of=WEEK), 'scoring': scoring}
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(payload))
            return done
    out = deliver(env, Old(), FakeSend())
    assert out.status == 'failed' and 'momentum_payload_invalid' in out.error
    assert not {'momentum_text', 'combo_text'} & set(d.read_ledger(env['dir'], WEEK)['items'])


def test_momentum_payload_for_another_universe_is_refused(env):
    """A momentum JSON built for another universe than this F1 board is refused on Saturday too."""
    class WrongUniverse(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(_payload(as_of=WEEK)))
            return done
    out = deliver(env, WrongUniverse(), FakeSend())
    assert out.status == 'failed' and 'momentum_payload_invalid' in out.error
    assert not {'momentum_text', 'combo_text'} & set(d.read_ledger(env['dir'], WEEK)['items'])


@pytest.mark.parametrize('tamper', [
    lambda b: b['scored'][0].update(top100_days=0, in_u70=False),
    lambda b: b['scored'][0].update(slope=-0.1),
    lambda b: b['scored'][0].update(drawdown=0.50),
    lambda b: b['unavailable_top100_days'].pop('S0019'),
    lambda b: b['unavailable_top100_days'].update(ZZZ=0),
    lambda b: b['unavailable_top100_days'].update(S0019=71),
], ids=['eligible-out-of-u70', 'eligible-slope-negative', 'eligible-drawdown-50', 'top100-key-missing',
        'top100-key-extra', 'top100-above-window'])
def test_a_board_failing_the_shared_checks_is_never_sent(env, tamper):
    """Review P2: the sender runs the morning reader's checks; a tampered row keeping eligible=True is refused."""
    class Tampered(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                payload = _env_payload(as_of=WEEK)
                tamper(payload['boards']['14w'])
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(payload))
            return done
    out = deliver(env, Tampered(), FakeSend())
    assert out.status == 'failed' and 'momentum_payload_invalid' in out.error
    assert not {'momentum_text', 'combo_text'} & set(d.read_ledger(env['dir'], WEEK)['items'])


def test_payload_with_other_boards_is_refused(env):
    """Code review (single window): a leftover two-board JSON, or one without 14w, never reaches the text."""
    base = _env_payload(as_of=WEEK)
    for boards in ({'7w': base['boards']['14w'], '14w': base['boards']['14w']}, {'7w': base['boards']['14w']}):
        class Stale(FakeRun):
            def __call__(self, cmd, **kw):
                done = super().__call__(cmd, **kw)
                if cmd[1].endswith('momentum_board.py'):
                    Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps({**base, 'boards': boards}))
                return done
        out = deliver(env, Stale(), FakeSend())
        assert out.status == 'failed' and 'momentum_payload_invalid' in out.error
        assert not {'momentum_text', 'combo_text'} & set(d.read_ledger(env['dir'], WEEK)['items'])


def test_delivery_window_is_the_board_modules_window():
    """The delivery text and the CLI name the window separately (no shared import); this pins them together."""
    assert mb.WINDOWS == {d.MOMENTUM_WINDOW: 70} and d.MOMENTUM_LABEL == '14周'
