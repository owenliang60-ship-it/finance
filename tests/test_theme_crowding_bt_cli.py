"""Tests for Task 4 (bt_run) and Task 5 (bt_report & CLI)."""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from backtest.theme_crowding import ema_joint_valid, run_hysteresis_states
from backtest.theme_crowding.bt_report import render_backtest_html
from backtest.theme_crowding.bt_run import (
    POOLS,
    build_ablation_scores,
    judge_confirmatory_test,
    run_backtest,
    serialize_json_bytes,
)
from scripts.theme_crowding_backtest import main as bt_cli_main


def _trading_dates(n: int, start: date = date(2023, 6, 1)) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def make_synthetic_full(n_days: int = 380, seed: int = 2026) -> dict:
    """Create a realistic synthetic 7-basket `full` dict with all 6 states and multiple episodes."""
    rng = np.random.default_rng(seed)
    cal = _trading_dates(n_days)
    spy_ret = rng.normal(0.0004, 0.007, size=n_days)
    spy_ret[0] = np.nan
    spy_on = 0.3 * spy_ret + rng.normal(0.0, 0.002, size=n_days)
    spy_on[0] = np.nan
    spy_nav = np.ones(n_days, dtype=float)
    for i in range(1, n_days):
        spy_nav[i] = spy_nav[i - 1] * (1.0 + spy_ret[i])

    all_codes = POOLS["ALL_7"]
    baskets: dict[str, dict] = {}
    for b_idx, code in enumerate(all_codes):
        first_i = 15 if code != "SEMI_EQUIP" else 75
        valid = np.zeros(n_days, dtype=bool)
        valid[first_i:] = True

        # Generate synthetic sub_raw series covering [0, 10] cleanly across regimes
        t_grid = np.linspace(0.0, 14.0, n_days)
        phase = 0.4 * b_idx
        s_mom_raw = np.clip(5.0 + 4.5 * np.sin(t_grid + phase), 0.2, 9.8)
        s_exvol_ug = np.clip(5.0 + 4.0 * np.cos(1.3 * t_grid + phase), 0.2, 9.8)
        dd_gate = np.where(np.sin(t_grid + phase) < -0.55, 0.4, 1.0)
        dd60 = np.where(dd_gate < 1.0, 0.14, 0.02)
        dd60[first_i + 40 : first_i + 55] = 0.22
        dd_gate[first_i + 40 : first_i + 55] = 0.0
        s_exvol_raw = s_exvol_ug * dd_gate
        s_dvshare_raw = np.clip(5.0 + 4.6 * np.sin(1.1 * t_grid + phase + 0.3), 0.2, 9.8)
        s_turn_raw = np.clip(5.0 + 4.6 * np.sin(1.1 * t_grid + phase + 0.4), 0.2, 9.8)
        # Ensure explicit PULLBACK_HIGHVOL & COLD spots in low-score zone
        s_dvshare_raw[first_i + 40 : first_i + 55] = 8.6
        s_turn_raw[first_i + 40 : first_i + 55] = 8.8
        s_mom_raw[first_i + 40 : first_i + 55] = 1.5
        s_dvshare_raw[first_i + 90 : first_i + 105] = 2.0
        s_turn_raw[first_i + 90 : first_i + 105] = 2.0
        s_mom_raw[first_i + 90 : first_i + 105] = 2.5

        s_val_raw = np.clip(5.0 + 4.5 * np.sin(0.9 * t_grid + phase), 0.2, 9.8)
        s_val500 = np.clip(s_val_raw + 0.4 * np.cos(t_grid), 0.2, 9.8)
        s_val_raw[first_i + 40 : first_i + 55] = 2.0
        s_val_raw[first_i + 90 : first_i + 105] = 3.0

        for arr in (s_mom_raw, s_exvol_raw, s_exvol_ug, s_dvshare_raw, s_turn_raw, s_val_raw, s_val500):
            arr[:first_i] = np.nan

        crowd_raw = (
            0.5 * (s_mom_raw + s_exvol_raw)
            + 0.5 * (s_dvshare_raw + s_turn_raw)
            + s_val_raw
        ) / 3.0
        s_mom = ema_joint_valid(s_mom_raw, valid, 3)
        s_exvol = ema_joint_valid(s_exvol_raw, valid, 3)
        s_dvshare = ema_joint_valid(s_dvshare_raw, valid, 3)
        s_turn = ema_joint_valid(s_turn_raw, valid, 3)
        s_val = ema_joint_valid(s_val_raw, valid, 3)
        d_ret = 0.5 * (s_mom + s_exvol)
        d_vol = 0.5 * (s_dvshare + s_turn)
        d_val = s_val
        crowd = (d_ret + d_vol + d_val) / 3.0
        crowd_v1 = np.clip(crowd_raw + 0.3 * np.sin(2.0 * t_grid), 0.0, 10.0)
        crowd_v1[: first_i + 15] = np.nan

        state_codes, state_labels, hyst_entries = run_hysteresis_states(crowd, dd_gate, d_vol, first_i)

        # Returns slightly lower after crowded spikes so signal tests have realistic dynamics
        b_ret = spy_ret + rng.normal(0.0002, 0.011, size=n_days)
        for i in range(first_i + 1, n_days):
            if state_codes[i - 1] in {"WARM", "CROWDED"}:
                b_ret[i] -= 0.0015
        b_ret[0] = np.nan
        b_on = 0.35 * b_ret + rng.normal(0.0, 0.003, size=n_days)
        b_on[0] = np.nan
        b_nav = np.ones(n_days, dtype=float)
        for i in range(1, n_days):
            b_nav[i] = b_nav[i - 1] * (1.0 + b_ret[i])

        baskets[code] = {
            "id": code,
            "name": f"Basket {code}",
            "kind": "official_etf" if code in {"SOX", "QQQ", "IGV", "XLF"} else "curated_core",
            "has_pre2026_pit_holdings": code not in {"IGV", "XLF"},
            "weekly_pit_start": "2026-07-13" if code in {"SOX", "QQQ", "IGV", "XLF"} else None,
            "first_disclosure_date": cal[0],
            "first_i": first_i,
            "last_i": n_days - 1,
            "valid": valid,
            "b_ret": b_ret,
            "b_on": b_on,
            "b_nav": b_nav,
            "crowd": crowd,
            "crowd_raw": crowd_raw,
            "crowd_v1": crowd_v1,
            "d_ret": d_ret,
            "d_vol": d_vol,
            "d_val": d_val,
            "dd60": dd60,
            "dd_gate": dd_gate,
            "states": state_codes,
            "state_labels": state_labels,
            "hyst_entries": hyst_entries,
            "sub_raw": {
                "mom": s_mom_raw,
                "exvol": s_exvol_raw,
                "exvol_ug": s_exvol_ug,
                "dvshare": s_dvshare_raw,
                "turn": s_turn_raw,
                "val": s_val_raw,
                "val500": s_val500,
            },
            "sub_ema": {
                "mom": s_mom,
                "exvol": s_exvol,
                "dvshare": s_dvshare,
                "turn": s_turn,
                "val": s_val,
            },
        }

    return {
        "version": "v2.2_codex_audited",
        "strict_pit_disclosures": True,
        "as_of": cal[-1],
        "calendar_start": cal[0],
        "calendar": cal,
        "n_days": n_days,
        "spy_ret": spy_ret,
        "spy_on": spy_on,
        "spy_nav": spy_nav,
        "hygiene": {
            "sanitized_mcap_anomalies": 3,
            "n_suspect_price_dates": 1,
            "n_bad_open_rows": 1,
            "n_partial_open_deferred_days": 0,
            "n_partial_close_carry_days": 0,
        },
        "baskets": baskets,
    }


