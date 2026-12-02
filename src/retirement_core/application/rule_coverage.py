from datetime import date
from typing import Literal

from pydantic import BaseModel

from retirement_core.domain.enums import AccountType, DatasetStatus, FilingStatus, QcdTargetMode
from retirement_core.domain.models import PlanInput, QcdPolicyInput
from retirement_core.rules.interfaces import RuleDatasetProvider
from retirement_core.rules.missouri_tax import MissouriTaxRules
from retirement_core.rules.models import FederalTaxRules, MedicareIrmaaRules, RuleDataset
from retirement_core.rules.qbi import QbiRules
from retirement_core.rules.rmd_qcd import RmdQcdRules
from retirement_core.rules.self_employment_tax import FederalSelfEmploymentTaxRules

type RuleKind = Literal[
    "federal_tax",
    "missouri_tax",
    "medicare_irmaa",
    "rmd_qcd",
    "qcd_limit",
    "federal_self_employment_tax",
    "federal_qbi",
]


class RuleCoverageCheck(BaseModel):
    rule_kind: RuleKind | Literal["state_tax"]
    year: int
    status: Literal["pass", "blocked"]
    code: str
    dataset_id: str | None = None
    dataset_status: DatasetStatus | None = None


def assess_rule_coverage(
    plan: PlanInput,
    provider: RuleDatasetProvider,
    projected_rule_dataset_ids: frozenset[str],
) -> tuple[RuleCoverageCheck, ...]:
    checks: list[RuleCoverageCheck] = []
    account_types = {account.account_type for account in plan.accounts}
    has_ira = AccountType.TRADITIONAL_IRA in account_types
    has_pretax = has_ira or AccountType.TRADITIONAL_401K in account_types
    state = plan.state_residency.state_code if plan.state_residency else None
    policy = plan.giving_policy.qcd_policy
    enrollment_dates = (
        [
            value
            for person in plan.medicare.people
            for value in (person.part_b_enrollment_date, person.part_d_enrollment_date)
            if value is not None
        ]
        if plan.medicare is not None
        else []
    )
    for year in range(plan.start_date.year, plan.end_date.year + 1):
        kinds: list[RuleKind] = ["federal_tax"]
        qbi_input = plan.qbi_by_year.get(year)
        if qbi_input is not None and qbi_input.confirmed_deduction is None:
            kinds.append("federal_qbi")
        if plan.has_self_employment_for(year):
            kinds.append("federal_self_employment_tax")
        if state == "MO":
            kinds.append("missouri_tax")
        if has_pretax:
            kinds.append("rmd_qcd")
        if has_ira and _qcd_cap_may_apply(policy, year):
            kinds.append("qcd_limit")
        end = min(date(year, 12, 31), plan.end_date)
        if any(enrollment <= end for enrollment in enrollment_dates):
            kinds.append("medicare_irmaa")
        checks.extend(
            _check_rule(kind, year, plan, provider, projected_rule_dataset_ids) for kind in kinds
        )
        if state is not None and state != "MO":
            checks.append(
                RuleCoverageCheck(
                    rule_kind="state_tax",
                    year=year,
                    status="blocked",
                    code="unsupported_state_tax",
                )
            )
    return tuple(checks)


def _qcd_cap_may_apply(policy: QcdPolicyInput, year: int) -> bool:
    override = policy.annual_overrides.get(year)
    if not policy.enabled or year in policy.paused_years or (override and override.paused):
        return False
    if override is not None and override.target_amount is not None:
        return override.target_amount > 0
    if policy.target_mode is QcdTargetMode.FIXED_FLOOR:
        return policy.annual_qcd_floor > 0
    return policy.target_mode in (
        QcdTargetMode.HOUSEHOLD_RMD,
        QcdTargetMode.MAX_OF_FLOOR_AND_HOUSEHOLD_RMD,
    )


def _check_rule(
    kind: RuleKind,
    year: int,
    plan: PlanInput,
    provider: RuleDatasetProvider,
    projected_rule_dataset_ids: frozenset[str],
) -> RuleCoverageCheck:
    dataset = None
    code = "rule_available"
    try:
        dataset = _load_rule(kind, year, plan, provider)
    except FileNotFoundError:
        code = "missing_rule_dataset"
    except ValueError:
        code = "invalid_rule_dataset"
    if dataset is not None and dataset.status is DatasetStatus.PROJECTED:
        code = (
            "projected_rule_selected"
            if dataset.dataset_id in projected_rule_dataset_ids
            else "projected_rule_not_selected"
        )
    return RuleCoverageCheck(
        rule_kind=kind,
        year=year,
        status="pass" if code in {"rule_available", "projected_rule_selected"} else "blocked",
        code=code,
        dataset_id=dataset.dataset_id if dataset else None,
        dataset_status=dataset.status if dataset else None,
    )


def _load_rule(
    kind: RuleKind, year: int, plan: PlanInput, provider: RuleDatasetProvider
) -> RuleDataset:
    if kind in ("rmd_qcd", "qcd_limit"):
        dataset = provider.get_applicable_dataset("rmd_qcd", "US-FED", year)
        rules = RmdQcdRules.from_dataset(dataset)
        year_end = date(year, 12, 31)
        if not (
            rules.effective_from <= year_end
            and (rules.effective_to is None or year_end <= rules.effective_to)
        ):
            raise ValueError("Inapplicable RMD/QCD rules")
        if kind == "qcd_limit":
            rules.qcd_limit_for_year(year)
        return dataset

    jurisdiction = "US-MO" if kind == "missouri_tax" else "US-FED"
    dataset = (
        provider.get_applicable_dataset(kind, jurisdiction, year)
        if kind == "missouri_tax"
        else provider.get_dataset(kind, jurisdiction, year)
    )
    dataset_year = dataset.premium_year if kind == "medicare_irmaa" else dataset.tax_year
    if dataset_year != year:
        raise ValueError("Rule dataset year mismatch")
    if kind == "federal_tax":
        FederalTaxRules.from_dataset(dataset, plan.filing_status_for(year))
    elif kind == "federal_qbi":
        QbiRules.from_dataset(dataset).threshold_for(plan.filing_status_for(year))
    elif kind == "federal_self_employment_tax":
        employment_rules = FederalSelfEmploymentTaxRules.from_dataset(dataset)
        if plan.filing_status_for(year) not in employment_rules.additional_medicare_thresholds:
            raise ValueError("Unsupported self-employment filing status")
    elif kind == "missouri_tax":
        if plan.filing_status_for(year) is not FilingStatus.MARRIED_FILING_JOINTLY:
            raise ValueError("Unsupported Missouri filing status")
        MissouriTaxRules.from_dataset(dataset)
    else:
        medicare_rules = MedicareIrmaaRules.from_dataset(dataset)
        lookback_year = year - medicare_rules.magi_lookback_years
        lookback_status = plan.filing_status_for(lookback_year)
        if plan.medicare is not None and lookback_year < plan.start_date.year:
            lookback_status = next(
                (
                    record.filing_status
                    for record in plan.medicare.historical_tax_records
                    if record.tax_year == lookback_year
                ),
                lookback_status,
            )
        if lookback_status not in medicare_rules.filing_statuses:
            raise ValueError("Unsupported Medicare filing status")
    return dataset
