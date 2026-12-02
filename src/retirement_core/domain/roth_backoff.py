from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from retirement_core.domain.opening import NonNegativeMoney

PositiveMoney = Annotated[Decimal, Field(gt=0, decimal_places=2)]


class RothConversionBackoffInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    transaction_id: str
    fallback_amounts: frozenset[PositiveMoney] = Field(default_factory=frozenset, max_length=40)
    owner_cash_reserves: dict[str, NonNegativeMoney] = Field(min_length=1)
    federal_taxable_income_ceiling: NonNegativeMoney | None = None


class RothConversionCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    amount: NonNegativeMoney
    outcome: Literal[
        "selected",
        "insufficient_account_balance",
        "federal_taxable_income_ceiling",
        "year_end_cash_reserve",
    ]


class RothConversionBackoffResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    year: int
    transaction_id: str
    selected_amount: NonNegativeMoney
    owner_year_end_cash: dict[str, Decimal]
    candidates: tuple[RothConversionCandidate, ...]
