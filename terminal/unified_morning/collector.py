"""Deterministic read-only data collector for the unified morning report (OWE-53).

All numeric indicators and filters are computed deterministically in Python:
1. Theme Bubble Map (62 L2 mutually-exclusive baskets + 12 cross-theme baskets)
   with weekly crowding + CoMo_20 overlay (no expansion beyond existing 27 groups).
2. Prosperity Momentum (latest weekly F2 + mom2 snapshot; no daily recompute).
3. Macro Market Indicators (30% active holdings trailing stop + BTC/QQQ/SOXX/SPY
   via tv_suite + M2 volume concentration + C6 crypto PMARP breadth + vol_env +
   semi_vol public metrics — private dollar NAV strictly stripped).
4. Top-100 US Equity Dollar-Volume Signals (tv_suite parity + Fable P1-5
   unadjusted split-gap gate + short-history fail-closed transparency).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3
import subprocess
from typing import Any, Mapping, Sequence

import numpy as np

from src.indicators.tv_suite import (
    _pine_ema,
    compute_extremity_v6_1,
    compute_supertrend_cow,
    compute_vol_rvol,
    detect_first_red_diamond,
    summarize_latest_bar,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MARKET_DB = REPO_ROOT / "data" / "market.db"
DEFAULT_CACHE_DIR = REPO_ROOT / "data" / "morning_cache"

from terminal.unified_morning.bubble_layout import L1_COLORS, short_label_for

# Exact aliases mapping weekly crowding benchmark IDs onto L2 baskets when names differ
CROWDING_BASKET_ALIASES: Mapping[str, str] = {
    "memory_storage": "MEMORY",
    "semi_equipment_materials": "SEMI_EQUIP",
    "hyperscale_ai_cloud": "HYPERSCALERS",
}

# Exact state codes from backtest/theme_crowding/bt_run.py:STATE_ZH
CROWDING_STATE_LABELS: Mapping[str, str] = {
    "CROWDED": "拥挤红灯",
    "WARM": "偏热黄灯",
    "NEUTRAL": "常态中性",
    "LOW_MILD": "温和低分",
    "COLD": "缩量冷清",
    "PULLBACK_HIGHVOL": "放量回调",
}

SPLIT_RATIO_HIGH = 1.90
SPLIT_RATIO_LOW = 0.52
SPLIT_OPEN_HIGH = 1.85
SPLIT_OPEN_LOW = 0.55
SPLIT_LOOKBACK_BARS = 550
SPLIT_TABLE_MATCH_DAYS = 4
SPLIT_OPEN_FACTOR_REL_TOL = 0.08
SPLIT_INTRADAY_RANGE_MAX = 0.22
SPLIT_CLOSE_OPEN_DRIFT_MAX = 0.18
COMMON_SPLIT_FACTORS: tuple[int, ...] = (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 50, 100)


@dataclass(frozen=True)
class SplitTableContext:
    """In-memory snapshot of ``fmp_stock_splits`` for fast fail-closed cross-checking."""

    available: bool
    synced_through: str | None
    records_by_symbol: Mapping[str, list[tuple[str, float, float, str]]]


def _valid_iso_date(val: Any) -> str | None:
    if not isinstance(val, str) or len(val) < 10:
        return None
    d = val[:10]
    try:
        datetime.strptime(d, "%Y-%m-%d")
        return d
    except ValueError:
        return None


def load_split_table_context(conn: sqlite3.Connection) -> SplitTableContext:
    """Load ``fmp_stock_splits`` when present; degrade cleanly to unavailable if absent."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fmp_stock_splits' LIMIT 1"
    ).fetchone()
    if not exists:
        return SplitTableContext(available=False, synced_through=None, records_by_symbol={})

    row = conn.execute(
        "SELECT MAX(substr(fetched_at, 1, 10)) FROM fmp_stock_splits"
    ).fetchone()
    synced_through = _valid_iso_date(row[0]) if row else None

    by_sym: dict[str, list[tuple[str, float, float, str]]] = {}
    for sym, dt, num, den, stype in conn.execute(
        "SELECT symbol, date, numerator, denominator, split_type FROM fmp_stock_splits"
    ):
        d = _valid_iso_date(dt)
        if not sym or not d:
            continue
        try:
            f_num = float(num)
            f_den = float(den)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(f_num) and math.isfinite(f_den) and f_num > 0.0 and f_den > 0.0):
            continue
        by_sym.setdefault(str(sym), []).append((d, f_num, f_den, str(stype or "stock-split")))

    return SplitTableContext(
        available=bool(synced_through or by_sym),
        synced_through=synced_through,
        records_by_symbol=by_sym,
    )


def _match_split_record(
    symbol: str | None,
    bar_date: str,
    close_ratio: float,
    split_ctx: SplitTableContext | None,
) -> tuple[str, float, float, str] | None:
    if not symbol or not split_ctx or not split_ctx.available:
        return None
    recs = split_ctx.records_by_symbol.get(symbol)
    if not recs:
        return None
    d_str = _valid_iso_date(bar_date)
    if not d_str:
        return None
    d0 = datetime.strptime(d_str, "%Y-%m-%d")
    for sdt, num, den, stype in recs:
        if max(num / den, den / num) < 1.4:
            continue
        d1 = datetime.strptime(sdt, "%Y-%m-%d")
        if abs((d1 - d0).days) > SPLIT_TABLE_MATCH_DAYS:
            continue
        # Forward split / spin-off (num > den) creates downward unadjusted jump (< 1.0);
        # Reverse split (num < den) creates upward unadjusted jump (> 1.0).
        if (num > den and close_ratio < 1.0) or (num < den and close_ratio > 1.0):
            return (sdt, num, den, stype)
    return None


def _match_common_split_factor(
    open_ratio: float,
    *,
    rel_tol: float = SPLIT_OPEN_FACTOR_REL_TOL,
) -> str | None:
    if not (math.isfinite(open_ratio) and open_ratio > 0.0):
        return None
    for k in COMMON_SPLIT_FACTORS:
        if abs(open_ratio - k) / k <= rel_tol:
            return f"1:{k}"
        inv = 1.0 / k
        if abs(open_ratio - inv) / inv <= rel_tol:
            return f"{k}:1"
    return None


