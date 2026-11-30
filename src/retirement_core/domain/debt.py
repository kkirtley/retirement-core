from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

NonNegativeMoney = Annotated[Decimal, Field(ge=0, decimal_places=2)]


class DebtInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(min_length=1)
    starting_principal: NonNegativeMoney


class DebtPaymentAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    debt_id: str
    principal: NonNegativeMoney
    interest: NonNegativeMoney


class AnnualDebtResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    year: int
    debt_id: str
    beginning_principal: Decimal
    principal_paid: Decimal
    interest_paid: Decimal
    cash_paid: Decimal
    ending_principal: Decimal
    source_posting_ids: tuple[str, ...]
