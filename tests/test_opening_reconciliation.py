from decimal import Decimal
from pathlib import Path

import pytest

from retirement_core.application.services import ProjectionService
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ProjectionRequest
from retirement_core.engine.projection import run_projection
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


def _payload():
    return {
        "plan": {
            "household_name": "Synthetic opening reconciliation",
            "filing_status": "married_filing_jointly",
            "start_date": "2026-03-01",
            "end_date": "2026-12-31",
            "people": [],
            "accounts": [
                {"id": "cash", "owner_id": "a", "account_type": "cash", "starting_balance": "120"},
                {
                    "id": "reserve",
                    "owner_id": "a",
                    "account_type": "cash",
                    "starting_balance": "30",
                },
            ],
            "opening_history": {
                "source_id": "synthetic-statement",
                "prior_year_end_balances": {"cash": "100", "reserve": "0"},
                "postings": [
                    {
                        "id": "transfer",
                        "posting_date": "2026-02-15",
                        "amount": "30",
                        "source_account_id": "cash",
                        "destination_account_id": "reserve",
                    },
                    {
                        "id": "deposit",
                        "posting_date": "2026-01-15",
                        "amount": "50",
                        "destination_account_id": "cash",
                    },
                ],
            },
            "transactions": [
                {
                    "id": "spend",
                    "year": 2026,
                    "posting_date": "2026-03-01",
                    "transaction_type": "spending",
                    "amount": "25",
                    "source_account_id": "cash",
                }
            ],
        },
        "options": {"transaction_timing": "dated", "persist_results": False},
    }


def test_opening_history_replays_both_sides_and_does_not_post_twice():
    result = run_projection(ProjectionRequest.model_validate(_payload()))
    audit = result.opening_reconciliation
    assert audit is not None
    assert [item.id for item in audit.postings] == ["deposit", "transfer"]
    assert [item.net_activity for item in audit.accounts] == [Decimal("20"), Decimal("30")]
    assert [item.ending_balance for item in result.annual_accounts] == [
        Decimal("95"),
        Decimal("30"),
    ]
    assert [item.transaction_id for item in result.transactions] == ["spend"]


@pytest.mark.parametrize(("opening", "passes"), [("120.01", True), ("120.02", False)])
def test_opening_cent_tolerance(opening, passes):
    payload = _payload()
    payload["plan"]["accounts"][0]["starting_balance"] = opening
    request = ProjectionRequest.model_validate(payload)
    if passes:
        assert run_projection(request).opening_reconciliation.accounts[0].difference == Decimal(
            "0.01"
        )
    else:
        with pytest.raises(CalculationInputError, match="Opening balance does not reconcile"):
            run_projection(request)


def test_partial_ira_rmd_uses_prior_balance_and_does_not_repost_history():
    payload = _payload()
    plan = payload["plan"]
    plan["people"] = [{"id": "a", "name": "Example", "date_of_birth": "1950-01-01"}]
    plan["accounts"][0]["starting_balance"] = "4120"
    plan["accounts"].append(
        {
            "id": "ira",
            "owner_id": "a",
            "account_type": "traditional_ira",
            "starting_balance": "233000",
        }
    )
    plan["giving_policy"] = {"qcd_policy": {"enabled": False}}
    plan["taxable_rmd_destination_account_by_owner"] = {"a": "cash"}
    plan["taxable_rmd_source_policy"] = {"allocation_method": "proportional_to_account_rmd"}
    history = plan["opening_history"]
    history["prior_year_end_balances"]["ira"] = "237000"
    history["postings"].append(
        {
            "id": "prior-rmd",
            "posting_date": "2026-02-20",
            "amount": "4000",
            "source_account_id": "ira",
            "destination_account_id": "cash",
        }
    )
    history["fully_taxable_ira_rmd_posting_ids"] = ["prior-rmd"]
    service = ProjectionService(JsonRuleDatasetProvider(Path("data/rules")))
    result = service.run(ProjectionRequest.model_validate(payload))
    row = result.annual_household[0]
    assert row.rmd_qcd_result.gross_rmd == 10000
    assert row.rmd_qcd_result.obligation_groups[0].ytd_paid == 4000
    assert row.federal_agi_result.taxable_rmd_distributions == 10000
    assert row.cash_withdrawals == 6000
    assert all(item.transaction_id != "prior-rmd" for item in result.transactions)
    assert result.annual_accounts[0].ending_balance == 10095


