from __future__ import annotations

from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retirement_core.domain.debt import AnnualDebtResult, DebtInput, DebtPaymentAllocation
from retirement_core.domain.enums import (
    AccountType,
    CharitableGivingMethod,
    FilingStatus,
    IncomeStopRule,
    IncomeType,
    PensionType,
    QcdAllocationMethod,
    QcdTargetMode,
    ResidencyStatus,
    RmdFirstPaymentTiming,
    RmdObligationGroupType,
    RothConversionMethod,
    SocialSecurityBenefitSubtype,
    TaxableRmdAllocationMethod,
    TransactionType,
    WorkplacePlanStatus,
    WorkplaceRmdTimingRule,
)
from retirement_core.domain.federal_liability import FederalTaxLiabilityResult
from retirement_core.domain.medicare import AnnualIrmaaResult, MedicarePlanInput
from retirement_core.domain.opening import OpeningHistory, OpeningReconciliation
from retirement_core.domain.qbi import AnnualQbiInput, QbiDeductionResult
from retirement_core.domain.roth_backoff import (
    RothConversionBackoffInput,
    RothConversionBackoffResult,
)
from retirement_core.domain.spending_policy import AdaptiveSpendingInput, AnnualSpendingPolicyResult
from retirement_core.domain.tax import AnnualFederalAgiResult

NonNegativeMoney = Annotated[Decimal, Field(ge=0, decimal_places=2)]
Percent = Annotated[Decimal, Field(ge=0, le=1)]
InvestmentReturnRate = Annotated[Decimal, Field(ge=-1)]


class PersonInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    date_of_birth: date
    retirement_date: date | None = None


class WorkplacePlanRmdInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    employer_status: WorkplacePlanStatus
    rmd_timing_rule: WorkplaceRmdTimingRule
    is_five_percent_owner: bool | None = None
    employment_end_date: date | None = None
    taxable_rmd_destination_account_id: str | None = None
    first_rmd_payment_timing: RmdFirstPaymentTiming = RmdFirstPaymentTiming.DISTRIBUTION_YEAR
    first_rmd_payment_date: date | None = Field(
        default=None,
        description=(
            "Posting date for a deferred first Traditional 401(k) RMD in dated mode. "
            "Must be in the following calendar year. Defaults to the April 1 deadline."
        ),
        examples=["2027-03-31"],
    )

    @model_validator(mode="after")
    def validate_timing_configuration(self) -> WorkplacePlanRmdInput:
        if (
            self.first_rmd_payment_date is not None
            and self.first_rmd_payment_timing is not RmdFirstPaymentTiming.DEFER_TO_FOLLOWING_YEAR
        ):
            raise ValueError("first_rmd_payment_date requires defer_to_following_year")
        if self.rmd_timing_rule is WorkplaceRmdTimingRule.LATER_OF_RETIREMENT:
            if self.employer_status is not WorkplacePlanStatus.CURRENT_EMPLOYER:
                raise ValueError("LATER_OF_RETIREMENT requires CURRENT_EMPLOYER status")
            if self.is_five_percent_owner is not False:
                raise ValueError("LATER_OF_RETIREMENT requires is_five_percent_owner=false")
        if (
            self.is_five_percent_owner is True
            and self.rmd_timing_rule is not WorkplaceRmdTimingRule.STANDARD_STATUTORY_AGE
        ):
            raise ValueError("A 5% owner must use STANDARD_STATUTORY_AGE")
        if (
            self.employer_status is WorkplacePlanStatus.FORMER_EMPLOYER
            and self.rmd_timing_rule is not WorkplaceRmdTimingRule.STANDARD_STATUTORY_AGE
        ):
            raise ValueError("FORMER_EMPLOYER plans must use STANDARD_STATUTORY_AGE")
        return self


class AccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    owner_id: str
    account_type: AccountType
    starting_balance: NonNegativeMoney
    annual_return: InvestmentReturnRate = Decimal("0")
    annual_return_overrides: dict[int, InvestmentReturnRate] = Field(default_factory=dict)
    workplace_plan_rmd: WorkplacePlanRmdInput | None = None

    @model_validator(mode="after")
    def validate_workplace_plan_rmd(self) -> AccountInput:
        if (
            self.workplace_plan_rmd is not None
            and self.account_type is not AccountType.TRADITIONAL_401K
        ):
            raise ValueError("workplace_plan_rmd is only valid for TRADITIONAL_401K accounts")
        return self


