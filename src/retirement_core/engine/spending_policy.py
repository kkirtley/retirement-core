from decimal import ROUND_HALF_UP, Decimal

from retirement_core.domain.models import AnnualTransactionInput
from retirement_core.domain.spending_policy import (
    AdaptiveSpendingInput,
    AnnualSpendingPolicyResult,
    SpendingAdjustment,
)


def adapt_declared_spending(
    year: int,
    transactions: list[AnnualTransactionInput],
    policy: AdaptiveSpendingInput | None,
) -> tuple[list[AnnualTransactionInput], AnnualSpendingPolicyResult | None]:
    if policy is None or policy.discretionary_transaction_ids.isdisjoint(
        transaction.id for transaction in transactions
    ):
        return transactions, None

    observed_return = policy.observed_annual_returns[year - 1]
    trigger_met = observed_return <= policy.reduce_at_or_below
    if not trigger_met:
        return transactions, AnnualSpendingPolicyResult(
            year=year,
            observed_return_year=year - 1,
            observed_return=observed_return,
            trigger_met=False,
            adjustments=(),
        )

    adjusted_transactions = []
    adjustments = []
    for transaction in transactions:
        if transaction.id not in policy.discretionary_transaction_ids:
            adjusted_transactions.append(transaction)
            continue
        amount = (transaction.amount * (1 - policy.reduction_rate)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        adjustments.append(
            SpendingAdjustment(
                transaction_id=transaction.id,
                original_amount=transaction.amount,
                applied_amount=amount,
            )
        )
        adjusted_transactions.append(transaction.model_copy(update={"amount": amount}))
    return adjusted_transactions, AnnualSpendingPolicyResult(
        year=year,
        observed_return_year=year - 1,
        observed_return=observed_return,
        trigger_met=True,
        adjustments=tuple(adjustments),
    )
