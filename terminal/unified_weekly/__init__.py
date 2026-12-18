"""Unified weekly report package (US equities & Crypto)."""
from __future__ import annotations

from terminal.unified_weekly.collector import (
    DEFAULT_MARKET_DB,
    DEFAULT_WEEKLY_CACHE_DIR,
    collect_crowding_como_weekly,
    collect_crypto_weekly_payload,
    collect_macro_weekly_strip,
    collect_prosperity_momentum_weekly,
    collect_theme_bubbles_weekly,
    collect_us_weekly_payload,
    resolve_us_target_week,
    summarize_crypto_weekly,
    summarize_us_weekly,
    sync_cloud_weekly_cache,
)

from terminal.unified_weekly.crypto_renderer import render_crypto_weekly_html
from terminal.unified_weekly.us_renderer import render_us_weekly_html

__all__ = [
    "DEFAULT_MARKET_DB",
    "DEFAULT_WEEKLY_CACHE_DIR",
    "resolve_us_target_week",
    "sync_cloud_weekly_cache",
    "collect_macro_weekly_strip",
    "collect_theme_bubbles_weekly",
    "collect_prosperity_momentum_weekly",
    "collect_crowding_como_weekly",
    "collect_crypto_weekly_payload",
    "collect_us_weekly_payload",
    "summarize_us_weekly",
    "summarize_crypto_weekly",
    "render_us_weekly_html",
    "render_crypto_weekly_html",
]
