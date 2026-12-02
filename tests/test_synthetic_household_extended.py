import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.api.dependencies import get_projection_service
from retirement_core.application.services import ProjectionService
from retirement_core.config import Settings
from retirement_core.engine.self_employment_tax import calculate_regular_self_employment_tax
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider
from retirement_core.rules.self_employment_tax import FederalSelfEmploymentTaxRules

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
SAMPLE = EXAMPLES / "synthetic_household_extended.json"
DEVELOPMENT_CASES = EXAMPLES / "synthetic_household_development_cases.json"


@pytest.fixture
def scenario() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def catalog() -> dict[str, Any]:
    return json.loads(DEVELOPMENT_CASES.read_text(encoding="utf-8"))


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    app = create_app()
    service = ProjectionService(JsonRuleDatasetProvider(ROOT / "data/rules"))
    app.dependency_overrides[get_projection_service] = lambda: service
    return TestClient(app)


def assert_amounts(actual: dict[str, Any], expected: dict[str, str]) -> None:
    for field, amount in expected.items():
        assert Decimal(actual[field]) == Decimal(amount), field


def test_extended_household_reconciles_health_care_tax_and_giving(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    validation = client.post("/api/v1/plans/validate", json=scenario["plan"])
    assert validation.status_code == 200, validation.text
    response = client.post("/api/v1/runs", json=scenario)
    assert response.status_code == 200, response.text
    result = response.json()

    # Opening cash is 180, including the 50 pre-start payroll posting. Plan cash
    # increases by 70 + 100 + 20 + 1000 + 12 - 45 - 10 - 202.90 - 18 = 926.10.
    assert_amounts(
        {row["account_id"]: row["ending_balance"] for row in result["annual_accounts"]},
        {"a-checking": "1051.10", "b-reserve": "55", "a-ira": "9400", "a-roth": "500"},
    )
    assert all(
        Decimal(row["difference"]) == 0 for row in result["opening_reconciliation"]["accounts"]
    )
    [household] = result["annual_household"]
    assert_amounts(
        household,
        {
            "gross_income": "1190",
            "cash_surplus": "926.10",
            "federal_tax_refund": "12",
            "medicare_costs": "220.90",
            "cash_withdrawals": "0",
            "spending": "55",
        },
    )
    # Full-year taxable wages 132 + conversion 500 + taxable interest 100.
    assert_amounts(
        household["federal_agi_result"],
        {"federal_adjusted_gross_income": "732", "irmaa_magi": "752"},
    )
    assert_amounts(household["irmaa_result"]["magi"], {"irmaa_magi": "40200"})
    assert household["irmaa_result"]["magi"]["tax_year"] == 2024
    assert_amounts(household["rmd_qcd_result"], {"qcd": "100", "gross_rmd": "0"})
    [debt] = result["annual_debts"]
    assert_amounts(debt, {"cash_paid": "45", "ending_principal": "960"})

    ledger = result["transactions"]
    assert all(row["transaction_id"] != "synthetic-opening-payroll" for row in ledger)
    december_entries = [
        row["transaction_type"] for row in ledger if row["posting_date"] == "2026-12-01"
    ]
    assert december_entries == [
        "income",
        "income",
        "social_security_income",
        "medicare_payment",
        "medicare_payment",
        "transfer",
        "charitable_giving",
    ]


def test_development_cases_include_inputs_outcomes_and_counterexamples(
    catalog: dict[str, Any],
) -> None:
    assert catalog["base_request"] == SAMPLE.name
    cases = catalog["cases"]
    assert len({case["id"] for case in cases}) == len(cases)
    assert all(case["scope"] and case["inputs"] and case["expected"] for case in cases)
    assert all(case["counterexample"] for case in cases)


def test_extended_household_reconciles_self_employment_tax(
    client: TestClient, scenario: dict[str, Any], catalog: dict[str, Any]
) -> None:
    case = next(case for case in catalog["cases"] if case["id"] == "self-employment-settlement")
    inputs = case["inputs"]
    profit = inputs["net_business_profit"]
    cash = inputs["spendable_cash"]
    tax_base = {"business_id": inputs["business_id"], "net_business_profit": profit}

    dataset = JsonRuleDatasetProvider(ROOT / "data/rules").get_dataset(
        "federal_self_employment_tax", "US-FED", inputs["tax_year"]
    )
    tax = calculate_regular_self_employment_tax(
        inputs["tax_year"],
        inputs["owner_id"],
        Decimal(profit),
        Decimal(inputs["w2_social_security_wages"]),
        FederalSelfEmploymentTaxRules.from_dataset(dataset),
    )
    assert_amounts(
        tax.model_dump(),
        {
            field: case["expected"][field]
            for field in (
                "net_earnings",
                "regular_self_employment_tax",
                "deductible_employer_equivalent_tax",
            )
        },
    )
    scenario["plan"]["income"].append(
        {
            "id": "synthetic-self-employment",
            "income_type": "self_employment_net_income",
            "owner_id": inputs["owner_id"],
            "start_date": inputs["start_date"],
            "destination_account_id": inputs["destination_account_id"],
            "annual_taxable_amount": profit,
            "annual_spendable_cash_amount": cash,
            "self_employment_tax_base": tax_base,
            "annual_overrides": {
                str(inputs["tax_year"]): {
                    "taxable_amount": profit,
                    "spendable_cash_amount": cash,
                    "self_employment_tax_base": tax_base,
                }
            },
            "dated_receipts": [
                {
                    "receipt_date": inputs["cash_receipt_date"],
                    "spendable_cash": cash,
                    "taxable_amount": profit,
                }
            ],
        }
    )
    validation = client.post("/api/v1/plans/validate", json=scenario["plan"])
    assert validation.status_code == 200, validation.text
    response = client.post("/api/v1/runs", json=scenario)
    assert response.status_code == 200, response.text
    result = response.json()
    expected = case["expected"]
    [household] = result["annual_household"]
    assert_amounts(
        household,
        {"federal_tax_payment": expected["net_federal_tax_payment_after_base_withholding"]},
    )
    assert_amounts(
        household["federal_tax_liability_result"],
        {"regular_self_employment_tax": expected["regular_self_employment_tax"]},
    )
    agi = household["federal_agi_result"]
    assert Decimal(agi["federal_adjusted_gross_income"]) - Decimal("732") == Decimal(
        expected["agi_increase"]
    )
    assert Decimal(agi["irmaa_magi"]) - Decimal("752") == Decimal(expected["irmaa_magi_increase"])
    [checking] = [row for row in result["annual_accounts"] if row["account_id"] == "a-checking"]
    assert_amounts(checking, {"ending_balance": expected["ending_checking"]})


def test_scenario_comparison_provides_results_for_future_persistence(
    client: TestClient, scenario: dict[str, Any], catalog: dict[str, Any]
) -> None:
    case = next(case for case in catalog["cases"] if case["id"] == "versioned-scenario-persistence")
    inputs = case["inputs"]
    baseline = client.post("/api/v1/runs", json=scenario)
    assert baseline.status_code == 200, baseline.text

    gift = next(
        row
        for row in scenario["plan"]["transactions"]
        if row["id"] == inputs["replacement_transaction_id"]
    )
    assert gift["amount"] == inputs["original_cash_gift"]
    gift["amount"] = inputs["replacement_cash_gift"]
    scenario["options"]["scenario_id"] = inputs["scenario_id"]
    variant = client.post("/api/v1/runs", json=scenario)
    assert variant.status_code == 200, variant.text
    assert variant.json()["scenario_id"] == inputs["scenario_id"]

    for label, response in (("baseline", baseline), ("variant", variant)):
        [checking] = [
            row for row in response.json()["annual_accounts"] if row["account_id"] == "a-checking"
        ]
        assert_amounts(checking, {"ending_balance": case["expected"][f"{label}_ending_checking"]})
