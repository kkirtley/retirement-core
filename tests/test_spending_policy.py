import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.config import Settings

CASES = Path(__file__).resolve().parents[1] / "examples/synthetic_household_development_cases.json"


def _spending_input(transaction_id: str, amount: str, posting_date: str) -> dict[str, str | int]:
    return {
        "id": transaction_id,
        "year": int(posting_date[:4]),
        "posting_date": posting_date,
        "transaction_type": "spending",
        "source_account_id": "a-checking",
        "amount": amount,
    }


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    return TestClient(create_app())


@pytest.fixture
def spending_case() -> dict[str, Any]:
    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    return next(case for case in cases if case["id"] == "adaptive-spending")


@pytest.fixture
def payload(spending_case: dict[str, Any]) -> dict[str, Any]:
    inputs = spending_case["inputs"]
    return {
        "plan": {
            "household_name": "Fictional spending policy",
            "filing_status": "married_filing_jointly",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "people": [{"id": "a", "name": "Fictional Owner A", "date_of_birth": "1980-01-01"}],
            "accounts": [
                {
                    "id": "a-checking",
                    "owner_id": "a",
                    "account_type": "cash",
                    "starting_balance": "7000.00",
                }
            ],
            "transactions": [
                _spending_input("essential", inputs["monthly_essential"], "2026-01-15"),
                _spending_input("discretionary", inputs["monthly_discretionary"], "2026-01-15"),
            ],
            "adaptive_spending": {
                "discretionary_transaction_ids": ["discretionary"],
                "observed_annual_returns": {"2025": inputs["observed_returns"][0]},
                "reduce_at_or_below": inputs["prior_year_return_trigger_at_or_below"],
                "reduction_rate": inputs["discretionary_reduction_rate"],
            },
        },
        "options": {"persist_results": False, "transaction_timing": "dated"},
    }


@pytest.mark.parametrize(
    ("return_index", "trigger_met", "expected_key"),
    [
        (0, True, "monthly_spending_at_trigger"),
        (1, False, "monthly_spending_above_trigger"),
    ],
)
def test_synthetic_spending_trigger_is_inclusive_and_keeps_essential_amounts(
    client: TestClient,
    payload: dict[str, Any],
    spending_case: dict[str, Any],
    return_index: int,
    trigger_met: bool,
    expected_key: str,
) -> None:
    observed = spending_case["inputs"]["observed_returns"][return_index]
    expected = spending_case["expected"]
    payload["plan"]["adaptive_spending"]["observed_annual_returns"]["2025"] = observed
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    [year] = result["annual_household"]
    assert Decimal(year["spending"]) == Decimal(expected[expected_key])
    assert Decimal(year["cash_surplus"]) == -Decimal(expected[expected_key])
    decision = year["adaptive_spending"]
    assert decision["observed_return_year"] == 2025
    assert decision["observed_return"] == observed
    assert decision["trigger_met"] is trigger_met
    [essential, discretionary] = result["transactions"]
    assert essential["amount"] == expected["essential_spending_in_both_cases"]
    assert discretionary["posting_date"] == "2026-01-15"
    if trigger_met:
        assert decision["adjustments"] == [
            {
                "transaction_id": "discretionary",
                "original_amount": "1000.00",
                "applied_amount": "800.00",
            }
        ]
    else:
        assert decision["adjustments"] == []


def test_spending_policy_restores_full_amount_when_next_year_return_is_above_threshold(
    client: TestClient, payload: dict[str, Any]
) -> None:
    plan = payload["plan"]
    plan["end_date"] = "2027-12-31"
    plan["transactions"].extend(
        (
            _spending_input("essential-2027", "2000.00", "2027-01-15"),
            _spending_input("discretionary-2027", "1000.00", "2027-01-15"),
        )
    )
    policy = plan["adaptive_spending"]
    policy["discretionary_transaction_ids"].append("discretionary-2027")
    policy["observed_annual_returns"]["2026"] = "0.10"
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert [row["spending"] for row in result["annual_household"]] == ["2800.00", "3000.00"]
    assert result["annual_accounts"][-1]["ending_balance"] == "1200.00"


def test_spending_policy_requires_prior_return_and_a_declared_spending_id(
    client: TestClient, payload: dict[str, Any]
) -> None:
    plan = payload["plan"]
    policy = plan["adaptive_spending"]
    policy["observed_annual_returns"] = {}
    response = client.post("/api/v1/plans/validate", json=plan)
    assert response.status_code == 422, response.text
    assert "observed prior-year return" in response.json()["detail"][0]["msg"]

    policy["observed_annual_returns"] = {"2025": "-0.10"}
    plan["transactions"][1]["transaction_type"] = "charitable_giving"
    response = client.post("/api/v1/plans/validate", json=plan)
    assert response.status_code == 422, response.text
    assert "unique IDs of declared spending transactions" in response.json()["detail"][0]["msg"]


def test_spending_policy_cannot_silently_reduce_essentials_to_cover_cash_shortage(
    client: TestClient, payload: dict[str, Any]
) -> None:
    payload["plan"]["accounts"][0]["starting_balance"] = "1999.99"
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "unsupported_calculation_input"
    assert "essential" in detail["message"]
