from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from retirement_core.api.app import create_app
from retirement_core.config import Settings
from retirement_core.domain.enums import FilingStatus, IncomeType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ResolvedAnnualIncome, SelfEmploymentTaxBaseInput
from retirement_core.domain.qbi import AnnualQbiInput
from retirement_core.engine.qbi import calculate_qbi_deduction
from retirement_core.engine.self_employment_tax import OwnerSelfEmploymentTaxResult
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider
from retirement_core.rules.qbi import QbiRules

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("retirement_core.api.app.get_settings", Settings.model_construct)
    return TestClient(create_app())


@pytest.fixture
def payload() -> dict[str, Any]:
    return {
        "plan": {
            "household_name": "Fictional QBI case",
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
            "qbi_by_year": {
                "2026": {
                    "qualified_businesses": {
                        "fictional-business": {"materially_participates": True}
                    }
                }
            },
        },
        "options": {"persist_results": False},
    }


@pytest.mark.parametrize(
    ("confirmed", "expected_deduction", "ordinary_tax", "settlement", "closing"),
    [
        (None, "994.82", "397.93", "6049.75", "34950.25"),
        ("800", "800", "417.41", "6069.23", "34930.77"),
        ("0", "0", "497.41", "6149.23", "34850.77"),
    ],
)
def test_qbi_reduces_ordinary_tax_and_confirmed_amount_takes_precedence(
    client: TestClient,
    payload: dict[str, Any],
    confirmed: str | None,
    expected_deduction: str,
    ordinary_tax: str,
    settlement: str,
    closing: str,
) -> None:
    if confirmed is not None:
        election = payload["plan"]["qbi_by_year"]["2026"]
        election["qualified_businesses"] = {"ignored": {"materially_participates": False}}
        election["confirmed_deduction"] = {"amount": confirmed, "source_id": "confirmed-worksheet"}

    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    [year] = result["annual_household"]
    deduction = year["qbi_deduction"]
    assert Decimal(deduction["deduction"]) == Decimal(expected_deduction)
    assert Decimal(deduction["taxable_income_before_qbi"]) == Decimal("4974.09")
    if confirmed is None:
        assert deduction["mode"] == "calculated"
        assert deduction["dataset_id"] == "US-FED-QBI-2026-v1"
        # 40,000 of profit less 2,825.91 of deductible SE tax. The normal
        # deduction is capped at 20% of 4,974.09 of pre-deduction taxable income.
        assert Decimal(deduction["qualified_business_income"]) == Decimal("37174.09")
        assert Decimal(deduction["taxable_income_limit"]) == Decimal("994.82")
    else:
        assert deduction["mode"] == "confirmed"
        assert deduction["confirmed_source_id"] == "confirmed-worksheet"
        assert deduction["dataset_id"] is None
        assert "federal_qbi_dataset_status:2026" not in result["provenance"]

    agi = year["federal_agi_result"]
    assert Decimal(agi["federal_adjusted_gross_income"]) == Decimal("37174.09")
    assert Decimal(agi["irmaa_magi"]) == Decimal("37174.09")
    assert Decimal(year["federal_tax_result"]["total_federal_tax"]) == Decimal(ordinary_tax)
    assert Decimal(year["federal_tax_liability_result"]["regular_self_employment_tax"]) == Decimal(
        "5651.82"
    )
    assert Decimal(year["federal_tax_payment"]) == Decimal(settlement)
    assert Decimal(result["annual_accounts"][0]["ending_balance"]) == Decimal(closing)


def test_rule_preflight_checks_only_calculated_qbi_years(
    client: TestClient, payload: dict[str, Any]
) -> None:
    def kinds() -> set[str]:
        response = client.post("/api/v1/plans/preflight", json={"projection": payload})
        assert response.status_code == 200, response.text
        return {row["rule_kind"] for row in response.json()["rule_coverage"]}

    assert "federal_qbi" in kinds()
    payload["plan"]["qbi_by_year"]["2026"] = {
        "confirmed_deduction": {"amount": "0", "source_id": "confirmed-worksheet"}
    }
    assert "federal_qbi" not in kinds()


@pytest.mark.parametrize(
    ("election", "message"),
    [
        ({"2027": {"confirmed_deduction": {"amount": "0", "source_id": "ref"}}}, "inside"),
        ({"2026": {}}, "qualified business inputs or a confirmed deduction"),
        ({"2026": {"confirmed_deduction": {"amount": "0", "source_id": " "}}}, "pattern"),
    ],
)
def test_qbi_validates_year_and_requires_supported_input(
    client: TestClient, payload: dict[str, Any], election: dict[str, Any], message: str
) -> None:
    payload["plan"]["qbi_by_year"] = election
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 422, response.text
    assert message in response.json()["detail"][0]["msg"]


def qbi_inputs(
    profits: dict[str, Decimal], year: int
) -> tuple[list[ResolvedAnnualIncome], tuple[OwnerSelfEmploymentTaxResult, ...]]:
    employment = tuple(
        OwnerSelfEmploymentTaxResult.model_construct(
            owner_id=business_id, deductible_employer_equivalent_tax=Decimal("100")
        )
        for business_id in profits
    )
    incomes = [
        ResolvedAnnualIncome(
            income_id=business_id,
            year=year,
            owner_id=business_id,
            income_type=IncomeType.SELF_EMPLOYMENT_NET_INCOME,
            taxable_amount=net_qbi + 100,
            spendable_cash_amount=net_qbi + 100,
            federal_income_tax_withholding=Decimal("0"),
            state_income_tax_withholding=Decimal("0"),
            destination_account_id="cash",
            self_employment_tax_base=SelfEmploymentTaxBaseInput(
                business_id=business_id, net_business_profit=net_qbi + 100
            ),
        )
        for business_id, net_qbi in profits.items()
    ]
    return incomes, employment


