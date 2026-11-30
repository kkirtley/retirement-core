import json
from pathlib import Path

from retirement_core.application.services import ProjectionService
from retirement_core.domain.models import ProjectionRequest
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


def test_baseline_projection_reconciles() -> None:
    payload = json.loads(Path("examples/baseline_plan.json").read_text(encoding="utf-8"))
    request = ProjectionRequest.model_validate(payload)
    result = ProjectionService(JsonRuleDatasetProvider(Path("data/rules"))).run(request)
    assert result.engine_version == "0.1.0"
    roth_results = [row for row in result.annual_accounts if row.account_id == "person_a_roth"]
    assert len(result.annual_accounts) == 2
    assert roth_results[0].ending_balance == 106000
    assert result.annual_household[0].total_federal_liability == 1780
    assert result.annual_household[0].cash_surplus == 48220
