# retirement-core

Reusable deterministic retirement calculation engine.

## Capabilities

The engine produces reconciled annual and dated projections with opening balance
replay, scheduled debt payments, year-specific investment returns, recurring
W-2 and VA income, withholding settlements, federal AGI and IRMAA MAGI,
multi-year Social Security, IRA RMDs and QCDs, and separate Traditional 401(k)
RMDs. The FastAPI adapter exposes projections, readiness checks, and standalone
calculators that use the same calculation functions.

Federal ordinary-income rules cover married filing jointly and single for 2026
and 2027. Medicare Part B, Part D, and IRMAA use premium-year datasets and a
two-year MAGI lookback. The 2026 Missouri dataset is provisional. Missouri
projections with Traditional 401(k) RMDs fail closed pending a versioned state
classification. Other tax or premium years need applicable rule datasets.

Typed self-employment inputs, standalone tax calculations, and limited regular
self-employment tax projection are available. Read the supported years, filing
status, W-2 payroll inputs, and fail-closed cases in the [self-employment
scenario guide](docs/synthetic-household-scenarios.md#exercise-regular-self-employment-tax).
A plan can use a supported calculated QBI deduction or a confirmed amount.

Full payroll modeling, automatic Social Security entitlement calculations,
Roth-conversion optimization, Monte Carlo modeling,
frontend applications, and reporting exports are outside the supported scope.

- [Engineering instructions](AGENTS.md)
- [Architecture and financial conventions](docs/architecture.md)
- [Calculator and projection guide](docs/calculators.md)
- [Rule dataset years and provenance](data/rules/README.md)
- [Local r3 readiness check](docs/calculators.md#private-r3-readiness-check)

## Setup

Use WSL/Linux and Python 3.14.x for development and verification. Start from
the checkout root. Confirm the interpreter version before creating the virtual
environment. A Git worktree needs its own environment.

```bash
python --version
python -m venv .venv
. .venv/bin/activate
python --version
make install
python -m pip check
```

Start the local API with `make run`. If you need the local PostgreSQL database
and migrations, start it with `docker compose up -d db`, copy `.env.example`
to `.env` if you do not already have local settings, and run `make migrate`.
Keep credentials, household data, local output, virtual environments, and
caches out of Git. Redact private data from logs and reports. External transfer
of private data and telemetry require explicit approval.

Alternatively, run the API and database together with `docker compose up --build`.
Compose sets its own development configuration and runs migrations before
starting the API. Open [Swagger UI](http://localhost:8000/docs) or the
[health endpoint](http://localhost:8000/api/v1/health). Follow the
[developer API smoke test](docs/api-docs-workflow.md#developer-api-smoke-test)
using synthetic inputs.

## Verification

From the active WSL/Linux environment, run `make pre`. It checks formatting,
lint, types, and the full suite with coverage. Check the aggregate line coverage
against the 95% minimum using the underlying counts. The Makefile reports
coverage without enforcing the threshold. For more precision from the same
run, use `python -m coverage report --precision=2`.
