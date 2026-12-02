from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from retirement_core.domain.enums import AccountType, CharitableGivingMethod, TransactionType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import AccountInput, TransactionLedgerEntry
from retirement_core.domain.opening import (
    OpeningAccountReconciliation,
    OpeningHistory,
    OpeningIraRmdDistribution,
    OpeningPosting,
    OpeningReconciliation,
)
from retirement_core.engine.ledger import RECONCILIATION_TOLERANCE
from retirement_core.engine.rmd_qcd import (
    RmdObligationCalculationResult,
    RmdOwnerInput,
    is_qcd_age_eligible,
)
from retirement_core.engine.rmd_ytd import YtdRmdPayment, reconcile_ytd_rmd
from retirement_core.rules.rmd_qcd import RmdQcdRules


@dataclass(frozen=True)
class OpeningIraTaxActivity:
    tax_entries: tuple[TransactionLedgerEntry, ...]
    rmd_paid_by_owner: dict[str, Decimal]
    qcd_by_owner: dict[str, Decimal]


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
        ira_activity=history.ira_activity,
    )


def reconcile_opening_ira_tax_activity(
    start: date,
    history: OpeningHistory,
    accounts: dict[str, AccountInput],
    owners: tuple[RmdOwnerInput, ...],
    obligations: RmdObligationCalculationResult,
    rules: RmdQcdRules,
) -> OpeningIraTaxActivity:
    """Classify already-replayed IRA debits for annual RMD and federal tax calculations."""
    postings = {item.id: item for item in history.postings}
    claimed: set[str] = set()

    def claim(posting_id: str) -> OpeningPosting:
        if posting_id in claimed:
            raise CalculationInputError(
                "duplicate_opening_ira_evidence",
                "An opening IRA posting may be classified only once",
                year=start.year,
                source_ids=(posting_id,),
            )
        if posting_id not in postings:
            raise CalculationInputError(
                "unknown_opening_ira_posting",
                "Opening IRA evidence must reference a reconciled posting",
                year=start.year,
                source_ids=(posting_id,),
            )
        claimed.add(posting_id)
        return postings[posting_id]

    activity = history.ira_activity
    evidence: list[tuple[str, OpeningIraRmdDistribution | None]] = (
        [(item.cash_posting_id, item) for item in activity.rmd_distributions]
        if activity is not None
        else [(key, None) for key in history.fully_taxable_ira_rmd_posting_ids or ()]
    )
    payments = []
    tax_entries = []
    for posting_id, record in evidence:
        cash = claim(posting_id)
        source = accounts.get(cash.source_account_id or "")
        destination = accounts.get(cash.destination_account_id or "")
        if (
            source is None
            or source.account_type is not AccountType.TRADITIONAL_IRA
            or destination is None
            or destination.account_type is not AccountType.CASH
            or (record is not None and record.owner_id != source.owner_id)
        ):
            raise CalculationInputError(
                "invalid_opening_ira_distribution",
                "YTD RMD must reference a reconciled Traditional IRA to cash posting "
                "for the specified owner",
                year=start.year,
                source_ids=(posting_id,),
            )
        withholding = Decimal("0")
        if record is not None and record.federal_withholding_posting_id is not None:
            withheld = claim(record.federal_withholding_posting_id)
            if (
                withheld.source_account_id != source.id
                or withheld.destination_account_id is not None
                or withheld.posting_date != cash.posting_date
            ):
                raise CalculationInputError(
                    "invalid_opening_ira_withholding",
                    "Federal withholding must be a same-date debit from the distribution IRA",
                    year=start.year,
                    source_ids=(posting_id, withheld.id),
                )
            withholding = withheld.amount
        gross = record.gross_taxable if record is not None else cash.amount
        if gross != cash.amount + withholding:
            raise CalculationInputError(
                "opening_ira_gross_mismatch",
                "Gross taxable IRA distribution must equal net cash plus federal withholding",
                year=start.year,
                source_ids=(posting_id,),
            )
        group_id = f"ira:{source.owner_id}"
        payments.append(
            YtdRmdPayment(
                group_id=group_id,
                owner_id=source.owner_id,
                posting=cash.model_copy(update={"amount": gross}),
            )
        )
        tax_entries.append(
            TransactionLedgerEntry(
                transaction_id=posting_id,
                year=start.year,
                posting_date=cash.posting_date,
                is_opening_actual=True,
                transaction_type=TransactionType.RMD_DISTRIBUTION,
                amount=gross,
                source_account_id=source.id,
                taxable_ordinary_income=gross,
                federal_income_tax_withholding=withholding,
                rmd_obligation_group_id=group_id,
            )
        )

    qcd_by_owner: dict[str, Decimal] = {}
    owners_by_id = {owner.owner_id: owner for owner in owners}
    if activity is not None:
        for gift in activity.qualified_charitable_distributions:
            posting = claim(gift.posting_id)
            source = accounts.get(posting.source_account_id or "")
            owner = owners_by_id.get(gift.owner_id)
            if (
                owner is None
                or source is None
                or source.account_type is not AccountType.TRADITIONAL_IRA
                or source.account_type not in rules.account_eligibility.qcd_eligible_account_types
                or source.owner_id != gift.owner_id
                or posting.destination_account_id is not None
                or not rules.tax_treatment.qcd_excluded_from_ordinary_income
                or not is_qcd_age_eligible(owner, posting.posting_date, rules)
            ):
                raise CalculationInputError(
                    "invalid_opening_qcd",
                    "Opening QCD must be a qualified direct distribution from its owner's IRA",
                    year=start.year,
                    source_ids=(posting.id,),
                )
            prior = qcd_by_owner.get(gift.owner_id, Decimal("0"))
            qcd_by_owner[gift.owner_id] = prior + posting.amount
            if qcd_by_owner[gift.owner_id] > rules.qcd_limit_for_year(start.year):
                raise CalculationInputError(
                    "opening_qcd_limit_exceeded",
                    "Opening QCDs exceed the owner's annual exclusion limit",
                    year=start.year,
                    source_ids=(posting.id,),
                )
            tax_entries.append(
                TransactionLedgerEntry(
                    transaction_id=posting.id,
                    year=start.year,
                    posting_date=posting.posting_date,
                    is_opening_actual=True,
                    transaction_type=TransactionType.CHARITABLE_GIVING,
                    amount=posting.amount,
                    source_account_id=source.id,
                    charitable_method=CharitableGivingMethod.QCD,
                )
            )
        traditional_ids = {
            account.id
            for account in accounts.values()
            if account.account_type in {AccountType.TRADITIONAL_IRA, AccountType.TRADITIONAL_401K}
        }
        unclassified = tuple(
            item.id
            for item in history.postings
            if item.source_account_id in traditional_ids and item.id not in claimed
        )
        if unclassified:
            raise CalculationInputError(
                "unclassified_opening_retirement_debit",
                "Opening retirement debits require IRA evidence. Pre-start 401(k) debits "
                "are unsupported",
                year=start.year,
                source_ids=unclassified,
            )

    rmd_paid_by_owner = {
        row.owner_id: row.paid
        for row in reconcile_ytd_rmd(obligations, start, tuple(payments))
        if row.group_id == f"ira:{row.owner_id}"
    }
    return OpeningIraTaxActivity(tuple(tax_entries), rmd_paid_by_owner, qcd_by_owner)
