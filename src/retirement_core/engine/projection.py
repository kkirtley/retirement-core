from calendar import isleap, monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Literal

from retirement_core import __version__
from retirement_core.domain.debt import AnnualDebtResult
from retirement_core.domain.enums import (
    AccountType,
    CharitableGivingMethod,
    FilingStatus,
    IncomeStopRule,
    IncomeType,
    MedicareBasePremiumMode,
    PensionType,
    RmdFirstPaymentTiming,
    RmdObligationGroupType,
    SocialSecurityBenefitSubtype,
    TaxableRmdAllocationMethod,
    TransactionType,
)
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.medicare import (
    AnnualIrmaaResult,
    IrmaaTaxRecordInput,
    MedicarePersonInput,
)
from retirement_core.domain.models import (
    AccountInput,
    AnnualAccountResult,
    AnnualHouseholdResult,
    AnnualRmdAccountResult,
    AnnualRmdObligationGroupResult,
    AnnualRmdOwnerResult,
    AnnualRmdQcdResult,
    AnnualSocialSecurityBenefit,
    AnnualTransactionInput,
    FederalIncomeTaxResult,
    MissouriTaxResult,
    PlanInput,
    ProjectionRequest,
    ProjectionResult,
    ResolvedAnnualIncome,
    SocialSecurityInput,
    SocialSecurityTaxationResult,
    TransactionLedgerEntry,
)
from retirement_core.domain.opening import OpeningHistory
from retirement_core.domain.qbi import QbiDeductionResult
from retirement_core.domain.tax import AnnualFederalAgiResult, AnnualSelfEmploymentTaxResult
from retirement_core.engine.debt import reconcile_debt_payments
from retirement_core.engine.federal_agi import (
    build_annual_federal_agi,
    supported_federal_ordinary_income,
    supported_provisional_income_before_social_security,
)
from retirement_core.engine.federal_tax import calculate_federal_income_tax
from retirement_core.engine.federal_tax_liability import aggregate_federal_tax_liability
from retirement_core.engine.ledger import (
    calculate_growth,
    dated_income_totals,
    reconcile_account,
    reconcile_household_cash,
    reconcile_postings,
    reconcile_rmd_postings,
    reconcile_tax_settlement,
)
from retirement_core.engine.medicare_irmaa import (
    calculate_annual_irmaa,
    irmaa_tax_record_from_annual_agi,
    medicare_charge_dates,
    validate_medicare_billing_dates,
)
from retirement_core.engine.missouri_tax import MissouriOwnerIncome, calculate_missouri_income_tax
from retirement_core.engine.opening import reconcile_opening, reconcile_opening_ira_tax_activity
from retirement_core.engine.projected_self_employment import project_self_employment_tax
from retirement_core.engine.qbi import calculate_qbi_deduction
from retirement_core.engine.rmd_qcd import (
    AccountRmdResult,
    RmdAccountInput,
    RmdObligationCalculationResult,
    RmdObligationResult,
    RmdOwnerInput,
    calculate_qcd,
    calculate_rmd,
    calculate_rmd_obligations,
)
from retirement_core.engine.roth_backoff import run_with_roth_backoff
from retirement_core.engine.self_employment_tax import OwnerSelfEmploymentTaxResult
from retirement_core.engine.social_security import SocialSecurityReceipt, social_security_receipts
from retirement_core.engine.social_security_tax import calculate_taxable_social_security
from retirement_core.engine.spending_policy import adapt_declared_spending
from retirement_core.engine.transactions import AccountActivity, apply_transaction
from retirement_core.rules.missouri_tax import MissouriTaxRules
from retirement_core.rules.models import FederalTaxRules, MedicareIrmaaRules
from retirement_core.rules.qbi import QbiRules
from retirement_core.rules.rmd_qcd import RmdQcdRules
from retirement_core.rules.self_employment_tax import FederalSelfEmploymentTaxRules

_PRETAX_ACCOUNT_TYPES = {AccountType.TRADITIONAL_IRA, AccountType.TRADITIONAL_401K}
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class _DeferredFirstRmd:
    obligation: RmdObligationResult
    posting_date: date


def run_projection(
    request: ProjectionRequest,
    federal_tax_rules: FederalTaxRules | None = None,
    rmd_qcd_rules_by_year: dict[int, RmdQcdRules] | None = None,
    missouri_tax_rules_by_year: dict[int, MissouriTaxRules] | None = None,
    medicare_irmaa_rules_by_year: dict[int, MedicareIrmaaRules] | None = None,
    federal_tax_rules_by_year: dict[int, FederalTaxRules] | None = None,
    self_employment_tax_rules_by_year: dict[int, FederalSelfEmploymentTaxRules] | None = None,
    qbi_rules_by_year: dict[int, QbiRules] | None = None,
) -> ProjectionResult:
    project = partial(
        _run_projection,
        federal_tax_rules=federal_tax_rules,
        rmd_qcd_rules_by_year=rmd_qcd_rules_by_year,
        missouri_tax_rules_by_year=missouri_tax_rules_by_year,
        medicare_irmaa_rules_by_year=medicare_irmaa_rules_by_year,
        federal_tax_rules_by_year=federal_tax_rules_by_year,
        self_employment_tax_rules_by_year=self_employment_tax_rules_by_year or {},
        qbi_rules_by_year=qbi_rules_by_year or {},
    )
    policy = request.plan.roth_conversion_backoff
    if policy is not None:
        return run_with_roth_backoff(request, policy, project)
    return project(request)


