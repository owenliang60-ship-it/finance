"""
量价数据获取与缓存
- market.db 唯一存储 (P4: CSV 已退役)
- 增量更新
- 数据验证
"""
from __future__ import annotations

import pandas as pd
import logging
from datetime import date, datetime, timedelta
from typing import Optional, List, Set

import sys
sys.path.insert(0, str(__file__).rsplit("/src", 1)[0])
from config.settings import PRICE_HISTORY_YEARS
try:
    from config.settings import EXTENDED_PRICE_BACKFILL_START
except ImportError:
    EXTENDED_PRICE_BACKFILL_START = "2021-02-01"
from src.data.fmp_client import fmp_client
from src.data.pool_manager import get_symbols
from src.data.price_split_guard import (
    _normalize_date_str,
    inspect_overlap,
    validate_full_replacement,
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# 标准列名
PRICE_COLUMNS = ["date", "open", "high", "low", "close", "volume", "change", "changePercent"]


def load_price_cache(symbol: str) -> Optional[pd.DataFrame]:
    """加载本地缓存的量价数据 (market.db)"""
    try:
        from src.data.market_store import get_store
        df = get_store().get_daily_prices_df(symbol)
        if df is not None and not df.empty:
            return df
    except Exception as e:
        logger.error(f"[market.db] 读取失败 {symbol}: {e}")
    return None


def save_price_cache(symbol: str, df: pd.DataFrame):
    """保存量价数据到 market.db"""
    df = df.sort_values("date", ascending=False).reset_index(drop=True)

    from src.data.market_store import get_store
    get_store().upsert_daily_prices_df(symbol, df)


def get_cache_latest_date(symbol: str) -> Optional[datetime]:
    """获取缓存中最新的日期"""
    df = load_price_cache(symbol)
    if df is None or df.empty:
        return None
    return pd.to_datetime(df["date"].iloc[0])


def _raw_to_price_df(raw_data: list) -> pd.DataFrame:
    """Convert raw FMP daily price dicts into a normalized DataFrame."""
    df = pd.DataFrame(raw_data)
    if "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
    available_cols = [c for c in PRICE_COLUMNS if c in df.columns]
    return df[available_cols]


def _extract_valid_dates(df: Optional[pd.DataFrame]) -> Set[str]:
    if df is None or df.empty or "date" not in df.columns:
        return set()
    return {
        d for raw_d in df["date"]
        if (d := _normalize_date_str(raw_d)) is not None
    }


def fetch_and_update_price(symbol: str, force_full: bool = False) -> Optional[pd.DataFrame]:
    """
    获取并更新量价数据
    - 如果本地有缓存且 force_full=True，直接按全历史区间重拉并 fail-closed 校验后覆写
    - 如果本地无缓存，全量获取
    - 如果本地有缓存且非 force_full，先检测重叠日复权跳变/零重叠；触发时全历史重拉并 fail-closed 校验
    """
    try:
        from src.data.market_store import get_store
        cache_df = get_store().get_daily_prices_df(symbol)
        if cache_df is not None and cache_df.empty:
            cache_df = None
    except Exception as e:
        logger.error(f"[market.db] 读取失败 {symbol}，中止更新 (fail-closed): {e}")
        return None

    # Path A: force_full=True with existing cache -> single-step range fetch + fail-closed gate
    if cache_df is not None and force_full:
        existing_dates = _extract_valid_dates(cache_df)
        min_stored = min(existing_dates) if existing_dates else EXTENDED_PRICE_BACKFILL_START
        max_stored = max(existing_dates) if existing_dates else None
        from_date = min(min_stored, EXTENDED_PRICE_BACKFILL_START)
        to_date = max(date.today().isoformat(), max_stored) if max_stored else date.today().isoformat()

        raw_full = fmp_client.get_historical_price_range(symbol, from_date, to_date)
        if not raw_full:
            logger.error(
                "%s: force_full range fetch returned empty (%s..%s); keeping existing cache",
                symbol, from_date, to_date,
            )
            return None

        full_df = _raw_to_price_df(raw_full)
        ok, reason = validate_full_replacement(
            full_df,
            existing_dates=existing_dates,
            incoming_max_date=max_stored,
        )
        if not ok:
            logger.error(
                "%s: force_full replacement rejected (%s); keeping existing cache",
                symbol, reason,
            )
            return None

        full_df = (
            full_df.drop_duplicates(subset=["date"], keep="last")
            .sort_values("date", ascending=False)
            .reset_index(drop=True)
        )
        logger.info("%s: force_full 全量刷新 %d 条数据 (%s..%s)", symbol, len(full_df), from_date, to_date)
        save_price_cache(symbol, full_df)
        return full_df

    # Path B: no existing cache -> initial fetch via default endpoint
    if cache_df is None:
        raw_data = fmp_client.get_historical_price(symbol)
        if not raw_data:
            logger.warning(f"{symbol}: API 返回空数据")
            return None

        new_df = _raw_to_price_df(raw_data)
        new_df = (
            new_df.drop_duplicates(subset=["date"], keep="last")
            .sort_values("date", ascending=False)
            .reset_index(drop=True)
        )
        logger.info(f"{symbol}: 全量获取 {len(new_df)} 条数据")
        save_price_cache(symbol, new_df)
        return new_df

    # Path C: incremental update with retroactive rebase / zero-overlap guard
    latest_date = pd.to_datetime(cache_df["date"]).max()
    logger.info(
        f"{symbol}: 缓存最新日期 {latest_date.strftime('%Y-%m-%d') if pd.notna(latest_date) else 'None'}"
    )

    raw_data = fmp_client.get_historical_price(symbol)
    if not raw_data:
        logger.warning(f"{symbol}: API 返回空数据")
        return cache_df

    new_df = _raw_to_price_df(raw_data)
    check = inspect_overlap(cache_df, new_df, symbol=symbol)
    needs_full = (
        check.event is not None
        or (check.stored_valid_count > 0 and not new_df.empty and check.overlap_count == 0)
    )

    if needs_full:
        if check.event is not None:
            logger.warning(
                "%s: retroactive rebase detected on %s (stored=%.4f, incoming=%.4f, ratio=%.4f, log_diff=%.4f)",
                symbol,
                check.event.date,
                check.event.stored_close,
                check.event.incoming_close,
                check.event.ratio,
                check.event.log_diff,
            )
        else:
            logger.warning(
                "%s: zero overlap detected (stored_valid=%d, incoming_rows=%d); triggering full refresh",
                symbol,
                check.stored_valid_count,
                len(new_df),
            )

        existing_dates = _extract_valid_dates(cache_df)
        incoming_dates = _extract_valid_dates(new_df)
        incoming_max_date = max(incoming_dates) if incoming_dates else None

        # Recent listings (< 5y) may already be completely covered by new_df
        ok_inline, _ = validate_full_replacement(
            new_df,
            existing_dates=existing_dates,
            incoming_max_date=incoming_max_date,
            incoming_df=new_df,
        )
        if ok_inline:
            full_df = (
                new_df.drop_duplicates(subset=["date"], keep="last")
                .sort_values("date", ascending=False)
                .reset_index(drop=True)
            )
            logger.info("%s: 复用默认响应完成全历史自愈 (%d 条)", symbol, len(full_df))
            save_price_cache(symbol, full_df)
            return full_df

        min_stored = min(existing_dates) if existing_dates else EXTENDED_PRICE_BACKFILL_START
        from_date = min(min_stored, EXTENDED_PRICE_BACKFILL_START)
        to_date = (
            max(date.today().isoformat(), incoming_max_date)
            if incoming_max_date
            else date.today().isoformat()
        )
        raw_full = fmp_client.get_historical_price_range(symbol, from_date, to_date)
        if not raw_full:
            logger.error(
                "%s: full-history range fetch returned empty (%s..%s); keeping existing cache",
                symbol, from_date, to_date,
            )
            return None

        full_df = _raw_to_price_df(raw_full)
        ok_range, reason_range = validate_full_replacement(
            full_df,
            existing_dates=existing_dates,
            incoming_max_date=incoming_max_date,
            incoming_df=new_df,
        )
        if not ok_range:
            logger.error(
                "%s: full-history range replacement rejected (%s); keeping existing cache",
                symbol, reason_range,
            )
            return None

        full_df = (
            full_df.drop_duplicates(subset=["date"], keep="last")
            .sort_values("date", ascending=False)
            .reset_index(drop=True)
        )
        logger.info(
            "%s: 全历史区间重拉自愈成功 (%d 条, %s..%s)",
            symbol, len(full_df), from_date, to_date,
        )
        save_price_cache(symbol, full_df)
        return full_df

    # Normal incremental merge
    added_df = new_df[new_df["date"] > latest_date]
    if not added_df.empty:
        combined_df = pd.concat([cache_df, added_df], ignore_index=True)
        combined_df = (
            combined_df.drop_duplicates(subset=["date"], keep="last")
            .sort_values("date", ascending=False)
            .reset_index(drop=True)
        )
        logger.info(f"{symbol}: 新增 {len(added_df)} 条数据")
    else:
        combined_df = cache_df
        logger.info(f"{symbol}: 无新数据")

    save_price_cache(symbol, combined_df)
    return combined_df


_BASE_UNRESOLVED = object()


def get_fmp_price_targets(store=None, *, base_symbols=_BASE_UNRESOLVED) -> List[str]:
    """FMP 日频价格的目标名单 = overlay tier（矩阵 #6, Boss 拍板 P1）。

    Post-bootstrap: holdings ∪ watchlist ∪ benchmarks（~50 只）。基础池其余部分
    由 yfinance batch 覆盖（`extended_price_fetcher.get_yfinance_price_targets`），
    daily_price 表 schema 不变。

    Pre-bootstrap: 代码合并（Stop B）早于 bootstrap 落地（Stop C），这段窗口内
    `extended_membership` 仍是空的 —— 所以窗口内本函数保持 legacy Core 名单，
    combined resolver 同时把 legacy Extended−Core 交给 yfinance；membership 一旦
    存在语义自动切换。只有这两个明确 cold-start 状态允许降级，数据库错误会冒泡。

    Args:
        store: **MarketStore**（只用于探测 membership 是否已 bootstrap）。overlay
            三个 loader 读的是 company.db，各自开自己的默认 CompanyStore，不受
            本参数影响 —— 别把 CompanyStore 传进来。
    """
    if base_symbols is _BASE_UNRESOLVED:
        from src.data.universe_resolver import current_base_universe

        try:
            current_base_universe(store=store)
        except Exception as e:
            from src.data.universe_resolver import is_prebootstrap_universe_error
            if not is_prebootstrap_universe_error(e):
                raise
            logger.warning(
                "current_base_universe unavailable, FMP price targets stay on the "
                "legacy Core pool: %s", e
            )
            return get_symbols()

    from src.data.overlays import load_overlay_tier

    return load_overlay_tier()


def update_all_prices(symbols: List[str] = None, force_full: bool = False) -> dict:
    """
    批量更新所有股票的量价数据（默认目标 = FMP overlay tier，矩阵 #6）
    返回: {"success": [...], "failed": [...]}
    """
    if symbols is None:
        symbols = get_fmp_price_targets()

    # Always include benchmark + auxiliary symbols
    from config.settings import BENCHMARK_SYMBOLS, AUX_SYMBOLS
    symbols = list(set(symbols + BENCHMARK_SYMBOLS + AUX_SYMBOLS))
    logger.info(f"Including {len(BENCHMARK_SYMBOLS)} benchmark + {len(AUX_SYMBOLS)} aux symbols")

    if not symbols:
        logger.warning("股票池为空")
        return {"success": [], "failed": []}

    logger.info(f"开始更新 {len(symbols)} 只股票的量价数据...")

    success = []
    failed = []

    for i, symbol in enumerate(symbols, 1):
        logger.info(f"[{i}/{len(symbols)}] 更新 {symbol}")
        try:
            df = fetch_and_update_price(symbol, force_full=force_full)
            if df is not None and not df.empty:
                success.append(symbol)
            else:
                failed.append(symbol)
        except Exception as e:
            logger.error(f"{symbol} 更新失败: {e}")
            failed.append(symbol)

    logger.info(f"更新完成: 成功 {len(success)}, 失败 {len(failed)}")
    if failed:
        logger.warning(f"失败列表: {failed}")

    return {"success": success, "failed": failed}


def get_price_df(symbol: str, days: int = None, max_age_days: int = 3) -> Optional[pd.DataFrame]:
    """
    获取量价数据 (优先用缓存，自动检查新鲜度)

    Args:
        days: 返回最近 N 天的数据，None 返回全部
        max_age_days: 缓存最大年龄(天)，超过则自动增量更新。
                      默认 3 天覆盖周末。设为 0 或 None 跳过检查。
    """
    df = load_price_cache(symbol)
    if df is not None and max_age_days:
        latest = pd.to_datetime(df["date"].iloc[0])
        age = (datetime.now() - latest).days
        if age > max_age_days:
            logger.info(f"{symbol}: 缓存过期 ({age}天 > {max_age_days}天限制), 自动刷新")
            df = fetch_and_update_price(symbol)
    elif df is None:
        df = fetch_and_update_price(symbol)

    if df is None or df.empty:
        return None

    if days:
        return df.head(days)
    return df


def validate_price_data(symbol: str) -> dict:
    """验证量价数据质量"""
    df = load_price_cache(symbol)
    if df is None:
        return {"valid": False, "error": "No cache"}

    issues = []

    # 检查基本列是否存在
    required = ["date", "open", "high", "low", "close", "volume"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        issues.append(f"Missing columns: {missing}")

    # 检查空值
    null_counts = df[required].isnull().sum()
    if null_counts.any():
        issues.append(f"Null values: {null_counts[null_counts > 0].to_dict()}")

    # 检查数据量
    if len(df) < 100:
        issues.append(f"Too few records: {len(df)}")

    # 检查最新日期
    latest = df["date"].iloc[0]
    days_old = (datetime.now() - pd.to_datetime(latest)).days
    if days_old > 5:  # 超过5天未更新（考虑周末）
        issues.append(f"Data is {days_old} days old")

    return {
        "valid": len(issues) == 0,
        "record_count": len(df),
        "latest_date": str(latest.date()) if pd.notna(latest) else None,
        "issues": issues
    }


if __name__ == "__main__":
    # 测试单只股票
    print("测试 AAPL 量价数据获取:")
    df = fetch_and_update_price("AAPL")
    if df is not None:
        print(f"  获取 {len(df)} 条数据")
        print(f"  最新: {df['date'].iloc[0]} - ${df['close'].iloc[0]:.2f}")
        print(f"  最早: {df['date'].iloc[-1]}")

    print("\n数据验证:")
    result = validate_price_data("AAPL")
    print(f"  {result}")
