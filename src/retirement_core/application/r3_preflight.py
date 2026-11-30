"""Readiness report for the active local r3 planning bundle, without a forecast."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from retirement_core.domain.enums import FilingStatus
from retirement_core.rules.interfaces import RuleDatasetProvider
from retirement_core.rules.missouri_tax import MissouriTaxRules
from retirement_core.rules.models import FederalTaxRules, MedicareIrmaaRules
from retirement_core.rules.rmd_qcd import RmdQcdRules


@dataclass(frozen=True)
class ReadinessCheck:
    area: str
    status: Literal["pass", "blocked", "not_applicable"]
    detail: str


def _format_years(years: list[int]) -> str:
    ranges: list[tuple[int, int]] = []
    for year in years:
        if ranges and year == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], year)
        else:
            ranges.append((year, year))
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


def assess_r3(
    bundle: Mapping[str, Any], provider: RuleDatasetProvider, *, end_year: int | None = None
) -> tuple[ReadinessCheck, ...]:
    policy = bundle["policy"]
    facts = bundle["facts"]
    if policy.get("release_revision") != 3 or bundle["release"] != "11.27.2026 r3":
        raise ValueError("The r3 adapter requires the approved November 27, 2026 r3 release")
    start = date.fromisoformat(facts["scenario_start"]["effective_date"])
    cap: int = bundle["end_year"]
    end = cap if end_year is None else end_year
    if not start.year <= end <= cap:
        raise ValueError("Requested horizon is outside the approved r3 projection window")
    people = ("kevin", "joan")
    birth_dates = [date.fromisoformat(policy["household"][owner + "_dob"]) for owner in people]
    first_medicare = min(dob.year for dob in birth_dates) + int(
        policy["medicare"]["part_b_enroll_age"]
    )
    # A year-level screening window only; this does not establish eligibility on a day.
    first_qcd = min(dob.year + 70 + int(dob.month > 6) for dob in birth_dates)
    checks = [
        ReadinessCheck("Source release", "pass", "Active r3 sources passed local loader checks."),
        ReadinessCheck("Horizon", "pass", f"Requested endpoint {end}; approved cap {cap}."),
        ReadinessCheck("Opening actuals", "blocked", "Statement and payroll cutover not verified."),
        ReadinessCheck(
            "Owner/account mapping", "blocked", "No verified mapping to engine account IDs."
        ),
        ReadinessCheck(
            "Debt", "blocked", "Lender-backed opening principal and dated schedule not verified."
        ),
    ]
    for owner in people:
        event = facts[owner + "_social_security_active"]
        entitlement = date.fromisoformat(event["entitlement_month"] + "-01")
        receipt = date.fromisoformat(event["effective_date"])
        if (receipt.year * 12 + receipt.month) - (entitlement.year * 12 + entitlement.month) != 1:
            checks.append(
                ReadinessCheck(
                    "Social Security timing",
                    "blocked",
                    "Receipt month does not follow entitlement.",
                )
            )
            break
    else:
        checks.append(
            ReadinessCheck(
                "Social Security timing",
                "pass",
                "Receipt month follows entitlement for both owners.",
            )
        )

    for kind, jurisdiction, label, first in (
        ("federal_tax", "US-FED", "Federal ordinary tax", start.year),
        ("missouri_tax", "US-MO", "Missouri income tax", start.year),
        ("medicare_irmaa", "US-FED", "Medicare/IRMAA", first_medicare),
        ("rmd_qcd", "US-FED", "Indexed QCD limits", first_qcd),
    ):
        if first > end:
            checks.append(ReadinessCheck(label, "not_applicable", "Outside the requested horizon."))
            continue
        missing: list[int] = []
        projected: list[int] = []
        for year in range(max(first, start.year), end + 1):
            try:
                if kind == "rmd_qcd":
                    dataset = provider.get_applicable_dataset(kind, jurisdiction, year)
                    RmdQcdRules.from_dataset(dataset).qcd_limit_for_year(year)
                else:
                    dataset = provider.get_dataset(kind, jurisdiction, year)
                    if kind == "federal_tax":
                        FederalTaxRules.from_dataset(dataset, FilingStatus.MARRIED_FILING_JOINTLY)
                    elif kind == "missouri_tax":
                        MissouriTaxRules.from_dataset(dataset)
                    else:
                        MedicareIrmaaRules.from_dataset(dataset)
            except FileNotFoundError, ValueError:
                missing.append(year)
                continue
            if dataset.status == "projected":
                projected.append(year)
        notes = []
        if missing:
            notes.append(f"Missing or unusable: {_format_years(missing)}.")
        if projected:
            notes.append(f"Projected rather than enacted: {_format_years(projected)}.")
        checks.append(
            ReadinessCheck(
                label,
                "blocked" if missing or projected else "pass",
                " ".join(notes) or "Required years have datasets.",
            )
        )
    checks.append(
        ReadinessCheck(
            "Policy execution",
            "blocked",
            "Missing adaptive spending, owner reserves, conversion backoff and survivor policies.",
        )
    )
    return tuple(checks)
