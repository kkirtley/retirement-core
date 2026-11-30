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


class OpeningHistory(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: str = Field(min_length=1)
    prior_year_end_balances: dict[str, Money]
    postings: tuple[OpeningPosting, ...] = ()
    income_tax_by_source: dict[str, OpeningIncomeTaxRecord] = Field(default_factory=dict)
    fully_taxable_ira_rmd_posting_ids: tuple[str, ...] | None = None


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
