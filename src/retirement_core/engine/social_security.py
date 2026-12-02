from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from retirement_core.domain.models import validate_last_entitlement_month


class SocialSecurityReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    entitlement_month: date
    receipt_month: date
    amount: Decimal
    applied_cola_years: int


def social_security_receipts(
    claim_date: date,
    monthly_benefit: Decimal,
    annual_cola: Decimal,
    start_date: date,
    end_date: date,
    receipt_lag_months: Literal[0, 1] = 1,
    last_entitlement_month: date | None = None,
) -> tuple[SocialSecurityReceipt, ...]:
    if start_date > end_date:
        raise ValueError("Social Security receipt period is reversed")
    validate_last_entitlement_month(claim_date, last_entitlement_month)
    claim_month = claim_date.replace(day=1)
    receipts = []
    # Month starts are planning dates; exact SSA pay days are not modeled.
    index = start_date.year * 12 + start_date.month - 1
    last_index = end_date.year * 12 + end_date.month - 1
    for receipt_index in range(index, last_index + 1):
        year, month = divmod(receipt_index, 12)
        receipt = date(year, month + 1, 1)
        if receipt < start_date:
            continue
        entitlement_year, entitlement_month = divmod(receipt_index - receipt_lag_months, 12)
        if entitlement_year < claim_month.year:
            continue
        entitlement = date(entitlement_year, entitlement_month + 1, 1)
        if entitlement < claim_month:
            continue
        if last_entitlement_month is not None and entitlement > last_entitlement_month:
            break
        cola_years = entitlement.year - claim_month.year
        amount = (monthly_benefit * (1 + annual_cola) ** cola_years).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        receipts.append(
            SocialSecurityReceipt(
                entitlement_month=entitlement,
                receipt_month=receipt,
                amount=amount,
                applied_cola_years=cola_years,
            )
        )
    return tuple(receipts)
