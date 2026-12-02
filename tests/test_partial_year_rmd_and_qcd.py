import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from retirement_core.application.services import ProjectionService
from retirement_core.domain.enums import FederalAgiComponentType, TransactionType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ProjectionRequest
from retirement_core.engine.projection import run_projection
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider
from retirement_core.rules.models import FederalTaxRules
from retirement_core.rules.rmd_qcd import RmdQcdRules

ROOT = Path(__file__).resolve().parents[1]
PROVIDER = JsonRuleDatasetProvider(ROOT / "data/rules")


@pytest.fixture(scope="module")
def catalog_case():
    catalog = json.loads(
        (ROOT / "examples/synthetic_household_development_cases.json").read_text(encoding="utf-8")
    )
    return next(row for row in catalog["cases"] if row["id"] == "partial-year-rmd-and-qcd")


@pytest.fixture
def payload(catalog_case):
    case = catalog_case["inputs"]
    owner = case["owner_id"]
    year = case["tax_year"]
    payment = case["ira_payment"]
    gift = case["ira_qcd"]
    assert gift["qualified"]
    assert Decimal(case["workplace_ytd_distributions"]) == 0
    return {
        "plan": {
            "household_name": "Synthetic partial-year IRA, QCD and 401(k)",
            "filing_status": "married_filing_jointly",
            "start_date": case["projection_start"],
            "end_date": f"{year}-12-31",
            "people": [
                {
                    "id": owner,
                    "name": "Synthetic owner",
                    "date_of_birth": case["owner_date_of_birth"],
                }
            ],
            "accounts": [
                {
                    "id": "cash",
                    "owner_id": owner,
                    "account_type": "cash",
                    "starting_balance": payment["net_cash"],
                },
                {
                    "id": "ira",
                    "owner_id": owner,
                    "account_type": "traditional_ira",
                    "starting_balance": Decimal(case["ira_prior_year_end"])
                    - Decimal(payment["gross_taxable"])
                    - Decimal(gift["amount"]),
                },
                {
                    "id": "workplace",
                    "owner_id": owner,
                    "account_type": "traditional_401k",
                    "starting_balance": case["traditional_401k_prior_year_end"],
                    "workplace_plan_rmd": {
                        "employer_status": case["workplace_status"],
                        "rmd_timing_rule": "standard_statutory_age",
                        "taxable_rmd_destination_account_id": "cash",
                    },
                },
            ],
            "opening_history": {
                "source_id": "synthetic-statements",
                "prior_year_end_balances": {
                    "cash": "0.00",
                    "ira": case["ira_prior_year_end"],
                    "workplace": case["traditional_401k_prior_year_end"],
                },
                "postings": [
                    {
                        "id": "ira-net",
                        "posting_date": payment["date"],
                        "amount": payment["net_cash"],
                        "source_account_id": "ira",
                        "destination_account_id": "cash",
                    },
                    {
                        "id": "ira-withholding",
                        "posting_date": payment["date"],
                        "amount": payment["federal_withholding"],
                        "source_account_id": "ira",
                    },
                    {
                        "id": "ira-gift",
                        "posting_date": gift["date"],
                        "amount": gift["amount"],
                        "source_account_id": "ira",
                    },
                ],
                "ira_activity": {
                    "rmd_distributions": [
                        {
                            "owner_id": owner,
                            "cash_posting_id": "ira-net",
                            "gross_taxable": payment["gross_taxable"],
                            "federal_withholding_posting_id": "ira-withholding",
                        }
                    ],
                    "qualified_charitable_distributions": [
                        {"owner_id": owner, "posting_id": "ira-gift"}
                    ],
                },
            },
            "rmd_qcd_payment_dates_by_year": {year: case["residual_payment_date"]},
            "taxable_rmd_destination_account_by_owner": {owner: "cash"},
            "taxable_rmd_source_policy": {"allocation_method": "proportional_to_account_rmd"},
            "federal_tax_payment_account_id": "cash",
        },
        "options": {"transaction_timing": "dated", "persist_results": False},
    }


def _run(payload):
    return ProjectionService(PROVIDER).run(ProjectionRequest.model_validate(payload))


