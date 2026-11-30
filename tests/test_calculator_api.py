import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app

PREFIX = "/api/v1/calculations"
FILING = "married_filing_jointly"


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def test_growth_and_federal_tax(client: TestClient) -> None:
    growth = client.post(
        f"{PREFIX}/growth",
        json={"starting_balance": "1000", "annual_return": "-0.20", "growth_fraction": "0.5"},
    )
    assert growth.status_code == 200, growth.text
    assert growth.json() == {"growth": "-100.00", "ending_balance": "900.00"}
    tax = client.post(
        f"{PREFIX}/tax/federal-ordinary",
        json={"tax_year": 2027, "filing_status": FILING, "ordinary_income": "50000"},
    )
    assert tax.status_code == 200, tax.text
    assert tax.json()["calculation"]["total_federal_tax"] == "1680.00"


def test_rmd_and_qcd_compose_with_owner_coverage(client: TestClient) -> None:
    balances = {"ira-a": "237000", "ira-b": "474000"}
    request = {
        "tax_year": 2026,
        "owners": [{"owner_id": person, "date_of_birth": "1950-01-01"} for person in ("a", "b")],
        "accounts": [
            {
                "account_id": a,
                "owner_id": a[-1],
                "account_type": "traditional_ira",
                "prior_year_end_balance": b,
            }
            for a, b in balances.items()
        ],
    }
    rmd = client.post(f"{PREFIX}/rmd", json=request)
    assert rmd.status_code == 200, rmd.text
    assert rmd.json()["calculation"]["ira"]["household_rmd"] == "30000.00"
    qcd_request = {
        **request,
        "distribution_date": "2026-12-31",
        "available_balances": balances,
        "expected_rmd": rmd.json(),
        "policy": {
            "enabled": True,
            "annual_qcd_floor": "15000",
            "target_mode": "max_of_floor_and_household_rmd",
            "allocation_method": "owner_priority",
            "owner_priority": ["a", "b"],
            "cover_owner_rmd_first": True,
        },
    }
    qcd = client.post(f"{PREFIX}/qcd", json=qcd_request)
    assert qcd.status_code == 200, qcd.text
    assert [o["rmd_satisfied_by_qcd"] for o in qcd.json()["calculation"]["owners"]] == [
        "10000.00",
        "20000.00",
    ]
    qcd_request["expected_rmd"]["dataset_id"] = "different"
    assert client.post(f"{PREFIX}/qcd", json=qcd_request).status_code == 422


def test_ytd_rmd_audit_does_not_cross_owners_or_count_a_posting_twice(client: TestClient) -> None:
    request = {
        "tax_year": 2026,
        "projection_start": "2026-07-01",
        "owners": [{"owner_id": owner, "date_of_birth": "1950-01-01"} for owner in ("a", "b")],
        "accounts": [
            {
                "account_id": f"ira-{owner}",
                "owner_id": owner,
                "account_type": "traditional_ira",
                "prior_year_end_balance": "237000",
            }
            for owner in ("a", "b")
        ],
        "payments": [
            {
                "group_id": "ira:a",
                "owner_id": "a",
                "posting": {
                    "id": "paid",
                    "posting_date": "2026-05-01",
                    "amount": "12000",
                    "source_account_id": "ira-a",
                    "destination_account_id": "cash",
                },
            }
        ],
    }
    response = client.post(f"{PREFIX}/rmd/ytd", json=request)
    assert response.status_code == 200, response.text
    a, b = response.json()["calculation"]
    assert a["source_posting_ids"] == ["paid"]
    assert a["excess"] == "2000.00"
    assert b["remaining"] == "10000.00"
    payment = request["payments"][0]
    request["payments"].append(payment)
    assert client.post(f"{PREFIX}/rmd/ytd", json=request).status_code == 422
    request["payments"].pop()
    payment["owner_id"] = "b"
    assert client.post(f"{PREFIX}/rmd/ytd", json=request).status_code == 422


def test_qcd_limit_is_year_specific(client: TestClient) -> None:
    request = {
        "owners": [{"owner_id": "a", "date_of_birth": "1950-01-01"}],
        "accounts": [
            {
                "account_id": "ira",
                "owner_id": "a",
                "account_type": "traditional_ira",
                "prior_year_end_balance": "150000",
            }
        ],
        "available_balances": {"ira": "150000"},
        "policy": {"enabled": True, "target_mode": "fixed_floor", "annual_qcd_floor": "120000"},
    }
    current = client.post(
        f"{PREFIX}/qcd", json={**request, "tax_year": 2027, "distribution_date": "2027-12-31"}
    )
    assert current.status_code == 200, current.text
    assert current.json()["calculation"]["actual_qcd"] == "114000.00"
    future = client.post(
        f"{PREFIX}/qcd", json={**request, "tax_year": 2028, "distribution_date": "2028-12-31"}
    )
    assert future.status_code == 422
    assert future.json()["detail"]["year"] == 2028


