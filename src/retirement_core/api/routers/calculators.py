from typing import Annotated

from fastapi import APIRouter, Body, Depends

from retirement_core.api.calculation_errors import (
    CALCULATION_ERROR_RESPONSES,
    checked_calculation,
)
from retirement_core.api.dependencies import get_calculator_service
from retirement_core.application.calculators import (
    CalculatorService,
    FederalOrdinaryTaxInput,
    GrowthInput,
    GrowthResult,
    MedicareInput,
    MissouriTaxInput,
    QcdInput,
    RmdInput,
    RmdResult,
    RmdYtdInput,
    RothConversionInput,
    RothConversionResult,
    RuleResult,
    SocialSecurityCashInput,
    SocialSecurityTaxInput,
)
from retirement_core.domain.medicare import AnnualIrmaaResult
from retirement_core.domain.models import (
    FederalIncomeTaxResult,
    MissouriTaxResult,
    SocialSecurityTaxationResult,
)
from retirement_core.engine.rmd_qcd import QcdCalculationResult
from retirement_core.engine.rmd_ytd import YtdRmdBalance
from retirement_core.engine.social_security import SocialSecurityReceipt

router = APIRouter(
    prefix="/calculations",
    tags=["calculations"],
    responses=CALCULATION_ERROR_RESPONSES,
)
type CalculationService = Annotated[CalculatorService, Depends(get_calculator_service)]


@router.post(
    "/growth",
    operation_id="growth_api_v1_calculations_growth_post",
    summary="Calculate account growth",
    response_description="Growth and the resulting account balance.",
    responses={
        200: {
            "content": {
                "application/json": {"example": {"growth": "50.00", "ending_balance": "1050.00"}}
            }
        }
    },
)
def growth(
    request: Annotated[
        GrowthInput,
        Body(
            openapi_examples={
                "half_year": {
                    "summary": "Six months of simple growth on a synthetic balance",
                    "value": {
                        "starting_balance": "1000.00",
                        "annual_return": "0.10",
                        "growth_fraction": "0.5",
                    },
                }
            }
        ),
    ],
    service: CalculationService,
) -> GrowthResult:
    """Apply the supplied annual return to a starting balance.

    Use a nonnegative balance in USD, a return as a decimal fraction, and a growth
    fraction from 0 to 1. Omit the fraction to apply a full year of growth. The
    calculation uses simple proration for a partial year.
    """
    return checked_calculation(lambda: service.growth(request))


@router.post(
    "/rmd",
    operation_id="rmd_api_v1_calculations_rmd_post",
    summary="Calculate required minimum distributions",
    response_description="IRA amounts and separate workplace obligations.",
)
def rmd(request: RmdInput, service: CalculationService) -> RuleResult[RmdResult]:
    """Calculate required minimum distributions for the supplied year and owners.

    Send unique owner and account IDs, dates of birth, and prior December 31
    balances in USD. The result separates IRA amounts from workplace obligations.
    """
    return checked_calculation(lambda: service.rmd(request))


@router.post(
    "/rmd/ytd",
    operation_id="rmd_ytd_api_v1_calculations_rmd_ytd_post",
    summary="Reconcile year-to-date RMD payments",
    response_description="Paid, remaining, and excess amounts by obligation.",
)
def rmd_ytd(
    request: Annotated[
        RmdYtdInput,
        Body(
            openapi_examples={
                "ira_partial_payment": {
                    "summary": "Synthetic IRA with a partial pre-start payment",
                    "value": {
                        "tax_year": 2026,
                        "projection_start": "2026-12-03",
                        "owners": [{"owner_id": "a", "date_of_birth": "1950-01-01"}],
                        "accounts": [
                            {
                                "account_id": "ira-a",
                                "owner_id": "a",
                                "account_type": "traditional_ira",
                                "prior_year_end_balance": "237000.00",
                            }
                        ],
                        "payments": [
                            {
                                "group_id": "ira:a",
                                "owner_id": "a",
                                "posting": {
                                    "id": "paid",
                                    "posting_date": "2026-05-01",
                                    "amount": "3000.00",
                                    "source_account_id": "ira-a",
                                    "destination_account_id": "cash",
                                },
                            }
                        ],
                    },
                }
            }
        ),
    ],
    service: CalculationService,
) -> RuleResult[tuple[YtdRmdBalance, ...]]:
    """Compare caller-confirmed pre-start gross cash distributions with the RMD.

    Choose a supported tax year matching the projection start year. Omit workplace
    plan details for an IRA. Each payment must precede the projection start in that
    year, match its owner and obligation, and be counted once. This audit makes
    no ledger postings.
    """
    return checked_calculation(lambda: service.rmd_ytd(request))


