#!/usr/bin/env python3
"""CLI entrypoint for the unified morning report (OWE-53 Phase 3).

Examples:
  # 1. Sync lightweight cloud weekly/breadth caches and collect deterministic payload
  .venv/bin/python scripts/unified_morning_report.py --sync-cache --collect --out-json /tmp/morning.json

  # 2. Render self-contained white-background interactive HTML (with optional AGY AI overlay)
  .venv/bin/python scripts/unified_morning_report.py --render --input /tmp/morning.json \\
      --ai-overlay /tmp/ai_overlay.json --out-html notes/2026-12-16_统一晨报.html
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from terminal.unified_morning.collector import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    DEFAULT_MARKET_DB,
    collect_unified_payload,
    sync_cloud_morning_cache,
)
from terminal.unified_morning.renderer import render_unified_morning_html  # noqa: E402

VOL_ENV_SCRIPT = Path.home() / ".gemini/config/sidecars/daily-technical-analysis/run_vol_env.sh"
SEMI_VOL_SCRIPT = Path.home() / ".gemini/config/sidecars/semi-iron-condor-vol-check/run_semi_vol.sh"


def _run_json_helper(script_path: Path, timeout: int = 90) -> dict | None:
    if not script_path.is_file():
        return None
    res = subprocess.run([str(script_path)], capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    return json.loads(res.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="未来资本统一晨报采集与 HTML 渲染工具")
    parser.add_argument("--db", type=Path, default=DEFAULT_MARKET_DB)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--as-of", type=str, default=None)
    parser.add_argument("--sync-cache", action="store_true", help="只读拉取云端周度/宽度 JSON 快照至本地缓存")
    parser.add_argument("--collect", action="store_true", help="采集四模块确定性 JSON 数据包")
    parser.add_argument("--with-sidecar-vol", action="store_true", help="调用现有 vol_env 与 semi_vol 只读采集脚本")
    parser.add_argument("--tv-macro-json", type=Path, default=None, help="可选：外部拉取的 TradingView 大盘 OHLCV JSON")
    parser.add_argument("--tv-active-json", type=Path, default=None, help="可选：外部拉取的 30% 主动进攻仓 OHLCV JSON")
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--render", action="store_true", help="从确定性数据包渲染独立交互 HTML")
    parser.add_argument("--input", type=Path, default=None, help="--render 输入数据包 JSON（若同时 --collect 可省略）")
    parser.add_argument("--ai-overlay", type=Path, default=None, help="可选：AGY 大模型生成的 D2/D4 策略文案 JSON")
    parser.add_argument("--out-html", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.sync_cache:
        synced = sync_cloud_morning_cache(args.cache_dir)
        print(json.dumps({"synced_cache": synced}, ensure_ascii=False))

    payload = None
    if args.collect:
        tv_macro = json.loads(args.tv_macro_json.read_text(encoding="utf-8")) if args.tv_macro_json else None
        tv_active = json.loads(args.tv_active_json.read_text(encoding="utf-8")) if args.tv_active_json else None
        vol_env = _run_json_helper(VOL_ENV_SCRIPT) if args.with_sidecar_vol else None
        semi_vol = _run_json_helper(SEMI_VOL_SCRIPT) if args.with_sidecar_vol else None
        payload = collect_unified_payload(
            db_path=args.db,
            cache_dir=args.cache_dir,
            as_of=args.as_of,
            tv_macro_series=tv_macro,
            tv_active_series=tv_active,
            vol_env=vol_env,
            semi_vol=semi_vol,
        )
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Wrote payload JSON: {args.out_json}")

    if args.render:
        if payload is None:
            if args.input is None:
                parser.error("--render requires --input when --collect is not specified")
            payload = json.loads(args.input.read_text(encoding="utf-8"))
        ai_overlay = json.loads(args.ai_overlay.read_text(encoding="utf-8")) if args.ai_overlay else None
        html_doc = render_unified_morning_html(payload, ai_overlay=ai_overlay)
        out_html = args.out_html or (REPO_ROOT / "notes" / f"{payload['as_of']}_统一晨报.html")
        out_html.parent.mkdir(parents=True, exist_ok=True)
        out_html.write_text(html_doc, encoding="utf-8")
        print(f"Wrote HTML report: {out_html} ({out_html.stat().st_size} bytes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
