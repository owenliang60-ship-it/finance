from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest

from scripts.momentum_board import load_prev
from src.data.prosperity_delivery import _load_board, previous_ledger, pool_diff
from src.data.prosperity_morning import load_bound_prosperity_pool, load_prosperity_momentum_picks
from src.data.prosperity_pool import build_pool, publish_prosperity_pool
from src.data.prosperity_store import ProsperityStore
from src.data.prosperity_web import load_pages
from tests.prosperity_fixtures import storage_batch, seed_market
from tests.test_momentum_board import _cli
from tests.test_prosperity_web import fake_liquidity

DAY = "2026-12-12"
NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def seed_replay(tmp_path, version="test-v1"):
    db = tmp_path / "prosperity.db"
    batch = tuple(replace(b, meta=replace(b.meta, mode="replay", source_evidence={
        **b.meta.source_evidence, "observed_at": None}))
        for b in storage_batch(as_of=DAY, count=20, code_version=version))
    with ProsperityStore(db, read_only=False) as store:
        keys = store.save_batch(batch)
    market = seed_market(tmp_path/"market.db", batch[0].meta.members, "2026-12-11", days=120)
    return db, market, keys


def test_publication_is_required_for_replay_consumers(tmp_path):
    db, market, keys = seed_replay(tmp_path)
    out = tmp_path / "momentum.json"
    assert _cli(db, market, out, as_of=DAY).returncode == 6
    with pytest.raises(ValueError, match="weekly_board_missing"):
        _load_board(db, DAY, "test-v1")
    with ProsperityStore(db, read_only=False) as store:
        board = next(b for b in map(store.get_board, keys) if b.board.scheme_id == "F2")
        with pytest.raises(ValueError, match="pool_source_invalid"):
            build_pool(board, fake_liquidity(board), generated_at=board.meta.computed_at)
        assert load_pages(store, code_version="test-v1") == []
        store.mark_published(keys, published_at=NOW.isoformat())
        pages = load_pages(store, code_version="test-v1")
        assert len(pages) == 4 and all(p.mode == "replay" for p in pages)
    board, _ = _load_board(db, DAY, "test-v1")
    assert board.meta.mode == "replay"
    pool = build_pool(board, fake_liquidity(board), generated_at=board.meta.computed_at)
    path = tmp_path / "pool.json"
    publish_prosperity_pool(pool, path, now=NOW)
    assert load_bound_prosperity_pool(path, db, now=NOW)["available"]
    assert _cli(db, market, out, as_of=DAY).returncode == 0


def test_staging_produces_unsent_baseline_and_next_week(tmp_path):
    from scripts.rebase_prosperity_week import main
    from terminal.prosperity.version import code_version
    stage = tmp_path / "stage"
    stage.mkdir()
    db, market, _ = seed_replay(stage, version=code_version())
    prod = tmp_path / "production"
    (prod/"ledger").mkdir(parents=True)
    old = prod/"ledger"/f"{DAY}.json"
    old.write_text(json.dumps({"as_of": DAY, "items": {"web": {"sent_at": "original"}}, "pool_members": ["OLD"]}))
    prior_pool = prod / "pool.json"
    prior_pool.write_text(json.dumps({"as_of": DAY, "members": [{"symbol": "OLD", "rank": 6}]}))
    args = ["--as-of", DAY, "--market-db", str(market), "--delivery-dir", str(prod),
            "--original-pool", str(prior_pool), "--staging"]
    assert main(args + [str(prod)], now=lambda: NOW) == 4
    assert main(args + [str(stage)], now=lambda: NOW) == 0
    pool = load_bound_prosperity_pool(stage/"prosperity_pool.json", db, now=NOW)
    assert pool["available"] and load_prosperity_momentum_picks(pool, stage)["available"]
    folder = stage/"out"/DAY
    assert (folder/"prosperity-web-20261212.html").exists()
    diff = json.loads((folder/f"diff-{DAY}.json").read_text())
    assert diff["removed"] == ["OLD"] and diff["ranks"]["OLD"] == [6, None]
    held, chain = load_prev(folder/"momentum-20261212.json", "2026-12-19")
    assert chain == {"weeks": 2, "first_as_of": DAY}
    ledger = previous_ledger(stage, "2026-12-19")
    assert ledger["as_of"] == DAY and not ledger["items"] and ledger["archived_receipt"]
    assert "original" in old.read_text()
    assert pool_diff(ledger["pool_members"], ["NEXT"]) == (["NEXT"], sorted(m["symbol"] for m in pool["members"]))


def test_health_and_morning_ignore_unpublished_replay(tmp_path):
    from tests.test_prosperity_health_cli import run
    from backtest.research.prosperity_health import CHAPTERS
    db, market, keys = seed_replay(tmp_path)
    with ProsperityStore(db, read_only=False) as store:
        store.save_batch(storage_batch(as_of="2026-09-26", count=20, freeze=True))
        store.mark_published(keys, published_at=NOW.isoformat())
        replay = next(b for b in map(store.get_board, keys) if b.board.scheme_id == "F2")
        pool = build_pool(replay, fake_liquidity(replay), generated_at=replay.meta.computed_at)
        # Same valid file and content hash, but the publication receipt is absent.
        store._conn.execute("DELETE FROM publication")
    path = tmp_path / "pool.json"
    publish_prosperity_pool(pool, path, now=NOW)
    assert not load_bound_prosperity_pool(path, db, now=NOW)["available"]
    for n in (1, 2):
        if n == 2:
            with ProsperityStore(db, read_only=False) as store:
                store.mark_published(keys, published_at=NOW.isoformat())
        out = tmp_path / str(n)
        assert run((db, market), out, "--schemes", "F2") == 0
        report = json.loads((out / "summary.json").read_text())
        assert report["schemes"]["F2"]["chapters"][CHAPTERS[5]]["weekly"]["n"] == n
