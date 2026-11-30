"""TDD tests for OWE-35 single-bucket paper-light HTML report (`sb_report.py`)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

from backtest.theme_crowding.sb_report import render_single_bucket_html

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFIER_PATH = REPO_ROOT / "scripts" / "verify_owe35_single_bucket.py"
ARTIFACTS_DIR = REPO_ROOT / "backtest" / "new" / "owe35_single_bucket_20261130"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_owe35_single_bucket", VERIFIER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_render_html_constraints_and_sections_on_live_artifacts() -> None:
    res_path = ARTIFACTS_DIR / "result.json"
    npz_path = ARTIFACTS_DIR / "export.npz"
    if not res_path.is_file() or not npz_path.is_file():
        pytest.skip("Live artifacts not yet generated")

    res_raw = res_path.read_text(encoding="utf-8")
    res_sha = hashlib.sha256(res_raw.encode("utf-8")).hexdigest()
    res = json.loads(res_raw)

    html = render_single_bucket_html(res, npz_path, result_json_sha256=res_sha)
    assert len(html.encode("utf-8")) <= 8 * 1024 * 1024

    ver = _load_verifier()
    exp_hero = ver._extract_expected_hero_strings(res)
    errs = ver.check_html_constraints(html, expected_sha=res_sha, expected_hero_strings=exp_hero)
    assert errs == [], f"HTML constraint failures: {errs}"

    # Verify all required sections exist
    for sec_id in (
        "sec-hero",
        "sec-setup",
        "sec-findings",
        "sec-explorer",
        "sec-turning-points",
        "sec-sell-grid",
        "sec-reentry",
        "sec-left-add",
        "sec-hyst",
        "sec-oos-loo",
        "sec-reference",
        "sec-limits",
        "sec-appendix",
    ):
        assert f'id="{sec_id}"' in html, f"Missing section #{sec_id}"

    # Verify all 38 buckets present in explorer dropdown
    for grp in ("MAIN_20", "NARROW_11", "SEMI_5", "PIT_ANCHORS"):
        for bid in res["pool"]["groups"][grp]:
            assert f'value="{bid}"' in html, f"Missing bucket {bid} in explorer selector"

    # Verify hysteresis toggle present
    assert "0.5 分防抖回差" in html and "零回差" in html
    # Verify transparent disclosure notes
    assert "backfill_approximate" in html
    assert "不含现金分红" in html
    # Verify reference disclaimer
    assert "不计入主池统计" in html


def test_cli_guard_and_code_version() -> None:
    import importlib.util

    cli_path = REPO_ROOT / "scripts" / "owe35_single_bucket.py"
    spec = importlib.util.spec_from_file_location("owe35_single_bucket_cli", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._guard_env(REPO_ROOT / "data" / "market.db") == "4c9da30bd5001102"


def test_report_plain_language_hero_and_shared_scale() -> None:
    res_path = ARTIFACTS_DIR / "result.json"
    npz_path = ARTIFACTS_DIR / "export.npz"
    if not res_path.is_file() or not npz_path.is_file():
        pytest.skip("Live artifacts not yet generated")
    res_raw = res_path.read_text(encoding="utf-8")
    res_sha = hashlib.sha256(res_raw.encode("utf-8")).hexdigest()
    res = json.loads(res_raw)
    html = render_single_bucket_html(res, npz_path, result_json_sha256=res_sha)

    # Hero & findings must contain ZERO raw engineering strategy/event codes
    hero_m = re.search(r'<section id="sec-hero">.*?</section>', html, flags=re.DOTALL)
    find_m = re.search(r'<section id="sec-findings">.*?</section>', html, flags=re.DOTALL)
    assert hero_m and find_m
    top_txt = re.sub(r"<[^>]+>", " ", hero_m.group(0) + find_m.group(0))
    for code in ("S2_R_LOW", "S4_R_HV", "S4_R_COLD", "S4_R_F20", "R_HV", "R_COLD", "C_Y", "X1", "E7", "E8"):
        assert not re.search(rf"\b{code}\b", top_txt), f"Raw code {code} leaked into hero/findings!"

    # No left accent thick border on hero-headline
    assert "border-left: 4px" not in html
    # Dual SHA256 attributes on owe35-data
    assert 'data-result-sha256="' in html and 'data-explorer-sha256="' in html
    # Shared Y-axis scale across all 8 turning-point small multiples & 138px clearance height
    scales = re.findall(r'data-tp-scale="([0-9.]+)"', html)
    assert len(scales) == 8 and len(set(scales)) == 1
    assert 'viewBox="0 0 210 138"' in html
    assert 'y="132"' in html
    # Explorer SVG layout fixes: right padding >= 28px, staggered right-side 8.5/7.5 labels, and end-anchored last X tick
    assert "pR = 30" in html
    assert 'text-anchor="start"' in html and 'text-anchor="end"' in html
    # Hero card 1 distinguishes low-exposure vs fresh-trim execution counts
    assert "处于减仓低敞口" in hero_m.group(0) and "新触发减仓成交" in hero_m.group(0)
