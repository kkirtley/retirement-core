import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from retirement_core.application.services import ProjectionService
from retirement_core.domain.models import ProjectionRequest
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


@pytest.fixture
def payload() -> dict[str, Any]:
    return json.loads(Path("examples/dated_baseline.json").read_text(encoding="utf-8"))


@pytest.fixture
def service() -> ProjectionService:
    return ProjectionService(JsonRuleDatasetProvider(Path("data/rules")))


@pytest.mark.parametrize(
    ("scenario", "spending_date", "amount", "ending"),
    [
        ("baseline", "2026-03-01", "2000", "2600"),
        ("deferred-big-expense", "2026-08-01", "3500", "1100"),
        ("unfunded-early-expense", "2026-01-15", "2000", None),
    ],
)
def test_matched_dated_scenarios(payload, service, scenario, spending_date, amount, ending) -> None:
    payload["options"]["scenario_id"] = scenario
    payload["plan"]["transactions"][1].update(posting_date=spending_date, amount=amount)
    request = ProjectionRequest.model_validate(payload)
    if ending is None:
        with pytest.raises(ValueError, match="would make account cash negative"):
            service.run(request)
        return
    result = service.run(request)
    assert result.scenario_id == scenario
    assert result.annual_accounts[0].ending_balance == Decimal(ending)
    assert result.annual_household[0].cash_surplus == Decimal(ending) - 100
    assert [str(row.posting_date) for row in result.transactions] == sorted(
        str(row.posting_date) for row in result.transactions
    )
    if scenario == "deferred-big-expense":
        assert result.transactions[-3].transaction_id == "income:pension:2026:2"
        assert result.transactions[-2].transaction_id == "spring-spending"


def test_dated_income_does_not_accept_partial_receipt_coverage(payload, service) -> None:
    payload["plan"]["income"][0]["dated_receipts"].pop()
    with pytest.raises(ValueError, match="Dated receipts must reconcile"):
        service.run(ProjectionRequest.model_validate(payload))


def test_annual_mode_cannot_silently_ignore_dated_inputs(payload, service) -> None:
    payload["options"].pop("transaction_timing")
    with pytest.raises(ValueError, match="require transaction_timing=dated"):
        service.run(ProjectionRequest.model_validate(payload))


def test_debt_service_reduces_cash_once_and_rolls_principal_forward(payload, service) -> None:
    plan = payload["plan"]
    plan["end_date"] = "2027-12-31"
    plan["income"] = []
    plan["accounts"][0]["starting_balance"] = "2000"
    plan["debts"] = [{"id": "loan", "starting_principal": "1000"}]
    plan["transactions"] = [
        {
            "id": f"payment-{year}",
            "year": year,
            "posting_date": f"{year}-06-01",
            "transaction_type": "debt_payment",
            "amount": amount,
            "source_account_id": "cash",
            "debt_payment": {"debt_id": "loan", "principal": principal, "interest": interest},
        }
        for year, amount, principal, interest in [
            (2026, "450", "400", "50"),
            (2027, "630", "600", "30"),
        ]
    ]
    result = service.run(ProjectionRequest.model_validate(payload))
    first, second = result.annual_debts
    assert (first.principal_paid, first.interest_paid, first.ending_principal) == (400, 50, 600)
    assert (second.beginning_principal, second.cash_paid, second.ending_principal) == (600, 630, 0)
    assert second.source_posting_ids == ("payment-2027",)
    assert result.annual_accounts[-1].ending_balance == 920
    assert [row.spending for row in result.annual_household] == [450, 630]
    plan["transactions"][1]["debt_payment"].update(principal="601", interest="29")
    with pytest.raises(ValueError, match="remaining principal"):
        service.run(ProjectionRequest.model_validate(payload))


