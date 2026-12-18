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
        if cmd[1].endswith('refresh_stock_splits.py'):
            return subprocess.CompletedProcess(cmd, 0, '', '')
        out = Path(cmd[cmd.index('--out') + 1])
        if cmd[1].endswith('momentum_board.py'):
            if self.momentum_rc == 0:
                out.write_text(json.dumps(_env_payload(
                    as_of=cmd[cmd.index('--as-of') + 1],
                    code_version=cmd[cmd.index('--code-version') + 1],
                )), encoding='utf-8')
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

    def document(self, path, caption='', channel='private', max_retries=3, timeout=60):
        assert channel == 'group'
        ok = self._ok()
        if ok:
            self.docs.append((Path(path).name, caption, timeout))
        return ok

    def message(self, text, channel='private', max_retries=3):
        assert channel == 'group'
        ok = self._ok()
        if ok:
            self.msgs.append(text)
        return ok


def deliver(env, run, send, as_of=WEEK, now=NOW, version=VERSION, **kw):
    return d.deliver_week(as_of=as_of, code_version=version, db=env['db'], market_db=env['market'],
                          pool_path=env['pool'], delivery_dir=env['dir'], now=lambda: now,
                          send_document=send.document, send_message=send.message, run=run, **kw)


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
    assert out.status == 'failed' and 'pool_unavailable: prosperity_pool_missing' in out.error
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
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'pool_as_of_mismatch' in out.error and 'combo_text' not in out.sent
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
    out = deliver(env, subprocess.run, send, chain_start=WEEK)
    assert out.status == 'delivered', out.error
    page = env['dir'] / 'out' / WEEK / 'prosperity-web-20261003.html'
    assert page.is_file() and '<section id=' in page.read_text(encoding='utf-8')
    # M16: the real momentum CLI ran on the seeded market.db (read in place) for the board's members
    board = json.loads((env['dir'] / 'out' / WEEK / 'momentum-20261003.json').read_text(encoding='utf-8'))
    with ProsperityStore(env['db'], read_only=True) as s:
        stored = s.get_board(next(k for k in s.list_boards(scheme_hash=F1, code_version=VERSION,
                                                            board_type='weekly') if k.as_of == WEEK))
    assert board['universe']['symbols'] == sorted(stored.meta.members) and board['price_date'] == '2026-10-02'
    assert out.sent[-2:] == M16 and send.msgs[-2].startswith('*动量2号榜单 2026-10-03*')
    b14 = board['boards']['14w']
    assert board['scoring'] == 'mom2' and mb.board_top_cut(b14) == 4         # 20 rising names: min(ceil(20/5), ceil(20/2))
    sel = board['selection']
    assert all(p['symbol'] in send.msgs[-1] for p in sel['selected_picks'])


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
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'pool_board_mismatch' in out.error and 'combo_text' not in out.sent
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


def _save_upgraded_week(env):
    with ProsperityStore(env['db'], read_only=False) as s:
        s.save_batch(storage_batch(as_of=WEEK, count=20, freeze=True, quarter_label='2026Q3',
                                   code_version='test-v2'))
        return s.get_board(next(k for k in s.list_boards(scheme_hash=F1, code_version='test-v2',
                                                        board_type='weekly') if k.as_of == WEEK))


@pytest.mark.parametrize('failed_send,receipt', [(4, 'combo_text'), (5, 'momentum_text')])
@pytest.mark.parametrize('chain_start', [None, WEEK])
def test_same_week_engine_upgrade_preserves_formally_sent_momentum(env, failed_send, receipt, chain_start):
    seed_previous(env)
    first = deliver(env, FakeRun(), FakeSend(fail_on={failed_send}))
    assert first.status == 'failed' and set(first.sent) & set(M16) == {receipt}
    path = env['dir'] / 'out' / WEEK / 'momentum-20261003.json'
    before = path.read_bytes()
    ledger = d.read_ledger(env['dir'], WEEK)
    stored = _save_upgraded_week(env)
    publish_prosperity_pool(build_pool(stored, _liquidity(stored), generated_at=WEEK + 'T09:20:00Z'),
                            env['pool'], now=NOW)

    run, send = FakeRun(), FakeSend()
    outcome = deliver(env, run, send, version='test-v2', chain_start=chain_start, refresh_splits=True)
    error = ('chain_start_rejected' if chain_start is not None
             else 'momentum_frozen_version_conflict: test-v1 != test-v2')
    assert outcome.status == 'failed' and error in outcome.error
    assert not run.calls and not send.msgs and not send.docs and not outcome.sent
    assert path.read_bytes() == before and d.read_ledger(env['dir'], WEEK) == ledger


