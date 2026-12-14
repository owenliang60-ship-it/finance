"""Validate a review ticket or explicitly accept a reviewed correction into the local ledger."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data.prosperity_review import validate_ledger
from terminal.prosperity.calibration import LEDGER_PATH


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    check = sub.add_parser("validate")
    check.add_argument("path", nargs="?", type=Path, default=LEDGER_PATH)
    add = sub.add_parser("add")
    add.add_argument("--ticket", required=True, type=Path)
    add.add_argument("--id", required=True)
    add.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    args = parser.parse_args(argv)
    path = args.path if args.action == "validate" else args.ticket
    data = json.loads(path.read_text())
    entries = validate_ledger(data["candidates"] if isinstance(data, dict) else data)
    if args.action == "add":
        chosen = [e for e in entries if e["id"] == args.id]
        if not chosen:
            parser.error("candidate not found")
        entries = validate_ledger(json.loads(args.ledger.read_text()) + chosen)
        args.ledger.write_text(json.dumps(entries, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    print(f"{len(entries)} valid entries")


if __name__ == "__main__":
    main()