def classify_unadjusted_split_bar(
    *,
    bar_date: str,
    prev_close: float,
    close: float,
    open_price: float | None = None,
    high: float | None = None,
    low: float | None = None,
    symbol: str | None = None,
    split_ctx: SplitTableContext | None = None,
    ratio_high: float = SPLIT_RATIO_HIGH,
    ratio_low: float = SPLIT_RATIO_LOW,
) -> tuple[bool, dict | None]:
    """Plan A two-tier unadjusted-split classifier for one adjacent bar pair.

    1. Cross-check ``fmp_stock_splits`` (±4 calendar days, matching direction).
    2. When no split-table hit exists, inspect overnight ``open / prev_close``
       jump and intraday range so genuine catalyst rallies/crashes (e.g. MRNA
       2026-08-19) pass cleanly while unadjusted ETF/unsynced splits fail closed.
    """
    if not (math.isfinite(prev_close) and math.isfinite(close) and prev_close > 0.0 and close > 0.0):
        return True, {
            "date": str(bar_date),
            "prev_close": prev_close,
            "close": close,
            "ratio": None,
            "reason": "非正或非有限收盘价",
        }

    close_ratio = close / prev_close
    if ratio_low < close_ratio < ratio_high:
        return False, None

    # Tier 1: Confirmed corporate action in fmp_stock_splits
    sp_hit = _match_split_record(symbol, bar_date, close_ratio, split_ctx)
    if sp_hit is not None:
        sdt, num, den, stype = sp_hit
        return True, {
            "date": str(bar_date),
            "prev_close": round(prev_close, 4),
            "close": round(close, 4),
            "ratio": round(close_ratio, 4),
            "reason": f"未复权拆股/合股跳变 {close_ratio:.2f}x（命中 fmp_stock_splits {sdt} {num:g}:{den:g} {stype}）",
        }

    # Legacy close-only callers (no open provided) keep fail-closed fallback
    if open_price is None or not (math.isfinite(open_price) and open_price > 0.0):
        return True, {
            "date": str(bar_date),
            "prev_close": round(prev_close, 4),
            "close": round(close, 4),
            "ratio": round(close_ratio, 4),
            "reason": f"单日收盘跳变 {close_ratio:.2f}x（缺开盘价，保守疑似未复权拆股/合股）",
        }

    open_ratio = open_price / prev_close
    is_overnight_jump = open_ratio >= SPLIT_OPEN_HIGH or open_ratio <= SPLIT_OPEN_LOW
    if not is_overnight_jump:
        # Intraday surge/crash without overnight split jump -> genuine market move
        return False, None

    close_open_drift = abs(close / open_price - 1.0)
    intraday_ok = close_open_drift <= SPLIT_CLOSE_OPEN_DRIFT_MAX
    if (
        high is not None
        and low is not None
        and math.isfinite(high)
        and math.isfinite(low)
        and high >= low > 0.0
    ):
        intraday_range = (high - low) / open_price
        intraday_ok = intraday_ok and (intraday_range <= SPLIT_INTRADAY_RANGE_MAX)

    if not intraday_ok:
        return False, None

    bar_iso = _valid_iso_date(bar_date)
    in_synced_window = bool(
        split_ctx
        and split_ctx.available
        and split_ctx.synced_through
        and bar_iso
        and bar_iso <= split_ctx.synced_through
    )
    near_factor = _match_common_split_factor(open_ratio)

    if not in_synced_window:
        fac_note = f"近似 {near_factor} " if near_factor else ""
        return True, {
            "date": str(bar_date),
            "prev_close": round(prev_close, 4),
            "close": round(close, 4),
            "ratio": round(close_ratio, 4),
            "reason": f"拆股表未同步窗口内隔夜跳空 {open_ratio:.2f}x（{fac_note}疑似未复权拆股/合股）",
        }

    if near_factor is not None:
        return True, {
            "date": str(bar_date),
            "prev_close": round(prev_close, 4),
            "close": round(close, 4),
            "ratio": round(close_ratio, 4),
            "reason": f"隔夜开盘跳空 {open_ratio:.2f}x（疑似未复权 {near_factor} 拆股/合股，拆股表缺失兜底）",
        }

    return False, None


def _open_ro(db_path: Path) -> sqlite3.Connection:
    p = Path(db_path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"SQLite database not found: {p}")
    return sqlite3.connect(f"file:{p}?mode=ro", uri=True)


def _date_to_unix_sec(date_str: str) -> float:
    dt = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return float(dt.timestamp())


def detect_unadjusted_split_gap(
    dates: Sequence[str],
    closes: Sequence[float],
    *,
    opens: Sequence[float] | None = None,
    highs: Sequence[float] | None = None,
    lows: Sequence[float] | None = None,
    symbol: str | None = None,
    split_ctx: SplitTableContext | None = None,
    lookback_bars: int = SPLIT_LOOKBACK_BARS,
    ratio_high: float = SPLIT_RATIO_HIGH,
    ratio_low: float = SPLIT_RATIO_LOW,
) -> tuple[bool, dict | None]:
    """Fail-closed detector for unadjusted stock splits inside the indicator window.

    Cross-checks ``fmp_stock_splits`` (when ``split_ctx`` is provided) and verifies
    overnight ``open / prev_close`` + intraday range signature (when OHLC arrays
    are provided) so genuine high-momentum rallies are not falsely quarantined.
    """
    n = len(closes)
    if n < 2:
        return False, None
    start = max(1, n - lookback_bars)
    for i in range(n - 1, start - 1, -1):
        flagged, detail = classify_unadjusted_split_bar(
            bar_date=str(dates[i]),
            prev_close=float(closes[i - 1]),
            close=float(closes[i]),
            open_price=float(opens[i]) if opens is not None and i < len(opens) else None,
            high=float(highs[i]) if highs is not None and i < len(highs) else None,
            low=float(lows[i]) if lows is not None and i < len(lows) else None,
            symbol=symbol,
            split_ctx=split_ctx,
            ratio_high=ratio_high,
            ratio_low=ratio_low,
        )
        if flagged:
            return True, detail
    return False, None


