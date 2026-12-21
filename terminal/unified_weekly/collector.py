"""Deterministic data collector & strict target-week gates for unified weekly reports (OWE-56).

Covers:
- US Equity Weekly:
  - Target week resolution (holiday-aware via theme_crowding_weekly.expected_week_end)
  - Read-only cloud cache sync with strict stale-file cleanup
  - Macro 4-benchmark weekly strip (SPY/QQQ/SOXX from read-only market.db, BTC fail-closed)
  - Module 1: 62 L2 + 12 Cross weekly theme bubble map (day-by-day split quarantine)
  - Module 2: Prosperity F2 pool + Momentum2 weekly update (real cut, prev-ledger diff, SEC reconcile, unscored pool)
  - Module 3: 27-basket Crowding + CoMo_20 dual-track board & compact 2Y series
- Crypto Weekly:
  - Target UTC-Monday week gate over cloud crypto_weekly_<date>.json (Top20 / Fisher9 / 30w-14w-7w)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3
import subprocess
from typing import Any, Mapping, Sequence

import numpy as np

from backtest.research.momentum_board import (
    UNAVAILABLE_REASON_LABELS,
    check_pool_binding,
    exit_label,
)
from backtest.theme_crowding.engine import classify_dual_track_action
from backtest.theme_crowding.weekly import LIVE_CORE_IDS, _SIGNAL_LABELS
from scripts.crypto_weekly_report import (
    format_amount as crypto_format_amount,
    resolve_cutoff as crypto_resolve_cutoff,
)
from scripts.theme_crowding_weekly import NYSE_CLOSED_FRIDAYS, SHANGHAI, expected_week_end
from src.data.prosperity_delivery import pool_diff
from terminal.unified_morning.bubble_layout import layout_bubbles, short_label_for
from terminal.unified_morning.collector import (
    CROWDING_BASKET_ALIASES,
    CROWDING_STATE_LABELS,
    DEFAULT_MARKET_DB,
    L1_COLORS,
    SplitTableContext,
    _load_json_optional,
    _open_ro,
    classify_unadjusted_split_bar,
    load_split_table_context,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WEEKLY_CACHE_DIR = REPO_ROOT / "data" / "unified_weekly_cache"

LIVE_CORE_SET = frozenset(LIVE_CORE_IDS)
MAIN_20_SET = LIVE_CORE_SET

US_CACHE_KEYS: tuple[str, ...] = (
    "prosperity_pool",
    "prosperity_momentum",
    "prosperity_reconcile",
    "prosperity_ledger",
    "prosperity_prev_ledger",
    "crowding_summary",
    "crowding_series",
)
CRYPTO_CACHE_KEYS: tuple[str, ...] = ("crypto_weekly",)

CROWDING_SIGNAL_LABELS: dict[str, str] = dict(_SIGNAL_LABELS)


def _expected_us_week_end_for_as_of(as_of_iso: str) -> str:
    """Resolve the exact expected US week-end date for an explicit --as-of without DB fallback."""
    d = date.fromisoformat(as_of_iso[:10])
    if d.weekday() >= 5:
        friday = d - timedelta(days=d.weekday() - 4)
        end = friday - timedelta(days=1) if friday.isoformat() in NYSE_CLOSED_FRIDAYS else friday
        return end.isoformat()
    if d.weekday() == 4 and d.isoformat() in NYSE_CLOSED_FRIDAYS:
        return (d - timedelta(days=1)).isoformat()
    return d.isoformat()


def _shanghai_now(now_shanghai: datetime | None = None) -> datetime:
    clock = now_shanghai if now_shanghai is not None else datetime.now(SHANGHAI)
    if clock.tzinfo is not None:
        return clock.astimezone(SHANGHAI)
    return clock.replace(tzinfo=SHANGHAI)


def _prosperity_saturday_for_week_end(week_end_iso: str) -> tuple[str, str, str]:
    """Return (monday_iso, prosperity_saturday_iso, prev_prosperity_saturday_iso) for a US week_end."""
    end_d = date.fromisoformat(week_end_iso[:10])
    monday = end_d - timedelta(days=end_d.weekday())
    sat = monday + timedelta(days=5)
    prev_sat = sat - timedelta(days=7)
    return monday.isoformat(), sat.isoformat(), prev_sat.isoformat()


def resolve_us_target_week(
    conn: sqlite3.Connection,
    *,
    as_of: str | None = None,
    now_shanghai: datetime | None = None,
) -> dict[str, Any]:
    """Resolve the US target week window, holiday-aware expected end, and prosperity Saturday."""
    db_latest_row = conn.execute(
        "SELECT MAX(date) FROM daily_price WHERE symbol = 'SPY'"
    ).fetchone()
    db_latest = str(db_latest_row[0]) if db_latest_row and db_latest_row[0] else None

    if as_of is None:
        clock = _shanghai_now(now_shanghai)
        expected_end = expected_week_end(clock).isoformat()
    else:
        expected_end = _expected_us_week_end_for_as_of(as_of)

    hit = conn.execute(
        "SELECT 1 FROM daily_price WHERE symbol = 'SPY' AND date = ? LIMIT 1",
        (expected_end,),
    ).fetchone()
    week_end_in_db = hit is not None
    week_end = expected_end

    monday_iso, sat_iso, prev_sat_iso = _prosperity_saturday_for_week_end(week_end)
    prev_row = conn.execute(
        "SELECT MAX(date) FROM daily_price WHERE symbol = 'SPY' AND date < ?",
        (monday_iso,),
    ).fetchone()
    prev_week_end = str(prev_row[0]) if prev_row and prev_row[0] else None

    if prev_week_end is not None:
        date_rows = conn.execute(
            "SELECT date FROM daily_price WHERE symbol = 'SPY' AND date > ? AND date <= ? ORDER BY date ASC",
            (prev_week_end, week_end),
        ).fetchall()
    else:
        date_rows = conn.execute(
            "SELECT date FROM daily_price WHERE symbol = 'SPY' AND date >= ? AND date <= ? ORDER BY date ASC",
            (monday_iso, week_end),
        ).fetchall()
    week_dates = [str(r[0]) for r in date_rows]

    return {
        "expected_week_end": expected_end,
        "week_end": week_end,
        "week_end_in_db": week_end_in_db,
        "db_latest_date": db_latest,
        "monday": monday_iso,
        "prev_week_end": prev_week_end,
        "week_dates": week_dates,
        "prosperity_saturday": sat_iso,
        "prev_prosperity_saturday": prev_sat_iso,
    }


def _normalize_date_str(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, (int, float)):
        v = float(val)
        if not math.isfinite(v):
            return None
        if abs(v) > 1e11:
            v /= 1000.0
        return datetime.fromtimestamp(v, tz=timezone.utc).date().isoformat()
    s = str(val).strip()
    if len(s) >= 10:
        cand = s[:10]
        try:
            return date.fromisoformat(cand).isoformat()
        except ValueError:
            return None
    return None


def sync_cloud_weekly_cache(
    cache_dir: Path = DEFAULT_WEEKLY_CACHE_DIR,
    *,
    kind: str = "us",
    as_of: str | None = None,
    now_shanghai: datetime | None = None,
    host: str = "aliyun",
    timeout: int = 45,
) -> dict[str, str | None]:
    """Read-only pull of exact target-week JSON snapshots from cloud; unlinks missing stale caches."""
    if kind not in ("us", "crypto", "all"):
        raise ValueError(f"Unsupported sync kind: {kind!r}")

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    clock = _shanghai_now(now_shanghai)

    want_us = kind in ("us", "all")
    want_crypto = kind in ("crypto", "all")

    target_week_end = (
        _expected_us_week_end_for_as_of(as_of) if (as_of and want_us) else expected_week_end(clock).isoformat()
    )
    _, target_sat, prev_sat = _prosperity_saturday_for_week_end(target_week_end)
    sat_compact = target_sat.replace("-", "")

    crypto_date: str | None = None
    if want_crypto:
        cutoff = crypto_resolve_cutoff(as_of=as_of, now=clock.astimezone(timezone.utc))
        crypto_date = cutoff.strftime("%Y-%m-%d")

    remote_script = f"""python3 - <<'PY'