def validate_last_entitlement_month(claim_date: date, last_month: date | None) -> None:
    if last_month is not None and (last_month.day != 1 or last_month < claim_date.replace(day=1)):
        raise ValueError("Last entitlement month must be a month start on or after the claim month")


class SocialSecurityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    owner_id: str
    benefit_subtype: SocialSecurityBenefitSubtype | None = None
    claim_date: date
    monthly_benefit: NonNegativeMoney
    benefit_basis: Literal["gross"] | None = Field(
        default=None,
        description="Gross benefit before Medicare or other deductions; never net bank deposit.",
    )
    annual_cola: Percent = Decimal("0")
    receipt_lag_months: Literal[0, 1] = 1
    destination_account_id: str
    last_entitlement_month: date | None = None

    @model_validator(mode="after")
    def validate_entitlement_period(self) -> SocialSecurityInput:
        validate_last_entitlement_month(self.claim_date, self.last_entitlement_month)
        return self


class AssumptionSource(BaseModel):
    """Lightweight provenance for household-provided planning assumptions."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source_type: str | None = None
    description: str | None = None
    as_of_date: date | None = None


class W2PayrollTaxBasesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    social_security_wages: NonNegativeMoney
    medicare_wages: NonNegativeMoney


class SelfEmploymentTaxBaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    business_id: str
    net_business_profit: NonNegativeMoney

    @model_validator(mode="after")
    def validate_business_id(self) -> SelfEmploymentTaxBaseInput:
        if not self.business_id.strip():
            raise ValueError("Self-employment business_id must be nonblank")
        return self


class AnnualIncomeOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    taxable_amount: NonNegativeMoney
    spendable_cash_amount: NonNegativeMoney
    federal_income_tax_withholding: NonNegativeMoney = Decimal("0")
    state_income_tax_withholding: NonNegativeMoney = Decimal("0")
    payroll_deductions_embedded_in_cash: str | None = None
    assumption_source: AssumptionSource | None = None
    w2_payroll_tax_bases: W2PayrollTaxBasesInput | None = None
    self_employment_tax_base: SelfEmploymentTaxBaseInput | None = None


class ResolvedAnnualIncome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    income_id: str
    year: int
    owner_id: str | None = None
    income_type: IncomeType
    taxable_amount: Decimal
    spendable_cash_amount: Decimal
    federal_income_tax_withholding: Decimal
    state_income_tax_withholding: Decimal
    payroll_deductions_embedded_in_cash: str | None = None
    assumption_source: AssumptionSource | None = None
    destination_account_id: str
    w2_payroll_tax_bases: W2PayrollTaxBasesInput | None = None
    self_employment_tax_base: SelfEmploymentTaxBaseInput | None = None


class IncomeReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    receipt_date: date
    spendable_cash: NonNegativeMoney
    taxable_amount: NonNegativeMoney = Decimal("0")
    federal_withholding: NonNegativeMoney = Decimal("0")
    state_withholding: NonNegativeMoney = Decimal("0")


class IncomeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    income_type: IncomeType = IncomeType.UNSPECIFIED
    pension_type: PensionType | None = None
    owner_id: str | None = None
    annual_amount: NonNegativeMoney | None = None
    annual_taxable_amount: NonNegativeMoney | None = None
    annual_spendable_cash_amount: NonNegativeMoney | None = None
    annual_federal_income_tax_withholding: NonNegativeMoney = Decimal("0")
    annual_state_income_tax_withholding: NonNegativeMoney = Decimal("0")
    payroll_deductions_embedded_in_cash: str | None = None
    assumption_source: AssumptionSource | None = None
    annual_overrides: dict[int, AnnualIncomeOverride] = Field(default_factory=dict)
    dated_receipts: tuple[IncomeReceiptInput, ...] = ()
    start_date: date
    stop_rule: IncomeStopRule | None = None
    end_date: date | None = None
    destination_account_id: str | None = None
    taxable_federal: bool | None = None
    taxable_state: bool | None = None
    w2_payroll_tax_bases: W2PayrollTaxBasesInput | None = None
    self_employment_tax_base: SelfEmploymentTaxBaseInput | None = None

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_income(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        income_type = data.get("income_type", IncomeType.UNSPECIFIED)
        if data.get("stop_rule") is None:
            data["stop_rule"] = (
                IncomeStopRule.EXPLICIT_END_DATE
                if data.get("end_date") is not None
                else IncomeStopRule.CONTINUES_FOR_LIFE
            )
        if income_type in {
            IncomeType.PENSION.value,
            IncomeType.PENSION,
            IncomeType.W2_WAGES.value,
            IncomeType.W2_WAGES,
        }:
            data.setdefault("taxable_federal", True)
            data.setdefault("taxable_state", True)
        elif income_type in {IncomeType.VA_DISABILITY.value, IncomeType.VA_DISABILITY}:
            data.setdefault("taxable_federal", False)
            data.setdefault("taxable_state", False)
        else:
            data.setdefault("taxable_federal", True)
            data.setdefault("taxable_state", True)
        legacy_amount = data.get("annual_amount")
        if legacy_amount is not None:
            if income_type == IncomeType.TAX_EXEMPT_INTEREST.value:
                data.setdefault("annual_taxable_amount", "0")
                data.setdefault("annual_spendable_cash_amount", legacy_amount)
            elif income_type not in {IncomeType.W2_WAGES.value, IncomeType.VA_DISABILITY.value}:
                data.setdefault(
                    "annual_taxable_amount",
                    legacy_amount if data["taxable_federal"] else "0",
                )
                data.setdefault("annual_spendable_cash_amount", legacy_amount)
        return data

    @model_validator(mode="after")
    def validate_income_type(self) -> IncomeInput:
        if self.stop_rule is IncomeStopRule.EXPLICIT_END_DATE and self.end_date is None:
            raise ValueError("EXPLICIT_END_DATE requires end_date")
        if self.stop_rule is IncomeStopRule.CONTINUES_FOR_LIFE and self.end_date is not None:
            raise ValueError("CONTINUES_FOR_LIFE forbids end_date")
        if self.annual_taxable_amount is None or self.annual_spendable_cash_amount is None:
            raise ValueError(f"Income {self.id} requires taxable and spendable annual amounts")
        if self.income_type is IncomeType.W2_WAGES and (
            self.taxable_federal is not True or self.taxable_state is not True
        ):
            raise ValueError("W2_WAGES must be federally and Missouri taxable")
        if self.income_type is IncomeType.SELF_EMPLOYMENT_NET_INCOME:
            if self.owner_id is None or self.self_employment_tax_base is None:
                raise ValueError(
                    "SELF_EMPLOYMENT_NET_INCOME requires owner_id and self_employment_tax_base"
                )
            if self.annual_taxable_amount != self.self_employment_tax_base.net_business_profit:
                raise ValueError(
                    "Self-employment annual_taxable_amount must equal net business profit"
                )
            for year, override in self.annual_overrides.items():
                if override.self_employment_tax_base is None:
                    raise ValueError(
                        f"Self-employment override for {year} requires self_employment_tax_base"
                    )
                if override.taxable_amount != override.self_employment_tax_base.net_business_profit:
                    raise ValueError(
                        f"Self-employment override for {year} taxable amount must equal "
                        "net business profit"
                    )
        elif self.self_employment_tax_base is not None:
            raise ValueError(
                "self_employment_tax_base is only valid for SELF_EMPLOYMENT_NET_INCOME"
            )
        if self.income_type is not IncomeType.W2_WAGES and self.w2_payroll_tax_bases is not None:
            raise ValueError("w2_payroll_tax_bases are only valid for W2_WAGES")
        for year, override in self.annual_overrides.items():
            if self.income_type is not IncomeType.W2_WAGES and override.w2_payroll_tax_bases:
                raise ValueError(
                    f"W-2 payroll tax bases override for {year} is only valid for W2_WAGES"
                )
            if (
                self.income_type is not IncomeType.SELF_EMPLOYMENT_NET_INCOME
                and override.self_employment_tax_base
            ):
                raise ValueError(
                    f"Self-employment tax base override for {year} is only valid for "
                    "SELF_EMPLOYMENT_NET_INCOME"
                )
        if self.income_type is IncomeType.VA_DISABILITY:
            if self.taxable_federal is not False or self.taxable_state is not False:
                raise ValueError("VA_DISABILITY must be federally and Missouri exempt")
            if self.annual_taxable_amount != 0:
                raise ValueError("VA_DISABILITY taxable amount must be zero")
            if (
                self.annual_federal_income_tax_withholding != 0
                or self.annual_state_income_tax_withholding != 0
            ):
                raise ValueError("VA_DISABILITY withholding must be zero")
            for year, override in self.annual_overrides.items():
                if override.taxable_amount != 0:
                    raise ValueError(
                        f"VA_DISABILITY override for {year} taxable amount must be zero"
                    )
                if (
                    override.federal_income_tax_withholding != 0
                    or override.state_income_tax_withholding != 0
                ):
                    raise ValueError(f"VA_DISABILITY override for {year} withholding must be zero")
        return self


class AnnualQcdOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    paused: bool = False
    target_amount: NonNegativeMoney | None = None
    reason: str | None = None


class QcdPolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    annual_qcd_floor: NonNegativeMoney = Decimal("0")
    cover_owner_rmd_first: bool = False
    target_mode: QcdTargetMode = QcdTargetMode.NONE
    allocation_method: QcdAllocationMethod = QcdAllocationMethod.PROPORTIONAL_TO_OWNER_RMD
    owner_priority: list[str] = Field(default_factory=list)
    account_priority: list[str] = Field(default_factory=list)
    paused_years: set[int] = Field(default_factory=set)
    annual_overrides: dict[int, AnnualQcdOverride] = Field(default_factory=dict)


class GivingPolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_rate_after_tax_income: Percent = Decimal("0.10")
    qcd_policy: QcdPolicyInput = Field(default_factory=QcdPolicyInput)
    qcd_enabled: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_qcd_policy(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        legacy = data.get("qcd_enabled")
        nested = data.get("qcd_policy")
        if legacy is not None and nested is not None:
            nested_enabled = (
                nested.get("enabled", False)
                if isinstance(nested, dict)
                else getattr(nested, "enabled", None)
            )
            if nested_enabled is None or bool(legacy) != bool(nested_enabled):
                raise ValueError("qcd_enabled conflicts with qcd_policy.enabled")
        elif legacy is not None:
            data["qcd_policy"] = {
                "enabled": bool(legacy),
                "annual_qcd_floor": "0.00",
                "target_mode": "none",
            }
        return data


class TaxableRmdSourcePolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allocation_method: TaxableRmdAllocationMethod
    account_priority: list[str] = Field(default_factory=list)
    explicit_account_amounts: dict[int, dict[str, dict[str, NonNegativeMoney]]] = Field(
        default_factory=dict
    )


class StateResidencyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    state_code: str
    status: ResidencyStatus


class AnnualTransactionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    year: int
    posting_date: date | None = None
    transaction_type: TransactionType
    amount: NonNegativeMoney
    debt_payment: DebtPaymentAllocation | None = None
    source_account_id: str | None = None
    destination_account_id: str | None = None
    charitable_method: CharitableGivingMethod | None = None
    taxable_amount: NonNegativeMoney | None = None
    roth_conversion_method: RothConversionMethod | None = None
    income_taxable_amount: NonNegativeMoney | None = None
    federal_income_tax_withholding: NonNegativeMoney = Decimal("0")
    state_income_tax_withholding: NonNegativeMoney = Decimal("0")
    payroll_deductions_embedded_in_cash: str | None = None
    assumption_source: AssumptionSource | None = None
    rmd_obligation_group_id: str | None = None
    rmd_obligation_group_type: RmdObligationGroupType | None = None

    @model_validator(mode="after")
    def validate_tax_classification(self) -> AnnualTransactionInput:
        if self.transaction_type is TransactionType.DEBT_PAYMENT:
            if (
                self.debt_payment is None
                or self.amount <= 0
                or (self.debt_payment.principal + self.debt_payment.interest != self.amount)
            ):
                raise ValueError(
                    "Debt payment must equal its principal plus interest and be positive"
                )
        elif self.debt_payment is not None:
            raise ValueError("Debt allocation is only valid on a debt payment")
        if self.posting_date is not None and self.posting_date.year != self.year:
            raise ValueError("Transaction posting_date must match its year")
        if self.transaction_type is TransactionType.ROTH_CONVERSION:
            if self.taxable_amount is not None and self.taxable_amount > self.amount:
                raise ValueError("Roth conversion taxable amount cannot exceed converted amount")
            return self
        if self.taxable_amount is not None or self.roth_conversion_method is not None:
            raise ValueError("Conversion tax fields are only valid for Roth conversions")
        return self


def _validate_adaptive_spending(
    policy: AdaptiveSpendingInput, transactions: list[AnnualTransactionInput]
) -> None:
    selected = [item for item in transactions if item.id in policy.discretionary_transaction_ids]
    ids = {item.id for item in selected}
    if (
        ids != policy.discretionary_transaction_ids
        or len(ids) != len(selected)
        or any(item.transaction_type is not TransactionType.SPENDING for item in selected)
    ):
        raise ValueError("Adaptive spending requires unique IDs of declared spending transactions")
    if any(item.year - 1 not in policy.observed_annual_returns for item in selected):
        raise ValueError("Adaptive spending requires the observed prior-year return for each year")


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: str = "1.0"
    household_name: str
    filing_status: FilingStatus
    filing_status_by_year: dict[int, FilingStatus] = Field(default_factory=dict)
    federal_filer_by_year: dict[int, str] = Field(default_factory=dict)
    qbi_by_year: dict[int, AnnualQbiInput] = Field(default_factory=dict)
    start_date: date
    end_date: date
    opening_history: OpeningHistory | None = None
    debts: tuple[DebtInput, ...] = ()
    people: list[PersonInput]
    accounts: list[AccountInput]
    social_security: list[SocialSecurityInput] = Field(default_factory=list)
    income: list[IncomeInput] = Field(default_factory=list)
    transactions: list[AnnualTransactionInput] = Field(default_factory=list)
    giving_policy: GivingPolicyInput = Field(default_factory=GivingPolicyInput)
    adaptive_spending: AdaptiveSpendingInput | None = None
    roth_conversion_backoff: RothConversionBackoffInput | None = None
    federal_tax_payment_account_id: str | None = None
    state_residency: StateResidencyInput | None = None
    missouri_tax_payment_account_id: str | None = None
    medicare: MedicarePlanInput | None = None
    taxable_rmd_destination_account_by_owner: dict[str, str] = Field(default_factory=dict)
    taxable_rmd_source_policy: TaxableRmdSourcePolicyInput | None = None
    rmd_qcd_payment_dates_by_year: dict[int, date] = Field(default_factory=dict)
    allow_negative_cash_balance: bool = False
    metadata: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_plan_schedule(self) -> PlanInput:
        if self.adaptive_spending is not None:
            _validate_adaptive_spending(self.adaptive_spending, self.transactions)
        debt_ids = {debt.id for debt in self.debts}
        if len(debt_ids) != len(self.debts):
            raise ValueError("Debt IDs must be unique")
        if any(
            item.debt_payment is not None and item.debt_payment.debt_id not in debt_ids
            for item in self.transactions
        ):
            raise ValueError("Debt payments must reference a known debt")
        if self.start_date > self.end_date:
            raise ValueError("Plan start_date cannot follow end_date")
        if any(
            day.year != year or not self.start_date <= day <= self.end_date
            for year, day in self.rmd_qcd_payment_dates_by_year.items()
        ):
            raise ValueError("Each RMD/QCD payment date must match its year and be within the plan")
        if any(
            year < self.start_date.year or year > self.end_date.year for year in self.qbi_by_year
        ):
            raise ValueError("QBI years must be inside the projection")
        people = {person.id: person for person in self.people}
        if len(people) != len(self.people):
            raise ValueError("Person IDs must be unique")
        accounts = {account.id: account for account in self.accounts}
        self_employment_by_owner: dict[str, str] = {}
        for account in self.accounts:
            invalid_years = sorted(
                year
                for year in account.annual_return_overrides
                if year < self.start_date.year or year > self.end_date.year
            )
            if invalid_years:
                raise ValueError(
                    f"Account {account.id} annual_return_overrides outside projection range: "
                    f"{', '.join(str(year) for year in invalid_years)}"
                )
        for income in self.income:
            if income.income_type is IncomeType.SELF_EMPLOYMENT_NET_INCOME:
                if income.destination_account_id is None:
                    raise ValueError(
                        f"Self-employment income {income.id} requires a destination cash account"
                    )
                owner_id = income.owner_id or ""
                if owner_id not in people:
                    raise ValueError(
                        f"Self-employment income {income.id} references an unknown owner {owner_id}"
                    )
                destination_account = accounts.get(income.destination_account_id)
                if (
                    destination_account is None
                    or destination_account.account_type is not AccountType.CASH
                ):
                    raise ValueError(
                        f"Self-employment income {income.id} requires an existing cash "
                        "destination account"
                    )
                previous = self_employment_by_owner.get(owner_id)
                if previous is not None:
                    raise ValueError(
                        "Only one self-employment business is supported per owner: "
                        f"{previous}, {income.id}"
                    )
                self_employment_by_owner[owner_id] = income.id
            if income.stop_rule is IncomeStopRule.OWNER_RETIREMENT_DATE:
                owner = people.get(income.owner_id or "")
                if owner is None or owner.retirement_date is None:
                    raise ValueError(
                        f"Income {income.id} OWNER_RETIREMENT_DATE requires "
                        "an owner retirement_date"
                    )
            partial_first_year_source = (
                (self.start_date.month != 1 or self.start_date.day != 1)
                and income.start_date < self.start_date
                and income_active_on(income, self.start_date, people)
            )
            if partial_first_year_source:
                override = income.annual_overrides.get(self.start_date.year)
                if override is None:
                    raise ValueError(
                        f"Income {income.id} requires an annual override for partial "
                        f"first projection year {self.start_date.year}"
                    )
                if (
                    income.income_type is IncomeType.SELF_EMPLOYMENT_NET_INCOME
                    and override.self_employment_tax_base is None
                ):
                    raise ValueError(
                        f"Self-employment income {income.id} requires an annual tax-base "
                        f"override for partial first projection year {self.start_date.year}"
                    )
        if self.roth_conversion_backoff is not None:
            self._validate_conversion_backoff(self.roth_conversion_backoff)
        self._validate_filing_years(set(people))
        self._validate_benefit_periods()
        return self

    def has_self_employment_for(self, year: int) -> bool:
        period_start = max(self.start_date, date(year, 1, 1))
        period_end = min(self.end_date, date(year, 12, 31))
        people = {person.id: person for person in self.people}
        return any(
            income.income_type is IncomeType.SELF_EMPLOYMENT_NET_INCOME
            and (first_day := max(period_start, income.start_date)) <= period_end
            and income_active_on(income, first_day, people)
            for income in self.income
        )

    def filing_status_for(self, year: int) -> FilingStatus:
        return self.filing_status_by_year.get(year, self.filing_status)

    def federal_filer_for(self, year: int) -> str | None:
        if self.filing_status_for(year) is not FilingStatus.SINGLE:
            return None
        if len(self.people) == 1:
            return self.people[0].id
        return self.federal_filer_by_year.get(year)

    def _validate_filing_years(self, people: set[str]) -> None:
        years = range(self.start_date.year, self.end_date.year + 1)
        if (self.filing_status_by_year.keys() | self.federal_filer_by_year.keys()) - set(years):
            raise ValueError("Filing status and filer overrides must be inside the projection")
        if any(
            self.filing_status_for(year) is not FilingStatus.SINGLE or owner not in people
            for year, owner in self.federal_filer_by_year.items()
        ):
            raise ValueError("A federal filer override requires single status and a known person")
        if any(
            self.filing_status_for(year) is FilingStatus.SINGLE
            and self.federal_filer_for(year) is None
            for year in years
        ):
            raise ValueError("Single filing requires one identified federal filer for that year")

    def _validate_benefit_periods(self) -> None:
        bounded_owners = {
            item.owner_id
            for item in self.social_security
            if item.last_entitlement_month is not None
            or item.benefit_subtype
            in {
                SocialSecurityBenefitSubtype.SPOUSAL,
                SocialSecurityBenefitSubtype.SURVIVOR,
            }
        }
        for owner in bounded_owners:
            periods = sorted(
                (item for item in self.social_security if item.owner_id == owner),
                key=lambda item: item.claim_date,
            )
            if any(
                first.last_entitlement_month is None
                or first.last_entitlement_month >= following.claim_date.replace(day=1)
                for first, following in pairwise(periods)
            ):
                raise ValueError("Confirmed Social Security benefit periods for one owner overlap")

    def _validate_conversion_backoff(self, policy: RothConversionBackoffInput) -> None:
        matches = [item for item in self.transactions if item.id == policy.transaction_id]
        if len(matches) != 1 or matches[0].transaction_type is not TransactionType.ROTH_CONVERSION:
            raise ValueError("Conversion backoff requires one declared Roth conversion transaction")
        conversion = matches[0]
        if conversion.amount <= 0 or (
            conversion.taxable_amount is not None and conversion.taxable_amount != conversion.amount
        ):
            raise ValueError("Conversion backoff requires a positive, fully taxable conversion")
        if any(amount >= conversion.amount for amount in policy.fallback_amounts):
            raise ValueError("Fallback conversion amounts must be below the requested amount")
        if not self.start_date.year <= conversion.year <= self.end_date.year or (
            self.end_date < date(conversion.year, 12, 31)
        ):
            raise ValueError(
                "Conversion backoff requires a projection through the conversion year-end"
            )
        cash_owners = {
            account.owner_id
            for account in self.accounts
            if account.account_type is AccountType.CASH
        }
        owners = {person.id for person in self.people} & cash_owners
        if policy.owner_cash_reserves.keys() - owners:
            raise ValueError("Cash reserve owners must each have a plan cash account")


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reporting_frequency: str = "annual"
    persist_results: bool = True
    scenario_id: str = "baseline"
    transaction_timing: Literal["annual", "dated"] = "annual"


class ProjectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: PlanInput
    options: RunOptions = Field(default_factory=RunOptions)


class AnnualAccountResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int
    account_id: str
    beginning_balance: Decimal
    investment_return: Decimal
    contributions: Decimal = Decimal("0")
    transfers_in: Decimal = Decimal("0")
    withdrawals: Decimal = Decimal("0")
    transfers_out: Decimal = Decimal("0")
    roth_conversions: Decimal = Decimal("0")
    qcd: Decimal = Decimal("0")
    growth_period_start: date | None = None
    growth_period_end: date | None = None
    growth_fraction: Decimal | None = None
    annual_return_applied: Decimal | None = None
    annual_return_source: Literal["default", "annual_override"] | None = None
    ending_balance: Decimal


class AnnualHouseholdResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int
    gross_income: Decimal
    taxes: Decimal = Field(
        description="Additional cash tax payments only; excludes withholding and refunds."
    )
    total_federal_liability: Decimal = Decimal("0")
    total_missouri_liability: Decimal = Decimal("0")
    federal_withholding: Decimal = Decimal("0")
    missouri_withholding: Decimal = Decimal("0")
    federal_tax_payment: Decimal = Decimal("0")
    missouri_tax_payment: Decimal = Decimal("0")
    federal_tax_refund: Decimal = Decimal("0")
    missouri_tax_refund: Decimal = Decimal("0")
    after_tax_income: Decimal
    giving_target: Decimal
    spending: Decimal
    contributions: Decimal = Decimal("0")
    cash_withdrawals: Decimal = Decimal("0")
    medicare_costs: Decimal = Decimal("0")
    cash_surplus: Decimal
    adaptive_spending: AnnualSpendingPolicyResult | None = None
    federal_agi_result: AnnualFederalAgiResult | None = None
    federal_tax_result: FederalIncomeTaxResult | None = None
    qbi_deduction: QbiDeductionResult | None = None
    federal_tax_liability_result: FederalTaxLiabilityResult | None = None
    social_security_benefits: tuple[AnnualSocialSecurityBenefit, ...] = ()
    social_security_taxation: SocialSecurityTaxationResult | None = None
    rmd_qcd_result: AnnualRmdQcdResult | None = None
    missouri_tax_result: MissouriTaxResult | None = None
    irmaa_result: AnnualIrmaaResult | None = None
    resolved_income: tuple[ResolvedAnnualIncome, ...] = ()


class AnnualRmdAccountResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    owner_id: str
    source_account_id: str
    prior_year_end_balance: Decimal
    divisor: Decimal | None
    gross_rmd: Decimal
    qcd: Decimal
    taxable_rmd: Decimal
    destination_account_id: str | None


class AnnualRmdOwnerResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    owner_id: str
    gross_rmd: Decimal
    qcd: Decimal
    taxable_rmd: Decimal
    rmd_satisfied_by_qcd: Decimal = Decimal("0")
    destination_account_id: str | None
    accounts: tuple[AnnualRmdAccountResult, ...]


class AnnualRmdQcdResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    year: int
    rule_dataset_id: str
    configured_qcd_target: Decimal
    gross_rmd: Decimal
    qcd: Decimal
    taxable_rmd: Decimal
    qcd_capacity_shortfall: Decimal
    owners: tuple[AnnualRmdOwnerResult, ...]
    warnings: tuple[str, ...] = ()
    gross_ira_rmd: Decimal = Decimal("0")
    taxable_ira_rmd: Decimal = Decimal("0")
    gross_traditional_401k_rmd: Decimal = Decimal("0")
    taxable_traditional_401k_rmd: Decimal = Decimal("0")
    aggregate_gross_rmd: Decimal = Decimal("0")
    aggregate_taxable_rmd: Decimal = Decimal("0")
    obligation_groups: tuple[AnnualRmdObligationGroupResult, ...] = ()


class AnnualRmdObligationGroupResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    group_id: str
    group_type: RmdObligationGroupType
    owner_id: str
    account_ids: tuple[str, ...]
    prior_year_end_balances: dict[str, Decimal]
    balance_date: date
    distribution_year: int | None
    payment_deadline: date | None
    divisor: Decimal | None
    required_amount: Decimal
    ytd_paid: Decimal = Decimal("0")
    taxable_amount: Decimal
    rule_dataset_id: str
    timing_rule: str
    timing_provenance: str
    payment_date: date | None = Field(
        default=None, description="Actual modeled posting date for a dated workplace RMD."
    )
    payment_status: Literal["pending", "paid_on_time", "paid_late"] | None = Field(
        default=None,
        description=(
            "Status of a positive dated workplace obligation. Pending means no payment "
            "posted through the result period. The deadline is inclusive."
        ),
    )


class AnnualSocialSecurityBenefit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: str
    owner_id: str
    benefit_subtype: SocialSecurityBenefitSubtype | None
    monthly_benefit: Decimal
    months_received: int
    gross_benefit: Decimal
    benefit_period_start: date | None = None
    benefit_period_end: date | None = None
    first_receipt_month: date | None = None
    last_receipt_month: date | None = None
    applied_cola_years: int = 0


class SocialSecurityTaxationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provisional_income_scope: Literal["currently_modeled_supported_sources_only"] = (
        "currently_modeled_supported_sources_only"
    )
    gross_social_security: Decimal
    half_social_security: Decimal
    other_provisional_income: Decimal
    provisional_income: Decimal
    base_amount: Decimal
    adjusted_base_amount: Decimal
    taxable_social_security: Decimal
    maximum_taxable_social_security: Decimal


class FederalBracketTax(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    lower_bound: Decimal
    upper_bound: Decimal | None
    rate: Decimal
    income_taxed: Decimal
    tax: Decimal


class FederalMarginalBracket(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    lower_bound: Decimal
    upper_bound: Decimal | None
    rate: Decimal


class FederalIncomeTaxResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    gross_income: Decimal
    standard_deduction: Decimal
    taxable_income: Decimal
    tax_by_bracket: tuple[FederalBracketTax, ...]
    total_federal_tax: Decimal
    marginal_bracket: FederalMarginalBracket | None


class MissouriOwnerTaxResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    owner_id: str
    missouri_agi: Decimal
    income_percentage: Decimal
    taxable_income: Decimal
    tax: Decimal


class MissouriTaxResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    dataset_id: str
    dataset_version: str
    gross_income_basis: Decimal
    social_security_subtraction: Decimal
    public_pension_subtraction: Decimal
    private_retirement_subtraction: Decimal
    federal_tax_deduction: Decimal
    standard_deduction: Decimal
    total_adjustments_and_subtractions: Decimal
    taxable_income: Decimal
    total_tax: Decimal
    owners: tuple[MissouriOwnerTaxResult, ...]


class TransactionLedgerEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    transaction_id: str
    year: int
    posting_date: date | None = None
    is_opening_actual: bool = False
    transaction_type: TransactionType
    amount: NonNegativeMoney
    debt_payment: DebtPaymentAllocation | None = None
    source_account_id: str | None = None
    destination_account_id: str | None = None
    charitable_method: CharitableGivingMethod | None = None
    spendable_income: Decimal = Decimal("0")
    cash_withdrawal: Decimal = Decimal("0")
    spending: Decimal = Decimal("0")
    contribution: Decimal = Decimal("0")
    federal_tax_payment: Decimal = Decimal("0")
    federal_tax_refund: Decimal = Decimal("0")
    federal_income_tax_withholding: Decimal = Decimal("0")
    taxable_ordinary_income: Decimal = Decimal("0")
    missouri_tax_payment: Decimal = Decimal("0")
    missouri_tax_refund: Decimal = Decimal("0")
    state_income_tax_withholding: Decimal = Decimal("0")
    medicare_payment: Decimal = Decimal("0")
    taxable_amount: Decimal | None = None
    roth_conversion_method: RothConversionMethod | None = None
    rmd_obligation_group_id: str | None = None
    rmd_obligation_group_type: RmdObligationGroupType | None = None


def income_active_on(
    income: IncomeInput,
    on_date: date,
    people: dict[str, PersonInput],
) -> bool:
    if on_date < income.start_date:
        return False
    if income.stop_rule is IncomeStopRule.EXPLICIT_END_DATE:
        return income.end_date is not None and on_date <= income.end_date
    if income.stop_rule is IncomeStopRule.OWNER_RETIREMENT_DATE:
        owner = people.get(income.owner_id or "")
        return (
            owner is not None
            and owner.retirement_date is not None
            and on_date <= owner.retirement_date
        )
    return True


class ProjectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine_version: str
    plan_schema_version: str
    scenario_id: str
    opening_reconciliation: OpeningReconciliation | None = None
    roth_conversion_backoff: RothConversionBackoffResult | None = None
    annual_debts: tuple[AnnualDebtResult, ...] = ()
    annual_accounts: list[AnnualAccountResult]
    annual_household: list[AnnualHouseholdResult]
    transactions: list[TransactionLedgerEntry] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    provenance: dict[str, str] = Field(default_factory=dict)