def test_judge_confirmatory_test_three_states() -> None:
    # 1. 支持: significant negative beta, placebo significant, >=4/5 same sign
    t_sup = {
        "beta": -0.05,
        "p_bh": 0.03,
        "p_placebo_2s": 0.04,
        "ci90_lo": -0.08,
        "ci90_hi": -0.02,
        "delta_neg": 0.015,
        "n_comp": 5,
        "n_same_sign": 4,
    }
    assert judge_confirmatory_test(t_sup, expected_dir="neg") == "支持"

    # 2a. 反驳 (narrow CI inside [-delta_neg, +delta_neg])
    t_ref_narrow = {
        "beta": -0.002,
        "p_bh": 0.70,
        "p_placebo_2s": 0.65,
        "ci90_lo": -0.012,
        "ci90_hi": 0.010,
        "delta_neg": 0.015,
        "n_comp": 5,
        "n_same_sign": 3,
    }
    assert judge_confirmatory_test(t_ref_narrow, expected_dir="neg") == "反驳"

    # 2b. 反驳 (wrong direction significant for directional C1..C4)
    t_ref_opp = {
        "beta": 0.06,
        "p_bh": 0.02,
        "p_placebo_2s": 0.03,
        "ci90_lo": 0.02,
        "ci90_hi": 0.10,
        "delta_neg": 0.015,
        "n_comp": 5,
        "n_same_sign": 5,
    }
    assert judge_confirmatory_test(t_ref_opp, expected_dir="neg") == "反驳"

    # 3. 证据不足 (wide CI crossing delta_neg and insignificant)
    t_inc = {
        "beta": -0.01,
        "p_bh": 0.45,
        "p_placebo_2s": 0.40,
        "ci90_lo": -0.04,
        "ci90_hi": 0.02,
        "delta_neg": 0.015,
        "n_comp": 5,
        "n_same_sign": 3,
    }
    assert judge_confirmatory_test(t_inc, expected_dir="two_sided") == "证据不足"

    # P2-8: narrow CI / wrong-direction refutation MUST work even when p_placebo_2s is None!
    t_ref_no_pl = {**t_ref_narrow, "p_placebo_2s": None}
    assert judge_confirmatory_test(t_ref_no_pl, expected_dir="neg") == "反驳"
    t_opp_no_pl = {**t_ref_opp, "p_placebo_2s": None}
    assert judge_confirmatory_test(t_opp_no_pl, expected_dir="neg") == "反驳"
    # Missing beta or p_bh -> 证据不足
    assert judge_confirmatory_test({**t_sup, "beta": None}, expected_dir="neg") == "证据不足"
    assert judge_confirmatory_test({**t_sup, "p_bh": None}, expected_dir="neg") == "证据不足"


