# retirement-core

Reusable deterministic retirement calculation engine.

## Stack

- Python 3.14 or later
- FastAPI
- Pydantic v2
- PostgreSQL
- SQLAlchemy 2.x
- Alembic
- Pytest, Ruff, mypy

## Architectural rule

The calculation engine does not depend on FastAPI, PostgreSQL, or SQLAlchemy.

```text
Frontend / CLI / Notebook
          |
          v
FastAPI adapter
          |
          v
Application services
          |
          v
Domain + calculation engine
          |
          v
Versioned rule providers
```

The engine contains algorithms. Tax brackets, deductions, RMD tables, IRMAA
thresholds, Medicare premiums, and similar regulatory values live in versioned
data files or database datasets.

Current capabilities include reconciled annual projections, partial-year account-growth
proration, year-specific investment returns, recurring W-2 and VA income, withholding
settlements/refunds, annual federal AGI and IRMAA MAGI records, year-specific
fail-closed federal rules, multi-year Social Security, IRA QCD/RMDs, separate
Traditional 401(k) RMD distributions, 2026 Missouri retirement-income tax within its
documented scope, and Medicare Part B, Part D, and IRMAA cash-flow integration.

Medicare/IRMAA uses premium-year datasets and a two-year MAGI lookback. Federal
ordinary-income rules cover married filing jointly and single for 2026 and 2027.
The 2026 Missouri dataset is provisional.
Other tax or premium years need an explicit matching dataset. Traditional 401(k) RMDs intentionally fail closed
for Missouri until a versioned Missouri classification is added.

The account-growth convention is full configured annual return for complete calendar
years, inclusive actual-day proration for partial years, optional annual overrides,
and growth before transactions. Household cash reconciliation includes income, cash
withdrawals, tax refunds, spending, contributions, additional tax payments, and
Medicare costs.

Federal projection supports regular self-employment tax using calendar-year payroll
bases where W-2 wages are present. The current rules cover 2026. Additional Medicare
Tax settlement, estimated payments, and state self-employment tax remain open.
Annual federal taxable income can include a calculated QBI deduction or a
confirmed amount supplied by the plan.

Not yet implemented: full payroll modeling, automatic survivor or spousal
Social Security entitlement calculations, Roth-conversion optimization, first-RMD deferral,
stochastic/Monte Carlo modeling, frontend applications, and reporting exports.

The [calculator API guide](docs/calculators.md) explains the standalone endpoints,
composition, supported inputs, and known limits. These are limited-scope calculations,
not decision-grade lifetime projections.

## Quick start

```bash
cp .env.example .env
docker compose up --build
```

- API docs: http://localhost:8000/docs
- Health: http://localhost:8000/api/v1/health

## Local development

Activate the virtual environment before running `make`; a Git worktree does not
inherit the virtual environment of another checkout. With Python 3.14 on PATH:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn retirement_core.api.app:create_app --factory --reload
```

On Windows PowerShell, the equivalent commands without activation are:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e '.[dev]'
.venv\Scripts\python.exe -m ruff format --check .
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy src
.venv\Scripts\python.exe -m pytest --cov=retirement_core
```

## Developer API documentation

Open [Swagger UI](http://localhost:8000/docs) after starting the API. The
[OpenAPI schema](http://localhost:8000/openapi.json) is generated from the service's
route metadata and models. A deployment can use a different API prefix or require
access at its network boundary. Use synthetic inputs in interactive docs.

In Swagger UI, run **health** first, then **calculations → Calculate account
growth**. Choose **Try it out**, keep the example, and execute it. The result is
`{"growth":"50.00","ending_balance":"1050.00"}`. The **plans** and **runs**
operations also provide examples you can execute without household data.

For a fuller smoke test, POST [baseline_plan.json](examples/baseline_plan.json) to
`/api/v1/runs`. [unsupported_tax_year.json](examples/unsupported_tax_year.json)
should return HTTP 422 with `missing_federal_rules` for 2033. A 422 with a
`detail` array describes request validation. A 422 with a `detail` object gives
the calculation error code, message, and any related year or input identifiers.

When changing API behavior, update the route metadata, schemas, and applicable
examples in the same change. Run `pytest tests/test_api.py tests/test_calculator_api.py`
and `make pre`. In a running development instance, open `/docs`, confirm that
the schema loads, and execute the growth example in Swagger UI.

## Tests

```bash
pytest
ruff check .
mypy src
make pre  # formatting, lint, type checks, tests, and terminal coverage
```
