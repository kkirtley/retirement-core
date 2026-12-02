from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from retirement_core.application.rule_coverage import RuleCoverageCheck, assess_rule_coverage
from retirement_core.domain.debt import DebtPaymentAllocation
from retirement_core.domain.enums import AccountType, IncomeType, TransactionType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import (
    PlanInput,
    ProjectionRequest,
    TransactionLedgerEntry,
    income_active_on,
)
from retirement_core.domain.opening import Money, NonNegativeMoney, OpeningIncomeTaxRecord
from retirement_core.engine.debt import reconcile_debt_payments
from retirement_core.engine.ledger import (
    RECONCILIATION_TOLERANCE,
    dated_income_totals,
)
from retirement_core.engine.opening import reconcile_opening
from retirement_core.rules.interfaces import RuleDatasetProvider


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceSource(EvidenceModel):
    source_id: str = Field(min_length=1, pattern=r"\S")


class OpeningBalanceEvidence(EvidenceSource):
    as_of: date
    balances: dict[str, Money]


class AccountRegistration(EvidenceModel):
    owner_id: str
    account_type: AccountType


class AccountMappingEvidence(EvidenceSource):
    accounts: dict[str, AccountRegistration]


class PayrollEvidence(OpeningIncomeTaxRecord):
    pre_start_cash: NonNegativeMoney
    posting_ids: tuple[str, ...] = ()


class ScheduledDebtPayment(DebtPaymentAllocation):
    posting_date: date
    source_account_id: str


class DebtEvidence(EvidenceSource):
    as_of: date
    opening_principal: dict[str, NonNegativeMoney]
    payments: dict[str, ScheduledDebtPayment]


class PlanEvidence(EvidenceModel):
    opening_balances: OpeningBalanceEvidence | None = None
    account_mapping: AccountMappingEvidence | None = None
    payroll: dict[str, PayrollEvidence] = Field(default_factory=dict)
    debt: DebtEvidence | None = None


class PlanPreflightRequest(EvidenceModel):
    projection: ProjectionRequest
    evidence: PlanEvidence = Field(default_factory=PlanEvidence)
    projected_rule_dataset_ids: frozenset[str] = frozenset()


class PreflightCheck(BaseModel):
    area: str
    status: Literal["pass", "blocked", "not_applicable"]
    code: str


class PlanPreflightResult(BaseModel):
    ready: bool
    checks: tuple[PreflightCheck, ...]
    rule_coverage: tuple[RuleCoverageCheck, ...]


def assess_plan(
    request: PlanPreflightRequest, provider: RuleDatasetProvider
) -> PlanPreflightResult:
    plan = request.projection.plan
    evidence = request.evidence
    checks = (
        _check_opening(plan, evidence.opening_balances),
        _check_mapping(plan, evidence.account_mapping),
        _check_payroll(request.projection, evidence.payroll),
        _check_debt(request.projection, evidence.debt),
    )
    rules = assess_rule_coverage(plan, provider, request.projected_rule_dataset_ids)
    return PlanPreflightResult(
        ready=all(check.status != "blocked" for check in checks)
        and all(rule.status != "blocked" for rule in rules),
        checks=checks,
        rule_coverage=rules,
    )


def _check_opening(plan: PlanInput, evidence: OpeningBalanceEvidence | None) -> PreflightCheck:
    area = "opening_actuals"
    if evidence is None:
        return PreflightCheck(area=area, status="blocked", code="opening_evidence_required")
    balances = {account.id: account.starting_balance for account in plan.accounts}
    if (
        evidence.as_of != plan.start_date
        or evidence.balances.keys() != balances.keys()
        or any(
            abs(amount - evidence.balances[account_id]) > RECONCILIATION_TOLERANCE
            for account_id, amount in balances.items()
        )
    ):
        return PreflightCheck(area=area, status="blocked", code="opening_evidence_mismatch")
    history = plan.opening_history
    if history is None and plan.start_date != date(plan.start_date.year, 1, 1):
        return PreflightCheck(area=area, status="blocked", code="opening_history_required")
    if history is not None:
        try:
            replay = reconcile_opening(plan.start_date, balances, history)
        except CalculationInputError as error:
            return PreflightCheck(area=area, status="blocked", code=error.code)
        except ValueError:
            return PreflightCheck(area=area, status="blocked", code="invalid_opening_history")
        if any(
            abs(row.replayed_balance - evidence.balances[row.account_id]) > RECONCILIATION_TOLERANCE
            for row in replay.accounts
        ):
            return PreflightCheck(area=area, status="blocked", code="opening_evidence_mismatch")
    return PreflightCheck(area=area, status="pass", code="opening_reconciled")


def _check_mapping(plan: PlanInput, evidence: AccountMappingEvidence | None) -> PreflightCheck:
    area = "owner_account_mapping"
    if evidence is None:
        return PreflightCheck(area=area, status="blocked", code="account_mapping_required")
    owners = {person.id for person in plan.people}
    accounts = {
        account.id: AccountRegistration(
            owner_id=account.owner_id, account_type=account.account_type
        )
        for account in plan.accounts
    }
    if any(account.owner_id not in owners for account in plan.accounts):
        return PreflightCheck(area=area, status="blocked", code="unmapped_account_owner")
    if len(accounts) != len(plan.accounts) or accounts != evidence.accounts:
        return PreflightCheck(area=area, status="blocked", code="account_mapping_mismatch")
    return PreflightCheck(area=area, status="pass", code="account_mapping_reconciled")


