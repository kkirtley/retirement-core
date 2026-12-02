from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retirement_core.domain.enums import DatasetStatus, FilingStatus
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.medicare import (
    AnnualIrmaaResult,
    IrmaaTaxRecordInput,
    MedicarePersonInput,
)
from retirement_core.domain.models import (
    AccountInput,
    FederalIncomeTaxResult,
    InvestmentReturnRate,
    MissouriTaxResult,
    NonNegativeMoney,
    Percent,
    QcdPolicyInput,
    SocialSecurityTaxationResult,
)
from retirement_core.engine.federal_tax import calculate_federal_income_tax
from retirement_core.engine.ledger import calculate_growth
from retirement_core.engine.medicare_irmaa import calculate_annual_irmaa
from retirement_core.engine.missouri_tax import MissouriOwnerIncome, calculate_missouri_income_tax
from retirement_core.engine.rmd_qcd import (
    QcdCalculationResult,
    RmdAccountInput,
    RmdCalculationResult,
    RmdObligationCalculationResult,
    RmdOwnerInput,
    calculate_qcd,
    calculate_rmd,
    calculate_rmd_obligations,
)
from retirement_core.engine.rmd_ytd import YtdRmdBalance, YtdRmdPayment, reconcile_ytd_rmd
from retirement_core.engine.social_security import SocialSecurityReceipt, social_security_receipts
from retirement_core.engine.social_security_tax import calculate_taxable_social_security
from retirement_core.engine.transactions import validate_conversion_accounts
from retirement_core.rules.interfaces import RuleDatasetProvider
from retirement_core.rules.missouri_tax import MissouriTaxRules
from retirement_core.rules.models import FederalTaxRules, MedicareIrmaaRules, RuleDataset
from retirement_core.rules.rmd_qcd import RmdQcdRules

CalendarYear = Annotated[int, Field(ge=1900, le=9998)]


class CalculatorModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuleResult[T](CalculatorModel):
    dataset_id: str = Field(description="Identifier of the rule dataset used.")
    dataset_status: DatasetStatus = Field(description="Published status of the rule dataset.")
    calculation: T = Field(description="Result specific to this calculator.")


class GrowthInput(CalculatorModel):
    starting_balance: NonNegativeMoney = Field(description="Starting account balance in USD.")
    annual_return: InvestmentReturnRate = Field(
        description='Annual return as a fraction. Use "0.10" for 10%.'
    )
    growth_fraction: Percent = Field(
        default=Decimal("1"), description="Fraction of a year to apply, from 0 to 1."
    )


class GrowthResult(CalculatorModel):
    growth: Decimal = Field(description="Change in balance in USD. May be negative.")
    ending_balance: Decimal = Field(description="Starting balance plus growth in USD.")


class FederalRuleInput(CalculatorModel):
    tax_year: CalendarYear
    filing_status: FilingStatus


class FederalOrdinaryTaxInput(FederalRuleInput):
    ordinary_income: NonNegativeMoney = Field(
        description="Already-assembled gross ordinary income in USD, before the deduction."
    )


class RothConversionInput(FederalOrdinaryTaxInput):
    source: AccountInput
    destination: AccountInput
    amount: NonNegativeMoney
    taxable_amount: NonNegativeMoney | None = Field(
        default=None, description="Taxable portion in USD. Defaults to the full conversion amount."
    )


class RothConversionResult(CalculatorModel):
    taxable_amount: Decimal
    starting_ordinary_income: Decimal
    ordinary_income_with_conversion: Decimal
    tax_without_conversion: FederalIncomeTaxResult
    tax_with_conversion: FederalIncomeTaxResult
    incremental_federal_ordinary_tax: Decimal


class RmdInput(CalculatorModel):
    tax_year: CalendarYear
    owners: tuple[RmdOwnerInput, ...]
    accounts: tuple[RmdAccountInput, ...]

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        owner_ids = {owner.owner_id for owner in self.owners}
        if len(owner_ids) != len(self.owners):
            raise ValueError("RMD owner IDs must be unique")
        if len({account.account_id for account in self.accounts}) != len(self.accounts):
            raise ValueError("RMD account IDs must be unique")
        if any(account.owner_id not in owner_ids for account in self.accounts):
            raise ValueError("RMD accounts must reference a supplied owner")
        return self


