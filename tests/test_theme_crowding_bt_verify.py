"""Tests for Task 6: heterogeneous independent verifier & 8-case tamper self-test."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
from pathlib import Path

import pytest

from backtest.theme_crowding.bt_report import render_backtest_html
from backtest.theme_crowding.bt_run import run_backtest, serialize_json_bytes
from scripts.verify_theme_crowding_backtest import main as verify_main
from scripts.verify_theme_crowding_backtest import run_self_tests, verify_payloads
from tests.test_theme_crowding_bt_cli import make_synthetic_full


def test_verifier_source_is_strictly_isolated_from_bt_modules() -> None:
    src_path = Path(__file__).resolve().parent.parent / "scripts" / "verify_theme_crowding_backtest.py"
    src_text = src_path.read_text(encoding="utf-8")
    assert "backtest.theme_crowding.bt_" not in src_text

    tree = ast.parse(src_text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("backtest.theme_crowding")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("backtest.theme_crowding")


def test_verifier_passes_valid_synthetic_and_flags_no_db(tmp_path: Path) -> None:
    full = make_synthetic_full(n_days=280, seed=77)
    res, data = run_backtest(full, code_version="abc1234", db_fingerprint={"size_bytes": 1, "mtime_ns": 2})
    html = render_backtest_html(res)

    r_path = tmp_path / "res.json"
    d_path = tmp_path / "data.json"
    h_path = tmp_path / "rep.html"
    r_bytes = serialize_json_bytes(res)
    d_bytes = serialize_json_bytes(data)
    r_path.write_bytes(r_bytes)
    d_path.write_bytes(d_bytes)
    h_path.write_text(html, encoding="utf-8")

    receipt = verify_payloads(r_bytes, d_bytes, html, market_db=None)
    assert receipt["passed"] is True
    assert receipt["db_anchor"]["status"] == "UNVERIFIED_NO_DB"

    rc = verify_main(["--result", str(r_path), "--data", str(d_path), "--html", str(h_path)])
    assert rc == 0


def test_verifier_catches_all_10_tamper_cases() -> None:
    full = make_synthetic_full(n_days=240, seed=77)
    res, data = run_backtest(full, code_version="abc1234", db_fingerprint={"size_bytes": 1, "mtime_ns": 2})
    html = render_backtest_html(res)
    r_bytes = serialize_json_bytes(res)
    d_bytes = serialize_json_bytes(data)

    def _wrap_obj(o: dict) -> str:
        ej = json.dumps(o, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
        return f'<!DOCTYPE html><html><body><script id="bt-result-json" type="application/json">{ej}</script></body></html>'

    # 1. Inject NaN
    bad_nan = r_bytes.decode("utf-8").replace('"data_sha256"', '"bad_nan":NaN,"data_sha256"', 1).encode("utf-8")
    rec1 = verify_payloads(bad_nan, d_bytes, html)
    assert not rec1["passed"] and any("non_finite" in f["check"] or "json" in f["check"] for f in rec1["failures"])

    # 2. Inject Infinity
    bad_inf = r_bytes.decode("utf-8").replace('"data_sha256"', '"bad_inf":Infinity,"data_sha256"', 1).encode("utf-8")
    rec2 = verify_payloads(bad_inf, d_bytes, html)
    assert not rec2["passed"] and any("non_finite" in f["check"] or "json" in f["check"] for f in rec2["failures"])

    # 3. Perturb C1.beta +1e-5
    r3 = copy.deepcopy(res)
    r3["track1"]["confirmatory_tests"][0]["beta"] += 1e-5
    rec3 = verify_payloads(serialize_json_bytes(r3), d_bytes, render_backtest_html(r3))
    assert not rec3["passed"] and any("C1" in f["detail"] and "beta" in f["detail"] for f in rec3["failures"])

    # 4. Perturb C1.ci90_lo +1e-4
    r4 = copy.deepcopy(res)
    r4["track1"]["confirmatory_tests"][0]["ci90_lo"] += 1e-4
    rec4 = verify_payloads(serialize_json_bytes(r4), d_bytes, render_backtest_html(r4))
    assert not rec4["passed"] and any("C1" in f["detail"] and "ci90_lo" in f["detail"] for f in rec4["failures"])

    # 5. Perturb C1.p_bh +1e-4
    r5 = copy.deepcopy(res)
    r5["track1"]["confirmatory_tests"][0]["p_bh"] += 1e-4
    rec5 = verify_payloads(serialize_json_bytes(r5), d_bytes, render_backtest_html(r5))
    assert not rec5["passed"] and any("C1" in f["detail"] and "p_bh" in f["detail"] for f in rec5["failures"])

    # 6. Flip one state label in data.json (even re-hashing data_sha256 so math verification catches it!)
    d6 = copy.deepcopy(data)
    b_sox = d6["baskets"]["SOX"]
    flip_idx = b_sox["first_i"] + 5
    b_sox["states"][flip_idx] = "CROWDED" if b_sox["states"][flip_idx] != "CROWDED" else "COLD"
    d6_bytes = serialize_json_bytes(d6)
    r6 = copy.deepcopy(res)
    r6["meta"]["data_sha256"] = hashlib.sha256(d6_bytes).hexdigest()
    rec6 = verify_payloads(serialize_json_bytes(r6), d6_bytes, render_backtest_html(r6))
    assert not rec6["passed"] and len(rec6["failures"]) >= 1

    # 7. Delete a required key
    r7 = copy.deepcopy(res)
    del r7["verdicts"]["roles"]
    rec7 = verify_payloads(serialize_json_bytes(r7), d_bytes, html)
    assert not rec7["passed"] and any("schema" in f["check"] or "required" in f["check"] for f in rec7["failures"])

    # 8. Tamper one number in HTML embedded JSON
    n_days_val = res["meta"]["n_days"]
    bad_html = html.replace(f'"n_days":{n_days_val}', f'"n_days":{n_days_val + 1}', 1)
    if bad_html == html:
        bad_html = html.replace(f'"n_days": {n_days_val}', f'"n_days": {n_days_val + 1}', 1)
    rec8 = verify_payloads(r_bytes, d_bytes, bad_html)
    assert not rec8["passed"] and any("html" in f["check"] for f in rec8["failures"])

    # 9. Flip role verdict
    r9 = copy.deepcopy(res)
    hv = r9["verdicts"]["roles"]["hard_timing"]["verdict"]
    r9["verdicts"]["roles"]["hard_timing"]["verdict"] = "支持" if hv != "支持" else "反驳"
    rec9 = verify_payloads(serialize_json_bytes(r9), d_bytes, render_backtest_html(r9))
    assert not rec9["passed"] and any("role_verdict" in f["check"] for f in rec9["failures"])

    # 10. Perturb ablation V22.n_hyst_entries
    r10 = copy.deepcopy(res)
    r10["track3"]["ablation"]["V22"]["n_hyst_entries"] += 1
    rec10 = verify_payloads(serialize_json_bytes(r10), d_bytes, render_backtest_html(r10))
    assert not rec10["passed"] and any("ablation_entries" in f["check"] for f in rec10["failures"])

    # 11. String "NaN" in C1.beta (synced into HTML)
    r11 = copy.deepcopy(res)
    r11["track1"]["confirmatory_tests"][0]["beta"] = "NaN"
    rec11 = verify_payloads(serialize_json_bytes(r11), d_bytes, _wrap_obj(r11))
    assert not rec11["passed"]

    # 12. Boolean False in total_cost (synced into HTML)
    r12 = copy.deepcopy(res)
    r12["track2"]["composites"]["PIT_CORE_5"]["t1open"]["10"]["4.0%"]["BH"]["metrics"]["total_cost"] = False
    rec12 = verify_payloads(serialize_json_bytes(r12), d_bytes, _wrap_obj(r12))
    assert not rec12["passed"]

    # 13. Float overflow 1e999 in raw JSON
    bad_over = r_bytes.decode("utf-8").replace('"data_sha256"', '"overflow_v":1e999,"data_sha256"', 1).encode("utf-8")
    rec13 = verify_payloads(bad_over, d_bytes, html)
    assert not rec13["passed"]

    # 14. Tamper ALL_7 H=10 state_tables mean_excess (beyond PIT_CORE_5 H=20/60)
    r14 = copy.deepcopy(res)
    r14["track1"]["state_tables"]["ALL_7"]["10"][0]["mean_excess"] += 0.01
    rec14 = verify_payloads(serialize_json_bytes(r14), d_bytes, render_backtest_html(r14))
    assert not rec14["passed"]


def test_verifier_db_anchor_masks_split_suspect_and_uses_tiered_thresholds(tmp_path: Path) -> None:
    import sqlite3
    import numpy as np
    from datetime import date, timedelta
    from scripts.verify_theme_crowding_backtest import _verify_db_anchor

    n_days = 60
    cal = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(n_days)]
    rng = np.random.default_rng(11)
    spy_c = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.01, size=n_days))
    qqq_c = 200.0 * np.cumprod(1.0 + rng.normal(0.0008, 0.012, size=n_days))
    soxx_c = 300.0 * np.cumprod(1.0 + rng.normal(0.001, 0.015, size=n_days))
    # Inject unrecorded 3:1 split on SOXX at index 45 (PriceBook flags split_suspect)
    soxx_c[45:] /= 3.0

    db_path = tmp_path / "anchor.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE daily_price (symbol TEXT, date TEXT, open REAL, close REAL, volume REAL);
        CREATE TABLE fmp_stock_splits (symbol TEXT, date TEXT, numerator REAL, denominator REAL);
        CREATE TABLE historical_market_cap (symbol TEXT, date TEXT, market_cap REAL);
        """
    )
    rows = []
    mc_rows = []
    for i, d in enumerate(cal):
        for sym, c in (("SPY", spy_c[i]), ("QQQ", qqq_c[i]), ("SOXX", soxx_c[i])):
            o = c * (1.0 + 0.001)
            rows.append((sym, d, float(o), float(c), 1e6))
            mc_rows.append((sym, d, 1e11))
    conn.executemany("INSERT INTO daily_price VALUES (?,?,?,?,?)", rows)
    conn.executemany("INSERT INTO historical_market_cap VALUES (?,?,?)", mc_rows)
    conn.commit()
    conn.close()

    spy_ret = [None] + [float(spy_c[i] / spy_c[i - 1] - 1.0) for i in range(1, n_days)]
    spy_on = [None] + [float((spy_c[i] * 1.001) / spy_c[i - 1] - 1.0) for i in range(1, n_days)]
    qqq_ret = [None] + [float(qqq_c[i] / qqq_c[i - 1] - 1.0) for i in range(1, n_days)]
    sox_true = np.full(n_days, np.nan)
    for i in range(1, n_days):
        if i == 45:
            sox_true[i] = float(soxx_c[45] * 3.0 / soxx_c[44] - 1.0)
        else:
            sox_true[i] = float(soxx_c[i] / soxx_c[i - 1] - 1.0)
    # Give SOX ~0.93 correlation with SOXX (> 0.90 threshold, < 0.97)
    sox_ret_arr = 0.93 * sox_true + 0.37 * rng.normal(0.0, 0.015, size=n_days)
    sox_ret_arr[0] = np.nan

    data = {
        "calendar": cal,
        "spy_ret": spy_ret,
        "spy_on": spy_on,
        "baskets": {
            "QQQ": {"valid": [True] * n_days, "b_ret": qqq_ret},
            "SOX": {"valid": [True] * n_days, "b_ret": [None if np.isnan(x) else float(x) for x in sox_ret_arr]},
        },
    }
    fails: list = []
    anchor = _verify_db_anchor(db_path, data, fails)
    assert fails == []
    assert anchor["status"] == "VERIFIED"
    assert anchor["etf_correlations"]["QQQ_vs_QQQ"] > 0.97
    assert 0.90 < anchor["etf_correlations"]["SOX_vs_SOXX"] < 0.97


