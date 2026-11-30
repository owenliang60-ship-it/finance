#!/usr/bin/env python3
"""CLI entry point for US Theme Basket Crowding V2.2 Full Backtest (strictly read-only on market.db).

Exit codes:
    0: HTML, result JSON, and data JSON written atomically at 0644
    4: invalid output path (missing parent dir, directory, collision with DB/sidecar, duplicate outputs)
    6: missing DB, non-zero -wal sidecar, DB fingerprint drift, NaN/Inf JSON error, or runtime error
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.theme_crowding.bt_report import render_backtest_html  # noqa: E402
from backtest.theme_crowding.bt_run import run_backtest, serialize_json_bytes  # noqa: E402
from backtest.theme_crowding.engine import compute_crowding_full  # noqa: E402
from scripts.verify_theme_crowding_backtest import verify_payloads  # noqa: E402


def _input_family_paths(db_path: Path) -> Set[Path]:
    bases = {
        db_path.parent.resolve() / db_path.name,
        db_path.resolve(),
    }
    protected: Set[Path] = set()
    for b in bases:
        for suffix in ("", "-wal", "-shm", ".state"):
            protected.add(b.with_name(b.name + suffix))
    return protected


def _collides_with_db(out_path: Path, db_path: Path) -> bool:
    out_candidates = {
        out_path.parent.resolve() / out_path.name,
        out_path.resolve(),
    }
    protected = _input_family_paths(db_path)
    if out_candidates & protected:
        return True
    for oc in out_candidates:
        if not oc.exists():
            continue
        for pc in protected:
            if pc.exists():
                try:
                    if os.path.samefile(oc, pc):
                        return True
                except OSError:
                    pass
    return False


def _validate_out_arg(out_arg: Path, db_arg: Path, flag_name: str) -> Optional[str]:
    if out_arg.exists() and out_arg.is_dir():
        return f"{flag_name} must be a file, not a directory: {out_arg}"
    if not out_arg.parent.is_dir():
        return f"{flag_name} parent directory does not exist: {out_arg.parent}"
    if _collides_with_db(out_arg, db_arg):
        return f"{flag_name} would overwrite input database or sidecar: {out_arg}"
    return None


def _has_nonzero_wal(db_path: Path) -> Optional[Path]:
    bases = {
        db_path.parent.resolve() / db_path.name,
        db_path.resolve(),
    }
    for b in bases:
        wal = b.with_name(b.name + "-wal")
        if wal.exists():
            try:
                if wal.stat().st_size > 0:
                    return wal
            except OSError:
                return wal
    return None


def _stage_temp_bytes(payload: bytes, out_path: Path) -> Tuple[Path, Path]:
    resolved_out = out_path.parent.resolve() / out_path.name
    fd, tmp_name = tempfile.mkstemp(prefix=".crowding-bt-", suffix=".tmp", dir=resolved_out.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        return tmp_path, resolved_out
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _detect_code_version() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return "unknown"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run US Theme Crowding V2.2 Backtest (read-only)")
    parser.add_argument(
        "--market-db",
        type=Path,
        default=PROJECT_ROOT / "data" / "market.db",
        help="Path to read-only market.db (default: data/market.db)",
    )
    parser.add_argument("--out-html", type=Path, required=True, help="Output path for standalone HTML report")
    parser.add_argument("--out-result", type=Path, required=True, help="Output path for result JSON")
    parser.add_argument("--out-data", type=Path, required=True, help="Output path for full-precision data JSON")
    parser.add_argument("--code-version", type=str, default=None, help="Git short SHA / code version stamp")
    args = parser.parse_args(argv)

    out_flags = (
        ("--out-html", args.out_html),
        ("--out-result", args.out_result),
        ("--out-data", args.out_data),
    )
    for flag, path_arg in out_flags:
        err = _validate_out_arg(path_arg, args.market_db, flag)
        if err:
            print(err, file=sys.stderr)
            return 4

    resolved_outs = [p.parent.resolve() / p.name for _, p in out_flags]
    if len(set(resolved_outs)) != 3:
        print("--out-html, --out-result, and --out-data must resolve to three distinct files", file=sys.stderr)
        return 4

    if not args.market_db.exists() or not args.market_db.is_file():
        print(f"Input market.db not found: {args.market_db}", file=sys.stderr)
        return 6

    wal_dirty = _has_nonzero_wal(args.market_db)
    if wal_dirty is not None:
        print(f"Refusing to read DB with non-zero -wal sidecar: {wal_dirty}", file=sys.stderr)
        return 6

    real_db = args.market_db.resolve()
    pre_stat = real_db.stat()
    pre_fp = {"size_bytes": int(pre_stat.st_size), "mtime_ns": int(pre_stat.st_mtime_ns)}
    code_ver = args.code_version or _detect_code_version()

    staged: List[Tuple[Path, Path]] = []
    backups: List[Tuple[Path, Path]] = []
    replaced: List[Tuple[Path, Optional[Path]]] = []
    rollback_failed = False
    failed_backups: List[Path] = []
    try:
        _, full = compute_crowding_full(args.market_db, strict_pit_disclosures=True)
        wal_post_compute = _has_nonzero_wal(args.market_db)
        if wal_post_compute is not None:
            raise RuntimeError(f"Detected non-zero -wal sidecar after compute_crowding_full: {wal_post_compute}")
        post_stat = real_db.stat()
        if (int(post_stat.st_size), int(post_stat.st_mtime_ns)) != (
            pre_fp["size_bytes"],
            pre_fp["mtime_ns"],
        ):
            raise RuntimeError("Input database fingerprint changed during read-only computation")

        result, data_export = run_backtest(full, code_version=code_ver, db_fingerprint=pre_fp)
        data_bytes = serialize_json_bytes(data_export)
        result_bytes = serialize_json_bytes(result)
        prelim_html = render_backtest_html(result)

        ver = verify_payloads(
            result_bytes,
            data_bytes,
            prelim_html,
            market_db=args.market_db,
            expected_code_version=code_ver,
        )
        wal_post_ver = _has_nonzero_wal(args.market_db)
        if wal_post_ver is not None:
            raise RuntimeError(f"Detected non-zero -wal sidecar after verifier DB anchor: {wal_post_ver}")
        ver_stat = real_db.stat()
        if (int(ver_stat.st_size), int(ver_stat.st_mtime_ns)) != (
            pre_fp["size_bytes"],
            pre_fp["mtime_ns"],
        ):
            raise RuntimeError("Input database fingerprint changed during verification")
        if not ver.get("passed") or ver.get("db_anchor", {}).get("status") != "VERIFIED":
            raise RuntimeError(
                f"Fail-closed verification gate blocked output: status={ver.get('status')}, "
                f"db_anchor={ver.get('db_anchor', {}).get('status')}, failures={ver.get('failures')}"
            )

        html_bytes = render_backtest_html(result, verification_receipt=ver).encode("utf-8")

        staged.append(_stage_temp_bytes(html_bytes, args.out_html))
        staged.append(_stage_temp_bytes(result_bytes, args.out_result))
        staged.append(_stage_temp_bytes(data_bytes, args.out_data))

        bak_map: dict[Path, Path] = {}
        for _, final_p in staged:
            if final_p.exists():
                bak_fd, bak_name = tempfile.mkstemp(
                    prefix=f".{final_p.name}.",
                    suffix=".bak",
                    dir=final_p.parent,
                )
                os.close(bak_fd)
                bak_p = Path(bak_name)
                shutil.copy2(final_p, bak_p)
                bak_map[final_p] = bak_p
                backups.append((final_p, bak_p))

        for tmp_p, final_p in staged:
            os.replace(tmp_p, final_p)
            replaced.append((final_p, bak_map.get(final_p)))
        staged.clear()
    except Exception as exc:
        for final_p, bak_p in reversed(replaced):
            try:
                if bak_p is not None and bak_p.exists():
                    os.replace(bak_p, final_p)
                else:
                    final_p.unlink(missing_ok=True)
            except OSError as rb_exc:
                rollback_failed = True
                if bak_p is not None and bak_p.exists():
                    failed_backups.append(bak_p)
                print(
                    f"CRITICAL: rollback failed for {final_p} (backup preserved at {bak_p}): {rb_exc}",
                    file=sys.stderr,
                )
        if rollback_failed:
            for _, bak_p in backups:
                if bak_p.exists() and bak_p not in failed_backups:
                    failed_backups.append(bak_p)
            if failed_backups:
                print(
                    "Preserved .bak backup files after rollback failure: "
                    + ", ".join(str(p) for p in failed_backups),
                    file=sys.stderr,
                )
        for tmp_p, _ in staged:
            tmp_p.unlink(missing_ok=True)
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 6
    finally:
        if not rollback_failed:
            for _, bak_p in backups:
                bak_p.unlink(missing_ok=True)

    print(
        f"OK as_of={result['meta']['as_of']} code_version={code_ver} "
        f"data_sha256={result['meta']['data_sha256'][:12]} "
        f"html={args.out_html} ({args.out_html.stat().st_size / 1024:.1f} KB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
