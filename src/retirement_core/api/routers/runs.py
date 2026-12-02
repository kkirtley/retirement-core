from typing import Annotated

from fastapi import APIRouter, Body, Depends

from retirement_core.api.calculation_errors import (
    CALCULATION_ERROR_RESPONSES,
    checked_calculation,
)
from retirement_core.api.dependencies import get_projection_service
from retirement_core.api.examples import SYNTHETIC_PLAN
from retirement_core.application.services import ProjectionService
from retirement_core.domain.models import ProjectionRequest, ProjectionResult

router = APIRouter(prefix="/runs", tags=["runs"])


@router.post(
    "",
    operation_id="create_run_api_v1_runs_post",
    response_model=ProjectionResult,
    response_description="Reconciled projection results, ledger transactions, and rule provenance.",
    responses=CALCULATION_ERROR_RESPONSES,
)
def create_run(
    request: Annotated[
        ProjectionRequest,
        Body(
            description="A plan and optional run settings such as scenario ID and timing mode.",
            openapi_examples={
                "synthetic": {
                    "summary": "Project a one-year cash-only plan",
                    "value": {
                        "plan": SYNTHETIC_PLAN,
                        "options": {"persist_results": False, "scenario_id": "swagger-example"},
                    },
                }
            },
        ),
    ],
    service: Annotated[ProjectionService, Depends(get_projection_service)],
) -> ProjectionResult:
    """Run an in-memory, deterministic household projection.

    Send `plan` and optionally `options`. Annual timing is the default. Dated timing
    requires explicit posting dates and scheduled receipts where applicable. Use the
    annual account and household rows for totals, the transaction ledger for posting
    detail, and provenance for the applied rules. This route does not persist results.
    Unsupported inputs and missing required datasets return HTTP 422.
    """
    return checked_calculation(lambda: service.run(request))
