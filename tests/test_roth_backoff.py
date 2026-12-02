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
def payload() -> dict[str, Any]:
    cases = json.loads(
        (ROOT / "examples/synthetic_household_development_cases.json").read_text(encoding="utf-8")
    )["cases"]
    case = next(item for item in cases if item["id"] == "reserve-and-conversion-backoff")
    inputs = case["inputs"]
    # Before the conversion, this pension puts income exactly at the bundled
    # standard deduction. The later essential bill leaves 20,600 before tax.
    rule = json.loads((ROOT / "data/rules/federal_tax/US-FED/2026.json").read_text())
    pension = rule["values"]["filing_statuses"]["married_filing_jointly"]["standard_deduction"]
    later_spending = "32000.00"
    cash_start = str(
        Decimal(inputs["owner_cash_before_conversion_tax"])
        - Decimal(pension)
        + Decimal(later_spending)
    )
    return {
        "plan": {
            "household_name": "Fictional cash reserve",
            "filing_status": "married_filing_jointly",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "people": [
                {"id": "a", "name": "Fictional Owner A", "date_of_birth": "1980-01-01"},
                {"id": "b", "name": "Fictional Owner B", "date_of_birth": "1982-01-01"},
            ],
            "accounts": [
                {
                    "id": "a-cash",
                    "owner_id": "a",
                    "account_type": "cash",
                    "starting_balance": cash_start,
                },
                {
                    "id": "b-cash",
                    "owner_id": "b",
                    "account_type": "cash",
                    "starting_balance": inputs["other_owner_cash"],
                },
                {
                    "id": "a-ira",
                    "owner_id": "a",
                    "account_type": "traditional_ira",
                    "starting_balance": inputs["pretax_balance_after_rmd"],
                },
                {
                    "id": "a-roth",
                    "owner_id": "a",
                    "account_type": "roth_ira",
                    "starting_balance": "0",
                },
            ],
            "income": [
                {
                    "id": "test-pension",
                    "owner_id": "a",
                    "income_type": "pension",
                    "annual_amount": pension,
                    "start_date": "2026-01-01",
                    "destination_account_id": "a-cash",
                    "dated_receipts": [
                        {
                            "receipt_date": "2026-03-01",
                            "spendable_cash": pension,
                            "taxable_amount": pension,
                        }
                    ],
                }
            ],
            "federal_tax_payment_account_id": "a-cash",
            "transactions": [
                {
                    "id": "candidate-conversion",
                    "year": 2026,
                    "posting_date": "2026-06-01",
                    "transaction_type": "roth_conversion",
                    "source_account_id": "a-ira",
                    "destination_account_id": "a-roth",
                    "amount": inputs["requested_conversion"],
                },
                {
                    "id": "late-essential-bill",
                    "year": 2026,
                    "posting_date": "2026-12-01",
                    "transaction_type": "spending",
                    "source_account_id": "a-cash",
                    "amount": later_spending,
                },
            ],
            "roth_conversion_backoff": {
                "transaction_id": "candidate-conversion",
                "fallback_amounts": ["9000.00", "8000.00", "6000.10", "6000.00"],
                "owner_cash_reserves": {
                    "a": inputs["owner_minimum_cash_reserve"],
                    "b": "100000.00",
                },
                "federal_taxable_income_ceiling": inputs["tax_bracket_headroom"],
            },
        },
        "options": {"persist_results": False, "transaction_timing": "dated"},
    }