def test_run_backtest_requires_strict_pit_and_valid_disclosures() -> None:
    import copy

    full = make_synthetic_full(n_days=280, seed=101)
    bad1 = copy.deepcopy(full)
    bad1["strict_pit_disclosures"] = False
    with pytest.raises(ValueError, match="strict_pit_disclosures"):
        run_backtest(bad1)

    bad2 = copy.deepcopy(full)
    bad2["baskets"]["SOX"]["first_disclosure_date"] = "2099-01-01"
    with pytest.raises(ValueError, match="disclosure"):
        run_backtest(bad2)


def test_run_backtest_synthetic_invariants_and_determinism() -> None:
    full = make_synthetic_full(n_days=380, seed=2026)

    # Check ablation V22 == crowd and NO_EMA == crowd_raw (< 1e-11)
    for code in POOLS["PIT_CORE_5"]:
        bf = full["baskets"][code]
        ab = build_ablation_scores(bf)
        v = bf["valid"]
        assert np.nanmax(np.abs(ab["V22"][v] - bf["crowd"][v])) < 1e-11
        assert np.nanmax(np.abs(ab["NO_EMA"][v] - bf["crowd_raw"][v])) < 1e-11

    res1, data1 = run_backtest(full, code_version="deadbeef", db_fingerprint={"size_bytes": 123, "mtime_ns": 456})
    res2, data2 = run_backtest(full, code_version="deadbeef", db_fingerprint={"size_bytes": 123, "mtime_ns": 456})

    b_res1 = serialize_json_bytes(res1)
    b_res2 = serialize_json_bytes(res2)
    b_data1 = serialize_json_bytes(data1)
    b_data2 = serialize_json_bytes(data2)

    assert b_res1 == b_res2
    assert b_data1 == b_data2
    assert b"\n  " not in b_res1
    # Must round-trip cleanly with allow_nan=False
    json.loads(b_res1.decode("utf-8"))
    json.loads(b_data1.decode("utf-8"))

    # Six-state sum == four-bucket sum == valid days for every basket
    for code, st_row in res1["panorama"]["state_counts"].items():
        six_sum = sum(st_row["six_states"].values())
        four_sum = sum(st_row["four_buckets"].values())
        assert six_sum == st_row["n_valid_days"]
        assert four_sum == st_row["n_valid_days"]

    # All 8 confirmatory tests present with valid verdicts & MDE80
    c_tests = {item["id"]: item for item in res1["track1"]["confirmatory_tests"]}
    assert set(c_tests.keys()) == {f"C{k}" for k in range(1, 9)}
    for tid, item in c_tests.items():
        assert item["verdict"] in {"支持", "反驳", "证据不足"}
        assert item["mde80"] is not None

    # All 4 role verdicts present
    assert set(res1["verdicts"]["roles"].keys()) == {"thermometer", "low_split", "hard_timing", "partial_harvest"}
    for rv in res1["verdicts"]["roles"].values():
        assert rv["verdict"] in {"支持", "反驳", "证据不足"}

    # All 8 ablation variants + common window alignment + 2 threshold perturbations present
    assert set(res1["track3"]["ablation"].keys()) == {"V22", "NO_EMA", "NO_GATE", "VAL500", "V1", "D_RET", "D_VOL", "D_VAL"}
    n_ab_days = {v["exit_lamp"]["n_days"] for v in res1["track3"]["ablation"].values()}
    assert len(n_ab_days) == 1
    assert res1["track3"]["ablation_common_start"]["SOX"]["idx"] == full["baskets"]["SOX"]["first_i"] + 15
    assert set(res1["track3"]["perturbations"]["hot_thresholds"].keys()) == {"minus_05", "baseline", "plus_05"}
    assert set(res1["track3"]["perturbations"]["low_vol_split"].keys()) == {"tight_05", "baseline", "wide_05"}


