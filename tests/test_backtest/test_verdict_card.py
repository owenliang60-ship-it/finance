from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

import backtest.verdict_card as verdict_card_mod
from backtest.verdict_card import (
    VALID_STATUSES,
    CheckItem,
    FamilyResult,
    VerdictCard,
    evaluate_verdict,
    format_verdict_text,
)


class TestVerdictAggregation:
    def test_three_warns_in_same_family_count_as_one_warn_family(self) -> None:
        checks = [
            CheckItem(id="c1", family="stats", status="WARN", summary="low sample"),
            CheckItem(id="c2", family="stats", status="WARN", summary="mild skew"),
            CheckItem(id="c3", family="stats", status="WARN", summary="high kurt"),
            CheckItem(id="c4", family="costs", status="PASS", summary="slippage ok"),
        ]
        card = evaluate_verdict(checks)
        assert isinstance(card, VerdictCard)
        assert card.status == "WARN"
        assert card.passed is True
        assert card.warned_families == ("stats",)
        assert card.passed_families == ("costs",)
        assert card.failed_families == ()
        assert card.skipped_families == ()
        assert list(card.families.keys()) == ["stats", "costs"]
        assert isinstance(card.families["stats"], FamilyResult)
        assert card.families["stats"].status == "WARN"
        assert len(card.families["stats"].checks) == 3
        assert "stats" in card.diagnosis

    def test_two_warn_families_trigger_default_fail_threshold(self) -> None:
        checks = [
            CheckItem(id="c1", family="sharpe", status="WARN", summary="dsr borderline"),
            CheckItem(id="c2", family="stability", status="WARN", summary="regime drift"),
            CheckItem(id="c3", family="causality", status="PASS", summary="no leak"),
        ]
        card = evaluate_verdict(checks)
        assert card.status == "FAIL"
        assert card.passed is False
        assert card.failed_families == ()
        assert card.warned_families == ("sharpe", "stability")
        assert card.passed_families == ("causality",)
        assert "sharpe" in card.diagnosis
        assert "stability" in card.diagnosis

    def test_custom_max_warn_families_one_fails_on_single_warn(self) -> None:
        checks = [
            CheckItem(id="c1", family="sharpe", status="WARN", summary="borderline"),
            CheckItem(id="c2", family="costs", status="PASS", summary="ok"),
        ]
        card = evaluate_verdict(checks, max_warn_families=1)
        assert card.status == "FAIL"
        assert card.passed is False
        assert card.warned_families == ("sharpe",)
        assert "sharpe" in card.diagnosis

    def test_any_failed_family_forces_fail(self) -> None:
        checks = [
            CheckItem(id="c1", family="causality", status="PASS"),
            CheckItem(id="c2", family="causality", status="FAIL", summary="future leak"),
            CheckItem(id="c3", family="costs", status="PASS"),
        ]
        card = evaluate_verdict(checks)
        assert card.status == "FAIL"
        assert card.passed is False
        assert card.failed_families == ("causality",)
        assert card.passed_families == ("costs",)
        assert card.families["causality"].status == "FAIL"
        assert "causality" in card.diagnosis

    def test_skip_ignored_within_active_family_and_named_when_whole_family_skipped(
        self,
    ) -> None:
        checks = [
            CheckItem(id="c1", family="stats", status="PASS", summary="dsr ok"),
            CheckItem(id="c2", family="stats", status="SKIP", summary="n/a"),
            CheckItem(id="c3", family="liquidity", status="SKIP", summary="no vol data"),
            CheckItem(id="c4", family="regime", status="SKIP", summary="short window"),
        ]
        card = evaluate_verdict(checks)
        assert card.status == "PASS"
        assert card.passed is True
        assert card.passed_families == ("stats",)
        assert card.skipped_families == ("liquidity", "regime")
        assert card.families["stats"].status == "PASS"
        assert card.families["liquidity"].status == "SKIP"
        assert "liquidity" in card.diagnosis
        assert "regime" in card.diagnosis

    def test_empty_checks_fail_closed_as_skip(self) -> None:
        card = evaluate_verdict([])
        assert card.status == "SKIP"
        assert card.passed is False
        assert card.families == {}
        assert card.checks == ()
        assert card.diagnosis

    def test_all_skip_checks_fail_closed_as_skip(self) -> None:
        checks = [
            CheckItem(id="c1", family="stats", status="SKIP", summary="missing"),
            CheckItem(id="c2", family="costs", status="SKIP", summary="missing"),
        ]
        card = evaluate_verdict(checks)
        assert card.status == "SKIP"
        assert card.passed is False
        assert card.skipped_families == ("stats", "costs")
        assert card.passed_families == ()
        assert card.warned_families == ()
        assert card.failed_families == ()
        assert card.diagnosis

    def test_family_order_preserved(self) -> None:
        checks = [
            CheckItem(id="a1", family="zeta", status="PASS"),
            CheckItem(id="b1", family="alpha", status="PASS"),
            CheckItem(id="a2", family="zeta", status="PASS"),
            CheckItem(id="c1", family="middle", status="PASS"),
        ]
        card = evaluate_verdict(checks)
        assert list(card.families.keys()) == ["zeta", "alpha", "middle"]
        assert card.passed_families == ("zeta", "alpha", "middle")


