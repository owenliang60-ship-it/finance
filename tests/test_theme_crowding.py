"""Unit and CLI safety tests for US Theme Basket Crowding Indicator V2.2."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from backtest.theme_crowding import (
    COMO_4D_HI_WEIGHT,
    COMO_4D_WARM_THRESH,
    COMO_HIGH_THRESH,
    COMO_MIN_MEMBERS,
    COMO_MIN_OVERLAP,
    COMO_WINDOW,
    classify_dual_track_action,
    compute_como20_corr,
    compute_dd_gate,
    ema_joint_valid,
    fx_to_usd,
    render_dashboard_html,
    roll_pctile_bounded,
    run_hysteresis_states,
    sanitize_symbol_mcap_series,
)
from scripts.theme_crowding_dashboard import main as cli_main


def test_roll_pctile_bounded_extremes_ties_and_bounds() -> None:
    inc = np.arange(10, dtype=float)
    p_inc, w_inc = roll_pctile_bounded(inc, min_window=5, max_window=5)
    assert np.isnan(p_inc[3])
    assert p_inc[4] == pytest.approx(100.0)
    assert w_inc[4] == 5

    dec = np.arange(10, 0, -1, dtype=float)
    p_dec, _ = roll_pctile_bounded(dec, min_window=5, max_window=5)
    assert p_dec[4] == pytest.approx(0.0)

    ties = np.full(8, 42.0)
    p_ties, _ = roll_pctile_bounded(ties, min_window=5, max_window=5)
    assert p_ties[4] == pytest.approx(50.0)

    # Bounded expanding window 5..8 caps at 8 observations (7 prior + today)
    long_inc = np.arange(15, dtype=float)
    _, w_exp = roll_pctile_bounded(long_inc, min_window=5, max_window=8)
    assert w_exp[4] == 5
    assert w_exp[7] == 8
    assert w_exp[12] == 8

    # Missing 1 slot inside min_window-1 prior slots must emit NaN until 4 clean prior values exist
    gapped = np.array([1.0, np.nan, 3.0, 4.0, 5.0, 6.0, 7.0])
    p_gap, _ = roll_pctile_bounded(gapped, min_window=5, max_window=5)
    assert np.isnan(p_gap[4]) and np.isnan(p_gap[5])
    assert p_gap[6] == pytest.approx(100.0)


def test_dd_gate_piecewise_linear() -> None:
    assert compute_dd_gate(0.00) == pytest.approx(1.0)
    assert compute_dd_gate(0.05) == pytest.approx(1.0)
    assert compute_dd_gate(0.125) == pytest.approx(0.5)
    assert compute_dd_gate(0.20) == pytest.approx(0.0)
    assert compute_dd_gate(0.35) == pytest.approx(0.0)


def test_ema_joint_valid_exact_additivity_even_with_internal_nan_gaps() -> None:
    s1 = np.array([np.nan, 2.0, np.nan, 8.0, 6.0])
    s2 = np.array([np.nan, 4.0, 10.0, 6.0, 4.0])
    s3 = np.array([np.nan, 6.0, 10.0, 4.0, 2.0])
    s4 = np.array([np.nan, 8.0, 10.0, 2.0, 8.0])
    s5 = np.array([np.nan, 5.0, 10.0, 9.0, 3.0])

    raw = (0.5 * (s1 + s2) + 0.5 * (s3 + s4) + s5) / 3.0
    mask = ~np.isnan(raw)

    e_subs = [ema_joint_valid(arr, mask, span=3) for arr in (s1, s2, s3, s4, s5)]
    combo = (0.5 * (e_subs[0] + e_subs[1]) + 0.5 * (e_subs[2] + e_subs[3]) + e_subs[4]) / 3.0
    direct = ema_joint_valid(raw, mask, span=3)

    assert np.isnan(combo[0]) and np.isnan(combo[2])
    assert np.allclose(combo[mask], direct[mask], atol=1e-14)


def test_hysteresis_lamp_and_low_score_semantics() -> None:
    crowd = np.array([6.0, 8.1, 7.6, 9.2, 8.6, 8.4, 7.4, 4.2, 4.3, 4.4])
    dd_gate = np.array([1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 0.0, 1.0, 1.0])
    d_vol = np.array([5.0, 8.0, 7.5, 9.0, 8.5, 8.0, 6.0, 8.2, 3.1, 5.5])

    codes, labels, entries = run_hysteresis_states(crowd, dd_gate, d_vol, start_idx=0)
    assert entries == [1]  # Single hot episode across index 1..5 until dropping <7.5 at index 6
    assert codes[:7] == ["NEUTRAL", "WARM", "WARM", "CROWDED", "CROWDED", "WARM", "NEUTRAL"]
    assert codes[7] == "PULLBACK_HIGHVOL" and "放量回调" in labels[7]
    assert codes[8] == "COLD" and labels[8] == "缩量冷清低位"
    assert codes[9] == "LOW_MILD" and labels[9] == "温和低分区"


def test_sanitize_symbol_mcap_drops_transient_glitch_keeps_permanent_merger() -> None:
    dates = [f"2026-01-{d:02d}" for d in range(1, 32)] + [f"2026-02-{d:02d}" for d in range(1, 28)]
    adj_close = {d: 100.0 for d in dates}

    # Case 1: 8-day 1000x drop (like BRK-B Nov 2026) -> all 8 corrupted points dropped
    pts_glitch = []
    for idx, d in enumerate(dates[:30]):
        mc = 100e9 if not (12 <= idx < 20) else 0.1e9
        pts_glitch.append((d, mc))
    cleaned_glitch = sanitize_symbol_mcap_series(pts_glitch, adj_close)
    assert len(cleaned_glitch) == 30 - 8
    assert all(mc == pytest.approx(100e9) for _, mc in cleaned_glitch)

    # Case 2: Permanent 4x share-count step (like WBD merger >=25 bars) -> accepted once >=25 bars confirm
    pts_merger = [(d, 100e9 if idx < 15 else 400e9) for idx, d in enumerate(dates)]
    cleaned_merger = sanitize_symbol_mcap_series(pts_merger, adj_close)
    assert any(mc == pytest.approx(400e9) for _, mc in cleaned_merger)


def test_fx_to_usd_past_only_no_future_peek() -> None:
    fx_table = {"EUR": (["2021-09-03", "2021-09-10"], [1.18, 1.19])}
    assert fx_to_usd(fx_table, "USD", "2020-01-01") == pytest.approx(1.0)
    assert fx_to_usd(fx_table, "EUR", "2021-06-30") is None  # Must NOT peek at 2021-09-03!
    assert fx_to_usd(fx_table, "EUR", "2021-09-05") == pytest.approx(1.18)
    assert fx_to_usd(fx_table, "EUR", "2022-06-30") is None  # >90 days stale -> fail-closed


def test_cli_refuses_overwriting_input_db_and_renders_valid_html(tmp_path: Path) -> None:
    fake_db = tmp_path / "market.db"
    fake_db.write_bytes(b"sqlite-placeholder")
    fake_wal = tmp_path / "market.db-wal"
    fake_wal.write_bytes(b"wal")

    assert cli_main(["--market-db", str(fake_db), "--out-html", str(fake_db)]) == 4
    assert cli_main(["--market-db", str(fake_db), "--out-html", str(fake_wal)]) == 4
    assert cli_main(["--market-db", str(fake_db), "--out-html", str(tmp_path)]) == 4

    # Symlinked DB path must also protect target's -wal/-shm sidecars (Fable P2-1)
    link_dir = tmp_path / "wt_data"
    link_dir.mkdir()
    db_link = link_dir / "market.db"
    db_link.symlink_to(fake_db)
    assert cli_main(["--market-db", str(db_link), "--out-html", str(fake_wal)]) == 4

    # Missing database returns exit code 6 without creating output files (Fable P2-4 / P2-9)
    out_missing = tmp_path / "never_created.html"
    assert cli_main(["--market-db", str(tmp_path / "missing.db"), "--out-html", str(out_missing)]) == 6
    assert not out_missing.exists()

    sample_payload = {
        "version": "v2.2_codex_audited",
        "as_of": "2026-11-25",
        "baskets": {
            c: {
                "id": c,
                "name": f"Test </script> {c}",
                "kind": "curated_core",
                "weekly_pit_start": None,
                "source_note": "test",
                "n_members": 4,
                "valid_start": "2023-11-17",
                "valid_end": "2026-11-25",
                "n_valid_days": 1,
                "latest": {
                    "crowding": 5.0,
                    "crowding_raw": 5.0,
                    "state_code": "NEUTRAL",
                    "state_label": "常态中性",
                    "d_ret": 5.0,
                    "d_vol": 5.0,
                    "d_val": 5.0,
                    "bias200_pct": 1.0,
                    "p_bias200": 50.0,
                    "s_mom_raw": 5.0,
                    "s_mom": 5.0,
                    "exvol20_pct": 15.0,
                    "p_exvol_raw": 50.0,
                    "dd60_pct": 2.0,
                    "dd_gate": 1.0,
                    "s_exvol_raw": 5.0,
                    "s_exvol": 5.0,
                    "dv5_usd_bn": 10.0,
                    "dv5_share_pct": 2.0,
                    "p_dvshare": 50.0,
                    "s_dvshare_raw": 5.0,
                    "s_dvshare": 5.0,
                    "turn5_pct": 1.0,
                    "p_turn": 50.0,
                    "s_turn_raw": 5.0,
                    "s_turn": 5.0,
                    "sp_pct": 10.0,
                    "ps_multiple": 10.0,
                    "val_window_days": 500,
                    "p_sp_crowd": 50.0,
                    "s_val_raw": 5.0,
                    "s_val": 5.0,
                },
                "bucket_stats": [{"bucket": "全部日期基线 (无条件平均)", "n_days": 1, "fwd60_mean": 5.0, "fwd60_vs_base": 0.0, "fwd60_mdd_mean": -5.0, "prob_dd15_60d": 0.0, "is_baseline": True}],
                "episodes_ge8": [],
                "constituents_top": [],
                "constituents_total_count": 0,
                "series": [{"d": "2026-11-25", "nav_full": 100.0, "nav_2026": 100.0, "c": 5.0, "c_raw": 5.0, "c_v1": 5.0, "st": "NEUTRAL", "st_lbl": "常态中性", "s_mom": 5.0, "s_vol": 5.0, "s_dvs": 5.0, "s_trn": 5.0, "s_val": 5.0}],
            }
            for c in ("SEMI_EQUIP", "QQQ", "XLF", "MEMORY", "SOX", "HYPERSCALERS", "IGV")
        },
        "equal_basket_regime_summary": [
            {"code": c, "name": c, "latest_crowd": 5.0, "state_code": "NEUTRAL", "state_label": "常态中性", "base_r60": 5.0, "base_p15": 0.0, "low_r60": None, "hot_n": 0, "hot_r60": None, "hot_vs_base": None, "hot_p15": None}
            for c in ("SEMI_EQUIP", "QQQ", "XLF", "MEMORY", "SOX", "HYPERSCALERS", "IGV")
        ],
    }
    html = render_dashboard_html(sample_payload)
    assert "</script>" in html
    assert "Test <\\/script> SOX" in html


def test_compute_como20_corr_exact_fast_slow_and_fail_closed() -> None:
    assert (COMO_WINDOW, COMO_MIN_OVERLAP, COMO_MIN_MEMBERS) == (20, 16, 4)
    assert (COMO_HIGH_THRESH, COMO_4D_HI_WEIGHT, COMO_4D_WARM_THRESH) == (6.0, 0.25, 8.0)

    n = 30
    idx = np.arange(n, dtype=float)
    spy = 0.01 * np.sin(idx * 0.7) + 0.003 * np.cos(idx * 0.3)
    # Common idiosyncratic factor orthogonalized loosely against SPY
    factor = 0.02 * np.cos(idx * 1.1) + 0.005 * np.sin(idx * 2.3)

    # Case 1: 4 stocks sharing exact same idiosyncratic residual with different SPY betas -> corr == 1.0
    ret_same = {
        "A": 0.001 + 0.8 * spy + 1.0 * factor,
        "B": -0.002 + 1.3 * spy + 2.0 * factor,
        "C": 0.0005 + 1.1 * spy + 0.5 * factor,
        "D": 0.003 + 0.6 * spy + 1.5 * factor,
    }
    members_4 = [["A", "B", "C", "D"] for _ in range(n)]
    corr_1, nval_1 = compute_como20_corr(ret_same, spy, members_4)
    assert np.all(np.isnan(corr_1[:19]))
    assert np.all(nval_1[:19] == 0)
    assert np.all(nval_1[19:] == 4)
    assert np.allclose(corr_1[19:], 1.0, atol=1e-12)

    # Case 2: 4 stocks with mutually orthogonal residuals on a 20-day window -> corr == 0.0
    t0 = 19
    w = 20
    x_w = spy[:w] - np.mean(spy[:w])
    # Construct 4 orthogonal vectors orthogonal to both [1..1] and x_w using QR
    rng = np.random.default_rng(42)
    basis = np.column_stack([np.ones(w), x_w, rng.standard_normal((w, 4))])
    q, _ = np.linalg.qr(basis)
    orth = q[:, 2:6]  # (20, 4), zero mean, orthogonal to x_w, mutually orthogonal
    ret_orth = {f"S{k}": np.zeros(w, dtype=float) for k in range(4)}
    for k in range(4):
        ret_orth[f"S{k}"] = 0.9 * spy[:w] + 0.05 * orth[:, k]
    corr_0, nval_0 = compute_como20_corr(ret_orth, spy[:w], [[f"S{k}" for k in range(4)] for _ in range(w)])
    assert nval_0[t0] == 4
    assert corr_0[t0] == pytest.approx(0.0, abs=1e-12)

    # Case 3: Pure SPY clones (zero residual) -> dropped; <4 valid members -> fail-closed NaN
    ret_clone = {
        "A": 1.2 * spy,
        "B": 0.8 * spy + factor,
        "C": 1.0 * spy + 2.0 * factor,
        "D": 1.1 * spy + 0.5 * factor,
    }
    corr_cl, nval_cl = compute_como20_corr(ret_clone, spy, members_4)
    assert nval_cl[25] == 3
    assert np.isnan(corr_cl[25])

    # Case 4: Constant SPY (zero variance) -> fail-closed NaN, n_valid == 0
    spy_flat = np.full(n, 0.001, dtype=float)
    corr_flat, nval_flat = compute_como20_corr(ret_same, spy_flat, members_4)
    assert np.all(np.isnan(corr_flat))
    assert np.all(nval_flat == 0)

    # Case 5: Partial missingness across members (slow pairwise path) matches manual pairwise Pearson
    ret_part = {k: v.copy() for k, v in ret_same.items()}
    ret_part["A"][5] = np.nan
    ret_part["B"][7] = np.nan
    ret_part["C"][9] = np.nan
    ret_part["D"][11] = np.nan
    # Add distinct noise so correlations aren't trivially 1.0
    noise = rng.standard_normal((4, n)) * 0.01
    for i_k, k in enumerate(["A", "B", "C", "D"]):
        ret_part[k] = ret_part[k] + noise[i_k]
    corr_p, nval_p = compute_como20_corr(ret_part, spy, members_4)
    assert nval_p[20] == 4
    assert np.isfinite(corr_p[20])
    # Manually compute day 20 (window 1..20)
    res_manual = {}
    sw = spy[1:21]
    for k in ["A", "B", "C", "D"]:
        rw = ret_part[k][1:21]
        m = np.isfinite(sw) & np.isfinite(rw)
        xm, ym = sw[m].mean(), rw[m].mean()
        beta = np.dot(sw[m] - xm, rw[m] - ym) / np.dot(sw[m] - xm, sw[m] - xm)
        alpha = ym - beta * xm
        e = np.full(20, np.nan)
        e[m] = rw[m] - (alpha + beta * sw[m])
        res_manual[k] = e
    pair_rs = []
    keys = ["A", "B", "C", "D"]
    for a in range(4):
        for b_i in range(a + 1, 4):
            ea, eb = res_manual[keys[a]], res_manual[keys[b_i]]
            m = np.isfinite(ea) & np.isfinite(eb)
            pair_rs.append(float(np.corrcoef(ea[m], eb[m])[0, 1]))
    assert corr_p[20] == pytest.approx(float(np.mean(pair_rs)), abs=1e-12)

    # Case 6: Strict causality — mutating future days > 22 must not change <= 22
    ret_fut = {k: v.copy() for k, v in ret_part.items()}
    spy_fut = spy.copy()
    spy_fut[23:] = -0.5
    for k in ret_fut:
        ret_fut[k][23:] = 0.9
    corr_fut, nval_fut = compute_como20_corr(ret_fut, spy_fut, members_4)
    assert np.array_equal(corr_p[:23], corr_fut[:23], equal_nan=True)
    assert np.array_equal(nval_p[:23], nval_fut[:23])


def test_classify_dual_track_action_priority_and_triggers() -> None:
    # 1. CROWDED + s_como >= 6.0 -> HOT_CROWDED_HIGH_COMO
    # Same V2.2 CROWDED state, but s_como crosses 5.8 -> 6.8 (prev action CROWDED_LOW_COMO) => NEW trigger!
    prev_crowd_low = classify_dual_track_action(
        state_code="CROWDED", crowd=9.0, s_como=5.8, crowd_4d_hi=7.8
    )
    assert prev_crowd_low["code"] == "CROWDED_LOW_COMO"
    assert prev_crowd_low["is_alert"] is False
    assert prev_crowd_low["is_new_trigger"] is False

    r1 = classify_dual_track_action(
        state_code="CROWDED", crowd=9.1, s_como=6.8, crowd_4d_hi=8.5, prev_action_code=prev_crowd_low["code"]
    )
    assert r1["code"] == "HOT_CROWDED_HIGH_COMO"
    assert r1["tier"] == "danger"
    assert r1["is_alert"] is True
    assert r1["is_new_trigger"] is True

    r1_cont = classify_dual_track_action(
        state_code="CROWDED", crowd=9.2, s_como=7.5, crowd_4d_hi=8.7, prev_action_code="HOT_CROWDED_HIGH_COMO"
    )
    assert r1_cont["code"] == "HOT_CROWDED_HIGH_COMO"
    assert r1_cont["is_new_trigger"] is False

    # 2. PULLBACK_HIGHVOL upgrading from E7_A_SPLIT_WASH -> E7_S_PANIC_WASH (same state_code) => NEW trigger!
    prev_e7a = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", crowd=4.0, s_como=5.5, crowd_4d_hi=3.2
    )
    assert prev_e7a["code"] == "E7_A_SPLIT_WASH"
    assert prev_e7a["is_new_trigger"] is True  # prev_action_code=None -> True

    r2 = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", crowd=3.8, s_como=6.4, crowd_4d_hi=3.2, prev_action_code=prev_e7a["code"]
    )
    assert r2["code"] == "E7_S_PANIC_WASH"
    assert r2["tier"] == "opportunity_s"
    assert r2["is_alert"] is True
    assert r2["is_new_trigger"] is True

    # Consecutive two days of E7_S_PANIC_WASH => is_new_trigger=False
    r2_cont = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", crowd=3.7, s_como=6.8, crowd_4d_hi=3.1, prev_action_code="E7_S_PANIC_WASH"
    )
    assert r2_cont["code"] == "E7_S_PANIC_WASH"
    assert r2_cont["is_new_trigger"] is False

    # 3. PULLBACK_HIGHVOL + s_como < 6.0 -> E7_A_SPLIT_WASH
    r3 = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", crowd=4.1, s_como=5.9, crowd_4d_hi=3.5, prev_action_code="E7_A_SPLIT_WASH"
    )
    assert r3["code"] == "E7_A_SPLIT_WASH"
    assert r3["tier"] == "opportunity_a"
    assert r3["is_alert"] is True
    assert r3["is_new_trigger"] is False

    # 4. PULLBACK_HIGHVOL + s_como NA -> E7_COMO_NA
    r4 = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", crowd=4.0, s_como=None, crowd_4d_hi=None, prev_action_code="NORMAL"
    )
    assert r4["code"] == "E7_COMO_NA"
    assert r4["tier"] == "watch"
    assert r4["is_alert"] is True
    assert r4["is_new_trigger"] is True

    # 5. crowd_4d_hi >= 8.0 (including CROWDED with low como but 4d >= 8.0) -> WARM_4D
    r5_new = classify_dual_track_action(
        state_code="WARM", crowd=8.1, s_como=8.5, crowd_4d_hi=8.0, prev_action_code="NORMAL"
    )
    assert r5_new["code"] == "WARM_4D"
    assert r5_new["tier"] == "warn"
    assert r5_new["is_alert"] is True
    assert r5_new["is_new_trigger"] is True

    r5_cont = classify_dual_track_action(
        state_code="CROWDED", crowd=9.1, s_como=5.5, crowd_4d_hi=8.2, prev_action_code="WARM_4D"
    )
    assert r5_cont["code"] == "WARM_4D"
    assert r5_cont["is_new_trigger"] is False

    # 6. s_como NA (non-E7) -> COMO_INSUFFICIENT
    r6 = classify_dual_track_action(
        state_code="NEUTRAL", crowd=5.2, s_como=float("nan"), crowd_4d_hi=float("nan"), prev_action_code="NORMAL"
    )
    assert r6["code"] == "COMO_INSUFFICIENT"
    assert r6["tier"] == "na"
    assert r6["is_alert"] is False
    assert r6["is_new_trigger"] is False

    # 7a. CROWDED + s_como < 6.0 and crowd_4d_hi < 8.0 -> CROWDED_LOW_COMO (non-alert => is_new_trigger=False)
    r7a = classify_dual_track_action(
        state_code="CROWDED", crowd=9.0, s_como=3.0, crowd_4d_hi=7.5, prev_action_code="NORMAL"
    )
    assert r7a["code"] == "CROWDED_LOW_COMO"
    assert r7a["tier"] == "watch"
    assert r7a["is_alert"] is False
    assert r7a["is_new_trigger"] is False

    # 7b. NORMAL
    r7b = classify_dual_track_action(
        state_code="NEUTRAL", crowd=5.5, s_como=4.5, crowd_4d_hi=5.25, prev_action_code="WARM_4D"
    )
    assert r7b["code"] == "NORMAL"
    assert r7b["tier"] == "normal"
    assert r7b["is_alert"] is False
    assert r7b["is_new_trigger"] is False


def _make_sample_dashboard_payload(*, include_como: bool, with_alerts: bool = True) -> dict:
    codes = ("SEMI_EQUIP", "QQQ", "XLF", "MEMORY", "SOX", "HYPERSCALERS", "IGV")
    baskets = {}
    for c in codes:
        latest = {
            "crowding": 5.0,
            "crowding_raw": 5.0,
            "state_code": "NEUTRAL",
            "state_label": "常态中性",
            "d_ret": 5.0,
            "d_vol": 5.0,
            "d_val": 5.0,
            "bias200_pct": 1.0,
            "p_bias200": 50.0,
            "s_mom_raw": 5.0,
            "s_mom": 5.0,
            "exvol20_pct": 15.0,
            "p_exvol_raw": 50.0,
            "dd60_pct": 2.0,
            "dd_gate": 1.0,
            "s_exvol_raw": 5.0,
            "s_exvol": 5.0,
            "dv5_usd_bn": 10.0,
            "dv5_share_pct": 2.0,
            "p_dvshare": 50.0,
            "s_dvshare_raw": 5.0,
            "s_dvshare": 5.0,
            "turn5_pct": 1.0,
            "p_turn": 50.0,
            "s_turn_raw": 5.0,
            "s_turn": 5.0,
            "sp_pct": 10.0,
            "ps_multiple": 10.0,
            "val_window_days": 500,
            "p_sp_crowd": 50.0,
            "s_val_raw": 5.0,
            "s_val": 5.0,
        }
        series = [
            {"d": "2026-11-20", "nav_full": 100.0, "nav_2026": 100.0, "c": 5.0, "c_raw": 5.0, "c_v1": 5.0, "st": "NEUTRAL", "st_lbl": "常态中性", "s_mom": 5.0, "s_vol": 5.0, "s_dvs": 5.0, "s_trn": 5.0, "s_val": 5.0},
            {"d": "2026-11-21", "nav_full": 101.0, "nav_2026": 101.0, "c": 5.2, "c_raw": 5.3, "c_v1": 5.1, "st": "NEUTRAL", "st_lbl": "常态中性", "s_mom": 5.2, "s_vol": 5.1, "s_dvs": 5.0, "s_trn": 5.0, "s_val": 5.0},
            {"d": "2026-11-24", "nav_full": 102.0, "nav_2026": 102.0, "c": 5.4, "c_raw": 5.5, "c_v1": 5.2, "st": "NEUTRAL", "st_lbl": "常态中性", "s_mom": 5.4, "s_vol": 5.2, "s_dvs": 5.0, "s_trn": 5.0, "s_val": 5.0},
            {"d": "2026-11-25", "nav_full": 103.0, "nav_2026": 103.0, "c": 5.6, "c_raw": 5.7, "c_v1": 5.3, "st": "NEUTRAL", "st_lbl": "常态中性", "s_mom": 5.6, "s_vol": 5.3, "s_dvs": 5.0, "s_trn": 5.0, "s_val": 5.0},
            {"d": "2026-11-26", "nav_full": 104.0, "nav_2026": 104.0, "c": 5.8, "c_raw": 5.9, "c_v1": 5.4, "st": "NEUTRAL", "st_lbl": "常态中性", "s_mom": 5.8, "s_vol": 5.4, "s_dvs": 5.0, "s_trn": 5.0, "s_val": 5.0},
        ]
        if include_como:
            if c == "SOX" and with_alerts:
                latest.update({
                    "crowding": 9.2, "crowding_raw": 9.4, "state_code": "CROWDED", "state_label": "拥挤红灯",
                    "como20_corr": 0.612, "como20_n_valid": 30, "como20_valid_days": 820,
                    "p_como_raw": 82.0, "s_como_raw": 8.2, "s_como": 7.8,
                    "s_como_gated_raw": 8.2, "s_como_gated": 7.8, "crowd_4d_hi": 8.85,
                    "dual_action_code": "HOT_CROWDED_HIGH_COMO",
                    "dual_action_label": "红灯+高抱团 (真过热)",
                    "dual_action_tier": "danger",
                    "dual_action_is_alert": True,
                    "dual_action_is_new": True,
                    "dual_action_hint": "严禁追高并收紧风控",
                })
                for r in series:
                    r["s_como"] = 7.8
            elif c == "IGV" and with_alerts:
                latest.update({
                    "crowding": 3.8, "crowding_raw": 3.5, "state_code": "PULLBACK_HIGHVOL", "state_label": "低分放量回调",
                    "como20_corr": 0.540, "como20_n_valid": 24, "como20_valid_days": 820,
                    "p_como_raw": 71.0, "s_como_raw": 7.1, "s_como": 6.9,
                    "s_como_gated_raw": 0.0, "s_como_gated": 0.0, "crowd_4d_hi": 2.85,
                    "dual_action_code": "E7_S_PANIC_WASH",
                    "dual_action_label": "E7+高抱团 (S级错杀)",
                    "dual_action_tier": "opportunity_s",
                    "dual_action_is_alert": True,
                    "dual_action_is_new": False,
                    "dual_action_hint": "分批左侧加仓",
                })
                for r in series:
                    r["s_como"] = 6.9
            elif c == "MEMORY":
                latest.update({
                    "como20_corr": 0.751, "como20_n_valid": 4, "como20_valid_days": 440,
                    "p_como_raw": None, "s_como_raw": None, "s_como": None,
                    "s_como_gated_raw": None, "s_como_gated": None, "crowd_4d_hi": None,
                    "dual_action_code": "COMO_INSUFFICIENT",
                    "dual_action_label": "抱团样本不足",
                    "dual_action_tier": "na",
                    "dual_action_is_alert": False,
                    "dual_action_is_new": False,
                    "dual_action_hint": "样本不足",
                })
                # Include null -> finite -> finite -> null -> finite to test gap breaking in drawChart + tooltip
                vals = [None, 6.2, 6.8, None, 7.1]
                for r, sv in zip(series, vals):
                    r["s_como"] = sv
            else:
                latest.update({
                    "como20_corr": 0.312, "como20_n_valid": 10, "como20_valid_days": 820,
                    "p_como_raw": 42.0, "s_como_raw": 4.2, "s_como": 4.4,
                    "s_como_gated_raw": 4.2, "s_como_gated": 4.4, "crowd_4d_hi": 4.85,
                    "dual_action_code": "NORMAL",
                    "dual_action_label": "常态观察",
                    "dual_action_tier": "normal",
                    "dual_action_is_alert": False,
                    "dual_action_is_new": False,
                    "dual_action_hint": "常态观察",
                })
                for r in series:
                    r["s_como"] = 4.4
        baskets[c] = {
            "id": c,
            "name": f"Basket {c}",
            "kind": "curated_core",
            "weekly_pit_start": None,
            "source_note": "test",
            "n_members": 4,
            "valid_start": "2023-11-17",
            "valid_end": "2026-11-26",
            "n_valid_days": len(series),
            "latest": latest,
            "bucket_stats": [{"bucket": "全部日期基线 (无条件平均)", "n_days": 5, "fwd60_mean": 5.0, "fwd60_vs_base": 0.0, "fwd60_mdd_mean": -5.0, "prob_dd15_60d": 0.0, "is_baseline": True}],
            "episodes_ge8": [],
            "constituents_top": [],
            "constituents_total_count": 0,
            "series": series,
        }
    return {
        "version": "v2.2_codex_audited",
        "as_of": "2026-11-26",
        "baskets": baskets,
        "equal_basket_regime_summary": [
            {"code": c, "name": c, "latest_crowd": baskets[c]["latest"]["crowding"], "state_code": baskets[c]["latest"]["state_code"], "state_label": baskets[c]["latest"]["state_label"], "base_r60": 5.0, "base_p15": 0.0, "low_r60": None, "hot_n": 0, "hot_r60": None, "hot_vs_base": None, "hot_p15": None}
            for c in codes
        ],
    }


def _extract_dashboard_script(html: str) -> str:
    start = html.index("<script>") + len("<script>")
    end = html.rindex("</script>")
    return html[start:end]


def test_dashboard_dual_track_js_syntax_null_gaps_and_legacy_compat(tmp_path: Path) -> None:
    import json
    import subprocess

    new_payload = _make_sample_dashboard_payload(include_como=True, with_alerts=True)
    quiet_payload = _make_sample_dashboard_payload(include_como=True, with_alerts=False)
    # Fix 3 boundary case: s_como raw float 5.99549 rounds to 6.00 in JSON, but como_is_high=False
    quiet_payload["baskets"]["SOX"]["latest"]["s_como"] = round(5.99549, 2)
    quiet_payload["baskets"]["SOX"]["latest"]["como_is_high"] = False
    for code in ("SEMI_EQUIP", "QQQ", "XLF", "HYPERSCALERS", "IGV"):
        quiet_payload["baskets"][code]["latest"]["como_is_high"] = False
    quiet_payload["baskets"]["MEMORY"]["latest"]["como_is_high"] = None

    legacy_payload = _make_sample_dashboard_payload(include_como=False)
    # Fix 2: legacy snapshot already has a PULLBACK_HIGHVOL basket -> must NOT claim "全部处于常态观察"
    legacy_payload["baskets"]["SOX"]["latest"]["state_code"] = "PULLBACK_HIGHVOL"
    legacy_payload["baskets"]["SOX"]["latest"]["state_label"] = "低分放量回调"

    html_new = render_dashboard_html(new_payload)
    html_quiet = render_dashboard_html(quiet_payload)
    html_legacy = render_dashboard_html(legacy_payload)

    # Structural assertions
    assert 'id="actionBanner"' in html_new
    assert "renderActionBanner" in html_new
    assert "isFiniteNum" in html_new
    assert "fmtNum" in html_new
    assert 'data-sub="s_como"' in html_new
    assert "独立抱团 CoMo_20" in html_new
    assert "高位四维 / 双轨提示" in html_new

    # 1. node --check on both new and legacy scripts
    for name, html in (("new", html_new), ("quiet", html_quiet), ("legacy", html_legacy)):
        js_path = tmp_path / f"dash_{name}.js"
        js_path.write_text(_extract_dashboard_script(html), encoding="utf-8")
        chk = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        assert chk.returncode == 0, f"node --check failed for {name}: {chk.stderr}"

    # 2. Headless Node DOM harness to execute rendered JS and verify runtime invariants
    harness = r"""