import json
from pathlib import Path

def read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p and p.is_file() else None

out = {{}}
want_us = {want_us!r}
want_crypto = {want_crypto!r}
target_week_end = {target_week_end!r}
target_sat = {target_sat!r}
prev_sat = {prev_sat!r}
sat_compact = {sat_compact!r}
crypto_date = {crypto_date!r}

if want_us:
    out["prosperity_pool"] = read_json(Path("/root/workspace/Finance/data/pool/prosperity_pool.json"))
    p_out = Path("/root/workspace/Finance/data/prosperity-delivery/out") / target_sat
    out["prosperity_momentum"] = read_json(p_out / f"momentum-{{sat_compact}}.json")
    out["prosperity_reconcile"] = read_json(p_out / f"reconcile-{{target_sat}}.json")
    ledger_dir = Path("/root/workspace/Finance/data/prosperity-delivery/ledger")
    out["prosperity_ledger"] = read_json(ledger_dir / f"{{target_sat}}.json")
    out["prosperity_prev_ledger"] = read_json(ledger_dir / f"{{prev_sat}}.json")
    c_out = Path("/root/workspace/Finance/data/theme-crowding-weekly/out") / target_week_end
    out["crowding_summary"] = read_json(c_out / "summary.json")
    out["crowding_series"] = read_json(c_out / "series_2y.json")

if want_crypto:
    out["crypto_weekly"] = read_json(
        Path("/root/workspace/Quant/results/weekly_report") / f"crypto_weekly_{{crypto_date}}.json"
    )