def test_same_week_engine_upgrade_can_replace_unsent_momentum(env):
    seed_previous(env)
    first = deliver(env, FakeRun(), FakeSend(fail_on={4, 5}))
    assert first.status == 'failed' and not (set(first.sent) & set(M16))
    path = env['dir'] / 'out' / WEEK / 'momentum-20261003.json'
    assert json.loads(path.read_text())['pool_binding']['code_version'] == VERSION
    stored = _save_upgraded_week(env)
    publish_prosperity_pool(build_pool(stored, _liquidity(stored), generated_at=WEEK + 'T09:20:00Z'),
                            env['pool'], now=NOW)
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send, version='test-v2')
    assert out.status == 'delivered' and out.sent == ('web', 'pool_text', 'health', *M16)
    assert run.calls[0][0][run.calls[0][0].index('--code-version') + 1] == 'test-v2'
    assert send.docs[0][1].endswith(f'入池 {len(env["members"])}')
    items = d.read_ledger(env['dir'], WEEK)['items']
    assert {items[k]['code_version'] for k in ('web', 'pool_text', 'health', *M16)} == {'test-v2'}
    assert json.loads(path.read_text())['pool_binding']['code_version'] == 'test-v2'
    assert deliver(env, FakeRun(), FakeSend(), version='test-v2').status == 'already_delivered'


def test_same_week_engine_upgrade_with_invalid_pool_clears_stale_pool_members(env):
    """Codex P2: same-week upgrade with an unbound pool must clear old version's ledger pool_members."""
    seed_previous(env, members=['OLD'])
    first = deliver(env, FakeRun(), FakeSend(fail_on={4, 5}))
    assert first.status == 'failed' and not (set(first.sent) & set(M16))
    assert d.read_ledger(env['dir'], WEEK)['pool_members'] == env['members']
    _save_upgraded_week(env)
    # env['pool'] still belongs to test-v1, so under test-v2 binding fails (members is None)
    send = FakeSend()
    out = deliver(env, FakeRun(), send, version='test-v2')
    assert out.status == 'failed' and 'pool_board_mismatch' in out.error
    assert 'pool_text' in out.sent and 'combo_text' not in out.sent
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
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'pool_board_mismatch' in out.error and 'combo_text' not in out.sent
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

def _has_bare_underscore(text: str) -> bool:
    import re
    return bool(re.search(r'(?<!\\)_', text))


def _env_pool_members() -> list:
    batch = storage_batch(as_of=WEEK, count=20)
    stored = next(b for b in batch if b.board.scheme_id == POOL_SCHEME_ID)
    pool = build_pool(stored, _liquidity(stored), generated_at=WEEK + 'T09:10:00Z')
    return sorted(m['symbol'] for m in pool['members'])


_ENV_MEMBERS = None


def _payload(n=40, down=840, symbols=None, as_of='2026-11-07', u=75, unavailable=None, *,
             pool_symbols=None, held_prev=None, weeks=1, first_as_of=None, code_version=VERSION,
             udv_override=None, non_u70_trend_ok=()):
    """A valid mom2 payload passing all four shared checks."""
    names = list(symbols) if symbols is not None else [f'S{i:02d}' for i in range(1, n + 1)]
    e_count = len(names)
    udv_override = udv_override or {}
    scored = []
    for i, s in enumerate(names, 1):
        val = float(e_count + 1 - i)
        # Every eligible row has unique descending m2 across (20, 25, 30) -> exact score = (e_count + 1 - i)*100/e_count
        score = (e_count + 1 - i) * 100.0 / e_count if e_count else 0.0
        scored.append({
            'symbol': s, 'rank': i, 'eligible': True, 'score': score,
            'return': 0.10 + i / 100, 'slope': 0.01, 'drawdown': 0.1,
            'dollar_volume': 1e9, 'udv': udv_override.get(s, 1.5),
            'm2': {'20': val, '25': val, '30': val},
            'top100_days': 70, 'in_u70': True, 'trend_ok': True,
        })
    for s in non_u70_trend_ok:
        scored.append({
            'symbol': s, 'rank': None, 'eligible': False, 'score': 0.0,
            'return': 0.18, 'slope': 0.005, 'drawdown': 0.08,
            'dollar_volume': 1e8, 'udv': None, 'm2': None,
            'top100_days': 10, 'in_u70': False, 'trend_ok': True,
        })
    for i in range(down):
        in_u = (len(names) + i) < u
        scored.append({
            'symbol': f'D{i:03d}', 'rank': None, 'eligible': False, 'score': 0.0,
            'return': -0.1, 'slope': -0.01, 'drawdown': 0.35,
            'dollar_volume': 1e9, 'udv': None, 'm2': None,
            'top100_days': 70 if in_u else 0, 'in_u70': in_u, 'trend_ok': False,
        })
    scored.sort(key=lambda r: (-r['score'], r['symbol']))
    for rank, r in enumerate((r for r in scored if r['eligible']), 1):
        r['rank'] = rank
    if unavailable is None:
        unavailable = {f'U{i}': 'price_gap' for i in range(8)}
    trend_ok = sorted(
        [r['symbol'] for r in scored if r['trend_ok']]
        + [s for s, why in unavailable.items() if why == 'volume_missing']
    )
    price_date = (date.fromisoformat(as_of) - timedelta(days=1)).isoformat()
    board = {
        'days': 70, 'window': ['2026-07-30', price_date], 'scored': scored,
        'trend_ok': trend_ok, 'unavailable': dict(sorted(unavailable.items())),
        'unavailable_top100_days': {s: 0 for s in sorted(unavailable)}, 'adjustments': [],
    }
    universe = sorted([*(r['symbol'] for r in scored), *unavailable])
    bound_pool = sorted(set(names[:5] if pool_symbols is None else pool_symbols))
    if first_as_of is None:
        first_as_of = (date.fromisoformat(as_of) - timedelta(days=7 * (weeks - 1))).isoformat()
    payload = {
        'schema_version': 2, 'as_of': as_of, 'price_date': price_date, 'scoring': 'mom2',
        'universe': {'count': len(universe), 'symbols': universe},
        'boards': {'14w': board},
        'pool_binding': {
            'as_of': as_of, 'scheme_id': POOL_SCHEME_ID, 'scheme_hash': F1,
            'code_version': code_version, 'pool_symbols': bound_pool,
        },
        'chain': {'weeks': weeks, 'first_as_of': first_as_of},
        'selection': mb.select_week(board, bound_pool, held_prev or {}),
    }
    return payload