const fs = require('fs');
const vm = require('vm');

function runScript(jsPath, opts) {
  const code = fs.readFileSync(jsPath, 'utf8');
  const elements = {};
  const purpleOps = [];
  let inPurple = false;

  function makeEl(id) {
    const el = {
      id,
      textContent: '',
      _innerHTML: '',
      className: '',
      style: {},
      offsetWidth: 180,
      attrs: {},
      listeners: {},
      classList: { add() {}, remove() {} },
      getAttribute(k) { return this.attrs[k] || null; },
      setAttribute(k, v) { this.attrs[k] = v; },
      addEventListener(ev, fn) { this.listeners[ev] = fn; },
      querySelectorAll() { return []; },
      getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 340 }; },
      getContext() {
        let strokeStyle = '';
        let fillStyle = '';
        return {
          set strokeStyle(v) { strokeStyle = v; inPurple = (v === '#7C3AED'); },
          get strokeStyle() { return strokeStyle; },
          set fillStyle(v) { fillStyle = v; },
          get fillStyle() { return fillStyle; },
          lineWidth: 1, font: '', textBaseline: '', textAlign: '',
          scale() {}, clearRect() {}, fillRect() {}, setLineDash() {},
          fillText() {}, save() {}, restore() {}, stroke() {}, fill() {},
          beginPath() {},
          moveTo(x, y) { if (inPurple) purpleOps.push({ op: 'moveTo', x, y }); },
          lineTo(x, y) { if (inPurple) purpleOps.push({ op: 'lineTo', x, y }); },
          arc(x, y) { if (fillStyle === '#7C3AED') purpleOps.push({ op: 'arc', x, y }); },
        };
      },
      get innerHTML() { return this._innerHTML; },
      set innerHTML(v) { this._innerHTML = String(v); },
    };
    return el;
  }

  const document = {
    getElementById(id) {
      if (!elements[id]) elements[id] = makeEl(id);
      return elements[id];
    },
    querySelectorAll() { return []; },
  };
  const window = {
    devicePixelRatio: 1,
    scrollTo() {},
    addEventListener() {},
  };
  const ctx = vm.createContext({ document, window, console, Number, Math, String, Object, Array });
  vm.runInContext(code, ctx);

  if (opts.selectBasket) {
    vm.runInContext(`window.selectBasket(${JSON.stringify(opts.selectBasket)});`, ctx);
  }
  if (opts.toggleSub) {
    purpleOps.length = 0;
    vm.runInContext(`toggleSubKey(${JSON.stringify(opts.toggleSub)});`, ctx);
  }
  const drawPurpleOps = purpleOps.slice();
  let hoverNullArcs = [];
  let hoverNullTooltip = '';
  let hoverFiniteArcs = [];
  let hoverFiniteTooltip = '';
  if (opts.hoverClientX !== undefined) {
    purpleOps.length = 0;
    const canvas = document.getElementById('crowdChart');
    canvas.listeners.mousemove({ clientX: opts.hoverClientX });
    hoverNullArcs = purpleOps.filter(p => p.op === 'arc');
    hoverNullTooltip = document.getElementById('chartTooltip').innerHTML;
  }
  if (opts.hoverFiniteClientX !== undefined) {
    purpleOps.length = 0;
    const canvas = document.getElementById('crowdChart');
    canvas.listeners.mousemove({ clientX: opts.hoverFiniteClientX });
    hoverFiniteArcs = purpleOps.filter(p => p.op === 'arc');
    hoverFiniteTooltip = document.getElementById('chartTooltip').innerHTML;
  }
  return {
    actionBanner: document.getElementById('actionBanner').innerHTML,
    basketStrip: document.getElementById('basketStrip').innerHTML,
    overviewBody: document.getElementById('overviewBody').innerHTML,
    termTableBody: document.getElementById('termTableBody').innerHTML,
    drawPurpleOps,
    hoverNullArcs,
    hoverNullTooltip,
    hoverFiniteArcs,
    hoverFiniteTooltip,
  };
}

