"""TDD tests for the zero-shared-kernel independent verifier (`scripts/verify_owe35_single_bucket.py`)."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFIER_PATH = REPO_ROOT / "scripts" / "verify_owe35_single_bucket.py"

FORBIDDEN_IMPORT_PREFIXES = (
    "backtest.theme_crowding",
    "backtest.research",
    "src.data",
    "terminal.theme_baskets",
    "terminal.prosperity",
)


def _load_verifier_module():
    if not VERIFIER_PATH.is_file():
        pytest.fail(f"Verifier not found: {VERIFIER_PATH}")
    spec = importlib.util.spec_from_file_location("verify_owe35_single_bucket", VERIFIER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_verifier_ast_zero_shared_kernel() -> None:
    """AST guard: verifier MUST NOT import any shared calculation kernel or PriceBook."""
    assert VERIFIER_PATH.is_file(), f"Missing verifier script: {VERIFIER_PATH}"
    tree = ast.parse(VERIFIER_PATH.read_text(encoding="utf-8"), filename=str(VERIFIER_PATH))
    forbidden_hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for pref in FORBIDDEN_IMPORT_PREFIXES:
                    if alias.name == pref or alias.name.startswith(pref + "."):
                        forbidden_hits.append(alias.name)
                if "PriceBook" in alias.name:
                    forbidden_hits.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for pref in FORBIDDEN_IMPORT_PREFIXES:
                if mod == pref or mod.startswith(pref + "."):
                    forbidden_hits.append(mod)
            for alias in node.names:
                if alias.name == "PriceBook":
                    forbidden_hits.append(f"{mod}.{alias.name}")
    assert not forbidden_hits, f"Forbidden shared-kernel imports found: {forbidden_hits}"


def test_verifier_heterogeneous_primitives() -> None:
    mod = _load_verifier_module()

    # 1. Descending-sort prefix cap solver
    mc = np.array([1000.0, 200.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0, 20.0], dtype=float)
    w = mod.indep_project_capped_sort(mc, cap=0.12)
    assert abs(float(np.sum(w)) - 1.0) < 1e-12
    assert w[0] == pytest.approx(0.12, abs=1e-12)
    assert w[1] == pytest.approx(0.12, abs=1e-12)
    assert np.allclose(w[2:], 0.76 / 8.0, atol=1e-12)

    # 2. searchsorted rolling percentile
    arr = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 3.0], dtype=float)
    p = mod.indep_roll_pctile(arr, min_win=4, max_win=4)
    assert np.isnan(p[2])
    assert p[3] == pytest.approx(100.0, abs=1e-12)  # 4 > [1,2,3] -> 3/3*100
    assert p[5] == pytest.approx((0.0 + 0.5) / 3.0 * 100.0, abs=1e-12)  # 3 vs [3,4,5] -> 0.5/3*100

    # 3. RLE turning-point detector (born_lit + E5 k_out==2 + missing gap)
    states = ["", "CROWDED", "WARM", "", "CROWDED", "WARM", "CROWDED", "WARM", "NEUTRAL", "PULLBACK_HIGHVOL", "COLD"]
    tp = mod.indep_detect_turning_points_rle(states, first_signal_idx=1)
    assert tp["events"]["E3"] == [2]
    assert tp["events"]["E4"] == [4]
    assert tp["events"]["E5"] == [5]
    assert tp["extended"]["E5_ge2"] == [5, 7]
    assert tp["events"]["E6"] == [8]
    assert tp["events"]["E7"] == [9]
    assert tp["events"]["E8"] == [10]

    # 4. Interval-splitting strategy accounting (matches exact (S, C) compounding)
    ret = np.array([np.nan, 0.02, -0.01, 0.03, -0.02, 0.01, 0.02], dtype=float)
    on = np.array([np.nan, 0.005, -0.002, 0.01, -0.005, 0.002, 0.004], dtype=float)
    tw = np.array([1.0, 1.0, 0.5, 0.5, 1.0, 1.0, 1.0], dtype=float)
    em = np.array([False, True, True, True, True, True, True], dtype=bool)
    sim_open = mod.indep_simulate_interval_split(ret, on, tw, em, entry="t1open", cost_bps=10.0, cash_rate=0.04, init_w=1.0)
    sim_close = mod.indep_simulate_interval_split(ret, on, tw, em, entry="t1close", cost_bps=10.0, cash_rate=0.04, init_w=1.0)
    assert len(sim_open["eq_comp"]) == 7
    assert sim_open["n_trades"] == 2
    assert sim_close["n_trades"] == 2


def test_verifier_strict_json_rejects_nan_inf() -> None:
    mod = _load_verifier_module()
    with pytest.raises(ValueError):
        mod.loads_strict_json('{"a": NaN}')
    with pytest.raises(ValueError):
        mod.loads_strict_json('{"a": Infinity}')
    with pytest.raises(ValueError):
        mod.loads_strict_json('{"a": -Infinity}')
    assert mod.loads_strict_json('{"a": 1.25}') == {"a": 1.25}


def test_verifier_html_gate_checks() -> None:
    import hashlib
    mod = _load_verifier_module()
    body = '{"dates":["2024-01-02"],"baskets":{"B1":{"kpi_m":{"BH":{"ta":0.0}}}}}'
    esha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    good_html = f"""<!doctype html><html><head><style>body{{background:#FAF9F6;color:#1C1F24;}}</style></head>
    <body>
    <section id="sec-hero"><div class="card">大白话结论：二次退红减半，年化择时贡献 +2.50%</div></section>
    <section id="sec-explorer">交互复盘器</section>
    <section id="sec-appendix">附录 t=2.1 p=0.03 FDR q=0.04</section>
    <script id="owe35-data" data-result-sha256="abc123" data-explorer-sha256="{esha}" type="application/json">{body}</script>
    </body></html>"""
    errs = mod.check_html_constraints(good_html, expected_sha="abc123", expected_hero_strings=["+2.50%"])
    assert errs == []

    # External CDN must fail
    bad_cdn = good_html.replace("</head>", '<script src="https://cdn.example.com/a.js"></script></head>')
    assert mod.check_html_constraints(bad_cdn, expected_sha="abc123", expected_hero_strings=["+2.50%"])

    # Hero statistical jargon must fail (appendix jargon is allowed!)
    bad_jargon = good_html.replace("大白话结论", "FDR 校正后 p=0.01")
    assert mod.check_html_constraints(bad_jargon, expected_sha="abc123", expected_hero_strings=["+2.50%"])

    # Tampered hero number must fail
    bad_num = good_html.replace("+2.50%", "+9.99%", 1)
    assert mod.check_html_constraints(bad_num, expected_sha="abc123", expected_hero_strings=["+2.50%"])


def test_deep_verify_obj_strict_types_inf_and_html_explorer_sha() -> None:
    mod = _load_verifier_module()

    # deep_verify_obj rejects Inf, float-vs-int truncation, bool-vs-int, missing keys
    assert mod.deep_verify_obj({"a": 1, "b": 1.0, "c": True}, {"a": 1, "b": 1.0 + 1e-10, "c": True}) == []
    assert mod.deep_verify_obj({"a": 11.9}, {"a": 11})  # float vs int must fail!
    assert mod.deep_verify_obj({"a": True}, {"a": 1})   # bool vs int must fail!
    assert mod.deep_verify_obj({"a": float("inf")}, {"a": float("inf")})  # Inf must ALWAYS fail!
    assert mod.deep_verify_obj({"a": 1}, {"a": 1, "b": 2})  # missing key must fail!

    # _cmp_arr must reject +Inf even if both sides have Inf!
    errs_inf: list[str] = []
    mod._cmp_arr("x", np.array([1.0, np.inf]), np.array([1.0, np.inf]), errs_inf)
    assert errs_inf, "_cmp_arr must reject Inf!"

    # HTML gate must reject empty `{}` explorer payload and verify explorer sha256
    import hashlib
    import json
    exp_body = '{"dates":["2024-01-02"],"baskets":{"B1":{"kpi_m":{"BH":{"ta":0.0}}}}}'
    exp_sha = hashlib.sha256(exp_body.encode("utf-8")).hexdigest()
    good = (
        '<!doctype html><html><head><style>body{background:#FAF9F6;}</style></head>'
        '<body><section id="sec-hero">结论 +1.23%</section>'
        f'<script id="owe35-data" data-result-sha256="ab1234" data-explorer-sha256="{exp_sha}" type="application/json">{exp_body}</script>'
        '</body></html>'
    )
    assert mod.check_html_constraints(good, expected_sha="ab1234", expected_hero_strings=["+1.23%"]) == []
    bad_empty = good.replace(exp_body, "{}")
    assert mod.check_html_constraints(bad_empty, expected_sha="ab1234", expected_hero_strings=["+1.23%"])

    # HTML KPI cross-check must verify ALL 13 fields (not just `ta`) for BOTH kpi_m and kpi_z!
    full_kpi = {
        "ta": 1.25, "cagr": 12.34, "bh_cagr": 11.0, "shp": 0.95, "bh_shp": 0.85,
        "mdd": -15.2, "bh_mdd": -18.4, "tim": 75.5, "nt": 4, "rt": 2, "cu": 1, "fb": 1, "nm": 1,
    }
    exp_full = json.dumps({"dates": ["2024-01-02"], "baskets": {"B1": {"kpi_m": {"C_Y": full_kpi}, "kpi_z": {"C_Y": full_kpi}}}})
    exp_full_sha = hashlib.sha256(exp_full.encode("utf-8")).hexdigest()
    html_full = good.replace(exp_body, exp_full).replace(exp_sha, exp_full_sha)
    ref_map = {"B1": {"C_Y": dict(full_kpi)}}
    assert mod.check_html_constraints(html_full, expected_sha="ab1234", expected_hero_strings=["+1.23%"], indep_kpi_main=ref_map, indep_kpi_zero=ref_map) == []
    # Tamper `nt` in kpi_z -> MUST be caught!
    bad_z_kpi = dict(full_kpi, nt=99)
    exp_bad_z = json.dumps({"dates": ["2024-01-02"], "baskets": {"B1": {"kpi_m": {"C_Y": full_kpi}, "kpi_z": {"C_Y": bad_z_kpi}}}})
    exp_bad_z_sha = hashlib.sha256(exp_bad_z.encode("utf-8")).hexdigest()
    html_bad_z = good.replace(exp_body, exp_bad_z).replace(exp_sha, exp_bad_z_sha)
    assert mod.check_html_constraints(html_bad_z, expected_sha="ab1234", expected_hero_strings=["+1.23%"], indep_kpi_main=ref_map, indep_kpi_zero=ref_map)
