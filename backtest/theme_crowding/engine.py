"""Core calculation engine for US Theme Basket Crowding Indicator V2.2 (Read-Only).

Design lineage:
- Upgraded 3-dimension (Return 1/3, Volume 1/3, Valuation 1/3) x 5 sub-indicator 0-10 crowding model.
- Neon x Fable dual-brain debate consensus:
  1. Post-percentile causal EMA3 (span=3) on joint valid mask -> exact additivity across sub-scores.
  2. Asymmetric rolling window: 500 valid bars for price/vol/volume; bounded 500..1000 bars for TTM SP.
  3. Dual-threshold hysteresis lamp: Warm enters >= 8.0 / exits < 7.5; Crowded enters >= 9.0 / exits < 8.5.
  4. Semantic 3-way low-score (<5.0) tags distinguishing high-volume pullbacks from dry low-volume troughs.
- Codex (`gpt-6.2-astra`) full-chain audit hardening:
  - Causal implied-shares filter on `historical_market_cap` + dual-class issuer cross-fill + 15d price-ratio bridge.
  - Pre-2026-07-13 PIT quarterly fund disclosures (`fmp_fund_disclosure_holdings`) wired for QQQ & SOX/SOXX.
  - T-1 portfolio & T-1 market-cap weighting for daily returns (>=70% coverage gate, zero silent equal-weight flip).
  - PIT `fundamental_vintage` version replay + `fmp_earnings` (±21d) announce fallback + explicit negative-TTM revocation.
  - Past-only FX lookup, canonical ticker alias (`SKHYV -> SKHY`), `BK/BNY` & `non_common_instrument` market DV dedup,
    real cumulative bar count for IPO warmup, and split-suspect masking on dollar volume.
"""
from __future__ import annotations

import bisect
import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

from backtest.research.prosperity_health import PriceBook
from src.data.market_store import MarketStore
from terminal.prosperity.config import DATE_REMOVING_REPAIRS

MA_WINDOW = 200
MOM_V1_WINDOW = 243
VOL_WINDOW = 20
VOL_SMOOTH_DAYS = 5
DD_GATE_LOOKBACK = 60
DD_GATE_FREE_BUFFER = 0.05
DD_GATE_ZERO_AT = 0.20
MIN_LISTING_BARS = 30
PCTILE_WINDOW = 500
VAL_PCTILE_MIN_WINDOW = 500
VAL_PCTILE_MAX_WINDOW = 1000
POST_EMA_SPAN = 3

HYST_WARM_IN = 8.0
HYST_WARM_OUT = 7.5
HYST_CROWD_IN = 9.0
HYST_CROWD_OUT = 8.5

COMO_WINDOW = 20
COMO_MIN_OVERLAP = 16
COMO_MIN_MEMBERS = 4
COMO_HIGH_THRESH = 6.0
COMO_4D_HI_WEIGHT = 0.25
COMO_4D_WARM_THRESH = 8.0

FX_FALLBACK_USD_PER_UNIT = {
    "USD": 1.0,
    "CAD": 0.73,
    "GBP": 1.27,
    "AUD": 0.66,
    "ILS": 0.27,
    "CHF": 1.13,
    "JPY": 0.0067,
    "HKD": 0.128,
    "BRL": 0.19,
    "DKK": 0.145,
    "SEK": 0.095,
}

TICKER_CANONICAL_ALIAS = {
    "SKHYV": "SKHY",
}

DUAL_CLASS_DV_MAP = {
    "GOOGL": ["GOOG"],
    "BRK-B": ["BRK-A"],
    "FOXA": ["FOX"],
    "NWSA": ["NWS"],
}


def _safe_round(val: Optional[float], ndigits: int = 2) -> Optional[float]:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f, ndigits)


def canon_sym(raw: Optional[str]) -> str:
    s = (raw or "").strip().upper()
    return TICKER_CANONICAL_ALIAS.get(s, s)


def load_baskets_pit(conn: sqlite3.Connection) -> Dict[str, dict]:
    baskets: Dict[str, dict] = {}
    etf_meta = [
        ("SOX", "SOXX", "费城半导体 (SOX)", "PIT历史季报持仓(2021.11起19期) + 官方周快照(2026-07-13起)"),
        ("IGV", None, "北美软件 (IGV)", "官方ETF周快照 (2026-07-13起PIT；此前为首期快照代理回放)"),
        ("XLF", None, "标普金融 (XLF)", "官方ETF周快照 (2026-07-13起PIT；此前为首期快照代理回放)"),
        ("QQQ", "QQQ", "纳斯达克100 (QQQ)", "PIT历史季报持仓(2021.05起21期) + 官方周快照(2026-07-13起)"),
    ]
    has_fdh_table = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fmp_fund_disclosure_holdings'"
        ).fetchone()
    )

    for code, fdh_symbol, title, source_note in etf_meta:
        snaps_raw = conn.execute(
            "SELECT snapshot_date, symbol, raw_asset, included, filter_reason "
            "FROM fmp_etf_holdings_snapshot WHERE basket=? ORDER BY snapshot_date",
            (code,),
        ).fetchall()
        by_snap: Dict[str, Tuple[Set[str], Set[str]]] = {}
        all_primary: Set[str] = set()
        all_dv_extra: Set[str] = set()
        for sdate, sym, raw_asset, inc, reason in snaps_raw:
            prim, dvx = by_snap.setdefault(sdate, (set(), set()))
            if inc == 1 and sym:
                s_up = canon_sym(sym)
                prim.add(s_up)
                all_primary.add(s_up)
                for sec in DUAL_CLASS_DV_MAP.get(s_up, []):
                    dvx.add(sec)
                    all_dv_extra.add(sec)
            elif reason == "dual_class_secondary" and raw_asset:
                r_up = canon_sym(raw_asset)
                dvx.add(r_up)
                all_dv_extra.add(r_up)

        first_weekly_date = min(by_snap.keys()) if by_snap else "9999-12-31"

        if fdh_symbol and has_fdh_table:
            fdh_rows = conn.execute(
                "SELECT composition_available_date, symbol, raw_symbol, included, filter_reason "
                "FROM fmp_fund_disclosure_holdings "
                "WHERE basket_symbol=? AND composition_available_date IS NOT NULL AND composition_available_date < ? "
                "ORDER BY composition_available_date",
                (fdh_symbol, first_weekly_date),
            ).fetchall()
            for cad, sym, raw_sym, inc, reason in fdh_rows:
                cad10 = cad[:10]
                prim, dvx = by_snap.setdefault(cad10, (set(), set()))
                if inc == 1 and sym:
                    s_up = canon_sym(sym)
                    prim.add(s_up)
                    all_primary.add(s_up)
                    for sec in DUAL_CLASS_DV_MAP.get(s_up, []):
                        dvx.add(sec)
                        all_dv_extra.add(sec)
                elif reason == "dual_class_secondary" and raw_sym:
                    r_up = canon_sym(raw_sym)
                    dvx.add(r_up)
                    all_dv_extra.add(r_up)

        snap_dates = sorted(d for d in by_snap.keys() if by_snap[d][0])
        snapshots = [
            (sd, sorted(by_snap[sd][0]), sorted(by_snap[sd][1] - by_snap[sd][0]))
            for sd in snap_dates
        ]
        baskets[code] = {
            "id": code,
            "name": title,
            "kind": "official_etf",
            "has_pre2026_pit_holdings": bool(fdh_symbol and has_fdh_table),
            "weekly_pit_start": first_weekly_date if first_weekly_date != "9999-12-31" else None,
            "source_note": source_note,
            "snapshots": snapshots,
            "all_members": sorted(all_primary),
            "all_dv_extra": sorted(all_dv_extra - all_primary),
            "ipo_warmup_bars": MIN_LISTING_BARS,
        }

    curated = [
        (
            "MEMORY",
            "存储芯片核心 (Memory)",
            "手工纯正小篮子 (MU / WDC / STX / SNDK)",
            ["MU", "WDC", "STX", "SNDK"],
            [],
        ),
        (
            "SEMI_EQUIP",
            "半导体设备五巨头 (Semi Equip)",
            "手工纯正小篮子 (ASML / AMAT / LRCX / KLAC / TER)",
            ["ASML", "AMAT", "LRCX", "KLAC", "TER"],
            [],
        ),
        (
            "HYPERSCALERS",
            "超大规模云五巨头 (Hyperscalers)",
            "手工纯正小篮子 (MSFT / AMZN / GOOGL+GOOG / META / ORCL)",
            ["MSFT", "AMZN", "GOOGL", "META", "ORCL"],
            ["GOOG"],
        ),
    ]
    for code, title, source_note, members, dv_extra in curated:
        baskets[code] = {
            "id": code,
            "name": title,
            "kind": "curated_core",
            "has_pre2026_pit_holdings": True,
            "weekly_pit_start": None,
            "source_note": source_note,
            "snapshots": [("2000-01-01", sorted(members), sorted(dv_extra))],
            "all_members": sorted(members),
            "all_dv_extra": sorted(dv_extra),
            "ipo_warmup_bars": 0,
        }
    return baskets


def load_market_daily_dv(
    conn: sqlite3.Connection, calendar_set: Set[str], suspect_all: Dict[str, Set[str]]
) -> Dict[str, Tuple[float, int]]:
    """Aggregate US common-equity market dollar volume in SQL (avoids loading ~4M daily_price rows into RAM)."""
    excl_syms = {
        r[0]
        for r in conn.execute(
            "SELECT symbol FROM security_master "
            "WHERE is_etf=1 OR is_fund=1 OR reason='non_common_instrument'"
        ).fetchall()
    }
    excl_syms.update({"SPY", "QQQ", "SOXX", "IVV", "VOO", "IWM", "DIA", "SMH", "IGV", "XLF", "DRAM", "TEST", "^VIX"})

    tot_dv: Dict[str, float] = {}
    cnt: Dict[str, int] = {}
    for d, sum_dv, n_cnt in conn.execute(
        "SELECT date, SUM(close * volume), COUNT(*) FROM daily_price "
        "WHERE close > 0 AND volume > 0 AND symbol NOT LIKE '%.HK' AND symbol NOT LIKE '^%' "
        "GROUP BY date"
    ).fetchall():
        if d in calendar_set and sum_dv is not None and math.isfinite(float(sum_dv)) and float(sum_dv) > 0:
            tot_dv[d] = float(sum_dv)
            cnt[d] = int(n_cnt)

    special_syms = sorted((excl_syms | {"BK", "BNY", "SKHYV", "SKHY"} | set(suspect_all.keys())))
    if special_syms:
        marks = ",".join("?" for _ in special_syms)
        sp_rows = conn.execute(
            f"SELECT date, symbol, close * volume FROM daily_price "
            f"WHERE symbol IN ({marks}) AND close > 0 AND volume > 0 "
            f"AND symbol NOT LIKE '%.HK' AND symbol NOT LIKE '^%'",
            tuple(special_syms),
        ).fetchall()
        bny_days = {d for d, s, _ in sp_rows if s == "BNY" and d in tot_dv}
        skhy_days = {d for d, s, _ in sp_rows if s == "SKHY" and d in tot_dv}
        for d, sym, dv in sp_rows:
            if d not in tot_dv or dv is None or not math.isfinite(float(dv)) or float(dv) <= 0:
                continue
            drop = (
                sym in excl_syms
                or (sym == "BK" and d in bny_days)
                or (sym == "SKHYV" and d in skhy_days)
                or (d in suspect_all.get(sym, set()))
            )
            if drop:
                tot_dv[d] -= float(dv)
                cnt[d] -= 1

    return {d: (tot_dv[d], cnt[d]) for d in tot_dv if cnt[d] > 0 and tot_dv[d] > 0}


