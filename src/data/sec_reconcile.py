"""Read-only SEC check for this week's candidates. No score or price inputs are changed."""
from __future__ import annotations

import json
import math
import os
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Mapping, Optional

import requests

from terminal.prosperity.calibration import calibrate
from terminal.prosperity.loader import load_history
from terminal.prosperity.statements import build_quarters, visible_statements

CONFIG = Path(__file__).resolve().parents[2] / "config/prosperity_reconcile.json"
TAGS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"),
    "cost_of_revenue": ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "capital_expenditure": ("PaymentsToAcquirePropertyPlantAndEquipment",),
}


def fetch_companyfacts(cik, *, user_agent, cache_dir, timeout=10) -> Optional[dict]:
    if not user_agent or not cik:
        return None
    try:
        name = f"CIK{int(cik):010d}"
        path = Path(cache_dir) / f"{name}-{date.today()}.json"
        if path.exists():
            return json.loads(path.read_bytes())
        response = requests.get(f"https://data.sec.gov/api/xbrl/companyfacts/{name}.json",
                                headers={"User-Agent": user_agent}, timeout=timeout)
        if response.status_code != 200:
            return None
        facts = response.json()
        if int(facts["cik"]) != int(cik):
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(facts))
        return facts
    except (requests.RequestException, ValueError, OSError, TypeError, KeyError):
        return None


def _quarter(records, end, as_of):
    """Direct period, then YTD less prior YTD, then FY less three consecutive quarters."""
    values = {}
    for r in records:
        if (r.get("form") in ("10-Q", "10-K", "10-Q/A", "10-K/A") and r.get("start")
                and r.get("end") and r["end"] <= end and r.get("filed") and r["filed"] <= as_of
                and isinstance(r.get("val"), (int, float)) and math.isfinite(r["val"])):
            key = r["start"], r["end"]
            if key not in values or r["filed"] >= values[key]["filed"]:
                values[key] = r

    def days(a, b):
        return (date.fromisoformat(b) - date.fromisoformat(a)).days + 1

    periods = sorted((a, r) for (a, b), r in values.items() if b == end)
    for start, r in reversed(periods):
        if 75 <= days(start, end) <= 105:
            return r["val"], r
    for start, r in periods:
        if not 150 <= days(start, end) <= 380:
            continue
        for (a, b), prior in values.items():
            if a == start and 75 <= days(b, end) - 1 <= 105:
                return r["val"] - prior["val"], max(r, prior, key=lambda fact: fact["filed"])
        if 350 <= days(start, end) <= 380:
            total, latest = r["val"], r
            for _ in range(3):
                parts = [(b, p) for (a, b), p in values.items() if a == start and 75 <= days(a, b) <= 105]
                if len(parts) != 1:
                    break
                b, p = parts[0]
                total -= p["val"]
                if p["filed"] > latest["filed"]:
                    latest = p
                start = (date.fromisoformat(b) + timedelta(days=1)).isoformat()
            else:
                if 75 <= days(start, end) <= 105:
                    return total, latest
    return None


def reconcile_symbol(db_rows, facts, *, as_of: str, overrides: Mapping) -> dict:
    rows = sorted((r for r in db_rows if r["date"] <= as_of), key=lambda r: r["date"], reverse=True)
    result = {"status": "unverified", "differences": [], "missing": []}
    if not rows or not facts:
        return result
    head = rows[0]
    cik = head.get("cik")
    if not cik or not int(cik) or int(facts.get("cik", cik)) != int(cik):
        return result
    previous = next((r for r in rows[1:] if 345 <=
                     (date.fromisoformat(head["date"]) - date.fromisoformat(r["date"])).days <= 385), None)
    if previous is None:
        result["missing"].append("prior_year")
    tags = facts.get("facts", {}).get("us-gaap", {})
    for row in (head, previous):
        if not row:
            continue
        day, currency, symbol = row["date"], row["reported_currency"], row["symbol"]
        if currency != head["reported_currency"] or row.get("cik") != cik:
            result["missing"].append(day)
            continue
        if row in overrides.get("reviewed", ()) and all(row.get(k) is not None for k in TAGS):
            continue
        for field, names in TAGS.items():
            if field in overrides.get("exempt", {}).get(symbol, ()):
                continue
            actual = row.get(field)
            match = None
            for name in names:
                match = _quarter(tags.get(name, {}).get("units", {}).get(currency, []), day, as_of)
                if match:
                    break
            if not match or actual is None or not math.isfinite(actual):
                result["missing"].append(f"{day}/{field}")
                continue
            expected, evidence = match
            if field == "capital_expenditure":
                expected = -abs(expected)
            if abs(actual - expected) > abs(expected) * .005:
                accession = evidence.get("accn", "")
                url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                       f"{accession.replace('-', '')}/{accession}-index.htm")
                # A one-field correction must not break gross profit or free cash flow.
                group = (("revenue", "cost_of_revenue", "gross_profit") if field in ("revenue", "cost_of_revenue")
                         else ("operating_cash_flow", "capital_expenditure", "free_cash_flow"))
                before = {k: row[k] for k in group} if all(row.get(k) is not None for k in group) else {field: actual}
                after = {**before, field: expected}
                if len(after) == 3:
                    a, b, total = group
                    after[total] = after[a] - after[b] if total == "gross_profit" else after[a] + after[b]
                result["differences"].append(dict(field=field, actual=actual, expected=expected,
                    before=before, after=after,
                    fiscal_date=day, currency=currency, cik=cik, disclosed_at=evidence["filed"],
                    source=url if accession else None, tag=name))
    if result["differences"]:
        result["status"] = "mismatch"
    elif not result["missing"]:
        result["status"] = "verified"
    return result


def _rows(market, symbol, as_of):
    history = load_history(market, symbol, with_vintage=True)
    visible, _ = calibrate(symbol, visible_statements(history, as_of, "replay"), as_of)
    income = {r["date"]: r for r in visible.rows["income"]}
    return [dict(symbol=symbol, date=q.fiscal_date, cik=income[q.fiscal_date].get("cik"),
                 reported_currency=q.reported_currency, period=q.period,
                 gross_profit=q.gross_profit, free_cash_flow=q.free_cash_flow,
                 **{field: getattr(q, field) for field in TAGS})
            for q in build_quarters(visible, as_of).quarters]


def run_reconcile(symbols, market, *, as_of: str, budget_seconds=120) -> dict[str, dict]:
    deadline = time.monotonic() + budget_seconds
    results = {s: {"status": "unverified"} for s in sorted(set(symbols))}
    agent = os.getenv("SEC_USER_AGENT", "").strip()
    if not agent:
        return results
    overrides = json.loads(CONFIG.read_text())
    for symbol in results:
        if time.monotonic() >= deadline:
            break
        try:
            rows = _rows(market, symbol, as_of)
            remaining = deadline - time.monotonic()
            if not rows or remaining <= 0:
                continue
            facts = fetch_companyfacts(rows[-1]["cik"], user_agent=agent,
                                      cache_dir=Path(market.db_path).parent / "sec-companyfacts",
                                      timeout=min(10, remaining))
            results[symbol] = reconcile_symbol(rows, facts, as_of=as_of, overrides=overrides)
        except Exception as exc:
            results[symbol]["reason"] = type(exc).__name__
    return results
