"""Weekly fundamentals wrapper runs fundamental refresh -> quality repair (Premium retired in OWE-53)."""
import os
from pathlib import Path
import subprocess
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'run_weekly_fundamentals.sh'


def make_stub(path, body):
    path.write_text('#!/bin/sh\n' + body + '\n')
    path.chmod(0o755)


@pytest.mark.parametrize('update_rc,quality_rc,expected_rc,steps', [
    (0, 0, 0, ['fundamental', 'quality']),
    (7, 0, 7, ['fundamental']),
    (0, 1, 1, ['fundamental', 'quality']),
    (0, 75, 75, ['fundamental', 'quality']),
    (0, 2, 2, ['fundamental', 'quality']),
])
def test_weekly_wrapper_exposes_quality_state_and_skips_retired_premium(
    tmp_path, update_rc, quality_rc, expected_rc, steps
):
    trace = tmp_path / 'trace'
    update = tmp_path / 'update'
    python = tmp_path / 'python'
    report = tmp_path / 'report.json'
    make_stub(update, 'echo "fundamental $*" >> "$TRACE"; exit ' + str(update_rc))
    make_stub(python, '''name=$(basename "$1"); shift
if [ "$name" = check.py ]; then
  echo "quality $*" >> "$TRACE"
  exit ''' + str(quality_rc) + '''
fi
echo "unexpected $name $*" >> "$TRACE"
exit 99''')
    env = dict(
        os.environ,
        TRACE=str(trace),
        FINANCE_PROJECT_DIR=str(tmp_path),
        FINANCE_RUN_UPDATE_DATA=str(update),
        FINANCE_PYTHON=str(python),
        FINANCE_QUALITY_CHECKER=str(tmp_path / 'check.py'),
        FINANCE_QUALITY_REPORT=str(report),
    )
    started = time.time()
    result = subprocess.run([str(SCRIPT)], env=env, text=True, capture_output=True)
    assert result.returncode == expected_rc
    lines = trace.read_text().splitlines()
    assert [line.split()[0] for line in lines] == steps
    fundamental_args = lines[0].split()
    assert "--fundamental" in fundamental_args
    assert "--scope=overlay" in fundamental_args
    if 'quality' in steps:
        args = lines[1].split()
        assert args[:8] == [
            'quality', '--repair', '--no-lock', '--max-targets', '1000',
            '--call-interval', '1', '--deadline-epoch',
        ]
        assert abs(int(args[8]) - (started + 125 * 60)) <= 5
        assert args[9:] == ['--report', str(report)]
    if quality_rc == 1 and update_rc == 0:
        assert 'quality unresolved' in result.stdout
