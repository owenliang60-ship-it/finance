"""Validate quarterly collector responses and retain rejected batches locally."""
import hashlib
import json
import os
import tempfile
from datetime import date
from pathlib import Path

from src.data.fiscal_repair import _fiscal_key
from src.data.market_store import COLLECTION_DATASET_TABLES, _camel_to_snake

KEYS = ("income", "balance", "cashflow")


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def quarantine(store, symbol, dataset, rows, observed_at, reason):
    # Only statement response bodies. Never store a request, URL, headers or exception dump.
    record = dict(symbol=symbol, dataset=dataset, rows=rows, observed_at=observed_at, reason=reason)
    root = Path(store.db_path).parent / "statement-quarantine"
    root.mkdir(exist_ok=True, mode=0o700)
    target = root / (digest(record) + ".json")
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
        tmp.write(_json(record))
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, target)
    return target.stem


def _check_keys(row):
    if len({_camel_to_snake(key) for key in row}) != len(row):
        raise ValueError("conflicting normalized column names")


def guard_window(store, symbol, dataset, rows, observed_at):
    """Do not let same-date refreshes erase established issuer/filing evidence."""
    table = COLLECTION_DATASET_TABLES[dataset]
    by_date = {r["date"]: r for r in store._get_rows(table, symbol, limit=0)}
    for raw in rows:
        _check_keys(raw)
        if (raw.get("date") or "")[:10] > observed_at[:10]:
            raise ValueError("future statement date")
        if raw.get("symbol") and raw["symbol"].upper() != symbol:
            raise ValueError("conflicting statement issuer")
    for current in store._prepare_upsert_rows(table, symbol, rows):
        old = by_date.get(current["date"])
        if not old:
            if by_date and current["date"] > max(by_date) and _fiscal_key(current) is None:
                raise ValueError("new statement has no fiscal identity")
            continue
        if _fiscal_key(old) and _fiscal_key(old) != _fiscal_key(current):
            raise ValueError("conflicting fiscal identity at an existing date")
        for key in ("reported_currency", "cik"):
            if key == "cik" and not str(old.get(key) or "").strip("0"):
                continue
            if old.get(key) and old[key] != current.get(key):
                raise ValueError(f"conflicting statement {key}")


def carry_established_cik(store, symbol, table, rows):
    """Fill zero identifiers only with four matching periods and one established issuer."""
    def missing(cik):
        return not str(cik or "").strip("0")

    if not any(missing(r.get("cik")) for r in rows):
        return rows
    old = store._get_rows(table, symbol, limit=0)
    unknown = {r["date"] for r in old if missing(r.get("cik"))}
    if len(unknown) == len(old):
        return rows
    incoming = [store._convert_row(r, table) for r in rows]
    by_key = {_fiscal_key(r): r for r in incoming}
    pairs = [(by_key[k], r) for r in old if (k := _fiscal_key(r)) and k in by_key]
    ids = {prior["cik"] for _, prior in pairs if not missing(prior.get("cik"))}
    currencies = {r.get("reported_currency") for r in incoming + [p for _, p in pairs]}
    if len(pairs) < 4 and all(r.get("date") in unknown for r in rows if missing(r.get("cik"))):
        return rows  # Idempotent refresh of rows that never had an identifier.
    if (len({_fiscal_key(r) for r, _ in pairs}) < 4 or len(ids) != 1
            or len(currencies) != 1 or not all(currencies)
            or any(abs((date.fromisoformat(r["date"]) - date.fromisoformat(p["date"])).days) > 20
                   for r, p in pairs)):
        raise ValueError("insufficient evidence for CIK inheritance")
    cik, = ids
    master = store._get_conn().execute("SELECT cik FROM security_master WHERE symbol=?", (symbol,)).fetchone()
    if any(not missing(c) and str(c).lstrip("0") != str(cik).lstrip("0")
           for c in [master[0] if master else None] + [r.get("cik") for r in incoming]):
        raise ValueError("conflicting issuer CIK")
    return [dict(r, cik=cik) if missing(r.get("cik")) else r for r in rows]
