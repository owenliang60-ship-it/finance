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
    r1 = classify_dual_track_action(
        state_code="CROWDED", prev_state_code="WARM", crowd=9.1, s_como=6.0, crowd_4d_hi=8.3
    )
    assert r1["code"] == "HOT_CROWDED_HIGH_COMO"
    assert r1["tier"] == "danger"
    assert r1["is_alert"] is True
    assert r1["is_new_trigger"] is True

    r1_cont = classify_dual_track_action(
        state_code="CROWDED", prev_state_code="CROWDED", crowd=9.2, s_como=7.5, crowd_4d_hi=8.7
    )
    assert r1_cont["code"] == "HOT_CROWDED_HIGH_COMO"
    assert r1_cont["is_new_trigger"] is False

    # 2. PULLBACK_HIGHVOL + s_como >= 6.0 -> E7_S_PANIC_WASH
    r2 = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", prev_state_code="NEUTRAL", crowd=3.8, s_como=6.4, crowd_4d_hi=3.2
    )
    assert r2["code"] == "E7_S_PANIC_WASH"
    assert r2["tier"] == "opportunity_s"
    assert r2["is_alert"] is True
    assert r2["is_new_trigger"] is True

    # 3. PULLBACK_HIGHVOL + s_como < 6.0 -> E7_A_SPLIT_WASH
    r3 = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", prev_state_code="PULLBACK_HIGHVOL", crowd=4.1, s_como=5.9, crowd_4d_hi=3.5
    )
    assert r3["code"] == "E7_A_SPLIT_WASH"
    assert r3["tier"] == "opportunity_a"
    assert r3["is_alert"] is True
    assert r3["is_new_trigger"] is False

    # 4. PULLBACK_HIGHVOL + s_como NA -> E7_COMO_NA
    r4 = classify_dual_track_action(
        state_code="PULLBACK_HIGHVOL", prev_state_code="NEUTRAL", crowd=4.0, s_como=None, crowd_4d_hi=None
    )
    assert r4["code"] == "E7_COMO_NA"
    assert r4["tier"] == "watch"
    assert r4["is_alert"] is True
    assert r4["is_new_trigger"] is True

    # 5. crowd_4d_hi >= 8.0 (including CROWDED with low como but 4d >= 8.0) -> WARM_4D
    r5_default = classify_dual_track_action(
        state_code="WARM", prev_state_code="NEUTRAL", crowd=8.1, s_como=8.5, crowd_4d_hi=8.2
    )
    assert r5_default["code"] == "WARM_4D"
    assert r5_default["tier"] == "warn"
    assert r5_default["is_alert"] is True
    assert r5_default["is_new_trigger"] is False

    r5_new = classify_dual_track_action(
        state_code="WARM", prev_state_code="WARM", crowd=8.1, s_como=8.5, crowd_4d_hi=8.0, prev_crowd_4d_hi=7.9
    )
    assert r5_new["code"] == "WARM_4D"
    assert r5_new["is_new_trigger"] is True

    r5_crowd_low_but_4d = classify_dual_track_action(
        state_code="CROWDED", prev_state_code="WARM", crowd=9.1, s_como=5.5, crowd_4d_hi=8.2, prev_crowd_4d_hi=8.1
    )
    assert r5_crowd_low_but_4d["code"] == "WARM_4D"
    assert r5_crowd_low_but_4d["is_new_trigger"] is False

    # 6. s_como NA (non-E7) -> COMO_INSUFFICIENT
    r6 = classify_dual_track_action(
        state_code="NEUTRAL", prev_state_code="NEUTRAL", crowd=5.2, s_como=float("nan"), crowd_4d_hi=float("nan")
    )
    assert r6["code"] == "COMO_INSUFFICIENT"
    assert r6["tier"] == "na"
    assert r6["is_alert"] is False
    assert r6["is_new_trigger"] is False

    # 7a. CROWDED + s_como < 6.0 and crowd_4d_hi < 8.0 -> CROWDED_LOW_COMO
    r7a = classify_dual_track_action(
        state_code="CROWDED", prev_state_code="WARM", crowd=9.0, s_como=3.0, crowd_4d_hi=7.5
    )
    assert r7a["code"] == "CROWDED_LOW_COMO"
    assert r7a["tier"] == "watch"
    assert r7a["is_alert"] is False
    assert r7a["is_new_trigger"] is True

    # 7b. NORMAL
    r7b = classify_dual_track_action(
        state_code="NEUTRAL", prev_state_code="NEUTRAL", crowd=5.5, s_como=4.5, crowd_4d_hi=5.25
    )
    assert r7b["code"] == "NORMAL"
    assert r7b["tier"] == "normal"
    assert r7b["is_alert"] is False
    assert r7b["is_new_trigger"] is False