def load_fx_table(conn: sqlite3.Connection) -> Dict[str, Tuple[List[str], List[float]]]:
    has_fx = bool(
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fx_daily'").fetchone()
    )
    if not has_fx:
        return {}
    rows = conn.execute(
        "SELECT currency, date, usd_per_unit FROM fx_daily WHERE usd_per_unit > 0 ORDER BY currency, date"
    ).fetchall()
    by_ccy: Dict[str, Tuple[List[str], List[float]]] = {}
    for ccy, d, rate in rows:
        ds, rs = by_ccy.setdefault(ccy, ([], []))
        ds.append(d)
        rs.append(float(rate))
    return by_ccy


def fx_to_usd(fx_table: Dict[str, Tuple[List[str], List[float]]], ccy: Optional[str], day: str) -> Optional[float]:
    """Past-only FX lookup (never peeks into future `rs[0]` when `day < ds[0]`)."""
    c = (ccy or "USD").upper()
    if c == "USD":
        return 1.0
    if c in fx_table:
        ds, rs = fx_table[c]
        idx = bisect.bisect_right(ds, day) - 1
        if idx < 0:
            return None
        gap_days = (datetime.strptime(day[:10], "%Y-%m-%d") - datetime.strptime(ds[idx][:10], "%Y-%m-%d")).days
        if gap_days > 90:
            return None
        return rs[idx]
    return FX_FALLBACK_USD_PER_UNIT.get(c)


def sanitize_symbol_mcap_series(
    pts: List[Tuple[str, float]], adj_close_by_date: Dict[str, float]
) -> List[Tuple[str, float]]:
    """Causally drop transient FMP unit/share-count glitches while accepting >=25-bar corporate actions."""
    if not pts:
        return []
    clean: List[Tuple[str, float]] = []
    sh_hist: List[float] = []
    pending_regime: List[float] = []

    for d, mc in pts:
        ac = adj_close_by_date.get(d)
        if ac is None or not math.isfinite(ac) or ac <= 0 or mc <= 0:
            continue
        imp_sh = mc / ac
        if len(sh_hist) >= 10:
            ref_med = float(np.median(sh_hist[-60:]))
            ratio = imp_sh / ref_med if ref_med > 0 else 1.0
            if ratio > 3.2 or ratio < (1.0 / 3.2):
                if pending_regime and (0.75 <= imp_sh / float(np.median(pending_regime)) <= 1.33):
                    pending_regime.append(imp_sh)
                else:
                    pending_regime = [imp_sh]
                if len(pending_regime) >= 25:
                    sh_hist.extend(pending_regime)
                    pending_regime = []
                    clean.append((d, mc))
                continue
            pending_regime = []
        sh_hist.append(imp_sh)
        clean.append((d, mc))
    return clean


