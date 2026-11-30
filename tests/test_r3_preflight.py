import sys
from pathlib import Path
from pprint import pformat

import pytest

from retirement_core.application.r3_preflight import assess_r3
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider
from retirement_core.preflight_r3 import main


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


def test_readiness_blocks_mismatched_release():
    bundle = _synthetic_bundle()
    bundle["policy"]["release_revision"] = 2
    with pytest.raises(ValueError, match="requires the approved"):
        assess_r3(bundle, JsonRuleDatasetProvider(Path("data/rules")))


def test_readiness_blocks_social_security_receipt_in_entitlement_month():
    bundle = _synthetic_bundle()
    bundle["facts"]["joan_social_security_active"]["effective_date"] = "2029-03-31"

    checks = assess_r3(bundle, JsonRuleDatasetProvider(Path("data/rules")), end_year=2026)
    rows = {row.area: row for row in checks}

    assert rows["Social Security timing"].status == "blocked"
    assert rows["Social Security timing"].detail == "Receipt month does not follow entitlement."


@pytest.mark.parametrize("loader_fails", [False, True])
def test_cli_uses_local_loader_and_redacts_private_details(
    tmp_path, monkeypatch, capsys, loader_fails
):
    engine = tmp_path / "engine"
    engine.mkdir()
    body = (
        'raise ValueError("private-marker")'
        if loader_fails
        else f"return {pformat(_synthetic_bundle())}"
    )
    (engine / "sources.py").write_text(f"def load(root):\n    {body}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setattr(
        sys, "argv", ["preflight_r3", "--retirement-root", str(tmp_path), "--end-year", "2026"]
    )

    assert main() == 2

    output = capsys.readouterr().out
    assert "private-marker" not in output
    if loader_fails:
        assert output == (
            "blocked: local source, release, or horizon validation failed; "
            "private details omitted\n"
        )
    else:
        assert "pass: Source release:" in output
        assert "blocked: Opening actuals:" in output
        assert "not_applicable: Medicare/IRMAA:" in output


def test_cli_redacts_missing_loader_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setattr(sys, "argv", ["preflight_r3", "--retirement-root", str(tmp_path)])

    assert main() == 2
    assert str(tmp_path) not in capsys.readouterr().out
