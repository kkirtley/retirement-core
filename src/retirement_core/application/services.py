from datetime import date

from retirement_core.domain.enums import AccountType
from retirement_core.domain.errors import CalculationInputError
from retirement_core.domain.models import ProjectionRequest, ProjectionResult
from retirement_core.engine.projection import run_projection
from retirement_core.rules.interfaces import RuleDatasetProvider
from retirement_core.rules.missouri_tax import MissouriTaxRules
from retirement_core.rules.models import FederalTaxRules, MedicareIrmaaRules
from retirement_core.rules.rmd_qcd import RmdQcdRules


class ProjectionService:
    def __init__(self, rule_provider: RuleDatasetProvider) -> None:
        self._rule_provider = rule_provider

    def run(self, request: ProjectionRequest) -> ProjectionResult:
        status_provenance: dict[str, str] = {}
        federal_tax_rules_by_year: dict[int, FederalTaxRules] = {}
        for year in range(request.plan.start_date.year, request.plan.end_date.year + 1):
            try:
                dataset = self._rule_provider.get_dataset("federal_tax", "US-FED", year)
            except FileNotFoundError:
                continue
            federal_tax_rules_by_year[year] = FederalTaxRules.from_dataset(
                dataset, request.plan.filing_status
            )
            status_provenance[f"federal_tax_dataset_status:{year}"] = dataset.status.value
        rmd_qcd_rules_by_year: dict[int, RmdQcdRules] = {}
        pretax_account_types = {AccountType.TRADITIONAL_IRA, AccountType.TRADITIONAL_401K}
        pretax_accounts = [
            account
            for account in request.plan.accounts
            if account.account_type in pretax_account_types
        ]
        owner_ids = {person.id for person in request.plan.people}
        orphaned = tuple(
            f"account:{account.id}"
            for account in pretax_accounts
            if account.owner_id not in owner_ids
        )
        if orphaned:
            raise CalculationInputError(
                "unknown_retirement_account_owner",
                "Pretax accounts require a known owner and date of birth for RMD processing",
                source_ids=orphaned,
            )
        if pretax_accounts:
            for year in range(request.plan.start_date.year, request.plan.end_date.year + 1):
                try:
                    dataset = self._rule_provider.get_applicable_dataset("rmd_qcd", "US-FED", year)
                except FileNotFoundError as error:
                    raise CalculationInputError(
                        "missing_rmd_rules",
                        f"No applicable RMD/QCD rule dataset exists for projection year {year}",
                        year=year,
                    ) from error
                rmd_qcd_rules_by_year[year] = RmdQcdRules.from_dataset(dataset)
                status_provenance[f"rmd_qcd_dataset_status:{year}"] = dataset.status.value
        missouri_tax_rules_by_year: dict[int, MissouriTaxRules] = {}
        if (
            request.plan.state_residency is not None
            and request.plan.state_residency.state_code == "MO"
        ):
            for year in range(request.plan.start_date.year, request.plan.end_date.year + 1):
                try:
                    dataset = self._rule_provider.get_applicable_dataset(
                        "missouri_tax", "US-MO", year
                    )
                except FileNotFoundError as error:
                    raise CalculationInputError(
                        "missing_missouri_rules",
                        f"No applicable Missouri tax rule dataset exists for {year}",
                        year=year,
                    ) from error
                missouri_tax_rules_by_year[year] = MissouriTaxRules.from_dataset(dataset)
                status_provenance[f"missouri_tax_dataset_status:{year}"] = dataset.status.value
        medicare_irmaa_rules_by_year: dict[int, MedicareIrmaaRules] = {}
        if request.plan.medicare is not None:
            for year in range(request.plan.start_date.year, request.plan.end_date.year + 1):
                end = min(date(year, 12, 31), request.plan.end_date)
                if not any(
                    (
                        person.part_b_enrollment_date is not None
                        and person.part_b_enrollment_date <= end
                    )
                    or (
                        person.part_d_enrollment_date is not None
                        and person.part_d_enrollment_date <= end
                    )
                    for person in request.plan.medicare.people
                ):
                    continue
                try:
                    dataset = self._rule_provider.get_dataset("medicare_irmaa", "US-FED", year)
                except FileNotFoundError as error:
                    raise CalculationInputError(
                        "missing_medicare_rules",
                        f"No applicable Medicare/IRMAA rule dataset exists for {year}",
                        year=year,
                    ) from error
                medicare_irmaa_rules_by_year[year] = MedicareIrmaaRules.from_dataset(dataset)
                status_provenance[f"medicare_irmaa_dataset_status:{year}"] = dataset.status.value
        result = run_projection(
            request,
            rmd_qcd_rules_by_year=rmd_qcd_rules_by_year,
            missouri_tax_rules_by_year=missouri_tax_rules_by_year,
            medicare_irmaa_rules_by_year=medicare_irmaa_rules_by_year,
            federal_tax_rules_by_year=federal_tax_rules_by_year,
        )
        result.provenance.update(status_provenance)
        return result
