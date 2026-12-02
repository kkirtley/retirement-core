from collections.abc import Callable
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from retirement_core.domain.errors import CalculationInputError


class RequestValidationIssue(BaseModel):
    model_config = ConfigDict(extra="allow")

    loc: list[str | int] = Field(description="Location of the invalid or missing input.")
    msg: str = Field(description="Human-readable validation message.")
    type: str = Field(description="Validation error category.")


class CalculationErrorDetail(BaseModel):
    code: str = Field(description="Machine-readable calculation error code.")
    message: str = Field(description="Reason the calculation could not run.")
    year: int | None = Field(description="Affected calendar year, when known.")
    source_ids: list[str] = Field(description="Related input identifiers, when known.")


class CalculationErrorResponse(BaseModel):
    detail: list[RequestValidationIssue] | CalculationErrorDetail


CALCULATION_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {
        "model": CalculationErrorResponse,
        "description": "Invalid request fields or a calculation that cannot run with these inputs.",
        "content": {
            "application/json": {
                "examples": {
                    "invalid_request": {
                        "summary": "The required request body is missing",
                        "value": {
                            "detail": [
                                {
                                    "loc": ["body"],
                                    "msg": "Field required",
                                    "type": "missing",
                                    "input": None,
                                }
                            ]
                        },
                    },
                }
            }
        },
    }
}


def checked_calculation[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except CalculationInputError:
        raise
    except ValueError as error:
        raise CalculationInputError("unsupported_calculation_input", str(error)) from error


async def calculation_error_response(
    request: Request, error: CalculationInputError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "code": error.code,
                "message": str(error),
                "year": error.year,
                "source_ids": list(error.source_ids),
            }
        },
    )