def test_conversion_uses_cash_after_later_spending_and_tax(
    client: TestClient, payload: dict[str, Any]
) -> None:
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    backoff = result["roth_conversion_backoff"]
    assert backoff["selected_amount"] == "6000.00"
    assert backoff["owner_year_end_cash"] == {"a": "20000.00", "b": "100000.00"}
    assert backoff["candidates"] == [
        {"amount": "12000.00", "outcome": "insufficient_account_balance"},
        {"amount": "9000.00", "outcome": "federal_taxable_income_ceiling"},
        {"amount": "8000.00", "outcome": "year_end_cash_reserve"},
        {"amount": "6000.10", "outcome": "year_end_cash_reserve"},
        {"amount": "6000.00", "outcome": "selected"},
    ]
    entries = {item["transaction_id"]: item for item in result["transactions"]}
    assert entries["federal-tax:2026"]["amount"] == "600.00"
    assert entries["candidate-conversion"]["amount"] == "6000.00"
    assert Decimal(entries["candidate-conversion"]["spendable_income"]) == 0
    assert [row["ending_balance"] for row in result["annual_accounts"]][2:] == [
        "3000.00",
        "6000.00",
    ]


def test_conversion_can_back_off_to_zero(client: TestClient, payload: dict[str, Any]) -> None:
    policy = payload["plan"]["roth_conversion_backoff"]
    policy["owner_cash_reserves"]["a"] = "20600.00"
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["roth_conversion_backoff"]["candidates"][-1] == {
        "amount": "0",
        "outcome": "selected",
    }
    assert all(row["transaction_type"] != "roth_conversion" for row in result["transactions"])


def test_owner_floor_blocks_even_without_elective_conversion(
    client: TestClient, payload: dict[str, Any]
) -> None:
    policy = payload["plan"]["roth_conversion_backoff"]
    policy["owner_cash_reserves"]["a"] = "20600.01"
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "owner_cash_reserve_unmet"
    assert detail["year"] == 2026
    assert detail["source_ids"] == ["person:a"]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("transaction_id", "unknown", "one declared Roth conversion"),
        ("fallback_amounts", ["12000.00"], "below the requested amount"),
        ("owner_cash_reserves", {"c": "1"}, "must each have a plan cash account"),
    ],
)
def test_conversion_policy_rejects_ambiguous_inputs(
    client: TestClient, payload: dict[str, Any], field: str, value: object, message: str
) -> None:
    payload["plan"]["roth_conversion_backoff"][field] = value
    response = client.post("/api/v1/plans/validate", json=payload["plan"])
    assert response.status_code == 422, response.text
    assert message in response.json()["detail"][0]["msg"]


def test_conversion_requires_complete_year_and_fully_taxable_input(
    client: TestClient, payload: dict[str, Any]
) -> None:
    plan = payload["plan"]
    plan["end_date"] = "2026-12-30"
    response = client.post("/api/v1/plans/validate", json=plan)
    assert response.status_code == 422, response.text
    assert "through the conversion year-end" in response.json()["detail"][0]["msg"]

    plan["end_date"] = "2026-12-31"
    plan["transactions"][0]["taxable_amount"] = "11000.00"
    response = client.post("/api/v1/plans/validate", json=plan)
    assert response.status_code == 422, response.text
    assert "fully taxable conversion" in response.json()["detail"][0]["msg"]


def test_reserve_evaluates_conversion_year_and_sums_cash_owned_by_each_person(
    client: TestClient, payload: dict[str, Any]
) -> None:
    plan = payload["plan"]
    plan["end_date"] = "2027-12-31"
    plan["income"][0]["end_date"] = "2026-12-31"
    checking = plan["accounts"][0]
    checking["starting_balance"] = str(Decimal(checking["starting_balance"]) - 100)
    plan["accounts"].append(
        {"id": "a-reserve", "owner_id": "a", "account_type": "cash", "starting_balance": "100.00"}
    )
    plan["transactions"].append(
        {
            "id": "2027-bill",
            "year": 2027,
            "posting_date": "2027-12-01",
            "transaction_type": "spending",
            "source_account_id": "a-cash",
            "amount": "500.00",
        }
    )
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["roth_conversion_backoff"]["owner_year_end_cash"]["a"] == "20000.00"
    assert result["roth_conversion_backoff"]["selected_amount"] == "6000.00"
    [checking_2027] = [
        row
        for row in result["annual_accounts"]
        if row["year"] == 2027 and row["account_id"] == "a-cash"
    ]
    assert checking_2027["ending_balance"] == "19400.00"