def _env_payload(as_of=WEEK, code_version=VERSION, pool_symbols=None):
    """A valid 20-member momentum board matching the `env` fixture's F2 board universe (S0000..S0019)."""
    global _ENV_MEMBERS
    if _ENV_MEMBERS is None:
        _ENV_MEMBERS = _env_pool_members()
    return _payload(symbols=[f'S{i:04d}' for i in range(19)], down=0, u=19, as_of=as_of,
                    unavailable={'S0019': 'price_gap'},
                    pool_symbols=_ENV_MEMBERS if pool_symbols is None else pool_symbols,
                    code_version=code_version)


def test_momentum_text_lists_the_dynamic_cut_udv_and_stars():
    payload = _payload(udv_override={'S01': None, 'S02': 1.45})
    text = d.momentum_text(payload, ['S02', 'S35'])
    lines = text.splitlines()
    assert lines[0] == '*动量2号榜单 2026-11-07*（价格截至 2026-11-06）'
    assert lines[1] == '主池 888 只 · 70日过半Top100 75 只'
    assert '*14周*（70 交易日）有效 880 · 不可用 8 · 上涨合格 40，前 15：' in text
    assert '\n#1 S01 100.0 +11% UDV 极强\n' in text
    assert '\n#2 S02 97.5 +12% UDV 1.45 ★\n' in text
    assert '\n#15 S15 65.0 +25% UDV 1.50\n' in text and 'S16' not in text
    assert 'S35' not in text
    assert text.rstrip().endswith('★ = 景气精选池成员') and len(text) <= 4096
    assert not _has_bare_underscore(text)
    plain = d.momentum_text(payload, None)
    assert '★' not in plain and '\n#2 S02 97.5 +12% UDV 1.45\n' in plain


def test_momentum_text_short_and_empty_boards():
    assert '上涨合格 3，前 2：' in d.momentum_text(_payload(n=3), [])
    assert '上涨合格 1，前 1：' in d.momentum_text(_payload(n=1), [])
    empty = d.momentum_text(_payload(n=0), [])
    assert '上涨合格 0：无' in empty and '70日过半Top100 75 只' in empty


def test_momentum_text_cut_follows_u70_when_it_is_the_smaller_side():
    text = d.momentum_text(_payload(u=40), [])
    assert '70日过半Top100 40 只' in text and '上涨合格 40，前 8：' in text
    assert '\n#8 S08 ' in text and 'S09' not in text


def test_u70_and_the_cut_count_an_unscorable_newcomer_in_the_daily_top():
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
    assert '\n#3 ' in text and '\n#4 ' not in text


def test_combo_text_cold_start_and_zero_bare_underscores():
    pool = ['S02', 'S15', 'S16', 'D001']
    payload = _payload(pool_symbols=pool, weeks=1)
    text = d.combo_text(payload, pool, None, code_version=VERSION)
    lines = text.splitlines()
    assert lines[0] == '*景气动量精选 2026-11-07*'
    assert '⚠️ *冷启动*：自 2026-11-07 重新起链，此前锁仓不续持' in text
    assert '*新进点火*（2）: S02 #2 +12% · S15 #15 +25%' in text
    assert '*锁仓续持*（0）: 无' in text
    assert '*本周退出*（0）: 无' in text
    assert 'S16' not in text and 'D001' not in text
    assert not _has_bare_underscore(text)