def _strip_tags_and_scripts(html: str) -> str:
    import re

    no_scripts = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    no_styles = re.sub(r"<style\b[^>]*>.*?</style>", " ", no_scripts, flags=re.DOTALL | re.IGNORECASE)
    return re.sub(r"<[^>]+>", " ", no_styles)


def test_render_backtest_html_constraints_xss_and_node_check(tmp_path: Path) -> None:
    import re
    import shutil
    import subprocess

    full = make_synthetic_full(n_days=380, seed=2026)
    # Inject malicious </script> inside a basket name to verify safe JSON escaping
    full["baskets"]["SOX"]["name"] = "Malicious </script><script>alert(1)</script> SOX"
    res, _ = run_backtest(full, code_version="testsha", db_fingerprint={"size_bytes": 100, "mtime_ns": 200})
    html = render_backtest_html(res)

    # Light theme & zero external CDNs
    assert "#FAF9F6" in html
    assert "http://" not in html and "https://" not in html
    assert "最优参数" not in html
    assert "因有效样本约三年" not in html
    assert "面板效应差" in html
    assert "以切入日 T 收盘为 0% 基准" in html
    assert "对齐于公共有效区间" in html
    assert "含前序预热窗" in html

    # Fixed 8-section anchors + 5-column decision card + 4 role verdicts + plain-language glossary terms
    for kw in (
        "一句话结论",
        "置信度与承重依据",
        "对 Boss 的动作含义",
        "可观察失效条件",
        "研究改变了什么",
        "情绪 / 尾部风险温度计",
        "低位放量回调 vs 缩量冷清区分",
        "单因子机械清仓择时器",
        "偏热减半收割风控叠加",
        "PIT",
        "Driscoll-Kraay",
        "BH-FDR",
        "安慰剂检验",
        "最大回撤",
        "Sharpe",
        "Calmar",
        "最小可测效应",
    ):
        assert kw in html

    # Visible text must not leak raw internal English state codes
    visible = _strip_tags_and_scripts(html)
    for raw_code in ("CROWDED", "PULLBACK_HIGHVOL", "LOW_MILD"):
        assert raw_code not in visible

    # Embedded JSON extracts cleanly back to exact `result` and escapes all `<`
    assert "\\u003c/script>" in html or "<\\/script>" in html
    m_json = re.search(
        r'<script id="bt-result-json" type="application/json">\s*(.*?)\s*</script>',
        html,
        flags=re.DOTALL,
    )
    assert m_json is not None
    assert "<" not in m_json.group(1)
    extracted = json.loads(m_json.group(1))
    assert extracted == res
    assert "同步循环" in html or "同步安慰剂" in html
    assert "既有回撤期高分日" in html
    assert "零摩擦" in html
    assert "first_disclosure" in str(res["panorama"]["state_counts"]["SOX"]) or "首期披露" in html

    # Executable <script> block passes `node --check`
    js_blocks = re.findall(r'<script id="bt-report-js">(.*?)</script>', html, flags=re.DOTALL)
    assert len(js_blocks) == 1
    if shutil.which("node"):
        js_file = tmp_path / "check_report.js"
        js_file.write_text(js_blocks[0], encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_bt_cli_guards_exit_codes_and_atomic_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_db = tmp_path / "market.db"
    fake_db.write_bytes(b"sqlite-db")
    fake_wal = tmp_path / "market.db-wal"
    fake_wal.write_bytes(b"")

    link_dir = tmp_path / "wt"
    link_dir.mkdir()
    db_link = link_dir / "market.db"
    db_link.symlink_to(fake_db)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    h1 = out_dir / "rep.html"
    r1 = out_dir / "res.json"
    d1 = out_dir / "data.json"

    # Exit 4: collisions with db, symlink target, -wal, directory, or duplicate outputs
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(fake_db), "--out-result", str(r1), "--out-data", str(d1)]) == 4
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(h1), "--out-result", str(fake_wal), "--out-data", str(d1)]) == 4
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(out_dir), "--out-result", str(r1), "--out-data", str(d1)]) == 4
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(h1), "--out-result", str(h1), "--out-data", str(d1)]) == 4
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(tmp_path / "no_dir" / "rep.html"), "--out-result", str(r1), "--out-data", str(d1)]) == 4

    # Exit 6: missing DB
    assert bt_cli_main(["--market-db", str(tmp_path / "missing.db"), "--out-html", str(h1), "--out-result", str(r1), "--out-data", str(d1)]) == 6
    assert not h1.exists() and not r1.exists() and not d1.exists()

    # Exit 6: non-zero byte -wal sidecar
    fake_wal.write_bytes(b"dirty-wal")
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(h1), "--out-result", str(r1), "--out-data", str(d1)]) == 6
    assert list(out_dir.glob(".*")) == []

    # Reset -wal to 0 bytes and mock compute_crowding_full on synthetic data
    fake_wal.write_bytes(b"")
    syn_full = make_synthetic_full(n_days=380, seed=2026)
    monkeypatch.setattr(
        "scripts.theme_crowding_backtest.compute_crowding_full",
        lambda _p, **_kw: ({}, syn_full),
    )
    monkeypatch.setattr(
        "scripts.verify_theme_crowding_backtest._verify_db_anchor",
        lambda _db, _data, _f: {"status": "VERIFIED", "spy_ret_max_diff": 0.0, "spy_on_max_diff": 0.0, "etf_correlations": {"QQQ_vs_QQQ": 0.99, "SOX_vs_SOXX": 0.93}, "etf_thresholds": {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.90}, "pre_registered_thresholds": {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.97}, "amended_structural_thresholds": {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.90}, "passed_pre_registered": False, "passed_amended": True},
    )

    rc = bt_cli_main([
        "--market-db", str(db_link),
        "--out-html", str(h1),
        "--out-result", str(r1),
        "--out-data", str(d1),
        "--code-version", "cafebabe",
    ])
    assert rc == 0
    assert h1.is_file() and r1.is_file() and d1.is_file()
    assert "VERIFIED" in h1.read_text(encoding="utf-8")
    assert (h1.stat().st_mode & 0o777) == 0o644
    assert (r1.stat().st_mode & 0o777) == 0o644
    assert (d1.stat().st_mode & 0o777) == 0o644
    assert list(out_dir.glob(".*")) == []

    # Rollback test: if os.replace fails on 2nd output, 1st pre-existing output is restored cleanly
    prev_h1_bytes = h1.read_bytes()
    prev_r1_bytes = r1.read_bytes()
    prev_d1_bytes = d1.read_bytes()
    import os as _os
    real_replace = _os.replace
    replace_calls = {"n": 0}

    def _flaky_replace(src: Path | str, dst: Path | str) -> None:
        replace_calls["n"] += 1
        if replace_calls["n"] == 2 and ".bak" not in str(src):
            raise OSError("Simulated mid-commit replace failure")
        real_replace(src, dst)

    monkeypatch.setattr("scripts.theme_crowding_backtest.os.replace", _flaky_replace)
    rc_rb = bt_cli_main([
        "--market-db", str(db_link),
        "--out-html", str(h1),
        "--out-result", str(r1),
        "--out-data", str(d1),
        "--code-version", "dead0000",
    ])
    assert rc_rb == 6
    assert h1.read_bytes() == prev_h1_bytes
    assert r1.read_bytes() == prev_r1_bytes
    assert d1.read_bytes() == prev_d1_bytes
    monkeypatch.setattr("scripts.theme_crowding_backtest.os.replace", real_replace)

    # Exit 6 on serialization / NaN error cleans up all temp files
    def _bad_run(*_args, **_kwargs) -> tuple[dict, dict]:
        return {"bad": float("nan")}, {}

    monkeypatch.setattr("scripts.theme_crowding_backtest.run_backtest", _bad_run)
    h2 = out_dir / "rep2.html"
    r2 = out_dir / "res2.json"
    d2 = out_dir / "data2.json"
    assert bt_cli_main(["--market-db", str(db_link), "--out-html", str(h2), "--out-result", str(r2), "--out-data", str(d2)]) == 6
    assert not h2.exists() and not r2.exists() and not d2.exists()
    assert list(out_dir.glob(".*")) == []