def qbi_rules(year: int) -> QbiRules:
    provider = JsonRuleDatasetProvider(ROOT / "data/rules")
    return QbiRules.from_dataset(provider.get_dataset("federal_qbi", "US-FED", year))


@pytest.mark.parametrize(
    ("taxable", "specified_service", "wages", "ubia", "profit", "expected"),
    [
        ("403500", None, None, None, "10000", "2000"),
        ("478500", False, "2000", "0", "10000", "1500"),
        ("478500", True, "2000", "0", "10000", "750"),
        ("553500", False, "2000", "100000", "20000", "3000"),
        ("553500", True, None, None, "20000", "0"),
    ],
)
def test_qbi_applies_phase_in_wage_property_and_specified_service_limits(
    taxable: str,
    specified_service: bool | None,
    wages: str | None,
    ubia: str | None,
    profit: str,
    expected: str,
) -> None:
    election = AnnualQbiInput.model_validate(
        {
            "qualified_businesses": {
                "biz": {
                    "materially_participates": True,
                    "specified_service_business": specified_service,
                    "wages_paid_by_business": wages,
                    "qualified_property_ubia": ubia,
                }
            }
        }
    )
    income, taxes = qbi_inputs({"biz": Decimal(profit)}, 2026)
    result = calculate_qbi_deduction(
        2026,
        FilingStatus.MARRIED_FILING_JOINTLY,
        Decimal(taxable),
        election,
        income,
        taxes,
        qbi_rules(2026),
    )
    assert result.deduction == Decimal(expected)


@pytest.mark.parametrize(
    ("year", "profit", "active", "expected"),
    [
        (2026, "1000", True, "400"),
        (2026, "1000", False, "20"),
        (2027, "1029", True, "20"),
        (2027, "1030", True, "415"),
    ],
)
def test_qbi_applies_exact_year_active_business_minimum(
    year: int, profit: str, active: bool, expected: str
) -> None:
    election = AnnualQbiInput.model_validate(
        {"qualified_businesses": {"biz": {"materially_participates": active}}}
    )
    income, taxes = qbi_inputs({"biz": Decimal(profit)}, year)
    result = calculate_qbi_deduction(
        year, FilingStatus.SINGLE, Decimal("100"), election, income, taxes, qbi_rules(year)
    )
    assert result.deduction == Decimal(expected)


@pytest.mark.parametrize(
    ("election_id", "business", "dataset_year", "expected"),
    [
        ("missing", {"materially_participates": True}, 2026, "unknown_qbi_business"),
        ("biz", {"materially_participates": True}, 2027, "missing_qbi_rules"),
        ("biz", {"materially_participates": True}, 2026, "qbi_business_classification_required"),
        (
            "biz",
            {"materially_participates": True, "specified_service_business": False},
            2026,
            "qbi_business_limits_required",
        ),
    ],
)
def test_qbi_does_not_guess_missing_business_attributes_or_rule_year(
    election_id: str, business: dict[str, bool], dataset_year: int, expected: str
) -> None:
    election = AnnualQbiInput.model_validate({"qualified_businesses": {election_id: business}})
    income, taxes = qbi_inputs({"biz": Decimal("10000")}, 2026)
    with pytest.raises(CalculationInputError) as error:
        calculate_qbi_deduction(
            2026,
            FilingStatus.SINGLE,
            Decimal("230000"),
            election,
            income,
            taxes,
            qbi_rules(dataset_year),
        )
    assert error.value.code == expected


def test_qbi_calculation_and_override_are_independent_across_tax_years(
    client: TestClient, payload: dict[str, Any]
) -> None:
    plan = payload["plan"]
    plan["end_date"] = "2027-12-31"
    plan["income"][0]["end_date"] = "2026-12-31"
    plan["income"].append(
        {
            "id": "fictional-pension",
            "income_type": "pension",
            "owner_id": "a",
            "start_date": "2027-01-01",
            "destination_account_id": "a-cash",
            "annual_amount": "40000.00",
        }
    )
    plan["qbi_by_year"]["2027"] = {
        "confirmed_deduction": {"amount": "500.00", "source_id": "next-year-tax-worksheet"}
    }
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    first, second = result["annual_household"]
    assert first["qbi_deduction"]["mode"] == "calculated"
    assert second["qbi_deduction"]["mode"] == "confirmed"
    assert Decimal(first["federal_tax_payment"]) == Decimal("6049.75")
    assert Decimal(second["federal_tax_payment"]) == Decimal("630.00")
    assert Decimal(result["annual_accounts"][-1]["ending_balance"]) == Decimal("74320.25")


def test_ambiguous_business_id_is_rejected_for_calculation() -> None:
    election = AnnualQbiInput.model_validate(
        {"qualified_businesses": {"first": {"materially_participates": True}}}
    )
    incomes, taxes = qbi_inputs({"first": Decimal("600"), "second": Decimal("450")}, 2026)
    incomes[1] = incomes[1].model_copy(
        update={
            "self_employment_tax_base": SelfEmploymentTaxBaseInput(
                business_id="first", net_business_profit=Decimal("550")
            )
        }
    )
    with pytest.raises(CalculationInputError) as error:
        calculate_qbi_deduction(
            2026,
            FilingStatus.MARRIED_FILING_JOINTLY,
            Decimal("1000"),
            election,
            incomes,
            taxes,
            qbi_rules(2026),
        )
    assert error.value.code == "ambiguous_qbi_business"
