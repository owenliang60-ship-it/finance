#!/usr/bin/env python3
"""Fail-closed CLI for OWE-35 Single-Bucket Crowding Signal Strategy Study.

Subcommands:
- run:    compute 38-bucket 12%-capped series, turning points, strategies, IS->OOS, LOO, rule card -> result.json + export.npz
- verify: invoke zero-shared-kernel independent verifier subprocess (optional --html and --self-test-tamper)
- report: render paper-light HTML to temporary file -> verify --html -> atomic replace to final HTML
- all:    run -> verify -> render .tmp.html -> verify --html --self-test-tamper -> atomic publish
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backtest.theme_crowding.sb_engine import build_all_sb_series
from backtest.theme_crowding.sb_report import render_single_bucket_html
from backtest.theme_crowding.sb_study import run_full_single_bucket_study, save_study_artifacts
from terminal.prosperity.version import code_version

EXPECTED_CODE_VERSION = "4c9da30bd5001102"
DEFAULT_DB = REPO_ROOT / "data" / "market.db"
DEFAULT_OUT_DIR = REPO_ROOT / "backtest" / "new" / "owe35_single_bucket_20261130"
DEFAULT_HTML = REPO_ROOT / "notes" / "2026-11-30_单主题拥挤度信号策略定型回测.html"
VERIFIER_SCRIPT = REPO_ROOT / "scripts" / "verify_owe35_single_bucket.py"


def _guard_env(db_path: Path) -> str:
    cv = code_version()
    if cv != EXPECTED_CODE_VERSION:
        raise RuntimeError(f"code_version drift: got {cv!r}, expected {EXPECTED_CODE_VERSION!r}")
    resolved = db_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"market.db not found: {resolved}")
    wal = Path(str(resolved) + "-wal")
    if wal.exists() and wal.stat().st_size != 0:
        raise RuntimeError(f"market.db WAL non-zero ({wal.stat().st_size} bytes): {wal}")
    return cv


def _run_verifier_subprocess(
    db_path: Path,
    out_dir: Path,
    *,
    html_path: Optional[Path] = None,
    self_test_tamper: bool = False,
) -> subprocess.CompletedProcess:
    cmd = [
        sys.executable,
        str(VERIFIER_SCRIPT),
        "--db",
        str(db_path),
        "--artifacts-dir",
        str(out_dir),
    ]
    if html_path is not None:
        cmd.extend(["--html", str(html_path)])
    if self_test_tamper:
        cmd.append("--self-test-tamper")
    return subprocess.run(cmd, check=False, capture_output=True, text=True)


def cmd_run(db_path: Path, out_dir: Path) -> Tuple[Path, Path]:
    cv = _guard_env(db_path)
    print(f"[run] Loading 38 buckets from {db_path} (read-only, code_version={cv})...")
    sb = build_all_sb_series(db_path)
    print(f"[run] Running turning-point panel, 22-strategy matrix, IS->OOS, LOO & rule card...")
    study = run_full_single_bucket_study(sb)
    res_p, npz_p = save_study_artifacts(sb, study, out_dir, code_version_str=cv)
    print(f"[run] Saved {res_p} ({res_p.stat().st_size:,} B) and {npz_p} ({npz_p.stat().st_size:,} B)")
    return res_p, npz_p


def cmd_verify(
    db_path: Path,
    out_dir: Path,
    *,
    html_path: Optional[Path] = None,
    self_test_tamper: bool = False,
) -> int:
    _guard_env(db_path)
    proc = _run_verifier_subprocess(db_path, out_dir, html_path=html_path, self_test_tamper=self_test_tamper)
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    return int(proc.returncode)


def cmd_report(
    db_path: Path,
    out_dir: Path,
    html_out: Path,
    *,
    self_test_tamper: bool = True,
) -> int:
    cv = _guard_env(db_path)
    res_path = out_dir / "result.json"
    npz_path = out_dir / "export.npz"
    if not res_path.is_file() or not npz_path.is_file():
        raise FileNotFoundError(f"Artifacts missing in {out_dir}; run `run` first.")

    res_raw = res_path.read_text(encoding="utf-8")
    res_sha = hashlib.sha256(res_raw.encode("utf-8")).hexdigest()
    res = json.loads(res_raw)

    html_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_html = html_out.with_suffix(".tmp.html")
    html_text = render_single_bucket_html(res, npz_path, result_json_sha256=res_sha)
    tmp_html.write_text(html_text, encoding="utf-8")
    print(f"[report] Rendered temporary HTML {tmp_html} ({tmp_html.stat().st_size:,} B); running post-render gate...")

    proc = _run_verifier_subprocess(db_path, out_dir, html_path=tmp_html, self_test_tamper=self_test_tamper)
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    if proc.returncode != 0:
        tmp_html.unlink(missing_ok=True)
        print("[report] FAIL-CLOSED: post-render verification failed; temporary HTML removed.", file=sys.stderr)
        return int(proc.returncode)

    os.replace(tmp_html, html_out)
    receipt = {
        "as_of": res["as_of"],
        "code_version": cv,
        "result_json_sha256": res_sha,
        "html_path": str(html_out.relative_to(REPO_ROOT)),
        "html_bytes": int(html_out.stat().st_size),
        "html_sha256": hashlib.sha256(html_out.read_bytes()).hexdigest(),
        "verifier_exit_code": 0,
        "tamper_self_test": bool(self_test_tamper),
    }
    (out_dir / "verify_receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(f"[report] PUBLISHED atomically to {html_out} ({html_out.stat().st_size:,} B)")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="OWE-35 Single-Bucket Crowding Signal Strategy CLI")
    ap.add_argument("action", choices=("run", "verify", "report", "all"))
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--html-out", type=Path, default=DEFAULT_HTML)
    ap.add_argument("--self-test-tamper", action="store_true")
    args = ap.parse_args(argv)

    if args.action == "run":
        cmd_run(args.db, args.out_dir)
        return 0
    if args.action == "verify":
        return cmd_verify(args.db, args.out_dir, html_path=args.html_out if args.html_out.is_file() else None, self_test_tamper=args.self_test_tamper)
    if args.action == "report":
        return cmd_report(args.db, args.out_dir, args.html_out, self_test_tamper=args.self_test_tamper)

    # action == "all"
    cmd_run(args.db, args.out_dir)
    rc1 = cmd_verify(args.db, args.out_dir, html_path=None, self_test_tamper=False)
    if rc1 != 0:
        return rc1
    return cmd_report(args.db, args.out_dir, args.html_out, self_test_tamper=True)


if __name__ == "__main__":
    raise SystemExit(main())