@pytest.mark.parametrize("enrollment", ["2026-08-15", "2026-01-01"])
def test_dated_medicare_charges_use_cash_when_due(payload, service, enrollment):
    payload["plan"]["medicare"] = {
        "premium_payment_account_id": "cash",
        "base_premium_mode": "included_in_spending",
        "people": [
            {
                "owner_id": "owner",
                "part_b_enrollment_date": enrollment,
                "part_d_enrollment_date": "2026-11-01",
                "part_d_plan_monthly_premium": "25",
            }
        ],
        "historical_tax_records": [
            {
                "tax_year": 2024,
                "filing_status": "married_filing_jointly",
                "federal_adjusted_gross_income": "300000",
            }
        ],
    }
    request = ProjectionRequest.model_validate(payload)
    if enrollment == "2026-01-01":
        with pytest.raises(ValueError, match=r"medicare:owner:part-b-irmaa:2026-01-01.*negative"):
            service.run(request)
        return
    result = service.run(request)
    charges = [entry for entry in result.transactions if entry.medicare_payment > 0]
    assert [str(entry.posting_date) for entry in charges] == [
        "2026-08-15",
        "2026-09-01",
        "2026-10-01",
        "2026-11-01",
        "2026-11-01",
        "2026-12-01",
        "2026-12-01",
    ]
    assert all(
        "base" not in entry.transaction_id and "plan" not in entry.transaction_id
        for entry in charges
    )
    assert result.annual_household[0].medicare_costs == Decimal("1089.50")
    assert result.annual_accounts[0].ending_balance == Decimal("1510.50")


def test_dated_social_security_and_medicare_require_gross_basis(payload, service) -> None:
    plan = payload["plan"]
    plan["medicare"] = {
        "premium_payment_account_id": "cash",
        "base_premium_mode": "modeled_separately",
        "people": [{"owner_id": "owner", "part_b_enrollment_date": "2026-12-01"}],
        "historical_tax_records": [
            {
                "tax_year": 2024,
                "filing_status": "married_filing_jointly",
                "federal_adjusted_gross_income": "0",
            }
        ],
    }
    benefit = {
        "id": "benefit",
        "owner_id": "owner",
        "claim_date": "2026-11-01",
        "monthly_benefit": "1000",
        "destination_account_id": "cash",
    }
    plan["social_security"] = [benefit]
    with pytest.raises(ValueError, match="Confirm benefit_basis=gross"):
        service.run(ProjectionRequest.model_validate(payload))
    benefit["benefit_basis"] = "net"
    with pytest.raises(ValueError, match="benefit_basis"):
        ProjectionRequest.model_validate(payload)
    benefit["benefit_basis"] = "gross"
    result = service.run(ProjectionRequest.model_validate(payload))
    last_receipt, premium = result.transactions[-2:]
    assert last_receipt.spendable_income == 1000
    assert premium.medicare_payment == Decimal("202.90")
    assert last_receipt.posting_date == premium.posting_date
    assert result.annual_accounts[0].ending_balance == Decimal("3397.10")


def test_medicare_supplied_bill_dates_move_cash_without_changing_cost(payload, service) -> None:
    medicare = {
        "premium_payment_account_id": "cash",
        "base_premium_mode": "modeled_separately",
        "people": [{"owner_id": "owner", "part_b_enrollment_date": "2026-11-15"}],
        "historical_tax_records": [
            {
                "tax_year": 2024,
                "filing_status": "married_filing_jointly",
                "federal_adjusted_gross_income": "0",
            }
        ],
    }
    payload["plan"]["medicare"] = medicare
    baseline = service.run(ProjectionRequest.model_validate(payload))
    dates = ["2026-11-20", "2026-12-20"]
    medicare["billing_dates_by_owner"] = {"owner": {"part_b_by_year": {"2026": dates}}}
    result = service.run(ProjectionRequest.model_validate(payload))
    assert [str(row.posting_date) for row in result.transactions if row.medicare_payment] == dates
    assert result.annual_household[0].medicare_costs == baseline.annual_household[0].medicare_costs
    assert result.annual_accounts[0].ending_balance == baseline.annual_accounts[0].ending_balance
    dates[1] = "2026-11-25"
    with pytest.raises(ValueError, match="each active month once"):
        service.run(ProjectionRequest.model_validate(payload))