def test_verifier_builtin_self_test_flag() -> None:
    report = run_self_tests()
    assert report["passed"] is True
    assert len(report["cases"]) == 19
    assert all(c["caught"] for c in report["cases"])
    assert verify_main(["--self-test"]) == 0


def test_verifier_code_version_and_duplicate_c1_rejection() -> None:
    """R2-P1-2 & R2-P2-3: verifier rejects bad/all-zero/mismatched code_version and duplicate C1 rows."""
    full = make_synthetic_full(n_days=240, seed=77)
    res, data = run_backtest(full, code_version="abc1234", db_fingerprint={"size_bytes": 1, "mtime_ns": 2})
    html = render_backtest_html(res)
    r_bytes = serialize_json_bytes(res)
    d_bytes = serialize_json_bytes(data)

    ok_rec = verify_payloads(r_bytes, d_bytes, html, market_db=None, expected_code_version="abc1234")
    assert ok_rec["passed"] is True
    assert ok_rec.get("code_version") == "abc1234"

    bad_mismatch = verify_payloads(r_bytes, d_bytes, html, market_db=None, expected_code_version="def5678")
    assert not bad_mismatch["passed"]

    for bad_cv in ("unknown", "0000000", "00000000-dirty", "not_hex"):
        r_bad = copy.deepcopy(res)
        r_bad["meta"]["code_version"] = bad_cv
        rec_bad = verify_payloads(serialize_json_bytes(r_bad), d_bytes, render_backtest_html(r_bad))
        assert not rec_bad["passed"]

    # Duplicate C1 row inserted at index 0 (wrapped directly into HTML script tag)
    r_dup = copy.deepcopy(res)
    fake_c1 = copy.deepcopy(r_dup["track1"]["confirmatory_tests"][0])
    fake_c1["beta"] = -0.20
    fake_c1["verdict"] = "支持"
    r_dup["track1"]["confirmatory_tests"].insert(0, fake_c1)
    ej_dup = json.dumps(r_dup, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    html_dup = f'<!DOCTYPE html><html><body><script id="bt-result-json" type="application/json">{ej_dup}</script></body></html>'
    rec_dup = verify_payloads(serialize_json_bytes(r_dup), d_bytes, html_dup)
    assert not rec_dup["passed"]

    # Duplicate C1 ID at index 1 while keeping length 8 (must also be rejected!)
    r_dup8 = copy.deepcopy(res)
    r_dup8["track1"]["confirmatory_tests"][1]["id"] = "C1"
    rec_dup8 = verify_payloads(serialize_json_bytes(r_dup8), d_bytes, render_backtest_html(r_dup8))
    assert not rec_dup8["passed"]

    # R3-P2: ALL strategy_placebo numeric fields across ALL non-BH rules must be checked
    r_hl = copy.deepcopy(res)
    r_hl["track2"]["strategy_placebo"]["HALF_LAMP"]["delta_sharpe_sync"] = 5.0
    rec_hl = verify_payloads(serialize_json_bytes(r_hl), d_bytes, render_backtest_html(r_hl))
    assert not rec_hl["passed"] and any(f["check"] == "strategy_placebo" for f in rec_hl["failures"])

    r_er = copy.deepcopy(res)
    r_er["track2"]["strategy_placebo"]["EXIT_RED"]["p_calmar_hi_sync"] = 0.01
    rec_er = verify_payloads(serialize_json_bytes(r_er), d_bytes, render_backtest_html(r_er))
    assert not rec_er["passed"] and any(f["check"] == "strategy_placebo" for f in rec_er["failures"])


def test_verifier_rejects_constant_sox_and_one_day_spy_mask(tmp_path: Path) -> None:
    import sqlite3
    from datetime import date, timedelta
    import numpy as np
    from scripts.verify_theme_crowding_backtest import _verify_db_anchor

    n_days = 40
    cal = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(n_days)]
    rng = np.random.default_rng(33)
    spy_c = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.01, size=n_days))
    qqq_c = 200.0 * np.cumprod(1.0 + rng.normal(0.0008, 0.012, size=n_days))
    soxx_c = 300.0 * np.cumprod(1.0 + rng.normal(0.001, 0.015, size=n_days))

    db_path = tmp_path / "anchor_edge.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE daily_price (symbol TEXT, date TEXT, open REAL, close REAL, volume REAL);
        CREATE TABLE fmp_stock_splits (symbol TEXT, date TEXT, numerator REAL, denominator REAL);
        CREATE TABLE historical_market_cap (symbol TEXT, date TEXT, market_cap REAL);
        """
    )
    rows = []
    mc_rows = []
    for i, d in enumerate(cal):
        for sym, c in (("SPY", spy_c[i]), ("QQQ", qqq_c[i]), ("SOXX", soxx_c[i])):
            rows.append((sym, d, float(c), float(c), 1e6))
            mc_rows.append((sym, d, 1e11))
    conn.executemany("INSERT INTO daily_price VALUES (?,?,?,?,?)", rows)
    conn.executemany("INSERT INTO historical_market_cap VALUES (?,?,?)", mc_rows)
    conn.commit()
    conn.close()

    # 1. Constant SOX -> std == 0 -> NaN corr MUST fail!
    spy_ret = [None] + [float(spy_c[i] / spy_c[i - 1] - 1.0) for i in range(1, n_days)]
    spy_on = [None] + [0.0 for _ in range(1, n_days)]
    qqq_ret = [None] + [float(qqq_c[i] / qqq_c[i - 1] - 1.0) for i in range(1, n_days)]
    data_const_sox = {
        "calendar": cal,
        "spy_ret": spy_ret,
        "spy_on": spy_on,
        "baskets": {
            "QQQ": {"valid": [True] * n_days, "b_ret": qqq_ret},
            "SOX": {"valid": [True] * n_days, "b_ret": [None] + [0.001] * (n_days - 1)},
        },
    }
    fails_const: list = []
    anchor_const = _verify_db_anchor(db_path, data_const_sox, fails_const)
    assert anchor_const["status"] == "FAIL"
    assert any(f["check"] == "db_etf_corr" for f in fails_const)

    # 2. Only 1 non-null SPY day (remaining None) MUST fail mask parity/coverage check!
    bad_spy_ret = [None] * n_days
    bad_spy_ret[1] = spy_ret[1]
    data_1day_spy = {
        "calendar": cal,
        "spy_ret": bad_spy_ret,
        "spy_on": [None] * n_days,
        "baskets": {
            "QQQ": {"valid": [True] * n_days, "b_ret": qqq_ret},
            "SOX": {"valid": [True] * n_days, "b_ret": [None] + [float(soxx_c[i] / soxx_c[i - 1] - 1.0) for i in range(1, n_days)]},
        },
    }
    fails_1d: list = []
    anchor_1d = _verify_db_anchor(db_path, data_1day_spy, fails_1d)
    assert anchor_1d["status"] == "FAIL"
    assert any("spy" in f["check"] for f in fails_1d)

