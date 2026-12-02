from decimal import ROUND_HALF_UP, Decimal

from retirement_core.domain.enums import FilingStatus
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ResolvedAnnualIncome
from retirement_core.domain.qbi import AnnualQbiInput, QbiDeductionResult, QualifiedBusinessInput
from retirement_core.engine.self_employment_tax import OwnerSelfEmploymentTaxResult
from retirement_core.rules.qbi import QbiRules

ZERO = Decimal("0")
ONE = Decimal("1")
CENT = Decimal("0.01")


def calculate_qbi_deduction(
    year: int,
    filing_status: FilingStatus,
    taxable_income_before_qbi: Decimal,
    request: AnnualQbiInput,
    incomes: list[ResolvedAnnualIncome],
    employment_tax: tuple[OwnerSelfEmploymentTaxResult, ...],
    rules: QbiRules | None,
) -> QbiDeductionResult:
    if request.confirmed_deduction is not None:
        confirmed = request.confirmed_deduction
        return QbiDeductionResult(
            mode="confirmed",
            deduction=confirmed.amount,
            taxable_income_before_qbi=taxable_income_before_qbi,
            confirmed_source_id=confirmed.source_id,
        )
    if rules is None or rules.tax_year != year:
        raise CalculationInputError(
            "missing_qbi_rules", "An exact-year QBI dataset is required", year=year
        )

    threshold = rules.threshold_for(filing_status)
    phase_in = min(
        ONE, max(ZERO, (taxable_income_before_qbi - threshold.threshold) / threshold.phase_in_width)
    )
    taxes = {item.owner_id: item for item in employment_tax}
    profit_by_business: dict[str, Decimal] = {}
    for income in incomes:
        business = income.self_employment_tax_base
        tax = taxes.get(income.owner_id or "")
        if (
            business is None
            or tax is None
            or business.business_id not in request.qualified_businesses
        ):
            continue
        if business.business_id in profit_by_business:
            raise CalculationInputError(
                "ambiguous_qbi_business",
                "Each selected QBI business ID must identify one projected business",
                year=year,
                source_ids=(business.business_id,),
            )
        profit_by_business[business.business_id] = max(
            ZERO, business.net_business_profit - tax.deductible_employer_equivalent_tax
        )

    missing = request.qualified_businesses.keys() - profit_by_business.keys()
    if missing:
        raise CalculationInputError(
            "unknown_qbi_business",
            "QBI inputs must refer to active projected self-employment businesses",
            year=year,
            source_ids=tuple(sorted(missing)),
        )

    business_component = ZERO
    active_income = ZERO
    for business_id, profit in profit_by_business.items():
        qualification = request.qualified_businesses[business_id]
        qualified_income, component = _business_component(
            year, business_id, profit, qualification, phase_in, rules
        )
        business_component += component
        if qualification.materially_participates:
            active_income += qualified_income

    income_limit = max(ZERO, taxable_income_before_qbi) * rules.deduction_rate
    minimum = rules.minimum_deduction if active_income >= rules.minimum_active_income else ZERO
    deduction = max(min(business_component, income_limit), minimum)
    return QbiDeductionResult(
        mode="calculated",
        deduction=_money(deduction),
        taxable_income_before_qbi=taxable_income_before_qbi,
        qualified_business_income=sum(profit_by_business.values(), ZERO),
        business_component=_money(business_component),
        taxable_income_limit=_money(income_limit),
        active_business_income=_money(active_income),
        minimum_deduction=minimum,
        dataset_id=rules.dataset_id,
    )


def _business_component(
    year: int,
    business_id: str,
    profit: Decimal,
    business: QualifiedBusinessInput,
    phase_in: Decimal,
    rules: QbiRules,
) -> tuple[Decimal, Decimal]:
    if phase_in == 0 or profit == 0:
        return profit, profit * rules.deduction_rate
    if business.specified_service_business is None:
        raise CalculationInputError(
            "qbi_business_classification_required",
            "Above the QBI threshold, identify whether the business is a "
            "specified service business",
            year=year,
            source_ids=(business_id,),
        )
    applicable_share = ONE - phase_in if business.specified_service_business else ONE
    if applicable_share == 0:
        return ZERO, ZERO
    wages = business.wages_paid_by_business
    ubia = business.qualified_property_ubia
    if wages is None or ubia is None:
        raise CalculationInputError(
            "qbi_business_limits_required",
            "Above the QBI threshold, enter the business's qualified wages and property basis",
            year=year,
            source_ids=(business_id,),
        )

    qualified_income = profit * applicable_share
    tentative = qualified_income * rules.deduction_rate
    wage_or_property_limit = applicable_share * max(
        wages * rules.wage_limit_rate,
        wages * rules.alternative_wage_rate + ubia * rules.property_limit_rate,
    )
    reduction = max(ZERO, tentative - wage_or_property_limit) * phase_in
    return qualified_income, tentative - reduction


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)
