from datetime import date
from decimal import Decimal

from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.opening import (
    OpeningAccountReconciliation,
    OpeningHistory,
    OpeningReconciliation,
)
from retirement_core.engine.ledger import RECONCILIATION_TOLERANCE


def reconcile_opening(
    start: date, balances: dict[str, Decimal], history: OpeningHistory
) -> OpeningReconciliation:
    if start.year == 1:
        raise ValueError("Opening reconciliation requires a representable prior year")
    prior = history.prior_year_end_balances
    if prior.keys() != balances.keys():
        raise CalculationInputError(
            "opening_account_mismatch", "Prior-year balances must cover exactly the plan accounts"
        )
    net = dict.fromkeys(balances, Decimal("0"))
    postings = tuple(sorted(history.postings, key=lambda item: item.posting_date))
    seen: set[str] = set()
    for item in postings:
        if item.id in seen:
            raise CalculationInputError(
                "duplicate_opening_posting", "Opening posting IDs must be unique"
            )
        seen.add(item.id)
        if not date(start.year, 1, 1) <= item.posting_date < start:
            raise CalculationInputError(
                "opening_posting_outside_window",
                "Opening postings must be in the projection year and before its start date",
                year=start.year,
                source_ids=(item.id,),
            )
        for account_id, change in (
            (item.source_account_id, -item.amount),
            (item.destination_account_id, item.amount),
        ):
            if account_id is None:
                continue
            if account_id not in net:
                raise CalculationInputError(
                    "unknown_opening_account",
                    "Opening posting references an unknown account",
                    source_ids=(item.id,),
                )
            net[account_id] += change
    rows = []
    for account_id, supplied in sorted(balances.items()):
        expected = prior[account_id] + net[account_id]
        difference = supplied - expected
        if abs(difference) > RECONCILIATION_TOLERANCE:
            raise CalculationInputError(
                "opening_balance_mismatch",
                f"Opening balance does not reconcile for {account_id}",
                year=start.year,
                source_ids=(account_id,),
            )
        rows.append(
            OpeningAccountReconciliation(
                account_id=account_id,
                prior_year_end_balance=prior[account_id],
                net_activity=net[account_id],
                replayed_balance=expected,
                reported_opening_balance=supplied,
                difference=difference,
            )
        )
    return OpeningReconciliation(
        source_id=history.source_id,
        prior_year_end_date=date(start.year - 1, 12, 31),
        projection_start_date=start,
        accounts=tuple(rows),
        postings=postings,
        income_tax_by_source=history.income_tax_by_source,
    )