def _run_projection(
    request: ProjectionRequest,
    federal_tax_rules: FederalTaxRules | None,
    rmd_qcd_rules_by_year: dict[int, RmdQcdRules] | None,
    missouri_tax_rules_by_year: dict[int, MissouriTaxRules] | None,
    medicare_irmaa_rules_by_year: dict[int, MedicareIrmaaRules] | None,
    federal_tax_rules_by_year: dict[int, FederalTaxRules] | None,
    self_employment_tax_rules_by_year: dict[int, FederalSelfEmploymentTaxRules],
    qbi_rules_by_year: dict[int, QbiRules],
) -> ProjectionResult:
    plan = request.plan
    dated = request.options.transaction_timing == "dated"
    history = plan.opening_history
    requires_rmd_qcd = _requires_rmd_qcd(plan.people, plan.accounts)
    audit_rmd_history = history is not None and (
        history.ira_activity is not None or history.fully_taxable_ira_rmd_posting_ids is not None
    )
    if history is not None and history.ira_activity is not None and not requires_rmd_qcd:
        raise ValueError("Opening IRA evidence requires owners and Traditional retirement accounts")
    if plan.rmd_qcd_payment_dates_by_year and not dated:
        raise ValueError("RMD/QCD payment dates require dated transaction timing")
    if dated and plan.medicare is not None:
        enrolled = {
            member.owner_id
            for member in plan.medicare.people
            if _is_enrolled_for_medicare(member, plan.end_date)
        }
        missing_gross_basis = tuple(
            f"social-security:{item.id}"
            for item in plan.social_security
            if item.owner_id in enrolled
            and item.monthly_benefit > 0
            and item.benefit_basis != "gross"
            and any(
                _social_security_receipts(plan, item, year)
                for year in range(plan.start_date.year, plan.end_date.year + 1)
            )
        )
        if missing_gross_basis:
            raise CalculationInputError(
                "social_security_gross_basis_required",
                "Confirm benefit_basis=gross before modeling Social Security with Medicare; "
                "do not enter a net bank deposit",
                source_ids=missing_gross_basis,
            )
    _validate_medicare_billing(plan, dated)
    if plan.debts and not dated:
        raise ValueError("Debt ledgers require dated transaction timing")
    if (
        plan.opening_history is not None
        and plan.opening_history.income_tax_by_source
        and (not dated or plan.start_date == date(plan.start_date.year, 1, 1))
    ):
        raise ValueError("Opening income tax records require a partial first year in dated mode")
    if not dated and (
        any(item.posting_date is not None for item in plan.transactions)
        or any(income.dated_receipts for income in plan.income)
    ):
        raise ValueError("Dated inputs require transaction_timing=dated")
    if dated and any(
        item.posting_date is None or not plan.start_date <= item.posting_date <= plan.end_date
        for item in plan.transactions
    ):
        raise ValueError("Each declared transaction needs a posting_date within the plan period")
    if dated and any(
        not plan.start_date <= receipt.receipt_date <= plan.end_date
        for income in plan.income
        for receipt in income.dated_receipts
    ):
        raise ValueError("Each dated income receipt must be within the plan period")
    if plan.state_residency is not None and plan.state_residency.state_code != "MO":
        raise CalculationInputError(
            "unsupported_state_tax",
            f"State tax is unsupported for {plan.state_residency.state_code}",
        )
    accounts = {account.id: account for account in plan.accounts}
    if len(accounts) != len(plan.accounts):
        raise ValueError("Account IDs must be unique")
    if not dated and any(
        account.workplace_plan_rmd is not None
        and account.workplace_plan_rmd.first_rmd_payment_timing
        is RmdFirstPaymentTiming.DEFER_TO_FOLLOWING_YEAR
        for account in accounts.values()
    ):
        raise CalculationInputError(
            "deferred_first_rmd_requires_dated_timing",
            "defer_to_following_year requires dated transaction timing",
        )

    balances = {account.id: account.starting_balance for account in plan.accounts}
    opening_reconciliation = (
        reconcile_opening(plan.start_date, balances, history) if history is not None else None
    )
    if history is not None and history.ira_activity is not None:
        repeated = {item.id for item in history.postings} & {item.id for item in plan.transactions}
        if repeated:
            raise CalculationInputError(
                "duplicate_opening_posting",
                "Opening postings cannot also be declared projection transactions",
                source_ids=tuple(sorted(repeated)),
            )
    annual_accounts: list[AnnualAccountResult] = []
    annual_household: list[AnnualHouseholdResult] = []
    annual_debts: list[AnnualDebtResult] = []
    debt_balances = {item.id: item.starting_principal for item in plan.debts}
    ledger_entries: list[TransactionLedgerEntry] = []
    rmd_qcd_rules_by_year = rmd_qcd_rules_by_year or {}
    missouri_tax_rules_by_year = missouri_tax_rules_by_year or {}
    medicare_irmaa_rules_by_year = medicare_irmaa_rules_by_year or {}
    federal_tax_rules_by_year = dict(federal_tax_rules_by_year or {})
    if federal_tax_rules is not None:
        existing = federal_tax_rules_by_year.get(federal_tax_rules.tax_year)
        if existing is not None and existing != federal_tax_rules:
            raise ValueError(
                f"Conflicting federal tax rules for tax year {federal_tax_rules.tax_year}"
            )
        federal_tax_rules_by_year[federal_tax_rules.tax_year] = federal_tax_rules
    completed_irmaa_tax_records: dict[int, IrmaaTaxRecordInput] = {}
    deferred_first_rmds: dict[str, _DeferredFirstRmd] = {}

    first_year = plan.start_date.year
    last_year = plan.end_date.year
    invalid_years = [
        transaction.id
        for transaction in plan.transactions
        if not first_year <= transaction.year <= last_year
    ]
    if invalid_years:
        raise ValueError(f"Transactions outside the projection period: {', '.join(invalid_years)}")
    _validate_projection_generated_transaction_types(plan.transactions)
    for year in range(first_year, last_year + 1):
        beginning_balances = balances.copy()
        growth_by_account: dict[str, Decimal] = {}
        annual_return_by_account: dict[str, Decimal] = {}
        annual_return_source_by_account: dict[str, Literal["default", "annual_override"]] = {}
        activity = {account_id: AccountActivity() for account_id in accounts}
        growth_period_start, growth_period_end, growth_fraction = _growth_period(plan, year)

        # Temporary deterministic timing convention: all annual growth is applied to
        # beginning-of-year balances before any transaction for that year is applied.
        for account_id, account in accounts.items():
            annual_return = account.annual_return_overrides.get(year, account.annual_return)
            annual_return_source: Literal["default", "annual_override"] = (
                "annual_override" if year in account.annual_return_overrides else "default"
            )
            growth = calculate_growth(
                beginning_balances[account_id], annual_return, growth_fraction
            )
            growth_by_account[account_id] = growth
            annual_return_by_account[account_id] = annual_return
            annual_return_source_by_account[account_id] = annual_return_source
            balances[account_id] += growth

        plan_transactions, spending_decision = adapt_declared_spending(
            year,
            [transaction for transaction in plan.transactions if transaction.year == year],
            plan.adaptive_spending,
        )
        if year in federal_tax_rules_by_year:
            _validate_transaction_tax_treatment(year, plan_transactions, accounts)

        resolved_income = _resolve_annual_income(request, year)
        employment_tax = project_self_employment_tax(
            year,
            plan.filing_status_for(year),
            resolved_income,
            self_employment_tax_rules_by_year.get(year),
            state_tax_enabled=plan.state_residency is not None,
        )
        _raise_if_unsupported_federal_processing(
            year,
            _federal_processing_source_ids(
                request,
                year,
                plan_transactions,
                resolved_income,
                [],
                [],
            ),
            federal_tax_rules_by_year,
        )

        rmd_qcd_result: AnnualRmdQcdResult | None = None
        year_entries: list[TransactionLedgerEntry] = []
        historical_tax_entries: tuple[TransactionLedgerEntry, ...] = ()
        social_security_benefits, social_security_transactions = _social_security_transactions(
            request, year
        )
        scheduled_income = (
            _dated_income_transactions(plan, year, resolved_income)
            if dated
            else _income_transactions(resolved_income)
        )
        irmaa_result = _calculate_annual_medicare(
            request,
            year,
            completed_irmaa_tax_records,
            medicare_irmaa_rules_by_year.get(year),
        )
        premiums = _medicare_transactions(request, year, irmaa_result) if irmaa_result else []
        pending = (
            scheduled_income
            + social_security_transactions
            + (premiums if dated else [])
            + plan_transactions
        )
        early: list[AnnualTransactionInput] = []
        payment_date = None
        if dated:
            payment_date = plan.rmd_qcd_payment_dates_by_year.get(year, growth_period_end)
            # Stable ties: income, Social Security, Medicare, then declared user order.
            pending.sort(key=lambda item: item.posting_date or growth_period_end)
            early = [
                item for item in pending if (item.posting_date or growth_period_end) < payment_date
            ]
            pending = pending[len(early) :]
        rmd_rules = rmd_qcd_rules_by_year.get(year)
        audit_history = history if audit_rmd_history and year == first_year else None
        prior_year_end_balances = (
            audit_history.prior_year_end_balances
            if audit_history is not None
            else beginning_balances
        )
        if requires_rmd_qcd:
            if rmd_rules is None:
                raise ValueError(
                    f"No applicable RMD/QCD rule dataset exists for projection year {year}"
                )
            year_end = date(year, 12, 31)
            if not (
                rmd_rules.effective_from <= year_end
                and (rmd_rules.effective_to is None or year_end <= rmd_rules.effective_to)
            ):
                raise ValueError(
                    f"RMD/QCD dataset {rmd_rules.dataset_id} is not effective for {year}"
                )
            if audit_history is None:
                _fail_for_partial_first_year_rmd(request, year, rmd_rules)
            owner_inputs, account_inputs = _rmd_inputs(plan, prior_year_end_balances)
            obligations = calculate_rmd_obligations(year, owner_inputs, account_inputs, rmd_rules)
            carried = deferred_first_rmds
            deferred_first_rmds = _elect_first_rmd_deferrals(
                obligations, accounts, first_year, rmd_rules
            )
            deferred_payments = _scheduled_first_rmd_payments(
                carried, accounts, plan, year, growth_period_end, payment_date
            )
            _reject_early_pretax_movements(
                early, plan_transactions, accounts, obligations, carried, deferred_first_rmds
            )
            if deferred_payments:
                # Deferred RMDs precede ordinary RMDs and other postings on the same day.
                early = sorted(
                    deferred_payments + early,
                    key=lambda item: item.posting_date or growth_period_end,
                )
            early_entries = _post_transactions(early, accounts, balances, activity, plan)
            year_entries.extend(early_entries)
            carried_entries = [
                entry
                for entry in early_entries
                if entry.transaction_type is TransactionType.RMD_DISTRIBUTION
            ]
            rmd_qcd_result, generated_entries, historical_tax_entries = _apply_annual_rmd_qcd(
                request,
                owner_inputs,
                account_inputs,
                obligations,
                accounts,
                balances,
                activity,
                rmd_rules,
                audit_history=audit_history,
                payment_date=payment_date,
                issued_deferrals=deferred_first_rmds,
                carried_deferrals=carried,
                carried_entries=carried_entries,
            )
            reconcile_rmd_postings(rmd_qcd_result, [*carried_entries, *generated_entries], accounts)
            year_entries.extend(generated_entries)
        else:
            year_entries.extend(_post_transactions(early, accounts, balances, activity, plan))
        year_entries.extend(_post_transactions(pending, accounts, balances, activity, plan))
        tax_entries = [*historical_tax_entries, *year_entries]

        _raise_if_unsupported_federal_processing(
            year,
            _federal_processing_source_ids(
                request,
                year,
                plan_transactions,
                resolved_income,
                social_security_benefits,
                tax_entries,
            ),
            federal_tax_rules_by_year,
        )

        federal_agi_result, federal_tax_result, social_security_taxation, qbi_deduction = (
            _calculate_annual_federal_tax(
                request,
                year,
                plan_transactions,
                tax_entries,
                resolved_income,
                social_security_benefits,
                federal_tax_rules_by_year.get(year),
                employment_tax,
                qbi_rules_by_year.get(year),
            )
        )
        federal_tax_liability_result = (
            aggregate_federal_tax_liability(
                year,
                plan.filing_status_for(year),
                federal_tax_result,
                federal_tax_rules_by_year[year].dataset_id,
                (
                    federal_tax_rules_by_year[year].provenance.source_title
                    or federal_tax_rules_by_year[year].provenance.publisher
                ),
                self_employment_results=employment_tax,
            )
            if federal_tax_result is not None
            else None
        )
        missouri_tax_result = _calculate_annual_missouri_tax(
            request,
            year,
            plan_transactions,
            social_security_benefits,
            social_security_taxation,
            rmd_qcd_result,
            federal_tax_result,
            resolved_income,
            missouri_tax_rules_by_year.get(year),
        )
        federal_withholding = sum(
            (income.federal_income_tax_withholding for income in resolved_income), Decimal("0")
        ) + sum(
            (entry.federal_income_tax_withholding for entry in historical_tax_entries), Decimal("0")
        )
        missouri_withholding = sum(
            (income.state_income_tax_withholding for income in resolved_income), Decimal("0")
        )
        if missouri_withholding > 0 and missouri_tax_result is None:
            raise CalculationInputError(
                "state_withholding_without_liability",
                "State withholding cannot be settled without a state tax calculation",
                year=year,
                source_ids=tuple(
                    f"income:{item.income_id}"
                    for item in resolved_income
                    if item.state_income_tax_withholding > 0
                ),
            )
        federal_liability = (
            federal_tax_liability_result.gross_federal_tax_liability
            if federal_tax_liability_result is not None
            else Decimal("0")
        )
        missouri_liability = (
            missouri_tax_result.total_tax if missouri_tax_result is not None else Decimal("0")
        )
        federal_settlement = federal_liability - federal_withholding
        missouri_settlement = missouri_liability - missouri_withholding
        if federal_settlement != 0:
            payment_account_id = plan.federal_tax_payment_account_id
            if payment_account_id is None:
                raise ValueError(
                    f"A federal_tax_payment_account_id is required for {year} tax settlement"
                )
            tax_payment = AnnualTransactionInput(
                id=f"federal-tax:{year}",
                year=year,
                transaction_type=(
                    TransactionType.FEDERAL_TAX_PAYMENT
                    if federal_settlement > 0
                    else TransactionType.FEDERAL_TAX_REFUND
                ),
                amount=abs(federal_settlement),
                source_account_id=payment_account_id if federal_settlement > 0 else None,
                destination_account_id=payment_account_id if federal_settlement < 0 else None,
            )
            entry = apply_transaction(
                tax_payment,
                accounts,
                balances,
                activity,
                allow_negative_cash_balance=plan.allow_negative_cash_balance,
            )
            year_entries.append(entry)
        if missouri_settlement != 0:
            payment_account_id = plan.missouri_tax_payment_account_id
            if payment_account_id is None:
                raise ValueError("A missouri_tax_payment_account_id is required for tax settlement")
            payment = AnnualTransactionInput(
                id=f"missouri-tax:{year}",
                year=year,
                transaction_type=(
                    TransactionType.MISSOURI_TAX_PAYMENT
                    if missouri_settlement > 0
                    else TransactionType.MISSOURI_TAX_REFUND
                ),
                amount=abs(missouri_settlement),
                source_account_id=payment_account_id if missouri_settlement > 0 else None,
                destination_account_id=payment_account_id if missouri_settlement < 0 else None,
            )
            entry = apply_transaction(
                payment,
                accounts,
                balances,
                activity,
                allow_negative_cash_balance=plan.allow_negative_cash_balance,
            )
            year_entries.append(entry)

        if not dated:
            year_entries.extend(_post_transactions(premiums, accounts, balances, activity, plan))
        ledger_entries.extend(
            entry.model_copy(update={"posting_date": growth_period_end})
            if dated and entry.posting_date is None
            else entry
            for entry in year_entries
        )

        for account_id in accounts:
            account_activity = activity[account_id]
            row = AnnualAccountResult(
                year=year,
                account_id=account_id,
                beginning_balance=beginning_balances[account_id],
                investment_return=growth_by_account[account_id],
                contributions=account_activity.contributions,
                transfers_in=account_activity.transfers_in,
                withdrawals=account_activity.withdrawals,
                transfers_out=account_activity.transfers_out,
                roth_conversions=account_activity.roth_conversions,
                qcd=account_activity.qcd,
                growth_period_start=growth_period_start,
                growth_period_end=growth_period_end,
                growth_fraction=growth_fraction,
                annual_return_applied=annual_return_by_account[account_id],
                annual_return_source=annual_return_source_by_account[account_id],
                ending_balance=balances[account_id],
            )
            reconcile_account(row)
            annual_accounts.append(row)

        spendable_income = sum((entry.spendable_income for entry in year_entries), Decimal("0"))
        cash_withdrawals = sum((entry.cash_withdrawal for entry in year_entries), Decimal("0"))
        spending = sum((entry.spending for entry in year_entries), Decimal("0"))
        contributions = sum((entry.contribution for entry in year_entries), Decimal("0"))
        federal_tax = sum((entry.federal_tax_payment for entry in year_entries), Decimal("0"))
        federal_tax_refund = sum((entry.federal_tax_refund for entry in year_entries), Decimal("0"))
        missouri_tax = sum((entry.missouri_tax_payment for entry in year_entries), Decimal("0"))
        missouri_tax_refund = sum(
            (entry.missouri_tax_refund for entry in year_entries), Decimal("0")
        )
        medicare_costs = sum((entry.medicare_payment for entry in year_entries), Decimal("0"))
        cash_surplus = (
            spendable_income
            + cash_withdrawals
            + federal_tax_refund
            + missouri_tax_refund
            - spending
            - contributions
            - federal_tax
            - missouri_tax
            - medicare_costs
        )
        reconcile_household_cash(
            spendable_income,
            cash_withdrawals,
            spending,
            contributions,
            cash_surplus,
            federal_tax=federal_tax,
            missouri_tax=missouri_tax,
            federal_tax_refunds=federal_tax_refund,
            missouri_tax_refunds=missouri_tax_refund,
            medicare_costs=medicare_costs,
        )
        reconcile_postings(
            accounts, beginning_balances, growth_by_account, balances, year_entries, cash_surplus
        )
        annual_debts.extend(reconcile_debt_payments(year, debt_balances, year_entries))
        reconcile_tax_settlement(
            federal_liability, federal_withholding, federal_tax, federal_tax_refund
        )
        reconcile_tax_settlement(
            missouri_liability, missouri_withholding, missouri_tax, missouri_tax_refund
        )

        total_taxes = federal_tax + missouri_tax
        after_tax = spendable_income - total_taxes + federal_tax_refund + missouri_tax_refund
        giving_target = (
            max(after_tax, Decimal("0")) * plan.giving_policy.target_rate_after_tax_income
        ).quantize(Decimal("0.01"))
        annual_household.append(
            AnnualHouseholdResult(
                year=year,
                gross_income=spendable_income,
                taxes=total_taxes,
                total_federal_liability=federal_liability,
                total_missouri_liability=missouri_liability,
                federal_withholding=federal_withholding,
                missouri_withholding=missouri_withholding,
                federal_tax_payment=federal_tax,
                missouri_tax_payment=missouri_tax,
                federal_tax_refund=federal_tax_refund,
                missouri_tax_refund=missouri_tax_refund,
                after_tax_income=after_tax,
                giving_target=giving_target,
                spending=spending,
                contributions=contributions,
                cash_withdrawals=cash_withdrawals,
                medicare_costs=medicare_costs,
                cash_surplus=cash_surplus,
                adaptive_spending=spending_decision,
                federal_agi_result=federal_agi_result,
                federal_tax_result=federal_tax_result,
                qbi_deduction=qbi_deduction,
                federal_tax_liability_result=federal_tax_liability_result,
                social_security_benefits=tuple(social_security_benefits),
                social_security_taxation=social_security_taxation,
                rmd_qcd_result=rmd_qcd_result,
                missouri_tax_result=missouri_tax_result,
                irmaa_result=irmaa_result,
                resolved_income=tuple(resolved_income),
            )
        )
        if federal_agi_result is not None:
            completed_irmaa_tax_records[year] = irmaa_tax_record_from_annual_agi(federal_agi_result)

    provenance = {
        "rules_mode": "external_versioned_datasets",
        "transaction_timing": (
            "opening_growth_then_dated_postings_then_cutoff_settlement"
            if dated
            else "beginning_balance_growth_then_transactions_then_tax"
        ),
        "starting_balance_timing": "account starting balances are measured as of plan.start_date",
        "growth_timing": "growth is applied before generated and declared annual transactions",
        "growth_proration": (
            "full calendar years use the configured annual return; partial years use simple "
            "inclusive actual-calendar-day proration"
        ),
    }
    for year, federal_rule in sorted(federal_tax_rules_by_year.items()):
        if first_year <= year <= last_year:
            provenance[f"federal_tax_dataset_id:{year}"] = federal_rule.dataset_id
    for year, rules in sorted(rmd_qcd_rules_by_year.items()):
        if first_year <= year <= last_year:
            provenance[f"rmd_qcd_dataset_id:{year}"] = rules.dataset_id
    for year, missouri_rules in sorted(missouri_tax_rules_by_year.items()):
        if first_year <= year <= last_year:
            provenance[f"missouri_tax_dataset_id:{year}"] = missouri_rules.dataset_id
    for year, medicare_rules in sorted(medicare_irmaa_rules_by_year.items()):
        if first_year <= year <= last_year:
            provenance[f"medicare_irmaa_dataset_id:{year}"] = medicare_rules.dataset_id

    return ProjectionResult(
        engine_version=__version__,
        plan_schema_version=plan.schema_version,
        scenario_id=request.options.scenario_id,
        opening_reconciliation=opening_reconciliation,
        annual_accounts=annual_accounts,
        annual_household=annual_household,
        annual_debts=tuple(annual_debts),
        transactions=ledger_entries,
        warnings=[
            "Limited-scope projection: not a decision-grade household retirement forecast.",
            "Federal tax and AGI processing is supported only for years with an explicit "
            "versioned dataset and fails closed when a required year is missing. "
            "Missouri tax uses a projected 2026 return rate based on the official withholding "
            "formula. Medicare/IRMAA cash-flow integration excludes appeals, hold-harmless, "
            "late-enrollment penalties, Extra Help, survivor behavior, and automatic enrollment "
            "inference. Other-state tax, inherited-IRA, and survivor entitlement "
            "calculation are unsupported.",
        ],
        provenance=provenance,
    )


