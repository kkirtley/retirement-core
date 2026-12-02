from datetime import date
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Money = Annotated[Decimal, Field(decimal_places=2)]
PositiveMoney = Annotated[Decimal, Field(gt=0, decimal_places=2)]
NonNegativeMoney = Annotated[Decimal, Field(ge=0, decimal_places=2)]


class OpeningPosting(BaseModel):
    """Actual balance movement only; not a forecast or a tax classification."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1)
    posting_date: date
    amount: PositiveMoney
    source_account_id: str | None = None
    destination_account_id: str | None = None

    @model_validator(mode="after")
    def validate_sides(self) -> Self:
        if self.source_account_id == self.destination_account_id:
            raise ValueError("Opening posting needs at least one account and distinct sides")
        return self


class OpeningIncomeTaxRecord(BaseModel):
    """Pre-start amounts from a statement or payroll record, not cash postings."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: str = Field(min_length=1)
    taxable_amount: NonNegativeMoney = Decimal("0")
    federal_withholding: NonNegativeMoney = Decimal("0")
    state_withholding: NonNegativeMoney = Decimal("0")


class OpeningIraRmdDistribution(BaseModel):
    """Statement gross and the actual balance movements for a fully taxable IRA RMD."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    owner_id: str = Field(min_length=1)
    cash_posting_id: str = Field(min_length=1)
    gross_taxable: PositiveMoney
    federal_withholding_posting_id: str | None = Field(default=None, min_length=1)


class OpeningQualifiedCharitableDistribution(BaseModel):
    """Caller-confirmed qualified direct IRA-to-charity payment."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    owner_id: str = Field(min_length=1)
    posting_id: str = Field(min_length=1)


class OpeningIraActivity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rmd_distributions: tuple[OpeningIraRmdDistribution, ...] = ()
    qualified_charitable_distributions: tuple[OpeningQualifiedCharitableDistribution, ...] = ()


class OpeningHistory(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: str = Field(min_length=1)
    prior_year_end_balances: dict[str, Money]
    postings: tuple[OpeningPosting, ...] = ()
    income_tax_by_source: dict[str, OpeningIncomeTaxRecord] = Field(default_factory=dict)
    fully_taxable_ira_rmd_posting_ids: tuple[str, ...] | None = None
    ira_activity: OpeningIraActivity | None = None

    @model_validator(mode="after")
    def validate_ira_evidence(self) -> Self:
        if self.ira_activity is not None and self.fully_taxable_ira_rmd_posting_ids is not None:
            raise ValueError("Provide either ira_activity or fully_taxable_ira_rmd_posting_ids")
        return self


class OpeningAccountReconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    account_id: str
    prior_year_end_balance: Decimal
    net_activity: Decimal
    replayed_balance: Decimal
    reported_opening_balance: Decimal
    difference: Decimal


class OpeningReconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: str
    prior_year_end_date: date
    projection_start_date: date
    accounts: tuple[OpeningAccountReconciliation, ...]
    postings: tuple[OpeningPosting, ...]
    income_tax_by_source: dict[str, OpeningIncomeTaxRecord] = Field(default_factory=dict)
    ira_activity: OpeningIraActivity | None = None
