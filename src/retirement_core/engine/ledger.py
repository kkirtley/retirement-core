from collections.abc import Mapping, Sequence
from decimal import Decimal

from retirement_core.domain.enums import AccountType, RmdObligationGroupType, TransactionType
from retirement_core.domain.models import (
    AccountInput,
    AnnualAccountResult,
    AnnualRmdQcdResult,
    IncomeReceiptInput,
    TransactionLedgerEntry,
)
from retirement_core.domain.opening import OpeningIncomeTaxRecord

RECONCILIATION_TOLERANCE = Decimal("0.01")


class LedgerReconciliationError(RuntimeError):
    """An internal ledger invariant failed after transaction posting."""


def reconcile_postings(
    accounts: Mapping[str, AccountInput],
    beginning: Mapping[str, Decimal],
    growth: Mapping[str, Decimal],
    ending: Mapping[str, Decimal],
    entries: Sequence[TransactionLedgerEntry],
    household_cash_flow: Decimal,
) -> None:
    """Replay postings without using the account activity or household rollups."""
    replayed = {account_id: beginning[account_id] + growth[account_id] for account_id in accounts}
    cash_ids = {
        account_id for account_id, a in accounts.items() if a.account_type is AccountType.CASH
    }
    cash_adjustments = sum((growth[account_id] for account_id in cash_ids), Decimal("0"))
    for entry in entries:
        source = entry.source_account_id
        destination = entry.destination_account_id
        if source is not None:
            replayed[source] -= entry.amount
        if destination is not None:
            replayed[destination] += entry.amount
        if entry.transaction_type is TransactionType.TRANSFER:
            if source in cash_ids:
                cash_adjustments -= entry.amount
            if destination in cash_ids:
                cash_adjustments += entry.amount
        elif entry.transaction_type is TransactionType.CHARITABLE_GIVING and source not in cash_ids:
            cash_adjustments += entry.spending
    for account_id, expected in replayed.items():
        if abs(expected - ending[account_id]) > RECONCILIATION_TOLERANCE:
            raise LedgerReconciliationError(
                f"Account {account_id} does not reconcile to ledger postings"
            )
    posted_cash_change = sum((ending[a] - beginning[a] for a in cash_ids), Decimal("0"))
    if abs(posted_cash_change - household_cash_flow - cash_adjustments) > RECONCILIATION_TOLERANCE:
        raise LedgerReconciliationError("Household cash flow does not reconcile to cash accounts")


def reconcile_tax_settlement(
    liability: Decimal, withholding: Decimal, payment: Decimal, refund: Decimal
) -> None:
    if (payment > 0 and refund > 0) or liability != withholding + payment - refund:
        raise LedgerReconciliationError(
            "Tax liability does not reconcile to withholding and settlement"
        )


def reconcile_rmd_postings(
    result: AnnualRmdQcdResult,
    entries: Sequence[TransactionLedgerEntry],
    accounts: Mapping[str, AccountInput],
) -> None:
    owner_offsets = {row.owner_id: row.rmd_satisfied_by_qcd for row in result.owners}
    groups = {group.group_id: group for group in result.obligation_groups}
    rmd_paid: dict[str, Decimal] = {}
    qcd_paid: dict[str, Decimal] = {}
    for entry in entries:
        if entry.transaction_type is TransactionType.RMD_DISTRIBUTION:
            group_id = entry.rmd_obligation_group_id or ""
            group = groups.get(group_id)
            if group is None or entry.source_account_id not in group.account_ids:
                raise LedgerReconciliationError("RMD was posted outside its obligation group")
            rmd_paid[group_id] = rmd_paid.get(group_id, Decimal("0")) + entry.amount
        elif entry.charitable_method == "qcd" and entry.source_account_id is not None:
            owner_id = accounts[entry.source_account_id].owner_id
            qcd_paid[owner_id] = qcd_paid.get(owner_id, Decimal("0")) + entry.amount
    if sum(qcd_paid.values(), Decimal("0")) != result.qcd:
        raise LedgerReconciliationError("QCD totals do not reconcile to posted gifts")
    for group in groups.values():
        if group.payment_status == "pending":
            if (
                group.group_type is not RmdObligationGroupType.TRADITIONAL_401K_PLAN
                or group.group_id in rmd_paid
                or group.payment_date is not None
                or group.taxable_amount != 0
                or group.ytd_paid != 0
            ):
                raise LedgerReconciliationError("Pending workplace RMD contains a payment")
            continue
        offset = (
            owner_offsets.get(group.owner_id, Decimal("0"))
            if group.group_type is RmdObligationGroupType.IRA_OWNER_AGGREGATE
            else Decimal("0")
        )
        if offset > qcd_paid.get(group.owner_id, Decimal("0")):
            raise LedgerReconciliationError("RMD offset exceeds QCD posted for the owner")
        if (
            abs(
                group.required_amount
                - min(group.required_amount, group.ytd_paid)
                - rmd_paid.get(group.group_id, Decimal("0"))
                - offset
            )
            > RECONCILIATION_TOLERANCE
        ):
            raise LedgerReconciliationError(f"RMD obligation {group.group_id} does not reconcile")


def reconcile_account(result: AnnualAccountResult) -> None:
    expected = (
        result.beginning_balance
        + result.investment_return
        + result.contributions
        + result.transfers_in
        - result.withdrawals
        - result.transfers_out
    )
    if abs(expected - result.ending_balance) > RECONCILIATION_TOLERANCE:
        raise ValueError(
            f"Account {result.account_id} failed reconciliation for {result.year}: "
            f"expected {expected}, actual {result.ending_balance}"
        )


def reconcile_household_cash(
    spendable_income: Decimal,
    cash_withdrawals: Decimal,
    spending: Decimal,
    contributions: Decimal,
    cash_surplus: Decimal,
    federal_tax: Decimal = Decimal("0"),
    missouri_tax: Decimal = Decimal("0"),
    federal_tax_refunds: Decimal = Decimal("0"),
    missouri_tax_refunds: Decimal = Decimal("0"),
    medicare_costs: Decimal = Decimal("0"),
) -> None:
    expected = (
        spendable_income
        + cash_withdrawals
        + federal_tax_refunds
        + missouri_tax_refunds
        - spending
        - contributions
        - federal_tax
        - missouri_tax
        - medicare_costs
    )
    if abs(expected - cash_surplus) > RECONCILIATION_TOLERANCE:
        raise ValueError(
            f"Household cash flow failed reconciliation: expected {expected}, actual {cash_surplus}"
        )


def dated_income_totals(
    receipts: Sequence[IncomeReceiptInput], prior: OpeningIncomeTaxRecord | None
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    zero = Decimal("0")
    return (
        sum((item.spendable_cash for item in receipts), zero),
        sum((item.taxable_amount for item in receipts), zero)
        + (prior.taxable_amount if prior else zero),
        sum((item.federal_withholding for item in receipts), zero)
        + (prior.federal_withholding if prior else zero),
        sum((item.state_withholding for item in receipts), zero)
        + (prior.state_withholding if prior else zero),
    )


def calculate_growth(
    balance: Decimal,
    annual_return: Decimal,
    growth_fraction: Decimal = Decimal("1"),
) -> Decimal:
    return (balance * annual_return * growth_fraction).quantize(Decimal("0.01"))
