#!/usr/bin/env python3
"""Unified CLI for US Equity & Crypto weekly report collection and HTML rendering (OWE-56).

Exit codes:
  0 — completed successfully
  3 — strict target-week gate failed (pass --allow-stale to override)
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.crypto_weekly_report import resolve_cutoff as crypto_resolve_cutoff  # noqa: E402
from scripts.theme_crowding_weekly import SHANGHAI, expected_week_end  # noqa: E402
from terminal.unified_morning.collector import _load_json_optional  # noqa: E402
from terminal.unified_weekly.collector import (  # noqa: E402
    DEFAULT_MARKET_DB,
    DEFAULT_WEEKLY_CACHE_DIR,
    _expected_us_week_end_for_as_of,
    collect_crypto_weekly_payload,
    collect_us_weekly_payload,
    summarize_crypto_weekly,
    summarize_us_weekly,
    sync_cloud_weekly_cache,
)
from terminal.unified_weekly.crypto_renderer import render_crypto_weekly_html  # noqa: E402
from terminal.unified_weekly.us_renderer import render_us_weekly_html  # noqa: E402


def _default_html_path(kind: str, as_of: str) -> Path:
    suffix = "美股统一周报.html" if kind == "us" else "Crypto统一周报.html"
    return REPO_ROOT / "notes" / "weekly" / f"{as_of}_{suffix}"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None, *, now_shanghai: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="未来资本美股 / Crypto 统一周报采集与 HTML 渲染工具")
    parser.add_argument("--kind", required=True, choices=("us", "crypto"), help="周报类型：us 或 crypto")
    parser.add_argument("--db", type=Path, default=DEFAULT_MARKET_DB, help="只读 market.db 路径（美股周报使用）")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_WEEKLY_CACHE_DIR, help="云端周度 JSON 本地缓存目录")
    parser.add_argument("--as-of", type=str, default=None, help="可选目标日期（美股为周五/指定日，Crypto 为周日 UTC）")
    parser.add_argument("--sync-cache", action="store_true", help="只读同步云端精确目标周 JSON 缓存并清理缺失旧缓存")
    parser.add_argument("--collect", action="store_true", help="采集目标周确定性 JSON 数据包")
    parser.add_argument("--btc-json", type=Path, default=None, help="可选：外部 BTC 日线 JSON（供美股顶部背景条使用）")
    parser.add_argument("--allow-stale", action="store_true", help="允许目标周门控未通过时降级产出（默认严格失败退出码 3）")
    parser.add_argument("--out-json", type=Path, default=None, help="输出完整确定性数据包 JSON 路径")
    parser.add_argument("--out-summary", type=Path, default=None, help="输出精简摘要 JSON 路径（供 AI 周度复盘使用）")
    parser.add_argument("--render", action="store_true", help="渲染白底零 CDN 独立交互 HTML 周报")
    parser.add_argument("--input", type=Path, default=None, help="--render 输入数据包 JSON（与 --collect 同跑时可省略）")
    parser.add_argument("--ai-overlay", type=Path, default=None, help="可选：AI 周度复盘文案 JSON")
    parser.add_argument("--out-html", type=Path, default=None, help="输出 HTML 路径")
    args = parser.parse_args(argv)

    clock = now_shanghai if now_shanghai is not None else datetime.now(SHANGHAI)
    if clock.tzinfo is not None:
        clock = clock.astimezone(SHANGHAI)
    else:
        clock = clock.replace(tzinfo=SHANGHAI)

    if args.sync_cache:
        synced = sync_cloud_weekly_cache(
            args.cache_dir,
            kind=args.kind,
            as_of=args.as_of,
            now_shanghai=clock,
        )
        print(json.dumps({"synced_cache": synced}, ensure_ascii=False))

    payload: dict | None = None
    if args.collect:
        strict_gate = not args.allow_stale
        if args.kind == "us":
            btc_series = _load_json_optional(args.btc_json)
            payload = collect_us_weekly_payload(
                db_path=args.db,
                cache_dir=args.cache_dir,
                as_of=args.as_of,
                now_shanghai=clock,
                btc_series=btc_series,
                strict_week_gate=strict_gate,
            )
            summary = summarize_us_weekly(payload)
        else:
            expected_cutoff = crypto_resolve_cutoff(as_of=args.as_of, now=clock.astimezone(timezone.utc))
            crypto_raw = _load_json_optional(args.cache_dir / "crypto_weekly.json")
            payload = collect_crypto_weekly_payload(
                crypto_raw,
                expected_cutoff=expected_cutoff,
                strict_week_gate=strict_gate,
            )
            summary = summarize_crypto_weekly(payload)

        if strict_gate and not payload.get("gate_passed"):
            reasons = payload.get("gate_errors") or [payload.get("reason") or "目标周门控未通过"]
            print(f"Strict week gate BLOCKED ({args.kind}): " + " | ".join(str(r) for r in reasons), file=sys.stderr)
            return 3

        if args.out_json:
            _write_json(args.out_json, payload)
            print(f"Wrote payload JSON: {args.out_json}")
        if args.out_summary:
            _write_json(args.out_summary, summary)
            print(f"Wrote summary JSON: {args.out_summary}")

    if args.render:
        if payload is None:
            if args.input is None:
                parser.error("--render requires --input when --collect is not specified")
            payload = json.loads(args.input.read_text(encoding="utf-8"))
            if not args.allow_stale:
                if args.kind == "us":
                    expected_end = (
                        _expected_us_week_end_for_as_of(args.as_of)
                        if args.as_of
                        else expected_week_end(clock).isoformat()
                    )
                    if payload.get("gate_passed") is not True or str(payload.get("as_of") or "") != expected_end:
                        print(
                            f"Strict week gate BLOCKED (us render): expected as_of={expected_end} & gate_passed=True, "
                            f"got as_of={payload.get('as_of')} gate_passed={payload.get('gate_passed')}",
                            file=sys.stderr,
                        )
                        return 3
                else:
                    expected_cutoff_date = crypto_resolve_cutoff(
                        as_of=args.as_of, now=clock.astimezone(timezone.utc)
                    ).strftime("%Y-%m-%d")
                    if (
                        payload.get("available") is not True
                        or payload.get("gate_passed") is not True
                        or str(payload.get("as_of") or "") != expected_cutoff_date
                    ):
                        print(
                            f"Strict week gate BLOCKED (crypto render): expected as_of={expected_cutoff_date} & available=True, "
                            f"got as_of={payload.get('as_of')} available={payload.get('available')}",
                            file=sys.stderr,
                        )
                        return 3
        ai_overlay = _load_json_optional(args.ai_overlay)
        html_doc = (
            render_us_weekly_html(payload, ai_overlay=ai_overlay)
            if args.kind == "us"
            else render_crypto_weekly_html(payload, ai_overlay=ai_overlay)
        )
        as_of_label = str(payload.get("as_of") or payload.get("week_end") or clock.date().isoformat())
        out_html = args.out_html or _default_html_path(args.kind, as_of_label)
        out_html.parent.mkdir(parents=True, exist_ok=True)
        out_html.write_text(html_doc, encoding="utf-8")
        print(f"Wrote HTML report: {out_html} ({out_html.stat().st_size} bytes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