print(json.dumps(out, ensure_ascii=False))
PY"""

    res = subprocess.run(
        ["ssh", "-o", "ConnectTimeout=10", host, remote_script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"Cloud weekly cache pull failed (rc={res.returncode}): {res.stderr.strip()[:300]}"
        )
    bundle = json.loads(res.stdout)

    keys: list[str] = []
    if want_us:
        keys.extend(US_CACHE_KEYS)
    if want_crypto:
        keys.extend(CRYPTO_CACHE_KEYS)

    written: dict[str, str | None] = {}
    for key in keys:
        payload = bundle.get(key)
        target = cache_dir / f"{key}.json"
        if payload is not None:
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            tmp.replace(target)
            written[key] = str(target)
        else:
            # Fail-closed stale cache cleanup: never leave a previous week's file behind.
            target.unlink(missing_ok=True)
            written[key] = None
    return written


def _compute_symbol_weekly_stats(
    sym: str,
    bars_by_date: Mapping[str, tuple[float | None, float | None, float | None, float, float]],
    *,
    prev_week_end: str | None,
    week_end: str,
    week_dates: Sequence[str],
    split_ctx: SplitTableContext,
) -> dict[str, Any]:
    """Compute weekly return + dollar volume with day-by-day unadjusted split quarantine."""
    ordered_week_dates = [d for d in week_dates if d in bars_by_date]
    weekly_dv = 0.0
    for d in ordered_week_dates:
        _, _, _, close_p, vol = bars_by_date[d]
        if vol > 0 and close_p > 0:
            weekly_dv += close_p * vol

    # Build chronological sequence including prev_week_end baseline for day-by-day split scan
    seq_dates: list[str] = []
    if prev_week_end and prev_week_end in bars_by_date:
        seq_dates.append(prev_week_end)
    seq_dates.extend(ordered_week_dates)

    split_suspect = False
    split_reason: str | None = None
    for idx in range(1, len(seq_dates)):
        d_prev, d_curr = seq_dates[idx - 1], seq_dates[idx]
        prev_close = bars_by_date[d_prev][3]
        open_p, high_p, low_p, close_p, _ = bars_by_date[d_curr]
        is_sp, reason = classify_unadjusted_split_bar(
            bar_date=d_curr,
            prev_close=prev_close,
            close=close_p,
            open_price=open_p,
            high=high_p,
            low=low_p,
            symbol=sym,
            split_ctx=split_ctx,
        )
        if is_sp:
            split_suspect = True
            if isinstance(reason, Mapping):
                split_reason = f"{reason.get('date') or ''} {reason.get('reason') or ''}".strip() or "周内疑似未复权拆股"
            else:
                split_reason = str(reason) if reason else "周内疑似未复权拆股"
            break

    prev_bar = bars_by_date.get(prev_week_end) if prev_week_end else None
    end_bar = bars_by_date.get(week_end)
    ret_1w: float | None = None
    if not split_suspect and prev_bar is not None and end_bar is not None and prev_bar[3] > 0:
        ret_1w = (end_bar[3] / prev_bar[3]) - 1.0

    last_bar = end_bar or (bars_by_date[ordered_week_dates[-1]] if ordered_week_dates else None)
    return {
        "has_week_bars": bool(ordered_week_dates),
        "close": round(last_bar[3], 2) if last_bar is not None else None,
        "prev_close": round(prev_bar[3], 2) if prev_bar is not None else None,
        "ret_1w": ret_1w,
        "ret_1w_pct": round(ret_1w * 100.0, 2) if ret_1w is not None else None,
        "weekly_dv_usd": round(weekly_dv, 0),
        "split_suspect": split_suspect,
        "split_reason": split_reason,
    }


def _fetch_bars_for_symbols(
    conn: sqlite3.Connection,
    symbols: Sequence[str],
    query_dates: Sequence[str],
) -> dict[str, dict[str, tuple[float | None, float | None, float | None, float, float]]]:
    by_sym: dict[str, dict[str, tuple[float | None, float | None, float | None, float, float]]] = {}
    unique_syms = sorted(set(symbols))
    unique_dates = sorted(set(d for d in query_dates if d))
    if not unique_syms or not unique_dates:
        return by_sym
    date_ph = ",".join("?" for _ in unique_dates)
    for start in range(0, len(unique_syms), 400):
        chunk = unique_syms[start : start + 400]
        sym_ph = ",".join("?" for _ in chunk)
        sql = (
            f"SELECT symbol, date, open, high, low, close, volume FROM daily_price "
            f"WHERE date IN ({date_ph}) AND symbol IN ({sym_ph})"
        )
        for sym, d, open_p, high_p, low_p, close_p, vol in conn.execute(sql, [*unique_dates, *chunk]):
            if close_p is None or float(close_p) <= 0:
                continue
            by_sym.setdefault(str(sym), {})[str(d)] = (
                float(open_p) if open_p is not None else None,
                float(high_p) if high_p is not None else None,
                float(low_p) if low_p is not None else None,
                float(close_p),
                float(vol or 0.0),
            )
    return by_sym


def _extract_btc_close_map(btc_series: Any) -> dict[str, float]:
    """Extract {YYYY-MM-DD: close} from list of bars, {bars: [...]}, {dates, close/closes}, or {BTC: ...}."""
    if btc_series is None:
        return {}
    obj = btc_series
    if isinstance(obj, Mapping):
        for wrapper_key in ("BTC", "BTCUSDT", "BINANCE:BTCUSDT"):
            if wrapper_key in obj and isinstance(obj[wrapper_key], (Mapping, list)):
                obj = obj[wrapper_key]
                break

    closes_map: dict[str, float] = {}
    if isinstance(obj, Mapping):
        if isinstance(obj.get("bars"), list):
            obj = obj["bars"]
        else:
            dates = obj.get("dates") or obj.get("d")
            closes = obj.get("closes") if "closes" in obj else obj.get("close")
            if isinstance(dates, Sequence) and isinstance(closes, Sequence):
                for d_raw, c_raw in zip(dates, closes):
                    d_iso = _normalize_date_str(d_raw)
                    if d_iso is None or c_raw is None:
                        continue
                    c_val = float(c_raw)
                    if math.isfinite(c_val) and c_val > 0:
                        closes_map[d_iso] = c_val
            return closes_map

    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes)):
        for row in obj:
            if not isinstance(row, Mapping):
                continue
            d_raw = row.get("date") if "date" in row else (row.get("d") if "d" in row else row.get("time"))
            c_raw = row.get("close") if "close" in row else row.get("c")
            d_iso = _normalize_date_str(d_raw)
            if d_iso is None or c_raw is None:
                continue
            c_val = float(c_raw)
            if math.isfinite(c_val) and c_val > 0:
                closes_map[d_iso] = c_val
    return closes_map


def collect_macro_weekly_strip(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    prev_week_end: str | None,
    week_end: str,
    week_dates: Sequence[str],
    btc_series: Any = None,
) -> dict[str, Any]:
    """Compute top-bar 1-week returns for SPY, QQQ, SOXX (market.db ro) and BTC (optional fail-closed)."""
    query_dates = ([prev_week_end] if prev_week_end else []) + list(week_dates)
    equity_syms = ("SPY", "QQQ", "SOXX")
    with _open_ro(db_path) as conn:
        split_ctx = load_split_table_context(conn)
        bars_map = _fetch_bars_for_symbols(conn, equity_syms, query_dates)

    items: list[dict[str, Any]] = []
    labels = {"SPY": "标普500", "QQQ": "纳指100", "SOXX": "半导体ETF", "BTC": "比特币"}
    for sym in equity_syms:
        stats = _compute_symbol_weekly_stats(
            sym,
            bars_map.get(sym, {}),
            prev_week_end=prev_week_end,
            week_end=week_end,
            week_dates=week_dates,
            split_ctx=split_ctx,
        )
        if stats["split_suspect"]:
            items.append({
                "symbol": sym,
                "label": labels[sym],
                "available": False,
                "split_suspect": True,
                "close": stats["close"],
                "prev_close": stats["prev_close"],
                "ret_1w_pct": None,
                "source": "market_db",
                "reason": stats["split_reason"] or "周内疑似未复权拆股",
            })
        elif stats["ret_1w_pct"] is None:
            items.append({
                "symbol": sym,
                "label": labels[sym],
                "available": False,
                "split_suspect": False,
                "close": stats["close"],
                "prev_close": stats["prev_close"],
                "ret_1w_pct": None,
                "source": "market_db",
                "reason": "缺少周初或周末收盘价",
            })
        else:
            items.append({
                "symbol": sym,
                "label": labels[sym],
                "available": True,
                "split_suspect": False,
                "close": stats["close"],
                "prev_close": stats["prev_close"],
                "ret_1w_pct": stats["ret_1w_pct"],
                "source": "market_db",
                "reason": None,
            })

    btc_map = _extract_btc_close_map(btc_series)
    c_prev = btc_map.get(prev_week_end) if prev_week_end else None
    c_end = btc_map.get(week_end)
    if c_prev is not None and c_end is not None and c_prev > 0:
        items.append({
            "symbol": "BTC",
            "label": labels["BTC"],
            "available": True,
            "split_suspect": False,
            "close": round(c_end, 2),
            "prev_close": round(c_prev, 2),
            "ret_1w_pct": round(((c_end / c_prev) - 1.0) * 100.0, 2),
            "source": "external_btc_series",
            "reason": None,
        })
    else:
        items.append({
            "symbol": "BTC",
            "label": labels["BTC"],
            "available": False,
            "split_suspect": False,
            "close": round(c_end, 2) if c_end is not None else None,
            "prev_close": round(c_prev, 2) if c_prev is not None else None,
            "ret_1w_pct": None,
            "source": "missing",
            "reason": "缺少 BTC 目标周收盘价（未传入 --btc-json 或日期不覆盖目标周）",
        })

    return {
        "prev_week_end": prev_week_end,
        "week_end": week_end,
        "items": items,
    }


# ── Module 1: Weekly Theme Bubble Map (62 L2 + 12 Cross) ─────────────────────


def collect_theme_bubbles_weekly(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    crowding_summary: Mapping[str, Any] | None = None,
    prev_week_end: str | None,
    week_end: str,
    week_dates: Sequence[str],
) -> dict[str, Any]:
    """Build 1-week theme bubble map for active L2 and Cross baskets with day-by-day split isolation."""
    query_dates = ([prev_week_end] if prev_week_end else []) + list(week_dates)
    with _open_ro(db_path) as conn:
        l1_labels = {
            str(row[0]): str(row[1])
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

        l2_members: dict[str, list[str]] = {}
        for sym, l2_id in conn.execute(
            "SELECT symbol, l2_id FROM stock_themes WHERE in_us_basket_calc = 1 AND l2_id IS NOT NULL"
        ):
            l2_members.setdefault(str(l2_id), []).append(str(sym))

        cross_members: dict[str, list[str]] = {}
        for sym, theme_id in conn.execute(
            """
            SELECT sct.symbol, sct.theme_id
            FROM stock_cross_themes sct
            JOIN stock_themes st ON st.symbol = sct.symbol
            WHERE st.in_us_basket_calc = 1
            """
        ):
            cross_members.setdefault(str(theme_id), []).append(str(sym))

        split_ctx = load_split_table_context(conn)
        all_syms = sorted(
            {s for syms in l2_members.values() for s in syms}
            | {s for syms in cross_members.values() for s in syms}
        )
        bars_by_sym = _fetch_bars_for_symbols(conn, all_syms, query_dates)

    crowd_baskets = (crowding_summary or {}).get("baskets") or {}
    crowd_as_of = (crowding_summary or {}).get("as_of")

    def _build_bucket(basket_id: str, label_zh: str, tier: str, parent_l1_id: str | None) -> dict[str, Any]:
        syms = l2_members.get(basket_id, []) if tier == "l2" else cross_members.get(basket_id, [])
        members_out: list[dict[str, Any]] = []
        clean_rets: list[float] = []
        dv_ret_num = 0.0
        dv_ret_den = 0.0
        total_dv = 0.0
        up_cnt = 0
        dn_cnt = 0
        split_cnt = 0

        for sym in syms:
            sym_bars = bars_by_sym.get(sym)
            if not sym_bars:
                continue
            stats = _compute_symbol_weekly_stats(
                sym,
                sym_bars,
                prev_week_end=prev_week_end,
                week_end=week_end,
                week_dates=week_dates,
                split_ctx=split_ctx,
            )
            if not stats["has_week_bars"]:
                continue
            dv = float(stats["weekly_dv_usd"])
            total_dv += dv
            if stats["split_suspect"]:
                split_cnt += 1
            elif stats["ret_1w"] is not None:
                ret_1w = float(stats["ret_1w"])
                clean_rets.append(ret_1w)
                if ret_1w > 0:
                    up_cnt += 1
                elif ret_1w < 0:
                    dn_cnt += 1
                if dv > 0:
                    dv_ret_num += dv * ret_1w
                    dv_ret_den += dv

            members_out.append({
                "symbol": sym,
                "close": stats["close"],
                "ret_1w_pct": stats["ret_1w_pct"],
                "weekly_dv_usd": stats["weekly_dv_usd"],
                "split_suspect": stats["split_suspect"],
            })

        members_out.sort(
            key=lambda m: (m["weekly_dv_usd"], m["ret_1w_pct"] if m["ret_1w_pct"] is not None else -999.0),
            reverse=True,
        )
        avg_ret_pct = round(float(np.mean(clean_rets)) * 100.0, 2) if clean_rets else None
        dv_ret_pct = round((dv_ret_num / dv_ret_den) * 100.0, 2) if dv_ret_den > 0 else avg_ret_pct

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
            "up_cnt": up_cnt,
            "dn_cnt": dn_cnt,
            "split_cnt": split_cnt,
            "avg_ret_1w_pct": avg_ret_pct,
            "dv_ret_1w_pct": dv_ret_pct,
            "weekly_dv_usd": round(total_dv, 0),
            "crowd_covered": crowd_row is not None,
            "crowd_source_key": crowd_key if crowd_row is not None else None,
            "crowding": crowd_row.get("crowding") if crowd_row else None,
            "s_como": crowd_row.get("s_como") if crowd_row else None,
            "crowd_state": state_code,
            "crowd_state_label": CROWDING_STATE_LABELS.get(str(state_code), str(state_code)) if state_code else None,
            "members": members_out,
        }

    l2_list: list[dict[str, Any]] = []
    cross_list: list[dict[str, Any]] = []
    for bid, label_zh, tier, parent_l1_id, _ in baskets_meta:
        item = _build_bucket(str(bid), str(label_zh), str(tier), str(parent_l1_id) if parent_l1_id else None)
        if item["member_count"] == 0:
            continue
        if tier == "l2":
            l2_list.append(item)
        else:
            cross_list.append(item)

    def _to_layout_inputs(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                **it,
                "total_dv_usd": it["weekly_dv_usd"],
                "avg_ret_1d_pct": it["avg_ret_1w_pct"],
            }
            for it in items
        ]

    layout_l2 = layout_bubbles(_to_layout_inputs(l2_list), width=920.0)
    layout_cross = layout_bubbles(_to_layout_inputs(cross_list), width=920.0)

    ranked_l2 = [b for b in l2_list if b["avg_ret_1w_pct"] is not None]
    top_gainers = sorted(ranked_l2, key=lambda b: b["avg_ret_1w_pct"], reverse=True)[:5]
    top_losers = sorted(ranked_l2, key=lambda b: b["avg_ret_1w_pct"])[:5]

    return {
        "prev_week_end": prev_week_end,
        "week_end": week_end,
        "week_dates": list(week_dates),
        "crowding_as_of": crowd_as_of,
        "l2_count": len(l2_list),
        "cross_count": len(cross_list),
        "l2_crowding_covered": sum(1 for b in l2_list if b["crowd_covered"]),
        "total_split_quarantined": sum(b["split_cnt"] for b in l2_list),
        "top_gainers": [
            {"basket_id": b["basket_id"], "short_zh": b["short_zh"], "avg_ret_1w_pct": b["avg_ret_1w_pct"], "weekly_dv_usd": b["weekly_dv_usd"]}
            for b in top_gainers
        ],
        "top_losers": [
            {"basket_id": b["basket_id"], "short_zh": b["short_zh"], "avg_ret_1w_pct": b["avg_ret_1w_pct"], "weekly_dv_usd": b["weekly_dv_usd"]}
            for b in top_losers
        ],
        "l2": l2_list,
        "cross": cross_list,
        "layout_l2": layout_l2,
        "layout_cross": layout_cross,
    }


# ── Module 2: Prosperity F2 Pool + Momentum2 Weekly Update ───────────────────


def collect_prosperity_momentum_weekly(
    db_path: Path = DEFAULT_MARKET_DB,
    *,
    pool_data: Mapping[str, Any] | None,
    momentum_data: Mapping[str, Any] | None,
    ledger_data: Mapping[str, Any] | None,
    prev_ledger_data: Mapping[str, Any] | None,
    reconcile_data: Mapping[str, Any] | None,
    expected_saturday: str,
    prev_week_end: str | None,
    week_end: str,
    week_dates: Sequence[str],
    strict_week_gate: bool = True,
) -> dict[str, Any]:
    """Build Module 2 weekly prosperity/momentum update with strict week & pool-binding gates."""
    if not pool_data or not momentum_data:
        return {
            "available": False,
            "reason": "缺少周度景气精选池或动量2号缓存快照（需先同步云端周度缓存）",
        }

    pool_as_of = str(pool_data.get("as_of") or "")
    mom_as_of = str(momentum_data.get("as_of") or "")
    mom_price_date = str(momentum_data.get("price_date") or "")

    stale_reasons: list[str] = []
    if pool_as_of != expected_saturday:
        stale_reasons.append(f"景气精选池日期不匹配（期望 {expected_saturday}，实际 {pool_as_of or '缺失'}）")
    if mom_as_of != expected_saturday:
        stale_reasons.append(f"动量2号日期不匹配（期望 {expected_saturday}，实际 {mom_as_of or '缺失'}）")
    if mom_price_date != week_end:
        stale_reasons.append(f"动量2号价格日期不匹配（期望 {week_end}，实际 {mom_price_date or '缺失'}）")

    if strict_week_gate and stale_reasons:
        return {
            "available": False,
            "reason": "；".join(stale_reasons),
            "pool_as_of": pool_as_of,
            "momentum_as_of": mom_as_of,
            "price_date": mom_price_date,
        }

    pool_members_raw = pool_data.get("members") or []
    curr_members = [
        str(m["symbol"])
        for m in pool_members_raw
        if isinstance(m, Mapping) and m.get("symbol")
    ]
    curr_member_set = set(curr_members)

    binding_ok = True
    binding_error: str | None = None
    pool_cv = (pool_data.get("source") or {}).get("code_version")
    try:
        check_pool_binding(
            dict(momentum_data),
            as_of=mom_as_of or expected_saturday,
            pool_symbols=sorted(curr_member_set),
            code_version=str(pool_cv) if pool_cv else None,
        )
    except ValueError as exc:
        binding_ok = False
        binding_error = str(exc)
        if strict_week_gate:
            return {
                "available": False,
                "reason": f"景气精选池与动量2号绑定校验失败: {exc}",
                "pool_as_of": pool_as_of,
                "momentum_as_of": mom_as_of,
                "price_date": mom_price_date,
            }

    # Cross-week pool diff requires BOTH exact current Saturday and previous Saturday ledgers with pool_members
    prev_expected_saturday = (date.fromisoformat(expected_saturday) - timedelta(days=7)).isoformat()
    curr_ledger_ok = (
        isinstance(ledger_data, Mapping)
        and str(ledger_data.get("as_of") or "") == expected_saturday
        and isinstance(ledger_data.get("pool_members"), list)
    )
    prev_ledger_ok = (
        isinstance(prev_ledger_data, Mapping)
        and str(prev_ledger_data.get("as_of") or "") == prev_expected_saturday
        and isinstance(prev_ledger_data.get("pool_members"), list)
    )
    if curr_ledger_ok and prev_ledger_ok:
        curr_ledger_members = [str(s) for s in ledger_data["pool_members"]]
        prev_members = [str(s) for s in prev_ledger_data["pool_members"]]
        prev_as_of = str(prev_ledger_data["as_of"])
        added, removed = pool_diff(prev_members, curr_ledger_members)
        diff_available = True
    else:
        prev_as_of = None
        added, removed = [], []
        diff_available = False

    selection = momentum_data.get("selection") or {}
    # Preserve real cut (including 0!): never use `selection.get("cut") or 15`.
    cut = int(selection["cut"]) if selection.get("cut") is not None else 0
    max_holdings = int(selection["max_holdings"]) if selection.get("max_holdings") is not None else 10
    selected_picks = list(selection.get("selected_picks") or [])
    exited_picks = list(selection.get("exited_picks") or [])

    boards_14w = ((momentum_data.get("boards") or {}).get("14w")) or {}
    raw_scored = [r for r in (boards_14w.get("scored") or []) if r.get("rank") is not None]
    raw_scored.sort(key=lambda r: int(r["rank"]))
    mom_limit = max(cut, 20)
    top_scored = raw_scored[: min(len(raw_scored), max(mom_limit, 25))]

    # Unscored pool members (matching prosperity_delivery.py:293-301)
    unavail_map = boards_14w.get("unavailable") or {}
    unscored_pool = [
        {
            "symbol": sym,
            "reason_code": str(why),
            "reason_label": UNAVAILABLE_REASON_LABELS.get(str(why), "原因未知"),
        }
        for sym, why in sorted(unavail_map.items())
        if sym in curr_member_set
    ]

    # SEC reconciliation overlay
    reconcile_available = isinstance(reconcile_data, Mapping) and len(reconcile_data) > 0
    rec_map: dict[str, dict[str, Any]] = {}
    if reconcile_available and isinstance(reconcile_data, Mapping):
        for k, v in reconcile_data.items():
            if isinstance(v, Mapping):
                rec_map[str(k)] = dict(v)

    pool_rank_map = {
        str(m["symbol"]): int(m.get("rank") or idx)
        for idx, m in enumerate(pool_members_raw, 1)
        if isinstance(m, Mapping) and m.get("symbol")
    }
    pick_sym_set = {str(p["symbol"]) for p in selected_picks if isinstance(p, Mapping) and p.get("symbol")}
    exit_syms = [str(e["symbol"]) for e in exited_picks if isinstance(e, Mapping) and e.get("symbol")]
    mom_syms = [str(r["symbol"]) for r in top_scored if isinstance(r, Mapping) and r.get("symbol")]
    all_syms = sorted(curr_member_set | pick_sym_set | set(exit_syms) | set(mom_syms) | set(removed))

    query_dates = ([prev_week_end] if prev_week_end else []) + list(week_dates)
    l2_map: dict[str, tuple[str | None, str, str, str]] = {}
    px_stats: dict[str, dict[str, Any]] = {}
    with _open_ro(db_path) as conn:
        if all_syms:
            for start in range(0, len(all_syms), 400):
                chunk = all_syms[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for sym, l2_id, l2_lbl, l1_id in conn.execute(
                    f"""
                    SELECT st.symbol, st.l2_id, tb.label_zh, tb.parent_l1_id
                    FROM stock_themes st
                    LEFT JOIN theme_baskets tb ON tb.basket_id = st.l2_id AND tb.tier = 'l2'
                    WHERE st.symbol IN ({ph})
                    """,
                    chunk,
                ):
                    lid_s = str(l2_id) if l2_id else ""
                    lbl_s = str(l2_lbl) if l2_lbl else "未归桶"
                    l2_map[str(sym)] = (
                        str(l2_id) if l2_id else None,
                        lbl_s,
                        short_label_for(lid_s, lbl_s) if lid_s else "未归桶",
                        L1_COLORS.get(str(l1_id or ""), "#64748B"),
                    )
        split_ctx = load_split_table_context(conn)
        bars_by_sym = _fetch_bars_for_symbols(conn, all_syms, query_dates)
        for sym in all_syms:
            px_stats[sym] = _compute_symbol_weekly_stats(
                sym,
                bars_by_sym.get(sym, {}),
                prev_week_end=prev_week_end,
                week_end=week_end,
                week_dates=week_dates,
                split_ctx=split_ctx,
            )

    def _l2_fields(sym: str) -> dict[str, Any]:
        lid, llbl, lshort, lcol = l2_map.get(sym, (None, "未归桶", "未归桶", "#64748B"))
        return {"l2_id": lid, "l2_label": llbl, "l2_short": lshort, "l1_color": lcol}

    def _px_fields(sym: str) -> dict[str, Any]:
        st = px_stats.get(sym) or {}
        return {
            "close": st.get("close"),
            "ret_1w_pct": st.get("ret_1w_pct"),
            "split_suspect": bool(st.get("split_suspect", False)),
        }

    def _l2_counts(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        counts: dict[str, tuple[int, str]] = {}
        for it in items:
            lbl = str(it.get("l2_short") or it.get("l2_label") or "未归桶")
            col = str(it.get("l1_color") or "#64748B")
            prev = counts.get(lbl)
            counts[lbl] = (prev[0] + 1, col) if prev else (1, col)
        return [
            {"l2_short": k, "count": v[0], "l1_color": v[1]}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[0]))
        ]

    added_set = set(added)
    enriched_pool: list[dict[str, Any]] = []
    verified_cnt = 0
    unverified_cnt = 0
    mismatch_syms: list[str] = []
    unverified_syms: list[str] = []
    quality_syms: list[str] = []
    quality_flagged: dict[str, list[str]] = {}

    for idx_m, m in enumerate(pool_members_raw, 1):
        sym = str(m["symbol"])
        fam = m.get("family_scores") or {}
        rec = rec_map.get(sym) if reconcile_available else None
        sec_status = str(rec.get("status")) if rec and rec.get("status") else None
        raw_q = rec.get("quality") if isinstance(rec, Mapping) else None
        quality_tags = (
            [str(t) for t in raw_q if t]
            if isinstance(raw_q, list)
            else ([str(raw_q)] if isinstance(raw_q, str) and raw_q else [])
        )
        if sec_status == "verified":
            verified_cnt += 1
        elif sec_status == "mismatch":
            mismatch_syms.append(sym)
        elif sec_status == "unverified":
            unverified_cnt += 1
            unverified_syms.append(sym)
        if quality_tags:
            quality_syms.append(sym)
            for tag in quality_tags:
                quality_flagged.setdefault(tag, []).append(sym)

        enriched_pool.append({
            "pool_rank": int(m.get("rank") or idx_m),
            "symbol": sym,
            "grade": m.get("grade"),
            "quality": quality_tags,
            "score": round(float(m["score"]), 1) if m.get("score") is not None else None,
            "expectation_score": round(float(fam["expectation"]), 1) if fam.get("expectation") is not None else None,
            "is_new": sym in added_set,
            "sec_status": sec_status,
            "in_intersection": sym in pick_sym_set,
            **_l2_fields(sym),
            **_px_fields(sym),
        })

    enriched_momentum: list[dict[str, Any]] = []
    for r in top_scored:
        sym = str(r["symbol"])
        rk = int(r["rank"])
        enriched_momentum.append({
            "mom_rank": rk,
            "symbol": sym,
            "within_cut": rk <= cut,
            "score": round(float(r["score"]), 1) if r.get("score") is not None else None,
            "return_14w_pct": round(float(r["return"]) * 100.0, 1) if r.get("return") is not None else None,
            "drawdown_pct": round(float(r["drawdown"]) * 100.0, 1) if r.get("drawdown") is not None else None,
            "udv": round(float(r["udv"]), 2) if r.get("udv") is not None else None,
            "in_pool": sym in curr_member_set,
            "in_intersection": sym in pick_sym_set,
            **_l2_fields(sym),
            **_px_fields(sym),
        })

    enriched_picks: list[dict[str, Any]] = []
    for p in selected_picks:
        sym = str(p["symbol"])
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
            **_px_fields(sym),
        })

    enriched_exits: list[dict[str, Any]] = []
    for e in exited_picks:
        sym = str(e["symbol"])
        reason_code = str(e.get("reason") or e.get("exit_reason") or "")
        enriched_exits.append({
            "symbol": sym,
            "reason": reason_code,
            "reason_label": exit_label(reason_code, unavail_map.get(sym)),
            "streak_weeks": e.get("streak_weeks"),
            **_l2_fields(sym),
            **_px_fields(sym),
        })

    return {
        "available": True,
        "stale_warnings": stale_reasons,
        "binding_ok": binding_ok,
        "binding_error": binding_error,
        "pool_as_of": pool_as_of,
        "momentum_as_of": mom_as_of,
        "price_date": mom_price_date,
        "scoring": momentum_data.get("scoring"),
        "chain": momentum_data.get("chain") or {},
        "cut": cut,
        "max_holdings": max_holdings,
        "universe_count": (momentum_data.get("universe") or {}).get("count"),
        "board_14w_scored_count": len(raw_scored),
        "board_14w_unavailable_count": len(unavail_map),
        "diff_available": diff_available,
        "prev_pool_as_of": prev_as_of,
        "pool_added": added,
        "pool_removed": removed,
        "reconcile_available": reconcile_available,
        "reconcile_summary": {
            "verified_count": verified_cnt,
            "unverified_count": unverified_cnt,
            "mismatch_count": len(mismatch_syms),
            "mismatch_symbols": mismatch_syms,
            "unverified_symbols": unverified_syms,
            "quality_count": len(quality_syms),
            "quality_symbols": quality_syms,
            "quality_flagged": quality_flagged,
        },
        "pool_count": len(enriched_pool),
        "pool_members": enriched_pool,
        "momentum_board": enriched_momentum,
        "selected_picks": enriched_picks,
        "new_picks": [p for p in enriched_picks if p.get("status") == "new"],
        "locked_picks": [p for p in enriched_picks if p.get("status") == "locked"],
        "exited_picks": enriched_exits,
        "unscored_pool": unscored_pool,
        "l2_distribution": {
            "pool": _l2_counts(enriched_pool),
            "momentum": _l2_counts([r for r in enriched_momentum if r["within_cut"]]),
            "picks": _l2_counts(enriched_picks),
        },
        "ledger_present": isinstance(ledger_data, Mapping) and bool(ledger_data),
    }


# ── Module 3: 27-Basket Theme Crowding + CoMo_20 Weekly Update ───────────────


def collect_crowding_como_weekly(
    *,
    crowding_summary: Mapping[str, Any] | None,
    crowding_series: Mapping[str, Any] | None,
    expected_week_end: str,
    strict_week_gate: bool = True,
) -> dict[str, Any]:
    """Build Module 3 weekly crowding + CoMo_20 board & 2Y chart payload."""
    if not crowding_summary:
        return {
            "available": False,
            "reason": "缺少主题拥挤度周报 summary.json 缓存（需先同步云端周度缓存）",
        }

    summary_as_of = str(crowding_summary.get("as_of") or "")
    stale_warnings: list[str] = []
    if summary_as_of != expected_week_end:
        stale_warnings.append(
            f"拥挤度周报 summary.json 日期不匹配（期望 {expected_week_end}，实际 {summary_as_of or '缺失'}）"
        )

    series_baskets_map: Mapping[str, Any] = {}
    charts_available = False
    if crowding_series:
        series_as_of = str(crowding_series.get("as_of") or "")
        if series_as_of != expected_week_end:
            stale_warnings.append(
                f"拥挤度走势序列 series_2y.json 日期不匹配（期望 {expected_week_end}，实际 {series_as_of or '缺失'}）"
            )
            if not strict_week_gate:
                series_baskets_map = crowding_series.get("baskets") or {}
                charts_available = bool(series_baskets_map)
        else:
            series_baskets_map = crowding_series.get("baskets") or {}
            charts_available = bool(series_baskets_map)

    if strict_week_gate and stale_warnings:
        return {
            "available": False,
            "reason": "；".join(stale_warnings),
            "as_of": summary_as_of,
        }

    summary_baskets = crowding_summary.get("baskets") or {}
    signals_map = crowding_summary.get("signals") or {}
    admission_map = crowding_summary.get("admission") or {}
    members_map = crowding_summary.get("members") or {}
    member_changes_map = crowding_summary.get("member_changes") or {}

    if crowding_series and isinstance(crowding_series.get("partitions"), list) and crowding_series["partitions"]:
        partitions = list(crowding_series["partitions"])
    else:
        main_codes = [c for c in LIVE_CORE_IDS if c in summary_baskets]
        bench_codes = [c for c in summary_baskets if c not in LIVE_CORE_SET]
        partitions = [
            {
                "id": "MAIN_20",
                "label": f"核心 {len(main_codes)} 桶（季度准入·9 只起单股封顶 12%，不足 9 只等权）",
                "codes": main_codes,
            },
            {
                "id": "BENCHMARK_7",
                "label": f"原 {len(bench_codes)} 基准（V2.2 原口径·不设准入）",
                "codes": bench_codes,
            },
        ]

    code_to_partition: dict[str, str] = {}
    ordered_codes: list[str] = []
    for part in partitions:
        pid = str(part.get("id") or "")
        for code in part.get("codes") or []:
            c_str = str(code)
            if c_str in summary_baskets and c_str not in code_to_partition:
                code_to_partition[c_str] = pid
                ordered_codes.append(c_str)
    for code in summary_baskets:
        c_str = str(code)
        if c_str not in code_to_partition:
            code_to_partition[c_str] = "MAIN_20" if c_str in LIVE_CORE_SET else "BENCHMARK_7"
            ordered_codes.append(c_str)

    baskets_out: list[dict[str, Any]] = []
    triggered_signals: list[dict[str, Any]] = []
    tier_counts: dict[str, int] = {
        "danger": 0, "opportunity_s": 0, "opportunity_a": 0, "warn": 0, "watch": 0, "normal": 0, "na": 0,
    }

    for code in ordered_codes:
        b = summary_baskets[code]
        state_code = str(b.get("state_code") or "UNKNOWN")
        crowding = b.get("crowding")
        s_como = b.get("s_como")
        crowd_4d_hi = b.get("crowd_4d_hi")
        dd60_pct = b.get("dd60_pct")
        d_vol = b.get("d_vol")

        dual_action = classify_dual_track_action(
            state_code=state_code,
            crowd=float(crowding) if crowding is not None else None,
            s_como=float(s_como) if s_como is not None else None,
            crowd_4d_hi=float(crowd_4d_hi) if crowd_4d_hi is not None else None,
        )
        tier = str(dual_action.get("tier") or "normal")
        tier_counts[tier] = tier_counts.get(tier, 0) + 1

        sig = signals_map.get(code) or {}
        if sig.get("cls") is not None:
            triggered_signals.append({
                "code": code,
                "name": b.get("name") or code,
                "partition": code_to_partition[code],
                "cls": sig.get("cls"),
                "cls_label": CROWDING_SIGNAL_LABELS.get(str(sig.get("cls")), str(sig.get("cls"))),
                "n_hit_days": sig.get("n_hit_days"),
                "last_hit_day": sig.get("last_hit_day"),
                "active_at_as_of": sig.get("active_at_as_of"),
                "tags": list(sig.get("tags") or []),
            })

        s_entry = series_baskets_map.get(code) if charts_available else None
        series_data = s_entry.get("series") if isinstance(s_entry, Mapping) else None
        constituents_top = list(s_entry.get("constituents_top") or []) if isinstance(s_entry, Mapping) else []
        n_members = (
            s_entry.get("n_members")
            if isinstance(s_entry, Mapping) and s_entry.get("n_members") is not None
            else (members_map.get(code) or {}).get("n")
        )

        baskets_out.append({
            "code": code,
            "name": b.get("name") or code,
            "partition": code_to_partition[code],
            "state_code": state_code,
            "state_label": CROWDING_STATE_LABELS.get(state_code, state_code),
            "crowding": crowding,
            "s_como": s_como,
            "crowd_4d_hi": crowd_4d_hi,
            "dd60_pct": dd60_pct,
            "d_vol": d_vol,  # 交易量得分 (strictly volume score, never volatility percentile)
            "dual_action": dual_action,
            "signal": sig,
            "admission": admission_map.get(code) or {},
            "member_count": n_members,
            "member_change": member_changes_map.get(code),
            "constituents_top": constituents_top,
            "series": series_data,
        })

    return {
        "available": True,
        "stale_warnings": stale_warnings,
        "as_of": summary_as_of,
        "d_vol_label": "交易量得分",
        "charts_available": charts_available,
        "week_days": list(crowding_summary.get("week_days") or []),
        "counts": dict(crowding_summary.get("counts") or {}),
        "partitions": partitions,
        "tier_counts": tier_counts,
        "triggered_signals": triggered_signals,
        "member_changes": dict(member_changes_map),
        "stale_members": list(crowding_summary.get("stale_members") or []),
        "baskets": baskets_out,
    }


# ── Full US & Crypto Weekly Payloads & LLM Summaries ─────────────────────────


def collect_us_weekly_payload(
    *,
    db_path: Path = DEFAULT_MARKET_DB,
    cache_dir: Path = DEFAULT_WEEKLY_CACHE_DIR,
    as_of: str | None = None,
    now_shanghai: datetime | None = None,
    btc_series: Any = None,
    strict_week_gate: bool = True,
) -> dict[str, Any]:
    """Collect the complete deterministic US unified weekly payload with strict target-week gating."""
    cache_dir = Path(cache_dir)
    with _open_ro(db_path) as conn:
        week_info = resolve_us_target_week(conn, as_of=as_of, now_shanghai=now_shanghai)

    gate_errors: list[str] = []
    if not week_info["week_end_in_db"]:
        gate_errors.append(
            f"market.db 缺少目标周末 {week_info['expected_week_end']} 的 SPY 收盘（最新 {week_info['db_latest_date']}）"
        )
    if week_info["prev_week_end"] is None:
        gate_errors.append("market.db 缺少上一周末收盘基线")

    pool_data = _load_json_optional(cache_dir / "prosperity_pool.json")
    momentum_data = _load_json_optional(cache_dir / "prosperity_momentum.json")
    reconcile_data = _load_json_optional(cache_dir / "prosperity_reconcile.json")
    ledger_data = _load_json_optional(cache_dir / "prosperity_ledger.json")
    prev_ledger_data = _load_json_optional(cache_dir / "prosperity_prev_ledger.json")
    crowding_summary = _load_json_optional(cache_dir / "crowding_summary.json")
    crowding_series = _load_json_optional(cache_dir / "crowding_series.json")

    macro_strip = collect_macro_weekly_strip(
        db_path,
        prev_week_end=week_info["prev_week_end"],
        week_end=week_info["week_end"],
        week_dates=week_info["week_dates"],
        btc_series=btc_series,
    )
    mod1 = collect_theme_bubbles_weekly(
        db_path,
        crowding_summary=crowding_summary,
        prev_week_end=week_info["prev_week_end"],
        week_end=week_info["week_end"],
        week_dates=week_info["week_dates"],
    )
    mod2 = collect_prosperity_momentum_weekly(
        db_path,
        pool_data=pool_data,
        momentum_data=momentum_data,
        ledger_data=ledger_data,
        prev_ledger_data=prev_ledger_data,
        reconcile_data=reconcile_data,
        expected_saturday=week_info["prosperity_saturday"],
        prev_week_end=week_info["prev_week_end"],
        week_end=week_info["week_end"],
        week_dates=week_info["week_dates"],
        strict_week_gate=strict_week_gate,
    )
    mod3 = collect_crowding_como_weekly(
        crowding_summary=crowding_summary,
        crowding_series=crowding_series,
        expected_week_end=week_info["week_end"],
        strict_week_gate=strict_week_gate,
    )

    if not mod2.get("available"):
        gate_errors.append(f"模块2(景气动量): {mod2.get('reason')}")
    if not mod3.get("available"):
        gate_errors.append(f"模块3(拥挤度): {mod3.get('reason')}")

    return {
        "kind": "us",
        "as_of": week_info["week_end"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "strict_week_gate": strict_week_gate,
        "gate_passed": len(gate_errors) == 0,
        "gate_errors": gate_errors,
        "week": week_info,
        "macro_strip": macro_strip,
        "module1_bubbles": mod1,
        "module2_prosperity": mod2,
        "module3_crowding": mod3,
    }


def collect_crypto_weekly_payload(
    crypto_data: Mapping[str, Any] | None,
    *,
    expected_cutoff: Any = None,
    strict_week_gate: bool = True,
) -> dict[str, Any]:
    """Validate and structure the Crypto weekly report JSON with strict UTC-Monday week gating."""
    exp_date = _normalize_date_str(expected_cutoff) if expected_cutoff is not None else None
    if not crypto_data:
        msg = "缺少 Crypto 周报 JSON 缓存（需先同步云端周度缓存）"
        return {
            "kind": "crypto",
            "available": False,
            "gate_passed": False,
            "gate_errors": [msg],
            "expected_week_end": exp_date,
            "reason": msg,
        }

    actual_week_end = _normalize_date_str(crypto_data.get("week_end")) or ""
    actual_cutoff_date = _normalize_date_str(crypto_data.get("cutoff_utc")) or actual_week_end

    gate_errors: list[str] = []
    if exp_date is not None and (actual_week_end != exp_date or actual_cutoff_date != exp_date):
        gate_errors.append(
            f"Crypto 周报目标周不匹配（期望截止 {exp_date}，实际 week_end={actual_week_end or '缺失'}）"
        )

    if strict_week_gate and gate_errors:
        return {
            "kind": "crypto",
            "available": False,
            "gate_passed": False,
            "gate_errors": gate_errors,
            "expected_week_end": exp_date,
            "actual_week_end": actual_week_end,
            "reason": "；".join(gate_errors),
        }

    rvol_raw = crypto_data.get("rvol") or {}
    top20 = []
    for row in rvol_raw.get("top20") or []:
        sym = str(row.get("symbol") or "")
        qv = row.get("quote_volume")
        top20.append({
            "rank": row.get("rank"),
            "symbol": sym,
            "label": sym.removesuffix("USDT"),
            "score": round(float(row["score"]), 2) if row.get("score") is not None else None,
            "sigma": round(float(row["sigma"]), 2) if row.get("sigma") is not None else None,
            "quote_volume": float(qv) if qv is not None else None,
            "quote_volume_fmt": crypto_format_amount(float(qv)) if qv is not None else "—",
            "turnover_rank": row.get("turnover_rank"),
        })

    fisher_raw = crypto_data.get("fisher") or {}
    up_list = [str(s) for s in (fisher_raw.get("up_crossings") or [])]
    down_list = [str(s) for s in (fisher_raw.get("down_crossings") or [])]
    valid_f = int(fisher_raw.get("valid_count") or 0)
    up_cnt = int(fisher_raw.get("up_count") or len(up_list))
    down_cnt = int(fisher_raw.get("down_count") or len(down_list))

    trend_periods_raw = ((crypto_data.get("trend") or {}).get("periods")) or {}
    periods_out: dict[str, dict[str, Any]] = {}
    for label in ("30w", "14w", "7w"):
        p = trend_periods_raw.get(label) or {}
        ranked_src = p.get("ranked") if p.get("ranked") is not None else (p.get("top10") or [])
        ranked_rows = []
        for row in ranked_src:
            sym = str(row.get("symbol") or "")
            qv = row.get("quote_volume")
            ranked_rows.append({
                "rank": row.get("rank"),
                "symbol": sym,
                "label": sym.removesuffix("USDT"),
                "score": round(float(row["score"]), 1) if row.get("score") is not None else None,
                "return_pct": round(float(row["return"]) * 100.0, 1) if row.get("return") is not None else None,
                "er": round(float(row["er"]), 3) if row.get("er") is not None else None,
                "r_squared": round(float(row["r_squared"]), 3) if row.get("r_squared") is not None else None,
                "drawdown_pct": round(float(row["drawdown"]) * 100.0, 1) if row.get("drawdown") is not None else None,
                "quote_volume": float(qv) if qv is not None else None,
                "quote_volume_fmt": crypto_format_amount(float(qv)) if qv is not None else "—",
            })
        periods_out[label] = {
            "label": label,
            "min_top100_weeks": p.get("min_top100_weeks"),
            "pool_size": p.get("pool_size"),
            "valid_count": p.get("valid_count"),
            "uptrend_count": p.get("uptrend_count"),
            "top10": ranked_rows[:10],
            "ranked": ranked_rows,
        }

    return {
        "kind": "crypto",
        "available": True,
        "gate_passed": len(gate_errors) == 0,
        "gate_errors": gate_errors,
        "strict_week_gate": strict_week_gate,
        "as_of": actual_week_end,
        "week_start": str(crypto_data.get("week_start") or ""),
        "week_end": actual_week_end,
        "cutoff_utc": str(crypto_data.get("cutoff_utc") or ""),
        "beijing_close": str(crypto_data.get("beijing_close") or ""),
        "generated_at": str(crypto_data.get("generated_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")),
        "top_n": crypto_data.get("top_n"),
        "rvol_lookback_weeks": crypto_data.get("rvol_lookback_weeks", 52),
        "fisher_length": crypto_data.get("fisher_length", 9),
        "pool_method": crypto_data.get("pool_method") or "",
        "weights": dict(crypto_data.get("weights") or {}),
        "rvol": {
            "valid_count": rvol_raw.get("valid_count"),
            "denominator": rvol_raw.get("denominator"),
            "unavailable_count": rvol_raw.get("unavailable_count", 0),
            "top20": top20,
        },
        "fisher": {
            "denominator": fisher_raw.get("denominator"),
            "valid_count": valid_f,
            "unknown_count": fisher_raw.get("unknown_count", 0),
            "up_count": up_cnt,
            "up_rate": round(float(fisher_raw["up_rate"]), 1) if fisher_raw.get("up_rate") is not None else 0.0,
            "up_crossings": [{"symbol": s, "label": s.removesuffix("USDT")} for s in up_list],
            "down_count": down_cnt,
            "down_rate": round(float(fisher_raw["down_rate"]), 1) if fisher_raw.get("down_rate") is not None else 0.0,
            "down_crossings": [{"symbol": s, "label": s.removesuffix("USDT")} for s in down_list],
            "no_cross_count": max(0, valid_f - up_cnt - down_cnt),
        },
        "trend": {"periods": periods_out},
    }


def summarize_us_weekly(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Produce a compact, privacy-safe US weekly summary for LLM AI overlay generation."""
    mod1 = payload.get("module1_bubbles") or {}
    mod2 = payload.get("module2_prosperity") or {}
    mod3 = payload.get("module3_crowding") or {}
    return {
        "kind": "us",
        "as_of": payload.get("as_of"),
        "week_window": {
            "prev_week_end": (payload.get("week") or {}).get("prev_week_end"),
            "week_end": (payload.get("week") or {}).get("week_end"),
            "prosperity_saturday": (payload.get("week") or {}).get("prosperity_saturday"),
        },
        "gate_passed": payload.get("gate_passed"),
        "gate_errors": payload.get("gate_errors") or [],
        "macro_strip": [
            {"symbol": it["symbol"], "available": it["available"], "ret_1w_pct": it["ret_1w_pct"]}
            for it in (payload.get("macro_strip") or {}).get("items") or []
        ],
        "bubbles": {
            "l2_count": mod1.get("l2_count"),
            "top_gainers": mod1.get("top_gainers") or [],
            "top_losers": mod1.get("top_losers") or [],
            "split_quarantined": mod1.get("total_split_quarantined"),
        },
        "prosperity": (
            {
                "available": True,
                "pool_count": mod2.get("pool_count"),
                "cut": mod2.get("cut"),
                "diff_available": mod2.get("diff_available"),
                "pool_added": mod2.get("pool_added") or [],
                "pool_removed": mod2.get("pool_removed") or [],
                "new_picks": [p["symbol"] for p in (mod2.get("new_picks") or [])],
                "locked_picks": [p["symbol"] for p in (mod2.get("locked_picks") or [])],
                "exited_picks": [
                    {"symbol": e["symbol"], "reason_label": e.get("reason_label")}
                    for e in (mod2.get("exited_picks") or [])
                ],
                "unscored_pool": mod2.get("unscored_pool") or [],
                "reconcile_summary": mod2.get("reconcile_summary") or {},
            }
            if mod2.get("available")
            else {"available": False, "reason": mod2.get("reason")}
        ),
        "crowding": (
            {
                "available": True,
                "as_of": mod3.get("as_of"),
                "tier_counts": mod3.get("tier_counts") or {},
                "triggered_signals": mod3.get("triggered_signals") or [],
                "member_changes": mod3.get("member_changes") or {},
                "stale_members_count": len(mod3.get("stale_members") or []),
            }
            if mod3.get("available")
            else {"available": False, "reason": mod3.get("reason")}
        ),
    }


