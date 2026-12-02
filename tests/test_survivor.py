import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.config import Settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    return TestClient(create_app())


@pytest.fixture
def survivor_case() -> dict[str, Any]:
    cases = json.loads(
        (ROOT / "examples/synthetic_household_development_cases.json").read_text(encoding="utf-8")
    )["cases"]
    return next(case for case in cases if case["id"] == "spousal-and-survivor-transition")


@pytest.fixture
def payload(survivor_case: dict[str, Any]) -> dict[str, Any]:
    inputs = survivor_case["inputs"]
    combined = Decimal(inputs["owner_b_own_monthly_benefit"]) + Decimal(
        inputs["owner_b_confirmed_spousal_top_up"]
    )
    return {
        "plan": {
            "household_name": "Fictional survivor transition",
            "filing_status": "married_filing_jointly",
            "filing_status_by_year": inputs["filing_status_by_year"],
            "federal_filer_by_year": {"2027": "b"},
            "start_date": "2026-01-01",
            "end_date": "2027-12-31",
            "people": [
                {"id": "a", "name": "Fictional Owner A", "date_of_birth": "1954-01-01"},
                {"id": "b", "name": "Fictional Owner B", "date_of_birth": "1956-01-01"},
            ],
            "accounts": [
                {
                    "id": "a-cash",
                    "owner_id": "a",
                    "account_type": "cash",
                    "starting_balance": "10000",
                },
                {
                    "id": "b-cash",
                    "owner_id": "b",
                    "account_type": "cash",
                    "starting_balance": "10000",
                },
            ],
            "social_security": [
                {
                    "id": "a-retirement",
                    "owner_id": "a",
                    "benefit_subtype": "retirement",
                    "claim_date": "2026-01-01",
                    "last_entitlement_month": inputs["owner_a_final_confirmed_entitlement_month"],
                    "receipt_lag_months": inputs["receipt_lag_months"],
                    "monthly_benefit": "2000.00",
                    "destination_account_id": "a-cash",
                },
                {
                    "id": "b-spousal-total",
                    "owner_id": "b",
                    "benefit_subtype": "spousal",
                    "claim_date": "2026-01-01",
                    "last_entitlement_month": "2026-06-01",
                    "receipt_lag_months": inputs["receipt_lag_months"],
                    "monthly_benefit": str(combined),
                    "destination_account_id": "b-cash",
                },
                {
                    "id": "b-survivor-total",
                    "owner_id": "b",
                    "benefit_subtype": "survivor",
                    "claim_date": inputs["owner_b_survivor_entitlement_starts"],
                    "receipt_lag_months": inputs["receipt_lag_months"],
                    "monthly_benefit": inputs["owner_b_confirmed_survivor_total"],
                    "destination_account_id": "b-cash",
                },
            ],
            "federal_tax_payment_account_id": "b-cash",
            "income": [
                {
                    "id": "b-pension",
                    "owner_id": "b",
                    "income_type": "pension",
                    "annual_amount": "20000.00",
                    "start_date": "2027-01-01",
                    "destination_account_id": "b-cash",
                    "dated_receipts": [
                        {
                            "receipt_date": "2027-12-01",
                            "spendable_cash": "20000.00",
                            "taxable_amount": "20000.00",
                        }
                    ],
                }
            ],
            "transactions": [
                {
                    "id": "before-transition-spending",
                    "year": 2026,
                    "posting_date": "2026-06-01",
                    "transaction_type": "spending",
                    "source_account_id": "b-cash",
                    "amount": inputs["household_spending_before_transition"],
                },
                {
                    "id": "survivor-spending",
                    "year": 2026,
                    "posting_date": "2026-07-01",
                    "transaction_type": "spending",
                    "source_account_id": "b-cash",
                    "amount": inputs["survivor_spending_from_2026_07"],
                },
            ],
        },
        "options": {"transaction_timing": "dated", "persist_results": False},
    }


