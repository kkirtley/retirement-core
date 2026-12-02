from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from retirement_core import __version__

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok"]
    engine_version: str = Field(description="Installed retirement-core engine version.")


@router.get(
    "/health",
    operation_id="health_api_v1_health_get",
    response_model=HealthResponse,
    response_description="The API process is responding.",
)
def health() -> dict[str, str]:
    """Check process liveness. The check does not load rule datasets or query the database."""
    return {"status": "ok", "engine_version": __version__}
