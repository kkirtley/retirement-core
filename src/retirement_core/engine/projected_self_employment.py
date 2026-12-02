from decimal import Decimal

from retirement_core.domain.enums import FilingStatus, IncomeType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ResolvedAnnualIncome
from retirement_core.engine.self_employment_tax import (
    OwnerSelfEmploymentTaxResult,
    calculate_additional_medicare_tax,
    calculate_regular_self_employment_tax,
)
from retirement_core.rules.self_employment_tax import FederalSelfEmploymentTaxRules


def project_self_employment_tax(
    year: int,
    filing_status: FilingStatus,
    incomes: list[ResolvedAnnualIncome],
    rules: FederalSelfEmploymentTaxRules | None,
    *,
    state_tax_enabled: bool,
) -> tuple[OwnerSelfEmploymentTaxResult, ...]:
    business = [row for row in incomes if row.income_type is IncomeType.SELF_EMPLOYMENT_NET_INCOME]
    if not business:
        return ()
    if len({income.income_id for income in incomes}) != len(incomes):
        raise ValueError("Self-employment projection requires unique income source IDs")
    source_ids = tuple(f"income:{row.income_id}" for row in business)
    social_security_wages: dict[str, Decimal] = {}
    medicare_wages: dict[str, Decimal] = {}
    for income in incomes:
        if income.income_type is not IncomeType.W2_WAGES:
            continue
        if income.w2_payroll_tax_bases is None:
            raise ValueError(
                f"W-2 source {income.income_id} requires payroll tax bases for {year} "
                "when self-employment income is active"
            )
        if income.owner_id is None:
            raise ValueError(f"W-2 source {income.income_id} requires a payroll owner")
        payroll = income.w2_payroll_tax_bases
        social_security_wages[income.owner_id] = (
            social_security_wages.get(income.owner_id, Decimal("0")) + payroll.social_security_wages
        )
        medicare_wages[income.income_id] = payroll.medicare_wages
    if rules is None:
        raise CalculationInputError(
            "missing_self_employment_rules",
            "Projection requires an explicit self-employment tax rule dataset",
            year=year,
            source_ids=source_ids,
        )
    if state_tax_enabled:
        raise CalculationInputError(
            "self_employment_state_tax_unsupported",
            "Self-employment income cannot yet be projected with a state tax calculation",
            year=year,
            source_ids=source_ids,
        )
    if any(
        row.federal_income_tax_withholding or row.state_income_tax_withholding for row in business
    ):
        raise CalculationInputError(
            "self_employment_prepayment_unsupported",
            "Self-employment prepayments are not represented by income withholding",
            year=year,
            source_ids=source_ids,
        )
    results: list[OwnerSelfEmploymentTaxResult] = []
    for income in business:
        owner_id = income.owner_id
        tax_base = income.self_employment_tax_base
        if owner_id is None or tax_base is None:
            raise ValueError(
                f"Self-employment source {income.income_id} requires owner and tax base"
            )
        results.append(
            calculate_regular_self_employment_tax(
                year,
                owner_id,
                tax_base.net_business_profit,
                social_security_wages.get(owner_id, Decimal("0")),
                rules,
            )
        )
    additional_medicare = calculate_additional_medicare_tax(
        year,
        filing_status,
        medicare_wages,
        {result.owner_id: result.net_earnings for result in results},
        Decimal("0"),
        rules,
    )
    if additional_medicare.total_additional_medicare_tax > 0:
        raise CalculationInputError(
            "additional_medicare_projection_unsupported",
            "This projection would require Additional Medicare Tax settlement",
            year=year,
            source_ids=source_ids,
        )
    return tuple(results)