def summarize_crypto_weekly(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Produce a compact Crypto weekly summary for LLM AI overlay generation."""
    if not payload.get("available"):
        return {
            "kind": "crypto",
            "available": False,
            "reason": payload.get("reason"),
            "gate_errors": payload.get("gate_errors") or [],
        }
    rvol = payload.get("rvol") or {}
    fisher = payload.get("fisher") or {}
    periods = (payload.get("trend") or {}).get("periods") or {}
    return {
        "kind": "crypto",
        "available": True,
        "as_of": payload.get("as_of"),
        "week_start": payload.get("week_start"),
        "week_end": payload.get("week_end"),
        "beijing_close": payload.get("beijing_close"),
        "rvol_top5": [
            {"rank": r["rank"], "label": r["label"], "score": r["score"], "sigma": r["sigma"], "vol": r["quote_volume_fmt"]}
            for r in (rvol.get("top20") or [])[:5]
        ],
        "fisher": {
            "up_count": fisher.get("up_count"),
            "up_rate": fisher.get("up_rate"),
            "down_count": fisher.get("down_count"),
            "down_rate": fisher.get("down_rate"),
            "unknown_count": fisher.get("unknown_count"),
            "up_labels": [x["label"] for x in (fisher.get("up_crossings") or [])[:15]],
            "down_labels": [x["label"] for x in (fisher.get("down_crossings") or [])[:15]],
        },
        "trend_leaders": {
            label: [
                {"rank": r["rank"], "label": r["label"], "score": r["score"], "return_pct": r["return_pct"]}
                for r in (periods.get(label, {}).get("top10") or [])[:5]
            ]
            for label in ("30w", "14w", "7w")
        },
    }