def _requires_rmd_qcd(people: Sequence[object], accounts: list[AccountInput]) -> bool:
    return bool(people) and any(
        account.account_type in _PRETAX_ACCOUNT_TYPES for account in accounts
    )


def _growth_period(plan: PlanInput, year: int) -> tuple[date, date, Decimal]:
    start_date = plan.start_date
    end_date = plan.end_date
    period_start = max(start_date, date(year, 1, 1))
    period_end = min(end_date, date(year, 12, 31))
    active_days = (period_end - period_start).days + 1
    days_in_year = 366 if isleap(year) else 365
    return period_start, period_end, Decimal(active_days) / Decimal(days_in_year)


def _rmd_inputs(
    plan: PlanInput, prior_year_end_balances: dict[str, Decimal]
) -> tuple[tuple[RmdOwnerInput, ...], tuple[RmdAccountInput, ...]]:
    owner_inputs = tuple(
        RmdOwnerInput(owner_id=person.id, date_of_birth=person.date_of_birth)
        for person in plan.people
    )
    account_inputs = tuple(
        RmdAccountInput(
            account_id=account.id,
            owner_id=account.owner_id,
            account_type=account.account_type,
            prior_year_end_balance=prior_year_end_balances[account.id],
            workplace_plan_rmd=account.workplace_plan_rmd,
        )
        for account in plan.accounts
    )
    return owner_inputs, account_inputs


def _fail_for_partial_first_year_rmd(
    request: ProjectionRequest,
    year: int,
    rules: RmdQcdRules,
) -> None:
    plan = request.plan
    if year != plan.start_date.year or plan.start_date == date(year, 1, 1):
        return
    owner_inputs, account_inputs = _rmd_inputs(
        plan, dict.fromkeys((account.id for account in plan.accounts), Decimal("0"))
    )
    rmd = calculate_rmd(year, owner_inputs, account_inputs, rules)
    obligations = calculate_rmd_obligations(year, owner_inputs, account_inputs, rules)
    if any(
        account.eligible and account.divisor is not None
        for owner in rmd.owners
        for account in owner.accounts
    ) or any(obligation.divisor is not None for obligation in obligations.obligations):
        raise ValueError(
            f"Cannot calculate RMD for partial first projection year {year}: "
            "starting balances are as of plan.start_date, not prior-year-end balances"
        )