def test_catalog_case_reconciles_opening_rmd_qcd_and_tax(payload, catalog_case):
    result = _run(payload)
    audit = result.opening_reconciliation
    assert audit is not None
    assert {row.account_id: row.replayed_balance for row in audit.accounts} == {
        "cash": Decimal("270"),
        "ira": Decimal("25000"),
        "workplace": Decimal("25500"),
    }
    assert all(row.difference == 0 for row in audit.accounts)
    assert audit.ira_activity is not None
    [record] = audit.ira_activity.rmd_distributions
    assert record.gross_taxable == Decimal("300")
    assert record.federal_withholding_posting_id == "ira-withholding"
    assert [(row.id, row.posting_date, row.amount) for row in audit.postings] == [
        ("ira-net", date(2026, 5, 15), Decimal("270")),
        ("ira-withholding", date(2026, 5, 15), Decimal("30")),
        ("ira-gift", date(2026, 5, 20), Decimal("200")),
    ]

    [household] = result.annual_household
    rmd = household.rmd_qcd_result
    assert rmd
    assert rmd.rule_dataset_id == "US-FED-RMD-QCD-2026-v2"
    groups = {row.account_ids: row for row in rmd.obligation_groups}
    assert groups[("ira",)].ytd_paid == 500
    assert groups[("workplace",)].ytd_paid == 0
    for row in groups.values():
        assert row.required_amount == 1000
        assert row.divisor == Decimal(catalog_case["inputs"]["test_only_divisor_for_both"])
    expected = catalog_case["expected"]
    assert groups[("ira",)].taxable_amount == Decimal(expected["remaining_ira_rmd"])
    assert groups[("workplace",)].taxable_amount == Decimal(expected["remaining_401k_rmd"])
    residuals = [
        row
        for row in result.transactions
        if row.transaction_type is TransactionType.RMD_DISTRIBUTION
    ]
    assert [(row.source_account_id, row.posting_date, row.amount) for row in residuals] == [
        ("ira", date(2026, 11, 15), Decimal("500")),
        ("workplace", date(2026, 11, 15), Decimal("1000")),
    ]

    agi = household.federal_agi_result
    assert agi
    assert agi.taxable_rmd_distributions == agi.federal_adjusted_gross_income == 1800
    components = {row.source_transaction_ids: row for row in agi.components}
    assert components[("ira-net",)].amount == Decimal(expected["prior_taxable_ira_amount"])
    assert components[("ira-net",)].included_in_federal_agi
    assert components[("ira-gift",)].component_type is FederalAgiComponentType.QCD
    assert components[("ira-gift",)].amount == 200
    assert not components[("ira-gift",)].included_in_federal_agi
    assert not components[("ira-gift",)].included_in_irmaa_magi
    assert household.total_federal_liability == household.federal_tax_payment == 0
    assert (
        household.federal_withholding
        == household.federal_tax_refund
        == Decimal(expected["prior_withholding_credit"])
    )
    assert household.cash_withdrawals == 1500
    historical_ids = {row.id for row in audit.postings}
    assert sum(
        (row.amount for row in result.transactions if row.transaction_id in historical_ids),
        Decimal("0"),
    ) == Decimal(expected["historical_cash_reposted"])
    assert household.cash_surplus == 1530
    assert {row.account_id: row.ending_balance for row in result.annual_accounts} == {
        "cash": Decimal("1800"),
        "ira": Decimal("24500"),
        "workplace": Decimal("24500"),
    }


@pytest.mark.parametrize(
    ("limit", "target", "gift", "residual", "shortfall"),
    [("250", "1000", 50, 450, 750), ("111000", "200", 0, 500, 0), ("199", "1000", None, 0, 0)],
)
def test_historical_qcd_consumes_owner_limit_and_annual_target(
    payload, limit, target, gift, residual, shortfall
):
    payload["plan"]["giving_policy"] = {
        "qcd_policy": {
            "enabled": True,
            "target_mode": "fixed_floor",
            "annual_qcd_floor": target,
            "cover_owner_rmd_first": True,
        }
    }
    federal = FederalTaxRules.from_dataset(
        PROVIDER.get_dataset("federal_tax", "US-FED", 2026), "married_filing_jointly"
    )
    rules = RmdQcdRules.from_dataset(
        PROVIDER.get_applicable_dataset("rmd_qcd", "US-FED", 2026)
    ).model_copy(update={"statutory_qcd_maximum_per_owner": Decimal(limit)})
    request = ProjectionRequest.model_validate(payload)
    if gift is None:
        with pytest.raises(CalculationInputError) as error:
            run_projection(request, federal, {2026: rules})
        assert error.value.code == "opening_qcd_limit_exceeded"
        return
    result = run_projection(request, federal, {2026: rules})
    [household] = result.annual_household
    rmd = household.rmd_qcd_result
    assert rmd.qcd == gift
    assert rmd.qcd_capacity_shortfall == shortfall
    assert rmd.taxable_ira_rmd == residual
    assert rmd.taxable_traditional_401k_rmd == 1000
    if gift:
        [entry] = [row for row in result.transactions if row.charitable_method == "qcd"]
        assert entry.posting_date == date(2026, 11, 15)
        assert entry.amount == gift


