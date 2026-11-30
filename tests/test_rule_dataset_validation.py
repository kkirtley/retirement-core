import json
from pathlib import Path

import pytest

from retirement_core.domain.enums import FilingStatus
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider
from retirement_core.rules.models import FederalTaxRules, MedicareIrmaaRules
from retirement_core.rules.rmd_qcd import RmdQcdRules

RULES_PATH = Path("data/rules")
MFJ = FilingStatus.MARRIED_FILING_JOINTLY


@pytest.fixture
def provider() -> JsonRuleDatasetProvider:
    return JsonRuleDatasetProvider(RULES_PATH)


@pytest.mark.parametrize(
    ("brackets", "message"),
    [
        ([], "At least one"),
        ([("1", None, "0.10")], "contiguous and start at zero"),
        ([("0", "100", "0.10"), ("101", None, "0.20")], "contiguous and start at zero"),
        ([("0", "100", "0.20"), ("100", None, "0.10")], "rates must not decrease"),
        ([("0", None, "0.10"), ("0", None, "0.20")], "Only the final"),
        ([("0", "0", "0.10"), ("0", None, "0.20")], "upper bound must exceed"),
        ([("0", "100", "0.10")], "final ordinary-income bracket must be unbounded"),
    ],
)
def test_federal_rules_reject_invalid_brackets(provider, brackets, message) -> None:
    dataset = provider.get_dataset("federal_tax", "US-FED", 2026)
    status_rules = dataset.values["filing_statuses"][MFJ]
    status_rules["ordinary_income_brackets"] = [
        {"lower_bound": lower, "upper_bound": upper, "rate": rate}
        for lower, upper, rate in brackets
    ]

    with pytest.raises(ValueError, match=message):
        FederalTaxRules.from_dataset(dataset, MFJ)


def test_federal_rules_require_an_increasing_social_security_threshold(provider) -> None:
    dataset = provider.get_dataset("federal_tax", "US-FED", 2026)
    taxation = dataset.values["filing_statuses"][MFJ]["social_security_taxation"]
    taxation["adjusted_base_amount"] = taxation["base_amount"]

    with pytest.raises(ValueError, match="adjusted base must exceed"):
        FederalTaxRules.from_dataset(dataset, MFJ)


@pytest.mark.parametrize(
    ("bounds", "message"),
    [
        ([], "tiers are required"),
        ([("0", None)], "unbounded below"),
        ([(None, "100"), ("101", None)], "boundaries must be contiguous"),
        ([(None, "100"), ("100", "99"), ("99", None)], "upper bound must exceed"),
        ([(None, "100")], "unbounded above"),
    ],
)
def test_medicare_rules_reject_invalid_tiers(provider, bounds, message) -> None:
    dataset = provider.get_dataset("medicare_irmaa", "US-FED", 2026)
    dataset.values["filing_statuses"][MFJ]["tiers"] = [
        {
            "lower_bound": lower,
            "upper_bound": upper,
            "lower_inclusive": False,
            "upper_inclusive": True,
            "part_b_irmaa_monthly": "0",
            "part_d_irmaa_monthly": "0",
        }
        for lower, upper in bounds
    ]

    with pytest.raises(ValueError, match=message):
        MedicareIrmaaRules.from_dataset(dataset)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("rmd_start_age_schedule", [], "start-age schedule cannot be empty"),
        ("uniform_lifetime_table", {}, "Lifetime Table cannot be empty"),
        ("uniform_lifetime_table", {"75": "0"}, "divisors must be positive"),
    ],
)
def test_rmd_rules_reject_invalid_age_and_divisor_tables(provider, field, value, message) -> None:
    dataset = provider.get_applicable_dataset("rmd_qcd", "US-FED", 2026)
    dataset.values[field] = value

    with pytest.raises(ValueError, match=message):
        RmdQcdRules.from_dataset(dataset)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"tax_year": 2027}, "does not match requested year 2026"),
        ({"dataset_type": "rmd_qcd"}, "does not match US-FED federal_tax"),
        ({"jurisdiction": "US-MO"}, "does not match US-FED federal_tax"),
    ],
)
def test_provider_rejects_metadata_that_disagrees_with_lookup_path(tmp_path, overrides, message):
    dataset = json.loads((RULES_PATH / "federal_tax/US-FED/2026.json").read_text(encoding="utf-8"))
    directory = tmp_path / "federal_tax" / "US-FED"
    directory.mkdir(parents=True)
    (directory / "2026.json").write_text(json.dumps({**dataset, **overrides}), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        JsonRuleDatasetProvider(tmp_path).get_dataset("federal_tax", "US-FED", 2026)


def test_applicable_dataset_respects_effective_window_and_numeric_version(provider, tmp_path):
    dataset = provider.get_applicable_dataset("rmd_qcd", "US-FED", 2026)
    directory = tmp_path / "rmd_qcd" / "US-FED"
    directory.mkdir(parents=True)
    for version, start, end in (
        ("1.9", "2026-01-01", "2026-12-31"),
        ("1.10", "2026-01-01", "2026-12-31"),
        ("1.11", None, None),
        ("1.12", "2026-01-01", "2026-12-30"),
        ("1.13", "2027-01-01", None),
    ):
        values = dataset.model_dump(mode="json")
        values.update(version=version, effective_from=start, effective_to=end)
        (directory / f"{version}.json").write_text(json.dumps(values), encoding="utf-8")

    test_provider = JsonRuleDatasetProvider(tmp_path)

    assert test_provider.get_applicable_dataset("rmd_qcd", "US-FED", 2026).version == "1.10"
    assert test_provider.get_applicable_dataset("rmd_qcd", "US-FED", 2027).version == "1.13"
    with pytest.raises(FileNotFoundError, match="year=2025"):
        test_provider.get_applicable_dataset("rmd_qcd", "US-FED", 2025)
