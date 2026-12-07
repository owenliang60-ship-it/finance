#!/usr/bin/env python3
"""Zero-dependency repository invariant linter for Finance.

Replaces fragile prose rules in CLAUDE.md / ARCHITECTURE.md / SKILL.md with
deterministic Python stdlib checks (AST, regex, filesystem, bash -n).

Exit codes:
  0 — all selected invariants pass
  1 — one or more invariant violations detected
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Set, Tuple

DEFAULT_ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS: Set[str] = {
    ".git", ".venv", "venv", ".worktrees", "__pycache__", ".pytest_cache",
    "node_modules", "data", "logs", "reports", "notes", "output", "outputs",
    "tmp", "work", "cio-b",
}

PROD_SKIP_DIRS: Set[str] = SKIP_DIRS | {"tests", "docs", "backtest"}

# Explicit legacy allowlists: frozen at current count; zero new files permitted.
VACUUM_ALLOWLIST: Set[str] = {
    "scripts/prosperity_archive.py",  # vacuums prosperity.db (not market.db)
}

FX_DAILY_ALLOWLIST: Set[str] = {
    "src/data/market_store.py",
    "scripts/verify_owe35_single_bucket.py",
}

ADANOS_ALLOWLIST: Set[str] = {
    "src/data/adanos_client.py",
    "scripts/backfill_social.py",
    "scripts/update_data.py",
}

MARKETDATA_CLOUD_ONLY_ALLOWLIST: Set[str] = {
    "scripts/backfill_iv.py",
    "scripts/update_options_iv.py",
}

GATE_MODULES: Tuple[str, ...] = (
    "terminal/valuation/gates.py",
    "src/data/prosperity_gates.py",
    "terminal/options/vol_scan.py",
)

ACTIVE_DOCS: Tuple[str, ...] = (
    "CLAUDE.md",
    "ARCHITECTURE.md",
    "README.md",
    "docs/skills/technical-analysis/SKILL.md",
    "docs/skills/valuation/SKILL.md",
    "docs/skills/vol-scan/SKILL.md",
)

SHEETS_WRITE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"spreadsheets\(\)\.values\(\)\.(?:update|append|clear|batchUpdate|batchClear)\b"),
    re.compile(r"spreadsheets\(\)\.batchUpdate\b"),
    re.compile(r"\bgspread\b.*\.(?:update|update_cell|update_acell|append_row|append_rows|batch_update|clear)\b"),
)

BARE_DB_NAMES: Set[str] = {"market.db", "./market.db", "company.db", "./company.db"}
DB_VAR_HINTS: Tuple[str, ...] = ("db_path", "market_db", "company_db", "sqlite", ".db")
LOCAL_GUARD_HINTS: Tuple[str, ...] = (
    "allow_local", "require_cloud_env", "chain_dir", "no_chain",
)

# L-13 & L-14 constants (derived empirically from 18-run blinded ablation)
ROOT_CLAUDE_MAX_BYTES = 2000
HOST_PATH_RX = re.compile(r"/Users/[A-Za-z0-9_.-]+/")
WORKFLOW_DUP_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"git\s+worktree", re.IGNORECASE),
)

# Paths starting with these repo prefixes inside backticks are validated by L-01
DOC_PATH_PREFIXES: Tuple[str, ...] = (
    "src/", "terminal/", "scripts/", "knowledge/", "portfolio/",
    "backtest/", "forge/", "config/", "tests/", "docs/", "risk/", "trading/",
)


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    message: str


def _iter_files(root: Path, exts: Tuple[str, ...], skip_dirs: Set[str]) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and not d.startswith(".backup"))
        for fn in sorted(filenames):
            if fn.endswith(exts):
                yield Path(dirpath) / fn


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def _parse_ast(path: Path) -> Optional[ast.AST]:
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except SyntaxError:
        return None


def _top_level_symbols(path: Path) -> Set[str]:
    tree = _parse_ast(path)
    if tree is None:
        return set()
    syms: Set[str] = set()
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            syms.add(node.name)
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        syms.add(item.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    syms.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            syms.add(node.target.id)
    return syms


# ---------------------------------------------------------------------------
# L-01: Active doc path & module:symbol reference integrity
# ---------------------------------------------------------------------------

def check_doc_references(root: Path, doc_relpaths: Sequence[str] = ACTIVE_DOCS) -> List[Violation]:
    violations: List[Violation] = []
    # Match `path/to/file.py` or `path/to/file.py:SYMBOL`
    ref_rx = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|sh|md|json|toml))(?::([A-Za-z_][A-Za-z0-9_]*))?`")
    for rel in doc_relpaths:
        doc = root / rel
        if not doc.exists():
            continue
        lines = doc.read_text(encoding="utf-8", errors="replace").splitlines()
        in_fence = False
        for lineno, line in enumerate(lines, 1):
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for m in ref_rx.finditer(line):
                target, sym = m.group(1), m.group(2)
                if not target.startswith(DOC_PATH_PREFIXES):
                    continue
                # Skip template / placeholder / illustrative paths
                if any(tok in target for tok in ("<", ">", "{", "}", "*", "new_", "/new.", "example", "YYYY")):
                    continue
                full = root / target
                if not full.exists():
                    violations.append(Violation(
                        "L-01", rel, lineno, f"Referenced path does not exist: `{target}`"
                    ))
                    continue
                if sym and target.endswith(".py"):
                    syms = _top_level_symbols(full)
                    if sym not in syms:
                        violations.append(Violation(
                            "L-01", rel, lineno, f"Referenced symbol `{sym}` not found in `{target}`"
                        ))
    return violations


# ---------------------------------------------------------------------------
# L-02: Google Sheet PORTFOLIO_SHEET_ID read-only iron rule
# ---------------------------------------------------------------------------

def check_sheets_readonly(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    for p in _iter_files(root, (".py", ".sh"), PROD_SKIP_DIRS):
        rel = _rel(root, p)
        if rel == "scripts/lint_repo_invariants.py":
            continue
        for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            for pat in SHEETS_WRITE_PATTERNS:
                if pat.search(line):
                    violations.append(Violation(
                        "L-02", rel, lineno,
                        "Google Sheets write API forbidden (PORTFOLIO_SHEET_ID is strictly read-only)"
                    ))
                    break
    return violations


# ---------------------------------------------------------------------------
# L-03: Forbid VACUUM on market.db (breaks 4KB rsync incremental pull)
# ---------------------------------------------------------------------------

def check_no_market_db_vacuum(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    vac_rx = re.compile(r"\bVACUUM\b", re.IGNORECASE)
    for p in _iter_files(root, (".py", ".sh"), PROD_SKIP_DIRS):
        rel = _rel(root, p)
        if rel in VACUUM_ALLOWLIST or rel == "scripts/lint_repo_invariants.py":
            continue
        for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if vac_rx.search(line):
                violations.append(Violation(
                    "L-03", rel, lineno,
                    "SQL VACUUM forbidden outside explicit non-market.db allowlist (reorders 4KB SQLite pages)"
                ))
    return violations


# ---------------------------------------------------------------------------
# L-04: WAL-safe SQLite backup (forbid shutil.copy* on .db paths)
# ---------------------------------------------------------------------------

def _expr_hints_db(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        low = node.value.lower()
        return low.endswith(".db") or low.endswith(".sqlite") or "market.db" in low or "company.db" in low
    src = ast.unparse(node).lower() if hasattr(ast, "unparse") else ""
    return any(h in src for h in DB_VAR_HINTS)


def check_wal_safe_backup(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    for p in _iter_files(root, (".py",), PROD_SKIP_DIRS):
        rel = _rel(root, p)
        if rel == "scripts/lint_repo_invariants.py":
            continue
        tree = _parse_ast(p)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            is_shutil_copy = (
                isinstance(fn, ast.Attribute)
                and fn.attr in ("copy", "copy2", "copyfile")
                and isinstance(fn.value, ast.Name)
                and fn.value.id == "shutil"
            )
            if is_shutil_copy and any(_expr_hints_db(arg) for arg in node.args):
                violations.append(Violation(
                    "L-04", rel, node.lineno,
                    f"shutil.{fn.attr} on SQLite DB misses -wal transactions; use sqlite3.Connection.backup()"
                ))
    return violations


# ---------------------------------------------------------------------------
# L-05: Forbid destructive `| crontab -` pipe writes (issue 018)
# ---------------------------------------------------------------------------

def check_no_crontab_pipe(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    rx = re.compile(r"\|\s*crontab\s+-")
    for p in _iter_files(root, (".py", ".sh"), PROD_SKIP_DIRS):
        rel = _rel(root, p)
        if rel == "scripts/lint_repo_invariants.py":
            continue
        for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if rx.search(line):
                violations.append(Violation(
                    "L-05", rel, lineno,
                    "Piping into `crontab -` is forbidden (issue 018); write temp file, diff, then install via `crontab <file>`"
                ))
    return violations


# ---------------------------------------------------------------------------
# L-06: No root shell market.db/company.db & no bare relative sqlite3.connect
# ---------------------------------------------------------------------------

def check_no_root_shell_db(root: Path, check_fs: bool = True) -> List[Violation]:
    violations: List[Violation] = []
    if check_fs:
        for name in ("market.db", "company.db"):
            cand = root / name
            if cand.exists():
                violations.append(Violation(
                    "L-06", name, 0,
                    f"Stray root DB shell `{name}` ({cand.stat().st_size} B); authoritative DBs live under `data/`"
                ))
    for p in _iter_files(root, (".py",), PROD_SKIP_DIRS):
        rel = _rel(root, p)
        if rel == "scripts/lint_repo_invariants.py":
            continue
        tree = _parse_ast(p)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            fn = node.func
            is_connect = (
                isinstance(fn, ast.Attribute) and fn.attr == "connect"
                and isinstance(fn.value, ast.Name) and fn.value.id == "sqlite3"
            )
            if not is_connect:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value in BARE_DB_NAMES:
                violations.append(Violation(
                    "L-06", rel, node.lineno,
                    f"Bare relative sqlite3.connect({first.value!r}) forbidden; use `data/` or config.settings path"
                ))
    return violations


# ---------------------------------------------------------------------------
# L-07: Retired dependency freeze (fx_daily / adanos_client)
# ---------------------------------------------------------------------------

def check_retired_deps_freeze(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    fx_rx = re.compile(r"\bfx_daily\b")
    ad_rx = re.compile(r"\b(?:adanos_client|AdanosClient)\b")
    for p in _iter_files(root, (".py", ".sh"), PROD_SKIP_DIRS):
        rel = _rel(root, p)
        if rel == "scripts/lint_repo_invariants.py":
            continue
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        for lineno, line in enumerate(lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if rel not in FX_DAILY_ALLOWLIST and fx_rx.search(line):
                violations.append(Violation(
                    "L-07", rel, lineno,
                    "New reference to retired table `fx_daily` forbidden (stopped updating)"
                ))
                break
        for lineno, line in enumerate(lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if rel not in ADANOS_ALLOWLIST and ad_rx.search(line):
                violations.append(Violation(
                    "L-07", rel, lineno,
                    "New reference to archived `adanos_client` forbidden"
                ))
                break
    return violations


# ---------------------------------------------------------------------------
# L-08: MarketData.app local-isolation guard in scripts/*.py
# ---------------------------------------------------------------------------

def check_marketdata_local_guard(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    scripts_dir = root / "scripts"
    if not scripts_dir.exists():
        return violations
    for p in sorted(scripts_dir.glob("*.py")):
        rel = _rel(root, p)
        if rel in MARKETDATA_CLOUD_ONLY_ALLOWLIST or rel == "scripts/lint_repo_invariants.py":
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        tree = _parse_ast(p)
        if tree is None:
            continue
        imports_md = False
        import_line = 1
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "marketdata_client" in node.module:
                imports_md = True
                import_line = node.lineno
                break
            if isinstance(node, ast.Import) and any("marketdata_client" in a.name for a in node.names):
                imports_md = True
                import_line = node.lineno
                break
        if imports_md and not any(h in text for h in LOCAL_GUARD_HINTS):
            violations.append(Violation(
                "L-08", rel, import_line,
                "Script imports marketdata_client (cloud-IP bound) without --allow-local / --chain-dir / require_cloud_env guard"
            ))
    return violations


# ---------------------------------------------------------------------------
# L-09: Shell syntax (`bash -n`) and no bare `python ` on macOS
# ---------------------------------------------------------------------------

def check_shell_scripts(root: Path) -> List[Violation]:
    violations: List[Violation] = []
    bare_py = re.compile(r"(?:^|[;&|(\s])python\s+")
    scripts_dir = root / "scripts"
    if not scripts_dir.exists():
        return violations
    for sh in sorted(scripts_dir.glob("*.sh")):
        rel = _rel(root, sh)
        res = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
        if res.returncode != 0:
            violations.append(Violation(
                "L-09", rel, 0, f"`bash -n` syntax check failed: {res.stderr.strip()}"
            ))
        for lineno, line in enumerate(sh.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if bare_py.search(stripped):
                violations.append(Violation(
                    "L-09", rel, lineno,
                    "Bare `python ` invocation forbidden (use `python3`, `.venv/bin/python`, or `$PYTHON`)"
                ))
    return violations


# ---------------------------------------------------------------------------
# L-10: In-repo Skill SSOT vs installed ~/.claude/skills parity
# ---------------------------------------------------------------------------

def check_skill_sync_parity(root: Path, installed_root: Optional[Path] = None) -> List[Violation]:
    violations: List[Violation] = []
    skills_dir = root / "docs" / "skills"
    if not skills_dir.exists():
        return violations
    inst = installed_root if installed_root is not None else (Path.home() / ".claude" / "skills")
    if not inst.exists():
        return violations
    for src in sorted(skills_dir.glob("*/SKILL.md")):
        name = src.parent.name
        dst = inst / name / "SKILL.md"
        if not dst.exists():
            continue
        h_src = hashlib.sha256(src.read_bytes()).hexdigest()
        h_dst = hashlib.sha256(dst.read_bytes()).hexdigest()
        if h_src != h_dst:
            violations.append(Violation(
                "L-10", _rel(root, src), 0,
                f"Skill drift: `{_rel(root, src)}` ({h_src[:8]}) != `{dst}` ({h_dst[:8]})"
            ))
    return violations


# ---------------------------------------------------------------------------
# L-11: Gate modules fail-closed static check
# ---------------------------------------------------------------------------

def check_gates_fail_closed(root: Path, gate_paths: Sequence[str] = GATE_MODULES) -> List[Violation]:
    violations: List[Violation] = []
    for rel in gate_paths:
        p = root / rel
        if not p.exists():
            continue
        tree = _parse_ast(p)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    violations.append(Violation(
                        "L-11", rel, node.lineno,
                        "Silent `except: pass` forbidden in risk/gate module (must fail-closed)"
                    ))
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Return)
                        and isinstance(sub.value, ast.Constant)
                        and sub.value.value in (True, "CLEAR", "OK", "VERIFIED")
                    ):
                        violations.append(Violation(
                            "L-11", rel, sub.lineno,
                            f"Exception handler returns safe/pass literal {sub.value.value!r} in gate module (fails-open)"
                        ))
            elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and len(node.values) == 2:
                left, right = node.values
                if isinstance(left, ast.Name) and isinstance(right, ast.Name):
                    if left.id.startswith("oos_") and right.id.startswith("is_"):
                        violations.append(Violation(
                            "L-11", rel, node.lineno,
                            f"Fails-open fallback `{left.id} or {right.id}` forbidden in gate module"
                        ))
    return violations


# ---------------------------------------------------------------------------
# L-13: Forbid hardcoded host paths (/Users/<name>/) in root docs (prevents sandbox leaks)
# ---------------------------------------------------------------------------

def check_no_host_path_in_root_docs(root: Path, doc_relpaths: Sequence[str] = ("CLAUDE.md", "README.md")) -> List[Violation]:
    violations: List[Violation] = []
    for rel in doc_relpaths:
        p = root / rel
        if not p.exists():
            continue
        for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if HOST_PATH_RX.search(line):
                violations.append(Violation(
                    "L-13", rel, lineno,
                    "Hardcoded host path `/Users/.../` forbidden in root repo doc (causes sandbox leak)"
                ))
    return violations


# ---------------------------------------------------------------------------
# L-14: Keep root CLAUDE.md within empirically validated budget & free of workflow duplication
# ---------------------------------------------------------------------------

def check_root_claude_budget(root: Path, max_bytes: int = ROOT_CLAUDE_MAX_BYTES) -> List[Violation]:
    violations: List[Violation] = []
    p = root / "CLAUDE.md"
    if not p.exists():
        return violations
    sz = p.stat().st_size
    if sz > max_bytes:
        violations.append(Violation(
            "L-14", "CLAUDE.md", 0,
            f"CLAUDE.md is {sz} B (> {max_bytes} B empirical ablation budget); move rules to lints/tests or on-demand skills"
        ))
    for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        for pat in WORKFLOW_DUP_PATTERNS:
            if pat.search(line):
                violations.append(Violation(
                    "L-14", "CLAUDE.md", lineno,
                    "Do not duplicate `git worktree` workflow prose in repo CLAUDE.md (enforced by outer runner; breaks isolated sandboxes)"
                ))
    return violations


def run_all(
    root: Path = DEFAULT_ROOT,
    *,
    check_docs: bool = True,
    check_skill_sync: bool = False,
    check_root_fs: bool = True,
) -> List[Violation]:
    violations: List[Violation] = []
    if check_docs:
        violations.extend(check_doc_references(root))
        violations.extend(check_no_host_path_in_root_docs(root))
        violations.extend(check_root_claude_budget(root))
    violations.extend(check_sheets_readonly(root))
    violations.extend(check_no_market_db_vacuum(root))
    violations.extend(check_wal_safe_backup(root))
    violations.extend(check_no_crontab_pipe(root))
    violations.extend(check_no_root_shell_db(root, check_fs=check_root_fs))
    violations.extend(check_retired_deps_freeze(root))
    violations.extend(check_marketdata_local_guard(root))
    violations.extend(check_shell_scripts(root))
    if check_skill_sync:
        violations.extend(check_skill_sync_parity(root))
    violations.extend(check_gates_fail_closed(root))
    return violations


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check Finance repository invariants (zero external deps).")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Repository root to inspect")
    parser.add_argument("--check-docs", action="store_true", default=True, help="Verify L-01/L-13/L-14 doc invariants (default: on)")
    parser.add_argument("--no-docs", action="store_true", help="Skip L-01/L-13/L-14 doc checks")
    parser.add_argument("--check-skill-sync", action="store_true", help="Also verify L-10 docs/skills vs ~/.claude/skills parity")
    parser.add_argument("--no-root-fs", action="store_true", help="Skip filesystem check for root shell market.db/company.db")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    violations = run_all(
        args.root.resolve(),
        check_docs=not args.no_docs,
        check_skill_sync=args.check_skill_sync,
        check_root_fs=not args.no_root_fs,
    )
    if args.json:
        print(json.dumps({
            "ok": len(violations) == 0,
            "count": len(violations),
            "violations": [asdict(v) for v in violations],
        }, ensure_ascii=False, indent=2))
    else:
        if not violations:
            print("lint_repo_invariants: OK (0 violations)")
        else:
            print(f"lint_repo_invariants: FAIL ({len(violations)} violation(s))")
            for v in violations:
                loc = f"{v.path}:{v.line}" if v.line else v.path
                print(f"  [{v.rule}] {loc} — {v.message}")
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
