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
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/synthetic_household_cutover.json"
EXPECTED = ROOT / "tests/fixtures/synthetic_household_cutover_expected.json"
API = "/api/v1"


@pytest.fixture
def scenario() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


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


def test_synthetic_household_validates_and_runs(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    assert scenario["options"]["persist_results"] is False

    validation = client.post(f"{API}/plans/validate", json=scenario["plan"])
    assert validation.status_code == 200, validation.text
    assert validation.json()["valid"] is True

    response = client.post(f"{API}/runs", json=scenario)
    assert response.status_code == 200, response.text
    result = response.json()

    opening = result["opening_reconciliation"]
    assert [posting["id"] for posting in opening["postings"]] == ["synthetic-opening-payroll"]
    assert_amounts(
        {row["account_id"]: row["replayed_balance"] for row in opening["accounts"]},
        expected["opening_balances"],
    )
    assert all(Decimal(row["difference"]) == 0 for row in opening["accounts"])
    accounts = result["annual_accounts"]
    assert {row["account_id"] for row in accounts} == expected["ending_balances"].keys()
    assert_amounts(
        {row["account_id"]: row["ending_balance"] for row in accounts},
        expected["ending_balances"],
    )

    [household] = result["annual_household"]
    assert_amounts(household, expected["household"])
    assert Decimal(household["federal_tax_result"]["gross_income"]) == Decimal(
        expected["taxable_wages"]
    )

    [debt] = result["annual_debts"]
    assert_amounts(debt, expected["debt"])
    assert debt["source_posting_ids"] == ["synthetic-loan-payment"]
    ledger = result["transactions"]
    assert all(entry["transaction_id"] != "synthetic-opening-payroll" for entry in ledger)
    [payroll] = [entry for entry in ledger if entry["transaction_type"] == "income"]
    assert payroll["posting_date"] == scenario["plan"]["start_date"]
    assert payroll["destination_account_id"] == "a-checking"
    assert Decimal(payroll["amount"]) == Decimal(expected["household"]["gross_income"])


def test_synthetic_household_rejects_unknown_opening_account(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    scenario["plan"]["opening_history"]["postings"][0]["destination_account_id"] = (
        "unknown-opening-account"
    )

    response = client.post(f"{API}/runs", json=scenario)

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "unknown_opening_account"


def test_synthetic_household_rejects_payroll_before_cutover(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    scenario["plan"]["income"][0]["dated_receipts"][0]["receipt_date"] = "2026-02-28"

    response = client.post(f"{API}/runs", json=scenario)

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "unsupported_calculation_input"
    assert detail["message"] == "Each dated income receipt must be within the plan period"


def test_synthetic_household_rejects_unlinked_opening_payroll(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    history = scenario["plan"]["opening_history"]["income_tax_by_source"]
    history["unlinked-payroll"] = history.pop("synthetic-w2")

    response = client.post(f"{API}/runs", json=scenario)

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "unsupported_opening_income_tax_source",
        "message": (
            "Opening tax records require continuing income and an explicit full-year override"
        ),
        "year": 2026,
        "source_ids": ["unlinked-payroll"],
    }


def test_synthetic_household_rejects_payroll_after_income_ends(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    income = scenario["plan"]["income"][0]
    income["end_date"] = "2026-03-01"
    income["dated_receipts"][0]["receipt_date"] = "2026-03-02"

    response = client.post(f"{API}/runs", json=scenario)

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "unsupported_calculation_input",
        "message": "Dated receipt for income synthetic-w2 is outside its active period",
        "year": None,
        "source_ids": [],
    }


def test_synthetic_household_rejects_duplicate_person_ids(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    plan = scenario["plan"]
    plan["people"].append(plan["people"][0].copy())

    validation = client.post(f"{API}/plans/validate", json=plan)
    run = client.post(f"{API}/runs", json=scenario)

    for response, location in ((validation, ["body"]), (run, ["body", "plan"])):
        assert response.status_code == 422, response.text
        [error] = response.json()["detail"]
        assert error["loc"] == location
        assert error["type"] == "value_error"
        assert error["msg"].endswith("Person IDs must be unique")


def test_synthetic_household_rejects_duplicate_account_ids(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    accounts = scenario["plan"]["accounts"]
    accounts.append(accounts[1].copy())

    response = client.post(f"{API}/runs", json=scenario)

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "unsupported_calculation_input",
        "message": "Account IDs must be unique",
        "year": None,
        "source_ids": [],
    }


def test_synthetic_household_rejects_payment_after_payoff(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    plan = scenario["plan"]
    plan["debts"][0]["starting_principal"] = "40.00"

    payoff = client.post(f"{API}/runs", json=scenario)
    assert payoff.status_code == 200, payoff.text
    [debt] = payoff.json()["annual_debts"]
    assert Decimal(debt["ending_principal"]) == 0

    [payment] = plan["transactions"]
    plan["transactions"].append(
        payment
        | {
            "id": "payment-after-payoff",
            "posting_date": "2026-03-02",
            "amount": "5.00",
            "debt_payment": payment["debt_payment"] | {"principal": "0.00"},
        }
    )

    response = client.post(f"{API}/runs", json=scenario)

    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "debt_overpayment",
        "message": "Debt payment exceeds remaining principal or follows payoff",
        "year": 2026,
        "source_ids": ["payment-after-payoff"],
    }


def test_synthetic_household_reports_invalid_debt_allocation_at_intake(
    client: TestClient, scenario: dict[str, Any]
) -> None:
    plan = scenario["plan"]
    plan["transactions"][0]["debt_payment"]["interest"] = "4.00"

    response = client.post(f"{API}/plans/validate", json=plan)

    assert response.status_code == 422, response.text
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", "transactions", 0]
    assert error["type"] == "value_error"
    assert error["msg"].endswith(
        "Debt payment must equal its principal plus interest and be positive"
    )


@pytest.fixture
def year_end_payment(scenario: dict[str, Any]) -> dict[str, Any]:
    plan = scenario["plan"]
    checking = next(account for account in plan["accounts"] if account["id"] == "a-checking")
    plan.pop("opening_history")
    plan.update(
        start_date="2026-01-01",
        end_date="2027-12-31",
        income=[],
        accounts=[checking | {"starting_balance": "2000.00", "annual_return": "0"}],
        debts=[{"id": "synthetic-loan", "starting_principal": "1000.00"}],
        transactions=[
            {
                "id": "year-end-loan-payment",
                "year": 2026,
                "posting_date": "2026-12-31",
                "transaction_type": "debt_payment",
                "source_account_id": "a-checking",
                "amount": "450.00",
                "debt_payment": {
                    "debt_id": "synthetic-loan",
                    "principal": "400.00",
                    "interest": "50.00",
                },
            }
        ],
    )
    return scenario


@pytest.mark.parametrize(
    ("posting_date", "payment_year", "expected"),
    [
        pytest.param(
            "2026-12-31",
            2026,
            ((2000, 1550, 1000, 600, 450), (1550, 1550, 600, 600, 0)),
            id="december-31",
        ),
        pytest.param(
            "2027-01-01",
            2027,
            ((2000, 2000, 1000, 1000, 0), (2000, 1550, 1000, 600, 450)),
            id="january-1",
        ),
    ],
)
def test_synthetic_debt_payment_posts_in_its_calendar_year(
    client: TestClient,
    year_end_payment: dict[str, Any],
    posting_date: str,
    payment_year: int,
    expected: tuple[tuple[int, ...], ...],
) -> None:
    payment = year_end_payment["plan"]["transactions"][0]
    payment.update(posting_date=posting_date, year=payment_year)

    response = client.post(f"{API}/runs", json=year_end_payment)

    assert response.status_code == 200, response.text
    result = response.json()
    statements = zip(
        result["annual_accounts"],
        result["annual_debts"],
        result["annual_household"],
        strict=True,
    )
    balances = []
    for year, (account, debt, household) in enumerate(statements, start=2026):
        assert account["year"] == debt["year"] == household["year"] == year
        amounts = (
            account["beginning_balance"],
            account["ending_balance"],
            debt["beginning_principal"],
            debt["ending_principal"],
            household["spending"],
        )
        balances.append(tuple(map(Decimal, amounts)))
        expected_posting_ids = [payment["id"]] if year == payment_year else []
        assert debt["source_posting_ids"] == expected_posting_ids
    assert tuple(balances) == expected

    [entry] = result["transactions"]
    assert entry["transaction_id"] == payment["id"]
    assert entry["posting_date"] == posting_date
    assert entry["year"] == payment_year
    assert entry["source_account_id"] == "a-checking"
    assert entry["transaction_type"] == "debt_payment"
    assert Decimal(entry["amount"]) == Decimal("450.00")
    assert_amounts(entry["debt_payment"], {"principal": "400.00", "interest": "50.00"})


def test_synthetic_debt_payment_rejects_stale_transaction_year(
    client: TestClient, year_end_payment: dict[str, Any]
) -> None:
    year_end_payment["plan"]["transactions"][0]["posting_date"] = "2027-01-01"

    response = client.post(f"{API}/runs", json=year_end_payment)

    assert response.status_code == 422, response.text
    [error] = response.json()["detail"]
    assert error["loc"] == ["body", "plan", "transactions", 0]
    assert error["type"] == "value_error"
    assert error["msg"].endswith("Transaction posting_date must match its year")