const out = {
  newRun: runScript(process.argv[2], { selectBasket: 'MEMORY', toggleSub: 's_como', hoverClientX: 40, hoverFiniteClientX: 217 }),
  quietRun: runScript(process.argv[3], {}),
  legacyRun: runScript(process.argv[4], { selectBasket: 'SOX', toggleSub: 's_como', hoverClientX: 40 }),
};
process.stdout.write(JSON.stringify(out));
"""
    harness_path = tmp_path / "harness.js"
    harness_path.write_text(harness, encoding="utf-8")
    res = subprocess.run(
        [
            "node",
            str(harness_path),
            str(tmp_path / "dash_new.js"),
            str(tmp_path / "dash_quiet.js"),
            str(tmp_path / "dash_legacy.js"),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Node harness failed: {res.stderr}"
    data = json.loads(res.stdout)

    # New payload assertions
    new_run = data["newRun"]
    assert "今日新触发" in new_run["actionBanner"]
    assert "持续中" in new_run["actionBanner"]
    assert "红灯+高抱团 (真过热)" in new_run["actionBanner"]
    assert "E7+高抱团 (S级错杀)" in new_run["actionBanner"]
    assert "440/500" in new_run["actionBanner"]
    assert "0.751" in new_run["overviewBody"]
    assert "440/500" in new_run["termTableBody"]
    # MEMORY series s_como is [None, 6.2, 6.8, None, 7.1] -> 2 separate segments: moveTo, lineTo, moveTo (NO y=0 point!)
    ops = [p["op"] for p in new_run["drawPurpleOps"]]
    assert ops == ["moveTo", "lineTo", "moveTo"], f"Expected broken segments on null gaps, got {new_run['drawPurpleOps']}"
    # Hover at x=40 (index 0 where s_como is None): no purple dot drawn, tooltip shows "—"
    assert new_run["hoverNullArcs"] == []
    assert "—" in new_run["hoverNullTooltip"]
    # Hover at index 1 where s_como is 6.2: purple dot IS drawn and tooltip shows 6.20
    assert len(new_run["hoverFiniteArcs"]) == 1
    assert "6.20" in new_run["hoverFiniteTooltip"]

    # Quiet payload assertions (including Fix 3 boundary: s_como=6.00 with como_is_high=False -> 0/6 high & no "高抱团" badge)
    assert "均无极端抱团过热或恐慌错杀触发" in data["quietRun"]["actionBanner"]
    assert "0/6" in data["quietRun"]["actionBanner"]
    assert "高抱团" not in data["quietRun"]["basketStrip"]

    # Legacy payload assertions (Fix 2: zero crash, explicit legacy dual-track notice, MUST NOT claim "全部处于常态观察")
    assert "旧版快照无抱团双轨数据" in data["legacyRun"]["actionBanner"]
    assert "全部处于常态观察" not in data["legacyRun"]["actionBanner"]
    assert data["legacyRun"]["drawPurpleOps"] == []
    assert data["legacyRun"]["hoverNullArcs"] == []