def test_cutoff_rmd_posts_before_same_day_conversion(payload, service) -> None:
    plan = payload["plan"]
    plan["people"][0]["date_of_birth"] = "1950-01-01"
    for account_id, account_type, amount in (
        ("ira", "traditional_ira", "237000"),
        ("roth", "roth_ira", "0"),
    ):
        plan["accounts"].append(
            {
                "id": account_id,
                "owner_id": "owner",
                "account_type": account_type,
                "starting_balance": amount,
            }
        )
    plan["taxable_rmd_destination_account_by_owner"] = {"owner": "cash"}
    plan["taxable_rmd_source_policy"] = {"allocation_method": "proportional_to_account_rmd"}
    conversion = {
        "id": "convert",
        "year": 2026,
        "posting_date": "2026-06-01",
        "transaction_type": "roth_conversion",
        "amount": "1000",
        "source_account_id": "ira",
        "destination_account_id": "roth",
    }
    plan["transactions"].append(conversion)
    with pytest.raises(ValueError, match="cannot precede the modeled RMD"):
        service.run(ProjectionRequest.model_validate(payload))
    conversion["posting_date"] = "2026-12-31"
    result = service.run(ProjectionRequest.model_validate(payload))
    assert [row.transaction_type.value for row in result.transactions[-2:]] == [
        "rmd_distribution",
        "roth_conversion",
    ]
    assert all(str(row.posting_date) == "2026-12-31" for row in result.transactions[-2:])
    assert (
        next(row.ending_balance for row in result.annual_accounts if row.account_id == "ira")
        == 226000
    )


@pytest.mark.parametrize(
    ("transaction_type", "extra", "message"),
    [
        ("federal_tax_payment", {}, "Federal tax payment"),
        ("federal_tax_refund", {}, "Federal tax payment"),
        ("social_security_income", {}, "Social Security income"),
        ("rmd_distribution", {}, "RMD distribution"),
        ("missouri_tax_payment", {}, "Missouri tax payment"),
        ("missouri_tax_refund", {}, "Missouri tax payment"),
        ("medicare_payment", {}, "Medicare payment"),
        ("charitable_giving", {"charitable_method": "qcd"}, "QCD"),
    ],
)
def test_projection_rejects_manually_declared_generated_flows(
    payload, service, transaction_type, extra, message
) -> None:
    payload["plan"]["transactions"][0].update(transaction_type=transaction_type, **extra)
    request = ProjectionRequest.model_validate(payload)

    with pytest.raises(ValueError, match=f"{message}.*generated by the projection"):
        service.run(request)


@pytest.mark.parametrize("posting_date", [None, "2026-12-01"])
def test_dated_transaction_requires_a_posting_within_the_projection(payload, service, posting_date):
    payload["plan"]["end_date"] = "2026-11-30"
    payload["plan"]["transactions"][0]["posting_date"] = posting_date
    request = ProjectionRequest.model_validate(payload)

    with pytest.raises(ValueError, match="posting_date within the plan period"):
        service.run(request)


def test_dated_income_receipts_must_fall_within_the_projection(payload, service):
    payload["plan"]["income"][0]["dated_receipts"][-1]["receipt_date"] = "2027-01-01"
    request = ProjectionRequest.model_validate(payload)

    with pytest.raises(ValueError, match="dated income receipt must be within the plan period"):
        service.run(request)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"amount": "450.01"}, "must equal its principal plus interest"),
        ({"transaction_type": "spending"}, "only valid on a debt payment"),
        ({"posting_date": "2027-06-01"}, "posting_date must match its year"),
        (
            {"debt_payment": {"debt_id": "unknown", "principal": "400", "interest": "50"}},
            "must reference a known debt",
        ),
    ],
)
def test_plan_rejects_inconsistent_debt_posting(payload, change, message):
    payload["plan"]["debts"] = [{"id": "loan", "starting_principal": "1000"}]
    payload["plan"]["transactions"] = [
        {
            "id": "payment",
            "year": 2026,
            "posting_date": "2026-06-01",
            "transaction_type": "debt_payment",
            "amount": "450",
            "source_account_id": "cash",
            "debt_payment": {"debt_id": "loan", "principal": "400", "interest": "50"},
            **change,
        }
    ]

    with pytest.raises(ValueError, match=message):
        ProjectionRequest.model_validate(payload)


def test_debt_requires_dated_projection(payload, service):
    payload["plan"].update(
        debts=[{"id": "loan", "starting_principal": "1000"}], income=[], transactions=[]
    )
    payload["options"]["transaction_timing"] = "annual"
    request = ProjectionRequest.model_validate(payload)

    with pytest.raises(ValueError, match="Debt ledgers require dated"):
        service.run(request)


def test_plan_rejects_duplicate_debt_ids(payload):
    loan = {"id": "loan", "starting_principal": "1000"}
    payload["plan"]["debts"] = [loan, loan]

    with pytest.raises(ValueError, match="Debt IDs must be unique"):
        ProjectionRequest.model_validate(payload)