def test_supplied_survivor_benefit_replaces_spousal_cash_and_uses_annual_filing_status(
    client: TestClient, payload: dict[str, Any], survivor_case: dict[str, Any]
) -> None:
    expected = survivor_case["expected"]
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    receipts = [
        row for row in result["transactions"] if row["transaction_type"] == "social_security_income"
    ]
    assert (
        max(row["posting_date"] for row in receipts if row["destination_account_id"] == "a-cash")
        == expected["owner_a_final_receipt_month"]
    )
    for month, key in (("07", "owner_b_july_receipt"), ("08", "owner_b_august_receipt")):
        [owner_b_receipt] = [
            row
            for row in receipts
            if row["destination_account_id"] == "b-cash"
            and row["posting_date"] == f"2026-{month}-01"
        ]
        assert owner_b_receipt["amount"] == expected[key]
    [july_spending] = [
        row for row in result["transactions"] if row["transaction_id"] == "survivor-spending"
    ]
    assert july_spending["amount"] == expected["july_household_spending"]
    joint, single = result["annual_household"]
    assert joint["federal_agi_result"]["filing_status"] == "married_filing_jointly"
    assert joint["social_security_taxation"]["gross_social_security"] == "26800.00"
    assert single["federal_agi_result"]["filing_status"] == expected["2027_filing_status"]
    assert single["federal_tax_liability_result"]["filing_status"] == "single"
    assert single["social_security_taxation"]["gross_social_security"] == "21600.00"
    # 20,000 + half of 21,600 gives provisional income of 30,800.
    # Half the excess over 25,000 is 2,900. AGI minus 16,600 leaves 6,300.
    assert Decimal(single["social_security_taxation"]["taxable_social_security"]) == 2900
    assert Decimal(single["federal_tax_result"]["taxable_income"]) == 6300
    assert Decimal(single["federal_tax_payment"]) == 630
    [checking] = [
        row
        for row in result["annual_accounts"]
        if row["account_id"] == "b-cash" and row["year"] == 2027
    ]
    assert Decimal(checking["ending_balance"]) == 60970


def test_survivor_benefit_schedule_rejects_entitlement_overlap(
    client: TestClient, payload: dict[str, Any]
) -> None:
    payload["plan"]["social_security"][1]["last_entitlement_month"] = "2026-07-01"
    response = client.post("/api/v1/plans/validate", json=payload["plan"])
    assert response.status_code == 422, response.text
    assert "benefit periods for one owner overlap" in response.json()["detail"][0]["msg"]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("federal_filer_by_year", {}, "requires one identified federal filer"),
        ("federal_filer_by_year", {"2027": "unknown"}, "requires single status and a known person"),
        ("filing_status_by_year", {"2028": "single"}, "must be inside the projection"),
    ],
)
def test_filing_years_require_an_identified_filer_inside_the_horizon(
    client: TestClient, payload: dict[str, Any], field: str, value: object, message: str
) -> None:
    payload["plan"][field] = value
    response = client.post("/api/v1/plans/validate", json=payload["plan"])
    assert response.status_code == 422, response.text
    assert message in response.json()["detail"][0]["msg"]


def test_single_return_does_not_combine_another_persons_income(
    client: TestClient, payload: dict[str, Any]
) -> None:
    payload["plan"]["income"][0]["owner_id"] = "a"
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "multiple_federal_filers"
    assert detail["year"] == 2027
    assert detail["source_ids"] == ["income:b-pension:2027"]


def test_last_entitlement_month_can_pay_in_the_following_calendar_year(client: TestClient) -> None:
    request = {
        "claim_date": "2025-01-01",
        "monthly_benefit": "1000",
        "annual_cola": "0.10",
        "start_date": "2027-01-01",
        "end_date": "2027-02-28",
        "last_entitlement_month": "2026-12-01",
    }
    response = client.post("/api/v1/calculations/social-security/cash", json=request)
    assert response.status_code == 200, response.text
    [receipt] = response.json()
    assert receipt["entitlement_month"] == "2026-12-01"
    assert receipt["receipt_month"] == "2027-01-01"
    assert receipt["amount"] == "1100.00"
    request["last_entitlement_month"] = "2026-12-02"
    response = client.post("/api/v1/calculations/social-security/cash", json=request)
    assert response.status_code == 422, response.text
    assert "Last entitlement month must be a month start" in response.json()["detail"]["message"]
