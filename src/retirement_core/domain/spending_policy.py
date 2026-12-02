from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from retirement_core.domain.opening import NonNegativeMoney

ReturnRate = Annotated[Decimal, Field(ge=-1)]
ReductionRate = Annotated[Decimal, Field(ge=0, le=1)]


class AdaptiveSpendingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    discretionary_transaction_ids: frozenset[str] = Field(min_length=1)
    observed_annual_returns: dict[int, ReturnRate]
    reduce_at_or_below: ReturnRate
    reduction_rate: ReductionRate


class SpendingAdjustment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    transaction_id: str
    original_amount: NonNegativeMoney
    applied_amount: NonNegativeMoney


class AnnualSpendingPolicyResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    year: int
    observed_return_year: int
    observed_return: Decimal
    trigger_met: bool
    adjustments: tuple[SpendingAdjustment, ...]