def _calculate_annual_medicare(
    request: ProjectionRequest,
    year: int,
    completed_irmaa_tax_records: dict[int, IrmaaTaxRecordInput],
    rules: MedicareIrmaaRules | None,
) -> AnnualIrmaaResult | None:
    medicare = request.plan.medicare
    if medicare is None:
        return None
    start, end, _ = _growth_period(request.plan, year)
    if not any(_is_enrolled_for_medicare(person, end) for person in medicare.people):
        return None
    if rules is None:
        raise ValueError(f"No applicable Medicare/IRMAA rule dataset exists for {year}")
    if rules.premium_year != year:
        raise ValueError(f"Medicare/IRMAA rules for premium year {year} are required")
    historical = {record.tax_year: record for record in medicare.historical_tax_records}
    return calculate_annual_irmaa(
        rules,
        medicare.people,
        completed_irmaa_tax_records,
        historical,
        period_start=start,
        period_end=end,
    )


def _is_enrolled_for_medicare(person: MedicarePersonInput, end: date) -> bool:
    return (person.part_b_enrollment_date is not None and person.part_b_enrollment_date <= end) or (
        person.part_d_enrollment_date is not None and person.part_d_enrollment_date <= end
    )


def _validate_medicare_billing(plan: PlanInput, dated: bool) -> None:
    medicare = plan.medicare
    if medicare is None or not medicare.billing_dates_by_owner:
        return
    if not dated:
        raise ValueError("Medicare billing dates require dated transaction timing")
    for member in medicare.people:
        schedule = medicare.billing_dates_by_owner.get(member.owner_id)
        if schedule is None:
            continue
        for enrollment, years in (
            (member.part_b_enrollment_date, schedule.part_b_by_year),
            (member.part_d_enrollment_date, schedule.part_d_by_year),
        ):
            for year, dates in years.items():
                if not plan.start_date.year <= year <= plan.end_date.year:
                    raise ValueError("Medicare billing schedule year is outside the projection")
                start, end, _ = _growth_period(plan, year)
                validate_medicare_billing_dates(enrollment, start, end, dates)


def _medicare_transactions(
    request: ProjectionRequest,
    year: int,
    result: AnnualIrmaaResult,
) -> list[AnnualTransactionInput]:
    medicare = request.plan.medicare
    if medicare is None:
        return []
    transactions: list[AnnualTransactionInput] = []
    enrollment = {person.owner_id: person for person in medicare.people}
    start, end, _ = _growth_period(request.plan, year)
    dated = request.options.transaction_timing == "dated"
    include_base = medicare.base_premium_mode is MedicareBasePremiumMode.MODELED_SEPARATELY
    for person in result.people:
        member = enrollment[person.owner_id]
        b = member.part_b_enrollment_date
        d = member.part_d_enrollment_date
        parts = [
            ("part-b-irmaa", b, person.part_b_irmaa_monthly, person.annual_part_b_irmaa),
            ("part-d-irmaa", d, person.part_d_irmaa_monthly, person.annual_part_d_irmaa),
        ]
        if include_base:
            parts.extend(
                [
                    ("part-b-base", b, person.part_b_base_monthly, person.annual_part_b_base),
                    ("part-d-plan", d, person.part_d_plan_monthly, person.annual_part_d_plan),
                ]
            )
        for label, enrolled, monthly, annual in parts:
            schedule = medicare.billing_dates_by_owner.get(person.owner_id)
            dates = medicare_charge_dates(enrolled, start, end)
            if schedule is not None:
                by_year = (
                    schedule.part_b_by_year
                    if label.startswith("part-b")
                    else schedule.part_d_by_year
                )
                dates = by_year.get(year, dates)
            charges: tuple[tuple[date | None, Decimal], ...] = (
                tuple((day, monthly) for day in dates) if dated else ((None, annual),)
            )
            if sum((amount for _, amount in charges), Decimal("0")) != annual:
                raise ValueError("Medicare charges do not reconcile to the premium calculation")
            transactions.extend(
                AnnualTransactionInput(
                    id=f"medicare:{person.owner_id}:{label}:{day or year}",
                    year=year,
                    posting_date=day,
                    transaction_type=TransactionType.MEDICARE_PAYMENT,
                    amount=amount,
                    source_account_id=medicare.premium_payment_account_id,
                )
                for day, amount in charges
                if amount > 0
            )
    return transactions


def _elect_first_rmd_deferrals(
    obligations: RmdObligationCalculationResult,
    accounts: dict[str, AccountInput],
    first_projection_year: int,
    rules: RmdQcdRules,
) -> dict[str, _DeferredFirstRmd]:
    year = obligations.tax_year
    deferrals: dict[str, _DeferredFirstRmd] = {}
    for obligation in obligations.obligations:
        deadline = obligation.payment_deadline
        if (
            obligation.group_type is not RmdObligationGroupType.TRADITIONAL_401K_PLAN
            or not deadline
        ):
            continue
        account_id = obligation.account_ids[0]
        workplace = accounts[account_id].workplace_plan_rmd
        if (
            workplace is None
            or workplace.first_rmd_payment_timing
            is not RmdFirstPaymentTiming.DEFER_TO_FOLLOWING_YEAR
        ):
            continue
        if deadline.year == year:
            if year == first_projection_year:
                raise CalculationInputError(
                    "missing_first_rmd_basis",
                    f"Deferred first RMD for account {account_id} requires its original "
                    "distribution year and prior December 31 balance in the projection",
                    year=year,
                    source_ids=(account_id,),
                )
            continue
        posting_date = workplace.first_rmd_payment_date or deadline
        if posting_date.year != deadline.year:
            raise CalculationInputError(
                "invalid_first_rmd_payment_date",
                f"first_rmd_payment_date for account {account_id} must be in {deadline.year}",
                year=year,
                source_ids=(account_id,),
            )
        if obligation.required_amount == 0:
            continue
        if not rules.tax_treatment.gross_rmd_is_ordinary_income:
            raise ValueError(
                "Deferred first RMDs require fully taxable Traditional 401(k) payments"
            )
        deferred = obligation.model_copy(
            update={"group_id": f"traditional-401k-first:{year}:{account_id}"}
        )
        deferrals[obligation.group_id] = _DeferredFirstRmd(deferred, posting_date)
    return deferrals


def _scheduled_first_rmd_payments(
    carried: dict[str, _DeferredFirstRmd],
    accounts: dict[str, AccountInput],
    plan: PlanInput,
    year: int,
    period_end: date,
    ordinary_payment_date: date | None,
) -> list[AnnualTransactionInput]:
    payments: list[AnnualTransactionInput] = []
    for item in carried.values():
        account_id = item.obligation.account_ids[0]
        within_period = item.posting_date <= period_end
        if (
            ordinary_payment_date is not None
            and ordinary_payment_date < item.posting_date
            and (within_period or year in plan.rmd_qcd_payment_dates_by_year)
        ):
            raise CalculationInputError(
                "first_rmd_payment_order",
                f"Ordinary RMD for account {account_id} on {ordinary_payment_date} cannot "
                f"precede its deferred first payment on {item.posting_date}",
                year=year,
                source_ids=(account_id,),
            )
        if within_period:
            payments.append(
                _workplace_rmd_transaction(
                    item.obligation,
                    accounts[account_id],
                    year,
                    item.posting_date,
                    deferred=True,
                )
            )
    return payments


def _workplace_rmd_transaction(
    obligation: RmdObligationResult,
    account: AccountInput,
    year: int,
    payment_date: date | None,
    *,
    deferred: bool = False,
) -> AnnualTransactionInput:
    workplace = account.workplace_plan_rmd
    if workplace is None or workplace.taxable_rmd_destination_account_id is None:
        raise ValueError(
            f"Traditional 401(k) account {account.id} requires an explicit taxable RMD destination"
        )
    prefix = "taxable-rmd-401k-first" if deferred else "taxable-rmd-401k"
    return AnnualTransactionInput(
        id=f"{prefix}:{obligation.owner_id}:{account.id}:{year}",
        year=year,
        posting_date=payment_date,
        transaction_type=TransactionType.RMD_DISTRIBUTION,
        amount=obligation.required_amount,
        source_account_id=account.id,
        destination_account_id=workplace.taxable_rmd_destination_account_id,
        rmd_obligation_group_id=obligation.group_id,
        rmd_obligation_group_type=obligation.group_type,
    )