def test_start_date_posting_belongs_to_projection_not_opening_history():
    payload = _payload()
    payload["plan"]["opening_history"]["postings"][0]["posting_date"] = "2026-03-01"
    with pytest.raises(CalculationInputError, match="before its start date"):
        run_projection(ProjectionRequest.model_validate(payload))


@pytest.mark.parametrize("prior_withholding", ["1000", "999.99"])
def test_opening_tax_records_cover_liability_without_reposting_cash(prior_withholding):
    payload = _payload()
    plan = payload["plan"]
    plan["federal_tax_payment_account_id"] = "cash"
    plan["income"] = [
        {
            "id": "pension",
            "income_type": "pension",
            "owner_id": "a",
            "start_date": "2026-01-01",
            "destination_account_id": "cash",
            "annual_amount": "50000",
            "annual_overrides": {
                "2026": {
                    "taxable_amount": "50000",
                    "spendable_cash_amount": "25000",
                    "federal_income_tax_withholding": "1200",
                }
            },
            "dated_receipts": [
                {
                    "receipt_date": "2026-04-01",
                    "spendable_cash": "25000",
                    "taxable_amount": "30000",
                    "federal_withholding": "200",
                }
            ],
        }
    ]
    plan["opening_history"]["income_tax_by_source"] = {
        "pension": {
            "source_id": "synthetic-tax-statement",
            "taxable_amount": "20000",
            "federal_withholding": prior_withholding,
        }
    }
    service = ProjectionService(JsonRuleDatasetProvider(Path("data/rules")))
    request = ProjectionRequest.model_validate(payload)
    if prior_withholding != "1000":
        with pytest.raises(CalculationInputError, match="Dated receipts must reconcile"):
            service.run(request)
        return
    result = service.run(request)
    row = result.annual_household[0]
    assert row.federal_tax_result.gross_income == 50000
    assert row.total_federal_liability == 1780
    assert row.federal_withholding == 1200
    assert row.federal_tax_payment == 580
    assert row.gross_income == 25000
    assert result.annual_accounts[0].ending_balance == 24515


@pytest.mark.parametrize(
    ("change", "code", "source_ids"),
    [
        ({"prior_year_end_balances": {"cash": "100"}}, "opening_account_mismatch", ()),
        (
            {
                "postings": [
                    {
                        "id": "unknown-destination",
                        "posting_date": "2026-02-01",
                        "destination_account_id": "unknown",
                        "amount": "50",
                    }
                ]
            },
            "unknown_opening_account",
            ("unknown-destination",),
        ),
        (
            {
                "postings": [
                    {
                        "id": "duplicate",
                        "posting_date": f"2026-02-{day:02d}",
                        "destination_account_id": "cash",
                        "amount": "25",
                    }
                    for day in (1, 2)
                ]
            },
            "duplicate_opening_posting",
            (),
        ),
    ],
)
def test_opening_audit_rejects_unmapped_or_repeated_activity(change, code, source_ids):
    payload = _payload()
    payload["plan"]["opening_history"].update(change)
    request = ProjectionRequest.model_validate(payload)

    with pytest.raises(CalculationInputError) as error:
        run_projection(request)

    assert error.value.code == code
    assert error.value.source_ids == source_ids


def test_opening_posting_rejects_transfer_to_same_account():
    payload = _payload()
    posting = payload["plan"]["opening_history"]["postings"][0]
    posting["destination_account_id"] = posting["source_account_id"]

    with pytest.raises(ValueError, match="at least one account and distinct sides"):
        ProjectionRequest.model_validate(payload)