def test_combo_text_renders_new_locked_non_e70_and_all_three_exit_reasons():
    # Pool includes: 9 E70 top names (S01..S09), 2 held E70 (S16, S17), 1 non-U70 locked (LK01),
    # 1 volume_missing locked (VM01), 1 trend_broken (D001); plus DROPPED not in pool.
    # Total merged = 9 ign + 4 kept_pre (S16, S17, LK01, VM01) = 13 -> top 10 kept, so S17? Wait:
    # Let's craft exact 10 kept + 1 cap_evicted + 1 trend_broken + 1 dropped_from_pool:
    # 7 ign (S01..S07) + 4 kept_pre (S16, S17, LK01, VM01) = 11 -> cap keeps 7 ign + S16 + S17 + LK01 (10),
    # evicts VM01 as cap_evicted; and let's also keep LK01 (non-E70) in selected_picks!
    pool = ['S01', 'S02', 'S03', 'S04', 'S05', 'S06', 'S07', 'S16', 'S17', 'LK01', 'VM01', 'D001']
    held_prev = {'S16': 2, 'S17': 3, 'LK01': 4, 'VM01': 5, 'D001': 6, 'GONE': 7}
    payload = _payload(
        pool_symbols=pool, held_prev=held_prev, weeks=8,
        non_u70_trend_ok=('LK01',),
        unavailable={'VM01': 'volume_missing', 'U0': 'price_gap'},
    )
    text = d.combo_text(payload, pool, None, code_version=VERSION)
    assert '⚠️ *冷启动*' not in text
    assert '*新进点火*（7）:' in text
    assert '*锁仓续持*（3）:' in text
    assert 'S16（连3周 #16 +26%）' in text
    assert 'LK01（连5周 非前排 +18%）' in text
    assert '*本周退出*（3）:' in text
    assert 'D001（跌破14周趋势，原连6周）' in text
    assert 'GONE（掉出景气池，原连7周）' in text
    assert 'VM01（满10只优胜劣汰，原连5周）' in text
    assert '未评分（1）: VM01（缺成交额）' in text
    assert not _has_bare_underscore(text)


def test_combo_text_empty_and_untrusted_pool_and_binding_mismatch():
    payload = _payload(pool_symbols=['S16', 'S40'], weeks=1)
    text = d.combo_text(payload, ['S16', 'S40'], None, code_version=VERSION)
    assert '⚠️ *冷启动*：自 2026-11-07 重新起链，此前锁仓不续持' in text
    assert '*新进点火*（0）: 无' in text and '*锁仓续持*（0）: 无' in text
    degraded = d.combo_text(payload, None, 'prosperity_pool_stale')
    assert '池文件不可用（prosperity\\_pool\\_stale）' in degraded and '新进点火' not in degraded
    assert not _has_bare_underscore(degraded)
    with pytest.raises(ValueError, match='pool_binding'):
        d.combo_text(payload, ['S01'], None, code_version=VERSION)
    with pytest.raises(ValueError, match='pool_binding'):
        d.combo_text(payload, ['S16', 'S40'], None, code_version='other-v')


def test_combo_text_names_unscored_pool_members_in_chinese():
    payload = _payload(pool_symbols=['S02', 'SCCO'], unavailable={'SCCO': 'split_unresolved', 'U1': 'price_gap'})
    text = d.combo_text(payload, ['S02', 'SCCO'], None, code_version=VERSION)
    assert '未评分（1）: SCCO（拆股未决）' in text
    assert 'U1' not in text
    assert not _has_bare_underscore(text)


def test_combo_text_refuses_a_message_that_cannot_fit():
    names = [f'LONGNAME{i:04d}' for i in range(400)]
    payload = _payload(n=0, pool_symbols=names, unavailable={n: 'split_unresolved' for n in names})
    with pytest.raises(ValueError, match='message_too_long'):
        d.combo_text(payload, names, None, code_version=VERSION)


def test_deliver_sends_momentum_and_combo_last(env):
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent[-2:] == ('momentum_text', 'combo_text')
    assert run.scripts()[-1] == 'momentum_board.py'
    assert send.msgs[-2].startswith('*动量2号榜单 2026-10-03*') and send.msgs[-1].startswith('*景气动量精选 2026-10-03*')
    assert f'景气精选池 {len(env["members"])} 只' in send.msgs[-1] and '★ = 景气精选池成员' in send.msgs[-2]
    assert not _has_bare_underscore(send.msgs[-2]) and not _has_bare_underscore(send.msgs[-1])
    cmd, kw = next(c for c in run.calls if c[0][1].endswith('momentum_board.py'))
    assert cmd[cmd.index('--market-db') + 1] == str(env['market'])
    assert cmd[cmd.index('--prev') + 1] == str(env['dir'] / 'out' / '2026-09-26' / 'momentum-20260926.json')
    assert Path(cmd[cmd.index('--db') + 1]) != env['db'] and cmd[cmd.index('--as-of') + 1] == WEEK
    assert cmd[cmd.index('--code-version') + 1] == VERSION and kw['timeout'] == d.MOMENTUM_TIMEOUT_SECONDS
    items = d.read_ledger(env['dir'], WEEK)['items']
    assert items['momentum_text']['code_version'] == VERSION and set(items['combo_text']) == {'sent_at', 'code_version',
                                                                                              'scoring'}
    assert items['momentum_text']['scoring'] == items['combo_text']['scoring'] == 'mom2'
    assert deliver(env, FakeRun(), FakeSend()).status == 'already_delivered'