def _apply_annual_rmd_qcd(
    request: ProjectionRequest,
    owner_inputs: tuple[RmdOwnerInput, ...],
    account_inputs: tuple[RmdAccountInput, ...],
    obligations: RmdObligationCalculationResult,
    accounts: dict[str, AccountInput],
    balances: dict[str, Decimal],
    activity: dict[str, AccountActivity],
    rules: RmdQcdRules,
    *,
    audit_history: OpeningHistory | None,
    payment_date: date | None,
    issued_deferrals: dict[str, _DeferredFirstRmd],
    carried_deferrals: dict[str, _DeferredFirstRmd],
    carried_entries: list[TransactionLedgerEntry],
) -> tuple[AnnualRmdQcdResult, list[TransactionLedgerEntry], tuple[TransactionLedgerEntry, ...]]:
    year = obligations.tax_year
    prior_year_end_balances = {a.account_id: a.prior_year_end_balance for a in account_inputs}
    rmd = calculate_rmd(year, owner_inputs, account_inputs, rules)
    historical_tax_entries: tuple[TransactionLedgerEntry, ...] = ()
    prior_qcd_by_owner: dict[str, Decimal] = {}
    prior_rmd_paid_by_owner: dict[str, Decimal] = {}
    if audit_history is not None:
        plan = request.plan
        if (
            request.options.transaction_timing != "dated"
            or plan.start_date == date(year, 1, 1)
            or plan.end_date < date(year, 12, 31)
            or plan.state_residency is not None
            or plan.social_security
            or not rules.tax_treatment.gross_rmd_is_ordinary_income
        ):
            raise ValueError(
                "YTD RMD forecast requires a partial first year through December 31 in dated "
                "mode, fully taxable IRA distributions, and no Social Security or state tax"
            )
        if audit_history.ira_activity is None and (
            plan.giving_policy.qcd_policy.enabled
            or any(a.account_type is AccountType.TRADITIONAL_401K for a in account_inputs)
        ):
            raise ValueError("QCD or 401(k) with a YTD RMD forecast requires ira_activity evidence")
        opening_activity = reconcile_opening_ira_tax_activity(
            plan.start_date, audit_history, accounts, owner_inputs, obligations, rules
        )
        historical_tax_entries = opening_activity.tax_entries
        prior_qcd_by_owner = opening_activity.qcd_by_owner
        for owner in rmd.owners:
            owner_id = owner.owner_id
            qcd_credit = (
                min(
                    owner.qcd_satisfiable_rmd,
                    prior_qcd_by_owner.get(owner_id, Decimal("0")),
                )
                if rules.tax_treatment.qcd_counts_toward_same_owner_rmd
                else Decimal("0")
            )
            prior_rmd_paid_by_owner[owner_id] = (
                opening_activity.rmd_paid_by_owner.get(owner_id, Decimal("0")) + qcd_credit
            )
    qcd = calculate_qcd(
        request.plan.giving_policy.qcd_policy,
        owner_inputs,
        account_inputs,
        rmd,
        rules,
        distribution_date=payment_date or min(request.plan.end_date, date(year, 12, 31)),
        available_balances=balances,
        prior_qcd_by_owner=prior_qcd_by_owner,
        prior_rmd_paid_by_owner=prior_rmd_paid_by_owner,
    )
    entries: list[TransactionLedgerEntry] = []
    qcd_by_account: dict[str, Decimal] = {}
    for owner_result in qcd.owners:
        for allocation in owner_result.accounts:
            transaction = AnnualTransactionInput(
                id=f"qcd:{owner_result.owner_id}:{allocation.account_id}:{year}",
                year=year,
                posting_date=payment_date,
                transaction_type=TransactionType.CHARITABLE_GIVING,
                amount=allocation.amount,
                source_account_id=allocation.account_id,
                charitable_method=CharitableGivingMethod.QCD,
            )
            entry = apply_transaction(
                transaction,
                accounts,
                balances,
                activity,
                allow_negative_cash_balance=request.plan.allow_negative_cash_balance,
            )
            if not rules.tax_treatment.qcd_excluded_from_ordinary_income:
                entry = entry.model_copy(update={"taxable_ordinary_income": allocation.amount})
            entries.append(entry)
            qcd_by_account[allocation.account_id] = (
                qcd_by_account.get(allocation.account_id, Decimal("0")) + allocation.amount
            )

    qcd_by_owner = {item.owner_id: item for item in qcd.owners}
    remaining_ira = sum(
        (item.remaining_taxable_rmd for item in qcd_by_owner.values()), Decimal("0")
    )
    taxable_by_group: dict[str, Decimal] = {}
    annual_owners: list[AnnualRmdOwnerResult] = []
    for owner_rmd in rmd.owners:
        owner_qcd = qcd_by_owner[owner_rmd.owner_id]
        destination_id = request.plan.taxable_rmd_destination_account_by_owner.get(
            owner_rmd.owner_id
        )
        if owner_qcd.remaining_taxable_rmd > 0 and destination_id is None:
            raise ValueError(
                f"Owner {owner_rmd.owner_id} requires an explicit taxable RMD destination"
            )
        source_policy = request.plan.taxable_rmd_source_policy
        if owner_qcd.remaining_taxable_rmd > 0 and source_policy is None:
            raise ValueError(
                f"Owner {owner_rmd.owner_id} requires an explicit taxable RMD source policy"
            )
        eligible_account_results = [item for item in owner_rmd.accounts if item.eligible]
        taxable_by_account = (
            _allocate_taxable_rmd_sources(
                year,
                owner_rmd.owner_id,
                owner_qcd.remaining_taxable_rmd,
                eligible_account_results,
                balances,
                source_policy.allocation_method,
                source_policy.account_priority,
                source_policy.explicit_account_amounts,
            )
            if source_policy is not None
            else {item.account_id: Decimal("0") for item in eligible_account_results}
        )
        for account_id, amount in taxable_by_account.items():
            if amount == 0:
                continue
            transaction = AnnualTransactionInput(
                id=f"taxable-rmd:{owner_rmd.owner_id}:{account_id}:{year}",
                year=year,
                posting_date=payment_date,
                transaction_type=TransactionType.RMD_DISTRIBUTION,
                amount=amount,
                source_account_id=account_id,
                destination_account_id=destination_id,
                rmd_obligation_group_id=f"ira:{owner_rmd.owner_id}",
                rmd_obligation_group_type=RmdObligationGroupType.IRA_OWNER_AGGREGATE,
            )
            entry = apply_transaction(
                transaction,
                accounts,
                balances,
                activity,
                allow_negative_cash_balance=request.plan.allow_negative_cash_balance,
            )
            if not rules.tax_treatment.gross_rmd_is_ordinary_income:
                entry = entry.model_copy(update={"taxable_ordinary_income": Decimal("0")})
            entries.append(entry)
        taxable_by_group[f"ira:{owner_rmd.owner_id}"] = owner_qcd.remaining_taxable_rmd
        reported_account_results = [
            item
            for item in owner_rmd.accounts
            if item.eligible or qcd_by_account.get(item.account_id, Decimal("0")) > 0
        ]
        annual_accounts = tuple(
            AnnualRmdAccountResult(
                owner_id=owner_rmd.owner_id,
                source_account_id=item.account_id,
                prior_year_end_balance=prior_year_end_balances[item.account_id],
                divisor=item.divisor,
                gross_rmd=item.required_minimum_distribution,
                qcd=qcd_by_account.get(item.account_id, Decimal("0")),
                taxable_rmd=taxable_by_account.get(item.account_id, Decimal("0")),
                destination_account_id=(
                    destination_id
                    if taxable_by_account.get(item.account_id, Decimal("0")) > 0
                    else None
                ),
            )
            for item in reported_account_results
        )
        annual_owners.append(
            AnnualRmdOwnerResult(
                owner_id=owner_rmd.owner_id,
                gross_rmd=owner_rmd.required_minimum_distribution,
                qcd=owner_qcd.actual_qcd,
                taxable_rmd=owner_qcd.remaining_taxable_rmd,
                rmd_satisfied_by_qcd=owner_qcd.rmd_satisfied_by_qcd,
                destination_account_id=(
                    destination_id if owner_qcd.remaining_taxable_rmd > 0 else None
                ),
                accounts=annual_accounts,
            )
        )
    workplace_entries = {entry.rmd_obligation_group_id: entry for entry in carried_entries}
    pending_groups = {deferred.obligation.group_id for deferred in issued_deferrals.values()}
    for obligation in obligations.obligations:
        if (
            obligation.group_type is not RmdObligationGroupType.TRADITIONAL_401K_PLAN
            or obligation.required_amount == 0
            or obligation.group_id in issued_deferrals
        ):
            continue
        carried = carried_deferrals.get(obligation.group_id)
        if carried is not None and carried.obligation.group_id not in workplace_entries:
            pending_groups.add(obligation.group_id)
            continue
        account_id = obligation.account_ids[0]
        if balances[account_id] < obligation.required_amount:
            raise ValueError(
                f"Insufficient live Traditional 401(k) balance for RMD account {account_id}"
            )
        entry = apply_transaction(
            _workplace_rmd_transaction(obligation, accounts[account_id], year, payment_date),
            accounts,
            balances,
            activity,
            allow_negative_cash_balance=request.plan.allow_negative_cash_balance,
        )
        if not rules.tax_treatment.gross_rmd_is_ordinary_income:
            entry = entry.model_copy(update={"taxable_ordinary_income": Decimal("0")})
        entries.append(entry)
        workplace_entries[obligation.group_id] = entry

    reported_obligations = [
        issued_deferrals[item.group_id].obligation if item.group_id in issued_deferrals else item
        for item in obligations.obligations
    ]
    reported_obligations.extend(item.obligation for item in carried_deferrals.values())
    pending_groups.update(
        item.obligation.group_id
        for item in carried_deferrals.values()
        if item.obligation.group_id not in workplace_entries
    )
    workplace_taxable = sum(
        (entry.taxable_ordinary_income for entry in workplace_entries.values()), Decimal("0")
    )
    workplace_gross = sum(
        (
            item.required_amount
            for item in obligations.obligations
            if item.group_type is RmdObligationGroupType.TRADITIONAL_401K_PLAN
        ),
        Decimal("0"),
    )
    warnings = (
        [f"QCD target capacity shortfall: {qcd.unmet_target}"] if qcd.unmet_target > 0 else []
    )
    results = []
    for item in reported_obligations:
        payment = workplace_entries.get(item.group_id)
        posting_date = payment.posting_date if payment is not None else None
        status: Literal["pending", "paid_on_time", "paid_late"] | None = None
        if item.group_id in pending_groups:
            status = "pending"
        elif posting_date is not None and item.payment_deadline is not None:
            status = "paid_late" if posting_date > item.payment_deadline else "paid_on_time"
            if status == "paid_late":
                warnings.append(
                    f"RMD obligation {item.group_id} paid on {posting_date} "
                    f"after its {item.payment_deadline} deadline"
                )
        results.append(
            AnnualRmdObligationGroupResult(
                **item.model_dump(),
                ytd_paid=(
                    prior_rmd_paid_by_owner.get(item.owner_id, Decimal("0"))
                    if item.group_type is RmdObligationGroupType.IRA_OWNER_AGGREGATE
                    else Decimal("0")
                ),
                taxable_amount=(
                    payment.taxable_ordinary_income
                    if payment is not None
                    else taxable_by_group.get(item.group_id, Decimal("0"))
                ),
                payment_date=posting_date,
                payment_status=status,
            )
        )
    return (
        AnnualRmdQcdResult(
            year=year,
            rule_dataset_id=rules.dataset_id,
            configured_qcd_target=qcd.configured_household_target,
            gross_rmd=rmd.household_rmd + workplace_gross,
            qcd=qcd.actual_qcd,
            taxable_rmd=remaining_ira + workplace_taxable,
            qcd_capacity_shortfall=qcd.unmet_target,
            owners=tuple(annual_owners),
            warnings=tuple(warnings),
            gross_ira_rmd=rmd.household_rmd,
            taxable_ira_rmd=remaining_ira,
            gross_traditional_401k_rmd=workplace_gross,
            taxable_traditional_401k_rmd=workplace_taxable,
            aggregate_gross_rmd=rmd.household_rmd + workplace_gross,
            aggregate_taxable_rmd=remaining_ira + workplace_taxable,
            obligation_groups=tuple(results),
        ),
        entries,
        historical_tax_entries,
    )


