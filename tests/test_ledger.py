from decimal import Decimal

import pytest

from retirement_core.domain.enums import AccountType, TransactionType
from retirement_core.domain.models import AccountInput, AnnualAccountResult, TransactionLedgerEntry
from retirement_core.engine.ledger import (
    LedgerReconciliationError,
    reconcile_account,
    reconcile_postings,
    reconcile_tax_settlement,
)


def test_account_reconciles() -> None:
    row = AnnualAccountResult(
        year=2033,
        account_id="roth",
        beginning_balance=Decimal("100.00"),
        investment_return=Decimal("6.00"),
        ending_balance=Decimal("106.00"),
    )
    reconcile_account(row)


def test_account_reconciliation_fails() -> None:
    row = AnnualAccountResult(
        year=2033,
        account_id="roth",
        beginning_balance=Decimal("100.00"),
        investment_return=Decimal("6.00"),
        ending_balance=Decimal("105.00"),
    )
    with pytest.raises(ValueError):
        reconcile_account(row)


def test_posting_replay_detects_mismatches_independent_of_rollups() -> None:
    account = AccountInput(
        id="cash", owner_id="person", account_type=AccountType.CASH, starting_balance=Decimal("100")
    )
    entry = TransactionLedgerEntry(
        transaction_id="spend",
        year=2026,
        transaction_type=TransactionType.SPENDING,
        amount=Decimal("50"),
        source_account_id="cash",
        spending=Decimal("50"),
    )
    for ending, cash_flow, message in [("51", "-50", "Account"), ("50", "-49", "Household")]:
        with pytest.raises(LedgerReconciliationError, match=message):
            reconcile_postings(
                {"cash": account},
                {"cash": Decimal("100")},
                {"cash": Decimal("0")},
                {"cash": Decimal(ending)},
                [entry],
                Decimal(cash_flow),
            )


def test_tax_liability_must_match_withholding_and_net_settlement() -> None:
    reconcile_tax_settlement(Decimal("20"), Decimal("50"), Decimal("0"), Decimal("30"))
    with pytest.raises(LedgerReconciliationError, match="Tax liability"):
        reconcile_tax_settlement(Decimal("20"), Decimal("50"), Decimal("0"), Decimal("29"))
