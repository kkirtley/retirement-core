from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.config import Settings


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    return TestClient(create_app())


@pytest.fixture
def request_payload() -> dict[str, Any]:
    return {
        "plan": {
            "household_name": "Fictional business owner",
            "filing_status": "married_filing_jointly",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "people": [{"id": "a", "name": "Fictional Owner A", "date_of_birth": "1980-01-01"}],
            "accounts": [
                {
                    "id": "a-cash",
                    "owner_id": "a",
                    "account_type": "cash",
                    "starting_balance": "1000",
                }
            ],
            "income": [
                {
                    "id": "business",
                    "income_type": "self_employment_net_income",
                    "owner_id": "a",
                    "annual_taxable_amount": "40000",
                    "annual_spendable_cash_amount": "40000",
                    "start_date": "2026-01-01",
                    "destination_account_id": "a-cash",
                    "self_employment_tax_base": {
                        "business_id": "fictional-business",
                        "net_business_profit": "40000",
                    },
                }
            ],
            "federal_tax_payment_account_id": "a-cash",
        },
        "options": {"persist_results": False},
    }


def test_regular_self_employment_flows_to_ordinary_tax_and_federal_settlement(
    client: TestClient, request_payload: dict[str, Any]
) -> None:
    response = client.post("/api/v1/runs", json=request_payload)
    assert response.status_code == 200, response.text
    result = response.json()
    [year] = result["annual_household"]
    # Net earnings 36,940 x 12.4% + 36,940 x 2.9%. The rate
    # components are 4,580.56 and 1,071.26, with a 2,825.91 adjustment.
    assert Decimal(year["federal_tax_liability_result"]["regular_self_employment_tax"]) == Decimal(
        "5651.82"
    )
    assert Decimal(year["federal_agi_result"]["federal_adjusted_gross_income"]) == Decimal(
        "37174.09"
    )
    assert Decimal(year["federal_tax_result"]["total_federal_tax"]) == Decimal("497.41")
    assert Decimal(year["federal_tax_payment"]) == Decimal("6149.23")
    assert Decimal(result["annual_accounts"][0]["ending_balance"]) == Decimal("34850.77")
    assert result["provenance"]["federal_self_employment_tax_dataset_status:2026"] == "enacted"
    assert year["federal_tax_liability_result"]["self_employment_tax_dataset_id"] == (
        "US-FED-SE-TAX-2026-v1"
    )


def test_business_requires_exact_year_for_rules_and_reports_it_in_preflight(
    client: TestClient, request_payload: dict[str, Any]
) -> None:
    request_payload["plan"]["end_date"] = "2027-12-31"
    response = client.post("/api/v1/plans/preflight", json={"projection": request_payload})
    assert response.status_code == 200, response.text
    rows = [
        row
        for row in response.json()["rule_coverage"]
        if row["rule_kind"] == "federal_self_employment_tax"
    ]
    assert [(row["year"], row["status"]) for row in rows] == [(2026, "pass"), (2027, "blocked")]
    response = client.post("/api/v1/runs", json=request_payload)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "missing_self_employment_rules"
    assert detail["year"] == 2027
    assert detail["source_ids"] == ["income:business"]


@pytest.mark.parametrize(
    ("restriction", "expected"),
    [
        ("state", "self_employment_state_tax_unsupported"),
        ("prepayment", "self_employment_prepayment_unsupported"),
        ("additional_medicare", "additional_medicare_projection_unsupported"),
    ],
)
def test_business_settlement_rejects_out_of_scope_liabilities(
    client: TestClient, request_payload: dict[str, Any], restriction: str, expected: str
) -> None:
    plan = request_payload["plan"]
    business = plan["income"][0]
    if restriction == "state":
        plan["state_residency"] = {"state_code": "MO", "status": "full_year_resident"}
    elif restriction == "prepayment":
        business["annual_federal_income_tax_withholding"] = "25"
    else:
        business["annual_taxable_amount"] = "300000"
        business["self_employment_tax_base"]["net_business_profit"] = "300000"
    response = client.post("/api/v1/runs", json=request_payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == expected


def test_business_source_ids_cannot_be_reused_by_a_wage_source(
    client: TestClient, request_payload: dict[str, Any]
) -> None:
    request_payload["plan"]["income"].append(
        {
            "id": "business",
            "income_type": "w2_wages",
            "owner_id": "a",
            "annual_taxable_amount": "1000",
            "annual_spendable_cash_amount": "950",
            "start_date": "2026-01-01",
            "destination_account_id": "a-cash",
            "w2_payroll_tax_bases": {"social_security_wages": "1000", "medicare_wages": "1000"},
        }
    )
    response = client.post("/api/v1/runs", json=request_payload)
    assert response.status_code == 422, response.text
    assert "unique income source IDs" in response.json()["detail"]["message"]
