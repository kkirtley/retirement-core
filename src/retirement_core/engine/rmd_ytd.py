from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from retirement_core.domain.opening import OpeningPosting
from retirement_core.engine.rmd_qcd import RmdObligationCalculationResult


class YtdRmdPayment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    group_id: str
    owner_id: str
    posting: OpeningPosting


class YtdRmdBalance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    group_id: str
    owner_id: str
    required: Decimal
    paid: Decimal
    remaining: Decimal
    excess: Decimal
    source_posting_ids: tuple[str, ...]


def reconcile_ytd_rmd(
    obligations: RmdObligationCalculationResult,
    projection_start: date,
    payments: tuple[YtdRmdPayment, ...],
) -> tuple[YtdRmdBalance, ...]:
    if projection_start.year != obligations.tax_year:
        raise ValueError("Projection start must be in the RMD distribution year")
    groups = {row.group_id: row for row in obligations.obligations}
    retirement_accounts = {account for group in groups.values() for account in group.account_ids}
    seen: set[str] = set()
    matched: dict[str, list[OpeningPosting]] = {key: [] for key in groups}
    for payment in payments:
        posting = payment.posting
        if posting.id in seen:
            raise ValueError("A YTD RMD posting may be counted only once")
        seen.add(posting.id)
        if not date(projection_start.year, 1, 1) <= posting.posting_date < projection_start:
            raise ValueError("YTD RMD postings must precede the projection start in the same year")
        group = groups.get(payment.group_id)
        if (
            group is None
            or group.owner_id != payment.owner_id
            or posting.source_account_id not in group.account_ids
        ):
            raise ValueError("YTD RMD must match its owner and obligation account")
        if group.required_amount <= 0 or group.distribution_year != obligations.tax_year:
            raise ValueError("No current-year RMD is due for the specified obligation")
        if (
            posting.destination_account_id is None
            or posting.destination_account_id in retirement_accounts
        ):
            raise ValueError("YTD RMD audit supports cash distributions, not QCDs or rollovers")
        matched[group.group_id].append(posting)
    zero = Decimal("0")
    return tuple(
        YtdRmdBalance(
            group_id=group.group_id,
            owner_id=group.owner_id,
            required=group.required_amount,
            paid=paid,
            remaining=max(zero, group.required_amount - paid),
            excess=max(zero, paid - group.required_amount),
            source_posting_ids=tuple(item.id for item in matched[group.group_id]),
        )
        for group in obligations.obligations
        for paid in (sum((item.amount for item in matched[group.group_id]), zero),)
    )
