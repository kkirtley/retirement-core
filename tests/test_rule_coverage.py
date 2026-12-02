import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.api.dependencies import get_rule_provider
from retirement_core.application.calculators import CalculatorService, FederalOrdinaryTaxInput
from retirement_core.application.rule_coverage import assess_rule_coverage
from retirement_core.config import Settings
from retirement_core.domain.enums import FilingStatus
from retirement_core.domain.models import PlanInput
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "data/rules"


@pytest.fixture
def plan_payload() -> dict[str, Any]:
    sample = ROOT / "examples/synthetic_household_extended.json"
    return json.loads(sample.read_text(encoding="utf-8"))["plan"]


def test_preflight_exposes_year_and_provenance_for_configured_features(
    monkeypatch: pytest.MonkeyPatch, plan_payload: dict[str, Any]
) -> None:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    app = create_app()
    app.dependency_overrides[get_rule_provider] = lambda: JsonRuleDatasetProvider(RULES)
    evidence = ROOT / "examples/synthetic_household_preflight.json"
    plan_payload["state_residency"] = {"state_code": "MO", "status": "full_year_resident"}
    request = {
        "evidence": json.loads(evidence.read_text(encoding="utf-8")),
        "projection": {"plan": plan_payload, "options": {"transaction_timing": "dated"}},
    }
    client = TestClient(app)
    response = client.post("/api/v1/plans/preflight", json=request)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["ready"] is False
    assert all(row["status"] == "pass" for row in report["checks"])
    assert {row["rule_kind"] for row in report["rule_coverage"]} == {
        "federal_tax",
        "missouri_tax",
        "medicare_irmaa",
        "rmd_qcd",
        "qcd_limit",
    }
    [blocked] = [row for row in report["rule_coverage"] if row["status"] == "blocked"]
    assert blocked["rule_kind"] == "missouri_tax"
    assert blocked["year"] == 2026
    assert blocked["dataset_status"] == "projected"
    assert blocked["code"] == "projected_rule_not_selected"
    request["projected_rule_dataset_ids"] = [blocked["dataset_id"]]
    response = client.post("/api/v1/plans/preflight", json=request)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["ready"] is True
    assert any(row["code"] == "projected_rule_selected" for row in report["rule_coverage"])


def test_rule_horizon_reports_all_gaps_and_keeps_durable_rmd_rules(
    plan_payload: dict[str, Any],
) -> None:
    plan_payload["end_date"] = "2028-12-31"
    plan = PlanInput.model_validate(plan_payload)
    rows = {
        (row.rule_kind, row.year): row
        for row in assess_rule_coverage(plan, JsonRuleDatasetProvider(RULES), frozenset())
    }
    assert rows["federal_tax", 2027].status == "pass"
    assert rows["medicare_irmaa", 2027].status == "pass"
    assert rows["federal_tax", 2028].code == "missing_rule_dataset"
    assert rows["medicare_irmaa", 2028].code == "missing_rule_dataset"
    assert rows["rmd_qcd", 2028].status == "pass"
    assert rows["qcd_limit", 2028].code == "invalid_rule_dataset"


@pytest.mark.parametrize(
    ("year_in_file", "selection", "code", "status"),
    [
        (None, (), "missing_rule_dataset", "blocked"),
        (2027, ("fictional-federal-2028",), "invalid_rule_dataset", "blocked"),
        (2028, (), "projected_rule_not_selected", "blocked"),
        (2028, ("some-other-id",), "projected_rule_not_selected", "blocked"),
        (2028, ("fictional-federal-2028",), "projected_rule_selected", "pass"),
    ],
)
def test_hypothetical_2028_rule_requires_exact_year_and_opt_in(
    tmp_path: Path,
    plan_payload: dict[str, Any],
    year_in_file: int | None,
    selection: tuple[str, ...],
    code: str,
    status: str,
) -> None:
    provider = JsonRuleDatasetProvider(tmp_path)
    if year_in_file is not None:
        dataset = JsonRuleDatasetProvider(RULES).get_dataset("federal_tax", "US-FED", 2027)
        data = dataset.model_dump(mode="json")
        data.update(dataset_id="fictional-federal-2028", status="projected", tax_year=year_in_file)
        values = data["values"]["filing_statuses"]["married_filing_jointly"]
        values["standard_deduction"] = "0"
        values["ordinary_income_brackets"] = [
            {"lower_bound": "0", "upper_bound": None, "rate": "0.10"}
        ]
        directory = tmp_path / "federal_tax/US-FED"
        directory.mkdir(parents=True)
        (directory / "2028.json").write_text(json.dumps(data), encoding="utf-8")

    plan = PlanInput.model_validate(plan_payload).model_copy(
        update={"start_date": date(2028, 1, 1), "end_date": date(2028, 12, 31)}
    )
    [federal] = [
        row
        for row in assess_rule_coverage(plan, provider, frozenset(selection))
        if row.rule_kind == "federal_tax"
    ]
    assert (federal.year, federal.code, federal.status) == (2028, code, status)
    if status == "pass":
        result = CalculatorService(provider).federal_ordinary_tax(
            FederalOrdinaryTaxInput(
                tax_year=2028,
                filing_status=FilingStatus.MARRIED_FILING_JOINTLY,
                ordinary_income=Decimal("10000.00"),
            )
        )
        assert result.calculation.total_federal_tax == Decimal("1000.00")
        assert result.dataset_status == "projected"


def test_out_of_scope_qcd_and_medicare_are_not_required(
    plan_payload: dict[str, Any],
) -> None:
    plan_payload["giving_policy"]["qcd_policy"]["paused_years"] = [2026]
    for member in plan_payload["medicare"]["people"]:
        member["part_b_enrollment_date"] = "2027-01-01"
        member["part_d_enrollment_date"] = "2027-01-01"
    rows = assess_rule_coverage(
        PlanInput.model_validate(plan_payload), JsonRuleDatasetProvider(RULES), frozenset()
    )
    assert {row.rule_kind for row in rows} == {"federal_tax", "rmd_qcd"}


def test_preflight_reports_unsupported_state_without_hiding_other_rules(
    plan_payload: dict[str, Any],
) -> None:
    plan_payload["state_residency"] = {"state_code": "NY", "status": "full_year_resident"}
    rows = assess_rule_coverage(
        PlanInput.model_validate(plan_payload), JsonRuleDatasetProvider(RULES), frozenset()
    )
    assert [(row.rule_kind, row.code) for row in rows if row.status == "blocked"] == [
        ("state_tax", "unsupported_state_tax")
    ]


@pytest.mark.parametrize(
    ("filing_status", "expected"), [("single", "pass"), ("head_of_household", "blocked")]
)
def test_medicare_rule_coverage_uses_historical_lookback_filing_status(
    plan_payload: dict[str, Any], filing_status: str, expected: str
) -> None:
    plan_payload["medicare"]["historical_tax_records"][0]["filing_status"] = filing_status
    [medicare] = [
        row
        for row in assess_rule_coverage(
            PlanInput.model_validate(plan_payload), JsonRuleDatasetProvider(RULES), frozenset()
        )
        if row.rule_kind == "medicare_irmaa"
    ]
    assert medicare.status == expected
