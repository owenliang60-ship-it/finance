"""OWE-35 Single-Bucket 12%-Capped Quarterly-Drift Crowding Engine (Read-Only).

Implements invariants I1-I4 from `docs/plans/2026-11-30-owe35-single-bucket-final.md`:
- I1: Exact member identity verification against `owe35_pool_manifest.json` + live `get_basket_members`,
  zero-overlap checks (`MAIN_20`, `NARROW_11`), `SEMI_5` subset check, and `SOX`/`QQQ` PIT disclosure guards.
- I2: T-1 close fixed-share 12%-capped weighting (`project_capped`), raw unbridged 15-day mcap freshness gate,
  lossless fixed-share intra-quarter drift (`v_i(t) = w_init[i] * P(t) / P0`), and next-day PIT ETF rebalance.
- I3: Unified 12%-capped 5 sub-indicators (`b_ret`, `b_on`, `trn_1d`, `sp_1d`, `dvs_1d` + `dvs_cap_1d` control)
  with strict >= 70% weight coverage fail-closed gating and both 0.5-pt hysteresis & 0.0-pt zero-hysteresis states.
- I4: Strictly ex-ante quarterly admission (`2024Q1..2026Q4`, `N_elig >= 8`, `Vol_252 >= max(Vol_252(QQQ), 20%)`)
  with three-state (`ADMITTED`/`REJECTED`/`UNKNOWN`) fail-closed gating and explicit narrow `vol_only_ref`.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

from backtest.theme_crowding.engine import (
    DD_GATE_LOOKBACK,
    DUAL_CLASS_DV_MAP,
    HYST_CROWD_IN,
    HYST_CROWD_OUT,
    HYST_WARM_IN,
    HYST_WARM_OUT,
    MA_WINDOW,
    MIN_LISTING_BARS,
    PCTILE_WINDOW,
    POST_EMA_SPAN,
    VAL_PCTILE_MAX_WINDOW,
    VAL_PCTILE_MIN_WINDOW,
    VOL_SMOOTH_DAYS,
    VOL_WINDOW,
    _connect_readonly_sqlite,
    compute_dd_gate,
    ema_joint_valid,
    load_baskets_pit,
    load_market_daily_dv,
    load_shared_market,
    roll_pctile_bounded,
    run_hysteresis_states,
    sanitize_symbol_mcap_series,
)
from terminal.prosperity.config import DATE_REMOVING_REPAIRS
from terminal.theme_baskets import get_basket_members

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent / "owe35_pool_manifest.json"
DEFAULT_OVERRIDES_PATH = REPO_ROOT / "config" / "theme_baskets" / "overrides.json"

CAP_WEIGHT = 0.12
MIN_COV_WEIGHT = 0.70
MCAP_LOOKBACK_BARS = 5
RAW_MCAP_MAX_AGE_DAYS = 15

ADMISSION_QUARTERS: Tuple[str, ...] = (
    "2024Q1",
    "2024Q2",
    "2024Q3",
    "2024Q4",
    "2025Q1",
    "2025Q2",
    "2025Q3",
    "2025Q4",
    "2026Q1",
    "2026Q2",
    "2026Q3",
    "2026Q4",
)
ADMISSION_VOL_WINDOW = 252
ADMISSION_MIN_FINITE_BARS = 240
ADMISSION_MIN_ELIG = 8
ADMISSION_ABS_VOL_FLOOR = 0.20

HYST_MAIN: Tuple[float, float, float, float] = (
    HYST_WARM_IN,
    HYST_WARM_OUT,
    HYST_CROWD_IN,
    HYST_CROWD_OUT,
)
HYST_ZERO: Tuple[float, float, float, float] = (8.0, 8.0, 9.0, 9.0)


def _members_sha256(members: Sequence[str]) -> str:
    return hashlib.sha256(",".join(sorted(members)).encode("utf-8")).hexdigest()


def quarter_label(day: str) -> str:
    y = int(day[:4])
    m = int(day[5:7])
    q = (m - 1) // 3 + 1
    return f"{y}Q{q}"


def _days_between(d_later: str, d_earlier: str) -> int:
    return (datetime.strptime(d_later[:10], "%Y-%m-%d") - datetime.strptime(d_earlier[:10], "%Y-%m-%d")).days


def load_dual_class_dv_map(
    conn: sqlite3.Connection,
    pool_syms: Set[str],
    overrides_path: Path = DEFAULT_OVERRIDES_PATH,
) -> Dict[str, List[str]]:
    """Build primary -> [secondary] share-class map for DV merging only.

    Combines `overrides.json` (`kind == 'share_class'`) intersected with `security_master.share_class_of`,
    plus compatible entries from `engine.DUAL_CLASS_DV_MAP` (for ETF PIT holdings like QQQ's GOOGL->GOOG).
    Only secondaries with actual `daily_price` rows are included.
    """
    try:
        doc = json.loads(Path(overrides_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}

    sm_share = dict(
        conn.execute("SELECT symbol, share_class_of FROM security_master WHERE share_class_of IS NOT NULL").fetchall()
    )
    out: Dict[str, List[str]] = {}

    def _add_pair(prim: str, sec: str) -> None:
        if not prim or not sec or prim == sec or "." in sec:
            return
        if prim not in pool_syms:
            return
        has_px = conn.execute("SELECT 1 FROM daily_price WHERE symbol = ? LIMIT 1", (sec,)).fetchone()
        if not has_px:
            return
        out.setdefault(prim, [])
        if sec not in out[prim]:
            out[prim].append(sec)

    for a in doc.get("supplemental_aliases", []) or []:
        if a.get("kind") != "share_class":
            continue
        sec = str(a.get("alias_symbol") or "").strip().upper()
        prim = str(a.get("canonical_symbol") or "").strip().upper()
        if sm_share.get(sec) == prim:
            _add_pair(prim, sec)

    for prim, secs in DUAL_CLASS_DV_MAP.items():
        for sec in secs:
            _add_pair(prim, sec)

    for k in out:
        out[k].sort()
    return out


def load_pool(
    db_path: Path,
    manifest_path: Optional[Path] = None,
    overrides_path: Path = DEFAULT_OVERRIDES_PATH,
) -> dict:
    """Load and cryptographically verify the frozen 20+11+5 theme pool and SOX/QQQ PIT anchors."""
    mpath = DEFAULT_MANIFEST_PATH if manifest_path is None else Path(manifest_path)
    manifest = json.loads(mpath.read_text(encoding="utf-8"))

    groups = manifest["groups"]
    main_ids: List[str] = list(groups["MAIN_20"])
    narrow_ids: List[str] = list(groups["NARROW_11"])
    semi_ids: List[str] = list(groups["SEMI_5"])
    pit_ids: List[str] = list(groups["PIT_ANCHORS"])

    if len(main_ids) != 20 or len(narrow_ids) != 11 or len(semi_ids) != 5 or pit_ids != ["SOX", "QQQ"]:
        raise ValueError(
            f"Unexpected group sizes in manifest: MAIN={len(main_ids)}, NARROW={len(narrow_ids)}, "
            f"SEMI={len(semi_ids)}, PIT={pit_ids}"
        )

    all_theme_ids = main_ids + narrow_ids + semi_ids
    baskets_out: Dict[str, dict] = {}
    for bid in all_theme_ids:
        spec = manifest["baskets"].get(bid)
        if spec is None:
            raise ValueError(f"Basket {bid!r} missing from manifest")
        live = get_basket_members(bid, scope="active", db_path=db_path)
        live_members = sorted(live["members"])
        spec_members = sorted(spec["members"])
        live_sha = _members_sha256(live_members)
        if live_members != spec_members or len(live_members) != int(spec["expected_count"]):
            raise ValueError(
                f"Basket {bid!r} live members mismatch manifest "
                f"(live={len(live_members)}, manifest={len(spec_members)})"
            )
        if live_sha != spec["members_sha256"]:
            raise ValueError(
                f"Basket {bid!r} members_sha256 mismatch: live={live_sha}, manifest={spec['members_sha256']}"
            )
        baskets_out[bid] = {
            "basket_id": bid,
            "label_zh": spec["label_zh"],
            "tier": spec["tier"],
            "group": spec["group"],
            "expected_count": int(spec["expected_count"]),
            "members": live_members,
            "members_sha256": live_sha,
            "pit_basis": "backfill_approximate",
        }

    # Zero-overlap invariants
    seen_main: Set[str] = set()
    for bid in main_ids:
        mset = set(baskets_out[bid]["members"])
        overlap = seen_main & mset
        if overlap:
            raise ValueError(f"MAIN_20 overlap detected in {bid}: {sorted(overlap)}")
        seen_main |= mset

    seen_narrow: Set[str] = set()
    for bid in narrow_ids:
        mset = set(baskets_out[bid]["members"])
        if seen_narrow & mset:
            raise ValueError(f"NARROW_11 internal overlap detected in {bid}: {sorted(seen_narrow & mset)}")
        if seen_main & mset:
            raise ValueError(f"NARROW_11 overlaps MAIN_20 in {bid}: {sorted(seen_main & mset)}")
        seen_narrow |= mset

    semi_parent = set(baskets_out["l1_semiconductor"]["members"])
    for bid in semi_ids:
        extra = set(baskets_out[bid]["members"]) - semi_parent
        if extra:
            raise ValueError(f"SEMI_5 bucket {bid} not subset of l1_semiconductor: extra={sorted(extra)}")

    conn = _connect_readonly_sqlite(db_path)
    try:
        pit_raw = load_baskets_pit(conn)
        pit_anchors: Dict[str, dict] = {}
        for code, fdh_sym, label_zh in (
            ("SOX", "SOXX", "费城半导体指数 (SOX·12%封顶PIT)"),
            ("QQQ", "QQQ", "纳斯达克100指数 (QQQ·12%封顶PIT)"),
        ):
            if code not in pit_raw:
                raise ValueError(f"PIT anchor {code} missing from load_baskets_pit")
            fdh_cnt = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT composition_available_date) "
                    "FROM fmp_fund_disclosure_holdings "
                    "WHERE basket_symbol = ? AND composition_available_date IS NOT NULL",
                    (fdh_sym,),
                ).fetchone()[0]
            )
            snaps = pit_raw[code]["snapshots"]
            if fdh_cnt < 19:
                raise ValueError(f"PIT anchor {code} has only {fdh_cnt} FDH disclosure periods (< 19)")
            if not snaps or snaps[0][0] >= "2022-01-01":
                raise ValueError(f"PIT anchor {code} first disclosure date invalid: {snaps[0][0] if snaps else None}")
            pit_anchors[code] = {
                "basket_id": code,
                "label_zh": label_zh,
                "tier": "pit_etf",
                "group": "PIT_ANCHORS",
                "fdh_period_count": fdh_cnt,
                "first_disclosure_date": snaps[0][0],
                "weekly_pit_start": pit_raw[code]["weekly_pit_start"],
                "snapshots": snaps,
                "all_members": list(pit_raw[code]["all_members"]),
                "all_dv_extra": list(pit_raw[code]["all_dv_extra"]),
                "pit_basis": "pit_fund_disclosure_plus_weekly_snapshot",
            }

        pool_syms: Set[str] = set()
        for b in baskets_out.values():
            pool_syms.update(b["members"])
        for p in pit_anchors.values():
            pool_syms.update(p["all_members"])

        dual_map = load_dual_class_dv_map(conn, pool_syms, overrides_path=overrides_path)
    finally:
        conn.close()

    wanted_syms: Set[str] = set(pool_syms) | {"SPY", "QQQ", "SOXX"}
    for secs in dual_map.values():
        wanted_syms.update(secs)
    for p in pit_anchors.values():
        wanted_syms.update(p["all_dv_extra"])

    return {
        "manifest_as_of": manifest.get("as_of"),
        "groups": {
            "MAIN_20": main_ids,
            "NARROW_11": narrow_ids,
            "SEMI_5": semi_ids,
            "PIT_ANCHORS": pit_ids,
        },
        "baskets": baskets_out,
        "pit_anchors": pit_anchors,
        "dual_map": dual_map,
        "wanted_syms": wanted_syms,
    }


def _collect_ttm_audit_counts(
    conn: sqlite3.Connection,
    symbols: Sequence[str],
    max_cal_date: str,
) -> dict:
    """Count PIT revenue disclosure source categories and quarterly vs semi-annual symbols."""
    if not symbols:
        return {"by_source": {}, "n_quarterly_syms": 0, "n_semiannual_syms": 0}
    marks = ",".join("?" for _ in DATE_REMOVING_REPAIRS)
    removed_dates: Dict[str, Set[str]] = defaultdict(set)
    for sym, orig_date in conn.execute(
        f"SELECT symbol, original_date FROM fundamental_current_archive "
        f"WHERE source_table='income_quarterly' AND reason IN ({marks})",
        DATE_REMOVING_REPAIRS,
    ).fetchall():
        if orig_date:
            removed_dates[sym].add(orig_date[:10])

    sym_marks = ",".join("?" for _ in symbols)
    earn_ann_by_sym: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for sym, fdate, ann_d in conn.execute(
        f"SELECT symbol, fiscal_date, announce_date FROM fmp_earnings "
        f"WHERE symbol IN ({sym_marks}) AND fiscal_date IS NOT NULL AND announce_date IS NOT NULL",
        tuple(symbols),
    ).fetchall():
        f10, a10 = fdate[:10], ann_d[:10]
        if a10 > f10:
            earn_ann_by_sym[sym].append((f10, a10))

    vintage_by_qf: Dict[Tuple[str, str], List[Tuple[str, Optional[str], Optional[str], Optional[float]]]] = defaultdict(list)
    for sym, fdate, obs_at, fil_d, acc_d, payload_str in conn.execute(
        f"SELECT symbol, fiscal_date, observed_at, filing_date, accepted_date, payload "
        f"FROM fundamental_vintage WHERE statement='income' AND symbol IN ({sym_marks}) "
        f"ORDER BY symbol, fiscal_date, observed_at",
        tuple(symbols),
    ).fetchall():
        f10 = fdate[:10]
        try:
            pl = json.loads(payload_str)
        except Exception as exc:
            raise ValueError(f"Corrupt fundamental_vintage payload: {sym} {f10} {obs_at}") from exc
        if not isinstance(pl, dict):
            raise ValueError(f"Corrupt fundamental_vintage payload (non-dict): {sym} {f10} {obs_at}")
        vintage_by_qf[(sym, f10)].append(((obs_at or "")[:10], fil_d, acc_d, pl.get("revenue")))

    q_rows = conn.execute(
        f"SELECT symbol, date, filing_date, accepted_date, revenue "
        f"FROM income_quarterly WHERE symbol IN ({sym_marks}) ORDER BY symbol, date",
        tuple(symbols),
    ).fetchall()

    src_counts = {"filing_or_accepted": 0, "fmp_earnings_21d": 0, "period_plus_65d": 0}
    fdates_by_sym: Dict[str, Set[str]] = defaultdict(set)
    n_vintage_rows = 0

    def _classify_source(fdate10: str, acc_d: Optional[str], fil_d: Optional[str], sym: str) -> str:
        f_dt = datetime.strptime(fdate10, "%Y-%m-%d")
        min_plausible = (f_dt + timedelta(days=6)).strftime("%Y-%m-%d")
        for cand in (acc_d, fil_d):
            c10 = (cand or "")[:10]
            if len(c10) == 10 and c10 >= min_plausible:
                return "filing_or_accepted"
        for ef_d, ann_d in earn_ann_by_sym.get(sym, []):
            dist = abs((datetime.strptime(ef_d, "%Y-%m-%d") - f_dt).days)
            if dist <= 21 and ann_d >= min_plausible:
                return "fmp_earnings_21d"
        return "period_plus_65d"

    for sym, fdate, fil_d, acc_d, rev in q_rows:
        f10 = fdate[:10]
        if f10 > max_cal_date or f10 in removed_dates.get(sym, set()):
            continue
        v_list = vintage_by_qf.get((sym, f10))
        if v_list:
            for _obs, v_fil, v_acc, v_rev in v_list:
                if v_rev is None or not math.isfinite(float(v_rev)):
                    continue
                n_vintage_rows += 1
                src_counts[_classify_source(f10, v_acc or acc_d, v_fil or fil_d, sym)] += 1
                fdates_by_sym[sym].add(f10)
        else:
            if rev is None or not math.isfinite(float(rev)):
                continue
            src_counts[_classify_source(f10, acc_d, fil_d, sym)] += 1
            fdates_by_sym[sym].add(f10)

    n_q = 0
    n_sa = 0
    for sym, fset in fdates_by_sym.items():
        ordered = sorted(fset)
        if len(ordered) < 2:
            continue
        gaps = [_days_between(ordered[k], ordered[k - 1]) for k in range(1, len(ordered))]
        if gaps and float(np.median(gaps[-4:])) >= 150:
            n_sa += 1
        else:
            n_q += 1

    return {
        "by_source": src_counts,
        "n_vintage_rows": int(n_vintage_rows),
        "n_quarterly_syms": int(n_q),
        "n_semiannual_syms": int(n_sa),
    }


def repair_unit_breaks_causal(
    raw_close: np.ndarray,
    ok_arr: np.ndarray,
    cac_arr: np.ndarray,
    raw_mc_by_idx: Mapping[int, float],
) -> Tuple[np.ndarray, List[int], List[int]]:
    """Causally stitch unaligned split / dirty-quote unit breaks and fill verified true big moves."""
    n = len(raw_close)
    cac_star = np.full(n, np.nan, dtype=float)
    breaks: List[int] = []
    true_moves: List[int] = []
    prev_t: Optional[int] = None
    prev_rc = math.nan
    prev_cac = math.nan
    split_mult = 1.0
    j_mult = 1.0
    for t in range(n):
        rc_t = float(raw_close[t])
        if not (math.isfinite(rc_t) and rc_t > 0.0):
            continue
        if bool(ok_arr[t]) and math.isfinite(float(cac_arr[t])) and float(cac_arr[t]) > 0.0:
            split_mult = float(cac_arr[t]) / rc_t
            cac_star[t] = float(cac_arr[t]) * j_mult
            prev_cac = float(cac_star[t])
        elif prev_t is not None:
            mc_t = raw_mc_by_idx.get(t)
            mc_p = raw_mc_by_idx.get(prev_t)
            is_true = (
                mc_t is not None
                and mc_p is not None
                and mc_t > 0.0
                and mc_p > 0.0
                and abs(math.log((mc_t / mc_p) / (rc_t / prev_rc))) <= 0.10
            )
            if is_true:
                cac_star[t] = prev_cac * (rc_t / prev_rc) if (math.isfinite(prev_cac) and prev_cac > 0.0) else (rc_t * split_mult * j_mult)
                prev_cac = float(cac_star[t])
                true_moves.append(t)
            else:
                j_mult *= prev_rc / rc_t
                cac_star[t] = rc_t * split_mult * j_mult
                prev_cac = float(cac_star[t])
                breaks.append(t)
        prev_t, prev_rc = t, rc_t
    return cac_star, breaks, true_moves


def load_sb_shared_market(
    db_path: Path,
    pool: dict,
    *,
    dedup_ohlcv_after: Optional[str] = None,
) -> dict:
    """Load strictly causal shared matrices for all 36+2 buckets (read-only).

    Uses `engine.load_shared_market(..., strict_pit_disclosures=True)` and replaces `dv_matrix`,
    `mkt_tot_dv`, `spy_ret`, `qqq_ret`, and `raw_mcap_dates` with 100% causal, PriceBook-free arrays
    so zero future split-window information leaks and the zero-shared-kernel verifier matches identically.
    """
    # Symmetric dual-class fill map so both GOOG (theme) and GOOGL (QQQ) fill missing mcap causally
    mcap_fill_map: Dict[str, List[str]] = defaultdict(list)
    for prim, secs in pool["dual_map"].items():
        for sec in secs:
            if sec not in mcap_fill_map[prim]:
                mcap_fill_map[prim].append(sec)
            if prim not in mcap_fill_map[sec]:
                mcap_fill_map[sec].append(prim)
    for prim, secs in DUAL_CLASS_DV_MAP.items():
        for sec in secs:
            if sec not in mcap_fill_map[prim]:
                mcap_fill_map[prim].append(sec)
            if prim not in mcap_fill_map[sec]:
                mcap_fill_map[sec].append(prim)
    fill_map_dict = {k: sorted(v) for k, v in mcap_fill_map.items()}

    conn = _connect_readonly_sqlite(db_path)
    try:
        shared = load_shared_market(
            conn,
            db_path,
            set(pool["wanted_syms"]),
            strict_pit_disclosures=True,
            mcap_fill_map=fill_map_dict,
        )
        all_syms: Set[str] = shared["all_syms"]
        calendar: List[str] = shared["calendar"]
        n_days: int = shared["n_days"]
        cal_idx: Dict[str, int] = shared["cal_idx"]
        ok_map: Dict[str, np.ndarray] = shared["causal_prev_close_ok"]
        cac_map: Dict[str, np.ndarray] = shared["causal_adj_close_matrix"]

        # 1. Load raw close/volume & historical_market_cap first so true big moves keep DV & stay out of suspect_dates
        sym_marks = ",".join("?" for _ in all_syms)
        causal_dv: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_close_mat: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_open_mat: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_vol_mat: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        causal_suspect_dates: Dict[str, Set[str]] = defaultdict(set)
        on_ret_map: Dict[str, np.ndarray] = shared["on_ret_matrix"]
        prev_ohlcv: Dict[str, Optional[Tuple[float, float, float, float, float]]] = {}
        last_price_date: Dict[str, str] = {}
        for sym, d, o, h, l, c, v in conn.execute(
            f"SELECT symbol, date, open, high, low, close, volume FROM daily_price "
            f"WHERE symbol IN ({sym_marks}) ORDER BY symbol, date",
            tuple(all_syms),
        ).fetchall():
            idx = cal_idx.get(d)
            if idx is None or c is None or not math.isfinite(float(c)) or float(c) <= 0:
                continue
            fc = float(c)
            fo = float(o) if (o is not None and math.isfinite(float(o))) else math.nan
            fh = float(h) if (h is not None and math.isfinite(float(h))) else math.nan
            fl = float(l) if (l is not None and math.isfinite(float(l))) else math.nan
            fv = float(v) if (v is not None and math.isfinite(float(v))) else math.nan
            ohlcv_pos = (
                math.isfinite(fo) and fo > 0.0
                and math.isfinite(fh) and fh > 0.0
                and math.isfinite(fl) and fl > 0.0
                and fc > 0.0
                and math.isfinite(fv) and fv > 0.0
            )
            cur_ohlcv = (fo, fh, fl, fc, fv) if ohlcv_pos else None
            if (
                dedup_ohlcv_after is not None
                and d > dedup_ohlcv_after
                and cur_ohlcv is not None
                and prev_ohlcv.get(sym) == cur_ohlcv
            ):
                causal_suspect_dates[sym].add(d)
                if sym in on_ret_map:
                    on_ret_map[sym][idx] = np.nan
                continue
            prev_ohlcv[sym] = cur_ohlcv
            raw_close_mat[sym][idx] = fc
            if math.isfinite(fo) and fo > 0.0:
                raw_open_mat[sym][idx] = fo
            if math.isfinite(fv) and fv >= 0.0:
                raw_vol_mat[sym][idx] = fv
            if fc > 0.0 and math.isfinite(fv) and fv > 0.0:
                last_price_date[sym] = d

        # 2. Repair unit breaks & fill verified true big moves into continuous `cac_star`
        mcap_raw: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
        raw_mc_by_idx: Dict[str, Dict[int, float]] = defaultdict(dict)
        for sym, d, mc in conn.execute(
            f"SELECT symbol, date, market_cap FROM historical_market_cap "
            f"WHERE symbol IN ({sym_marks}) AND market_cap > 0 ORDER BY symbol, date",
            tuple(all_syms),
        ).fetchall():
            fmc = float(mc)
            mcap_raw[sym].append((d, fmc))
            if d in cal_idx:
                raw_mc_by_idx[sym][cal_idx[d]] = fmc

        cac_star_map: Dict[str, np.ndarray] = {}
        unit_breaks_map: Dict[str, List[str]] = {}
        n_bad_open_causal = 0
        for sym in all_syms:
            star, brks, trues = repair_unit_breaks_causal(raw_close_mat[sym], ok_map[sym], cac_map[sym], raw_mc_by_idx.get(sym, {}))
            cac_star_map[sym] = star
            if brks:
                unit_breaks_map[sym] = [calendar[b] for b in brks]
            true_set = set(trues)
            rc_s, ro_s, rv_s, ok_s = raw_close_mat[sym], raw_open_mat[sym], raw_vol_mat[sym], ok_map[sym]
            for idx in range(n_days):
                if not (math.isfinite(float(rc_s[idx])) and float(rc_s[idx]) > 0.0):
                    continue
                if bool(ok_s[idx]) or (idx in true_set):
                    if not (math.isfinite(float(ro_s[idx])) and float(ro_s[idx]) > 0.0):
                        n_bad_open_causal += 1
                    if math.isfinite(float(rv_s[idx])) and float(rv_s[idx]) >= 0.0:
                        causal_dv[sym][idx] = float(rc_s[idx]) * float(rv_s[idx])
                else:
                    causal_suspect_dates[sym].add(calendar[idx])

        mkt_dv_map = load_market_daily_dv(conn, set(calendar), causal_suspect_dates)
        mkt_tot_dv = np.array([mkt_dv_map.get(d, (0.0, 0))[0] for d in calendar], dtype=float)

        rebuilt_mcap: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_mcap_set: Dict[str, Set[str]] = {s: set() for s in all_syms}
        n_mcap_dropped_causal = 0
        for sym, pts in mcap_raw.items():
            cs = cac_star_map[sym]
            cs_by_d = {calendar[i]: float(cs[i]) for i in range(n_days) if math.isfinite(float(cs[i]))}
            cleaned = sanitize_symbol_mcap_series(pts, cs_by_d)
            n_mcap_dropped_causal += len(pts) - len(cleaned)
            for d, mc_v in cleaned:
                idx = cal_idx.get(d)
                if idx is not None:
                    rebuilt_mcap[sym][idx] = mc_v
                    raw_mcap_set[sym].add(d)

        for prim, secs in fill_map_dict.items():
            if prim not in rebuilt_mcap:
                continue
            pa = rebuilt_mcap[prim]
            for sec in secs:
                if sec in rebuilt_mcap:
                    sa = rebuilt_mcap[sec]
                    fm = np.isnan(pa) & (~np.isnan(sa))
                    pa[fm] = sa[fm]

        raw_mcap_dates: Dict[str, List[str]] = {}
        for sym in all_syms:
            dset = set(raw_mcap_set[sym])
            for sec in fill_map_dict.get(sym, []):
                if sec in raw_mcap_set:
                    dset |= raw_mcap_set[sec]
            raw_mcap_dates[sym] = sorted(dset)
            arr, cs = rebuilt_mcap[sym], cac_star_map[sym]
            lv_i: Optional[int] = None
            lv_mc = math.nan
            for i, d in enumerate(calendar):
                if math.isfinite(float(arr[i])):
                    lv_i, lv_mc = i, float(arr[i])
                elif lv_i is not None and math.isfinite(float(cs[i])) and math.isfinite(float(cs[lv_i])) and float(cs[lv_i]) > 0:
                    if 0 < _days_between(d, calendar[lv_i]) <= RAW_MCAP_MAX_AGE_DAYS:
                        arr[i] = lv_mc * (float(cs[i]) / float(cs[lv_i]))

        # 3. Purely causal SPY and QQQ ETF returns
        spy_c = cac_star_map["SPY"]
        spy_ret = np.full(n_days, np.nan)
        spy_ret[1:] = spy_c[1:] / spy_c[:-1] - 1.0

        qqq_c = cac_star_map["QQQ"]
        qqq_ret = np.full(n_days, np.nan)
        qqq_ret[1:] = qqq_c[1:] / qqq_c[:-1] - 1.0

        ttm_audit = _collect_ttm_audit_counts(conn, sorted(all_syms), calendar[-1])
    finally:
        conn.close()

    shared["causal_adj_close_matrix"] = cac_star_map
    shared["causal_mcap_matrix"] = rebuilt_mcap
    shared["unit_breaks"] = unit_breaks_map
    shared["n_mcap_dropped"] = int(n_mcap_dropped_causal)
    shared["n_bad_open_rows"] = int(n_bad_open_causal)
    shared["dv_matrix"] = causal_dv
    shared["mkt_tot_dv"] = mkt_tot_dv
    shared["raw_mcap_dates"] = raw_mcap_dates
    shared["spy_ret"] = spy_ret
    shared["qqq_ret"] = qqq_ret
    shared["ttm_audit"] = ttm_audit
    shared["mcap_fill_map"] = fill_map_dict
    shared["causal_suspect_dates"] = {s: set(ds) for s, ds in causal_suspect_dates.items() if ds}
    shared["last_price_date"] = last_price_date
    return shared


def project_capped(mcap: np.ndarray, cap: float = CAP_WEIGHT) -> np.ndarray:
    """Iterative water-filling cap projection onto {w >= 0, sum(w) == 1, max(w) <= max(cap, 1/N)}."""
    mc = np.asarray(mcap, dtype=float)
    n = len(mc)
    if n == 0:
        raise ValueError("project_capped requires at least 1 positive market cap")
    if not np.all(np.isfinite(mc)) or np.any(mc <= 0.0):
        raise ValueError("project_capped requires all finite positive market caps")

    c = max(float(cap), 1.0 / float(n))
    free = np.ones(n, dtype=bool)
    w = np.zeros(n, dtype=float)
    for _ in range(n + 2):
        fixed_sum = float(np.sum(w[~free]))
        rem = 1.0 - fixed_sum
        if not np.any(free):
            break
        free_mc = mc[free]
        s_mc = float(np.sum(free_mc))
        cand = rem * (free_mc / s_mc)
        over = cand > c + 1e-15
        if np.any(over):
            free_idx = np.flatnonzero(free)
            w[free_idx[over]] = c
            free[free_idx[over]] = False
        else:
            w[free] = cand
            break

    w_sum = float(np.sum(w))
    if abs(w_sum - 1.0) >= 1e-12 or float(np.max(w)) > c + 1e-12 or float(np.min(w)) < -1e-15:
        raise RuntimeError(f"project_capped invariant violated: sum={w_sum}, max={np.max(w)}, c={c}")
    return w


def _select_eligible_at_prev_close(
    shared: dict,
    candidates: Sequence[str],
    t_r: int,
) -> Tuple[List[str], np.ndarray]:
    """Select eligible members at t_r - 1 close and return (sorted_syms, mcap_vals)."""
    if t_r < 1:
        return [], np.array([], dtype=float)
    prev = t_r - 1
    cal = shared["calendar"]
    d_prev = cal[prev]
    all_syms = shared["all_syms"]
    cb_mat = shared["causal_cum_bars_matrix"]
    cac_mat = shared["causal_adj_close_matrix"]
    cmc_mat = shared["causal_mcap_matrix"]
    raw_mc_dates = shared["raw_mcap_dates"]

    lo_k = max(0, prev - (MCAP_LOOKBACK_BARS - 1))
    elig_syms: List[str] = []
    elig_mcaps: List[float] = []

    for sym in sorted(set(candidates)):
        if sym not in all_syms:
            continue
        if int(cb_mat[sym][prev]) < MIN_LISTING_BARS:
            continue
        p0 = float(cac_mat[sym][prev])
        if not (math.isfinite(p0) and p0 > 0.0):
            continue
        # Freshness check on unbridged cleaned raw historical_market_cap
        rdates = raw_mc_dates.get(sym)
        if not rdates:
            continue
        r_pos = bisect.bisect_right(rdates, d_prev) - 1
        if r_pos < 0 or _days_between(d_prev, rdates[r_pos]) > RAW_MCAP_MAX_AGE_DAYS:
            continue
        # Most recent finite positive causal_mcap in [max(0, t_r-5), t_r-1]
        mc_val = math.nan
        mc_arr = cmc_mat[sym]
        for k in range(prev, lo_k - 1, -1):
            v = float(mc_arr[k])
            if math.isfinite(v) and v > 0.0:
                mc_val = v
                break
        if not (math.isfinite(mc_val) and mc_val > 0.0):
            continue
        elig_syms.append(sym)
        elig_mcaps.append(mc_val)

    return elig_syms, np.asarray(elig_mcaps, dtype=float)


def _snapshot_for_date(
    snapshots: Sequence[Tuple[str, Sequence[str], Sequence[str]]],
    day: str,
) -> Tuple[List[str], List[str]]:
    """Return (members, dv_extra) known at `day` close; strictly empty before first disclosure."""
    snap_dates = [s[0] for s in snapshots]
    pos = bisect.bisect_right(snap_dates, day) - 1
    if pos < 0:
        return [], []
    return list(snapshots[pos][1]), list(snapshots[pos][2])


def _compute_crowd_from_components(
    s_mom_raw: np.ndarray,
    s_exvol_raw: np.ndarray,
    s_dvshare_raw: np.ndarray,
    s_turn_raw: np.ndarray,
    s_val_raw: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    crowd_raw = (
        0.5 * (s_mom_raw + s_exvol_raw)
        + 0.5 * (s_dvshare_raw + s_turn_raw)
        + s_val_raw
    ) / 3.0
    joint_valid = np.isfinite(crowd_raw)
    s_mom = ema_joint_valid(s_mom_raw, joint_valid, POST_EMA_SPAN)
    s_exvol = ema_joint_valid(s_exvol_raw, joint_valid, POST_EMA_SPAN)
    s_dvshare = ema_joint_valid(s_dvshare_raw, joint_valid, POST_EMA_SPAN)
    s_turn = ema_joint_valid(s_turn_raw, joint_valid, POST_EMA_SPAN)
    s_val = ema_joint_valid(s_val_raw, joint_valid, POST_EMA_SPAN)
    d_ret = 0.5 * (s_mom + s_exvol)
    d_vol = 0.5 * (s_dvshare + s_turn)
    d_val = s_val
    crowd = (d_ret + d_vol + d_val) / 3.0
    if np.any(joint_valid):
        direct = ema_joint_valid(crowd_raw, joint_valid, POST_EMA_SPAN)
        err = float(np.nanmax(np.abs(crowd[joint_valid] - direct[joint_valid])))
        if not (math.isfinite(err) and err < 1e-11):
            raise RuntimeError(f"EMA linearity violated: {err}")
    return crowd, d_ret, d_vol, d_val, s_mom, s_exvol, s_dvshare, s_turn, s_val, joint_valid


def build_basket_capped_series(
    shared: dict,
    *,
    basket_id: str,
    members: Sequence[str],
    dual_map: Mapping[str, Sequence[str]],
    snapshots: Optional[Sequence[Tuple[str, Sequence[str], Sequence[str]]]] = None,
    cap: float = CAP_WEIGHT,
    require_full: bool = True,
) -> dict:
    """Compute 12%-capped quarterly-drift basket NAV, 5 sub-indicators, crowding score, and states."""
    calendar: List[str] = shared["calendar"]
    n_days: int = shared["n_days"]
    cac_mat: Dict[str, np.ndarray] = shared["causal_adj_close_matrix"]
    cmc_mat: Dict[str, np.ndarray] = shared["causal_mcap_matrix"]
    on_mat: Dict[str, np.ndarray] = shared["on_ret_matrix"]
    dv_mat: Dict[str, np.ndarray] = shared["dv_matrix"]
    rev_mat: Dict[str, np.ndarray] = shared["rev_matrix"]
    mkt_tot_dv: np.ndarray = shared["mkt_tot_dv"]
    spy_ret: np.ndarray = shared["spy_ret"]

    # Quarter start trading days (t >= 1)
    q_starts: Set[int] = set()
    for i in range(1, n_days):
        if quarter_label(calendar[i]) != quarter_label(calendar[i - 1]):
            q_starts.add(i)

    b_ret = np.full(n_days, np.nan)
    b_on = np.full(n_days, np.nan)
    trn_1d = np.full(n_days, np.nan)
    sp_1d = np.full(n_days, np.nan)
    dvs_1d = np.full(n_days, np.nan)
    dvs_cap_1d = np.full(n_days, np.nan)
    top1_w = np.full(n_days, np.nan)
    n_eff = np.full(n_days, np.nan)
    n_active_arr = np.zeros(n_days, dtype=int)

    rebal_n_elig: Dict[str, int] = {}
    rebal_members: Dict[str, List[str]] = {}
    rebal_weights: Dict[str, Dict[str, float]] = {}

    # Active period state
    cur_syms: List[str] = []
    cur_sym_set: Set[str] = set()
    cur_dv_extra: Set[str] = set()
    w_init = np.array([], dtype=float)
    p0 = np.array([], dtype=float)
    v_prev = np.array([], dtype=float)
    first_active_idx: Optional[int] = None

    for t in range(1, n_days):
        # Determine candidate members known at t-1 close
        if snapshots is not None:
            cand_prev, dvx_prev = _snapshot_for_date(snapshots, calendar[t - 1])
            if t >= 2:
                cand_prev2, _ = _snapshot_for_date(snapshots, calendar[t - 2])
                snap_changed = set(cand_prev) != set(cand_prev2)
            else:
                snap_changed = bool(cand_prev)
        else:
            cand_prev = list(members)
            dvx_prev = []
            snap_changed = False

        is_q_start = t in q_starts
        need_rebal = is_q_start or snap_changed or (not cur_syms and bool(cand_prev))

        if need_rebal:
            elig_syms, elig_mc = _select_eligible_at_prev_close(shared, cand_prev, t)
            if is_q_start or snap_changed or elig_syms:
                rebal_n_elig[calendar[t]] = len(elig_syms)
            if not elig_syms:
                cur_syms = []
                cur_sym_set = set()
                cur_dv_extra = set()
                w_init = np.array([], dtype=float)
                p0 = np.array([], dtype=float)
                v_prev = np.array([], dtype=float)
                continue
            w_init = project_capped(elig_mc, cap=cap)
            cur_syms = elig_syms
            cur_sym_set = set(elig_syms)
            cur_dv_extra = set(dvx_prev) - cur_sym_set
            p0 = np.array([float(cac_mat[s][t - 1]) for s in cur_syms], dtype=float)
            v_prev = w_init.copy()
            rebal_members[calendar[t]] = list(cur_syms)
            rebal_weights[calendar[t]] = {s: float(w) for s, w in zip(cur_syms, w_init)}
            if first_active_idx is None:
                first_active_idx = t

        if not cur_syms:
            continue

        n_active_arr[t] = len(cur_syms)
        v_prev_sum = float(np.sum(v_prev))
        if v_prev_sum <= 0.0:
            continue
        wo = v_prev / v_prev_sum

        k_len = len(cur_syms)
        v_cur = np.empty(k_len, dtype=float)
        has_close = np.zeros(k_len, dtype=bool)
        on_vals = np.empty(k_len, dtype=float)
        on_ok = np.zeros(k_len, dtype=bool)

        for idx_s, s in enumerate(cur_syms):
            ov = float(on_mat[s][t])
            if math.isfinite(ov) and ov > -0.99:
                on_vals[idx_s] = ov
                on_ok[idx_s] = True
            else:
                on_vals[idx_s] = 0.0

            cv = float(cac_mat[s][t])
            if math.isfinite(cv) and cv > 0.0:
                has_close[idx_s] = True
                v_cur[idx_s] = w_init[idx_s] * (cv / p0[idx_s])
            elif on_ok[idx_s]:
                v_cur[idx_s] = v_prev[idx_s] * (1.0 + on_vals[idx_s])
            else:
                v_cur[idx_s] = v_prev[idx_s]

        v_cur_sum = float(np.sum(v_cur))
        wc = v_cur / v_cur_sum if v_cur_sum > 0.0 else wo.copy()

        cov_ret = float(np.sum(wo[has_close]))
        if cov_ret >= MIN_COV_WEIGHT:
            b_ret[t] = v_cur_sum / v_prev_sum - 1.0

        cov_on = float(np.sum(wo[on_ok]))
        if cov_on >= MIN_COV_WEIGHT:
            cand_on = float(np.sum(wo * on_vals))
            if math.isfinite(cand_on) and cand_on > -0.99:
                b_on[t] = cand_on

        top1_w[t] = float(np.max(wc))
        sum_wc2 = float(np.sum(wc * wc))
        if sum_wc2 > 0.0:
            n_eff[t] = 1.0 / sum_wc2

        # Compute DV*_i(t), trn_1d, sp_1d, dvs_1d, dvs_cap_1d
        dv_star = np.full(k_len, np.nan)
        mc_cur = np.full(k_len, np.nan)
        rev_cur = np.full(k_len, np.nan)
        for idx_s, s in enumerate(cur_syms):
            dv_v = float(dv_mat[s][t])
            if math.isfinite(dv_v) and dv_v >= 0.0:
                tot_s_dv = dv_v
                for sec in dual_map.get(s, ()):
                    if sec in cur_sym_set or sec not in dv_mat:
                        continue
                    if snapshots is not None and sec not in cur_dv_extra:
                        continue
                    sec_dv = float(dv_mat[sec][t])
                    if math.isfinite(sec_dv) and sec_dv >= 0.0:
                        tot_s_dv += sec_dv
                dv_star[idx_s] = tot_s_dv

            mcv = float(cmc_mat[s][t])
            if math.isfinite(mcv) and mcv > 0.0:
                mc_cur[idx_s] = mcv

            rv = float(rev_mat[s][t])
            if math.isfinite(rv) and rv > 0.0:
                rev_cur[idx_s] = rv

        valid_trn = np.isfinite(dv_star) & np.isfinite(mc_cur)
        w_trn = float(np.sum(wc[valid_trn]))
        if w_trn >= MIN_COV_WEIGHT:
            trn_val = float(np.sum((wc[valid_trn] / w_trn) * (dv_star[valid_trn] / mc_cur[valid_trn])))
            trn_1d[t] = trn_val
            if mkt_tot_dv[t] > 0.0:
                fin_dv = np.isfinite(dv_star) & (wo > 0.0)
                dvs_1d[t] = float(np.sum(dv_star[fin_dv])) / float(mkt_tot_dv[t])
                dvs_cap_1d[t] = trn_val * float(np.sum(mc_cur[valid_trn])) / float(mkt_tot_dv[t])

        valid_val = np.isfinite(rev_cur) & np.isfinite(mc_cur)
        w_val = float(np.sum(wc[valid_val]))
        if w_val >= MIN_COV_WEIGHT:
            sp_1d[t] = float(np.sum((wc[valid_val] / w_val) * (rev_cur[valid_val] / mc_cur[valid_val])))

        v_prev = v_cur

    b_nav = np.ones(n_days, dtype=float)
    for i in range(1, n_days):
        b_nav[i] = b_nav[i - 1] * (1.0 + (b_ret[i] if math.isfinite(float(b_ret[i])) else 0.0))

    ma200 = pd.Series(b_nav).rolling(MA_WINDOW, min_periods=MA_WINDOW).mean().to_numpy()
    bias200 = b_nav / ma200 - 1.0

    ex_ret = b_ret - spy_ret
    exvol20 = np.full(n_days, np.nan)
    dd60 = np.full(n_days, np.nan)
    dd_gate = np.full(n_days, np.nan)
    for i in range(VOL_WINDOW, n_days):
        seg = ex_ret[i - VOL_WINDOW + 1 : i + 1]
        if int(np.sum(np.isfinite(seg))) >= 16:
            exvol20[i] = float(np.nanstd(seg, ddof=1) * math.sqrt(252.0))
    for i in range(DD_GATE_LOOKBACK - 1, n_days):
        pk = float(np.max(b_nav[i - DD_GATE_LOOKBACK + 1 : i + 1]))
        d_dd = 1.0 - b_nav[i] / pk
        dd60[i] = d_dd
        dd_gate[i] = compute_dd_gate(d_dd)

    if first_active_idx is not None and first_active_idx > 0:
        s0 = int(first_active_idx)
        bias200[: min(n_days, s0 + MA_WINDOW - 1)] = np.nan
        dd60[: min(n_days, s0 + DD_GATE_LOOKBACK - 1)] = np.nan
        dd_gate[: min(n_days, s0 + DD_GATE_LOOKBACK - 1)] = np.nan
        dvs_1d[:s0] = np.nan
        dvs_cap_1d[:s0] = np.nan

    dvs_5d = pd.Series(dvs_1d).rolling(VOL_SMOOTH_DAYS, min_periods=VOL_SMOOTH_DAYS).mean().to_numpy()
    dvs_cap_5d = pd.Series(dvs_cap_1d).rolling(VOL_SMOOTH_DAYS, min_periods=VOL_SMOOTH_DAYS).mean().to_numpy()
    trn_5d = pd.Series(trn_1d).rolling(VOL_SMOOTH_DAYS, min_periods=VOL_SMOOTH_DAYS).mean().to_numpy()

    p_bias200, _ = roll_pctile_bounded(bias200, PCTILE_WINDOW, PCTILE_WINDOW)
    p_exvol_raw, _ = roll_pctile_bounded(exvol20, PCTILE_WINDOW, PCTILE_WINDOW)
    p_dvs5, _ = roll_pctile_bounded(dvs_5d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_dvs_cap5, _ = roll_pctile_bounded(dvs_cap_5d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_trn5, _ = roll_pctile_bounded(trn_5d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_sp_raw, _ = roll_pctile_bounded(sp_1d, VAL_PCTILE_MIN_WINDOW, VAL_PCTILE_MAX_WINDOW)

    s_mom_raw = p_bias200 / 10.0
    s_exvol_raw = (p_exvol_raw / 10.0) * dd_gate
    s_dvs_raw = p_dvs5 / 10.0
    s_dvs_cap_raw = p_dvs_cap5 / 10.0
    s_trn_raw = p_trn5 / 10.0
    s_val_raw = (100.0 - p_sp_raw) / 10.0

    (
        crowd,
        d_ret,
        d_vol,
        d_val,
        s_mom,
        s_exvol,
        s_dvshare,
        s_turn,
        s_val,
        joint_valid,
    ) = _compute_crowd_from_components(s_mom_raw, s_exvol_raw, s_dvs_raw, s_trn_raw, s_val_raw)

    (
        crowd_dvs_cap,
        _dr_c,
        d_vol_cap,
        _dv_c,
        *_rest_c,
    ) = _compute_crowd_from_components(s_mom_raw, s_exvol_raw, s_dvs_cap_raw, s_trn_raw, s_val_raw)

    valid_idxs = np.flatnonzero(joint_valid)
    first_signal_idx: Optional[int] = int(valid_idxs[0]) if len(valid_idxs) > 0 else None
    last_signal_idx: Optional[int] = int(valid_idxs[-1]) if len(valid_idxs) > 0 else None

    if require_full:
        if first_signal_idx is None:
            raise ValueError(f"Basket {basket_id} produced zero valid crowding observations")
        if last_signal_idx != n_days - 1:
            raise ValueError(
                f"Basket {basket_id} latest valid crowding {calendar[last_signal_idx]} lags as_of {calendar[-1]}"
            )

    if first_signal_idx is not None:
        states_main, labels_main, _ = run_hysteresis_states(
            crowd, dd_gate, d_vol, first_signal_idx, *HYST_MAIN
        )
        states_zero, labels_zero, _ = run_hysteresis_states(
            crowd, dd_gate, d_vol, first_signal_idx, *HYST_ZERO
        )
        cap_valid = np.flatnonzero(np.isfinite(crowd_dvs_cap))
        first_cap_i = int(cap_valid[0]) if len(cap_valid) > 0 else first_signal_idx
        states_dvs_cap, _, _ = run_hysteresis_states(
            crowd_dvs_cap, dd_gate, d_vol_cap, first_cap_i, *HYST_MAIN
        )
    else:
        states_main = [""] * n_days
        labels_main = [""] * n_days
        states_zero = [""] * n_days
        labels_zero = [""] * n_days
        states_dvs_cap = [""] * n_days

    return {
        "basket_id": basket_id,
        "first_active_idx": first_active_idx,
        "first_signal_idx": first_signal_idx,
        "last_signal_idx": last_signal_idx,
        "b_ret": b_ret,
        "b_on": b_on,
        "b_nav": b_nav,
        "trn_1d": trn_1d,
        "sp_1d": sp_1d,
        "dvs_1d": dvs_1d,
        "dvs_cap_1d": dvs_cap_1d,
        "dd60": dd60,
        "dd_gate": dd_gate,
        "crowd": crowd,
        "crowd_dvs_cap": crowd_dvs_cap,
        "d_ret": d_ret,
        "d_vol": d_vol,
        "d_val": d_val,
        "s_mom": s_mom,
        "s_exvol": s_exvol,
        "s_dvshare": s_dvshare,
        "s_turn": s_turn,
        "s_val": s_val,
        "joint_valid": joint_valid,
        "states_main": states_main,
        "labels_main": labels_main,
        "states_zero": states_zero,
        "labels_zero": labels_zero,
        "states_dvs_cap": states_dvs_cap,
        "top1_w": top1_w,
        "n_eff": n_eff,
        "n_active": n_active_arr,
        "rebal_n_elig": rebal_n_elig,
        "rebal_members": rebal_members,
        "rebal_weights": rebal_weights,
    }


def compute_quarterly_admission(
    calendar: Sequence[str],
    b_ret: np.ndarray,
    qqq_ret: np.ndarray,
    rebal_n_elig: Mapping[str, int],
    *,
    quarters: Sequence[str] = ADMISSION_QUARTERS,
    min_elig: int = ADMISSION_MIN_ELIG,
    abs_vol_floor: float = ADMISSION_ABS_VOL_FLOOR,
) -> Dict[str, dict]:
    """Strictly ex-ante quarterly admission gate using only [t_q - 252 : t_q]."""
    q_start_idx: Dict[str, int] = {}
    for i, d in enumerate(calendar):
        ql = quarter_label(d)
        if ql not in q_start_idx:
            q_start_idx[ql] = i

    out: Dict[str, dict] = {}
    for ql in quarters:
        t_q = q_start_idx.get(ql)
        if t_q is None:
            out[ql] = {
                "quarter": ql,
                "start_date": None,
                "start_idx": None,
                "n_elig": 0,
                "n_finite_bars": 0,
                "vol_252": None,
                "qqq_vol_252": None,
                "vol_threshold": None,
                "status": "UNKNOWN",
                "admitted": False,
                "vol_only_ref": False,
                "reason": "quarter_not_in_calendar",
            }
            continue

        d_start = calendar[t_q]
        n_elig = int(rebal_n_elig.get(d_start, 0))
        if t_q < ADMISSION_VOL_WINDOW:
            out[ql] = {
                "quarter": ql,
                "start_date": d_start,
                "start_idx": int(t_q),
                "n_elig": n_elig,
                "n_finite_bars": 0,
                "vol_252": None,
                "qqq_vol_252": None,
                "vol_threshold": None,
                "status": "UNKNOWN",
                "admitted": False,
                "vol_only_ref": False,
                "reason": "insufficient_calendar_history",
            }
            continue

        w_b = np.asarray(b_ret[t_q - ADMISSION_VOL_WINDOW : t_q], dtype=float)
        w_q = np.asarray(qqq_ret[t_q - ADMISSION_VOL_WINDOW : t_q], dtype=float)
        fin_b = np.isfinite(w_b)
        n_fin_b = int(np.sum(fin_b))
        fin_q = np.isfinite(w_q)
        qqq_ok = len(w_q) == ADMISSION_VOL_WINDOW and int(np.sum(fin_q)) >= ADMISSION_MIN_FINITE_BARS

        if not qqq_ok or n_fin_b < ADMISSION_MIN_FINITE_BARS:
            out[ql] = {
                "quarter": ql,
                "start_date": d_start,
                "start_idx": int(t_q),
                "n_elig": n_elig,
                "n_finite_bars": n_fin_b,
                "vol_252": None,
                "qqq_vol_252": None,
                "vol_threshold": None,
                "status": "UNKNOWN",
                "admitted": False,
                "vol_only_ref": False,
                "reason": "qqq_missing" if not qqq_ok else "basket_finite_bars_lt_240",
            }
            continue

        vol_b = float(np.std(w_b[fin_b], ddof=1) * math.sqrt(252.0))
        vol_q = float(np.std(w_q[fin_q], ddof=1) * math.sqrt(252.0))
        vol_thr = max(vol_q, float(abs_vol_floor))
        vol_pass = bool(vol_b >= vol_thr)
        admitted = bool((n_elig >= int(min_elig)) and vol_pass)
        vol_only_ref = bool((n_elig >= 1) and vol_pass)
        if admitted:
            status = "ADMITTED"
            reason = "pass"
        elif n_elig < int(min_elig):
            status = "REJECTED"
            reason = f"n_elig_lt_{int(min_elig)}"
        else:
            status = "REJECTED"
            reason = "vol_below_threshold"

        out[ql] = {
            "quarter": ql,
            "start_date": d_start,
            "start_idx": int(t_q),
            "n_elig": n_elig,
            "n_finite_bars": n_fin_b,
            "vol_252": vol_b,
            "qqq_vol_252": vol_q,
            "vol_threshold": vol_thr,
            "status": status,
            "admitted": admitted,
            "vol_only_ref": vol_only_ref,
            "reason": reason,
        }
    return out


def build_all_sb_series(db_path: Path, manifest_path: Optional[Path] = None) -> dict:
    """Run full 36+2 bucket 12%-capped engine + quarterly admission on `db_path` (read-only)."""
    pool = load_pool(db_path, manifest_path=manifest_path)
    shared = load_sb_shared_market(db_path, pool)
    calendar = shared["calendar"]
    qqq_ret = shared["qqq_ret"]

    series_by_id: Dict[str, dict] = {}
    admission_by_id: Dict[str, Dict[str, dict]] = {}

    for group_name in ("MAIN_20", "NARROW_11", "SEMI_5"):
        for bid in pool["groups"][group_name]:
            meta = pool["baskets"][bid]
            sdata = build_basket_capped_series(
                shared,
                basket_id=bid,
                members=meta["members"],
                dual_map=pool["dual_map"],
                snapshots=None,
                cap=CAP_WEIGHT,
                require_full=True,
            )
            sdata["meta"] = meta
            series_by_id[bid] = sdata
            admission_by_id[bid] = compute_quarterly_admission(
                calendar, sdata["b_ret"], qqq_ret, sdata["rebal_n_elig"]
            )

    for code in pool["groups"]["PIT_ANCHORS"]:
        meta = pool["pit_anchors"][code]
        sdata = build_basket_capped_series(
            shared,
            basket_id=code,
            members=meta["all_members"],
            dual_map=pool["dual_map"],
            snapshots=meta["snapshots"],
            cap=CAP_WEIGHT,
            require_full=True,
        )
        sdata["meta"] = meta
        series_by_id[code] = sdata
        admission_by_id[code] = compute_quarterly_admission(
            calendar, sdata["b_ret"], qqq_ret, sdata["rebal_n_elig"]
        )

    return {
        "as_of": calendar[-1],
        "calendar": calendar,
        "n_days": shared["n_days"],
        "pool": pool,
        "series": series_by_id,
        "admission": admission_by_id,
        "qqq_ret": qqq_ret,
        "spy_ret": shared["spy_ret"],
        "ttm_audit": shared["ttm_audit"],
        "n_mcap_dropped": shared["n_mcap_dropped"],
        "n_bad_open_rows": shared["n_bad_open_rows"],
    }