def test_conversion_estimate_and_ownership(client: TestClient) -> None:
    request = {
        "tax_year": 2026,
        "filing_status": FILING,
        "ordinary_income": "0",
        "amount": "40000",
        "source": {
            "id": "traditional",
            "owner_id": "a",
            "account_type": "traditional_ira",
            "starting_balance": "50000",
        },
        "destination": {
            "id": "roth",
            "owner_id": "a",
            "account_type": "roth_ira",
            "starting_balance": "0",
        },
    }
    response = client.post(f"{PREFIX}/roth-conversion", json=request)
    assert response.status_code == 200, response.text
    assert response.json()["calculation"]["incremental_federal_ordinary_tax"] == "780.00"
    request["destination"]["owner_id"] = "b"
    assert client.post(f"{PREFIX}/roth-conversion", json=request).status_code == 422


def test_social_security_calendar_crosses_years_without_shifting_cola(client: TestClient) -> None:
    result = client.post(
        f"{PREFIX}/social-security/cash",
        json={
            "claim_date": "2026-12-01",
            "start_date": "2026-12-01",
            "end_date": "2027-02-28",
            "monthly_benefit": "100",
            "annual_cola": "0.10",
        },
    )
    assert result.status_code == 200, result.text
    assert [(x["receipt_month"], x["amount"]) for x in result.json()] == [
        ("2027-01-01", "100.00"),
        ("2027-02-01", "110.00"),
    ]
    tax = client.post(
        f"{PREFIX}/social-security/tax",
        json={
            "tax_year": 2026,
            "filing_status": FILING,
            "gross_social_security": "10000",
            "other_provisional_income": "0",
        },
    )
    assert tax.status_code == 200, tax.text
    assert tax.json()["calculation"]["taxable_social_security"] == "0.00"


def test_missouri_and_medicare_rules_have_independent_inputs(client: TestClient) -> None:
    tax = client.post(
        f"{PREFIX}/tax/missouri",
        json={
            "tax_year": 2026,
            "federal_income_tax": "0",
            "owners": [{"owner_id": i, "date_of_birth": "1950-01-01"} for i in ("a", "b")],
        },
    )
    assert tax.status_code == 200, tax.text
    assert tax.json()["dataset_status"] == "projected"
    medicare = client.post(
        f"{PREFIX}/medicare/irmaa",
        json={
            "premium_year": 2026,
            "period_end": "2026-09-30",
            "people": [{"owner_id": "a", "part_b_enrollment_date": "2026-07-01"}],
            "historical_tax_records": {
                "2024": {
                    "tax_year": 2024,
                    "filing_status": FILING,
                    "federal_adjusted_gross_income": "0",
                }
            },
        },
    )
    assert medicare.status_code == 200, medicare.text
    assert medicare.json()["calculation"]["people"][0]["part_b_months"] == 3


def test_runs_have_supported_and_blocked_examples(client: TestClient) -> None:
    def run_example(name: str):
        return client.post(
            "/api/v1/runs",
            content=Path(f"examples/{name}.json").read_text(),
            headers={"Content-Type": "application/json"},
        )

    baseline = run_example("baseline_plan")
    assert baseline.status_code == 200, baseline.text
    blocked = run_example("unsupported_tax_year")
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "missing_federal_rules"
    assert blocked.json()["detail"]["year"] == 2033
    assert blocked.json()["detail"]["source_ids"] == ["income:pension"]


