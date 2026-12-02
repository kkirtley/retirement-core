from collections.abc import Callable
from decimal import Decimal

from retirement_core.domain.enums import AccountType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ProjectionRequest, ProjectionResult
from retirement_core.domain.roth_backoff import (
    RothConversionBackoffInput,
    RothConversionBackoffResult,
    RothConversionCandidate,
)
from retirement_core.engine.transactions import InsufficientAccountBalance


def run_with_roth_backoff(
    request: ProjectionRequest,
    policy: RothConversionBackoffInput,
    project: Callable[[ProjectionRequest], ProjectionResult],
) -> ProjectionResult:
    plan = request.plan
    conversion = next(item for item in plan.transactions if item.id == policy.transaction_id)
    year = conversion.year
    cash_owners = {
        account.id: account.owner_id
        for account in plan.accounts
        if account.account_type is AccountType.CASH
    }
    without_conversion = [item for item in plan.transactions if item.id != policy.transaction_id]
    baseline = project(
        request.model_copy(
            update={
                "plan": plan.model_copy(
                    update={"transactions": without_conversion, "roth_conversion_backoff": None}
                )
            }
        )
    )
    candidates: list[RothConversionCandidate] = []
    tested_amounts = sorted({conversion.amount, *policy.fallback_amounts}, reverse=True)
    for amount in (*tested_amounts, Decimal("0")):
        if amount == 0:
            result = baseline
        else:
            transactions = [
                item.model_copy(update={"amount": amount, "taxable_amount": amount})
                if item.id == policy.transaction_id
                else item
                for item in plan.transactions
            ]
            trial = plan.model_copy(
                update={"transactions": transactions, "roth_conversion_backoff": None}
            )
            try:
                result = project(request.model_copy(update={"plan": trial}))
            except InsufficientAccountBalance:
                candidates.append(
                    RothConversionCandidate(amount=amount, outcome="insufficient_account_balance")
                )
                continue

        ceiling = policy.federal_taxable_income_ceiling
        if amount > 0 and ceiling is not None:
            tax = next(
                row.federal_tax_result for row in result.annual_household if row.year == year
            )
            if tax is None:
                raise CalculationInputError(
                    "missing_federal_rules",
                    "A federal tax result is required for the conversion ceiling",
                    year=year,
                    source_ids=(policy.transaction_id,),
                )
            if tax.taxable_income > ceiling:
                candidates.append(
                    RothConversionCandidate(amount=amount, outcome="federal_taxable_income_ceiling")
                )
                continue

        year_end_cash = dict.fromkeys(policy.owner_cash_reserves, Decimal("0"))
        for account in result.annual_accounts:
            owner = cash_owners.get(account.account_id)
            if account.year == year and owner is not None and owner in year_end_cash:
                year_end_cash[owner] += account.ending_balance
        out_of_reserve = tuple(
            owner
            for owner, minimum in policy.owner_cash_reserves.items()
            if year_end_cash[owner] < minimum
        )
        if out_of_reserve:
            candidates.append(
                RothConversionCandidate(amount=amount, outcome="year_end_cash_reserve")
            )
            if amount == 0:
                raise CalculationInputError(
                    "owner_cash_reserve_unmet",
                    "The projection ends the year below the minimum owner cash reserve "
                    "even without the elective conversion",
                    year=year,
                    source_ids=tuple(f"person:{owner}" for owner in out_of_reserve),
                )
            continue

        candidates.append(RothConversionCandidate(amount=amount, outcome="selected"))
        return result.model_copy(
            update={
                "roth_conversion_backoff": RothConversionBackoffResult(
                    year=year,
                    transaction_id=policy.transaction_id,
                    selected_amount=amount,
                    owner_year_end_cash=year_end_cash,
                    candidates=tuple(candidates),
                )
            }
        )
    raise RuntimeError("Conversion selection must evaluate zero as the final fallback")
