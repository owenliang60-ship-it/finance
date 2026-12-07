"""Valuation CLI contract & optional skill SOP checks (no PyYAML)."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DOC = ROOT / "docs" / "skills" / "valuation" / "SKILL.md"


def test_valuation_schema_exposes_contract():
    """Executable SSOT replaces hand-duplicated ledger/exit-code tables in prose."""
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "valuation.py"), "--schema"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    schema = json.loads(res.stdout)
    assert schema["exit_codes"]["ok"] == 0
    assert schema["exit_codes"]["degraded"] == 10
    assert schema["exit_codes"]["blocked"] == 20
    assert schema["exit_codes"]["hard_failure"] == 1
    assert {"sources", "segments", "eps_facts", "drivers", "guidance", "cycles", "acks", "scenarios"} <= set(
        schema["sections"]
    )


def _parts():
    if not DOC.exists():
        pytest.skip("docs/skills/valuation/SKILL.md absent in minimal-docs configuration")
    text = DOC.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    assert m, "frontmatter block missing"
    return text, m.group(1), m.group(2)


def test_frontmatter():
    text, front, _ = _parts()
    assert text.startswith("---\n")
    assert re.search(r"^name:\s*valuation\s*$", front, re.M)
    desc = re.search(r'^description:\s*"(.*)"\s*$', front, re.M).group(1)
    assert len(desc) <= 1024 and "Use when" in desc
    assert re.search(r"^invocation:\s*user\s*$", front, re.M)
    assert re.search(r"^\s+- name:\s*symbol\s*$", front, re.M) and re.search(r"^\s+required:\s*true\s*$", front, re.M)


def test_repo_paths_exist():
    _, _, body = _parts()
    paths = set(re.findall(r"`((?:scripts|terminal|tests|docs)/[\w./-]+)`", body))
    assert "scripts/valuation.py" in paths
    for p in paths:
        if any(tok in p for tok in ("<", ">", "{", "}", "*")):
            continue
        assert (ROOT / p).exists(), p


def test_no_placeholders():
    text, _, _ = _parts()
    assert "TBD" not in text and "TODO" not in text
