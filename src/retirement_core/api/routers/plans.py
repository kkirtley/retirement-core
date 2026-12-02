from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from retirement_core.api.calculation_errors import RequestValidationIssue
from retirement_core.api.dependencies import get_rule_provider
from retirement_core.api.examples import SYNTHETIC_PLAN
from retirement_core.application.plan_preflight import (
    PlanPreflightRequest,
    PlanPreflightResult,
    assess_plan,
)
from retirement_core.domain.models import PlanInput
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


class PlanRequestValidationErrorResponse(BaseModel):
    detail: list[RequestValidationIssue]


router = APIRouter(
    prefix="/plans",
    tags=["plans"],
    responses={
        422: {
            "model": PlanRequestValidationErrorResponse,
            "description": "The plan request failed input validation.",
        }
    },
)


class PlanValidationResponse(BaseModel):
    valid: Literal[True]
    errors: list[str] = Field(description="Empty for an accepted plan.")
    warnings: list[str] = Field(description="Empty for an accepted plan.")
    schema_version: str = Field(description="Schema version reported by the accepted plan.")


@router.post(
    "/preflight",
    operation_id="preflight_plan_api_v1_plans_preflight_post",
    response_description="Plan readiness checks and rule coverage.",
)
def preflight_plan(
    request: Annotated[
        PlanPreflightRequest,
        Body(
            description="A projection request with optional readiness evidence.",
            openapi_examples={
                "missing_evidence": {
                    "summary": "Synthetic plan with evidence intentionally omitted",
                    "value": {"projection": {"plan": SYNTHETIC_PLAN}},
                }
            },
        ),
    ],
    rules: Annotated[JsonRuleDatasetProvider, Depends(get_rule_provider)],
) -> PlanPreflightResult:
    """Assess whether a plan is ready to run without starting a projection.

    Check the `ready` flag, individual checks, and rule coverage in the response.
    A completed preflight can return HTTP 200 with `ready: false` when evidence
    is missing or rules are unavailable. Use synthetic evidence in Swagger UI.
    """
    return assess_plan(request, rules)


@router.post(
    "/validate",
    operation_id="validate_plan_api_v1_plans_validate_post",
    response_model=PlanValidationResponse,
    response_description="The plan passed input validation.",
)
def validate_plan(
    plan: Annotated[
        PlanInput,
        Body(
            description="The plan object, without a projection request wrapper.",
            openapi_examples={
                "synthetic": {"summary": "One person and one cash account", "value": SYNTHETIC_PLAN}
            },
        ),
    ],
) -> dict[str, object]:
    """Validate a plan's schema, dates, and input relationships.

    A 200 response confirms input validation. Use a projection run to check rule
    availability and calculate results. Invalid input returns a 422 with field details.
    """
    return {"valid": True, "errors": [], "warnings": [], "schema_version": plan.schema_version}
