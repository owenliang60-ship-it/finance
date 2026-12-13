"""Apply reviewed evidence only to visible statements. The source database stays intact."""
import json
from dataclasses import replace
from datetime import date
from math import isfinite
from pathlib import Path

from terminal.prosperity.config import EPS_STATEMENT_PAIR_DAYS
from terminal.prosperity.consensus import _instant
from terminal.prosperity.factors import year_base
from terminal.prosperity.schemes import EXEMPT_INDUSTRIES, industry_matches

LEDGER_PATH = Path(__file__).resolve().parents[2] / "config/prosperity_calibrations.json"


def validate_entry(rule):
    if (not all(rule.get(k) for k in ("id", "symbol", "currency", "cik", "before", "after"))
            or not str(rule["cik"]).isdigit() or not int(rule["cik"])
            or rule["kind"] not in ("statement", "disclosure")
            or rule["table"] not in ("income", "balance", "cashflow")
            or not rule["source"].startswith("https://")
            or date.fromisoformat(rule["disclosed_at"]) <= date.fromisoformat(rule["fiscal_date"])
            or not all(isinstance(rule[k], dict) for k in ("before", "after"))):
        raise ValueError("invalid calibration entry")
    date.fromisoformat(rule["reviewed_at"])
    if rule["kind"] == "statement" and set(rule["before"]) != set(rule["after"]):
        raise ValueError("statement fields must match")
    if rule["kind"] == "disclosure":
        required = {"income": {"revenue", "cost_of_revenue", "gross_profit", "net_income"},
                    "balance": {"total_assets", "goodwill_and_intangible_assets"},
                    "cashflow": {"operating_cash_flow", "capital_expenditure", "free_cash_flow"}}
        if not rule["before"].get("date") or not required[rule["table"]] <= rule["after"].keys():
            raise ValueError("incomplete disclosure")
    return rule


LEDGER = [validate_entry(r) for r in json.loads(LEDGER_PATH.read_text())]


def _matches(row, rule, image):
    identity = {"symbol": rule["symbol"], "cik": rule["cik"], "reported_currency": rule["currency"]}
    return all(k in row and row[k] == v for k, v in {**identity, **image}.items())


def calibrate(symbol, visible, as_of):
    rules = [r for r in LEDGER if r["symbol"] == symbol and r["disclosed_at"] <= as_of[:10]]
    if not rules:
        return visible, []
    rows = {t: {r["date"]: r for r in seq} for t, seq in visible.rows.items()}
    flags, disclosures = set(), {}
    for rule in rules:
        day, table = rule["fiscal_date"], rule["table"]
        if rule["kind"] == "disclosure":
            disclosures.setdefault(day, {})[table] = rule
            continue
        target = rows.get(table, {})
        before, after = rule["before"], rule["after"]
        new_day = after.get("date", day)
        row = target.get(day)
        if row is None or _matches(row, rule, after):
            continue
        if not _matches(row, rule, before) or (day != new_day and new_day in target):
            flags.add("review_changed")
            continue
        target[new_day] = {**target.pop(day), **after}
        flags.add("calibrated")

    # Require the complete quarter, including a matching predecessor for each missing table.
    for day, group in disclosures.items():
        pending = {}
        for table, rule in group.items():
            target = rows.get(table, {})
            if day in target:
                if not _matches(target[day], rule, rule["after"]):
                    break
                continue
            before = rule["before"]
            prior = target.get(before["date"], {})
            if not _matches(prior, rule, before):
                break
            pending[table] = dict(rule["after"], symbol=symbol, date=day, cik=rule["cik"],
                                  reported_currency=rule["currency"], _disclosed_at=rule["disclosed_at"],
                                  _source=rule["source"])
        else:
            if set(group) == {"income", "balance", "cashflow"}:
                for table, row in pending.items():
                    rows[table][day] = row
                if pending:
                    flags.add("calibrated")
                continue
        flags.add("review_changed")
    return replace(visible, rows={t: [seq[d] for d in sorted(seq)] for t, seq in rows.items()}), sorted(flags)


def _number(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value)


def expense_shift(prior, now):
    """Comparable gross margin and operating expense ratio changes, in percentage points."""
    for r in (prior, now):
        if (
            not all(_number(r.get(k)) for k in ("revenue", "gross_profit", "operating_expenses"))
            or r["revenue"] <= 0
        ):
            return None
    gm, op = (
        100 * (now[k] / now["revenue"] - prior[k] / prior["revenue"])
        for k in ("gross_profit", "operating_expenses")
    )
    return (gm, op) if abs(gm) >= 8 and gm * op > 0 and abs(op) >= abs(gm) / 2 else ()


def disclosure_status(earnings, fiscal, as_of, cutoff, half):
    """No 45-day expiry on a published actual. Freshness concerns the feed itself."""
    bound = date.fromisoformat(as_of)
    actuals = []
    unpaired = []
    until = _instant(cutoff)
    for r in earnings:
        if not any(_number(r.get(k)) for k in ("eps_actual", "revenue_actual")):
            continue
        try:
            announced = date.fromisoformat(r["announce_date"][:10])
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        if announced > bound:
            continue
        try:
            stamp = _instant(r["last_updated"])
            if stamp > until:
                continue
            day = date.fromisoformat(r["fiscal_date"][:10])
        except (TypeError, ValueError, KeyError, AttributeError):
            unpaired.append(announced)
            continue
        if day >= announced or r.get("match_method") == "none" or not 0 <= (bound - stamp.date()).days <= 9:
            unpaired.append(announced)
            continue
        actuals.append((day, announced))
    if not actuals or not fiscal:
        return "report_unknown", None
    latest, release = max(actuals)
    if unpaired and max(unpaired) >= release:
        return "report_unknown", None
    gap = (latest - date.fromisoformat(fiscal)).days
    if abs(gap) <= EPS_STATEMENT_PAIR_DAYS:
        return "report_aligned", latest.isoformat()
    if gap > 0:
        return ("report_review" if half else "report_lag"), latest.isoformat()
    return "report_unknown", latest.isoformat()


def quality_flags(history, visible, qb, as_of, cutoff):
    status, latest = disclosure_status(
        history.earnings, qb.current_fiscal, as_of, cutoff, "semiannual_reporter" in qb.flags
    )
    flags = [status]
    if latest:
        flags.append("latest_actual=" + latest)
    if history.statement_failures:
        flags.append("statement_unready")
    if industry_matches((history.profile or {}).get("industry"), EXEMPT_INDUSTRIES):
        return flags
    dates = [q.fiscal_date for q in qb.quarters]
    prior = year_base(dates, len(dates) - 1) if dates else None
    if prior is None:
        return flags + ["expense_unknown"]
    then, now = qb.quarters[prior], qb.quarters[-1]
    if (
        not then.reported_currency
        or then.reported_currency != now.reported_currency
        or not all(_number(v) for q in (then, now) for v in (q.revenue, q.gross_profit))
    ):
        return flags + ["expense_unknown"]
    if now.cost_of_revenue == 0 and then.cost_of_revenue:
        flags.append("cost_zero")
    lookup = {r["date"]: r for r in visible.rows["income"]}
    shift = expense_shift(lookup[dates[prior]], lookup[dates[-1]])
    if shift:
        flags.append("expense_shift")
    elif shift is None:
        flags.append("expense_unknown")
    return flags