def test_deliver_wrong_f1_pool_fails_combo_without_recording_then_recovers(env):
    """Codex P1: wrong pool (criteria mismatch) fails combo_text without ledger write; fixing pool retries combo only."""
    good_pool_text = env['pool'].read_text(encoding='utf-8')
    bad_pool = json.loads(good_pool_text)
    bad_pool['criteria']['scheme_id'] = 'F1'                                # simulate leftover F1 pool
    env['pool'].write_text(json.dumps(bad_pool), encoding='utf-8')

    send1 = FakeSend()
    out1 = deliver(env, FakeRun(), send1)
    assert out1.status == 'failed' and 'prosperity_pool_criteria_mismatch' in out1.error
    assert 'momentum_text' in out1.sent and 'combo_text' not in out1.sent
    items1 = d.read_ledger(env['dir'], WEEK)['items']
    assert 'momentum_text' in items1 and 'combo_text' not in items1

    # Restore valid F2 pool -> rerun sends ONLY combo_text!
    env['pool'].write_text(good_pool_text, encoding='utf-8')
    run2, send2 = FakeRun(), FakeSend()
    out2 = deliver(env, run2, send2)
    assert out2.status == 'delivered' and out2.sent == ('combo_text',)
    assert not run2.calls and len(send2.msgs) == 1
    assert send2.msgs[0].startswith('*景气动量精选 2026-10-03*')


def test_deliver_pool_binding_mismatch_fails_combo_without_recording(env):
    class WrongPoolBinding(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                payload = _env_payload(as_of=WEEK, pool_symbols=['S0000'])  # differs from env['members']
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(payload), encoding='utf-8')
            return done
    send = FakeSend()
    out = deliver(env, WrongPoolBinding(), send)
    assert out.status == 'failed' and 'pool_binding' in out.error
    assert 'momentum_text' in out.sent and 'combo_text' not in out.sent
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']
    mom_msg = send.msgs[-1]
    assert mom_msg.startswith('*动量2号榜单 2026-10-03*')
    assert '★' not in mom_msg and '★ = 景气精选池成员' not in mom_msg


def test_momentum_cli_failure_keeps_other_items_and_retries(env):
    out = deliver(env, FakeRun(momentum_rc=6), FakeSend())
    assert out.status == 'failed' and 'momentum_board.py rc=6' in out.error
    assert 'web' in out.sent and 'momentum_text' not in out.sent and 'combo_text' not in out.sent
    run, send = FakeRun(), FakeSend()
    again = deliver(env, run, send)
    assert again.status == 'delivered' and again.sent == ('momentum_text', 'combo_text')
    assert run.scripts() == ['momentum_board.py'] and not send.docs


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
    assert out.status == 'failed' and out.sent[-2:] == ('momentum_text', 'combo_degraded')
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']
    assert '★' not in send.msgs[-2] and '池文件不可用（prosperity\\_pool\\_missing）' in send.msgs[-1]


@pytest.mark.parametrize('old', [None, 'v4', 'udv1'], ids=['no-scoring', 'v4', 'udv1'])
def test_momentum_items_of_another_scoring_are_resent_as_a_pair(env, old):
    """Upgrading scoring to mom2 keeps code_version; both M16 texts resend as a pair under mom2."""
    deliver(env, FakeRun(), FakeSend())
    ledger = d.read_ledger(env['dir'], WEEK)
    ledger['items']['momentum_text'] = {'sent_at': 'x', 'code_version': VERSION,
                                        **({'scoring': old} if old else {})}
    ledger['items']['combo_text'] = {'sent_at': 'x', 'code_version': VERSION,
                                     **({'scoring': old} if old else {})}
    d.write_ledger(env['dir'], ledger)
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send)
    assert out.status == 'delivered' and out.sent == ('momentum_text', 'combo_text')
    assert not run.calls and not send.docs and len(send.msgs) == 2
    items = d.read_ledger(env['dir'], WEEK)['items']
    assert items['momentum_text']['scoring'] == items['combo_text']['scoring'] == 'mom2'
    assert deliver(env, FakeRun(), FakeSend()).status == 'already_delivered'


def test_momentum_send_failure_does_not_block_combo(env):
    send = FakeSend(fail_on={4})
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'momentum_text' in out.error and out.sent[-1] == 'combo_text'
    assert deliver(env, FakeRun(), FakeSend()).sent == ('momentum_text',)


def test_momentum_cut_is_the_board_modules_rule():
    assert d.board_top_cut is mb.board_top_cut and not hasattr(d, 'MOMENTUM_TOP')
    assert d.MOMENTUM_SCORING == mb.SCORING == 'mom2'


def test_combo_send_failure_is_retried_alone(env):
    send = FakeSend(fail_on={5})
    out = deliver(env, FakeRun(), send)
    assert out.status == 'failed' and 'combo_text' in out.error and out.sent[-1] == 'momentum_text'
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']
    path = env['dir'] / 'out' / WEEK / 'momentum-20261003.json'
    frozen = path.read_bytes()
    run = FakeRun()
    assert deliver(env, run, FakeSend(), refresh_splits=True).sent == ('combo_text',)
    assert not run.calls and path.read_bytes() == frozen


@pytest.mark.parametrize('scoring', ['v4', 'udv1', None])
def test_payload_of_another_scoring_is_refused(env, scoring):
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
    lambda p: p['boards']['14w']['scored'][0].update(top100_days=0, in_u70=False),
    lambda p: p['boards']['14w']['scored'][0].update(slope=-0.1),
    lambda p: p['boards']['14w']['scored'][0].update(drawdown=0.50),
    lambda p: p['boards']['14w']['unavailable_top100_days'].pop('S0019'),
    lambda p: p['boards']['14w']['unavailable_top100_days'].update(ZZZ=0),
    lambda p: p['boards']['14w']['unavailable_top100_days'].update(S0019=71),
    lambda p: p['selection'].update(cut=99),
], ids=['eligible-out-of-u70', 'eligible-slope-negative', 'eligible-drawdown-50', 'top100-key-missing',
        'top100-key-extra', 'top100-above-window', 'selection-cut-tampered'])
