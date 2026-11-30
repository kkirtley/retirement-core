from collections.abc import Sequence
from decimal import Decimal

from retirement_core.domain.debt import AnnualDebtResult, DebtPaymentAllocation
from retirement_core.domain.enums import TransactionType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import TransactionLedgerEntry
from retirement_core.engine.ledger import LedgerReconciliationError


def reconcile_debt_payments(
    year: int, balances: dict[str, Decimal], entries: Sequence[TransactionLedgerEntry]
) -> tuple[AnnualDebtResult, ...]:
    zero = Decimal("0")
    beginning = balances.copy()
    receipts: dict[str, list[tuple[TransactionLedgerEntry, DebtPaymentAllocation]]] = {
        key: [] for key in balances
    }
    for entry in entries:
        if entry.transaction_type is not TransactionType.DEBT_PAYMENT:
            continue
        allocation = entry.debt_payment
        if (
            allocation is None
            or allocation.debt_id not in balances
            or entry.source_account_id is None
            or entry.destination_account_id is not None
            or entry.amount != allocation.principal + allocation.interest
            or entry.spending != entry.amount
        ):
            raise LedgerReconciliationError("Debt payment does not reconcile to its cash posting")
        outstanding = balances[allocation.debt_id]
        if outstanding <= 0 or allocation.principal > outstanding:
            raise CalculationInputError(
                "debt_overpayment",
                "Debt payment exceeds remaining principal or follows payoff",
                year=year,
                source_ids=(entry.transaction_id,),
            )
        balances[allocation.debt_id] -= allocation.principal
        receipts[allocation.debt_id].append((entry, allocation))
    results = []
    for debt_id, paid in receipts.items():
        principal = sum((item.principal for _, item in paid), zero)
        interest = sum((item.interest for _, item in paid), zero)
        cash = sum((entry.amount for entry, _ in paid), zero)
        if cash != principal + interest or beginning[debt_id] - principal != balances[debt_id]:
            raise LedgerReconciliationError("Debt annual totals do not reconcile")
        results.append(
            AnnualDebtResult(
                year=year,
                debt_id=debt_id,
                beginning_principal=beginning[debt_id],
                principal_paid=principal,
                interest_paid=interest,
                cash_paid=cash,
                ending_principal=balances[debt_id],
                source_posting_ids=tuple(e.transaction_id for e, _ in paid),
            )
        )
    return tuple(results)
