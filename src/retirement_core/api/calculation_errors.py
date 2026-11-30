from collections.abc import Callable

from fastapi import Request
from fastapi.responses import JSONResponse

from retirement_core.domain.errors import CalculationInputError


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