@router.post(
    "/qcd",
    operation_id="qcd_api_v1_calculations_qcd_post",
    summary="Estimate qualified charitable distributions",
    response_description="Owner allocations, residual IRA RMDs, and giving shortfall.",
)
def qcd(request: QcdInput, service: CalculationService) -> RuleResult[QcdCalculationResult]:
    """Estimate QCDs using the supplied policy, owners, accounts, and available balances.

    The distribution date must fall in the requested year. Supply one current USD
    balance for every account. An optional RMD result must match these inputs and
    the selected rules. QCDs do not satisfy a separate 401(k) obligation.
    """
    return checked_calculation(lambda: service.qcd(request))


@router.post(
    "/tax/federal-ordinary",
    operation_id="federal_tax_api_v1_calculations_tax_federal_ordinary_post",
    summary="Calculate federal ordinary income tax",
    response_description="Ordinary-income tax calculation and rule dataset.",
)
def federal_tax(
    request: Annotated[
        FederalOrdinaryTaxInput,
        Body(
            openapi_examples={
                "ordinary_income": {
                    "summary": "Synthetic joint ordinary income under a supported year",
                    "value": {
                        "tax_year": 2027,
                        "filing_status": "married_filing_jointly",
                        "ordinary_income": "50000.00",
                    },
                }
            }
        ),
    ],
    service: CalculationService,
) -> RuleResult[FederalIncomeTaxResult]:
    """Calculate federal tax on the supplied gross ordinary income in USD.

    Supply the filing status, tax year, and already-assembled ordinary income.
    The result covers ordinary-income tax. It does not include other tax types
    or independently assemble the income base.
    """
    return checked_calculation(lambda: service.federal_ordinary_tax(request))


@router.post(
    "/tax/missouri",
    operation_id="missouri_tax_api_v1_calculations_tax_missouri_post",
    summary="Calculate Missouri income tax",
    response_description="Missouri tax calculation and rule dataset.",
)
def missouri_tax(
    request: MissouriTaxInput, service: CalculationService
) -> RuleResult[MissouriTaxResult]:
    """Calculate Missouri income tax within the supported combined-return scope.

    Supply the tax year, owner-specific income components in USD, and federal
    income tax in USD. Check the dataset status for provisional rules.
    """
    return checked_calculation(lambda: service.missouri_tax(request))


@router.post(
    "/roth-conversion",
    operation_id="roth_conversion_api_v1_calculations_roth_conversion_post",
    summary="Estimate Roth conversion tax impact",
    response_description="Before-and-after federal ordinary tax and the incremental amount.",
)
def roth_conversion(
    request: RothConversionInput, service: CalculationService
) -> RuleResult[RothConversionResult]:
    """Compare federal ordinary tax before and after a proposed Roth conversion.

    The source and destination must be eligible accounts with the same owner.
    Supply the source balance available after RMDs and the proposed amount in USD.
    The taxable amount defaults to the conversion amount and may not exceed it.
    The estimate does not recompute state tax, Medicare, or taxable Social Security.
    """
    return checked_calculation(lambda: service.roth_conversion(request))


@router.post(
    "/social-security/cash",
    operation_id="social_security_cash_api_v1_calculations_social_security_cash_post",
    summary="Schedule Social Security receipts",
    response_description="Monthly entitlement and cash receipt rows.",
)
def social_security_cash(
    request: SocialSecurityCashInput, service: CalculationService
) -> tuple[SocialSecurityReceipt, ...]:
    """Schedule Social Security entitlement and receipt months in the supplied window.

    Use the gross monthly amount in USD, the entitlement start date, and annual
    COLA as a decimal fraction. Receipt lag defaults to one month and can be zero
    for supported timing cases.
    """
    return checked_calculation(lambda: service.social_security_cash(request))


@router.post(
    "/social-security/tax",
    operation_id="social_security_tax_api_v1_calculations_social_security_tax_post",
    summary="Calculate taxable Social Security",
    response_description="Taxable benefit amount and rule dataset.",
)
def social_security_tax(
    request: SocialSecurityTaxInput, service: CalculationService
) -> RuleResult[SocialSecurityTaxationResult]:
    """Calculate the federally taxable portion of Social Security benefits.

    Supply the tax year, filing status, gross benefits in USD, and other
    provisional income in USD. This endpoint reports the taxable benefit
    amount for use in subsequent tax calculations.
    """
    return checked_calculation(lambda: service.social_security_tax(request))


@router.post(
    "/medicare/irmaa",
    operation_id="medicare_api_v1_calculations_medicare_irmaa_post",
    summary="Calculate Medicare premiums and IRMAA",
    response_description="Enrollment-month premiums and applicable surcharges.",
)
def medicare(request: MedicareInput, service: CalculationService) -> RuleResult[AnnualIrmaaResult]:
    """Calculate Part B, Part D, and applicable income-related surcharges.

    Supply the premium year, enrollment dates, and caller-provided historical
    or projected tax records as applicable. IRMAA uses a two-year MAGI lookback.
    Optional period start and end dates limit the calculation window.
    """
    return checked_calculation(lambda: service.medicare(request))
