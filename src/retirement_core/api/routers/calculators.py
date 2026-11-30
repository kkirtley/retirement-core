from typing import Annotated

from fastapi import APIRouter, Depends

from retirement_core.api.calculation_errors import checked_calculation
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

router = APIRouter(prefix="/calculations", tags=["calculations"])
type CalculationService = Annotated[CalculatorService, Depends(get_calculator_service)]


@router.post("/growth")
def growth(request: GrowthInput, service: CalculationService) -> GrowthResult:
    return checked_calculation(lambda: service.growth(request))


@router.post("/rmd")
def rmd(request: RmdInput, service: CalculationService) -> RuleResult[RmdResult]:
    return checked_calculation(lambda: service.rmd(request))


@router.post("/rmd/ytd")
def rmd_ytd(
    request: RmdYtdInput, service: CalculationService
) -> RuleResult[tuple[YtdRmdBalance, ...]]:
    return checked_calculation(lambda: service.rmd_ytd(request))


@router.post("/qcd")
def qcd(request: QcdInput, service: CalculationService) -> RuleResult[QcdCalculationResult]:
    return checked_calculation(lambda: service.qcd(request))


@router.post("/tax/federal-ordinary")
def federal_tax(
    request: FederalOrdinaryTaxInput, service: CalculationService
) -> RuleResult[FederalIncomeTaxResult]:
    return checked_calculation(lambda: service.federal_ordinary_tax(request))


@router.post("/tax/missouri")
def missouri_tax(
    request: MissouriTaxInput, service: CalculationService
) -> RuleResult[MissouriTaxResult]:
    return checked_calculation(lambda: service.missouri_tax(request))


@router.post("/roth-conversion")
def roth_conversion(
    request: RothConversionInput, service: CalculationService
) -> RuleResult[RothConversionResult]:
    return checked_calculation(lambda: service.roth_conversion(request))


@router.post("/social-security/cash")
def social_security_cash(
    request: SocialSecurityCashInput, service: CalculationService
) -> tuple[SocialSecurityReceipt, ...]:
    return checked_calculation(lambda: service.social_security_cash(request))


@router.post("/social-security/tax")
def social_security_tax(
    request: SocialSecurityTaxInput, service: CalculationService
) -> RuleResult[SocialSecurityTaxationResult]:
    return checked_calculation(lambda: service.social_security_tax(request))


@router.post("/medicare/irmaa")
def medicare(request: MedicareInput, service: CalculationService) -> RuleResult[AnnualIrmaaResult]:
    return checked_calculation(lambda: service.medicare(request))
