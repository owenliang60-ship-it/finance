"""Structured family-level audit verdict card for backtest validation gates.

Pure Python standard library only (no ``rich``, ``numpy``, or ``pandas``).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

Status = Literal["PASS", "WARN", "FAIL", "SKIP"]
VALID_STATUSES: frozenset[str] = frozenset({"PASS", "WARN", "FAIL", "SKIP"})

_ACTIVE_SEVERITY: dict[Status, int] = {
    "PASS": 0,
    "WARN": 1,
    "FAIL": 2,
}


@dataclass(frozen=True)
class CheckItem:
    """Single named audit check belonging to a logical check family."""

    id: str
    family: str
    status: Status
    summary: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError(f"CheckItem.id must be a non-empty string, got {self.id!r}")
        if not isinstance(self.family, str) or not self.family.strip():
            raise ValueError(
                f"CheckItem.family must be a non-empty string, got {self.family!r}"
            )
        if not isinstance(self.status, str) or self.status not in VALID_STATUSES:
            raise ValueError(
                f"CheckItem.status must be one of {sorted(VALID_STATUSES)}, got {self.status!r}"
            )
        if not isinstance(self.summary, str):
            raise ValueError(f"CheckItem.summary must be a string, got {self.summary!r}")


@dataclass(frozen=True)
class FamilyResult:
    """Aggregated status for one logical family of checks."""

    family: str
    status: Status
    checks: tuple[CheckItem, ...]


@dataclass(frozen=True)
class VerdictCard:
    """Final audit verdict aggregated across check families."""

    status: Status
    families: dict[str, FamilyResult]
    failed_families: tuple[str, ...]
    warned_families: tuple[str, ...]
    passed_families: tuple[str, ...]
    skipped_families: tuple[str, ...]
    diagnosis: str
    checks: tuple[CheckItem, ...]

    @property
    def passed(self) -> bool:
        return self.status in ("PASS", "WARN")


def _aggregate_family_status(items: Sequence[CheckItem]) -> Status:
    active = [item.status for item in items if item.status != "SKIP"]
    if not active:
        return "SKIP"
    return max(active, key=lambda st: _ACTIVE_SEVERITY[st])


def evaluate_verdict(
    checks: Sequence[CheckItem],
    *,
    max_warn_families: int = 2,
) -> VerdictCard:
    """Aggregate checks by family into a fail-closed ``VerdictCard``.

    Rules
    -----
    - Family status ignores ``SKIP`` members and takes the worst active status
      (``PASS < WARN < FAIL``). If all members are ``SKIP``, the family is ``SKIP``.
    - Empty input or zero active families yields ``status="SKIP"`` (``passed=False``).
    - Any failed family yields ``status="FAIL"``.
    - ``len(warned_families) >= max_warn_families`` yields ``status="FAIL"``.
    - ``1 <= len(warned_families) < max_warn_families`` yields ``status="WARN"``.
    - Otherwise all active families passed -> ``status="PASS"``.
    """
    if isinstance(max_warn_families, bool) or not isinstance(max_warn_families, int):
        raise ValueError(
            f"max_warn_families must be a positive non-bool integer, got {max_warn_families!r}"
        )
    if max_warn_families < 1:
        raise ValueError(f"max_warn_families must be >= 1, got {max_warn_families}")
    if isinstance(checks, (str, bytes)):
        raise TypeError("checks must be a sequence of CheckItem, not str/bytes")

    check_list: list[CheckItem] = []
    seen_ids: set[str] = set()
    grouped: dict[str, list[CheckItem]] = {}

    for item in checks:
        if not isinstance(item, CheckItem):
            raise TypeError(f"Expected CheckItem element, got {type(item).__name__}")
        if item.id in seen_ids:
            raise ValueError(f"Duplicate check id: {item.id!r}")
        seen_ids.add(item.id)
        check_list.append(item)
        grouped.setdefault(item.family, []).append(item)

    families: dict[str, FamilyResult] = {}
    failed: list[str] = []
    warned: list[str] = []
    passed: list[str] = []
    skipped: list[str] = []

    for family_name, family_checks in grouped.items():
        fam_status = _aggregate_family_status(family_checks)
        families[family_name] = FamilyResult(
            family=family_name,
            status=fam_status,
            checks=tuple(family_checks),
        )
        if fam_status == "FAIL":
            failed.append(family_name)
        elif fam_status == "WARN":
            warned.append(family_name)
        elif fam_status == "PASS":
            passed.append(family_name)
        else:
            skipped.append(family_name)

    failed_t = tuple(failed)
    warned_t = tuple(warned)
    passed_t = tuple(passed)
    skipped_t = tuple(skipped)

    if not (failed_t or warned_t or passed_t):
        status: Status = "SKIP"
        if skipped_t:
            diagnosis = (
                "No active checks executed (all families skipped: "
                + ", ".join(skipped_t)
                + ")."
            )
        else:
            diagnosis = "No active checks executed (empty check list)."
    elif failed_t:
        status = "FAIL"
        diagnosis = "Failed families: " + ", ".join(failed_t) + "."
        if warned_t:
            diagnosis += " Warned families: " + ", ".join(warned_t) + "."
        if skipped_t:
            diagnosis += " Skipped families: " + ", ".join(skipped_t) + "."
    elif len(warned_t) >= max_warn_families:
        status = "FAIL"
        diagnosis = (
            f"Warned families ({len(warned_t)} >= threshold {max_warn_families}): "
            + ", ".join(warned_t)
            + "."
        )
        if skipped_t:
            diagnosis += " Skipped families: " + ", ".join(skipped_t) + "."
    elif warned_t:
        status = "WARN"
        diagnosis = "Warned families: " + ", ".join(warned_t) + "."
        if skipped_t:
            diagnosis += " Skipped families: " + ", ".join(skipped_t) + "."
    else:
        status = "PASS"
        if skipped_t:
            diagnosis = (
                "All active families passed. Skipped families: "
                + ", ".join(skipped_t)
                + "."
            )
        else:
            diagnosis = "All active families passed."

    return VerdictCard(
        status=status,
        families=families,
        failed_families=failed_t,
        warned_families=warned_t,
        passed_families=passed_t,
        skipped_families=skipped_t,
        diagnosis=diagnosis,
        checks=tuple(check_list),
    )


def format_verdict_text(card: VerdictCard) -> str:
    """Render a ``VerdictCard`` as a plain-text multi-line audit report."""
    lines: list[str] = [
        f"VERDICT: {card.status} (passed={card.passed})",
        f"Diagnosis: {card.diagnosis}",
    ]
    if card.families:
        lines.append("Families:")
        for fam_name, fam_res in card.families.items():
            lines.append(f"  - [{fam_res.status}] {fam_name}")
            for chk in fam_res.checks:
                if chk.summary:
                    lines.append(f"      * [{chk.status}] {chk.id}: {chk.summary}")
                else:
                    lines.append(f"      * [{chk.status}] {chk.id}")
    else:
        lines.append("Families: (none)")
    return "\n".join(lines)
