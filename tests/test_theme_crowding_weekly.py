"""Weekly crowding contracts for the live pool and the frozen baseline."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backtest.theme_crowding import engine, sb_engine, weekly


LIVE_DB = Path(__file__).resolve().parents[1] / "data" / "market.db"


@pytest.fixture(scope="module")
def live_db():
    if not LIVE_DB.is_file():
        pytest.skip("live market.db is unavailable")
    return LIVE_DB


@pytest.fixture(scope="module")
def benchmark_full(live_db):
    return engine.compute_crowding_full(live_db, strict_pit_disclosures=False)[1]


EXPECTED_ADDED_9_IDS: tuple[str, ...] = (
    "ai_server_enterprise_hardware",
    "cybersecurity",
    "refining_oilfield_services",
    "apparel_luxury_brands",
    "autos_ev_manufacturers",
    "heavy_equipment_rental",
    "hyperscale_ai_cloud",
    "airlines_airport_services",
    "digital_infra_reits",
)


def test_fixed_ids_and_dynamic_admission_quarters():
    manifest = json.loads(sb_engine.DEFAULT_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert len(weekly.LIVE_CORE_IDS) == 29
    assert len(set(weekly.LIVE_CORE_IDS)) == 29
    assert weekly.LIVE_CORE_IDS[:20] == tuple(manifest["groups"]["MAIN_20"])
    assert weekly.LIVE_CORE_IDS[20:] == EXPECTED_ADDED_9_IDS
    assert weekly.MAIN_20_IDS == weekly.LIVE_CORE_IDS
    assert weekly.LIVE_ADMISSION_MIN_ELIG == 6
    assert sb_engine.ADMISSION_MIN_ELIG == 8
    assert weekly.admission_quarters(["2021-01-04", "2026-12-07"]) == sb_engine.ADMISSION_QUARTERS
    assert weekly.admission_quarters(["2026-12-07", "2027-01-04"]) == (*sb_engine.ADMISSION_QUARTERS, "2027Q1")


def test_live_pool_has_29_zero_overlap_buckets(live_db):
    pool = weekly.build_live_main20_pool(live_db)
    assert tuple(pool["baskets"]) == weekly.LIVE_CORE_IDS
    assert len(pool["baskets"]) == 29
    seen: set[str] = set()
    for bid, meta in pool["baskets"].items():
        members = meta["members"]
        assert members, f"{bid} has no active members"
        assert not (seen & set(members)), f"{bid} overlaps earlier live buckets"
        seen.update(members)


def test_quarterly_admission_min_elig_6_live_vs_8_default(monkeypatch, tmp_path):
    calendar = pd.bdate_range("2024-01-02", periods=280).strftime("%Y-%m-%d").tolist()
    q_target = "2025Q1"
    q_start = next(d for d in calendar if sb_engine.quarter_label(d) == q_target)
    rng = np.random.default_rng(7)
    qqq_ret = rng.normal(0.0, 0.01, len(calendar))
    high_vol_ret = rng.normal(0.0, 0.03, len(calendar))

    # Default sb_engine.compute_quarterly_admission keeps min_elig=8 and reason="n_elig_lt_8"
    adm_default_7 = sb_engine.compute_quarterly_admission(
        calendar, high_vol_ret, qqq_ret, {q_start: 7}, quarters=(q_target,),
    )[q_target]
    assert adm_default_7["status"] == "REJECTED"
    assert adm_default_7["reason"] == "n_elig_lt_8"

    # Weekly live pipeline uses LIVE_ADMISSION_MIN_ELIG=6: n_elig=6 passes, n_elig=5 rejects with n_elig_lt_6
    pool = {
        "baskets": {
            "b_pass6": {"label_zh": "达标6", "members": list("ABCDEF")},
            "b_fail5": {"label_zh": "不足5", "members": list("GHIJK")},
        },
        "dual_map": {},
    }
    closes = {s: np.cumprod(1.0 + high_vol_ret) for s in "ABCDEFGHIJK"}
    monkeypatch.setattr(weekly, "build_live_main20_pool", lambda _: pool)
    monkeypatch.setattr(sb_engine, "load_sb_shared_market", lambda *_, **__: {
        "calendar": calendar, "causal_adj_close_matrix": closes,
        "spy_ret": qqq_ret, "qqq_ret": qqq_ret, "last_price_date": {},
    })

    def fake_capped(shared, *, basket_id, members, dual_map, require_full):
        n_elig = 6 if basket_id == "b_pass6" else 5
        return {
            "rebal_n_elig": {q_start: n_elig},
            "rebal_members": {q_start: list(members)},
            "b_ret": high_vol_ret,
            "dd_gate": np.ones(len(calendar)),
            "crowd": np.full(len(calendar), 5.0),
            "joint_valid": np.ones(len(calendar), dtype=bool),
        }

    monkeypatch.setattr(sb_engine, "build_basket_capped_series", fake_capped)
    res = weekly.build_main20_weekly(tmp_path)
    assert res["admission"]["b_pass6"][q_target]["status"] == "ADMITTED"
    assert res["admission"]["b_pass6"][q_target]["reason"] == "pass"
    assert res["admission"]["b_fail5"][q_target]["status"] == "REJECTED"
    assert res["admission"]["b_fail5"][q_target]["reason"] == "n_elig_lt_6"


@pytest.mark.parametrize("issue", [None, "empty", "overlap"])
def test_live_members_use_registry_and_gate_empty_or_overlapping_buckets(monkeypatch, live_db, issue):
    def forbidden(*args, **kwargs):
        pytest.fail("weekly computation must not read the frozen pool")

    def members(bid, *, scope, db_path):
        assert scope == "active" and db_path == live_db
        i = weekly.MAIN_20_IDS.index(bid)
        symbols = ["S0" if issue == "overlap" and i == 1 else f"S{i}"]
        return {"label_zh": f"实时主题 {i}", "members": [] if issue == "empty" and i == 1 else symbols}

    monkeypatch.setattr(sb_engine, "load_pool", forbidden)
    monkeypatch.setattr(weekly, "get_basket_members", members)
    if issue:
        with pytest.raises(weekly.WeeklyGateError, match=weekly.MAIN_20_IDS[1]):
            weekly.build_live_main20_pool(live_db)
    else:
        pool = weekly.build_live_main20_pool(live_db)
        assert tuple(pool["baskets"]) == weekly.LIVE_CORE_IDS
        assert len(pool["baskets"]) == 29
        assert pool["baskets"][weekly.LIVE_CORE_IDS[1]] == {"label_zh": "实时主题 1", "members": ["S1"]}
        assert {"SPY", "QQQ", "SOXX", "S28"} <= pool["wanted_syms"]


def test_como_scores_match_all_seven_benchmark_arrays(benchmark_full):
    assert len(benchmark_full["baskets"]) == 7
    for code, b in benchmark_full["baskets"].items():
        score, composite = weekly.compute_como_scores(b["como20_corr"], b["dd_gate"], b["crowd"])
        assert np.array_equal(score, b["s_como"], equal_nan=True), code
        assert np.array_equal(composite, b["crowd_4d_hi"], equal_nan=True), code


def test_como_uses_rebalance_members_and_clears_empty_rebalance(monkeypatch, tmp_path):
    calendar = pd.bdate_range("2026-12-01", periods=32).strftime("%Y-%m-%d").tolist()
    rng = np.random.default_rng(46)
    spy = rng.normal(0, .01, len(calendar))
    returns = {s: spy * .8 + rng.normal(0, .01, len(calendar)) for s in "ABCDE"}
    closes = {s: np.cumprod(1 + r) for s, r in returns.items()}
    series = {
        "rebal_n_elig": {calendar[1]: 4, calendar[23]: 0, calendar[26]: 3, calendar[28]: 4},
        "rebal_members": {calendar[1]: list("ABCD"), calendar[26]: list("ABC"), calendar[28]: list("ABCE")},
        "b_ret": spy, "dd_gate": np.ones(len(calendar)), "crowd": np.full(len(calendar), 5.0),
        "joint_valid": np.r_[np.ones(len(calendar) - 1, dtype=bool), False],
    }
    pool = {"baskets": {"demo": {"label_zh": "示例", "members": list("ABCDE")}}, "dual_map": {}}
    monkeypatch.setattr(weekly, "build_live_main20_pool", lambda _: pool)
    monkeypatch.setattr(sb_engine, "load_sb_shared_market", lambda *_, **__: {
        "calendar": calendar, "causal_adj_close_matrix": closes, "spy_ret": spy, "qqq_ret": spy,
    })

    def capped(*args, require_full, **kwargs):
        assert require_full is False
        return series

    monkeypatch.setattr(sb_engine, "build_basket_capped_series", capped)
    result = weekly.build_main20_weekly(tmp_path)["baskets"]["demo"]

    def manual_corr(end, symbols):
        window = slice(end - 19, end + 1)
        x = np.column_stack([np.ones(20), spy[window]])
        y = np.column_stack([returns[s][window] for s in symbols])
        residual = y - x @ np.linalg.lstsq(x, y, rcond=None)[0]
        return np.corrcoef(residual.T)[np.triu_indices(len(symbols), k=1)].mean()

    corr = result["como20_corr"]
    assert result["como20_n_valid"][20:].tolist() == [4] * 3 + [0] * 3 + [3] * 2 + [4] * 4
    assert np.isnan(corr[23:28]).all()
    assert corr[22] == pytest.approx(manual_corr(22, "ABCD"), abs=1e-12)
    assert corr[30] == pytest.approx(manual_corr(30, "ABCE"), abs=1e-12)
    assert not result["joint_valid"][-1]


def test_capped_series_can_keep_history_when_latest_crowding_is_missing():
    calendar = pd.bdate_range("2024-01-01", periods=710).strftime("%Y-%m-%d").tolist()
    symbols = list("ABCDEFGH")
    prices = np.linspace(10.0, 20.0, len(calendar))
    dv = np.r_[np.full(len(calendar) - 1, 1e6), np.nan]
    shared = {
        "calendar": calendar, "n_days": len(calendar), "all_syms": set(symbols),
        "causal_cum_bars_matrix": {s: 50 + np.arange(len(calendar)) for s in symbols},
        "causal_adj_close_matrix": {s: prices for s in symbols},
        "causal_mcap_matrix": {s: np.full(len(calendar), 1e9) for s in symbols},
        "raw_mcap_dates": {s: calendar for s in symbols},
        "on_ret_matrix": {s: np.full(len(calendar), .001) for s in symbols},
        "dv_matrix": {s: dv for s in symbols},
        "rev_matrix": {s: np.full(len(calendar), 1e8) for s in symbols},
        "mkt_tot_dv": np.full(len(calendar), 1e9),
        "spy_ret": np.zeros(len(calendar)),
    }
    result = sb_engine.build_basket_capped_series(
        shared, basket_id="demo", members=symbols, dual_map={}, require_full=False,
    )
    assert result["joint_valid"][-2] and not result["joint_valid"][-1]


@pytest.mark.parametrize(("state", "como", "dd", "vol", "expected"), [
    ("CROWDED", 6.0, .15, 7.0, ("HOT", ())),
    ("CROWDED", 5.9999, .149999, 7.0, (None, ())),
    ("PULLBACK_HIGHVOL", 6.0, .15, 7.0, ("E7_S", ("deep_dd",))),
    ("PULLBACK_HIGHVOL", 6.0, .15, 6.9999, ("E7_S", ())),
    ("PULLBACK_HIGHVOL", 5.9999, .15, 7.0, ("EDGE", ("e7_a",))),
    ("PULLBACK_HIGHVOL", None, .15, 7.0, ("EDGE", ("e7_como_na",))),
    ("NORMAL", None, .15, 7.0, ("EDGE", ())),
    ("NORMAL", None, .149999, 7.0, (None, ())),
    ("NORMAL", None, .15, 6.9999, (None, ())),
    ("PULLBACK_HIGHVOL", None, None, None, (None, ())),
])
def test_classify_week_day_at_full_precision(state, como, dd, vol, expected):
    assert weekly.classify_week_day(state, como, dd, vol) == expected


def _day(day, state="NORMAL", como=None, admission="ADMITTED", valid=True, dd60=.05, d_vol=3.0):
    return {
        "day": day, "state_code": state, "s_como": como, "admission": admission,
        "valid": valid, "dd60": dd60, "d_vol": d_vol,
    }


def test_week_checks_each_days_admission_and_lets_na_benchmarks_through():
    result = weekly.summarize_week([
        _day("2025-03-31", "PULLBACK_HIGHVOL", 6.4, "REJECTED"),
        _day("2025-04-04"),
    ], is_benchmark=False, asof_valid=True)
    assert result["signal"]["cls"] is None
    assert result["signal"]["eligible_at_as_of"]
    assert result["counts"]["unadmitted_triggered"]

    result = weekly.summarize_week([
        _day("2026-12-07", "PULLBACK_HIGHVOL", 6.4, "NA"),
    ], is_benchmark=True, asof_valid=True)
    assert result["signal"]["cls"] == "E7_S"
    assert result["signal"]["eligible_at_as_of"] and result["signal"]["active_at_as_of"]


def test_week_keeps_earlier_hit_when_latest_is_missing():
    result = weekly.summarize_week([
        _day("2026-12-08", "PULLBACK_HIGHVOL", 6.4, dd60=.15, d_vol=7),
        _day("2026-12-10", "PULLBACK_HIGHVOL", 6.2),
        _day("2026-12-11", "CROWDED", 9.8, valid=False),
    ], is_benchmark=False, asof_valid=False)
    assert result["counts"]["unknown_asof"]
    assert result["signal"] == {
        "cls": "E7_S", "n_hit_days": 2, "last_hit_day": "2026-12-10",
        "active_at_as_of": None, "asof_valid": False, "eligible_at_as_of": True,
        "tags": ["deep_dd"],
    }


def test_week_picks_highest_eligible_class_and_counts_other_observations():
    result = weekly.summarize_week([
        _day("2026-12-07", "CROWDED", 5),
        _day("2026-12-08", "PULLBACK_HIGHVOL", None),
        _day("2026-12-09", "PULLBACK_HIGHVOL", 7),
        _day("2026-12-10", "CROWDED", 7),
        _day("2026-12-11", dd60=.16, d_vol=7.3),
    ], is_benchmark=False, asof_valid=True)
    signal = result["signal"]
    assert signal["cls"] == "HOT" and signal["n_hit_days"] == 1
    assert signal["last_hit_day"] == "2026-12-10" and signal["active_at_as_of"] is False
    assert set(signal["tags"]) == {"also_e7_s", "also_edge"}
    assert result["counts"]["hot_low_como_or_na"] and result["counts"]["e7_a_or_na"]


def test_weekly_payload_rejects_calendar_drift_even_if_as_of_matches(monkeypatch, tmp_path):
    monkeypatch.setattr(engine, "compute_crowding_full", lambda *_, **__: (
        {"baskets": {}}, {"calendar": ["2026-12-10", "2026-12-11"], "baskets": {}},
    ))
    monkeypatch.setattr(weekly, "build_main20_weekly", lambda _: {
        "calendar": ["2026-12-09", "2026-12-11"],
    })
    with pytest.raises(weekly.WeeklyGateError, match="calendar"):
        weekly.build_weekly_payload(tmp_path)


def test_live_payload_matches_benchmarks_and_compares_prior_members(live_db):
    previous_calls = []
    bid = weekly.MAIN_20_IDS[0]
    old_symbols = ["EXAMPLE"]  # one artificial removal, plus all current members added

    def previous(as_of):
        previous_calls.append(as_of)
        return {"members": {bid: {"symbols": old_symbols}}}

    payload, summary = weekly.build_weekly_payload(live_db, prev_summary_loader=previous)
    legacy = engine.compute_crowding_payload(live_db)
    assert previous_calls == [payload["as_of"]] == [legacy["as_of"]]
    assert [p["id"] for p in payload["partitions"]] == ["MAIN_20", "BENCHMARK_7"]
    assert "核心 29 桶" in payload["partitions"][0]["label"]
    assert "9 只起单股封顶 12%，不足 9 只等权" in payload["partitions"][0]["label"]
    assert payload["partitions"][0]["codes"] == list(weekly.LIVE_CORE_IDS)
    assert len(payload["baskets"]) == len(summary["signals"]) == 36
    assert {c: payload["baskets"][c] for c in legacy["baskets"]} == legacy["baskets"]
    assert payload["weekly"]["signals"] == summary["signals"]
    assert summary["members"][bid]["sha256"] == sb_engine._members_sha256(summary["members"][bid]["symbols"])
    assert summary["member_changes"] == {
        bid: {"added": summary["members"][bid]["symbols"], "removed": old_symbols},
    }
    assert all(summary["admission"][c]["status"] == "NA" for c in legacy["baskets"])
    assert "crowding_raw" not in payload["baskets"][bid]["latest"]
    assert "bucket_stats" not in payload["baskets"][bid]
    stale = summary["stale_members"]
    assert isinstance(stale, list)
    assert payload["weekly"]["stale_members"] == stale
    for entry in stale:
        assert set(entry) == {"symbol", "last_date", "baskets"}
        assert isinstance(entry["symbol"], str) and entry["symbol"]
        assert entry["last_date"] is None or (isinstance(entry["last_date"], str) and entry["last_date"] < summary["as_of"])
        assert isinstance(entry["baskets"], list) and entry["baskets"]
        assert set(entry["baskets"]).issubset(weekly.MAIN_20_IDS)
    json.dumps(payload, allow_nan=False)
    json.dumps(summary, allow_nan=False)
    msg = weekly.render_weekly_message(summary)
    assert len(msg) <= 3500
    assert ("行情停更成员" in msg) == bool(stale)


def _message_summary():
    return {
        "as_of": "2026-12-11", "signals": {}, "baskets": {},
        "counts": dict.fromkeys(("unknown_asof", "hot_low_como_or_na", "e7_a_or_na", "unadmitted_triggered"), 0),
    }


def test_message_quiet_and_unknown_count():
    summary = _message_summary()
    quiet = weekly.render_weekly_message(summary)
    assert "本周无重点信号" in quiet and "UNKNOWN 0 组" in quiet
    summary["counts"]["unknown_asof"] = 2
    assert "UNKNOWN 2 组" in weekly.render_weekly_message(summary)


def test_message_renders_stale_members_in_quiet_and_active_modes_and_truncates_over_five():
    summary = _message_summary()
    # Missing stale_members key (legacy archive) renders cleanly without stale line
    assert "行情停更成员" not in weekly.render_weekly_message(summary)

    # Quiet mode with >5 stale members shows first 5 + 等 N 只
    summary["stale_members"] = [
        {"symbol": f"SYM_{i}", "last_date": f"2026-12-0{i}" if i < 6 else None, "baskets": ["b1"]}
        for i in range(1, 8)
    ]
    quiet = weekly.render_weekly_message(summary)
    assert "行情停更成员 7 只：SYM\\_1(2026-12-01)、SYM\\_2(2026-12-02)、SYM\\_3(2026-12-03)、SYM\\_4(2026-12-04)、SYM\\_5(2026-12-05) 等 7 只" in quiet
    assert "本周无重点信号" in quiet

    # Active-signal mode also renders stale_members line and respects max_len
    summary["baskets"]["T01"] = {"name": "电力"}
    summary["signals"]["T01"] = {
        "cls": "HOT", "last_hit_day": "2026-12-11", "active_at_as_of": True,
        "n_hit_days": 1, "tags": [], "eligible_at_as_of": True,
    }
    active = weekly.render_weekly_message(summary)
    assert "行情停更成员 7 只：" in active and "真过热" in active
    assert len(weekly.render_weekly_message(summary, max_len=120)) <= 120


def test_message_uses_only_eligible_week_hits_and_full_escaped_lines():
    summary = _message_summary()
    for i in range(27):
        code = f"T{i:02d}"
        summary["baskets"][code] = {"name": "主题_" + code + "*" * 160}
        summary["signals"][code] = {
            "cls": ("HOT", "E7_S", "EDGE")[i % 3], "last_hit_day": "2026-12-08",
            "active_at_as_of": i != 0, "n_hit_days": 1, "tags": [], "eligible_at_as_of": i != 0,
        }
    summary["baskets"]["REJECTED"] = {"name": "不应入栏"}
    summary["signals"]["REJECTED"] = weekly.summarize_week([
        _day("2026-12-11", "CROWDED", 7.0, "REJECTED"),
    ], is_benchmark=False, asof_valid=True)["signal"]

    full = weekly.render_weekly_message(summary, max_len=20_000)
    bounded = weekly.render_weekly_message(summary)
    assert len(bounded) <= 3500
    assert "主题\\_T00" in bounded  # eligible when it hit, despite being ineligible at week's end
    assert "不应入栏" not in full
    lines = bounded.splitlines()
    assert all(line in full.splitlines() for line in lines[:-1])
    shown = sum(line.startswith("• ") for line in lines)
    assert lines[-1] == f"其余 {27 - shown} 组见附件"


def test_weekly_dashboard_renders_all_partitions_and_clicks_through_sparse_buckets(tmp_path):
    import shutil
    import subprocess

    from backtest.theme_crowding.dashboard import render_dashboard_html
    from tests.test_theme_crowding import _make_sample_dashboard_payload

    if shutil.which("node") is None:
        pytest.skip("Node is required for the dashboard DOM test")
    payload = _make_sample_dashboard_payload(include_como=True)
    benchmark_codes = list(payload["baskets"])
    admit = dict.fromkeys(benchmark_codes, {"status": "NA"})
    demo, single, empty = weekly.MAIN_20_IDS[:3]
    sox = payload["baskets"]["SOX"]
    series = [
        {**row, "nav_ytd": row["nav_2026"], "s_como": None}
        for row in sox["series"]
    ]
    for code in weekly.MAIN_20_IDS:
        state = "UNKNOWN" if code == empty else "CROWDED"
        payload["baskets"][code] = {
            "name": code, "kind": "main20", "series": [] if code == empty else series[:1] if code == single else series,
            "latest": {
                "state_code": state, "state_label": state, "crowding": None if code == empty else 9.7,
                "s_como": None if code == empty else 7.8, "n_active": 9, "rebalance_date": "2026-10-01",
            },
            "constituents_top": [{"symbol": "AA", "rebalance_weight_pct": 11.0}],
        }
        admit[code] = {"status": "REJECTED" if code == single else "ADMITTED", "quarter": "2026Q4",
                       "n_elig": 9, "vol_252": .24, "vol_threshold": .2}

    payload.update(
        partitions=[
            {"id": "MAIN_20", "label": "核心 29 桶（季度准入·9 只起单股封顶 12%，不足 9 只等权·按本周成员回算）", "codes": list(weekly.LIVE_CORE_IDS)},
            {"id": "BENCHMARK_7", "label": "原 7 基准", "codes": benchmark_codes},
        ],
        admission=admit,
        weekly={
            "signals": {demo: {"cls": "E7_S", "n_hit_days": 1, "last_hit_day": "2026-11-25", "active_at_as_of": False}},
            "counts": {"unknown_asof": 1, "unadmitted_triggered": 1},
            "members": {c: {"n": 9} for c in weekly.MAIN_20_IDS},
        },
    )
    html = render_dashboard_html(payload)
    assert all(code in html for code in (*benchmark_codes, *weekly.MAIN_20_IDS))
    script = tmp_path / "weekly.js"
    script.write_text(html.split("<script>", 1)[1].split("</script>", 1)[0], encoding="utf-8")
    subprocess.run(["node", "--check", str(script)], check=True, capture_output=True)

    harness = tmp_path / "clicks.js"
    harness.write_text(r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const elements = {};
const point = (...args) => assert(args.every(Number.isFinite), args);
function getElementById(id) {
  if (!elements[id]) {
    elements[id] = {
      innerHTML: '', textContent: '', style: {}, listeners: {}, offsetWidth: 100,
      addEventListener(name, fn) { this.listeners[name] = fn; },
      querySelectorAll(selector) {
        if (selector !== '.strip-item') return [];
        return Array.from(this.innerHTML.matchAll(/data-code="([^"]+)"/g), ([_, code]) => ({
          getAttribute() { return code; },
          addEventListener(name, fn) { elements['click:' + code] = fn; },
        }));
      },
      getBoundingClientRect() { return { left: 0, width: 800, height: 340 }; },
      getContext() {
        const context = {
          moveTo: point, lineTo: point, fillRect: point, arc: point,
          fillText(label, ...coords) { point(...coords); assert.doesNotMatch(String(label), /NaN|Infinity/); },
        };
        return new Proxy(context, { get: (obj, key) => obj[key] || (() => {}) });
      },
    };
  }
  return elements[id];
}
const window = { scrollTo() {}, addEventListener() {} };
const document = { getElementById, querySelectorAll() { return []; } };
const ctx = vm.createContext({ document, window });
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const [demo, single, empty] = process.argv.slice(3);
assert.match(elements.termTitle.textContent, /SOX/);
const html = elements.overviewBody.innerHTML;
assert.match(html, /核心 29 桶/);
assert.match(html, /原 7 基准/);
assert.match(html, /未准入/);
assert.equal((html.match(/onclick="selectBasket/g) || []).length, 36);
const banner = elements.actionBanner.innerHTML;
assert.match(banner, /S 级错杀/);
assert.match(banner, /UNKNOWN 1 组/);
assert.match(banner, new RegExp(demo));
assert.doesNotMatch(banner, new RegExp(single + '|今日新触发|红灯\\+高抱团'));
elements['click:' + demo]();
assert.match(elements.termTitle.textContent, new RegExp(demo));
assert.match(elements.termSubtitle.textContent, /已准入/);
assert.match(elements.constBody.innerHTML, /11\.00%/);
assert.equal(elements.bucketCard.hidden, true);
assert.equal(elements.episodeCard.hidden, true);
vm.runInContext("toggleSubKey('s_como')", ctx);
elements['click:' + single]();
elements.crowdChart.listeners.mousemove({ clientX: 40 });
assert.match(elements.termSubtitle.textContent, /1 个交易日/);
assert.match(elements.chartTooltip.innerHTML, /2026-11-20/);
elements['click:' + empty]();
elements.crowdChart.listeners.mousemove({ clientX: 40 });
assert.equal(elements.chartTooltip.style.display, 'none');
assert.match(elements.termSubtitle.textContent, /暂无有效读数/);
assert.match(elements.termStateBadge.textContent, /UNKNOWN/);
elements['click:MEMORY']();
assert.match(elements.termTitle.textContent, /MEMORY/);
assert.match(elements.termTableBody.innerHTML, /440\/500/);
assert.equal(elements.bucketCard.hidden, false);
assert.equal(elements.episodeCard.hidden, false);
assert.equal(elements.actionBanner.innerHTML, banner);
""", encoding="utf-8")
    result = subprocess.run(
        ["node", str(harness), str(script), demo, single, empty], capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_benchmark_lagging_and_empty_baskets_degrade_to_unknown(monkeypatch, tmp_path):
    import sqlite3

    from tests.test_theme_crowding_full import _build_synthetic_market_db

    db_path = tmp_path / "syn_market.db"
    meta = _build_synthetic_market_db(db_path, n_days=740)
    dates = meta["dates"]
    as_of = dates[-1]
    prev_day = dates[-2]

    # Make XLF lag by 1 day (WBD is XLF's sole member; detach WBD from QQQ so only XLF lags)
    # and SOX have zero valid days.
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM fmp_etf_holdings_snapshot WHERE basket = 'QQQ' AND symbol = 'WBD'")
    conn.execute("DELETE FROM fmp_fund_disclosure_holdings WHERE basket_symbol = 'QQQ' AND symbol = 'WBD'")
    conn.execute("DELETE FROM daily_price WHERE symbol = 'WBD' AND date = ?", (as_of,))
    conn.execute("DELETE FROM historical_market_cap WHERE symbol = 'WBD' AND date = ?", (as_of,))
    conn.execute("DELETE FROM fmp_etf_holdings_snapshot WHERE basket = 'SOX'")
    conn.execute("DELETE FROM fmp_fund_disclosure_holdings WHERE basket_symbol = 'SOXX'")
    conn.execute(
        "INSERT INTO fmp_etf_holdings_snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("SOX", "2026-07-13", 0, "NO_DATA", "NO_DATA", "No Data", 100.0, 0.0, "2026-07-13", 1, "ok", None),
    )
    conn.commit()
    conn.close()

    # Default require_full=True must still fail loudly.
    with pytest.raises(ValueError):
        engine.compute_crowding_full(db_path, strict_pit_disclosures=False)

    payload, full = engine.compute_crowding_full(
        db_path, strict_pit_disclosures=False, require_full=False,
    )
    json.dumps(payload, allow_nan=False)

    # SOX: zero valid days -> empty shell with UNKNOWN latest
    sox = payload["baskets"]["SOX"]
    assert sox["valid_start"] is None and sox["valid_end"] is None and sox["n_valid_days"] == 0
    assert sox["bucket_stats"] == [] and sox["episodes_ge8"] == [] and sox["series"] == []
    assert sox["constituents_top"] == [] and sox["constituents_total_count"] == 0
    assert sox["latest"]["date"] == as_of
    assert sox["latest"]["state_code"] == "UNKNOWN" and sox["latest"]["state_label"] == "UNKNOWN"
    assert sox["latest"]["dual_action_is_alert"] is False and sox["latest"]["dual_action_is_new"] is False
    for key in (
        "crowding", "crowding_raw", "d_ret", "d_vol", "d_val",
        "s_mom", "s_exvol", "s_dvshare", "s_turn", "s_val",
        "dd_gate", "dd60_pct", "sp_pct", "s_como", "como20_corr",
        "crowd_4d_hi", "val_window_days", "como_is_high",
        "dual_action_code", "dual_action_label", "dual_action_tier", "dual_action_hint",
    ):
        assert sox["latest"][key] is None, f"SOX latest[{key}] should be None"
    assert not full["baskets"]["SOX"]["valid"].any()
    assert len(full["baskets"]["SOX"]["states"]) == len(dates)
    assert full["baskets"]["SOX"]["states"][-1] == "UNKNOWN"

    # XLF: valid up to prev_day, lagging on as_of -> historical retained, latest strictly UNKNOWN
    xlf = payload["baskets"]["XLF"]
    assert xlf["valid_end"] == prev_day and xlf["n_valid_days"] > 0 and len(xlf["series"]) > 0
    assert xlf["latest"]["date"] == as_of
    assert xlf["latest"]["state_code"] == "UNKNOWN" and xlf["latest"]["state_label"] == "UNKNOWN"
    assert xlf["latest"]["dual_action_is_alert"] is False and xlf["latest"]["dual_action_is_new"] is False
    for key in (
        "crowding", "crowding_raw", "d_ret", "d_vol", "d_val",
        "s_mom", "s_exvol", "s_dvshare", "s_turn", "s_val",
        "dd_gate", "dd60_pct", "sp_pct", "s_como", "como20_corr",
        "crowd_4d_hi", "val_window_days", "como_is_high",
        "dual_action_code", "dual_action_label", "dual_action_tier", "dual_action_hint",
    ):
        assert xlf["latest"][key] is None, f"XLF latest[{key}] should be None"
    assert full["baskets"]["XLF"]["valid"][-2] and not full["baskets"]["XLF"]["valid"][-1]

    # equal_basket_regime_summary skips empty-bucket_stats SOX and remains valid JSON
    summary_codes = {row["code"] for row in payload["equal_basket_regime_summary"]}
    assert "SOX" not in summary_codes and "XLF" in summary_codes

    # Verify build_weekly_payload degrades smoothly, counts unknown_asof=2, and keeps earlier week hit on XLF
    real_full = engine.compute_crowding_full

    def fake_compute_full(*args, **kwargs):
        p, f = real_full(*args, **kwargs)
        # Inject an earlier valid hit on prev_day (same week) for lagging XLF
        f["baskets"]["XLF"]["states"][-2] = "CROWDED"
        f["baskets"]["XLF"]["s_como"][-2] = 7.5
        return p, f

    monkeypatch.setattr(engine, "compute_crowding_full", fake_compute_full)
    monkeypatch.setattr(weekly, "build_main20_weekly", lambda _: {
        "calendar": list(dates), "baskets": {}, "admission": {},
    })
    w_payload, w_summary = weekly.build_weekly_payload(db_path)
    json.dumps(w_payload, allow_nan=False)
    json.dumps(w_summary, allow_nan=False)
    assert w_summary["counts"]["unknown_asof"] == 2
    assert w_summary["signals"]["SOX"]["cls"] is None
    assert w_summary["signals"]["SOX"]["asof_valid"] is False
    assert w_summary["signals"]["XLF"]["asof_valid"] is False
    # If prev_day is in the same ISO week as as_of, the earlier hit is preserved
    from datetime import date as _date
    if _date.fromisoformat(prev_day).isocalendar()[:2] == _date.fromisoformat(as_of).isocalendar()[:2]:
        assert w_summary["signals"]["XLF"]["cls"] == "HOT"
        assert w_summary["signals"]["XLF"]["last_hit_day"] == prev_day
        assert w_summary["signals"]["XLF"]["active_at_as_of"] is None


def test_weekly_dashboard_handles_empty_sox_and_lagging_benchmark(tmp_path):
    import shutil
    import subprocess

    from backtest.theme_crowding.dashboard import render_dashboard_html
    from tests.test_theme_crowding import _make_sample_dashboard_payload

    if shutil.which("node") is None:
        pytest.skip("Node is required for the dashboard DOM test")

    payload = _make_sample_dashboard_payload(include_como=True)
    benchmark_codes = list(payload["baskets"])
    as_of = payload["as_of"]

    # Empty shell SOX (zero valid days)
    sox_unknown = engine._unknown_latest(as_of)
    payload["baskets"]["SOX"].update(
        valid_start=None, valid_end=None, n_valid_days=0, n_members=0,
        latest=sox_unknown, bucket_stats=[], episodes_ge8=[],
        constituents_top=[], constituents_total_count=0, series=[],
    )
    payload["equal_basket_regime_summary"] = [
        r for r in payload["equal_basket_regime_summary"] if r["code"] != "SOX"
    ]

    # Lagging XLF (has history up to earlier valid_end, latest UNKNOWN)
    payload["baskets"]["XLF"]["valid_end"] = "2026-11-24"
    payload["baskets"]["XLF"]["latest"] = engine._unknown_latest(as_of)

    admit = dict.fromkeys(benchmark_codes, {"status": "NA"})
    for code in weekly.MAIN_20_IDS:
        payload["baskets"][code] = {
            "name": code, "kind": "main20", "series": [],
            "latest": {
                "state_code": "UNKNOWN", "state_label": "UNKNOWN", "crowding": None,
                "s_como": None, "n_active": 0, "rebalance_date": None,
            },
            "constituents_top": [],
        }
        admit[code] = {"status": "UNKNOWN", "quarter": "2026Q4", "n_elig": 0, "vol_252": None, "vol_threshold": None}

    payload.update(
        partitions=[
            {"id": "MAIN_20", "label": "核心 29 桶", "codes": list(weekly.LIVE_CORE_IDS)},
            {"id": "BENCHMARK_7", "label": "原 7 基准", "codes": benchmark_codes},
        ],
        admission=admit,
        weekly={
            "signals": {c: {"cls": None, "n_hit_days": 0, "last_hit_day": None, "active_at_as_of": None} for c in (*benchmark_codes, *weekly.LIVE_CORE_IDS)},
            "counts": {"unknown_asof": 31, "unadmitted_triggered": 0},
            "members": {c: {"n": 0} for c in weekly.LIVE_CORE_IDS},
        },
    )
    html = render_dashboard_html(payload)
    script = tmp_path / "weekly_unknown.js"
    script.write_text(html.split("<script>", 1)[1].split("</script>", 1)[0], encoding="utf-8")
    subprocess.run(["node", "--check", str(script)], check=True, capture_output=True)

    harness = tmp_path / "clicks_unknown.js"
    harness.write_text(r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const elements = {};
const point = (...args) => assert(args.every(Number.isFinite), args);
function getElementById(id) {
  if (!elements[id]) {
    elements[id] = {
      innerHTML: '', textContent: '', style: {}, listeners: {}, offsetWidth: 100,
      addEventListener(name, fn) { this.listeners[name] = fn; },
      querySelectorAll(selector) {
        if (selector !== '.strip-item') return [];
        return Array.from(this.innerHTML.matchAll(/data-code="([^"]+)"/g), ([_, code]) => ({
          getAttribute() { return code; },
          addEventListener(name, fn) { elements['click:' + code] = fn; },
        }));
      },
      getBoundingClientRect() { return { left: 0, width: 800, height: 340 }; },
      getContext() {
        const context = {
          moveTo: point, lineTo: point, fillRect: point, arc: point,
          fillText(label, ...coords) { point(...coords); assert.doesNotMatch(String(label), /NaN|Infinity/); },
        };
        return new Proxy(context, { get: (obj, key) => obj[key] || (() => {}) });
      },
    };
  }
  return elements[id];
}
const window = { scrollTo() {}, addEventListener() {} };
const document = { getElementById, querySelectorAll() { return []; } };
const ctx = vm.createContext({ document, window });
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);