def _allocate_taxable_rmd_sources(
    year: int,
    owner_id: str,
    total: Decimal,
    account_results: list[AccountRmdResult],
    live_balances: dict[str, Decimal],
    method: TaxableRmdAllocationMethod,
    account_priority: list[str],
    explicit_account_amounts: dict[int, dict[str, dict[str, Decimal]]],
) -> dict[str, Decimal]:
    account_ids = [item.account_id for item in account_results]
    gross_rmd = {item.account_id: item.required_minimum_distribution for item in account_results}
    if total == 0:
        return {account_id: Decimal("0") for account_id in account_ids}
    if method is TaxableRmdAllocationMethod.EXPLICIT_ACCOUNT_AMOUNTS:
        configured = explicit_account_amounts.get(year, {}).get(owner_id)
        if configured is None:
            raise ValueError(f"Explicit taxable RMD source amounts are required for {year}")
        unknown = set(configured) - set(account_ids)
        if unknown:
            raise ValueError(
                f"Explicit taxable RMD accounts do not belong to owner {owner_id}: "
                f"{', '.join(sorted(unknown))}"
            )
        allocated = {
            account_id: configured.get(account_id, Decimal("0")) for account_id in account_ids
        }
        if sum(allocated.values(), Decimal("0")) != total:
            raise ValueError(
                f"Explicit taxable RMD source amounts for owner {owner_id} must total {total}"
            )
        _validate_live_capacity(owner_id, allocated, live_balances)
        return allocated
    if method is TaxableRmdAllocationMethod.ACCOUNT_PRIORITY:
        ordered = [account_id for account_id in account_priority if account_id in account_ids]
        if not ordered:
            raise ValueError(f"Taxable RMD account_priority is required for owner {owner_id}")
        return _allocate_sequential(total, ordered, live_balances, owner_id)
    if method is TaxableRmdAllocationMethod.STABLE_ACCOUNT_ID:
        return _allocate_sequential(total, sorted(account_ids), live_balances, owner_id)
    weights = {account_id: gross_rmd[account_id] for account_id in account_ids}
    return _allocate_proportionally(total, account_ids, weights, live_balances, owner_id)


def _allocate_sequential(
    total: Decimal,
    account_ids: list[str],
    live_balances: dict[str, Decimal],
    owner_id: str,
) -> dict[str, Decimal]:
    allocated = {account_id: Decimal("0") for account_id in account_ids}
    remaining = total
    for account_id in account_ids:
        amount = min(remaining, live_balances[account_id])
        allocated[account_id] = amount
        remaining -= amount
    if remaining > 0:
        raise ValueError(f"Insufficient eligible IRA balance for owner {owner_id} taxable RMD")
    return allocated


def _allocate_proportionally(
    total: Decimal,
    account_ids: list[str],
    weights: dict[str, Decimal],
    live_balances: dict[str, Decimal],
    owner_id: str,
) -> dict[str, Decimal]:
    allocated = {account_id: Decimal("0") for account_id in account_ids}
    remaining = total
    available = list(account_ids)
    while remaining > 0 and available:
        total_weight = sum((weights[item] for item in available), Decimal("0"))
        if total_weight == 0:
            raise ValueError(f"No account RMD weight is available for owner {owner_id}")
        before = remaining
        for index, account_id in enumerate(available):
            share = (
                remaining
                if index == len(available) - 1
                else (before * weights[account_id] / total_weight).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
            )
            capacity = live_balances[account_id] - allocated[account_id]
            amount = min(share, capacity, remaining)
            allocated[account_id] += amount
            remaining -= amount
        available = [item for item in available if allocated[item] < live_balances[item]]
    if remaining > 0:
        raise ValueError(f"Insufficient eligible IRA balance for owner {owner_id} taxable RMD")
    return allocated


def _validate_live_capacity(
    owner_id: str,
    allocated: dict[str, Decimal],
    live_balances: dict[str, Decimal],
) -> None:
    if any(amount > live_balances[account_id] for account_id, amount in allocated.items()):
        raise ValueError(f"Insufficient eligible IRA balance for owner {owner_id} taxable RMD")


def _calculate_annual_missouri_tax(
    request: ProjectionRequest,
    year: int,
    plan_transactions: list[AnnualTransactionInput],
    social_security_benefits: list[AnnualSocialSecurityBenefit],
    social_security_taxation: SocialSecurityTaxationResult | None,
    rmd_qcd_result: AnnualRmdQcdResult | None,
    federal_tax_result: FederalIncomeTaxResult | None,
    resolved_income: list[ResolvedAnnualIncome],
    rules: MissouriTaxRules | None,
) -> MissouriTaxResult | None:
    residency = request.plan.state_residency
    if residency is None or residency.state_code != "MO":
        return None
    if residency.status.value != "full_year_resident":
        raise ValueError("Only full-year Missouri residency is implemented")
    if request.plan.filing_status_for(year) is not FilingStatus.MARRIED_FILING_JOINTLY:
        raise ValueError("Only Missouri married filing combined is implemented")
    if rules is None:
        raise ValueError(f"No applicable Missouri tax rule dataset exists for {year}")
    if federal_tax_result is None:
        raise ValueError("Missouri tax requires a federal tax result")
    if rmd_qcd_result is not None and rmd_qcd_result.taxable_traditional_401k_rmd > 0:
        obligation = next(
            (
                item
                for item in rmd_qcd_result.obligation_groups
                if item.group_type is RmdObligationGroupType.TRADITIONAL_401K_PLAN
                and item.taxable_amount > 0
            ),
            None,
        )
        if obligation is not None:
            raise ValueError(
                "Missouri tax year "
                f"{year} cannot classify Traditional 401(k) RMD for owner "
                f"{obligation.owner_id}, account {obligation.account_ids[0]}: "
                "unsupported Missouri classification"
            )
    people = {person.id: person for person in request.plan.people}
    components = {
        person.id: {
            "public": Decimal("0"),
            "private": Decimal("0"),
            "wages": Decimal("0"),
            "rmd": Decimal("0"),
            "conversion": Decimal("0"),
            "gross_ss": Decimal("0"),
            "retirement_ss": Decimal("0"),
            "disability_ss": Decimal("0"),
        }
        for person in request.plan.people
    }
    resolved_by_id = {income.income_id: income for income in resolved_income}
    for income in request.plan.income:
        resolved = resolved_by_id.get(income.id)
        if (
            resolved is None
            or income.income_type is not IncomeType.PENSION
            or income.taxable_federal is not True
            or income.taxable_state is not True
        ):
            continue
        if income.owner_id not in people or income.pension_type is None:
            raise ValueError(
                f"Missouri pension {income.id} requires an owner and public/private pension_type"
            )
        key = "public" if income.pension_type is PensionType.PUBLIC else "private"
        components[income.owner_id][key] += resolved.taxable_amount
    for resolved in resolved_income:
        if resolved.income_type is not IncomeType.W2_WAGES:
            continue
        if resolved.owner_id not in people:
            raise ValueError(f"Missouri wages {resolved.income_id} require an owner")
        components[resolved.owner_id]["wages"] += resolved.taxable_amount
    if rmd_qcd_result is not None:
        for owner in rmd_qcd_result.owners:
            components[owner.owner_id]["rmd"] += owner.taxable_rmd
    account_owners = {account.id: account.owner_id for account in request.plan.accounts}
    for transaction in plan_transactions:
        if transaction.transaction_type is not TransactionType.ROTH_CONVERSION:
            continue
        owner_id = account_owners.get(transaction.source_account_id or "")
        if owner_id not in components:
            raise ValueError(f"Roth conversion {transaction.id} requires an owned source account")
        components[owner_id]["conversion"] += _taxable_conversion_amount(transaction)
    taxable_social_security = (
        social_security_taxation.taxable_social_security
        if social_security_taxation is not None
        else Decimal("0")
    )
    total_gross_ss = sum(
        (benefit.gross_benefit for benefit in social_security_benefits), Decimal("0")
    )
    for benefit in social_security_benefits:
        if benefit.benefit_subtype not in {
            SocialSecurityBenefitSubtype.RETIREMENT,
            SocialSecurityBenefitSubtype.DISABILITY,
        }:
            raise ValueError(
                "Missouri Social Security treatment requires retirement or disability subtype"
            )
        components[benefit.owner_id]["gross_ss"] += benefit.gross_benefit
        allocated_taxable = (
            taxable_social_security * benefit.gross_benefit / total_gross_ss
            if total_gross_ss > 0
            else Decimal("0")
        )
        key = (
            "disability_ss"
            if benefit.benefit_subtype is SocialSecurityBenefitSubtype.DISABILITY
            else "retirement_ss"
        )
        components[benefit.owner_id][key] += allocated_taxable
    owners = tuple(
        MissouriOwnerIncome(
            owner_id=person.id,
            date_of_birth=person.date_of_birth,
            taxable_wages=components[person.id]["wages"],
            public_pension=components[person.id]["public"],
            private_pension=components[person.id]["private"],
            taxable_rmd=components[person.id]["rmd"],
            taxable_roth_conversion=components[person.id]["conversion"],
            gross_social_security=components[person.id]["gross_ss"],
            taxable_social_security_retirement=components[person.id]["retirement_ss"],
            taxable_social_security_disability=components[person.id]["disability_ss"],
        )
        for person in request.plan.people
    )
    return calculate_missouri_income_tax(
        owners,
        federal_tax_result.total_federal_tax,
        rules,
    )