def latest_us_trade_date(conn: sqlite3.Connection, as_of: str | None = None) -> tuple[str, str]:
    """Return ``(as_of, prev_date)`` using SPY trading calendar in ``daily_price``."""
    if as_of:
        rows = conn.execute(
            "SELECT DISTINCT date FROM daily_price WHERE symbol='SPY' AND date <= ? ORDER BY date DESC LIMIT 2",
            (as_of,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT date FROM daily_price WHERE symbol='SPY' ORDER BY date DESC LIMIT 2"
        ).fetchall()
    if len(rows) < 2:
        raise ValueError("daily_price lacks at least 2 SPY trading dates")
    return str(rows[0][0]), str(rows[1][0])


def sync_cloud_morning_cache(
    cache_dir: Path = DEFAULT_CACHE_DIR,
    *,
    host: str = "aliyun",
    timeout: int = 30,
) -> dict[str, str | None]:
    """Read-only pull of lightweight cloud weekly/breadth JSON snapshots into local cache."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    remote_cmd = r"""python3 - <<'PY'
import json
from pathlib import Path

def latest_dir(base: Path):
    if not base.is_dir():
        return None
    dirs = sorted([p for p in base.iterdir() if p.is_dir()])
    return dirs[-1] if dirs else None

def read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p and p.is_file() else None

out = {}
pool_p = Path("/root/workspace/Finance/data/pool/prosperity_pool.json")
out["prosperity_pool"] = read_json(pool_p)

p_dir = latest_dir(Path("/root/workspace/Finance/data/prosperity-delivery/out"))
if p_dir:
    moms = sorted(p_dir.glob("momentum-*.json"))
    diffs = sorted(p_dir.glob("diff-*.json"))
    out["prosperity_momentum"] = read_json(moms[-1]) if moms else None
    out["prosperity_diff"] = read_json(diffs[-1]) if diffs else None
else:
    out["prosperity_momentum"] = None
    out["prosperity_diff"] = None

c_dir = latest_dir(Path("/root/workspace/Finance/data/theme-crowding-weekly/out"))
out["crowding_summary"] = read_json(c_dir / "summary.json") if c_dir else None

b_files = sorted(Path("/root/workspace/Quant/results/daily_rankings").glob("crypto_pmarp_breadth_*.json"))
out["crypto_breadth"] = read_json(b_files[-1]) if b_files else None

print(json.dumps(out, ensure_ascii=False))
PY"""
    res = subprocess.run(
        ["ssh", "-o", "ConnectTimeout=10", host, remote_cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Cloud cache pull failed (rc={res.returncode}): {res.stderr.strip()[:300]}")
    bundle = json.loads(res.stdout)
    written: dict[str, str | None] = {}
    for key in ("prosperity_pool", "prosperity_momentum", "prosperity_diff", "crowding_summary", "crypto_breadth"):
        payload = bundle.get(key)
        target = cache_dir / f"{key}.json"
        if payload is not None:
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(target)
            written[key] = str(target)
        else:
            written[key] = None
    return written


def _load_json_optional(path: Path | None) -> dict | None:
    if path is None or not Path(path).is_file():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ── Module 1: Theme Bubble Map (62 L2 + 12 Cross + Weekly Crowding/CoMo) ──


def collect_theme_bubbles(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    crowding_summary: Mapping[str, Any] | None = None,
    as_of: str | None = None,
) -> dict:
    """Build Module 1 Bubble Map payload for active L2 (62) and Cross (12) theme baskets."""
    with _open_ro(db_path) as conn:
        trade_date, prev_date = latest_us_trade_date(conn, as_of=as_of)

        l1_labels = {
            row[0]: row[1]
            for row in conn.execute("SELECT basket_id, label_zh FROM theme_baskets WHERE tier='l1'")
        }
        baskets_meta = conn.execute(
            """
            SELECT basket_id, label_zh, tier, parent_l1_id, sort_order
            FROM theme_baskets
            WHERE is_active = 1 AND tier IN ('l2', 'cross')
            ORDER BY tier, sort_order, basket_id
            """
        ).fetchall()

        # Members for L2 (mutually exclusive) and Cross (overlay)
        l2_members: dict[str, list[str]] = {}
        for sym, l2_id in conn.execute(
            "SELECT symbol, l2_id FROM stock_themes WHERE in_us_basket_calc = 1 AND l2_id IS NOT NULL"
        ):
            l2_members.setdefault(l2_id, []).append(sym)

        cross_members: dict[str, list[str]] = {}
        for sym, theme_id in conn.execute(
            """
            SELECT sct.symbol, sct.theme_id
            FROM stock_cross_themes sct
            JOIN stock_themes st ON st.symbol = sct.symbol
            WHERE st.in_us_basket_calc = 1
            """
        ):
            cross_members.setdefault(theme_id, []).append(sym)

        # Fetch two-day prices for all referenced symbols + split-table context
        split_ctx = load_split_table_context(conn)
        all_syms = sorted(
            {s for syms in l2_members.values() for s in syms}
            | {s for syms in cross_members.values() for s in syms}
        )
        prices_curr: dict[str, tuple[float | None, float | None, float | None, float, float]] = {}
        prices_prev: dict[str, float] = {}
        if all_syms:
            # SQLite parameter chunking for safety
            for chunk_start in range(0, len(all_syms), 400):
                chunk = all_syms[chunk_start : chunk_start + 400]
                placeholders = ",".join("?" for _ in chunk)
                for sym, d, open_p, high_p, low_p, close_p, vol in conn.execute(
                    f"SELECT symbol, date, open, high, low, close, volume FROM daily_price "
                    f"WHERE date IN (?, ?) AND symbol IN ({placeholders})",
                    [trade_date, prev_date, *chunk],
                ):
                    if close_p is None or close_p <= 0:
                        continue
                    if d == trade_date:
                        prices_curr[sym] = (
                            float(open_p) if open_p is not None else None,
                            float(high_p) if high_p is not None else None,
                            float(low_p) if low_p is not None else None,
                            float(close_p),
                            float(vol or 0.0),
                        )
                    elif d == prev_date:
                        prices_prev[sym] = float(close_p)

    crowd_baskets = (crowding_summary or {}).get("baskets") or {}
    crowd_as_of = (crowding_summary or {}).get("as_of")

    def _build_bucket(basket_id: str, label_zh: str, tier: str, parent_l1_id: str | None) -> dict:
        syms = l2_members.get(basket_id, []) if tier == "l2" else cross_members.get(basket_id, [])
        members_out = []
        clean_rets: list[float] = []
        dv_ret_num = 0.0
        dv_ret_den = 0.0
        total_dv = 0.0
        up_cnt = 0
        dn_cnt = 0
        split_cnt = 0

        for sym in syms:
            curr = prices_curr.get(sym)
            prev_c = prices_prev.get(sym)
            if curr is None:
                continue
            open_p, high_p, low_p, close_p, vol = curr
            dv = close_p * vol if vol > 0 else 0.0
            ret_1d: float | None = None
            split_suspect = False
            if prev_c is not None and prev_c > 0:
                is_sp, _ = classify_unadjusted_split_bar(
                    bar_date=trade_date,
                    prev_close=prev_c,
                    close=close_p,
                    open_price=open_p,
                    high=high_p,
                    low=low_p,
                    symbol=sym,
                    split_ctx=split_ctx,
                )
                if is_sp:
                    split_suspect = True
                    split_cnt += 1
                else:
                    ret_1d = (close_p / prev_c) - 1.0
                    clean_rets.append(ret_1d)
                    if ret_1d > 0:
                        up_cnt += 1
                    elif ret_1d < 0:
                        dn_cnt += 1
                    if dv > 0:
                        dv_ret_num += dv * ret_1d
                        dv_ret_den += dv
            total_dv += dv
            members_out.append({
                "symbol": sym,
                "close": round(close_p, 2),
                "ret_1d_pct": round(ret_1d * 100.0, 2) if ret_1d is not None else None,
                "dv_usd": round(dv, 0),
                "split_suspect": split_suspect,
            })

        members_out.sort(key=lambda m: (m["dv_usd"], m["ret_1d_pct"] or -999.0), reverse=True)
        avg_ret_pct = round(float(np.mean(clean_rets)) * 100.0, 2) if clean_rets else None
        dv_wt_ret_pct = round((dv_ret_num / dv_ret_den) * 100.0, 2) if dv_ret_den > 0 else avg_ret_pct

        crowd_key = basket_id if basket_id in crowd_baskets else CROWDING_BASKET_ALIASES.get(basket_id)
        crowd_row = crowd_baskets.get(crowd_key) if crowd_key else None
        state_code = crowd_row.get("state_code") if crowd_row else None

        return {
            "basket_id": basket_id,
            "label_zh": label_zh,
            "short_zh": short_label_for(basket_id, label_zh),
            "tier": tier,
            "parent_l1_id": parent_l1_id or "",
            "parent_l1": l1_labels.get(parent_l1_id or "", "跨界主题" if tier == "cross" else ""),
            "l1_color": L1_COLORS.get(parent_l1_id or "", "#475569"),
            "member_count": len(members_out),
            "up_count": up_cnt,
            "down_count": dn_cnt,
            "split_suspect_count": split_cnt,
            "avg_ret_1d_pct": avg_ret_pct,
            "dv_weighted_ret_1d_pct": dv_wt_ret_pct,
            "total_dv_usd": round(total_dv, 0),
            "crowd_covered": crowd_row is not None,
            "crowd_source_key": crowd_key if crowd_row is not None else None,
            "crowding": crowd_row.get("crowding") if crowd_row else None,
            "s_como": crowd_row.get("s_como") if crowd_row else None,
            "crowd_4d_hi": crowd_row.get("crowd_4d_hi") if crowd_row else None,
            "crowd_state": state_code,
            "crowd_state_label": CROWDING_STATE_LABELS.get(str(state_code), str(state_code)) if state_code else None,
            "members": members_out,
        }

    l2_list = []
    cross_list = []
    for bid, label_zh, tier, parent_l1_id, _ in baskets_meta:
        item = _build_bucket(bid, label_zh, tier, parent_l1_id)
        if item["member_count"] == 0:
            continue
        if tier == "l2":
            l2_list.append(item)
        else:
            cross_list.append(item)

    return {
        "as_of": trade_date,
        "prev_date": prev_date,
        "crowding_as_of": crowd_as_of,
        "l2_count": len(l2_list),
        "cross_count": len(cross_list),
        "l2_crowding_covered": sum(1 for b in l2_list if b["crowd_covered"]),
        "l2": l2_list,
        "cross": cross_list,
    }


# ── Module 2: Prosperity Momentum (Weekly Snapshot Reuse) ──


def collect_prosperity_momentum(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    pool_data: Mapping[str, Any] | None = None,
    momentum_data: Mapping[str, Any] | None = None,
    diff_data: Mapping[str, Any] | None = None,
    as_of: str | None = None,
) -> dict:
    """Build Module 2 payload strictly from the latest weekly prosperity/mom2 snapshot.

    Returns three explicit lists (each stock annotated with its mutually-exclusive L2
    theme bucket, never cross-themes):
    1. ``pool_members``   — latest Prosperity selected pool (F2)
    2. ``momentum_board`` — latest 14w Momentum2 Top board (``rank <= cut`` + up to Top 20)
    3. ``selected_picks`` — authoritative Prosperity ∩ Momentum2 intersection
    """
    if not pool_data or not momentum_data:
        return {
            "available": False,
            "reason": "缺少周度景气精选池或动量2号缓存快照（需先同步云端缓存）",
        }

    selection = momentum_data.get("selection") or {}
    selected_picks = selection.get("selected_picks") or []
    exited_picks = selection.get("exited_picks") or []
    pool_members = pool_data.get("members") or []
    cut = int(selection.get("cut") or 15)

    boards_14w = ((momentum_data.get("boards") or {}).get("14w")) or {}
    raw_scored = [r for r in (boards_14w.get("scored") or []) if r.get("rank") is not None]
    raw_scored.sort(key=lambda r: int(r["rank"]))
    mom_limit = max(cut, len(raw_scored))
    top_scored = raw_scored[: min(mom_limit, 25)]

    pool_rank_map = {
        m["symbol"]: (m.get("rank") or idx)
        for idx, m in enumerate(pool_members, 1)
        if isinstance(m, dict) and m.get("symbol")
    }
    pool_sym_set = set(pool_rank_map.keys())
    pick_symbols = [p["symbol"] for p in selected_picks if isinstance(p, dict) and p.get("symbol")]
    pick_sym_set = set(pick_symbols)
    exit_symbols = [e["symbol"] for e in exited_picks if isinstance(e, dict) and e.get("symbol")]
    mom_symbols = [r["symbol"] for r in top_scored if r.get("symbol")]
    all_syms = sorted(pool_sym_set | pick_sym_set | set(exit_symbols) | set(mom_symbols))

    # Read latest close + 1d return + EMA30 + mutually-exclusive L2 bucket (NO cross-themes)
    px_info: dict[str, dict] = {}
    l2_map: dict[str, tuple[str | None, str, str, str]] = {}
    with _open_ro(db_path) as conn:
        trade_date, _ = latest_us_trade_date(conn, as_of=as_of)
        if all_syms:
            for chunk_start in range(0, len(all_syms), 400):
                chunk = all_syms[chunk_start : chunk_start + 400]
                placeholders = ",".join("?" for _ in chunk)
                for sym, l2_id, l2_lbl, l1_id in conn.execute(
                    f"""
                    SELECT st.symbol, st.l2_id, tb.label_zh, tb.parent_l1_id
                    FROM stock_themes st
                    LEFT JOIN theme_baskets tb ON tb.basket_id = st.l2_id AND tb.tier = 'l2'
                    WHERE st.symbol IN ({placeholders})
                    """,
                    chunk,
                ):
                    lid_s = str(l2_id) if l2_id else ""
                    lbl_s = str(l2_lbl) if l2_lbl else "未归桶"
                    l2_map[str(sym)] = (
                        l2_id,
                        lbl_s,
                        short_label_for(lid_s, lbl_s) if lid_s else "未归桶",
                        L1_COLORS.get(str(l1_id or ""), "#64748B"),
                    )

        split_ctx = load_split_table_context(conn)
        for sym in all_syms:
            rows = conn.execute(
                "SELECT date, open, high, low, close FROM daily_price WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 60",
                (sym, trade_date),
            ).fetchall()
            if not rows:
                continue
            rows.reverse()
            closes = np.array([float(r[4]) for r in rows], dtype=np.float64)
            last_c = float(closes[-1])
            ret_1d = None
            if closes.size >= 2 and closes[-2] > 0:
                last_r = rows[-1]
                is_sp, _ = classify_unadjusted_split_bar(
                    bar_date=str(last_r[0]),
                    prev_close=float(closes[-2]),
                    close=last_c,
                    open_price=float(last_r[1]) if last_r[1] is not None else None,
                    high=float(last_r[2]) if last_r[2] is not None else None,
                    low=float(last_r[3]) if last_r[3] is not None else None,
                    symbol=sym,
                    split_ctx=split_ctx,
                )
                if not is_sp:
                    ret_1d = round(((last_c / float(closes[-2])) - 1.0) * 100.0, 2)
            above_ema30 = None
            if closes.size >= 30:
                alpha = 2.0 / 31.0
                ema = float(np.mean(closes[:30]))
                for val in closes[30:]:
                    ema = alpha * float(val) + (1.0 - alpha) * ema
                above_ema30 = bool(last_c >= ema)
            px_info[sym] = {
                "price_date": str(rows[-1][0]),
                "close": round(last_c, 2),
                "ret_1d_pct": ret_1d,
                "above_ema30": above_ema30,
            }

    def _l2_fields(sym: str) -> dict:
        lid, llbl, lshort, lcol = l2_map.get(sym, (None, "未归桶", "未归桶", "#64748B"))
        return {"l2_id": lid, "l2_label": llbl, "l2_short": lshort, "l1_color": lcol}

    def _l2_counts(items: list[dict]) -> list[dict]:
        counts: dict[str, tuple[int, str]] = {}
        for it in items:
            lbl = it.get("l2_short") or it.get("l2_label") or "未归桶"
            col = it.get("l1_color") or "#64748B"
            prev = counts.get(lbl)
            counts[lbl] = (prev[0] + 1, col) if prev else (1, col)
        return [
            {"l2_short": k, "count": v[0], "l1_color": v[1]}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[0]))
        ]

    enriched_pool = []
    for idx_m, m in enumerate(pool_members, 1):
        sym = m["symbol"]
        fam = m.get("family_scores") or {}
        enriched_pool.append({
            "pool_rank": m.get("rank") or idx_m,
            "symbol": sym,
            "grade": m.get("grade"),
            "score": round(float(m["score"]), 1) if m.get("score") is not None else None,
            "expectation_score": round(float(fam["expectation"]), 1) if fam.get("expectation") is not None else None,
            "in_intersection": sym in pick_sym_set,
            **_l2_fields(sym),
            **px_info.get(sym, {}),
        })

    enriched_momentum = []
    for r in top_scored:
        sym = r["symbol"]
        rk = int(r["rank"])
        enriched_momentum.append({
            "mom_rank": rk,
            "symbol": sym,
            "within_cut": rk <= cut,
            "score": round(float(r["score"]), 1) if r.get("score") is not None else None,
            "return_14w_pct": round(float(r["return"]) * 100.0, 1) if r.get("return") is not None else None,
            "drawdown_pct": round(float(r["drawdown"]) * 100.0, 1) if r.get("drawdown") is not None else None,
            "udv": round(float(r["udv"]), 2) if r.get("udv") is not None else None,
            "in_pool": sym in pool_sym_set,
            "in_intersection": sym in pick_sym_set,
            **_l2_fields(sym),
            **px_info.get(sym, {}),
        })

    enriched_picks = []
    for p in selected_picks:
        sym = p["symbol"]
        enriched_picks.append({
            "symbol": sym,
            "status": p.get("status"),
            "streak_weeks": p.get("streak_weeks"),
            "pool_rank": pool_rank_map.get(sym),
            "rank": p.get("rank"),
            "m2_ens": round(float(p["m2_ens"]), 1) if p.get("m2_ens") is not None else None,
            "return_14w_pct": round(float(p["return"]) * 100.0, 1) if p.get("return") is not None else None,
            "in_e70": p.get("in_e70"),
            **_l2_fields(sym),
            **px_info.get(sym, {}),
        })

    enriched_exits = []
    for e in exited_picks:
        sym = e["symbol"]
        enriched_exits.append({
            "symbol": sym,
            "reason": e.get("reason") or e.get("exit_reason") or "",
            **_l2_fields(sym),
            **px_info.get(sym, {}),
        })

    mom_in_cut = [x for x in enriched_momentum if x["within_cut"]]
    pick_by_sym = {p["symbol"]: p for p in enriched_picks}
    raw_intersection = []
    for m in mom_in_cut:
        if m["in_pool"]:
            sym = m["symbol"]
            sel_row = pick_by_sym.get(sym)
            if sel_row:
                raw_intersection.append({
                    **sel_row,
                    "selected": True,
                    "udv": m.get("udv"),
                    "reject_reason": None,
                })
            else:
                udv_val = m.get("udv")
                reason = f"UDV {udv_val:.2f} < 1.0（未达放量门槛）" if (udv_val is not None and udv_val < 1.0) else "未通过组合准入/锁仓门控"
                raw_intersection.append({
                    "symbol": sym,
                    "selected": False,
                    "status": "filtered",
                    "streak_weeks": 0,
                    "pool_rank": pool_rank_map.get(sym),
                    "rank": m["mom_rank"],
                    "m2_ens": m.get("score"),
                    "return_14w_pct": m.get("return_14w_pct"),
                    "udv": udv_val,
                    "reject_reason": reason,
                    **_l2_fields(sym),
                    **px_info.get(sym, {}),
                })
    # Also include any locked/selected picks whose current rank drifted past cut
    raw_syms = {x["symbol"] for x in raw_intersection}
    for p in enriched_picks:
        if p["symbol"] not in raw_syms:
            raw_intersection.append({**p, "selected": True, "reject_reason": None})

    return {
        "available": True,
        "weekly_as_of": momentum_data.get("as_of") or pool_data.get("as_of"),
        "price_date": trade_date,
        "scoring": momentum_data.get("scoring") or "mom2",
        "code_version": momentum_data.get("code_version") or (momentum_data.get("pool_binding") or {}).get("code_version"),
        "pool_size": len(pool_members),
        "max_holdings": selection.get("max_holdings", 10),
        "cut": cut,
        "added_to_pool": (diff_data or {}).get("added") or [],
        "removed_from_pool": (diff_data or {}).get("removed") or [],
        "pool_members": enriched_pool,
        "pool_l2_summary": _l2_counts(enriched_pool),
        "momentum_board": enriched_momentum,
        "momentum_cut_count": len(mom_in_cut),
        "momentum_l2_summary": _l2_counts(mom_in_cut),
        "raw_intersection": raw_intersection,
        "selected_picks": enriched_picks,
        "exited_picks": enriched_exits,
        "above_ema30_count": sum(1 for x in enriched_picks if x.get("above_ema30") is True),
    }


# ── Module 3 Helpers: M2 Volume Concentration + C6 Crypto Breadth + Macro Suite ──


def collect_volume_concentration(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    as_of: str | None = None,
) -> dict:
    """Reuse verified M2 volume concentration computation from scripts/morning_report.py."""
    try:
        from scripts.morning_report import (
            _compute_volume_concentration_payload,
            _load_volume_concentration_frames,
            _volconc_display_rows,
        )

        frames = _load_volume_concentration_frames(db_path=db_path, as_of=as_of)
        if not frames.get("available"):
            return {"available": False, "reason": frames.get("reason", "成交集中度数据不足")}
        payload = _compute_volume_concentration_payload(
            frames["share_df"],
            frames["members"],
            frames["spy_close"],
        )
        display = _volconc_display_rows(payload)
        return {"available": bool(display.get("available")), **display}
    except Exception as exc:
        return {"available": False, "reason": f"成交集中度计算失败: {exc}"}


def collect_crypto_breadth(breadth_data: Mapping[str, Any] | None) -> dict:
    """Parse latest C6 Crypto daily PMARP breadth JSON snapshot."""
    if not breadth_data:
        return {"available": False, "reason": "未找到 Crypto PMARP 宽度缓存快照"}
    if breadth_data.get("status") != "ok":
        return {
            "available": False,
            "as_of": breadth_data.get("as_of"),
            "reason": f"宽度快照状态异常: {breadth_data.get('status')}",
        }
    cur = breadth_data.get("current") or {}
    weak_pct = cur.get("weak_pct")
    strong_pct = cur.get("strong_pct")
    return {
        "available": True,
        "as_of": breadth_data.get("as_of"),
        "valid_count": cur.get("valid_count"),
        "eligible_count": cur.get("eligible_count"),
        "weak_count": cur.get("weak_count"),
        "weak_pct": round(float(weak_pct), 2) if weak_pct is not None else None,
        "weak_percentile": round(float(breadth_data["weak_percentile"]), 1)
        if breadth_data.get("weak_percentile") is not None
        else None,
        "strong_count": cur.get("strong_count"),
        "strong_pct": round(float(strong_pct), 2) if strong_pct is not None else None,
        "strong_percentile": round(float(breadth_data["strong_percentile"]), 1)
        if breadth_data.get("strong_percentile") is not None
        else None,
        "weak_alert": bool(weak_pct is not None and float(weak_pct) >= 50.0),
    }


def _fmt_stop_price(val: Any) -> str:
    if isinstance(val, (int, float)) and math.isfinite(float(val)):
        return f"{float(val):.2f}"
    return "—"


def evaluate_active_position_stop(
    summary: Mapping[str, Any] | None,
    *,
    now_sg_date: date | None = None,
) -> dict[str, Any]:
    """Classify 30% active-holding dual-rail stop state, distinguishing new breaks from stale states.

    Aligns with `render_ta_html.py` semantics:
    - Fail-closed when ST or Cow indicator is unready.
    - Only当日新破位 (ST翻空 / 奶牛翻空 within first-report window `now_sg_date <= bar_date + 1d`)
      raises `stop_is_new_trigger=True` (`🚨 清一半 (50%)` / `🚨 双破全清 (0%)`).
    - Historical single/double bear states without a new flip emit non-alarming stale badges
      (`⚠️ 留半仓 (50%)` / `⚠️ 存量双破未清 (0%)`) with `stop_is_new_trigger=False`.
    """
    s = summary or {}
    st_ready = bool(s.get("st_ready"))
    cow_ready = bool(s.get("cow_ready"))
    st_dir = s.get("st_dir")
    cow_dir = s.get("cow_dir")
    if (
        not st_ready
        or not cow_ready
        or st_dir not in ("做多", "做空")
        or cow_dir not in ("做多", "做空", "待确认")
    ):
        return {
            "stop_state": "unready",
            "stop_action": "⚠️ 指标未就绪",
            "stop_is_new_trigger": False,
            "stop_note": "ST 或奶牛通道样本不足，需人工核对",
        }

    in_first_window = True
    bar_date_raw = s.get("bar_date")
    if now_sg_date is not None and isinstance(bar_date_raw, str) and bar_date_raw:
        try:
            bar_d = date.fromisoformat(bar_date_raw[:10])
            in_first_window = now_sg_date <= (bar_d + timedelta(days=1))
        except ValueError:
            in_first_window = True

    st_bull = st_dir == "做多"
    cow_bull = cow_dir == "做多"
    events = set(s.get("trend_events") or ())
    st_new_break = (not st_bull) and ("ST翻空" in events) and in_first_window
    cow_new_break = (not cow_bull) and ("奶牛翻空" in events) and in_first_window

    if st_bull and cow_bull:
        return {
            "stop_state": "hold_100",
            "stop_action": "✅ 正常持有 (100%)",
            "stop_is_new_trigger": False,
            "stop_note": "双轨均守多，继续持有",
        }

    if st_bull != cow_bull:
        if not st_bull:
            is_new = st_new_break
            guard_desc = f"奶牛下沿 {_fmt_stop_price(s.get('cow_lower'))}"
            broken_desc = "ST 翻空"
        else:
            is_new = cow_new_break
            guard_desc = f"ST 止损 {_fmt_stop_price(s.get('st_val'))}"
            broken_desc = "奶牛通道待确认" if cow_dir == "待确认" else "奶牛翻空"

        if is_new:
            return {
                "stop_state": "cut_half_new",
                "stop_action": "🚨 清一半 (50%)",
                "stop_is_new_trigger": True,
                "stop_note": f"当日 {broken_desc}，剩余 50% 由 {guard_desc} 守护",
            }
        stale_note = (
            f"奶牛通道待确认，当前 50% 由 {guard_desc} 守护"
            if (cow_dir == "待确认" and st_bull)
            else f"单轨已破（存量），剩余 50% 由 {guard_desc} 守护"
        )
        return {
            "stop_state": "hold_50_stale",
            "stop_action": "⚠️ 留半仓 (50%)",
            "stop_is_new_trigger": False,
            "stop_note": stale_note,
        }

    # Neither rail is bullish (both bear, or ST bear + Cow pending)
    is_new = st_new_break or cow_new_break
    if cow_dir == "待确认":
        if is_new:
            return {
                "stop_state": "exit_all_new",
                "stop_action": "🚨 双破全清 (0%)",
                "stop_is_new_trigger": True,
                "stop_note": "当日 ST 翻空且奶牛通道待确认，有效多头轨归零",
            }
        return {
            "stop_state": "exit_all_stale",
            "stop_action": "⚠️ 存量未清 (0%)",
            "stop_is_new_trigger": False,
            "stop_note": "ST 已翻空且奶牛通道待确认（存量未清），请人工核对退出",
        }

    if is_new:
        return {
            "stop_state": "exit_all_new",
            "stop_action": "🚨 双破全清 (0%)",
            "stop_is_new_trigger": True,
            "stop_note": "当日触发双轨破位（ST/奶牛均空），执行清仓",
        }
    return {
        "stop_state": "exit_all_stale",
        "stop_action": "⚠️ 存量双破未清 (0%)",
        "stop_is_new_trigger": False,
        "stop_note": "双轨已破（存量未清），请人工核对是否已清仓",
    }


def _round2_or_none(val: Any) -> float | None:
    if val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return round(v, 2) if math.isfinite(v) else None


def _compute_weekly_sma50(dates: Sequence[str], closes: Sequence[float]) -> float | None:
    """Compute 50-week SMA using each ISO week's last closing price (including current partial week)."""
    weekly_closes: dict[tuple[int, int], float] = {}
    for d_raw, c_raw in zip(dates, closes):
        try:
            dt = date.fromisoformat(str(d_raw)[:10])
            c_val = float(c_raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(c_val):
            continue
        iso = dt.isocalendar()
        weekly_closes[(iso.year, iso.week)] = c_val
    if len(weekly_closes) < 50:
        return None
    ordered_keys = sorted(weekly_closes.keys())
    last_50 = [weekly_closes[k] for k in ordered_keys[-50:]]
    return round(sum(last_50) / 50.0, 2)


def _extract_benchmark_chart_series(
    dates: Sequence[str],
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    tr: Mapping[str, np.ndarray],
    ex: Mapping[str, np.ndarray],
    vr: Mapping[str, np.ndarray],
    *,
    bars: int = 75,
) -> tuple[dict, float | None, float | None]:
    """Slice trailing benchmark OHLCV + tv_suite indicator series and sparse events for D2 charts."""
    n = len(dates)
    ema20_arr = _pine_ema(np.asarray(closes, dtype=np.float64), 20)
    ema20_last = _round2_or_none(ema20_arr[-1]) if ema20_arr.size > 0 else None
    w_sma50 = _compute_weekly_sma50(dates, closes)

    k = min(n, max(0, int(bars)))
    start = n - k

    out_dates: list[str] = []
    out_o: list[float | None] = []
    out_h: list[float | None] = []
    out_l: list[float | None] = []
    out_c: list[float | None] = []
    out_st: list[float | None] = []
    out_st_dir: list[int | None] = []
    out_cow_u: list[float | None] = []
    out_cow_l: list[float | None] = []
    out_ema20: list[float | None] = []
    out_rvol: list[float | None] = []
    events: list[dict[str, Any]] = []

    st_ready_arr = tr["st_ready"]
    st_val_arr = tr["st_val"]
    st_dir_arr = tr["st_dir"]
    st_flip_long_arr = tr["st_flip_long"]
    st_flip_short_arr = tr["st_flip_short"]
    cow_ready_arr = tr["cow_ready"]
    cow_upper_arr = tr["cow_upper"]
    cow_lower_arr = tr["cow_lower"]
    cow_flip_long_arr = tr["cow_flip_long"]
    cow_flip_short_arr = tr["cow_flip_short"]
    panic_arr = ex["panic_bottom"]
    live_arr = ex["live"]
    rvol_arr = vr["rvol"]
    spike_up_arr = vr["spike_up"]
    spike_down_arr = vr["spike_down"]

    for i in range(start, n):
        i_rel = i - start
        d_str = str(dates[i])
        out_dates.append(d_str)
        out_o.append(_round2_or_none(opens[i]))
        out_h.append(_round2_or_none(highs[i]))
        out_l.append(_round2_or_none(lows[i]))
        out_c.append(_round2_or_none(closes[i]))

        st_rdy = bool(st_ready_arr[i])
        if st_rdy:
            st_v = _round2_or_none(st_val_arr[i])
            sd_raw = float(st_dir_arr[i])
            out_st.append(st_v)
            out_st_dir.append(int(sd_raw) if math.isfinite(sd_raw) and st_v is not None else None)
        else:
            out_st.append(None)
            out_st_dir.append(None)

        cow_rdy = bool(cow_ready_arr[i])
        out_cow_u.append(_round2_or_none(cow_upper_arr[i]) if cow_rdy else None)
        out_cow_l.append(_round2_or_none(cow_lower_arr[i]) if cow_rdy else None)
        out_ema20.append(_round2_or_none(ema20_arr[i]))
        out_rvol.append(_round2_or_none(rvol_arr[i]))

        if st_rdy and bool(st_flip_long_arr[i]):
            events.append({"idx": i_rel, "date": d_str, "kind": "st_flip_long", "price": _round2_or_none(lows[i])})
        if st_rdy and bool(st_flip_short_arr[i]):
            events.append({"idx": i_rel, "date": d_str, "kind": "st_flip_short", "price": _round2_or_none(highs[i])})
        if cow_rdy and bool(cow_flip_long_arr[i]):
            events.append({"idx": i_rel, "date": d_str, "kind": "cow_flip_long", "price": _round2_or_none(lows[i])})
        if cow_rdy and bool(cow_flip_short_arr[i]):
            events.append({"idx": i_rel, "date": d_str, "kind": "cow_flip_short", "price": _round2_or_none(highs[i])})
        if bool(panic_arr[i]) and bool(live_arr[i]):
            rd = detect_first_red_diamond(tr, ex, dates=dates, lookback_bars=30, idx=i)
            events.append({
                "idx": i_rel,
                "date": d_str,
                "kind": "red_diamond",
                "price": _round2_or_none(lows[i]),
                "is_first_30d": rd["status"] == "first_today",
            })
        if bool(spike_up_arr[i]):
            events.append({"idx": i_rel, "date": d_str, "kind": "spike_up", "price": _round2_or_none(closes[i])})
        if bool(spike_down_arr[i]):
            events.append({"idx": i_rel, "date": d_str, "kind": "spike_down", "price": _round2_or_none(closes[i])})

    chart_series = {
        "bars": k,
        "dates": out_dates,
        "o": out_o,
        "h": out_h,
        "l": out_l,
        "c": out_c,
        "st": out_st,
        "st_dir": out_st_dir,
        "cow_u": out_cow_u,
        "cow_l": out_cow_l,
        "ema20": out_ema20,
        "rvol": out_rvol,
        "w_sma50": w_sma50,
        "events": events,
    }
    return chart_series, ema20_last, w_sma50


def evaluate_ohlcv_tv_suite(
    symbol: str,
    *,
    market: str,
    dates: Sequence[str],
    timestamps_sec: Sequence[float],
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    source: str,
    check_split_gap: bool = False,
    split_ctx: SplitTableContext | None = None,
    chart_bars: int = 0,
) -> dict:
    """Run all three locked tv_suite indicators + 30d red diamond check on one OHLCV series."""
    if check_split_gap:
        has_gap, gap_detail = detect_unadjusted_split_gap(
            dates,
            closes,
            opens=opens,
            highs=highs,
            lows=lows,
            symbol=symbol,
            split_ctx=split_ctx,
        )
        if has_gap:
            return {
                "symbol": symbol,
                "status": "split_quarantined",
                "source": source,
                "reason": (gap_detail or {}).get("reason", "疑似未复权拆股断层"),
                "gap_detail": gap_detail,
            }

    tr = compute_supertrend_cow(opens, highs, lows, closes, timestamps_sec, d_pct_tail=15)
    ex = compute_extremity_v6_1(opens, highs, lows, closes, market=market)
    vr = compute_vol_rvol(opens, highs, lows, closes, volumes, vol_ma_len=20, rvol_len=120, thresh_val=2.0, mode="std")
    summary = summarize_latest_bar(tr, ex, vr, dates=dates)
    red_diamond = detect_first_red_diamond(tr, ex, dates=dates, lookback_bars=30)

    last_c = float(closes[-1])
    prev_c = float(closes[-2]) if len(closes) >= 2 else math.nan
    ret_1d_pct = round((last_c / prev_c - 1.0) * 100.0, 2) if math.isfinite(prev_c) and prev_c > 0 else None

    result: dict[str, Any] = {
        "symbol": symbol,
        "market": market,
        "status": "ok",
        "source": source,
        "close": round(last_c, 2),
        "ret_1d_pct": ret_1d_pct,
        "summary": summary,
        "red_diamond": red_diamond,
    }
    if chart_bars > 0:
        chart_series, ema20_last, w_sma50 = _extract_benchmark_chart_series(
            dates, opens, highs, lows, closes, tr, ex, vr, bars=chart_bars
        )
        summary["ema20"] = ema20_last
        summary["w_sma50"] = w_sma50
        result["chart_series"] = chart_series
    return result


def sanitize_semi_vol_public(semi_vol: Mapping[str, Any] | None) -> dict:
    """Extract strictly public semiconductor volatility & earnings metrics (NO private NAV)."""
    if not semi_vol:
        return {"available": False, "reason": "未采集半导体波动率数据"}
    symbols_in = semi_vol.get("symbols") or {}
    rows = []
    for sym in ("SOXX", "NVDA", "MU", "TSM", "AMD", "QQQ", "SPY"):
        s = symbols_in.get(sym)
        if not isinstance(s, dict):
            continue
        earnings = s.get("earnings") or {}
        iv_fresh = s.get("iv_freshness") if isinstance(s.get("iv_freshness"), Mapping) else {}
        iv_status = iv_fresh.get("status") or s.get("iv_status")
        rows.append({
            "symbol": sym,
            "price_date": s.get("price_date"),
            "close": s.get("close"),
            "ret_5d_pct": s.get("ret_5d_pct"),
            "ret_20d_pct": s.get("ret_20d_pct"),
            "iv_30d_pct": round(float(s["iv_30d"]) * 100.0, 1) if s.get("iv_30d") is not None else None,
            "hv_20d_pct": round(float(s["hv20_clean"]) * 100.0, 1) if s.get("hv20_clean") is not None else None,
            "hv_30d_pct": round(float(s["hv30_clean"]) * 100.0, 1) if s.get("hv30_clean") is not None else None,
            "iv_minus_hv_pp": s.get("iv_minus_hv_pp"),
            "iv_rank": s.get("iv_rank"),
            "iv_percentile": s.get("iv_percentile"),
            "iv_status": iv_status,
            "iv_date": s.get("iv_date"),
            "earnings_zone": earnings.get("zone") if isinstance(earnings, dict) else s.get("earnings_zone"),
            "earnings_date": earnings.get("next_date") if isinstance(earnings, dict) else None,
            "hv_split_contaminated": bool(s.get("hv_raw_split_contaminated")),
        })
    return {
        "available": bool(rows),
        "data_source": semi_vol.get("data_source"),
        "effective_dates": semi_vol.get("effective_dates"),
        "is_price_lagging": semi_vol.get("is_price_lagging"),
        "rows": rows,
    }


def sanitize_vol_env_public(vol_env: Mapping[str, Any] | None) -> dict:
    """Extract public cross-market fear/vol environment + desensitized active holdings list."""
    if not vol_env:
        return {"available": False, "reason": "未采集跨市场波动率环境"}
    ah = vol_env.get("active_holdings") or {}
    # Keep only desensitized ticker/market/category/tv_symbol_hint (never quantities or dollars)
    clean_items = []
    for item in ah.get("items") or []:
        if not isinstance(item, dict):
            continue
        clean_items.append({
            "ticker": item.get("ticker"),
            "market": item.get("market"),
            "category": item.get("category"),
            "tv_symbol_hint": item.get("tv_symbol_hint"),
        })
    return {
        "available": True,
        "generated_at_sg": vol_env.get("generated_at_sg"),
        "btc_vol": vol_env.get("btc_vol"),
        "us_fear_greed": vol_env.get("us_fear_greed"),
        "us_equity_vol": vol_env.get("us_equity_vol"),
        "semi_vol": vol_env.get("semi_vol"),
        "active_holdings_meta": {
            "status": ah.get("status", "unavailable"),
            "reason": ah.get("reason", ""),
            "items": clean_items,
        },
    }


# ── Module 4: Top-100 US Equity Dollar-Volume Signals (tv_suite + Split Gate) ──


def collect_top100_stock_signals(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    as_of: str | None = None,
    top_n: int = 100,
) -> dict:
    """Scan Top-N US equities by dollar volume with tv_suite and P1-5 split-gap gate."""
    with _open_ro(db_path) as conn:
        trade_date, _ = latest_us_trade_date(conn, as_of=as_of)

        # Restrict strictly to US equities (exclude ETFs / CEFs via stock_themes)
        top_rows = conn.execute(
            """
            SELECT dp.symbol, dp.close, dp.volume, (dp.close * dp.volume) AS dv,
                   st.l2_id, tb.label_zh AS l2_label, tb.parent_l1_id
            FROM daily_price dp
            JOIN stock_themes st ON st.symbol = dp.symbol
            LEFT JOIN theme_baskets tb ON tb.basket_id = st.l2_id AND tb.tier = 'l2'
            WHERE dp.date = ?
              AND st.asset_kind = 'us_equity'
              AND dp.close > 0 AND dp.volume > 0
            ORDER BY dv DESC
            LIMIT ?
            """,
            (trade_date, top_n),
        ).fetchall()

        split_ctx = load_split_table_context(conn)
        trend_triggered: list[dict] = []
        extremity_active: list[dict] = []
        split_flagged: list[dict] = []
        unready_short: list[dict] = []

        for rank_i, (sym, _close, _vol, dv, l2_id, l2_label, l1_id) in enumerate(top_rows, 1):
            l2_short = short_label_for(str(l2_id or ""), str(l2_label or "")) if l2_id else "未归桶"
            l1_color = L1_COLORS.get(str(l1_id or ""), "#64748B")
            hist = conn.execute(
                """
                SELECT date, open, high, low, close, volume
                FROM daily_price
                WHERE symbol = ? AND date <= ?
                ORDER BY date ASC
                """,
                (sym, trade_date),
            ).fetchall()
            if len(hist) < 2:
                unready_short.append({"symbol": sym, "dv_rank": rank_i, "bars": len(hist), "reason": "K线不足2根"})
                continue

            dates = [str(r[0]) for r in hist]
            opens = [float(r[1]) for r in hist]
            highs = [float(r[2]) for r in hist]
            lows = [float(r[3]) for r in hist]
            closes = [float(r[4]) for r in hist]
            volumes = [float(r[5] or 0.0) for r in hist]
            ts_sec = [_date_to_unix_sec(d) for d in dates]

            # Fail-closed Plan A split-gap gate (fmp_stock_splits + overnight OHLC check)
            has_gap, gap_detail = detect_unadjusted_split_gap(
                dates,
                closes,
                opens=opens,
                highs=highs,
                lows=lows,
                symbol=sym,
                split_ctx=split_ctx,
            )
            if has_gap:
                split_flagged.append({
                    "symbol": sym,
                    "dv_rank": rank_i,
                    "l2_label": l2_label or "未分类",
                    "dv_usd": round(float(dv), 0),
                    **(gap_detail or {}),
                })
                continue

            try:
                ev = evaluate_ohlcv_tv_suite(
                    sym,
                    market="equity",
                    dates=dates,
                    timestamps_sec=ts_sec,
                    opens=opens,
                    highs=highs,
                    lows=lows,
                    closes=closes,
                    volumes=volumes,
                    source="market_db",
                    check_split_gap=False,
                )
            except Exception as exc:
                unready_short.append({"symbol": sym, "dv_rank": rank_i, "bars": len(hist), "reason": str(exc)})
                continue

            s = ev["summary"]
            if not s["ext_live"] or not s["cow_ready"] or not s["vol_ready"]:
                missing = []
                if not s["cow_ready"]:
                    missing.append("奶牛通道")
                if not s["ext_live"]:
                    missing.append("极端度")
                if not s["vol_ready"]:
                    missing.append("120日放量")
                unready_short.append({
                    "symbol": sym,
                    "dv_rank": rank_i,
                    "bars": len(hist),
                    "missing": missing,
                    "reason": f"历史 {len(hist)} 根，{'/'.join(missing)}未预热",
                })

            base_card = {
                "symbol": sym,
                "dv_rank": rank_i,
                "l2_label": l2_label or "未分类",
                "l2_short": l2_short,
                "l1_color": l1_color,
                "close": ev["close"],
                "ret_1d_pct": ev["ret_1d_pct"],
                "dv_usd": round(float(dv), 0),
                "sync_state": s["sync_state"],
                "st_dir": s["st_dir"],
                "st_val": round(s["st_val"], 2) if s["st_val"] is not None else None,
                "cow_dir": s["cow_dir"],
                "trend_events": s["trend_events"],
                "ext_state_code": s["ext_state_code"],
                "ext_state_label": s["ext_state_label"],
                "ext_new_panic": s["ext_new_panic"],
                "z_sigma_signed": round(s["z_sigma_signed"], 2) if s["z_sigma_signed"] is not None else None,
                "z_rank": round(s["z_rank"], 1) if s["z_rank"] is not None else None,
                "s_ext_pct": round(s["s_ext_pct"], 0) if s["s_ext_pct"] is not None else None,
                "z_cross": s["z_cross"],
                "exit_dn_ext": s["exit_dn_ext"],
                "exit_up_ext": s["exit_up_ext"],
                "vol_rvol": round(s["vol_rvol"], 2) if s["vol_rvol"] is not None else None,
                "vol_z_score": round(s["vol_z_score"], 2) if s["vol_z_score"] is not None else None,
                "vol_is_spike": s["vol_is_spike"],
                "vol_spike_dir": s["vol_spike_dir"],
            }

            if s["has_trend_event"]:
                trend_triggered.append(base_card)
            if s["ext_is_active"]:
                extremity_active.append(base_card)

    severity_order = {-3: 0, -2: 1, -1: 2, 3: 3, 2: 4, 1: 5}
    extremity_active.sort(
        key=lambda x: (
            severity_order.get(x["ext_state_code"], 99),
            -abs(x["z_sigma_signed"] or 0.0),
            x["dv_rank"],
        )
    )
    trend_triggered.sort(key=lambda x: x["dv_rank"])

    return {
        "as_of": trade_date,
        "universe_size": len(top_rows),
        "clean_scanned": len(top_rows) - len(split_flagged),
        "trend_triggered_count": len(trend_triggered),
        "extremity_active_count": len(extremity_active),
        "split_flagged_count": len(split_flagged),
        "unready_short_count": len(unready_short),
        "trend_triggered": trend_triggered,
        "extremity_active": extremity_active,
        "split_flagged": split_flagged,
        "unready_short": unready_short,
    }


def collect_unified_payload(
    *,
    db_path: Path = DEFAULT_MARKET_DB,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    as_of: str | None = None,
    tv_macro_series: Mapping[str, Mapping[str, Any]] | None = None,
    tv_active_series: Sequence[Mapping[str, Any]] | None = None,
    vol_env: Mapping[str, Any] | None = None,
    semi_vol: Mapping[str, Any] | None = None,
) -> dict:
    """Assemble full deterministic payload across all 4 unified morning report modules."""
    cache_dir = Path(cache_dir)
    crowding_summary = _load_json_optional(cache_dir / "crowding_summary.json")
    pool_data = _load_json_optional(cache_dir / "prosperity_pool.json")
    momentum_data = _load_json_optional(cache_dir / "prosperity_momentum.json")
    diff_data = _load_json_optional(cache_dir / "prosperity_diff.json")
    breadth_data = _load_json_optional(cache_dir / "crypto_breadth.json")

    mod1 = collect_theme_bubbles(db_path, crowding_summary=crowding_summary, as_of=as_of)
    trade_date = mod1["as_of"]
    mod2 = collect_prosperity_momentum(
        db_path,
        pool_data=pool_data,
        momentum_data=momentum_data,
        diff_data=diff_data,
        as_of=trade_date,
    )
    m2_volconc = collect_volume_concentration(db_path, as_of=trade_date)
    c6_breadth = collect_crypto_breadth(breadth_data)

    # Macro 4 benchmarks: prefer TradingView split-adjusted OHLCV; fall back to market.db with P1-5 split gate
    macro_targets = [
        ("BTC", "crypto"),
        ("QQQ", "equity"),
        ("SOXX", "equity"),
        ("SPY", "equity"),
    ]
    macro_items = []
    with _open_ro(db_path) as conn:
        split_ctx = load_split_table_context(conn)
        for sym, market in macro_targets:
            tv_in = (tv_macro_series or {}).get(sym)
            if tv_in:
                macro_items.append(
                    evaluate_ohlcv_tv_suite(
                        sym,
                        market=market,
                        dates=tv_in["dates"],
                        timestamps_sec=tv_in["timestamps_sec"],
                        opens=tv_in["opens"],
                        highs=tv_in["highs"],
                        lows=tv_in["lows"],
                        closes=tv_in["closes"],
                        volumes=tv_in["volumes"],
                        source=tv_in.get("source", "tradingview"),
                        check_split_gap=False,
                        chart_bars=75,
                    )
                )
            elif market == "crypto":
                macro_items.append({
                    "symbol": sym,
                    "market": market,
                    "status": "unavailable",
                    "source": "missing",
                    "reason": "market.db 不含 BTC 日线，需通过 TradingView 拉取",
                })
            else:
                hist = conn.execute(
                    "SELECT date, open, high, low, close, volume FROM daily_price WHERE symbol=? AND date<=? ORDER BY date ASC",
                    (sym, trade_date),
                ).fetchall()
                if len(hist) < 2:
                    macro_items.append({
                        "symbol": sym,
                        "market": market,
                        "status": "unavailable",
                        "source": "market_db",
                        "reason": "market.db 缺少该标的日线",
                    })
                else:
                    dates = [str(r[0]) for r in hist]
                    macro_items.append(
                        evaluate_ohlcv_tv_suite(
                            sym,
                            market=market,
                            dates=dates,
                            timestamps_sec=[_date_to_unix_sec(d) for d in dates],
                            opens=[float(r[1]) for r in hist],
                            highs=[float(r[2]) for r in hist],
                            lows=[float(r[3]) for r in hist],
                            closes=[float(r[4]) for r in hist],
                            volumes=[float(r[5] or 0.0) for r in hist],
                            source="market_db_fallback",
                            check_split_gap=True,
                            split_ctx=split_ctx,
                            chart_bars=75,
                        )
                    )

    sg_tz = timezone(timedelta(hours=8))
    effective_now_sg_date = (
        date.fromisoformat(as_of[:10]) + timedelta(days=1)
        if as_of
        else datetime.now(sg_tz).date()
    )

    active_positions_eval = []
    for ap in tv_active_series or []:
        if ap.get("status") != "ok" and "closes" not in ap:
            active_positions_eval.append(dict(ap))
            continue
        ev = evaluate_ohlcv_tv_suite(
            ap["ticker"],
            market=ap.get("market_kind", "equity"),
            dates=ap["dates"],
            timestamps_sec=ap["timestamps_sec"],
            opens=ap["opens"],
            highs=ap["highs"],
            lows=ap["lows"],
            closes=ap["closes"],
            volumes=ap["volumes"],
            source=ap.get("source", "tradingview"),
            check_split_gap=False,
        )
        s = ev.get("summary") or {}
        stop_info = evaluate_active_position_stop(s, now_sg_date=effective_now_sg_date)
        active_positions_eval.append({
            "ticker": ap["ticker"],
            "market": ap.get("market", "US"),
            "category": ap.get("category", ""),
            "exchange_symbol": ap.get("exchange_symbol", ap["ticker"]),
            "bar_note": ap.get("bar_note", ""),
            **stop_info,
            **ev,
        })

    mod4 = collect_top100_stock_signals(db_path, as_of=trade_date, top_n=100)

    return {
        "schema_version": "unified_morning_v1",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": trade_date,
        "module_1_themes": mod1,
        "module_2_prosperity": mod2,
        "module_3_macro": {
            "active_positions": active_positions_eval,
            "benchmarks": macro_items,
            "volume_concentration": m2_volconc,
            "crypto_breadth": c6_breadth,
            "vol_env": sanitize_vol_env_public(vol_env),
            "semi_vol": sanitize_semi_vol_public(semi_vol),
        },
        "module_4_top100": mod4,
    }