def test_partial_window_does_not_book_income_after_end_date(client: TestClient) -> None:
    request = json.loads(Path("examples/baseline_plan.json").read_text(encoding="utf-8"))
    request["plan"]["end_date"] = "2026-03-31"
    request["plan"]["income"][0]["start_date"] = "2026-12-01"
    response = client.post("/api/v1/runs", json=request)
    assert response.status_code == 200, response.text
    year = response.json()["annual_household"][0]
    assert year["resolved_income"] == []
    assert year["cash_surplus"] == "0"
    request["plan"]["income"][0].pop("income_type")
    request["plan"]["income"][0]["start_date"] = "2026-01-01"
    failed = client.post("/api/v1/runs", json=request)
    assert failed.status_code == 422
    assert failed.json()["detail"]["code"] == "unclassified_taxable_income"


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"projection_start": "2027-07-01"}, "RMD distribution year"),
        ({"posting_date": "2026-07-01"}, "precede the projection start"),
        ({"posting_date": "2025-12-31"}, "precede the projection start"),
        ({"birth_date": "1960-01-01"}, "No current-year RMD is due"),
        ({"destination_account_id": None}, "supports cash distributions"),
        ({"destination_account_id": "another-ira"}, "supports cash distributions"),
    ],
)
def test_ytd_rmd_rejects_ineligible_historical_payments(client, override, message) -> None:
    request = {
        "tax_year": 2026,
        "projection_start": override.get("projection_start", "2026-07-01"),
        "owners": [{"owner_id": "a", "date_of_birth": override.get("birth_date", "1950-01-01")}],
        "accounts": [
            {
                "account_id": account,
                "owner_id": "a",
                "account_type": "traditional_ira",
                "prior_year_end_balance": "237000",
            }
            for account in ("ira", "another-ira")
        ],
        "payments": [
            {
                "group_id": "ira:a",
                "owner_id": "a",
                "posting": {
                    "id": "distribution",
                    "posting_date": override.get("posting_date", "2026-06-30"),
                    "amount": "1000",
                    "source_account_id": "ira",
                    "destination_account_id": override.get("destination_account_id", "cash"),
                },
            }
        ],
    }

    response = client.post(f"{PREFIX}/rmd/ytd", json=request)

    assert response.status_code == 422, response.text
    assert message in response.json()["detail"]["message"]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"distribution_date": "2025-12-31"}, "distribution date must match the tax year"),
        ({"available_balances": {}}, "current balance for each supplied account"),
        ({"owner_exclusion_reductions": {"unknown": "1"}}, "exclusion reduction owner is unknown"),
    ],
)
def test_qcd_rejects_inconsistent_execution_inputs(client, override, message) -> None:
    request = {
        "tax_year": 2026,
        "owners": [{"owner_id": "a", "date_of_birth": "1950-01-01"}],
        "accounts": [
            {
                "account_id": "ira",
                "owner_id": "a",
                "account_type": "traditional_ira",
                "prior_year_end_balance": "237000",
            }
        ],
        "distribution_date": "2026-12-31",
        "available_balances": {"ira": "237000"},
        "policy": {"enabled": True},
        **override,
    }

    response = client.post(f"{PREFIX}/qcd", json=request)

    assert response.status_code == 422, response.text
    assert message in response.json()["detail"][0]["msg"]


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("duplicate-owner", "owner IDs must be unique"),
        ("duplicate-account", "account IDs must be unique"),
        ("unknown-owner", "accounts must reference a supplied owner"),
    ],
)
def test_rmd_rejects_duplicate_ids_and_unknown_account_owner(client, case, message):
    owner = {"owner_id": "a", "date_of_birth": "1950-01-01"}
    account = {
        "account_id": "ira",
        "owner_id": "a",
        "account_type": "traditional_ira",
        "prior_year_end_balance": "237000",
    }
    request = {"tax_year": 2026, "owners": [owner], "accounts": [account]}
    if case == "duplicate-owner":
        request["owners"].append(owner)
    elif case == "duplicate-account":
        request["accounts"].append(account)
    else:
        account["owner_id"] = "unknown"

    response = client.post(f"{PREFIX}/rmd", json=request)

    assert response.status_code == 422, response.text
    assert message in response.json()["detail"][0]["msg"]


def test_calculator_reports_year_for_missing_rule_dataset(client):
    response = client.post(
        f"{PREFIX}/tax/federal-ordinary",
        json={"tax_year": 2028, "filing_status": FILING, "ordinary_income": "50000"},
    )

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "missing_rule_dataset"
    assert response.json()["detail"]["year"] == 2028


def test_plan_validation_reports_schema_version(client):
    request = json.loads(Path("examples/baseline_plan.json").read_text(encoding="utf-8"))

    response = client.post("/api/v1/plans/validate", json=request["plan"])

    assert response.status_code == 200, response.text
    assert response.json() == {
        "valid": True,
        "errors": [],
        "warnings": [],
        "schema_version": "1.0",
    }
