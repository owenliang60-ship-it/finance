#!/usr/bin/env python3
"""Prepare an approved replay week in staging. No deployment and no messaging."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import momentum_board, prosperity_web
from src.data.market_store import MarketStore
from src.data.prosperity_delivery import ledger_path, pool_diff, read_ledger, write_ledger
from src.data.prosperity_morning import PROSPERITY_DELIVERY_DIR, momentum_board_path
from src.data.prosperity_pool import POOL_PATH, pool_publisher
from src.data.prosperity_run import run_week, stamp, utcnow
from src.data.prosperity_store import ProsperityStore
from terminal.prosperity.version import code_version


def main(argv=None, *, now=utcnow):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--staging", required=True, type=Path)
    parser.add_argument("--market-db", type=Path, default=ROOT / "data/market.db")
    parser.add_argument("--delivery-dir", type=Path, default=PROSPERITY_DELIVERY_DIR,
                        help="Original receipts and momentum files (read only)")
    parser.add_argument("--original-momentum", type=Path)
    parser.add_argument("--original-pool", type=Path, default=POOL_PATH)
    args = parser.parse_args(argv)
    stage, day = args.staging.resolve(), args.as_of
    db, pool = stage / "prosperity.db", stage / "prosperity_pool.json"
    if (any(stage.is_relative_to(p.resolve()) for p in (PROSPERITY_DELIVERY_DIR, args.delivery_dir))
            or stage in {(ROOT / "data").resolve(), POOL_PATH.parent.resolve()}
            or db.resolve() == args.market_db.resolve()):
        print("Use a separate staging directory", file=sys.stderr)
        return 4
    stage.mkdir(parents=True, exist_ok=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    version = code_version()
    with closing(MarketStore(args.market_db, read_only=True)) as market, ProsperityStore(db, read_only=False) as store:
        result = run_week(saturday=day, mode="replay", market=market, store=store, quality_dir=stage,
                          now=now, git_sha=sha, version=version)
        if result.exit_code:
            print(result.error or result.detail, file=sys.stderr)
            return result.exit_code
        keys = [k for k in result.keys if k.board_type == "weekly"]
        boards = [store.get_board(k) for k in keys]
        if not boards or any(b.meta.mode != "replay" for b in boards):
            raise ValueError("expected replay weekly boards")
        ranks = {r.symbol: r.rank for b in boards if b.board.scheme_id == "F2" for r in b.board.rows}
        store.mark_published(keys, published_at=stamp(now()))
        pool_publisher(store=store, market=market, path=pool, now=now)(keys)

    target = momentum_board_path(day, stage)
    target.parent.mkdir(parents=True, exist_ok=True)
    common = ["--db", str(db), "--code-version", version]
    rc = momentum_board.main(common + ["--market-db", str(args.market_db), "--as-of", day,
                                       "--chain-start", day, "--out", str(target)])
    if rc:
        return rc
    page = target.parent / f"prosperity-web-{day.replace('-', '')}.html"
    rc = prosperity_web.main(common + ["--pool", str(pool), "--out", str(page)])
    if rc:
        return rc

    original = read_ledger(args.delivery_dir, day)
    source = ledger_path(args.delivery_dir, day)
    archive = stage / "archive" / f"{day}-original" / source.name
    if source.exists():
        archive.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, archive)
    old_path = args.original_momentum or momentum_board_path(day, args.delivery_dir)
    old = json.loads(old_path.read_text()) if old_path.is_file() else None
    if old and old["as_of"] != day:
        raise ValueError("original week mismatch")
    current = json.loads(target.read_text())
    members = current["pool_binding"]["pool_symbols"]
    before = old["pool_binding"]["pool_symbols"] if old else original.get("pool_members")
    prior_ranks = {}
    if args.original_pool.is_file():
        prior = json.loads(args.original_pool.read_text())
        if prior["as_of"] == day:
            prior_ranks = {r["symbol"]: r["rank"] for r in prior["members"]}
            before = sorted(prior_ranks)
    added, removed = pool_diff(before, members)

    def picks(data):
        return [p["symbol"] for p in data["selection"]["selected_picks"]]

    diff = dict(as_of=day, code_version=version, previous_members=before, pool_members=members,
                added=added if before is not None else None, removed=removed if before is not None else None,
                previous_picks=picks(old) if old else None, picks=picks(current),
                ranks={x: [prior_ranks.get(x), ranks.get(x)] for x in sorted(set(before or []) | set(members))})
    (target.parent / f"diff-{day}.json").write_text(json.dumps(diff, indent=2) + "\n")
    write_ledger(stage, dict(as_of=day, items={}, pool_members=members, code_version=version,
                             archived_receipt=str(archive.relative_to(stage)) if source.exists() else None))
    print(json.dumps(diff))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