def test_a_board_failing_the_shared_checks_is_never_sent(env, tamper):
    class Tampered(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                payload = _env_payload(as_of=WEEK)
                tamper(payload)
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(payload))
            return done
    out = deliver(env, Tampered(), FakeSend())
    assert out.status == 'failed' and 'momentum_payload_invalid' in out.error
    assert not {'momentum_text', 'combo_text'} & set(d.read_ledger(env['dir'], WEEK)['items'])


def test_payload_with_other_boards_is_refused(env):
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
    assert mb.WINDOWS == {d.MOMENTUM_WINDOW: 70} and d.MOMENTUM_LABEL == '14周'



@pytest.mark.parametrize('pool_problem', ['missing', 'stale'])
def test_degraded_combo_retries_with_frozen_board_after_pool_recovery(env, pool_problem):
    pool_bytes = env['pool'].read_bytes()
    if pool_problem == 'missing':
        env['pool'].unlink()
    else:
        stale = json.loads(pool_bytes)
        stale['generated_at'] = '2026-09-01T09:10:00Z'
        env['pool'].write_text(json.dumps(stale))
    first = deliver(env, FakeRun(), FakeSend())
    assert first.status == 'failed' and first.sent[-2:] == ('momentum_text', 'combo_degraded')
    assert f'pool_unavailable: prosperity_pool_{pool_problem}' in first.error
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']

    frozen = env['dir'] / 'out' / WEEK / 'momentum-20261003.json'
    before = frozen.read_bytes()
    env['pool'].write_bytes(pool_bytes)
    run, send = FakeRun(), FakeSend()
    again = deliver(env, run, send, now=NOW + timedelta(hours=4), refresh_splits=True)
    assert again.status == 'delivered' and again.sent == ('combo_text',)
    assert not run.calls and len(send.msgs) == 1 and frozen.read_bytes() == before
    assert 'combo_text' in d.read_ledger(env['dir'], WEEK)['items']


@pytest.mark.parametrize('complete', [False, True])
def test_chain_start_is_rejected_after_current_file_is_frozen(env, complete):
    run = FakeRun()
    first = deliver(env, run, FakeSend(fail_on=() if complete else (4, 5)),
                    chain_start=WEEK, refresh_splits=True)
    assert first.status == ('delivered' if complete else 'failed')
    cmd = run.calls[-1][0]
    assert cmd[cmd.index('--chain-start') + 1] == WEEK and '--prev' not in cmd
    path = env['dir'] / 'out' / WEEK / 'momentum-20261003.json'
    before = path.read_bytes()
    run, send = FakeRun(), FakeSend()
    retry = deliver(env, run, send, chain_start=WEEK)
    assert retry.status == 'failed' and 'chain_start_rejected' in retry.error
    assert not run.calls and not send.msgs and path.read_bytes() == before


@pytest.mark.parametrize('damage', ['missing', 'invalid'])
def test_receipts_prevent_regeneration_of_missing_or_invalid_frozen_state(env, damage):
    deliver(env, FakeRun(), FakeSend())
    path = env['dir'] / 'out' / WEEK / 'momentum-20261003.json'
    if damage == 'missing':
        path.unlink()
    else:
        path.write_text('{bad json')
    run, send = FakeRun(), FakeSend()
    retry = deliver(env, run, send)
    assert retry.status == 'failed' and 'momentum_frozen_file_missing' in retry.error
    assert not run.calls and not send.msgs
    explicit = deliver(env, run, send, chain_start=WEEK)
    assert explicit.status == 'failed' and 'chain_start_rejected' in explicit.error
    assert not run.calls and not send.msgs