class RmdResult(CalculatorModel):
    ira: RmdCalculationResult
    obligations: RmdObligationCalculationResult


class RmdYtdInput(RmdInput):
    projection_start: date
    payments: tuple[YtdRmdPayment, ...] = ()


class QcdInput(RmdInput):
    policy: QcdPolicyInput
    distribution_date: date
    available_balances: dict[str, NonNegativeMoney]
    owner_exclusion_reductions: dict[str, NonNegativeMoney] = Field(default_factory=dict)
    expected_rmd: RuleResult[RmdResult] | None = Field(
        default=None, description="Optional matching response from the RMD calculator."
    )

    @model_validator(mode="after")
    def validate_execution_inputs(self) -> Self:
        if self.distribution_date.year != self.tax_year:
            raise ValueError("QCD distribution date must match the tax year")
        if set(self.available_balances) != {a.account_id for a in self.accounts}:
            raise ValueError("QCD requires a current balance for each supplied account")
        if self.owner_exclusion_reductions.keys() - {o.owner_id for o in self.owners}:
            raise ValueError("QCD exclusion reduction owner is unknown")
        return self


class SocialSecurityCashInput(CalculatorModel):
    claim_date: date
    monthly_benefit: NonNegativeMoney
    benefit_basis: Literal["gross"] = Field(
        default="gross", description="Gross benefit before Medicare or other deductions."
    )
    annual_cola: Percent = Decimal("0")
    start_date: date
    end_date: date
    receipt_lag_months: Literal[0, 1] = Field(
        default=1, description="Months between entitlement and cash receipt."
    )
    last_entitlement_month: date | None = None


class SocialSecurityTaxInput(FederalRuleInput):
    gross_social_security: NonNegativeMoney
    other_provisional_income: NonNegativeMoney


class MissouriTaxInput(CalculatorModel):
    tax_year: CalendarYear
    owners: tuple[MissouriOwnerIncome, ...]
    federal_income_tax: NonNegativeMoney


class MedicareInput(CalculatorModel):
    premium_year: CalendarYear
    period_start: date | None = None
    period_end: date | None = None
    people: list[MedicarePersonInput]
    projected_tax_records: dict[int, IrmaaTaxRecordInput] = Field(default_factory=dict)
    historical_tax_records: dict[int, IrmaaTaxRecordInput] = Field(default_factory=dict)