def compute_eff_date(
    fdate10: str,
    acc_d: Optional[str],
    filing_d: Optional[str],
    earn_ann_by_sym: Dict[str, List[Tuple[str, str]]],
    sym: str,
) -> str:
    f_dt = datetime.strptime(fdate10, "%Y-%m-%d")
    min_plausible = (f_dt + timedelta(days=6)).strftime("%Y-%m-%d")
    valid_effs = []
    for cand in (acc_d, filing_d):
        c10 = (cand or "")[:10]
        if len(c10) == 10 and c10 >= min_plausible:
            valid_effs.append(c10)
    if not valid_effs:
        best_ann: Optional[str] = None
        best_dist = 999
        for ef_d, ann_d in earn_ann_by_sym.get(sym, []):
            dist = abs((datetime.strptime(ef_d, "%Y-%m-%d") - f_dt).days)
            if dist <= 21 and ann_d >= min_plausible and dist < best_dist:
                best_dist = dist
                best_ann = ann_d
        if best_ann:
            valid_effs.append(best_ann)
    if valid_effs:
        raw_eff = min(valid_effs)
        return (datetime.strptime(raw_eff, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    return (f_dt + timedelta(days=65)).strftime("%Y-%m-%d")


def load_pit_ttm_fundamentals(
    conn: sqlite3.Connection,
    symbols: Sequence[str],
    fx_table: Dict[str, Tuple[List[str], List[float]]],
    max_cal_date: str,
) -> Dict[str, List[Tuple[str, str, Optional[float], Optional[float], int]]]:
    if not symbols:
        return {}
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

    vintage_by_qf: Dict[
        Tuple[str, str],
        List[Tuple[str, Optional[str], Optional[str], Optional[str], Optional[float], Optional[float]]],
    ] = defaultdict(list)
    for sym, fdate, obs_at, fil_d, acc_d, payload_str in conn.execute(
        f"SELECT symbol, fiscal_date, observed_at, filing_date, accepted_date, payload "
        f"FROM fundamental_vintage WHERE statement='income' AND symbol IN ({sym_marks}) "
        f"ORDER BY symbol, fiscal_date, observed_at",
        tuple(symbols),
    ).fetchall():
        f10 = fdate[:10]
        obs10 = (obs_at or "")[:10]
        try:
            pl = json.loads(payload_str)
        except Exception:
            continue
        rev_v = pl.get("revenue")
        ni_v = pl.get("netIncome", pl.get("bottomLineNetIncome"))
        ccy_v = pl.get("reportedCurrency") or "USD"
        vintage_by_qf[(sym, f10)].append((obs10, fil_d, acc_d, ccy_v, rev_v, ni_v))

    q_rows = conn.execute(
        f"SELECT symbol, date, filing_date, accepted_date, reported_currency, revenue, net_income "
        f"FROM income_quarterly WHERE symbol IN ({sym_marks}) ORDER BY symbol, date",
        tuple(symbols),
    ).fetchall()

    by_sym: Dict[str, List[dict]] = defaultdict(list)
    for sym, fdate, filing_d, acc_d, ccy, rev, ni in q_rows:
        fdate10 = fdate[:10]
        if fdate10 > max_cal_date or fdate10 in removed_dates.get(sym, set()):
            continue
        v_list = vintage_by_qf.get((sym, fdate10))
        if v_list:
            for idx_v, (obs10, v_fil, v_acc, v_ccy, v_rev, v_ni) in enumerate(v_list):
                if v_rev is None or not math.isfinite(float(v_rev)):
                    continue
                eff = compute_eff_date(fdate10, v_acc or acc_d, v_fil or filing_d, earn_ann_by_sym, sym)
                if idx_v == 0 or len(obs10) != 10:
                    known_from = eff
                else:
                    obs_next = (datetime.strptime(obs10, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
                    known_from = max(eff, obs_next)
                rate = fx_to_usd(fx_table, v_ccy or ccy, fdate10)
                if rate is None:
                    continue
                by_sym[sym].append(
                    {
                        "fiscal_date": fdate10,
                        "known_from": known_from,
                        "seq": idx_v,
                        "ni_usd": float(v_ni) * rate if v_ni is not None and math.isfinite(float(v_ni)) else None,
                        "rev_usd": float(v_rev) * rate,
                    }
                )
        else:
            if rev is None or not math.isfinite(float(rev)):
                continue
            eff = compute_eff_date(fdate10, acc_d, filing_d, earn_ann_by_sym, sym)
            rate = fx_to_usd(fx_table, ccy, fdate10)
            if rate is None:
                continue
            by_sym[sym].append(
                {
                    "fiscal_date": fdate10,
                    "known_from": eff,
                    "seq": 0,
                    "ni_usd": float(ni) * rate if ni is not None and math.isfinite(float(ni)) else None,
                    "rev_usd": float(rev) * rate,
                }
            )

    ttm_events: Dict[str, List[Tuple[str, str, Optional[float], Optional[float]]]] = {}
    for sym, items in by_sym.items():
        uniq_fdates = sorted({it["fiscal_date"] for it in items})
        if len(uniq_fdates) < 2:
            continue
        eff_candidates = sorted({it["known_from"] for it in items})
        events: List[Tuple[str, str, Optional[float], Optional[float], int]] = []
        for eff in eff_candidates:
            known = [it for it in items if it["known_from"] <= eff and it["fiscal_date"] < eff]
            dedup: Dict[str, dict] = {}
            for it in sorted(known, key=lambda x: (x["known_from"], x["seq"])):
                dedup[it["fiscal_date"]] = it
            ordered = [dedup[d] for d in sorted(dedup)]
            if len(ordered) < 2:
                continue
            gaps = [
                (datetime.strptime(ordered[k]["fiscal_date"], "%Y-%m-%d")
                 - datetime.strptime(ordered[k - 1]["fiscal_date"], "%Y-%m-%d")).days
                for k in range(1, len(ordered))
            ]
            k_win = 2 if (gaps and float(np.median(gaps[-4:])) >= 150) else 4
            if len(ordered) < k_win:
                continue
            tail = ordered[-k_win:]
            span_days = (
                datetime.strptime(tail[-1]["fiscal_date"], "%Y-%m-%d")
                - datetime.strptime(tail[0]["fiscal_date"], "%Y-%m-%d")
            ).days
            adj_gaps = [
                (datetime.strptime(tail[k]["fiscal_date"], "%Y-%m-%d")
                 - datetime.strptime(tail[k - 1]["fiscal_date"], "%Y-%m-%d")).days
                for k in range(1, len(tail))
            ]
            max_span = 315 if k_win == 4 else 220
            min_span = 235 if k_win == 4 else 150
            adj_ok = all((60 <= g <= 125) if k_win == 4 else (150 <= g <= 220) for g in adj_gaps)
            if span_days > max_span or span_days < min_span or not adj_ok:
                events.append((eff, tail[-1]["fiscal_date"], None, None, k_win))
                continue
            ttm_rev = sum(x["rev_usd"] for x in tail)
            if ttm_rev <= 0:
                events.append((eff, tail[-1]["fiscal_date"], None, None, k_win))
                continue
            ttm_ni = (
                sum(x["ni_usd"] for x in tail)
                if all(x["ni_usd"] is not None for x in tail)
                else None
            )
            events.append((eff, tail[-1]["fiscal_date"], ttm_ni, ttm_rev, k_win))
        if events:
            ttm_events[sym] = events
    return ttm_events


def roll_pctile_bounded(
    arr: np.ndarray, min_window: int = PCTILE_WINDOW, max_window: int = PCTILE_WINDOW
) -> Tuple[np.ndarray, np.ndarray]:
    """Bounded rolling percentile in [0, 100] requiring exact `min_window - 1` valid prior observations."""
    out = np.full(len(arr), np.nan, dtype=float)
    win_used = np.zeros(len(arr), dtype=int)
    min_valid = min_window - 1
    for i in range(min_window - 1, len(arr)):
        cur = arr[i]
        if np.isnan(cur):
            continue
        lo = max(0, i - max_window + 1)
        prev = arr[lo:i]
        valid = prev[~np.isnan(prev)]
        if len(valid) < min_valid:
            continue
        gt = np.sum(cur > valid)
        eq = np.sum(cur == valid)
        out[i] = float((gt + 0.5 * eq) / len(valid) * 100.0)
        win_used[i] = len(valid) + 1
    return out, win_used


def ema_joint_valid(arr: np.ndarray, joint_mask: np.ndarray, span: int = POST_EMA_SPAN) -> np.ndarray:
    """Causal EMA stepping synchronously only on days where `joint_mask` is True; emits NaN on gaps."""
    alpha = 2.0 / (span + 1.0)
    out = np.full(len(arr), np.nan, dtype=float)
    state: Optional[float] = None
    for i in range(len(arr)):
        if not joint_mask[i]:
            continue
        v = float(arr[i])
        state = v if state is None else (alpha * v + (1.0 - alpha) * state)
        out[i] = state
    return out


def compute_dd_gate(dd_val: float) -> float:
    if dd_val <= DD_GATE_FREE_BUFFER:
        return 1.0
    if dd_val >= DD_GATE_ZERO_AT:
        return 0.0
    return float((DD_GATE_ZERO_AT - dd_val) / (DD_GATE_ZERO_AT - DD_GATE_FREE_BUFFER))


def _causal_ret_from_close(close_arr: np.ndarray) -> np.ndarray:
    """Compute strictly causal close-to-close simple returns from a causal adjusted close array."""
    n = len(close_arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < 2:
        return out
    prev = close_arr[:-1]
    curr = close_arr[1:]
    ok = np.isfinite(prev) & np.isfinite(curr) & (prev > 0.0) & (curr > 0.0)
    safe_prev = np.where(ok, prev, 1.0)
    safe_curr = np.where(ok, curr, 1.0)
    out[1:] = np.where(ok, safe_curr / safe_prev - 1.0, np.nan)
    return out


def compute_como20_corr(
    ret_matrix: Dict[str, np.ndarray],
    spy_ret: np.ndarray,
    members_by_day: Sequence[Sequence[str]],
    *,
    window: int = COMO_WINDOW,
    min_overlap: int = COMO_MIN_OVERLAP,
    min_members: int = COMO_MIN_MEMBERS,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute causal rolling equal-weighted pairwise Pearson correlation of SPY-orthogonalized residuals."""
    spy_arr = np.asarray(spy_ret, dtype=np.float64)
    n_days = int(spy_arr.shape[0])
    como20_corr = np.full(n_days, np.nan, dtype=np.float64)
    como20_n_valid = np.zeros(n_days, dtype=np.int64)
    if window < 2 or n_days < window:
        return como20_corr, como20_n_valid

    pair_min_overlap = max(2, 2 * min_overlap - window)

    for t in range(window - 1, n_days):
        start = t - window + 1
        end = t + 1
        spy_w = spy_arr[start:end]
        spy_fin = np.isfinite(spy_w)
        if int(np.sum(spy_fin)) < min_overlap:
            continue
        if float(np.var(spy_w[spy_fin])) <= 1e-18:
            continue

        syms_t = [s for s in dict.fromkeys(members_by_day[t]) if s in ret_matrix]
        if not syms_t:
            continue

        R_w = np.asarray([ret_matrix[s][start:end] for s in syms_t], dtype=np.float64)
        common = spy_fin[None, :] & np.isfinite(R_w)
        counts = common.sum(axis=1)
        idx_ok = np.flatnonzero(counts >= min_overlap)
        if idx_ok.size == 0:
            continue

        C_ok = common[idx_ok]
        n_ok = counts[idx_ok].astype(np.float64)
        spy_clean = np.where(spy_fin, spy_w, 0.0)
        R_clean = np.where(C_ok, R_w[idx_ok], 0.0)

        x_mean = np.where(C_ok, spy_clean[None, :], 0.0).sum(axis=1) / n_ok
        y_mean = R_clean.sum(axis=1) / n_ok
        dx = np.where(C_ok, spy_clean[None, :] - x_mean[:, None], 0.0)
        dy = np.where(C_ok, R_clean - y_mean[:, None], 0.0)
        ss_x = np.sum(dx * dx, axis=1)
        valid_x = (ss_x / n_ok) > 1e-18

        safe_ss_x = np.where(valid_x, ss_x, 1.0)
        beta = np.where(valid_x, np.sum(dx * dy, axis=1) / safe_ss_x, 0.0)
        alpha = np.where(valid_x, y_mean - beta * x_mean, 0.0)
        resid_clean = np.where(C_ok, R_clean - (alpha[:, None] + beta[:, None] * spy_clean[None, :]), 0.0)
        ss_e = np.sum(resid_clean * resid_clean, axis=1)
        keep = valid_x & np.isfinite(ss_e) & (ss_e > 1e-18)

        K = int(np.sum(keep))
        como20_n_valid[t] = K
        if K < min_members:
            continue

        E = np.where(C_ok[keep], resid_clean[keep], np.nan)
        fin_mask = C_ok[keep]
        col_all = np.all(fin_mask, axis=0)
        col_any = np.any(fin_mask, axis=0)

        if np.array_equal(col_all, col_any):
            E_sub = E[:, col_all]
            n_w = int(E_sub.shape[1])
            if n_w < 2:
                continue
            Ec = E_sub - E_sub.mean(axis=1, keepdims=True)
            stds = np.sqrt(np.sum(Ec * Ec, axis=1, keepdims=True) / (n_w - 1))
            if not bool(np.all(stds > 0.0)):
                continue
            Z = Ec / stds
            z_sum = Z.sum(axis=0)
            mean_corr = (float(np.dot(z_sum, z_sum)) / (n_w - 1) - K) / (K * (K - 1))
        else:
            corr_sum = 0.0
            n_pairs = 0
            for a in range(K):
                for b_i in range(a + 1, K):
                    m = fin_mask[a] & fin_mask[b_i]
                    n_ab = int(np.sum(m))
                    if n_ab < pair_min_overlap:
                        continue
                    ea = E[a, m]
                    eb = E[b_i, m]
                    da = ea - float(np.mean(ea))
                    db = eb - float(np.mean(eb))
                    va = float(np.dot(da, da))
                    vb = float(np.dot(db, db))
                    if va / n_ab <= 1e-18 or vb / n_ab <= 1e-18:
                        continue
                    r_ab = float(np.dot(da, db) / math.sqrt(va * vb))
                    if math.isfinite(r_ab):
                        corr_sum += r_ab
                        n_pairs += 1
            if n_pairs == 0:
                continue
            mean_corr = corr_sum / n_pairs

        if math.isfinite(mean_corr):
            como20_corr[t] = float(np.clip(mean_corr, -1.0, 1.0))

    return como20_corr, como20_n_valid


def classify_dual_track_action(
    *,
    state_code: str,
    crowd: Optional[float],
    s_como: Optional[float],
    crowd_4d_hi: Optional[float],
    prev_action_code: Optional[str] = None,
    prev_state_code: Optional[str] = None,
    prev_crowd_4d_hi: Optional[float] = None,
) -> dict:
    """Classify dual-track (V2.2 crowding + independent CoMo_20) action state with strict priority."""
    del prev_state_code, prev_crowd_4d_hi  # Retained only for signature compatibility; triggers track prev_action_code.
    como_ok = s_como is not None and math.isfinite(float(s_como))
    c4d_ok = crowd_4d_hi is not None and math.isfinite(float(crowd_4d_hi))

    if state_code == "CROWDED" and como_ok and float(s_como) >= COMO_HIGH_THRESH:
        out = {
            "code": "HOT_CROWDED_HIGH_COMO",
            "label": "红灯+高抱团 (真过热)",
            "tier": "danger",
            "is_alert": True,
            "hint": "全板块齐涨抱团，历史40日超额显著为负、尾部回撤加深，严禁追高并收紧风控",
        }
    elif state_code == "PULLBACK_HIGHVOL" and como_ok and float(s_como) >= COMO_HIGH_THRESH:
        out = {
            "code": "E7_S_PANIC_WASH",
            "label": "E7+高抱团 (S级错杀)",
            "tier": "opportunity_s",
            "is_alert": True,
            "hint": "低分放量急跌且全板块泥沙俱下无差别抛售，优先核对基本面后分批左侧加仓",
        }
    elif state_code == "PULLBACK_HIGHVOL" and como_ok and float(s_como) < COMO_HIGH_THRESH:
        out = {
            "code": "E7_A_SPLIT_WASH",
            "label": "E7+低抱团 (A级分化)",
            "tier": "opportunity_a",
            "is_alert": True,
            "hint": "低分放量但成分股走势分化，需逐票排查基本面雷区后再决定是否加仓",
        }
    elif state_code == "PULLBACK_HIGHVOL" and not como_ok:
        out = {
            "code": "E7_COMO_NA",
            "label": "E7放量回调 (抱团样本不足)",
            "tier": "watch",
            "is_alert": True,
            "hint": "触发低分放量洗盘，但抱团分位历史不足500日，请人工核对成分股是否普跌",
        }
    elif c4d_ok and float(crowd_4d_hi) >= COMO_4D_WARM_THRESH:
        out = {
            "code": "WARM_4D",
            "label": "四维风控偏热 (≥8.0)",
            "tier": "warn",
            "is_alert": True,
            "hint": "综合拥挤度与门控抱团度已达四维警戒线，警惕高位震荡、停止追涨",
        }
    elif not como_ok:
        out = {
            "code": "COMO_INSUFFICIENT",
            "label": "抱团样本不足",
            "tier": "na",
            "is_alert": False,
            "hint": "当前有效成分股或500日历史样本不足，已展示现有原始相关性与V2.2状态",
        }
    elif state_code == "CROWDED":
        out = {
            "code": "CROWDED_LOW_COMO",
            "label": "红灯+低抱团 (单票拉升)",
            "tier": "watch",
            "is_alert": False,
            "hint": "虽亮拥挤红灯但内部未全面抱团，多为龙头独立走强，不必过早下车",
        }
    else:
        out = {
            "code": "NORMAL",
            "label": "常态观察",
            "tier": "normal",
            "is_alert": False,
            "hint": "当前无极端抱团或恐慌错杀信号，按常规趋势纪律跟踪",
        }
    out["is_new_trigger"] = bool(out["is_alert"] and prev_action_code != out["code"])
    return out


def run_hysteresis_states(
    crowd_ema: np.ndarray,
    dd_gate: np.ndarray,
    d_vol: np.ndarray,
    start_idx: int,
    warm_in: float = HYST_WARM_IN,
    warm_out: float = HYST_WARM_OUT,
    crowd_in: float = HYST_CROWD_IN,
    crowd_out: float = HYST_CROWD_OUT,
    vol_hi: float = 7.0,
    vol_lo: float = 4.0,
) -> Tuple[List[str], List[str], List[int]]:
    """Run deterministic hysteresis lamp + non-contradictory low-score semantic tags."""
    n = len(crowd_ema)
    codes = [""] * n
    labels = [""] * n
    entries: List[int] = []
    hot_level = 0

    for i in range(start_idx, n):
        c = crowd_ema[i]
        if np.isnan(c):
            continue
        prev_hot = hot_level > 0
        if hot_level == 2:
            if c < warm_out:
                hot_level = 0
            elif c < crowd_out:
                hot_level = 1
        elif hot_level == 1:
            if c >= crowd_in:
                hot_level = 2
            elif c < warm_out:
                hot_level = 0
        else:
            if c >= crowd_in:
                hot_level = 2
            elif c >= warm_in:
                hot_level = 1

        if not prev_hot and hot_level > 0:
            entries.append(i)

        if hot_level == 2:
            codes[i] = "CROWDED"
            labels[i] = f"拥挤红灯 (≥{crowd_in:.1f}，退<{crowd_out:.1f}灭)"
        elif hot_level == 1:
            codes[i] = "WARM"
            labels[i] = f"偏热黄灯 (≥{warm_in:.1f}，退<{warm_out:.1f}灭)"
        elif c >= 5.0:
            codes[i] = "NEUTRAL"
            labels[i] = "常态中性"
        else:
            vol_v = d_vol[i]
            if not np.isnan(vol_v) and vol_v >= vol_hi:
                codes[i] = "PULLBACK_HIGHVOL"
                if not np.isnan(dd_gate[i]) and dd_gate[i] == 0.0:
                    labels[i] = "放量回调换手 (非冷清)"
                else:
                    labels[i] = "放量分歧低分 (非缩量)"
            elif not np.isnan(vol_v) and vol_v <= vol_lo:
                codes[i] = "COLD"
                labels[i] = "缩量冷清低位"
            else:
                codes[i] = "LOW_MILD"
                labels[i] = "温和低分区"
    return codes, labels, entries


def _connect_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    return conn


BUCKETS_DEF = (
    ("< 5.0 (低分区)", lambda x: x < 5.0),
    ("5.0 - 8.0 (常态中性)", lambda x: 5.0 <= x < 8.0),
    ("8.0 - 9.0 (偏热区)", lambda x: 8.0 <= x < 9.0),
    (">= 9.0 (拥挤红区)", lambda x: x >= 9.0),
)


def load_shared_market(
    conn: sqlite3.Connection,
    db_path: Path,
    wanted_syms: Set[str],
    *,
    strict_pit_disclosures: bool = False,
    mcap_fill_map: Optional[Dict[str, List[str]]] = None,
) -> dict:
    """Single-pass shared matrix load (prices, opens, DV, causal splits, mcap, PIT TTM) for a symbol set.

    The caller owns `conn` (read-only). `mcap_fill_map` controls the dual-class market-cap cross-fill
    (default `DUAL_CLASS_DV_MAP`, i.e. the original 7-basket behaviour).
    """
    fill_map = DUAL_CLASS_DV_MAP if mcap_fill_map is None else mcap_fill_map
    names_map = dict(conn.execute("SELECT symbol, company_name FROM security_master").fetchall())
    all_syms: Set[str] = {"SPY", "QQQ", "SOXX"} | set(wanted_syms)
    store: Optional[MarketStore] = None
    try:
        existing_syms = {
            r[0]
            for r in conn.execute(
                f"SELECT DISTINCT symbol FROM daily_price WHERE symbol IN ({','.join('?' for _ in all_syms)})",
                tuple(all_syms),
            ).fetchall()
        }
        all_syms = all_syms & existing_syms
        if "SPY" not in all_syms:
            raise ValueError("SPY daily_price missing in market.db")

        store = MarketStore(db_path, read_only=True)
        pb = PriceBook.load(store, sorted(all_syms))
        store.close()
        store = None

        suspect_dates: Dict[str, Set[str]] = defaultdict(set)
        for sym in all_syms:
            ser = pb._series.get(sym)
            if ser is None:
                continue
            for ndate, _ratio, kind in ser.notable:
                if kind == "split_suspect":
                    suspect_dates[sym].add(ndate)
            for lo, hi in pb._unresolved.get(sym, []):
                for d in ser.dates:
                    if lo <= d <= hi:
                        suspect_dates[sym].add(d)

        raw_calendar = list(pb.calendar)
        mkt_dv_map = load_market_daily_dv(conn, set(raw_calendar), suspect_dates)

        calendar: List[str] = []
        recent_counts: List[int] = []
        for d in raw_calendar:
            tot_dv, n_sym = mkt_dv_map.get(d, (0.0, 0))
            if n_sym < 500 or tot_dv <= 0:
                continue
            if len(recent_counts) >= 10:
                med = float(np.median(recent_counts[-20:]))
                if n_sym < 0.90 * med:
                    continue
            calendar.append(d)
            recent_counts.append(n_sym)

        n_days = len(calendar)
        if n_days < MA_WINDOW + PCTILE_WINDOW:
            raise ValueError(f"Insufficient clean trading days ({n_days}) for {MA_WINDOW}+{PCTILE_WINDOW} lookback")

        cal_idx = {d: i for i, d in enumerate(calendar)}
        adj_close_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        adj_close_by_sym_date: Dict[str, Dict[str, float]] = {}
        cum_bars_matrix: Dict[str, np.ndarray] = {s: np.zeros(n_days, dtype=int) for s in all_syms}

        for sym in all_syms:
            ser = pb._series.get(sym)
            if ser is None:
                continue
            s_map = dict(zip(ser.dates, ser.closes))
            adj_close_by_sym_date[sym] = s_map
            arr = adj_close_matrix[sym]
            cb = cum_bars_matrix[sym]
            running_bars = 0
            for i, d in enumerate(calendar):
                if d in s_map and d not in suspect_dates.get(sym, set()):
                    arr[i] = s_map[d]
                    running_bars += 1
                cb[i] = running_bars

        ret_matrix: Dict[str, np.ndarray] = {}
        for sym in all_syms:
            c = adj_close_matrix[sym]
            r = np.full(n_days, np.nan)
            r[1:] = c[1:] / c[:-1] - 1.0
            for sd in suspect_dates.get(sym, set()):
                if sd in cal_idx:
                    r[cal_idx[sd]] = np.nan
            ret_matrix[sym] = r

        sym_marks = ",".join("?" for _ in all_syms)
        dv_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        adj_open_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_open_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        raw_close_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        n_bad_open_rows = 0
        for sym, d, o, c, v in conn.execute(
            f"SELECT symbol, date, open, close, volume FROM daily_price "
            f"WHERE symbol IN ({sym_marks})",
            tuple(all_syms),
        ).fetchall():
            idx = cal_idx.get(d)
            if idx is None:
                continue
            o_ok = o is not None and math.isfinite(float(o)) and float(o) > 0
            c_ok = c is not None and math.isfinite(float(c)) and float(c) > 0
            if o_ok:
                raw_open_matrix[sym][idx] = float(o)
            if c_ok:
                raw_close_matrix[sym][idx] = float(c)
            if not c_ok or d in suspect_dates.get(sym, set()):
                continue
            if v is not None and math.isfinite(float(v)) and float(v) >= 0:
                dv_matrix[sym][idx] = float(c) * float(v)
            ac_val = adj_close_matrix[sym][idx]
            if o_ok and not np.isnan(ac_val):
                adj_open_matrix[sym][idx] = float(o) * (ac_val / float(c))
            else:
                n_bad_open_rows += 1

        splits_by_sym: Dict[str, List[Tuple[int, str, float]]] = defaultdict(list)
        causal_prev_close_ok: Dict[str, np.ndarray] = {}
        causal_cum_bars_matrix: Dict[str, np.ndarray] = {}
        causal_adj_close_matrix: Dict[str, np.ndarray] = {}
        causal_adj_close_by_sym_date: Dict[str, Dict[str, float]] = {}
        split_first_close_jump: Dict[str, Dict[int, int]] = {}
        if strict_pit_disclosures:
            for sym, sd, num, den in conn.execute(
                f"SELECT symbol, date, numerator, denominator FROM fmp_stock_splits "
                f"WHERE symbol IN ({sym_marks}) ORDER BY symbol, date",
                tuple(all_syms),
            ).fetchall():
                if num is None or den is None:
                    continue
                f_num, f_den = float(num), float(den)
                if not (math.isfinite(f_num) and math.isfinite(f_den) and f_num > 0 and f_den > 0):
                    continue
                f = f_num / f_den
                if f == 1.0 or max(f, 1.0 / f) < 1.05:
                    continue
                if sd >= calendar[0]:
                    split_pos = bisect.bisect_left(calendar, sd)
                    splits_by_sym[sym].append((split_pos, sd, f))

            for sym in all_syms:
                rc = raw_close_matrix[sym]
                ok_arr = np.zeros(n_days, dtype=bool)
                cb_arr = np.zeros(n_days, dtype=int)
                cac_arr = np.full(n_days, np.nan)
                cac_map: Dict[str, float] = {}
                sym_splits = splits_by_sym.get(sym, ())
                consumed_at: Dict[int, int] = {}
                split_mult = 1.0
                running_bars = 0

                for k in range(n_days):
                    rc_k = float(rc[k])
                    if not (math.isfinite(rc_k) and rc_k > 0.0):
                        cb_arr[k] = running_bars
                        continue
                    ok_k = True
                    if k >= 1:
                        rc_prev = float(rc[k - 1])
                        if math.isfinite(rc_prev) and rc_prev > 0.0:
                            rc_ratio = rc_k / rc_prev
                            matched_sp_idx: Optional[int] = None
                            matched_f = 1.0
                            for sp_idx, (split_pos, sd, f) in enumerate(sym_splits):
                                if sp_idx in consumed_at:
                                    continue
                                if sd <= calendar[k] and 0 <= (k - split_pos) <= 5:
                                    if (
                                        abs(math.log(rc_ratio)) >= abs(math.log(f)) / 2.0
                                        and abs(rc_ratio * f - 1.0) <= 0.25
                                    ):
                                        matched_sp_idx = sp_idx
                                        matched_f = f
                                        break
                            if matched_sp_idx is not None:
                                consumed_at[matched_sp_idx] = k
                                split_mult *= matched_f
                            elif rc_ratio < 0.55 or rc_ratio > 1.80:
                                ok_k = False
                    ok_arr[k] = ok_k
                    if ok_k:
                        running_bars += 1
                        cac_val = rc_k * split_mult
                        cac_arr[k] = cac_val
                        cac_map[calendar[k]] = cac_val
                    cb_arr[k] = running_bars

                causal_prev_close_ok[sym] = ok_arr
                causal_cum_bars_matrix[sym] = cb_arr
                causal_adj_close_matrix[sym] = cac_arr
                causal_adj_close_by_sym_date[sym] = cac_map
                split_first_close_jump[sym] = consumed_at

        on_ret_matrix: Dict[str, np.ndarray] = {}
        for sym in all_syms:
            if strict_pit_disclosures:
                ro = raw_open_matrix[sym]
                rc = raw_close_matrix[sym]
                ok_arr = causal_prev_close_ok[sym]
                sym_splits = splits_by_sym.get(sym, ())
                consumed_at = split_first_close_jump.get(sym, {})
                on_r = np.full(n_days, np.nan)
                for i in range(1, n_days):
                    if not ok_arr[i - 1]:
                        continue
                    ro_i = float(ro[i])
                    rc_prev = float(rc[i - 1])
                    if not (math.isfinite(ro_i) and ro_i > 0.0 and math.isfinite(rc_prev) and rc_prev > 0.0):
                        continue
                    raw_ratio = ro_i / rc_prev
                    f_eff = 1.0
                    for sp_idx, (split_pos, sd, f) in enumerate(sym_splits):
                        prev_jump = consumed_at.get(sp_idx)
                        if prev_jump is not None and prev_jump < i:
                            continue
                        if sd <= calendar[i] and 0 <= (i - split_pos) <= 5:
                            if (
                                abs(math.log(raw_ratio)) >= abs(math.log(f)) / 2.0
                                and abs(raw_ratio * f - 1.0) <= 0.25
                            ):
                                f_eff = f
                                break
                    adj_open_ratio = raw_ratio * f_eff
                    if 0.55 <= adj_open_ratio <= 1.80:
                        val = adj_open_ratio - 1.0
                        if math.isfinite(val) and val > -0.99:
                            on_r[i] = val
                on_ret_matrix[sym] = on_r
            else:
                ao = adj_open_matrix[sym]
                ac = adj_close_matrix[sym]
                on_r = np.full(n_days, np.nan)
                sd_set = suspect_dates.get(sym, set())
                for i in range(1, n_days):
                    if calendar[i] in sd_set or calendar[i - 1] in sd_set:
                        continue
                    if not np.isnan(ao[i]) and ao[i] > 0 and not np.isnan(ac[i - 1]) and ac[i - 1] > 0:
                        val = float(ao[i] / ac[i - 1] - 1.0)
                        if math.isfinite(val) and val > -0.99:
                            on_r[i] = val
                on_ret_matrix[sym] = on_r

        mcap_raw: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
        for sym, d, mc in conn.execute(
            f"SELECT symbol, date, market_cap FROM historical_market_cap "
            f"WHERE symbol IN ({sym_marks}) AND market_cap > 0 ORDER BY symbol, date",
            tuple(all_syms),
        ).fetchall():
            mcap_raw[sym].append((d, float(mc)))

        mcap_clean: Dict[str, List[Tuple[str, float]]] = {}
        n_mcap_dropped = 0
        for sym, pts in mcap_raw.items():
            cleaned = sanitize_symbol_mcap_series(pts, adj_close_by_sym_date.get(sym, {}))
            n_mcap_dropped += len(pts) - len(cleaned)
            mcap_clean[sym] = cleaned

        mcap_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
        for sym, pts in mcap_clean.items():
            arr = mcap_matrix[sym]
            for d, mc in pts:
                idx = cal_idx.get(d)
                if idx is not None:
                    arr[idx] = mc

        for prim, secs in fill_map.items():
            if prim not in mcap_matrix:
                continue
            p_arr = mcap_matrix[prim]
            for sec in secs:
                if sec not in mcap_matrix:
                    continue
                s_arr = mcap_matrix[sec]
                fill_mask = np.isnan(p_arr) & (~np.isnan(s_arr))
                p_arr[fill_mask] = s_arr[fill_mask]

        for sym in all_syms:
            arr = mcap_matrix[sym]
            ac = adj_close_matrix[sym]
            last_valid_idx: Optional[int] = None
            last_valid_mc: float = np.nan
            for i, d in enumerate(calendar):
                if not np.isnan(arr[i]):
                    last_valid_idx = i
                    last_valid_mc = arr[i]
                elif last_valid_idx is not None:
                    gap = (datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(calendar[last_valid_idx], "%Y-%m-%d")).days
                    if (
                        0 < gap <= 15
                        and not np.isnan(ac[i])
                        and not np.isnan(ac[last_valid_idx])
                        and ac[last_valid_idx] > 0
                    ):
                        arr[i] = last_valid_mc * (ac[i] / ac[last_valid_idx])

        causal_mcap_matrix: Dict[str, np.ndarray] = {}
        if strict_pit_disclosures:
            causal_mcap_matrix = {s: np.full(n_days, np.nan) for s in all_syms}
            for sym, pts in mcap_raw.items():
                c_pts = sanitize_symbol_mcap_series(pts, causal_adj_close_by_sym_date.get(sym, {}))
                arr = causal_mcap_matrix[sym]
                for d, mc in c_pts:
                    idx = cal_idx.get(d)
                    if idx is not None:
                        arr[idx] = mc

            for prim, secs in fill_map.items():
                if prim not in causal_mcap_matrix:
                    continue
                p_arr = causal_mcap_matrix[prim]
                for sec in secs:
                    if sec not in causal_mcap_matrix:
                        continue
                    s_arr = causal_mcap_matrix[sec]
                    fill_mask = np.isnan(p_arr) & (~np.isnan(s_arr))
                    p_arr[fill_mask] = s_arr[fill_mask]

            for sym in all_syms:
                arr = causal_mcap_matrix[sym]
                cac = causal_adj_close_matrix[sym]
                ok_arr = causal_prev_close_ok[sym]
                last_valid_idx: Optional[int] = None
                last_valid_mc: float = np.nan
                for i, d in enumerate(calendar):
                    if not np.isnan(arr[i]):
                        last_valid_idx = i
                        last_valid_mc = arr[i]
                    elif last_valid_idx is not None and ok_arr[i]:
                        gap = (datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(calendar[last_valid_idx], "%Y-%m-%d")).days
                        if (
                            0 < gap <= 15
                            and not np.isnan(cac[i])
                            and not np.isnan(cac[last_valid_idx])
                            and cac[last_valid_idx] > 0
                        ):
                            arr[i] = last_valid_mc * (cac[i] / cac[last_valid_idx])

        spy_ret = ret_matrix["SPY"]
        spy_on = on_ret_matrix["SPY"]
        fx_table = load_fx_table(conn)
        ttm_events = load_pit_ttm_fundamentals(conn, sorted(all_syms), fx_table, calendar[-1])
    finally:
        if store is not None:
            store.close()

    ni_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
    rev_matrix: Dict[str, np.ndarray] = {s: np.full(n_days, np.nan) for s in all_syms}
    for sym, evs in ttm_events.items():
        effs = [e[0] for e in evs]
        ni_arr = ni_matrix[sym]
        rev_arr = rev_matrix[sym]
        for i, d in enumerate(calendar):
            j = bisect.bisect_right(effs, d) - 1
            if j >= 0:
                _, fdate, ni_val, rev_val, k_win = evs[j]
                if rev_val is None:
                    continue
                stale_days = (datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(fdate, "%Y-%m-%d")).days
                max_stale = 270 if k_win == 2 else 200
                if stale_days <= max_stale:
                    if ni_val is not None:
                        ni_arr[i] = ni_val
                    rev_arr[i] = rev_val

    mkt_tot_dv = np.array([mkt_dv_map[d][0] for d in calendar], dtype=float)
    spy_nav = np.ones(n_days, dtype=float)
    for i in range(1, n_days):
        spy_nav[i] = spy_nav[i - 1] * (1.0 + (spy_ret[i] if not np.isnan(spy_ret[i]) else 0.0))

    return {
        "all_syms": all_syms,
        "names_map": names_map,
        "calendar": calendar,
        "n_days": n_days,
        "cal_idx": cal_idx,
        "suspect_dates": suspect_dates,
        "adj_close_matrix": adj_close_matrix,
        "cum_bars_matrix": cum_bars_matrix,
        "ret_matrix": ret_matrix,
        "on_ret_matrix": on_ret_matrix,
        "dv_matrix": dv_matrix,
        "mcap_matrix": mcap_matrix,
        "causal_prev_close_ok": causal_prev_close_ok,
        "causal_cum_bars_matrix": causal_cum_bars_matrix,
        "causal_adj_close_matrix": causal_adj_close_matrix,
        "causal_mcap_matrix": causal_mcap_matrix,
        "ni_matrix": ni_matrix,
        "rev_matrix": rev_matrix,
        "mkt_tot_dv": mkt_tot_dv,
        "spy_ret": spy_ret,
        "spy_on": spy_on,
        "spy_nav": spy_nav,
        "n_mcap_dropped": n_mcap_dropped,
        "n_bad_open_rows": n_bad_open_rows,
    }


def snapshot_members_by_day(
    shared: dict, b: dict, *, strict_pit_disclosures: bool
) -> Tuple[List[List[str]], List[List[str]]]:
    """Daily active member / DV-extra lists from PIT snapshots + IPO warm-up bars (original 7-basket rule)."""
    calendar = shared["calendar"]
    all_syms = shared["all_syms"]
    snaps = b["snapshots"]
    snap_dates = [sn[0] for sn in snaps]
    ipo_warm = b["ipo_warmup_bars"]
    cb_src = shared["causal_cum_bars_matrix"] if strict_pit_disclosures else shared["cum_bars_matrix"]
    mem_by_day: List[List[str]] = []
    dvx_by_day: List[List[str]] = []
    for day_idx, d in enumerate(calendar):
        k = bisect.bisect_right(snap_dates, d) - 1
        if k < 0:
            if strict_pit_disclosures and b["has_pre2026_pit_holdings"]:
                mem_by_day.append([])
                dvx_by_day.append([])
                continue
            k = 0
        _, mem_raw, dvx_raw = snaps[k]
        mem_by_day.append([s for s in mem_raw if s in all_syms and cb_src[s][day_idx] >= ipo_warm])
        dvx_by_day.append([s for s in dvx_raw if s in all_syms and cb_src[s][day_idx] >= ipo_warm])
    return mem_by_day, dvx_by_day


def _unknown_latest(as_of: str) -> dict:
    """Build a fail-closed UNKNOWN latest dict when as_of has no valid crowding observation."""
    return {
        "date": as_of,
        "crowding": None,
        "crowding_raw": None,
        "crowd_v1": None,
        "state_code": "UNKNOWN",
        "state_label": "UNKNOWN",
        "d_ret": None,
        "d_vol": None,
        "d_val": None,
        "bias200_pct": None,
        "p_bias200": None,
        "s_mom_raw": None,
        "s_mom": None,
        "exvol20_pct": None,
        "p_exvol_raw": None,
        "dd60_pct": None,
        "dd_gate": None,
        "s_exvol_raw": None,
        "s_exvol": None,
        "dv5_usd_bn": None,
        "dv5_share_pct": None,
        "p_dvshare": None,
        "s_dvshare_raw": None,
        "s_dvshare": None,
        "turn5_pct": None,
        "p_turn": None,
        "s_turn_raw": None,
        "s_turn": None,
        "sp_pct": None,
        "ps_multiple": None,
        "val_window_days": None,
        "p_sp_raw_pctile": None,
        "p_sp_crowd": None,
        "s_val_raw": None,
        "s_val": None,
        "max_crowding_hist": None,
        "max_crowding_date": None,
        "como20_corr": None,
        "como20_n_valid": None,
        "como20_valid_days": None,
        "p_como_raw": None,
        "s_como_raw": None,
        "s_como": None,
        "como_is_high": None,
        "s_como_gated_raw": None,
        "s_como_gated": None,
        "crowd_4d_hi": None,
        "dual_action_code": None,
        "dual_action_label": None,
        "dual_action_tier": None,
        "dual_action_is_alert": False,
        "dual_action_is_new": False,
        "dual_action_hint": None,
    }


def _empty_basket_shell(code: str, b: dict, calendar: Sequence[str]) -> Tuple[dict, dict]:
    """Build empty-shell payload and full arrays when a basket has zero valid crowding days."""
    n_days = len(calendar)
    first_disclosure_date = b["snapshots"][0][0] if b.get("snapshots") else None
    payload_b = {
        "id": code,
        "name": b["name"],
        "kind": b["kind"],
        "has_pre2026_pit_holdings": b["has_pre2026_pit_holdings"],
        "weekly_pit_start": b["weekly_pit_start"],
        "source_note": b["source_note"],
        "n_members": 0,
        "valid_start": None,
        "valid_end": None,
        "n_valid_days": 0,
        "latest": _unknown_latest(calendar[-1]),
        "bucket_stats": [],
        "episodes_ge8": [],
        "constituents_top": [],
        "constituents_total_count": 0,
        "series": [],
    }
    full_b = {
        "id": code,
        "name": b["name"],
        "kind": b["kind"],
        "has_pre2026_pit_holdings": b["has_pre2026_pit_holdings"],
        "weekly_pit_start": b["weekly_pit_start"],
        "first_disclosure_date": first_disclosure_date,
        "first_i": None,
        "last_i": None,
        "valid": np.zeros(n_days, dtype=bool),
        "b_ret": np.full(n_days, np.nan, dtype=float),
        "b_on": np.full(n_days, np.nan, dtype=float),
        "b_nav": np.full(n_days, np.nan, dtype=float),
        "crowd": np.full(n_days, np.nan, dtype=float),
        "crowd_raw": np.full(n_days, np.nan, dtype=float),
        "crowd_v1": np.full(n_days, np.nan, dtype=float),
        "d_ret": np.full(n_days, np.nan, dtype=float),
        "d_vol": np.full(n_days, np.nan, dtype=float),
        "d_val": np.full(n_days, np.nan, dtype=float),
        "dd60": np.full(n_days, np.nan, dtype=float),
        "dd_gate": np.full(n_days, np.nan, dtype=float),
        "states": ["UNKNOWN"] * n_days,
        "state_labels": ["UNKNOWN"] * n_days,
        "hyst_entries": [],
        "sub_raw": {
            "mom": np.full(n_days, np.nan, dtype=float),
            "exvol": np.full(n_days, np.nan, dtype=float),
            "exvol_ug": np.full(n_days, np.nan, dtype=float),
            "dvshare": np.full(n_days, np.nan, dtype=float),
            "turn": np.full(n_days, np.nan, dtype=float),
            "val": np.full(n_days, np.nan, dtype=float),
            "val500": np.full(n_days, np.nan, dtype=float),
        },
        "sub_ema": {
            "mom": np.full(n_days, np.nan, dtype=float),
            "exvol": np.full(n_days, np.nan, dtype=float),
            "dvshare": np.full(n_days, np.nan, dtype=float),
            "turn": np.full(n_days, np.nan, dtype=float),
            "val": np.full(n_days, np.nan, dtype=float),
        },
        "como20_corr": np.full(n_days, np.nan, dtype=float),
        "como20_n_valid": np.zeros(n_days, dtype=int),
        "s_como_raw": np.full(n_days, np.nan, dtype=float),
        "s_como": np.full(n_days, np.nan, dtype=float),
        "s_como_gated_raw": np.full(n_days, np.nan, dtype=float),
        "s_como_gated": np.full(n_days, np.nan, dtype=float),
        "crowd_4d_hi": np.full(n_days, np.nan, dtype=float),
    }
    return payload_b, full_b


def compute_basket_series(
    shared: dict,
    code: str,
    b: dict,
    members_by_day: Sequence[Sequence[str]],
    dvx_by_day: Sequence[Sequence[str]],
    *,
    strict_pit_disclosures: bool,
    dual_map: Optional[Dict[str, List[str]]] = None,
    extra_valid_mask: Optional[np.ndarray] = None,
    require_full: bool = True,
    series_start_idx: Optional[int] = None,
) -> Optional[Tuple[dict, dict, Tuple[int, int]]]:
    """Compute one basket's V2.2 payload + full float64 arrays from shared matrices.

    `series_start_idx` (late-activating baskets): NAV-derived inputs (MA200 bias, DD60 gate) and the
    dollar-volume share are masked until enough bars exist after activation, so flat pre-activation
    NAV / zero-DV days never enter the rolling percentile windows. Default None = original behaviour.

    Returns (payload_basket, full_basket, (n_open_deferred, n_close_carry)); None only when
    `require_full=False` and the basket never produces a valid crowding observation.
    """
    dmap = DUAL_CLASS_DV_MAP if dual_map is None else dual_map
    calendar = shared["calendar"]
    n_days = shared["n_days"]
    names_map = shared["names_map"]
    ret_matrix = shared["ret_matrix"]
    on_ret_matrix = shared["on_ret_matrix"]
    dv_matrix = shared["dv_matrix"]
    mcap_matrix = shared["mcap_matrix"]
    causal_prev_close_ok = shared["causal_prev_close_ok"]
    causal_mcap_matrix = shared["causal_mcap_matrix"]
    ni_matrix = shared["ni_matrix"]
    rev_matrix = shared["rev_matrix"]
    mkt_tot_dv = shared["mkt_tot_dv"]
    spy_ret = shared["spy_ret"]
    first_disclosure_date = b["snapshots"][0][0] if b.get("snapshots") else None
    n_open_deferred = 0
    n_close_carry = 0

    b_ret = np.full(n_days, np.nan)
    b_on = np.full(n_days, np.nan)
    b_dv_1d = np.zeros(n_days, dtype=float)
    turnover_1d = np.full(n_days, np.nan)
    tot_mcap_series = np.full(n_days, np.nan)
    sp_series = np.full(n_days, np.nan)
    ep_series = np.full(n_days, np.nan)
    last_known_mc_by_sym: Dict[str, float] = {}
    last_known_causal_mc_by_sym: Dict[str, float] = {}

    for i in range(n_days):
        members_i, dv_extra_i = members_by_day[i], dvx_by_day[i]
        if not members_i:
            continue

        if i >= 1:
            members_prev = members_by_day[i - 1]
            if members_prev:
                if strict_pit_disclosures:
                    prev_ok = np.array([bool(causal_prev_close_ok[s][i - 1]) for s in members_prev], dtype=bool)
                    mcaps_prev = np.array([causal_mcap_matrix[s][i - 1] for s in members_prev], dtype=float)
                    elig_prev = prev_ok & (~np.isnan(mcaps_prev)) & (mcaps_prev > 0)
                    tot_mc_prev = float(np.sum(mcaps_prev[elig_prev])) if np.any(elig_prev) else 0.0
                    expected_mc_prev = sum(last_known_causal_mc_by_sym.get(s, 0.0) for s in members_prev)
                    denom_mc_prev = max(tot_mc_prev, expected_mc_prev)
                    if (
                        tot_mc_prev > 0
                        and tot_mc_prev >= 0.70 * denom_mc_prev
                        and int(np.sum(elig_prev)) >= max(1, math.ceil(0.70 * len(members_prev)))
                    ):
                        elig_members_prev = [m for m, fl in zip(members_prev, elig_prev) if fl]
                        mcaps_elig = mcaps_prev[elig_prev]
                        w_prev = mcaps_elig / tot_mc_prev

                        on_elig = np.array([on_ret_matrix[s][i] for s in elig_members_prev], dtype=float)
                        if np.all(np.isfinite(on_elig)):
                            cand_on = float(np.sum(w_prev * on_elig))
                            if math.isfinite(cand_on) and cand_on > -0.99:
                                b_on[i] = cand_on
                        else:
                            n_open_deferred += 1

                        rets_elig = np.array([ret_matrix[s][i] for s in elig_members_prev], dtype=float)
                        fin_r = np.isfinite(rets_elig)
                        if float(np.sum(mcaps_elig[fin_r])) >= 0.70 * denom_mc_prev:
                            if np.all(fin_r):
                                rets_filled = rets_elig
                            else:
                                n_close_carry += 1
                                rets_filled = np.where(
                                    fin_r,
                                    rets_elig,
                                    np.where(np.isfinite(on_elig), on_elig, 0.0),
                                )
                            b_ret[i] = float(np.sum(w_prev * rets_filled))
                else:
                    rets = np.array([ret_matrix[s][i] for s in members_prev], dtype=float)
                    mcaps_prev = np.array([mcap_matrix[s][i - 1] for s in members_prev], dtype=float)
                    has_mc = (~np.isnan(mcaps_prev)) & (mcaps_prev > 0)
                    tot_mc_prev = float(np.sum(mcaps_prev[has_mc])) if np.any(has_mc) else 0.0
                    valid_both = (~np.isnan(rets)) & has_mc
                    cov_mc_prev = float(np.sum(mcaps_prev[valid_both])) if np.any(valid_both) else 0.0
                    if tot_mc_prev > 0 and cov_mc_prev >= 0.70 * tot_mc_prev:
                        w = mcaps_prev[valid_both] / cov_mc_prev
                        b_ret[i] = float(np.sum(w * rets[valid_both]))
                        if not np.isnan(b_ret[i]):
                            on_rets = np.array([on_ret_matrix[s][i] for s in members_prev], dtype=float)
                            valid_on = (~np.isnan(on_rets)) & (~np.isnan(rets)) & has_mc
                            cov_mc_on = float(np.sum(mcaps_prev[valid_on])) if np.any(valid_on) else 0.0
                            if cov_mc_on >= 0.70 * tot_mc_prev:
                                w_on = mcaps_prev[valid_on] / cov_mc_on
                                cand_on = float(np.sum(w_on * on_rets[valid_on]))
                                if math.isfinite(cand_on) and cand_on > -0.99:
                                    b_on[i] = cand_on

        dv_all_i = sorted(set(members_i) | set(dv_extra_i))
        b_dv_1d[i] = sum(
            0.0 if np.isnan(dv_matrix[s][i]) else float(dv_matrix[s][i])
            for s in dv_all_i
        )

        expected_mc = sum(last_known_mc_by_sym.get(s, 0.0) for s in members_i)
        dv_sum, mc_sum, n_ok = 0.0, 0.0, 0
        rev_sum, mc_sp_sum = 0.0, 0.0
        ni_sum, mc_ep_sum = 0.0, 0.0
        for s in members_i:
            dv_v = dv_matrix[s][i]
            mc_v = mcap_matrix[s][i]
            if strict_pit_disclosures:
                cmc_v = causal_mcap_matrix[s][i]
                if not np.isnan(cmc_v) and cmc_v > 0:
                    last_known_causal_mc_by_sym[s] = float(cmc_v)
            if not np.isnan(mc_v) and mc_v > 0:
                last_known_mc_by_sym[s] = float(mc_v)
            if not np.isnan(dv_v) and not np.isnan(mc_v) and mc_v > 0:
                dv_sum += dv_v
                mc_sum += mc_v
                n_ok += 1
                for sec in dmap.get(s, []):
                    if sec in dv_extra_i and not np.isnan(dv_matrix[sec][i]):
                        dv_sum += dv_matrix[sec][i]
            if not np.isnan(mc_v) and mc_v > 0:
                rev_v = rev_matrix[s][i]
                ni_v = ni_matrix[s][i]
                if not np.isnan(rev_v) and rev_v > 0:
                    rev_sum += rev_v
                    mc_sp_sum += mc_v
                if not np.isnan(ni_v):
                    ni_sum += ni_v
                    mc_ep_sum += mc_v

        min_cnt_ok = n_ok >= max(1, math.ceil(0.6 * len(members_i)))
        mcap_cov_ok = (expected_mc <= 0.0) or (mc_sum >= 0.70 * expected_mc)
        if min_cnt_ok and mc_sum > 0 and mcap_cov_ok:
            turnover_1d[i] = dv_sum / mc_sum
            tot_mcap_series[i] = mc_sum
            if mc_sp_sum >= 0.70 * mc_sum:
                sp_series[i] = rev_sum / mc_sp_sum
            if mc_ep_sum >= 0.70 * mc_sum:
                ep_series[i] = ni_sum / mc_ep_sum

    b_nav = np.ones(n_days, dtype=float)
    for i in range(1, n_days):
        b_nav[i] = b_nav[i - 1] * (1.0 + (b_ret[i] if not np.isnan(b_ret[i]) else 0.0))

    ma200 = pd.Series(b_nav).rolling(MA_WINDOW, min_periods=MA_WINDOW).mean().to_numpy()
    bias200 = b_nav / ma200 - 1.0
    mom243 = np.full(n_days, np.nan)
    mom243[MOM_V1_WINDOW:] = b_nav[MOM_V1_WINDOW:] / b_nav[:-MOM_V1_WINDOW] - 1.0

    ex_ret = b_ret - spy_ret
    exvol20 = np.full(n_days, np.nan)
    dd60 = np.full(n_days, np.nan)
    dd_gate = np.full(n_days, np.nan)
    for i in range(VOL_WINDOW, n_days):
        seg = ex_ret[i - VOL_WINDOW + 1 : i + 1]
        if np.sum(~np.isnan(seg)) >= 16:
            exvol20[i] = float(np.nanstd(seg, ddof=1) * math.sqrt(252))
    for i in range(DD_GATE_LOOKBACK - 1, n_days):
        pk = float(np.max(b_nav[i - DD_GATE_LOOKBACK + 1 : i + 1]))
        d_val_dd = 1.0 - b_nav[i] / pk
        dd60[i] = d_val_dd
        dd_gate[i] = compute_dd_gate(d_val_dd)

    dv_share_1d = np.where(mkt_tot_dv > 0, b_dv_1d / mkt_tot_dv, np.nan)
    if series_start_idx is not None and series_start_idx > 0:
        s0 = int(series_start_idx)
        bias200[: min(n_days, s0 + MA_WINDOW - 1)] = np.nan
        dd60[: min(n_days, s0 + DD_GATE_LOOKBACK - 1)] = np.nan
        dd_gate[: min(n_days, s0 + DD_GATE_LOOKBACK - 1)] = np.nan
        dv_share_1d[:s0] = np.nan
    b_dv_5d = pd.Series(b_dv_1d).rolling(VOL_SMOOTH_DAYS, min_periods=VOL_SMOOTH_DAYS).mean().to_numpy()
    dv_share_5d = pd.Series(dv_share_1d).rolling(VOL_SMOOTH_DAYS, min_periods=VOL_SMOOTH_DAYS).mean().to_numpy()
    turnover_5d = pd.Series(turnover_1d).rolling(VOL_SMOOTH_DAYS, min_periods=VOL_SMOOTH_DAYS).mean().to_numpy()

    p_bias200, _ = roll_pctile_bounded(bias200, PCTILE_WINDOW, PCTILE_WINDOW)
    p_exvol_raw, _ = roll_pctile_bounded(exvol20, PCTILE_WINDOW, PCTILE_WINDOW)
    p_dvshare5, _ = roll_pctile_bounded(dv_share_5d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_turn5, _ = roll_pctile_bounded(turnover_5d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_sp_raw, val_win_used = roll_pctile_bounded(sp_series, VAL_PCTILE_MIN_WINDOW, VAL_PCTILE_MAX_WINDOW)
    p_sp_crowd = 100.0 - p_sp_raw

    s_mom_raw = p_bias200 / 10.0
    s_exvol_ug = p_exvol_raw / 10.0
    s_exvol_raw = s_exvol_ug * dd_gate
    s_dvshare_raw = p_dvshare5 / 10.0
    s_turn_raw = p_turn5 / 10.0
    s_val_raw = p_sp_crowd / 10.0

    crowd_raw = (
        0.5 * (s_mom_raw + s_exvol_raw)
        + 0.5 * (s_dvshare_raw + s_turn_raw)
        + s_val_raw
    ) / 3.0

    joint_valid = ~np.isnan(crowd_raw)
    if extra_valid_mask is not None:
        joint_valid &= np.asarray(extra_valid_mask, dtype=bool)
    valid_raw_idxs = [i for i in range(n_days) if joint_valid[i]]
    if not valid_raw_idxs:
        if require_full:
            raise ValueError(f"Basket {code} produced zero valid crowding observations")
        return None
    first_i = valid_raw_idxs[0]
    last_i = valid_raw_idxs[-1]
    if require_full and last_i != n_days - 1:
        raise ValueError(
            f"Basket {code} latest valid crowding date {calendar[last_i]} lags market as_of {calendar[-1]}"
        )

    s_mom = ema_joint_valid(s_mom_raw, joint_valid, POST_EMA_SPAN)
    s_exvol = ema_joint_valid(s_exvol_raw, joint_valid, POST_EMA_SPAN)
    s_dvshare = ema_joint_valid(s_dvshare_raw, joint_valid, POST_EMA_SPAN)
    s_turn = ema_joint_valid(s_turn_raw, joint_valid, POST_EMA_SPAN)
    s_val = ema_joint_valid(s_val_raw, joint_valid, POST_EMA_SPAN)

    d_ret = 0.5 * (s_mom + s_exvol)
    d_vol = 0.5 * (s_dvshare + s_turn)
    d_val = s_val
    crowd = (d_ret + d_vol + d_val) / 3.0

    crowd_direct_ema = ema_joint_valid(crowd_raw, joint_valid, POST_EMA_SPAN)
    max_lin_err = float(np.nanmax(np.abs(crowd[joint_valid] - crowd_direct_ema[joint_valid])))
    if not (math.isfinite(max_lin_err) and max_lin_err < 1e-11):
        raise RuntimeError(f"Linear EMA additivity violated on {code}: {max_lin_err}")

    state_codes, state_labels, hyst_entries = run_hysteresis_states(crowd, dd_gate, d_vol, first_i)

    # Independent CoMo_20 crowding-comovement dimension (strictly post-V2.2; never alters crowd/states/valid)
    if strict_pit_disclosures:
        cac_matrix = shared["causal_adj_close_matrix"]
        basket_syms = {s for m in members_by_day for s in m}
        como_ret_matrix = {
            s: _causal_ret_from_close(cac_matrix[s])
            for s in basket_syms
            if s in cac_matrix
        }
        como_spy_ret = _causal_ret_from_close(cac_matrix["SPY"]) if "SPY" in cac_matrix else spy_ret
    else:
        como_ret_matrix = ret_matrix
        como_spy_ret = spy_ret

    como20_corr, como20_n_valid = compute_como20_corr(
        como_ret_matrix,
        como_spy_ret,
        members_by_day,
        window=COMO_WINDOW,
        min_overlap=COMO_MIN_OVERLAP,
        min_members=COMO_MIN_MEMBERS,
    )
    if series_start_idx is not None and series_start_idx > 0:
        como_cut = min(n_days, int(series_start_idx) + COMO_WINDOW - 1)
        como20_corr[:como_cut] = np.nan
        como20_n_valid[:como_cut] = 0

    p_como_raw, _ = roll_pctile_bounded(como20_corr, PCTILE_WINDOW, PCTILE_WINDOW)
    s_como_raw = p_como_raw / 10.0
    s_como_valid = np.isfinite(s_como_raw)
    if extra_valid_mask is not None:
        s_como_valid &= np.asarray(extra_valid_mask, dtype=bool)
    s_como = ema_joint_valid(s_como_raw, s_como_valid, POST_EMA_SPAN)

    s_como_gated_raw = s_como_raw * dd_gate
    s_como_gated_valid = np.isfinite(s_como_gated_raw)
    if extra_valid_mask is not None:
        s_como_gated_valid &= np.asarray(extra_valid_mask, dtype=bool)
    s_como_gated = ema_joint_valid(s_como_gated_raw, s_como_gated_valid, POST_EMA_SPAN)

    crowd_4d_hi = np.where(
        np.isfinite(crowd) & np.isfinite(s_como_gated),
        (1.0 - COMO_4D_HI_WEIGHT) * crowd + COMO_4D_HI_WEIGHT * s_como_gated,
        np.nan,
    )
    como20_valid_corr_days = int(np.sum(np.isfinite(como20_corr[: last_i + 1])))
    prev_action_code: Optional[str] = None
    if last_i > first_i:
        prev_action_code = classify_dual_track_action(
            state_code=state_codes[last_i - 1],
            crowd=float(crowd[last_i - 1]),
            s_como=float(s_como[last_i - 1]),
            crowd_4d_hi=float(crowd_4d_hi[last_i - 1]),
        )["code"]
    dual_action = classify_dual_track_action(
        state_code=state_codes[last_i],
        crowd=float(crowd[last_i]),
        s_como=float(s_como[last_i]),
        crowd_4d_hi=float(crowd_4d_hi[last_i]),
        prev_action_code=prev_action_code,
    )

    p_mom243_v1, _ = roll_pctile_bounded(mom243, PCTILE_WINDOW, PCTILE_WINDOW)
    p_dvs1_v1, _ = roll_pctile_bounded(dv_share_1d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_trn1_v1, _ = roll_pctile_bounded(turnover_1d, PCTILE_WINDOW, PCTILE_WINDOW)
    p_ep_raw_v1, _ = roll_pctile_bounded(ep_series, PCTILE_WINDOW, PCTILE_WINDOW)
    p_ep_inv_v1 = 100.0 - p_ep_raw_v1
    p_sp_500_raw, _ = roll_pctile_bounded(sp_series, PCTILE_WINDOW, PCTILE_WINDOW)
    p_sp_500_inv = 100.0 - p_sp_500_raw
    p_val_v1 = np.full(n_days, np.nan)
    for i in range(PCTILE_WINDOW - 1, n_days):
        ep_w = ep_series[i - PCTILE_WINDOW + 1 : i + 1]
        ve = ep_w[~np.isnan(ep_w)]
        if len(ve) >= PCTILE_WINDOW - 1 and np.min(ve) > 0:
            p_val_v1[i] = p_ep_inv_v1[i]
        else:
            p_val_v1[i] = p_sp_500_inv[i]
    crowd_v1 = (
        0.5 * (p_mom243_v1 / 10.0 + s_exvol_ug)
        + 0.5 * (p_dvs1_v1 / 10.0 + p_trn1_v1 / 10.0)
        + (p_val_v1 / 10.0)
    ) / 3.0

    fwd20_ret = np.full(n_days, np.nan)
    fwd60_ret = np.full(n_days, np.nan)
    fwd60_mdd = np.full(n_days, np.nan)
    all_fwd_idxs = []
    for i in range(first_i, n_days):
        if np.isnan(crowd[i]):
            continue
        if i + 20 < n_days:
            fwd20_ret[i] = b_nav[i + 20] / b_nav[i] - 1.0
        if i + 60 < n_days:
            fwd60_ret[i] = b_nav[i + 60] / b_nav[i] - 1.0
            path60 = b_nav[i : i + 61]
            fwd60_mdd[i] = float(np.min(path60 / np.maximum.accumulate(path60) - 1.0))
            all_fwd_idxs.append(i)

    if all_fwd_idxs:
        base_r60 = float(np.mean(fwd60_ret[all_fwd_idxs]) * 100)
        base_mdd60 = float(np.mean(fwd60_mdd[all_fwd_idxs]) * 100)
        base_p15 = float(np.mean(fwd60_mdd[all_fwd_idxs] <= -0.15) * 100)
    else:
        base_r60, base_mdd60, base_p15 = 0.0, 0.0, 0.0

    b_stats = [
        {
            "bucket": "全部日期基线 (无条件平均)",
            "n_days": len(all_fwd_idxs),
            "fwd60_mean": _safe_round(base_r60, 2),
            "fwd60_vs_base": 0.0,
            "fwd60_mdd_mean": _safe_round(base_mdd60, 2),
            "prob_dd15_60d": _safe_round(base_p15, 1),
            "is_baseline": True,
        }
    ]
    for label, pred in BUCKETS_DEF:
        idxs = [i for i in all_fwd_idxs if pred(crowd[i])]
        if not idxs:
            b_stats.append({"bucket": label, "n_days": 0, "is_baseline": False})
            continue
        r60 = fwd60_ret[idxs]
        mdd60 = fwd60_mdd[idxs]
        m_r60 = float(np.mean(r60) * 100)
        b_stats.append(
            {
                "bucket": label,
                "n_days": len(idxs),
                "fwd60_mean": _safe_round(m_r60, 2),
                "fwd60_vs_base": _safe_round(m_r60 - base_r60, 2),
                "fwd60_mdd_mean": _safe_round(float(np.mean(mdd60) * 100), 2),
                "prob_dd15_60d": _safe_round(float(np.mean(mdd60 <= -0.15) * 100), 1),
                "is_baseline": False,
            }
        )

    episodes = []
    for idx_e in hyst_entries:
        episodes.append(
            {
                "date": calendar[idx_e],
                "score": _safe_round(crowd[idx_e], 2),
                "raw_score": _safe_round(crowd_raw[idx_e], 2),
                "fwd20_ret": None if np.isnan(fwd20_ret[idx_e]) else _safe_round(fwd20_ret[idx_e] * 100, 2),
                "fwd60_ret": None if np.isnan(fwd60_ret[idx_e]) else _safe_round(fwd60_ret[idx_e] * 100, 2),
                "fwd60_mdd": None if np.isnan(fwd60_mdd[idx_e]) else _safe_round(fwd60_mdd[idx_e] * 100, 2),
            }
        )

    latest_members, latest_dvx = members_by_day[last_i], dvx_by_day[last_i]
    n_price_ok = sum(1 for s in latest_members if not np.isnan(dv_matrix[s][last_i]))

    const_rows = []
    tot_mc_latest, tot_dv5_latest = 0.0, 0.0
    last5_slice = slice(max(0, last_i - 4), last_i + 1)
    for s in latest_members:
        mc_v = float(mcap_matrix[s][last_i]) if not np.isnan(mcap_matrix[s][last_i]) else 0.0
        syms_dv = [s] + [sec for sec in dmap.get(s, []) if sec in latest_dvx]
        dv5_v = 0.0
        for sd in syms_dv:
            seg_dv = dv_matrix[sd][last5_slice]
            dv5_v += float(np.nansum(seg_dv)) / 5.0
        if mc_v > 0 or dv5_v > 0:
            tot_mc_latest += mc_v
            tot_dv5_latest += dv5_v
            lbl = s if len(syms_dv) == 1 else f"{s}+{'+'.join(syms_dv[1:])}"
            const_rows.append(
                {
                    "symbol": lbl,
                    "name": (names_map.get(s) or s)[:26],
                    "mcap_bn": _safe_round(mc_v / 1e9, 1) or 0.0,
                    "dv5_bn": _safe_round(dv5_v / 1e9, 2) or 0.0,
                }
            )
    const_rows.sort(key=lambda x: x["dv5_bn"], reverse=True)
    for r in const_rows:
        r["mcap_wt_pct"] = _safe_round(r["mcap_bn"] * 1e9 / tot_mc_latest * 100, 2) if tot_mc_latest > 0 else 0.0
        r["dv_wt_pct"] = _safe_round(r["dv5_bn"] * 1e9 / tot_dv5_latest * 100, 2) if tot_dv5_latest > 0 else 0.0

    ytd_year = calendar[last_i][:4]
    ytd_prev_idx = max(0, bisect.bisect_left(calendar, f"{ytd_year}-01-01") - 1)
    ytd_base = b_nav[ytd_prev_idx]
    full_base = b_nav[first_i]

    series_rows = []
    for i in range(first_i, n_days):
        if np.isnan(crowd[i]):
            continue
        series_rows.append(
            {
                "d": calendar[i],
                "nav_full": _safe_round(b_nav[i] / full_base * 100.0, 2),
                "nav_2026": _safe_round(b_nav[i] / ytd_base * 100.0, 2),
                "c": _safe_round(crowd[i], 2),
                "c_raw": _safe_round(crowd_raw[i], 2),
                "c_v1": None if np.isnan(crowd_v1[i]) else _safe_round(crowd_v1[i], 2),
                "st": state_codes[i],
                "st_lbl": state_labels[i],
                "s_mom": _safe_round(s_mom[i], 2),
                "s_vol": _safe_round(s_exvol[i], 2),
                "s_dvs": _safe_round(s_dvshare[i], 2),
                "s_trn": _safe_round(s_turn[i], 2),
                "s_val": _safe_round(s_val[i], 2),
                "s_como": None if np.isnan(s_como[i]) else _safe_round(s_como[i], 2),
            }
        )

    if last_i != n_days - 1:
        latest = _unknown_latest(calendar[-1])
    else:
        latest = {
            "date": calendar[last_i],
            "crowding": _safe_round(crowd[last_i], 2),
            "crowding_raw": _safe_round(crowd_raw[last_i], 2),
            "crowd_v1": None if np.isnan(crowd_v1[last_i]) else _safe_round(crowd_v1[last_i], 2),
            "state_code": state_codes[last_i],
            "state_label": state_labels[last_i],
            "d_ret": _safe_round(d_ret[last_i], 2),
            "d_vol": _safe_round(d_vol[last_i], 2),
            "d_val": _safe_round(d_val[last_i], 2),
            "bias200_pct": _safe_round(bias200[last_i] * 100, 2),
            "p_bias200": _safe_round(p_bias200[last_i], 1),
            "s_mom_raw": _safe_round(s_mom_raw[last_i], 2),
            "s_mom": _safe_round(s_mom[last_i], 2),
            "exvol20_pct": _safe_round(exvol20[last_i] * 100, 2),
            "p_exvol_raw": _safe_round(p_exvol_raw[last_i], 1),
            "dd60_pct": _safe_round(dd60[last_i] * 100, 1),
            "dd_gate": _safe_round(dd_gate[last_i], 2),
            "s_exvol_raw": _safe_round(s_exvol_raw[last_i], 2),
            "s_exvol": _safe_round(s_exvol[last_i], 2),
            "dv5_usd_bn": _safe_round(b_dv_5d[last_i] / 1e9, 2),
            "dv5_share_pct": _safe_round(dv_share_5d[last_i] * 100, 2),
            "p_dvshare": _safe_round(p_dvshare5[last_i], 1),
            "s_dvshare_raw": _safe_round(s_dvshare_raw[last_i], 2),
            "s_dvshare": _safe_round(s_dvshare[last_i], 2),
            "turn5_pct": _safe_round(turnover_5d[last_i] * 100, 3),
            "p_turn": _safe_round(p_turn5[last_i], 1),
            "s_turn_raw": _safe_round(s_turn_raw[last_i], 2),
            "s_turn": _safe_round(s_turn[last_i], 2),
            "sp_pct": _safe_round(sp_series[last_i] * 100, 2),
            "ps_multiple": _safe_round(1.0 / sp_series[last_i], 2) if sp_series[last_i] > 0 else None,
            "val_window_days": int(val_win_used[last_i]),
            "p_sp_raw_pctile": _safe_round(p_sp_raw[last_i], 1),
            "p_sp_crowd": _safe_round(p_sp_crowd[last_i], 1),
            "s_val_raw": _safe_round(s_val_raw[last_i], 2),
            "s_val": _safe_round(s_val[last_i], 2),
            "max_crowding_hist": _safe_round(float(np.nanmax(crowd)), 2),
            "max_crowding_date": calendar[int(np.nanargmax(crowd))],
            "como20_corr": _safe_round(como20_corr[last_i], 3),
            "como20_n_valid": int(como20_n_valid[last_i]),
            "como20_valid_days": como20_valid_corr_days,
            "p_como_raw": _safe_round(p_como_raw[last_i], 1),
            "s_como_raw": _safe_round(s_como_raw[last_i], 2),
            "s_como": _safe_round(s_como[last_i], 2),
            "como_is_high": None if np.isnan(s_como[last_i]) else bool(float(s_como[last_i]) >= COMO_HIGH_THRESH),
            "s_como_gated_raw": _safe_round(s_como_gated_raw[last_i], 2),
            "s_como_gated": _safe_round(s_como_gated[last_i], 2),
            "crowd_4d_hi": _safe_round(crowd_4d_hi[last_i], 2),
            "dual_action_code": dual_action["code"],
            "dual_action_label": dual_action["label"],
            "dual_action_tier": dual_action["tier"],
            "dual_action_is_alert": bool(dual_action["is_alert"]),
            "dual_action_is_new": bool(dual_action["is_new_trigger"]),
            "dual_action_hint": dual_action["hint"],
        }

    payload_b = {
        "id": code,
        "name": b["name"],
        "kind": b["kind"],
        "has_pre2026_pit_holdings": b["has_pre2026_pit_holdings"],
        "weekly_pit_start": b["weekly_pit_start"],
        "source_note": b["source_note"],
        "n_members": n_price_ok,
        "valid_start": calendar[first_i],
        "valid_end": calendar[last_i],
        "n_valid_days": len(series_rows),
        "latest": latest,
        "bucket_stats": b_stats,
        "episodes_ge8": episodes,
        "constituents_top": const_rows[:20],
        "constituents_total_count": len(const_rows),
        "series": series_rows,
    }
    full_b = {
        "id": code,
        "name": b["name"],
        "kind": b["kind"],
        "has_pre2026_pit_holdings": b["has_pre2026_pit_holdings"],
        "weekly_pit_start": b["weekly_pit_start"],
        "first_disclosure_date": first_disclosure_date,
        "first_i": int(first_i),
        "last_i": int(last_i),
        "valid": joint_valid.copy(),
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
            "val500": p_sp_500_inv / 10.0,
        },
        "sub_ema": {
            "mom": s_mom,
            "exvol": s_exvol,
            "dvshare": s_dvshare,
            "turn": s_turn,
            "val": s_val,
        },
        "como20_corr": como20_corr,
        "como20_n_valid": como20_n_valid,
        "s_como_raw": s_como_raw,
        "s_como": s_como,
        "s_como_gated_raw": s_como_gated_raw,
        "s_como_gated": s_como_gated,
        "crowd_4d_hi": crowd_4d_hi,
    }


    return payload_b, full_b, (n_open_deferred, n_close_carry)


def compute_crowding_full(
    db_path: Path,
    *,
    strict_pit_disclosures: bool = False,
    require_full: bool = True,
) -> Tuple[dict, dict]:
    """Compute V2.2 crowding payload and full-precision float64 arrays for backtesting (strictly read-only)."""
    if not db_path.is_file():
        raise FileNotFoundError(f"market.db not found: {db_path}")

    conn = _connect_readonly_sqlite(db_path)
    try:
        baskets = load_baskets_pit(conn)
        wanted: Set[str] = set()
        for b in baskets.values():
            wanted.update(b["all_members"])
            wanted.update(b["all_dv_extra"])
        shared = load_shared_market(conn, db_path, wanted, strict_pit_disclosures=strict_pit_disclosures)
    finally:
        conn.close()

    calendar = shared["calendar"]
    n_days = shared["n_days"]
    results: dict = {
        "version": "v2.2_codex_audited",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": calendar[-1],
        "calendar_start": calendar[0],
        "n_trading_days": n_days,
        "sanitized_mcap_anomalies": shared["n_mcap_dropped"],
        "baskets": {},
        "equal_basket_regime_summary": [],
    }
    full_baskets: Dict[str, dict] = {}
    n_partial_open_deferred_days = 0
    n_partial_close_carry_days = 0

    expected_codes = ("SOX", "IGV", "XLF", "QQQ", "MEMORY", "SEMI_EQUIP", "HYPERSCALERS")
    for code in expected_codes:
        b = baskets.get(code)
        if not b or not b["snapshots"]:
            raise ValueError(f"Missing constituent snapshots for required basket: {code}")
        mem_by_day, dvx_by_day = snapshot_members_by_day(shared, b, strict_pit_disclosures=strict_pit_disclosures)
        out = compute_basket_series(
            shared, code, b, mem_by_day, dvx_by_day,
            strict_pit_disclosures=strict_pit_disclosures,
            require_full=require_full,
        )
        if out is None:
            payload_b, full_b = _empty_basket_shell(code, b, calendar)
            n_od, n_cc = 0, 0
        else:
            payload_b, full_b, (n_od, n_cc) = out
        n_partial_open_deferred_days += n_od
        n_partial_close_carry_days += n_cc
        results["baskets"][code] = payload_b
        full_baskets[code] = full_b

    summary_table = []
    for code, b in results["baskets"].items():
        if not b.get("bucket_stats"):
            continue
        base = b["bucket_stats"][0]
        s_map = {st["bucket"]: st for st in b["bucket_stats"]}
        low_st = s_map["< 5.0 (低分区)"]
        hot8 = s_map["8.0 - 9.0 (偏热区)"]
        hot9 = s_map[">= 9.0 (拥挤红区)"]
        n_hot = hot8["n_days"] + hot9["n_days"]
        if n_hot > 0:
            hot_r60 = (
                ((hot8["fwd60_mean"] or 0.0) * hot8["n_days"] if hot8["n_days"] else 0.0)
                + ((hot9["fwd60_mean"] or 0.0) * hot9["n_days"] if hot9["n_days"] else 0.0)
            ) / n_hot
            hot_p15 = (
                ((hot8["prob_dd15_60d"] or 0.0) * hot8["n_days"] if hot8["n_days"] else 0.0)
                + ((hot9["prob_dd15_60d"] or 0.0) * hot9["n_days"] if hot9["n_days"] else 0.0)
            ) / n_hot
        else:
            hot_r60, hot_p15 = None, None
        summary_table.append(
            {
                "code": code,
                "name": b["name"],
                "latest_crowd": b["latest"]["crowding"],
                "state_code": b["latest"]["state_code"],
                "state_label": b["latest"]["state_label"],
                "base_r60": base["fwd60_mean"],
                "base_p15": base["prob_dd15_60d"],
                "low_r60": low_st.get("fwd60_mean"),
                "hot_n": n_hot,
                "hot_r60": None if hot_r60 is None else _safe_round(hot_r60, 2),
                "hot_vs_base": None if hot_r60 is None or base["fwd60_mean"] is None else _safe_round(hot_r60 - base["fwd60_mean"], 2),
                "hot_p15": None if hot_p15 is None else _safe_round(hot_p15, 1),
            }
        )
    results["equal_basket_regime_summary"] = summary_table
    full_data = {
        "version": results["version"],
        "strict_pit_disclosures": bool(strict_pit_disclosures),
        "as_of": calendar[-1],
        "calendar_start": calendar[0],
        "calendar": list(calendar),
        "n_days": n_days,
        "spy_ret": shared["spy_ret"],
        "spy_on": shared["spy_on"],
        "spy_nav": shared["spy_nav"],
        "hygiene": {
            "sanitized_mcap_anomalies": shared["n_mcap_dropped"],
            "n_suspect_price_dates": sum(len(v) for v in shared["suspect_dates"].values()),
            "n_bad_open_rows": shared["n_bad_open_rows"],
            "n_partial_open_deferred_days": n_partial_open_deferred_days,
            "n_partial_close_carry_days": n_partial_close_carry_days,
        },
        "baskets": full_baskets,
    }
    return results, full_data


def compute_crowding_payload(db_path: Path) -> dict:
    """Compute full V2.2 crowding payload for all 7 US equity theme baskets (strictly read-only)."""
    return compute_crowding_full(db_path, strict_pit_disclosures=False)[0]
