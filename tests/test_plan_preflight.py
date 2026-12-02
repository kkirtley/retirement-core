import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.config import Settings

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def packet() -> dict[str, Any]:
    return {
        "projection": json.loads(
            (EXAMPLES / "synthetic_household_extended.json").read_text(encoding="utf-8")
        ),
        "evidence": json.loads(
            (EXAMPLES / "synthetic_household_preflight.json").read_text(encoding="utf-8")
        ),
    }


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    return TestClient(create_app())


def preflight(client: TestClient, packet: dict[str, Any]) -> dict[str, Any]:
    response = client.post("/api/v1/plans/preflight", json=packet)
    assert response.status_code == 200, response.text
    return response.json()


def test_preflight_accepts_synthetic_evidence_then_projection_reconciles(
    client: TestClient, packet: dict[str, Any]
) -> None:
    result = preflight(client, packet)
    assert result["ready"] is True
    assert result["checks"] == [
        {"area": "opening_actuals", "status": "pass", "code": "opening_reconciled"},
        {"area": "owner_account_mapping", "status": "pass", "code": "account_mapping_reconciled"},
        {"area": "payroll_cutover", "status": "pass", "code": "payroll_reconciled"},
        {"area": "debt", "status": "pass", "code": "debt_schedule_reconciled"},
    ]
    response = client.post("/api/v1/runs", json=packet["projection"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["annual_debts"][0]["ending_principal"] == "960.00"
    assert all(
        row["transaction_id"] != "synthetic-opening-payroll" for row in result["transactions"]
    )


@pytest.mark.parametrize(
    ("path", "value", "area", "code"),
    [
        (("opening_balances",), None, "opening_actuals", "opening_evidence_required"),
        (
            ("opening_balances", "as_of"),
            "2026-02-28",
            "opening_actuals",
            "opening_evidence_mismatch",
        ),
        (
            ("opening_balances", "balances", "a-checking"),
            "150.02",
            "opening_actuals",
            "opening_evidence_mismatch",
        ),
        (("account_mapping",), None, "owner_account_mapping", "account_mapping_required"),
        (
            ("account_mapping", "accounts", "a-ira", "owner_id"),
            "b",
            "owner_account_mapping",
            "account_mapping_mismatch",
        ),
        (
            ("account_mapping", "accounts", "a-ira", "account_type"),
            "roth_ira",
            "owner_account_mapping",
            "account_mapping_mismatch",
        ),
        (("payroll",), {}, "payroll_cutover", "payroll_evidence_mismatch"),
        (
            ("payroll", "synthetic-w2", "federal_withholding"),
            "4.00",
            "payroll_cutover",
            "payroll_tax_evidence_mismatch",
        ),
        (
            ("payroll", "synthetic-w2", "pre_start_cash"),
            "49.00",
            "payroll_cutover",
            "payroll_cash_evidence_mismatch",
        ),
        (
            ("payroll", "synthetic-w2", "posting_ids"),
            ["unknown-posting"],
            "payroll_cutover",
            "invalid_payroll_posting",
        ),
        (("debt",), None, "debt", "dated_debt_evidence_required"),
        (
            ("debt", "opening_principal", "synthetic-loan"),
            "999.99",
            "debt",
            "debt_opening_mismatch",
        ),
        (("debt", "payments"), {}, "debt", "debt_schedule_mismatch"),
        (
            ("debt", "payments", "synthetic-loan-payment", "posting_date"),
            "2026-03-02",
            "debt",
            "debt_schedule_mismatch",
        ),
        (
            ("debt", "payments", "synthetic-loan-payment", "interest"),
            "5.01",
            "debt",
            "debt_schedule_mismatch",
        ),
    ],
)
def test_evidence_mismatches_block_only_the_affected_check(
    client: TestClient,
    packet: dict[str, Any],
    path: tuple[str, ...],
    value: object,
    area: str,
    code: str,
) -> None:
    target = packet["evidence"]
    for name in path[:-1]:
        target = target[name]
    target[path[-1]] = value
    result = preflight(client, packet)
    assert result["ready"] is False
    assert [row for row in result["checks"] if row["status"] == "blocked"] == [
        {"area": area, "status": "blocked", "code": code}
    ]


def test_payroll_uses_both_opening_and_dated_totals(
    client: TestClient, packet: dict[str, Any]
) -> None:
    packet["projection"]["plan"]["income"][0]["dated_receipts"][0]["federal_withholding"] = "8"
    result = preflight(client, packet)
    assert result["ready"] is False
    assert {check["code"] for check in result["checks"]} >= {
        "opening_reconciled",
        "income_receipt_mismatch",
    }


def test_opening_replay_rejects_balances_outside_tolerance(
    client: TestClient, packet: dict[str, Any]
) -> None:
    packet["projection"]["plan"]["opening_history"]["prior_year_end_balances"]["a-checking"] = (
        "99.98"
    )
    result = preflight(client, packet)
    assert result["checks"][0]["code"] == "opening_balance_mismatch"


def test_debt_preflight_rejects_matched_overpayment(
    client: TestClient, packet: dict[str, Any]
) -> None:
    debt = packet["projection"]["plan"]["debts"][0]
    debt["starting_principal"] = "39.99"
    packet["evidence"]["debt"]["opening_principal"][debt["id"]] = "39.99"
    result = preflight(client, packet)
    assert result["checks"][-1]["code"] == "debt_overpayment"


def test_no_pre_start_payroll_or_debt_is_not_applicable(
    client: TestClient, packet: dict[str, Any]
) -> None:
    plan = packet["projection"]["plan"]
    plan["start_date"] = "2026-01-01"
    plan.pop("opening_history")
    plan["debts"] = []
    plan["transactions"].pop(0)
    packet["evidence"]["opening_balances"]["as_of"] = plan["start_date"]
    packet["evidence"]["payroll"] = {}
    packet["evidence"]["debt"] = None
    result = preflight(client, packet)
    assert result["ready"] is True
    assert [row["status"] for row in result["checks"]] == [
        "pass",
        "pass",
        "not_applicable",
        "not_applicable",
    ]


def test_preflight_rejects_duplicate_payroll_sources(
    client: TestClient, packet: dict[str, Any]
) -> None:
    incomes = packet["projection"]["plan"]["income"]
    incomes.append(incomes[0])
    result = preflight(client, packet)
    assert result["ready"] is False
    assert [row["code"] for row in result["checks"] if row["status"] == "blocked"] == [
        "duplicate_payroll_source"
    ]
