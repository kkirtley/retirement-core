from fastapi import FastAPI

from retirement_core import __version__
from retirement_core.api.calculation_errors import calculation_error_response
from retirement_core.api.routers import calculators, health, plans, runs
from retirement_core.config import get_settings
from retirement_core.domain.errors import CalculationInputError


def create_app() -> FastAPI:
    settings = get_settings()
    prefix = settings.api_prefix
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=f"""Deterministic retirement projections and standalone calculations.

### Quick start

1. Run `GET {prefix}/health` to check the API process and read the engine version.
2. Under **calculations**, open `POST {prefix}/calculations/growth`. Choose
   **Try it out**, keep the synthetic example, and choose **Execute**.
   A balance of 1000.00 with a 10% annual return and a 0.5-year growth fraction
   returns 50.00 of growth and an ending balance of 1050.00.
3. Under **plans**, send the synthetic plan to `POST {prefix}/plans/validate`.
   Then under **runs**, send the wrapped version of that plan to `POST {prefix}/runs`
   to see account balances, annual household totals, and rule provenance.
4. Under **plans**, try the preflight example at `POST {prefix}/plans/preflight`.
   It returns a readiness report. The example intentionally omits evidence.

### Request and response conventions

- Send JSON. Use ISO dates (`YYYY-MM-DD`) and decimal strings for monetary
  amounts in US dollars and for rates (for example, `"0.06"` for 6%).
- Rule-backed calculator results have a `calculation` field plus a `dataset_id`
  and `dataset_status`. Review the dataset status before relying on a result.
- An HTTP 422 response has a `detail` field. A list means request validation
  failed. An object with a `code` means the calculation rejected valid-shaped
  input or could not find applicable rules. Resolve the cause before retrying.

The application defines no API authentication scheme. Follow the access
requirements of your deployment and use only synthetic inputs in this UI.
""",
        openapi_tags=[
            {"name": "health", "description": "Process liveness and engine version."},
            {"name": "plans", "description": "Plan validation and readiness checks."},
            {"name": "runs", "description": "In-memory household projections."},
            {"name": "calculations", "description": "Standalone calculations without persistence."},
        ],
    )
    app.exception_handler(CalculationInputError)(calculation_error_response)
    app.include_router(health.router, prefix=prefix)
    app.include_router(plans.router, prefix=prefix)
    app.include_router(runs.router, prefix=prefix)
    app.include_router(calculators.router, prefix=prefix)
    return app