def _check_payroll(
    request: ProjectionRequest, evidence: dict[str, PayrollEvidence]
) -> PreflightCheck:
    area = "payroll_cutover"
    plan = request.plan
    start = plan.start_date
    year_start = date(start.year, 1, 1)
    owners = {person.id: person for person in plan.people}
    sources = {
        income.id: income
        for income in plan.income
        if (
            income.income_type is IncomeType.W2_WAGES
            and (first_day := max(year_start, income.start_date)) < start
            and income_active_on(income, first_day, owners)
        )
    }
    if sources.keys() != evidence.keys():
        return PreflightCheck(area=area, status="blocked", code="payroll_evidence_mismatch")
    if not sources:
        return PreflightCheck(area=area, status="not_applicable", code="no_pre_start_payroll")
    payroll_ids = [income.id for income in plan.income if income.id in sources]
    if len(payroll_ids) != len(sources):
        return PreflightCheck(area=area, status="blocked", code="duplicate_payroll_source")
    history = plan.opening_history
    if request.options.transaction_timing != "dated" or history is None:
        return PreflightCheck(area=area, status="blocked", code="dated_payroll_history_required")
    cash_accounts = {
        account.id for account in plan.accounts if account.account_type is AccountType.CASH
    }
    postings = {entry.id: entry for entry in history.postings}
    used_postings: set[str] = set()
    for income_id, income in sources.items():
        override = income.annual_overrides.get(start.year)
        if (
            override is None
            or income.owner_id not in owners
            or income.destination_account_id not in cash_accounts
            or not income_active_on(income, start, owners)
        ):
            return PreflightCheck(area=area, status="blocked", code="unsupported_payroll_cutover")
        record = evidence[income_id]
        prior = history.income_tax_by_source.get(income_id)
        if prior is None or (
            prior.source_id,
            prior.taxable_amount,
            prior.federal_withholding,
            prior.state_withholding,
        ) != (
            record.source_id,
            record.taxable_amount,
            record.federal_withholding,
            record.state_withholding,
        ):
            return PreflightCheck(area=area, status="blocked", code="payroll_tax_evidence_mismatch")
        cash = Decimal("0")
        for posting_id in record.posting_ids:
            posting = postings.get(posting_id)
            if (
                posting_id in used_postings
                or posting is None
                or not max(year_start, income.start_date) <= posting.posting_date < start
                or posting.source_account_id is not None
                or posting.destination_account_id != income.destination_account_id
            ):
                return PreflightCheck(area=area, status="blocked", code="invalid_payroll_posting")
            used_postings.add(posting_id)
            cash += posting.amount
        if cash != record.pre_start_cash:
            return PreflightCheck(
                area=area, status="blocked", code="payroll_cash_evidence_mismatch"
            )
        receipts = [
            entry for entry in income.dated_receipts if entry.receipt_date.year == start.year
        ]
        if any(
            not start <= receipt.receipt_date <= plan.end_date
            or not income_active_on(income, receipt.receipt_date, owners)
            for receipt in receipts
        ) or dated_income_totals(receipts, prior) != (
            override.spendable_cash_amount,
            override.taxable_amount,
            override.federal_income_tax_withholding,
            override.state_income_tax_withholding,
        ):
            return PreflightCheck(area=area, status="blocked", code="income_receipt_mismatch")
    return PreflightCheck(area=area, status="pass", code="payroll_reconciled")


def _check_debt(request: ProjectionRequest, evidence: DebtEvidence | None) -> PreflightCheck:
    area = "debt"
    plan = request.plan
    if not plan.debts and evidence is None:
        return PreflightCheck(area=area, status="not_applicable", code="no_debt")
    if evidence is None or request.options.transaction_timing != "dated":
        return PreflightCheck(area=area, status="blocked", code="dated_debt_evidence_required")
    balances = {debt.id: debt.starting_principal for debt in plan.debts}
    if evidence.as_of != plan.start_date or balances != evidence.opening_principal or not balances:
        return PreflightCheck(area=area, status="blocked", code="debt_opening_mismatch")
    cash_accounts = {
        account.id for account in plan.accounts if account.account_type is AccountType.CASH
    }
    postings: list[TransactionLedgerEntry] = []
    seen: set[str] = set()
    for transaction in plan.transactions:
        if transaction.transaction_type is not TransactionType.DEBT_PAYMENT:
            continue
        payment = evidence.payments.get(transaction.id)
        if (
            transaction.id in seen
            or payment is None
            or transaction.posting_date != payment.posting_date
            or not plan.start_date <= payment.posting_date <= plan.end_date
            or transaction.source_account_id != payment.source_account_id
            or payment.source_account_id not in cash_accounts
            or transaction.destination_account_id is not None
            or transaction.debt_payment
            != DebtPaymentAllocation(
                debt_id=payment.debt_id, principal=payment.principal, interest=payment.interest
            )
        ):
            return PreflightCheck(area=area, status="blocked", code="debt_schedule_mismatch")
        seen.add(transaction.id)
        postings.append(
            TransactionLedgerEntry(
                transaction_id=transaction.id,
                year=transaction.year,
                posting_date=payment.posting_date,
                transaction_type=TransactionType.DEBT_PAYMENT,
                amount=transaction.amount,
                spending=transaction.amount,
                source_account_id=payment.source_account_id,
                debt_payment=transaction.debt_payment,
            )
        )
    if seen != evidence.payments.keys() or any(
        transaction.id in seen and transaction.transaction_type is not TransactionType.DEBT_PAYMENT
        for transaction in plan.transactions
    ):
        return PreflightCheck(area=area, status="blocked", code="debt_schedule_mismatch")
    postings.sort(key=lambda posting: posting.posting_date or plan.start_date)
    try:
        reconcile_debt_payments(plan.start_date.year, balances, postings)
    except CalculationInputError as error:
        return PreflightCheck(area=area, status="blocked", code=error.code)
    return PreflightCheck(area=area, status="pass", code="debt_schedule_reconciled")
