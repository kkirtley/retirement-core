from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retirement_core.domain.opening import NonNegativeMoney


class QbiInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QualifiedBusinessInput(QbiInput):
    materially_participates: bool
    specified_service_business: bool | None = None
    wages_paid_by_business: NonNegativeMoney | None = None
    qualified_property_ubia: NonNegativeMoney | None = None


class ConfirmedQbiDeduction(QbiInput):
    amount: NonNegativeMoney
    source_id: str = Field(pattern=r"\S")


class AnnualQbiInput(QbiInput):
    qualified_businesses: dict[str, QualifiedBusinessInput] = Field(default_factory=dict)
    confirmed_deduction: ConfirmedQbiDeduction | None = None

    @model_validator(mode="after")
    def require_calculation_or_confirmation(self) -> Self:
        if self.confirmed_deduction is None and not self.qualified_businesses:
            raise ValueError("QBI requires qualified business inputs or a confirmed deduction")
        return self


class QbiDeductionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["calculated", "confirmed"]
    deduction: Decimal
    taxable_income_before_qbi: Decimal
    qualified_business_income: Decimal | None = None
    business_component: Decimal | None = None
    taxable_income_limit: Decimal | None = None
    active_business_income: Decimal | None = None
    minimum_deduction: Decimal | None = None
    dataset_id: str | None = None
    confirmed_source_id: str | None = None