def _calculate_annual_federal_tax(
    request: ProjectionRequest,
    year: int,
    plan_transactions: list[AnnualTransactionInput],
    year_entries: list[TransactionLedgerEntry],
    resolved_income: list[ResolvedAnnualIncome],
    social_security_benefits: list[AnnualSocialSecurityBenefit],
    federal_tax_rules: FederalTaxRules | None,
    employment_tax: tuple[OwnerSelfEmploymentTaxResult, ...],
    qbi_rules: QbiRules | None,
) -> tuple[
    AnnualFederalAgiResult | None,
    FederalIncomeTaxResult | None,
    SocialSecurityTaxationResult | None,
    QbiDeductionResult | None,
]:
    if federal_tax_rules is None:
        return None, None, None, None
    if federal_tax_rules.tax_year != year:
        raise ValueError(
            f"Federal tax rules tax year {federal_tax_rules.tax_year} does not match "
            f"projection year {year}"
        )
    filing_status = request.plan.filing_status_for(year)
    if federal_tax_rules.filing_status is not filing_status:
        raise ValueError(
            f"Federal tax rules filing status {federal_tax_rules.filing_status.value} "
            "does not match "
            f"plan filing status {filing_status.value}"
        )

    employment_agi = tuple(
        AnnualSelfEmploymentTaxResult(
            owner_id=row.owner_id,
            net_business_profit=row.net_business_profit,
            regular_self_employment_tax=row.regular_self_employment_tax,
            deductible_employer_equivalent_tax=row.deductible_employer_equivalent_tax,
            dataset_id=row.dataset_id,
            rule_provenance=row.rule_provenance,
        )
        for row in employment_tax
    )
    preliminary_agi = build_annual_federal_agi(
        request,
        year,
        year_entries,
        plan_transactions,
        social_security_benefits,
        None,
        resolved_income,
        employment_agi,
    )
    filer = request.plan.federal_filer_for(year)
    if filer is not None:
        other_tax_sources = {
            source
            for component in preliminary_agi.components
            if component.owner_id != filer
            and component.amount != 0
            and (component.included_in_federal_agi or component.included_in_irmaa_magi)
            for source in component.source_transaction_ids
        }
        other_benefits = {
            f"social-security:{row.source_id}"
            for row in social_security_benefits
            if row.owner_id != filer and row.gross_benefit > 0
        }
        other_withholding = {
            f"income:{row.income_id}"
            for row in resolved_income
            if row.owner_id != filer and row.federal_income_tax_withholding > 0
        }
        other_sources = other_tax_sources | other_benefits | other_withholding
        if other_sources:
            raise CalculationInputError(
                "multiple_federal_filers",
                "A single-filer projection year contains tax sources outside that filer",
                year=year,
                source_ids=tuple(sorted(other_sources)),
            )
    gross_social_security = sum(
        (benefit.gross_benefit for benefit in social_security_benefits),
        Decimal("0"),
    )
    social_security_taxation = calculate_taxable_social_security(
        gross_social_security,
        supported_provisional_income_before_social_security(preliminary_agi),
        federal_tax_rules.social_security_taxation,
    )
    federal_agi = build_annual_federal_agi(
        request,
        year,
        year_entries,
        plan_transactions,
        social_security_benefits,
        social_security_taxation,
        resolved_income,
        employment_agi,
    )
    ordinary_income = supported_federal_ordinary_income(federal_agi)
    qbi_input = request.plan.qbi_by_year.get(year)
    qbi = (
        calculate_qbi_deduction(
            year,
            filing_status,
            max(Decimal("0"), ordinary_income - federal_tax_rules.standard_deduction),
            qbi_input,
            resolved_income,
            employment_tax,
            qbi_rules,
        )
        if qbi_input is not None
        else None
    )
    federal_tax = calculate_federal_income_tax(
        ordinary_income, federal_tax_rules, qbi_deduction=qbi.deduction if qbi else Decimal("0")
    )
    return federal_agi, federal_tax, social_security_taxation, qbi


def _raise_if_unsupported_federal_processing(
    year: int,
    source_ids: list[str],
    federal_tax_rules_by_year: dict[int, FederalTaxRules],
) -> None:
    if not source_ids:
        return
    rules = federal_tax_rules_by_year.get(year)
    if rules is not None and rules.tax_year != year:
        raise ValueError(
            f"Federal tax rules tax year {rules.tax_year} does not match projection year {year}"
        )
    if rules is not None:
        return
    raise CalculationInputError(
        "missing_federal_rules",
        f"Federal tax/AGI processing is unsupported for tax year {year}; "
        f"triggering source IDs: {', '.join(source_ids)}; no explicit rule dataset exists",
        year=year,
        source_ids=tuple(source_ids),
    )


def _federal_processing_source_ids(
    request: ProjectionRequest,
    year: int,
    plan_transactions: list[AnnualTransactionInput],
    resolved_income: list[ResolvedAnnualIncome],
    social_security_benefits: list[AnnualSocialSecurityBenefit],
    year_entries: list[TransactionLedgerEntry],
) -> list[str]:
    """Return deterministic IDs for nonzero activity requiring federal processing."""
    source_ids: list[str] = [f"qbi:{year}"] if year in request.plan.qbi_by_year else []
    for income in resolved_income:
        requires_processing = (
            (
                income.income_type in {IncomeType.W2_WAGES, IncomeType.TAXABLE_INTEREST}
                and income.taxable_amount > 0
            )
            or (income.income_type is IncomeType.PENSION and income.taxable_amount > 0)
            or (
                income.income_type is IncomeType.TAX_EXEMPT_INTEREST
                and income.spendable_cash_amount > 0
            )
        )
        if (
            requires_processing
            or income.income_type is IncomeType.SELF_EMPLOYMENT_NET_INCOME
            or income.federal_income_tax_withholding > 0
        ):
            source_ids.append(f"income:{income.income_id}")
    for source in request.plan.social_security:
        if _social_security_receipts(request.plan, source, year) and source.monthly_benefit > 0:
            source_ids.append(f"social-security:{source.id}")
    accounts = {account.id: account for account in request.plan.accounts}
    for transaction in plan_transactions:
        if (
            transaction.transaction_type is TransactionType.ROTH_CONVERSION
            and (
                transaction.taxable_amount
                if transaction.taxable_amount is not None
                else transaction.amount
            )
            > 0
        ):
            source_ids.append(f"transaction:{transaction.id}")
        elif transaction.transaction_type is TransactionType.WITHDRAWAL:
            withdrawal_source = accounts.get(transaction.source_account_id or "")
            if (
                withdrawal_source is not None
                and withdrawal_source.account_type in _PRETAX_ACCOUNT_TYPES
            ):
                source_ids.append(f"transaction:{transaction.id}")
    for benefit in social_security_benefits:
        if benefit.gross_benefit > 0:
            source_ids.append(f"social-security:{benefit.source_id}")
    for entry in year_entries:
        if (
            entry.transaction_type is TransactionType.RMD_DISTRIBUTION
            and entry.taxable_ordinary_income > 0
        ):
            source_ids.append(f"transaction:{entry.transaction_id}")
    return list(dict.fromkeys(source_ids))


def _taxable_conversion_amount(transaction: AnnualTransactionInput) -> Decimal:
    return (
        transaction.taxable_amount if transaction.taxable_amount is not None else transaction.amount
    )


def _validate_transaction_tax_treatment(
    year: int,
    transactions: list[AnnualTransactionInput],
    accounts: dict[str, AccountInput],
) -> None:
    for transaction in transactions:
        if transaction.transaction_type is TransactionType.INCOME:
            raise ValueError(
                f"Federal tax treatment is unsupported for manual income transaction "
                f"{transaction.id}; use a typed scheduled income source"
            )
        if transaction.transaction_type is not TransactionType.WITHDRAWAL:
            continue
        source = accounts.get(transaction.source_account_id or "")
        if source is not None and source.account_type in _PRETAX_ACCOUNT_TYPES:
            raise ValueError(
                f"Taxable-distribution treatment is not implemented for {year} pretax "
                f"withdrawal {transaction.id}"
            )
        if source is not None:
            raise ValueError(
                f"Federal tax treatment is unsupported for {year} withdrawal "
                f"{transaction.id} from {source.account_type.value}"
            )


def _validate_projection_generated_transaction_types(
    transactions: list[AnnualTransactionInput],
) -> None:
    for transaction in transactions:
        if transaction.transaction_type in {
            TransactionType.FEDERAL_TAX_PAYMENT,
            TransactionType.FEDERAL_TAX_REFUND,
        }:
            raise ValueError("Federal tax payment transactions are generated by the projection")
        if transaction.transaction_type is TransactionType.SOCIAL_SECURITY_INCOME:
            raise ValueError("Social Security income transactions are generated by the projection")
        if transaction.transaction_type is TransactionType.RMD_DISTRIBUTION:
            raise ValueError("RMD distribution transactions are generated by the projection")
        if transaction.transaction_type in {
            TransactionType.MISSOURI_TAX_PAYMENT,
            TransactionType.MISSOURI_TAX_REFUND,
        }:
            raise ValueError("Missouri tax payment transactions are generated by the projection")
        if transaction.transaction_type is TransactionType.MEDICARE_PAYMENT:
            raise ValueError("Medicare payment transactions are generated by the projection")
        if (
            transaction.transaction_type is TransactionType.CHARITABLE_GIVING
            and transaction.charitable_method is CharitableGivingMethod.QCD
        ):
            raise ValueError("QCD transactions are generated by the projection")


def _post_transactions(
    transactions: list[AnnualTransactionInput],
    accounts: dict[str, AccountInput],
    balances: dict[str, Decimal],
    activity: dict[str, AccountActivity],
    plan: PlanInput,
) -> list[TransactionLedgerEntry]:
    return [
        apply_transaction(
            item,
            accounts,
            balances,
            activity,
            allow_negative_cash_balance=plan.allow_negative_cash_balance,
        )
        for item in transactions
    ]


def _reject_early_pretax_movements(
    early: list[AnnualTransactionInput],
    declared: list[AnnualTransactionInput],
    accounts: dict[str, AccountInput],
    obligations: RmdObligationCalculationResult,
    carried: dict[str, _DeferredFirstRmd],
    issued: dict[str, _DeferredFirstRmd],
) -> None:
    owners_due = {item.owner_id for item in obligations.obligations if item.required_amount > 0}
    early_ids = {item.id for item in early}
    for item in declared:
        if item.transaction_type not in {
            TransactionType.ROTH_CONVERSION,
            TransactionType.PRETAX_ROLLOVER,
        }:
            continue
        source = accounts.get(item.source_account_id or "")
        if source is None:
            continue
        group_id = f"traditional-401k:{source.id}"
        carry = carried.get(group_id)
        if (
            (item.id in early_ids and source.owner_id in owners_due)
            or group_id in issued
            or (
                carry is not None
                and item.posting_date is not None
                and item.posting_date < carry.posting_date
            )
        ):
            raise CalculationInputError(
                "rmd_before_pretax_movement",
                "Conversion or rollover cannot precede the modeled RMD settlement date",
                year=obligations.tax_year,
                source_ids=(item.id,),
            )