def test_bt_cli_preserves_bak_if_rollback_restore_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """R2-P3-1: If rollback restore itself throws OSError, .bak files MUST be preserved on disk and logged."""
    fake_db = tmp_path / "market.db"
    fake_db.write_bytes(b"sqlite-db")
    (tmp_path / "market.db-wal").write_bytes(b"")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    h1, r1, d1 = out_dir / "rep.html", out_dir / "res.json", out_dir / "data.json"
    for p in (h1, r1, d1):
        p.write_bytes(b"original-content")

    syn_full = make_synthetic_full(n_days=380, seed=2027)
    monkeypatch.setattr("scripts.theme_crowding_backtest.compute_crowding_full", lambda _p, **_kw: ({}, syn_full))
    monkeypatch.setattr(
        "scripts.verify_theme_crowding_backtest._verify_db_anchor",
        lambda _db, _data, _f: {"status": "VERIFIED", "spy_ret_max_diff": 0.0, "spy_on_max_diff": 0.0, "etf_correlations": {"QQQ_vs_QQQ": 0.99, "SOX_vs_SOXX": 0.93}, "etf_thresholds": {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.90}, "pre_registered_thresholds": {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.97}, "amended_structural_thresholds": {"QQQ_vs_QQQ": 0.97, "SOX_vs_SOXX": 0.90}, "passed_pre_registered": False, "passed_amended": True},
    )

    import os as _os
    real_replace = _os.replace
    state = {"n": 0}

    def _double_fail_replace(src: Path | str, dst: Path | str) -> None:
        if ".bak" in str(src):
            raise OSError("Simulated restore OSError")
        state["n"] += 1
        if state["n"] == 2:
            raise OSError("Simulated commit #2 OSError")
        real_replace(src, dst)

    monkeypatch.setattr("scripts.theme_crowding_backtest.os.replace", _double_fail_replace)
    rc = bt_cli_main([
        "--market-db", str(fake_db), "--out-html", str(h1), "--out-result", str(r1), "--out-data", str(d1),
        "--code-version", "cafebabe",
    ])
    assert rc == 6
    baks = list(out_dir.glob("*.bak"))
    assert len(baks) == 3
    err_out = capsys.readouterr().err
    assert ".bak" in err_out