def test_prune_keeps_the_last_momentum_file_when_newer_weeks_have_none(tmp_path):
    weeks = ['2026-09-12', '2026-09-19', '2026-09-26', WEEK]
    for week in weeks:
        (tmp_path / week).mkdir()
    for week in weeks[:2]:
        (tmp_path / week / f'momentum-{week.replace("-", "")}.json').touch()
    d._prune_outputs(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == weeks[1:]


@pytest.mark.parametrize('case', ['valid', 'failed', 'invalid_prev', 'missing_prev'])
def test_split_refresh_runs_only_for_valid_previous_state_before_momentum(env, case):
    prev = env['dir'] / 'out' / '2026-09-26' / 'momentum-20260926.json'
    prev.parent.mkdir(parents=True)
    if case == 'invalid_prev':
        prev.write_text('{}')
    elif case != 'missing_prev':
        prev.write_text(json.dumps(_payload(
            as_of='2026-09-26', code_version='OLD',
            pool_symbols=['S01', 'S02', 'S03'],
            unavailable={'X': 'split_suspect', 'Y': 'split_unresolved', 'Z': 'volume_missing'},
        )))

    class SplitRun(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('refresh_stock_splits.py') and case == 'failed':
                return subprocess.CompletedProcess(cmd, 1, '', 'split stderr')
            return done

    broken_chain = case in {'invalid_prev', 'missing_prev'}
    run, send = SplitRun(momentum_rc=6 if broken_chain else 0), FakeSend()
    outcome = deliver(env, run, send, refresh_splits=True)
    if broken_chain:
        assert outcome.status == 'failed' and 'momentum_board.py rc=6' in outcome.error
        assert not set(M16) & (set(outcome.sent) | d.read_ledger(env['dir'], WEEK)['items'].keys())
        assert not any(msg.startswith(('*动量2号榜单', '*景气动量精选')) for msg in send.msgs)
        assert run.scripts()[-1] == 'momentum_board.py' and 'refresh_stock_splits.py' not in run.scripts()
        assert not (env['dir'] / 'out' / WEEK / 'momentum-20261003.json').exists()
        return

    assert outcome.sent[-2:] == M16
    if case == 'failed':
        assert outcome.status == 'failed' and 'split_refresh' in outcome.error
    else:
        assert outcome.status == 'delivered'
    assert run.scripts()[-2:] == ['refresh_stock_splits.py', 'momentum_board.py']
    cmd, kw = run.calls[-2]
    assert cmd[cmd.index('--symbols') + 1] == 'S01,S02,S03,X,Y'
    assert cmd[cmd.index('--market-db') + 1] == str(env['market'])
    assert kw['timeout'] == 300


def test_split_targets_are_deduped_and_capped_with_held_first(capsys):
    payload = _payload(
        pool_symbols=['S01', 'S02', 'S03'],
        unavailable={f'X{i:02d}': 'split_suspect' for i in range(65)},
    )
    # The overlap exercises target construction independently of the board validator.
    payload['boards']['14w']['unavailable']['S01'] = 'split_unresolved'
    targets = d._split_targets(payload)
    assert targets == ['S01', 'S02', 'S03'] + [f'X{i:02d}' for i in range(47)]
    assert '50' in capsys.readouterr().err


def test_combo_text_calls_an_unavailable_exit_by_its_data_reason():
    pool = ['S01', 'S02', 'X']
    payload = _payload(pool_symbols=pool, held_prev={'X': 1}, weeks=2,
                       unavailable={'X': 'split_suspect'})
    text = d.combo_text(payload, pool, None)
    assert 'X（数据不可用·疑似拆股·非趋势破位，原连1周）' in text
    assert not _has_bare_underscore(text)


def test_reconciliation_failure_is_advisory_and_includes_previous_holdings(env, monkeypatch):
    calls = []
    def offline(symbols, market, *, as_of):
        calls.append(set(symbols))
        raise TimeoutError
    monkeypatch.setattr(d, "run_reconcile", offline)
    prior = d._momentum_file(env["dir"], "2026-09-26")
    prior.parent.mkdir(parents=True)
    prior.write_text(json.dumps({"selection": {"selected_picks": [{"symbol": "OUT"}]}}))
    run, send = FakeRun(), FakeSend()
    assert deliver(env, run, send).status == "delivered"
    assert calls == [set(env["members"]) | {"OUT"}]
    folder = env["dir"] / "out" / WEEK
    assert "--reconcile" in run.calls[0][0]
    assert (folder / f"review-{WEEK}.md").exists() and (folder / f"review-{WEEK}.json").exists()
    result = json.loads((folder / f"reconcile-{WEEK}.json").read_text())
    assert set(result) == calls[0] and all(r["status"] == "unverified" for r in result.values())
    assert "SEC待核" in send.msgs[0]


def test_red_flags_keep_summary_under_budget():
    checks = {f"X{i}": {"status": "mismatch"} for i in range(300)}
    text = d.pool_text(as_of=WEEK, previous_as_of=None, added=[], removed=[], members=300,
                       reason=None, current=list(checks), reconcile=checks,
                       stocks=[{"symbol": "X0", "flags": ["report_lag"]}])
    assert "SEC偏差 300" in text and "公告领先报表" in text and len(text) <= 1850


def test_review_write_failure_keeps_sec_mismatch_in_web_and_message(env, monkeypatch):
    symbol = env["members"][0]
    monkeypatch.setattr(d, "run_reconcile", lambda *a, **kw: {symbol: {"status": "mismatch"}})

    def broken(*args, **kwargs):
        raise OSError("review output unavailable")

    monkeypatch.setattr(d, "write_review", broken)
    run, send = FakeRun(), FakeSend()
    assert deliver(env, run, send).status == "delivered"
    cmd = run.calls[0][0]
    path = Path(cmd[cmd.index("--reconcile") + 1])
    assert json.loads(path.read_text())[symbol]["status"] == "mismatch"
    assert f"SEC偏差 · {symbol}" in send.msgs[0]


def test_skip_text_sends_web_and_health_baseline_only_and_is_idempotent(env):
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send, skip_text=True)
    assert out.status == 'delivered'
    assert out.sent == ('web', 'health_baseline')
    assert run.scripts() == ['prosperity_web.py', 'momentum_board.py']
    assert len(send.docs) == 1 and send.docs[0][0] == 'prosperity-web-20261003.html'
    assert len(send.msgs) == 1 and '体检报告基线' in send.msgs[0]
    assert (env['dir'] / 'out' / WEEK / f'reconcile-{WEEK}.json').is_file()
    assert (env['dir'] / 'out' / WEEK / 'momentum-20261003.json').is_file()
    ledger = d.read_ledger(env['dir'], WEEK)
    assert ledger['pool_members'] == env['members']
    assert ledger['items']['pool_text']['skipped'] is True
    assert ledger['items']['pool_text']['code_version'] == VERSION
    for key in M16:
        assert ledger['items'][key]['skipped'] is True
        assert ledger['items'][key]['code_version'] == VERSION
        assert ledger['items'][key]['scoring'] == d.MOMENTUM_SCORING
    rerun = deliver(env, FakeRun(), FakeSend(), skip_text=True)
    assert rerun.status == 'already_delivered' and rerun.sent == ()


def test_skip_text_still_sends_quarterly_health_report_without_texts(env):
    seed_previous(env, freeze_as_of='2026-06-30', members=env['members'][:1])
    run, send = FakeRun(), FakeSend()
    out = deliver(env, run, send, skip_text=True)
    assert out.status == 'delivered'
    assert out.sent == ('web', 'health')
    assert [doc[0] for doc in send.docs] == [
        'prosperity-web-20261003.html',
        f'prosperity-health-{POOL_SCHEME_ID}-20261003.html',
    ]
    assert send.msgs == []
    assert d.read_ledger(env['dir'], WEEK)['pool_members'] == env['members']


def test_skip_text_still_enforces_pool_binding_and_pool_mismatch_validation(env):
    class WrongPoolBinding(FakeRun):
        def __call__(self, cmd, **kw):
            done = super().__call__(cmd, **kw)
            if cmd[1].endswith('momentum_board.py'):
                payload = _env_payload(as_of=WEEK, pool_symbols=['S0000'])
                Path(cmd[cmd.index('--out') + 1]).write_text(json.dumps(payload), encoding='utf-8')
            return done

    send = FakeSend()
    out = deliver(env, WrongPoolBinding(), send, skip_text=True)
    assert out.status == 'failed' and 'pool_binding' in out.error
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']
    assert len(send.msgs) == 1 and '体检报告基线' in send.msgs[0]


def test_skip_text_wrong_f1_pool_still_fails_combo_and_pops_pool_members(env):
    bad_pool = json.loads(env['pool'].read_text(encoding='utf-8'))
    bad_pool['criteria']['scheme_id'] = 'F1'
    env['pool'].write_text(json.dumps(bad_pool), encoding='utf-8')
    d.write_ledger(env['dir'], {'as_of': WEEK, 'items': {}, 'pool_members': ['OLD']})

    send = FakeSend()
    out = deliver(env, FakeRun(), send, skip_text=True)
    assert out.status == 'failed' and 'prosperity_pool_criteria_mismatch' in out.error
    assert 'combo_text' not in out.sent and 'combo_degraded' not in out.sent
    ledger = d.read_ledger(env['dir'], WEEK)
    assert 'pool_members' not in ledger
    assert ledger['items']['pool_text']['skipped'] is True
    assert ledger['items']['momentum_text']['skipped'] is True
    assert 'combo_text' not in ledger['items']
    assert len(send.msgs) == 1 and '体检报告基线' in send.msgs[0]


def test_skip_text_unavailable_pool_still_fails_combo_without_sending(env):
    env['pool'].write_text('not-json', encoding='utf-8')
    send = FakeSend()
    out = deliver(env, FakeRun(), send, skip_text=True)
    assert out.status == 'failed' and 'pool_unavailable' in out.error
    assert 'combo_degraded' not in out.sent
    assert 'combo_text' not in d.read_ledger(env['dir'], WEEK)['items']
    assert len(send.msgs) == 1 and '体检报告基线' in send.msgs[0]


def test_prosperity_weekly_cli_skip_text_passthrough(tmp_path, monkeypatch):
    from scripts import prosperity_weekly as cli
    from src.data import prosperity_delivery as delivery_mod

    captured = []

    def fake_deliver(**kwargs):
        captured.append(kwargs)
        return delivery_mod.DeliveryOutcome('delivered', ('web',))

    monkeypatch.setattr(delivery_mod, 'deliver_week', fake_deliver)
    now_sat = datetime(2026, 10, 24, 1, 0, tzinfo=timezone.utc)
    common = [
        '--live',
        '--db', str(tmp_path / 'r.db'),
        '--market-db', str(tmp_path / 'm.db'),
        '--pool-path', str(tmp_path / 'pool.json'),
        '--delivery-dir', str(tmp_path / 'd'),
    ]
    args_default = cli.parse_args(common, lambda: now_sat)
    assert args_default.skip_text is False
    cli._deliver(args_default, lambda: now_sat)
    assert captured[-1]['skip_text'] is False

    args_skip = cli.parse_args([*common, '--skip-text'], lambda: now_sat)
    assert args_skip.skip_text is True
    cli._deliver(args_skip, lambda: now_sat)
    assert captured[-1]['skip_text'] is True