def _social_security_transactions(
    request: ProjectionRequest,
    year: int,
) -> tuple[list[AnnualSocialSecurityBenefit], list[AnnualTransactionInput]]:
    benefits: list[AnnualSocialSecurityBenefit] = []
    transactions: list[AnnualTransactionInput] = []
    for source in request.plan.social_security:
        receipts = _social_security_receipts(request.plan, source, year)
        if not receipts:
            continue
        gross_benefit = sum((item.amount for item in receipts), Decimal("0"))
        benefits.append(
            AnnualSocialSecurityBenefit(
                source_id=source.id,
                owner_id=source.owner_id,
                benefit_subtype=source.benefit_subtype,
                monthly_benefit=receipts[-1].amount,
                months_received=len(receipts),
                gross_benefit=gross_benefit,
                benefit_period_start=receipts[0].entitlement_month,
                benefit_period_end=receipts[-1].entitlement_month,
                first_receipt_month=receipts[0].receipt_month,
                last_receipt_month=receipts[-1].receipt_month,
                applied_cola_years=receipts[-1].applied_cola_years,
            )
        )
        if request.options.transaction_timing == "dated":
            transactions.extend(
                AnnualTransactionInput(
                    id=f"social-security:{source.id}:{item.receipt_month}",
                    year=year,
                    posting_date=item.receipt_month,
                    transaction_type=TransactionType.SOCIAL_SECURITY_INCOME,
                    amount=item.amount,
                    destination_account_id=source.destination_account_id,
                )
                for item in receipts
                if item.amount > 0
            )
        elif gross_benefit > 0:
            transactions.append(
                AnnualTransactionInput(
                    id=f"social-security:{source.id}:{year}",
                    year=year,
                    transaction_type=TransactionType.SOCIAL_SECURITY_INCOME,
                    amount=gross_benefit,
                    destination_account_id=source.destination_account_id,
                )
            )
    return benefits, transactions


def _social_security_receipts(
    plan: PlanInput,
    source: SocialSecurityInput,
    year: int,
) -> tuple[SocialSecurityReceipt, ...]:
    return social_security_receipts(
        source.claim_date,
        source.monthly_benefit,
        source.annual_cola,
        max(plan.start_date, date(year, 1, 1)),
        min(plan.end_date, date(year, 12, 31)),
        source.receipt_lag_months,
        source.last_entitlement_month,
    )


def _dated_income_transactions(
    plan: PlanInput,
    year: int,
    resolved: list[ResolvedAnnualIncome],
) -> list[AnnualTransactionInput]:
    annual = {item.income_id: item for item in resolved}
    historical = (
        plan.opening_history.income_tax_by_source
        if plan.opening_history is not None and year == plan.start_date.year
        else {}
    )
    sources = {income.id: income for income in plan.income}
    for source_id in historical:
        income = sources.get(source_id)
        if (
            income is None
            or source_id not in annual
            or income.start_date >= plan.start_date
            or year not in income.annual_overrides
        ):
            raise CalculationInputError(
                "unsupported_opening_income_tax_source",
                "Opening tax records require continuing income and an explicit full-year override",
                year=year,
                source_ids=(source_id,),
            )
    transactions: list[AnnualTransactionInput] = []
    owners = {p.id: p.retirement_date for p in plan.people}
    for income in plan.income:
        receipts = [item for item in income.dated_receipts if item.receipt_date.year == year]
        end = (
            owners.get(income.owner_id or "")
            if income.stop_rule is IncomeStopRule.OWNER_RETIREMENT_DATE
            else income.end_date
        )
        for item in receipts:
            if (
                not max(plan.start_date, income.start_date)
                <= item.receipt_date
                <= min(plan.end_date, end or plan.end_date)
            ):
                raise ValueError(
                    f"Dated receipt for income {income.id} is outside its active period"
                )
        if income.id not in annual:
            continue
        row = annual[income.id]
        prior = historical.get(income.id)
        if dated_income_totals(receipts, prior) != (
            row.spendable_cash_amount,
            row.taxable_amount,
            row.federal_income_tax_withholding,
            row.state_income_tax_withholding,
        ):
            raise CalculationInputError(
                "income_receipt_mismatch",
                "Dated receipts must reconcile to resolved cash, taxable income, and withholding",
                year=year,
                source_ids=(f"income:{income.id}",),
            )
        transactions.extend(
            AnnualTransactionInput(
                id=f"income:{income.id}:{year}:{index}",
                year=year,
                posting_date=item.receipt_date,
                transaction_type=TransactionType.INCOME,
                amount=item.spendable_cash,
                destination_account_id=row.destination_account_id,
                income_taxable_amount=item.taxable_amount,
                federal_income_tax_withholding=item.federal_withholding,
                state_income_tax_withholding=item.state_withholding,
                assumption_source=row.assumption_source,
                payroll_deductions_embedded_in_cash=row.payroll_deductions_embedded_in_cash,
            )
            for index, item in enumerate(receipts, 1)
        )
    return transactions


def _income_transactions(
    resolved_income: list[ResolvedAnnualIncome],
) -> list[AnnualTransactionInput]:
    transactions: list[AnnualTransactionInput] = []
    for income in resolved_income:
        if income.spendable_cash_amount == 0:
            continue
        transactions.append(
            AnnualTransactionInput(
                id=f"income:{income.income_id}:{income.year}",
                year=income.year,
                transaction_type=TransactionType.INCOME,
                amount=income.spendable_cash_amount,
                destination_account_id=income.destination_account_id,
                income_taxable_amount=income.taxable_amount,
                federal_income_tax_withholding=income.federal_income_tax_withholding,
                state_income_tax_withholding=income.state_income_tax_withholding,
                payroll_deductions_embedded_in_cash=income.payroll_deductions_embedded_in_cash,
                assumption_source=income.assumption_source,
            )
        )
    return transactions


def _resolve_annual_income(request: ProjectionRequest, year: int) -> list[ResolvedAnnualIncome]:
    """Resolve income without mutating plan inputs; overrides trump annual amounts."""
    plan = request.plan
    period_start, period_end, _ = _growth_period(plan, year)
    resolved: list[ResolvedAnnualIncome] = []
    owners = {person.id: person for person in plan.people}
    for income in plan.income:
        end_date = (
            income.end_date
            if income.stop_rule is IncomeStopRule.EXPLICIT_END_DATE
            else owners[income.owner_id].retirement_date
            if (
                income.stop_rule is IncomeStopRule.OWNER_RETIREMENT_DATE
                and income.owner_id in owners
            )
            else None
        )
        active_start = max(period_start, income.start_date)
        active_end = min(period_end, end_date) if end_date is not None else period_end
        if active_start > active_end:
            continue
        if income.destination_account_id is None:
            raise ValueError(f"Income {income.id} requires a destination cash account")
        override = income.annual_overrides.get(year)
        if override is not None:
            taxable = override.taxable_amount
            cash = override.spendable_cash_amount
            federal_withholding = override.federal_income_tax_withholding
            state_withholding = override.state_income_tax_withholding
            payroll_note = override.payroll_deductions_embedded_in_cash
            source = override.assumption_source or income.assumption_source
            w2_payroll_tax_bases = override.w2_payroll_tax_bases
            self_employment_tax_base = override.self_employment_tax_base
        else:
            taxable = income.annual_taxable_amount or Decimal("0")
            cash = income.annual_spendable_cash_amount or Decimal("0")
            federal_withholding = income.annual_federal_income_tax_withholding
            state_withholding = income.annual_state_income_tax_withholding
            payroll_note = income.payroll_deductions_embedded_in_cash
            source = income.assumption_source
            w2_payroll_tax_bases = income.w2_payroll_tax_bases
            self_employment_tax_base = income.self_employment_tax_base
            if income.income_type is not IncomeType.SELF_EMPLOYMENT_NET_INCOME:
                if _has_partial_boundary_month(active_start, active_end, year):
                    raise ValueError(
                        f"Income {income.id} requires an annual override for "
                        "a mid-month start or stop"
                    )
                months = _active_months(active_start, active_end, year)
                factor = Decimal(months) / Decimal("12")
                taxable = (taxable * factor).quantize(_CENT, rounding=ROUND_HALF_UP)
                cash = (cash * factor).quantize(_CENT, rounding=ROUND_HALF_UP)
                federal_withholding = (federal_withholding * factor).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
                state_withholding = (state_withholding * factor).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
        if income.income_type is IncomeType.UNSPECIFIED and (
            taxable > 0 or federal_withholding > 0 or state_withholding > 0
        ):
            raise CalculationInputError(
                "unclassified_taxable_income",
                "Federal AGI treatment is unsupported for unclassified "
                f"income {income.id} in {year}",
                year=year,
                source_ids=(f"income:{income.id}",),
            )
        resolved.append(
            ResolvedAnnualIncome(
                income_id=income.id,
                year=year,
                owner_id=income.owner_id,
                income_type=income.income_type,
                taxable_amount=taxable,
                spendable_cash_amount=cash,
                federal_income_tax_withholding=federal_withholding,
                state_income_tax_withholding=state_withholding,
                payroll_deductions_embedded_in_cash=payroll_note,
                assumption_source=source,
                destination_account_id=income.destination_account_id,
                w2_payroll_tax_bases=w2_payroll_tax_bases,
                self_employment_tax_base=self_employment_tax_base,
            )
        )
    return resolved


def _active_months(start_date: date, end_date: date | None, year: int) -> int:
    return sum(
        1
        for month in range(1, 13)
        if date(year, month, 1) >= start_date
        and (end_date is None or date(year, month, 1) <= end_date)
    )


def _has_partial_boundary_month(start_date: date, end_date: date | None, year: int) -> bool:
    if start_date.year == year and start_date.day != 1:
        return True
    if end_date is None or end_date.year != year:
        return False
    return end_date.day != monthrange(year, end_date.month)[1]