class CalculatorService:
    def __init__(self, provider: RuleDatasetProvider) -> None:
        self._provider = provider

    @staticmethod
    def growth(request: GrowthInput) -> GrowthResult:
        growth = calculate_growth(
            request.starting_balance, request.annual_return, request.growth_fraction
        )
        return GrowthResult(growth=growth, ending_balance=request.starting_balance + growth)

    def federal_ordinary_tax(
        self, request: FederalOrdinaryTaxInput
    ) -> RuleResult[FederalIncomeTaxResult]:
        dataset, rules = self._federal(request)
        return self._result(dataset, calculate_federal_income_tax(request.ordinary_income, rules))

    def roth_conversion(self, request: RothConversionInput) -> RuleResult[RothConversionResult]:
        validate_conversion_accounts(request.source, request.destination)
        if request.amount > request.source.starting_balance:
            raise ValueError("Conversion amount exceeds source balance available after RMDs")
        taxable = request.amount if request.taxable_amount is None else request.taxable_amount
        if taxable > request.amount:
            raise ValueError("Roth conversion taxable amount cannot exceed converted amount")
        dataset, rules = self._federal(request)
        without = calculate_federal_income_tax(request.ordinary_income, rules)
        new_income = request.ordinary_income + taxable
        with_conversion = calculate_federal_income_tax(new_income, rules)
        return self._result(
            dataset,
            RothConversionResult(
                taxable_amount=taxable,
                starting_ordinary_income=request.ordinary_income,
                ordinary_income_with_conversion=new_income,
                tax_without_conversion=without,
                tax_with_conversion=with_conversion,
                incremental_federal_ordinary_tax=(
                    with_conversion.total_federal_tax - without.total_federal_tax
                ),
            ),
        )

    def rmd(self, request: RmdInput) -> RuleResult[RmdResult]:
        dataset = self._dataset("rmd_qcd", "US-FED", request.tax_year, applicable=True)
        return self._result(dataset, self._rmd(request, RmdQcdRules.from_dataset(dataset)))

    def rmd_ytd(self, request: RmdYtdInput) -> RuleResult[tuple[YtdRmdBalance, ...]]:
        result = self.rmd(request)
        return RuleResult(
            dataset_id=result.dataset_id,
            dataset_status=result.dataset_status,
            calculation=reconcile_ytd_rmd(
                result.calculation.obligations, request.projection_start, request.payments
            ),
        )

    def qcd(self, request: QcdInput) -> RuleResult[QcdCalculationResult]:
        dataset = self._dataset("rmd_qcd", "US-FED", request.tax_year, applicable=True)
        rules = RmdQcdRules.from_dataset(dataset)
        rmd = self._rmd(request, rules)
        if request.expected_rmd is not None and request.expected_rmd != self._result(dataset, rmd):
            raise ValueError("RMD result does not match these accounts, year, and selected rules")
        result = calculate_qcd(
            request.policy,
            request.owners,
            request.accounts,
            rmd.ira,
            rules,
            request.owner_exclusion_reductions,
            distribution_date=request.distribution_date,
            available_balances=request.available_balances,
        )
        return self._result(dataset, result)

    @staticmethod
    def social_security_cash(request: SocialSecurityCashInput) -> tuple[SocialSecurityReceipt, ...]:
        return social_security_receipts(
            request.claim_date,
            request.monthly_benefit,
            request.annual_cola,
            request.start_date,
            request.end_date,
            request.receipt_lag_months,
            request.last_entitlement_month,
        )

    def social_security_tax(
        self, request: SocialSecurityTaxInput
    ) -> RuleResult[SocialSecurityTaxationResult]:
        dataset, rules = self._federal(request)
        return self._result(
            dataset,
            calculate_taxable_social_security(
                request.gross_social_security,
                request.other_provisional_income,
                rules.social_security_taxation,
            ),
        )

    def missouri_tax(self, request: MissouriTaxInput) -> RuleResult[MissouriTaxResult]:
        dataset = self._dataset("missouri_tax", "US-MO", request.tax_year)
        rules = MissouriTaxRules.from_dataset(dataset)
        return self._result(
            dataset,
            calculate_missouri_income_tax(request.owners, request.federal_income_tax, rules),
        )

    def medicare(self, request: MedicareInput) -> RuleResult[AnnualIrmaaResult]:
        dataset = self._dataset("medicare_irmaa", "US-FED", request.premium_year)
        rules = MedicareIrmaaRules.from_dataset(dataset)
        return self._result(
            dataset,
            calculate_annual_irmaa(
                rules,
                request.people,
                request.projected_tax_records,
                request.historical_tax_records,
                period_start=request.period_start,
                period_end=request.period_end,
            ),
        )

    @staticmethod
    def _rmd(request: RmdInput, rules: RmdQcdRules) -> RmdResult:
        return RmdResult(
            ira=calculate_rmd(request.tax_year, request.owners, request.accounts, rules),
            obligations=calculate_rmd_obligations(
                request.tax_year, request.owners, request.accounts, rules
            ),
        )

    def _federal(self, request: FederalRuleInput) -> tuple[RuleDataset, FederalTaxRules]:
        dataset = self._dataset("federal_tax", "US-FED", request.tax_year)
        return dataset, FederalTaxRules.from_dataset(dataset, request.filing_status)

    def _dataset(
        self, kind: str, jurisdiction: str, year: int, *, applicable: bool = False
    ) -> RuleDataset:
        load = self._provider.get_applicable_dataset if applicable else self._provider.get_dataset
        try:
            return load(kind, jurisdiction, year)
        except FileNotFoundError as error:
            raise CalculationInputError(
                "missing_rule_dataset", f"No {jurisdiction} {kind} dataset for {year}", year=year
            ) from error

    @staticmethod
    def _result[T](dataset: RuleDataset, calculation: T) -> RuleResult[T]:
        return RuleResult(
            dataset_id=dataset.dataset_id, dataset_status=dataset.status, calculation=calculation
        )