// scoreColor must return neutral gray #6B7280 for UNKNOWN or non-finite val, never #15803D
assert.equal(vm.runInContext("scoreColor(null, 'UNKNOWN')", ctx), '#6B7280');
assert.equal(vm.runInContext("scoreColor(5.5, 'UNKNOWN')", ctx), '#6B7280');
assert.equal(vm.runInContext("scoreColor(null, 'NEUTRAL')", ctx), '#6B7280');

// Header span must not crash or contain 'null' when SOX has null valid_start/valid_end
assert.doesNotMatch(elements.hdrSpan.textContent, /null|undefined/);
assert.doesNotMatch(elements.btnRangeFull.textContent, /null|undefined/);

// Click through all 36 baskets without any JS error
const allCodes = Object.keys(elements).filter(k => k.startsWith('click:')).map(k => k.slice(6));
assert.equal(allCodes.length, 36);
for (const code of allCodes) {
  elements['click:' + code]();
}

// Empty SOX constituent table shows 无有效数据, no 'null' in val_window_days, and hides episodeCard
elements['click:SOX']();
assert.match(elements.constCountBadge.textContent + elements.constBody.innerHTML, /无有效数据/);
assert.doesNotMatch(elements.termTableBody.innerHTML, /null日窗/);
assert.equal(elements.episodeCard.hidden, true);

// Lagging XLF constituent table shows 截至 2026-11-24 and keeps episodeCard visible
elements['click:XLF']();
assert.match(elements.constTitle.textContent + elements.constCountBadge.textContent, /截至 2026-11-24/);
assert.equal(elements.episodeCard.hidden, false);
""", encoding="utf-8")
    result = subprocess.run(["node", str(harness), str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
