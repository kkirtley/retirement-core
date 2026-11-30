from functools import lru_cache

from retirement_core.application.calculators import CalculatorService
from retirement_core.application.services import ProjectionService
from retirement_core.config import get_settings
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


@lru_cache
def get_rule_provider() -> JsonRuleDatasetProvider:
    return JsonRuleDatasetProvider(get_settings().rules_path)


@lru_cache
def get_projection_service() -> ProjectionService:
    return ProjectionService(get_rule_provider())


@lru_cache
def get_calculator_service() -> CalculatorService:
    return CalculatorService(get_rule_provider())
