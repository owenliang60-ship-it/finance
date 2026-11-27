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


def test_verifier_catches_all_8_tamper_cases() -> None:
    full = make_synthetic_full(n_days=280, seed=77)
    res, data = run_backtest(full, code_version="abc1234", db_fingerprint={"size_bytes": 1, "mtime_ns": 2})
    html = render_backtest_html(res)
    r_bytes = serialize_json_bytes(res)
    d_bytes = serialize_json_bytes(data)

    # 1. Inject NaN
    bad_nan = r_bytes.decode("utf-8").replace('"data_sha256"', '"bad_nan": NaN, "data_sha256"', 1).encode("utf-8")
    rec1 = verify_payloads(bad_nan, d_bytes, html)
    assert not rec1["passed"] and any("non_finite" in f["check"] or "json" in f["check"] for f in rec1["failures"])

    # 2. Inject Infinity
    bad_inf = r_bytes.decode("utf-8").replace('"data_sha256"', '"bad_inf": Infinity, "data_sha256"', 1).encode("utf-8")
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
    bad_html = html.replace(f'"n_days": {res["meta"]["n_days"]}', f'"n_days": {res["meta"]["n_days"] + 1}', 1)
    rec8 = verify_payloads(r_bytes, d_bytes, bad_html)
    assert not rec8["passed"] and any("html" in f["check"] for f in rec8["failures"])


def test_verifier_builtin_self_test_flag() -> None:
    report = run_self_tests()
    assert report["passed"] is True
    assert len(report["cases"]) == 8
    assert all(c["caught"] for c in report["cases"])
    assert verify_main(["--self-test"]) == 0