@pytest.mark.parametrize(
    ("configured", "spending_date", "expected"),
    [
        (True, "2026-11-14", None),
        (True, "2026-11-15", date(2026, 11, 15)),
        (True, "2026-11-16", date(2026, 11, 15)),
        (False, "2026-11-16", None),
        (False, "2026-12-31", date(2026, 12, 31)),
    ],
)
def test_rmd_payment_date_controls_available_cash(payload, configured, spending_date, expected):
    plan = payload["plan"]
    if not configured:
        plan.pop("rmd_qcd_payment_dates_by_year")
    plan["transactions"] = [
        {
            "id": "spend",
            "year": 2026,
            "posting_date": spending_date,
            "transaction_type": "spending",
            "amount": "1000",
            "source_account_id": "cash",
        }
    ]
    if expected is None:
        with pytest.raises(ValueError, match="Transaction spend would make account cash negative"):
            _run(payload)
        return
    result = _run(payload)
    ira, workplace, spend, _refund = result.transactions
    assert ira.posting_date == workplace.posting_date == expected
    assert spend.transaction_id == "spend"


@pytest.mark.parametrize("payment_date", ["2026-06-30", "2027-11-15"])
def test_rejects_payment_dates_outside_projection_year(payload, payment_date):
    payload["plan"]["rmd_qcd_payment_dates_by_year"][2026] = payment_date
    with pytest.raises(ValueError, match="must match its year and be within the plan"):
        _run(payload)


@pytest.mark.parametrize(
    ("counterexample", "code"),
    [
        ("wrong owner", "invalid_opening_qcd"),
        ("repeated posting ID", "duplicate_opening_posting"),
        ("repeated in projection", "duplicate_opening_posting"),
        ("repeated evidence", "duplicate_opening_ira_evidence"),
        ("unlinked gift", "unknown_opening_ira_posting"),
        ("net reported as gross", "opening_ira_gross_mismatch"),
        ("withholding on wrong date", "invalid_opening_ira_withholding"),
        ("cash posted again with a different ID", "unclassified_opening_retirement_debit"),
        ("prior workplace distribution", "unclassified_opening_retirement_debit"),
    ],
)
def test_rejects_inconsistent_opening_ira_evidence(payload, counterexample, code):
    plan = payload["plan"]
    history = plan["opening_history"]
    records = history["ira_activity"]
    cash_posting = history["postings"][0]
    if counterexample == "wrong owner":
        plan["people"].append({"id": "b", "name": "Second owner", "date_of_birth": "1950-01-01"})
        records["qualified_charitable_distributions"][0]["owner_id"] = "b"
    elif counterexample == "repeated posting ID":
        history["postings"].append(cash_posting.copy())
    elif counterexample == "repeated in projection":
        plan["transactions"] = [
            {
                "id": cash_posting["id"],
                "year": 2026,
                "posting_date": "2026-11-16",
                "transaction_type": "withdrawal",
                "amount": cash_posting["amount"],
                "source_account_id": "ira",
                "destination_account_id": "cash",
            }
        ]
    elif counterexample == "repeated evidence":
        records["rmd_distributions"].append(records["rmd_distributions"][0].copy())
    elif counterexample == "unlinked gift":
        records["qualified_charitable_distributions"][0]["posting_id"] = "absent-from-history"
    elif counterexample == "net reported as gross":
        records["rmd_distributions"][0]["gross_taxable"] = cash_posting["amount"]
    elif counterexample == "withholding on wrong date":
        history["postings"][1]["posting_date"] = "2026-05-16"
    else:
        source = "workplace" if counterexample == "prior workplace distribution" else "ira"
        history["postings"].append(
            {**cash_posting, "id": "extra-cash", "source_account_id": source}
        )
        for account in plan["accounts"]:
            change = {"cash": 270, source: -270}.get(account["id"], 0)
            account["starting_balance"] = Decimal(account["starting_balance"]) + change
    with pytest.raises(CalculationInputError) as error:
        _run(payload)
    assert error.value.code == code


def test_opening_tax_credit_and_rmd_payments_apply_to_cutover_year_only(payload):
    payload["plan"]["end_date"] = "2027-12-31"
    result = _run(payload)
    first, next_year = result.annual_household
    assert first.federal_withholding == 30
    assert next_year.federal_withholding == next_year.federal_tax_refund == 0
    assert next_year.federal_agi_result.taxable_rmd_distributions == Decimal("1991.86")
    assert next_year.cash_withdrawals == Decimal("1991.86")
    assert all(group.ytd_paid == 0 for group in next_year.rmd_qcd_result.obligation_groups)
    assert all(
        row.posting_date == date(2027, 12, 31) for row in result.transactions if row.year == 2027
    )
    assert sum(row.cash_surplus for row in result.annual_household) == Decimal("3521.86")
