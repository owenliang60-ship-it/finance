"""Build review tickets. Only an explicit ledger add changes future score inputs."""
import json
from datetime import date
from pathlib import Path

from terminal.prosperity.calibration import validate_entry


def validate_ledger(entries):
    seen = set()
    for entry in entries:
        validate_entry(entry)
        if entry["id"] in seen:
            raise ValueError("duplicate calibration id")
        seen.add(entry["id"])
    return entries


def write_review(out, as_of, results, *, quarantine_dir=None):
    candidates = []
    lines = [f"# 景气数据复核 · {as_of}", "", "请核对原文、币种和财季，再确认候选条目。", ""]
    for symbol, report in sorted(results.items()):
        if report["status"] == "verified" and not report.get("quality"):
            continue
        lines.append(f"## {symbol} · {report['status']}")
        lines.extend(report.get("quality", ()))
        lines.extend(report.get("missing", ()))
        groups = {}
        for issue in report.get("differences", ()):
            day, field = issue["fiscal_date"], issue["field"]
            lines.append(f"- {day} {field} · 本地 {issue['actual']} · SEC {issue['expected']} "
                         f"{issue['currency']} · {issue['source']}")
            if not issue["source"] or issue["disclosed_at"] <= day:
                continue
            table = "income" if field in ("revenue", "cost_of_revenue") else "cashflow"
            groups.setdefault((day, table), []).append(issue)
        for (day, table), issues in groups.items():
            issue = max(issues, key=lambda i: i["disclosed_at"])
            before = {}
            for item in issues:
                before.update(item.get("before", {item["field"]: item["actual"]}))
            after = {**before, **{i["field"]: i["expected"] for i in issues}}
            if "revenue" in after and "cost_of_revenue" in after:
                before.setdefault("gross_profit", None)
                after["gross_profit"] = after["revenue"] - after["cost_of_revenue"]
            if "operating_cash_flow" in after and "capital_expenditure" in after:
                before.setdefault("free_cash_flow", None)
                after["free_cash_flow"] = after["operating_cash_flow"] + after["capital_expenditure"]
            suffix = issue["field"] if len(issues) == 1 else table
            candidates.append(dict(id=f"{symbol}-{day}-{suffix}", kind="statement", symbol=symbol,
                table=table, cik=issue["cik"], currency=issue["currency"], fiscal_date=day,
                before=before, after=after,
                disclosed_at=issue["disclosed_at"], source=issue["source"], reviewed_at=date.today().isoformat()))
        lines.append("")
    evidence = []
    if quarantine_dir:
        for file in Path(quarantine_dir).glob("*.json"):
            record = json.loads(file.read_text())
            if record["symbol"] in results and record["observed_at"][:10] <= as_of:
                evidence.append(file.name)
                lines.append(f"- {record['symbol']} · 隔离批次 {file.name} · {record['reason']}")
    ticket = dict(as_of=as_of, results=results, quarantine=evidence, candidates=validate_ledger(candidates))
    (out / f"review-{as_of}.json").write_text(json.dumps(ticket, indent=2, ensure_ascii=False))
    (out / f"review-{as_of}.md").write_text("\n".join(lines) + "\n")
