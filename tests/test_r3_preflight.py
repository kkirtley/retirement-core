from pathlib import Path

import pytest

from retirement_core.application.r3_preflight import assess_r3
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


def _synthetic_bundle():
    return {
        "release": "11.27.2026 r3",
        "end_year": 2057,
        "policy": {
            "release_revision": 3,
            "household": {"kevin_dob": "1967-02-01", "joan_dob": "1967-07-01"},
            "medicare": {"part_b_enroll_age": 65},
        },
        "facts": {
            "scenario_start": {"effective_date": "2026-11-24"},
            "kevin_social_security_active": {
                "entitlement_month": "2035-12",
                "effective_date": "2036-01-01",
            },
            "joan_social_security_active": {
                "entitlement_month": "2029-03",
                "effective_date": "2029-04-01",
            },
        },
        "balances": {"private-marker": "never print"},
    }


def test_readiness_reports_first_rule_gaps_without_balances():
    rows = {
        item.area: item
        for item in assess_r3(_synthetic_bundle(), JsonRuleDatasetProvider(Path("data/rules")))
    }
    assert rows["Federal ordinary tax"].detail == "Missing or unusable: 2028-2057."
    assert rows["Medicare/IRMAA"].detail == "Missing or unusable: 2032-2057."
    assert "2027-2057" in rows["Missouri income tax"].detail
    assert rows["Social Security timing"].status == "pass"
    assert "private-marker" not in str(rows)


def test_readiness_rejects_out_of_policy_horizon():
    provider = JsonRuleDatasetProvider(Path("data/rules"))
    with pytest.raises(ValueError, match="approved r3"):
        assess_r3(_synthetic_bundle(), provider, end_year=2058)
    rows = {item.area: item for item in assess_r3(_synthetic_bundle(), provider, end_year=2026)}
    assert rows["Medicare/IRMAA"].status == "not_applicable"