class TestValidationAndFormatting:
    def test_valid_statuses_constant(self) -> None:
        assert VALID_STATUSES == frozenset({"PASS", "WARN", "FAIL", "SKIP"})

    @pytest.mark.parametrize("bad_id", ["", "   ", "\t\n"])
    def test_empty_or_blank_id_rejected(self, bad_id: str) -> None:
        with pytest.raises(ValueError):
            CheckItem(id=bad_id, family="stats", status="PASS")

    @pytest.mark.parametrize("bad_family", ["", "   ", "\n"])
    def test_empty_or_blank_family_rejected(self, bad_family: str) -> None:
        with pytest.raises(ValueError):
            CheckItem(id="c1", family=bad_family, status="PASS")

    @pytest.mark.parametrize("bad_status", ["OK", "pass", "ERROR", "", "WARNING"])
    def test_invalid_status_rejected(self, bad_status: str) -> None:
        with pytest.raises(ValueError):
            CheckItem(id="c1", family="stats", status=bad_status)  # type: ignore[arg-type]

    def test_duplicate_check_id_rejected(self) -> None:
        checks = [
            CheckItem(id="dup", family="stats", status="PASS"),
            CheckItem(id="dup", family="costs", status="WARN"),
        ]
        with pytest.raises(ValueError):
            evaluate_verdict(checks)

    def test_non_check_item_element_rejected(self) -> None:
        with pytest.raises((TypeError, ValueError)):
            evaluate_verdict([{"id": "c1", "family": "stats", "status": "PASS"}])  # type: ignore[list-item]

    @pytest.mark.parametrize("bad_threshold", [0, -1, -5, True, False, 1.5])
    def test_invalid_max_warn_families_rejected(self, bad_threshold) -> None:
        checks = [CheckItem(id="c1", family="stats", status="PASS")]
        with pytest.raises(ValueError):
            evaluate_verdict(checks, max_warn_families=bad_threshold)  # type: ignore[arg-type]

    def test_format_verdict_text_contains_all_key_fields(self) -> None:
        checks = [
            CheckItem(id="dsr_gate", family="stats", status="WARN", summary="DSR=0.88"),
            CheckItem(id="leak_gate", family="causality", status="PASS", summary="0 diff"),
            CheckItem(id="liq_gate", family="liquidity", status="SKIP", summary="no ADV"),
        ]
        card = evaluate_verdict(checks)
        rendered = format_verdict_text(card)
        assert isinstance(rendered, str)
        assert "WARN" in rendered
        assert "passed" in rendered.lower() or "True" in rendered
        assert "stats" in rendered
        assert "causality" in rendered
        assert "liquidity" in rendered
        assert "dsr_gate" in rendered
        assert "DSR=0.88" in rendered
        assert "leak_gate" in rendered
        assert "0 diff" in rendered
        assert "liq_gate" in rendered
        assert card.diagnosis in rendered

    def test_verdict_card_module_uses_stdlib_only_no_rich_numpy_pandas(self) -> None:
        src_path = Path(inspect.getsourcefile(verdict_card_mod) or "")
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        forbidden = {"rich", "numpy", "pandas", "scipy"}
        assert imported_roots.isdisjoint(forbidden), f"Forbidden imports: {imported_roots & forbidden}"
