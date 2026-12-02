# AGENTS.md

## Project

`retirement_core` is a deterministic retirement calculation engine and FastAPI
adapter. This file is the shared engineering guidance for Codex in VS Code and the
desktop app. See [README.md](README.md) for setup,
[architecture](docs/architecture.md) for layer boundaries, the
[calculator guide](docs/calculators.md) for supported behavior, and the
[rule dataset guide](data/rules/README.md) for current years and provenance.

The engine supports reconciled annual and dated projections, opening balance
replay, scheduled debt payments, Social Security, IRA RMDs and QCDs, separate
Traditional 401(k) RMDs, and limited-scope tax and Medicare calculations. The
standalone calculator API uses the same engine functions. Typed self-employment
inputs and standalone tax calculations exist. Household projections with
self-employment income fail closed. The local r3 preflight reports readiness
blockers. Check code, datasets, and tests before treating planned behavior as
implemented.

## Environment and workflow

- Develop and verify in WSL/Linux with the project's Python 3.14 virtual
  environment. Confirm the repo root, interpreter, virtual environment, and
  dependencies before running checks. Use the Makefile and project configuration.
  If the required environment is unavailable, report the blocker and which
  checks remain unrun. Windows-native Python is outside the supported workflow.
- Check Git status and inspect relevant code, docs, and tests before editing.
  Establish a test baseline before significant changes and distinguish existing
  failures from regressions. Preserve existing work and minimize the diff.
- Keep domain and engine logic independent of FastAPI, SQLAlchemy, PostgreSQL,
  reporting, and UI code. Reuse typed inputs and existing calculations. Keep plan
  inputs and generated ledger results immutable. Preserve supported input contracts
  and document intentional schema changes.
- For complex work, define acceptance criteria and proceed one phase at a time.
  Obtain approval for material architecture changes, breaking changes, or scope
  expansion. Leave changes uncommitted for review. Committing, pushing, merging,
  rebasing, releasing, and destructive operations require explicit approval.
- Keep household records and inputs local. Use synthetic data in tests and
  examples. Redact private data from logs and reports, and keep private files,
  credentials, virtual environments, caches, and local output out of Git.
  External transmission and telemetry require explicit approval.

## Developer API contract

- Keep Swagger UI at `/docs` usable in supported development environments. Maintain
  the generated OpenAPI contract with stable operation IDs, summaries, typed inputs
  and outputs, status and error responses, applicable access requirements, and
  synthetic examples. Document the quick start and material compatibility effects.
- Keep docs and behavior in the same change. Check the generated schema, exercise
  the documented example through the API, and validate Swagger UI in a browser.
- Apply version-appropriate best practices to every language, framework, and tool
  used. Follow local conventions and configured quality gates, and verify unfamiliar
  or version-sensitive behavior against official documentation in an authorized
  research context.

## Financial correctness

- Use `Decimal` for financial values and preserve established precision and
  rounding. Calculations are deterministic unless the scenario explicitly calls
  for stochastic behavior. Identical inputs, assumptions, and rule versions
  must produce identical results.
- Use versioned, attributable rule datasets for regulatory values. Verify changes
  against primary sources such as enacted law, IRS, SSA, CMS, or the relevant state
  agency. Record the source, effective date, year, and version. Distinguish enacted
  rules, proposals, and projected assumptions. Use projected rules only when
  explicitly selected for the planning run and disclose their provenance.
  Fail clearly on missing, contradictory, or unsupported inputs or rules.
  Document intentional assumption changes.
- Preserve owner-specific treatment, filing status, account tax character,
  eligibility thresholds, transaction order, and partial-year cutovers.
  Distinguish gross income, taxable income, withholding, spendable cash, and
  tax liability. Credit W-2 withholding in the tax settlement. Spendable W-2 cash
  already reflects that withholding. Roth conversions are explicit account
  transfers and generate no spendable household cash.
- Opening balances are as of `plan.start_date`. Apply the configured annual
  return for full calendar years and simple inclusive actual-day proration for
  partial years, using year-specific overrides when supplied. Growth posts before
  generated and declared transactions, including in dated mode.
- Reconcile accounts and household cash annually. Fail the projection when a
  reconciliation difference exceeds `$0.01`. Preserve traceability from each
  material result to its inputs, rule versions, transactions, and ledger entries.

```text
Account ending balance =
  beginning balance + growth + income + contributions + transfers in
  - spending - withdrawals - transfers out

Household surplus or deficit =
  spendable income + cash withdrawals + federal refunds + Missouri refunds
  - spending - contributions - federal tax payments - Missouri tax payments
  - Medicare costs
```

The current account aggregates include income in contributions and spending in
withdrawals. Ledger entries retain the explicit transaction types.

## Verification and review

- Add meaningful regression tests for financial rules and bug fixes. Derive expected
  values independently of the implementation. Cover boundaries, invalid inputs,
  owner and year transitions, and interactions that could double-count cash or
  ignore a liability. Use parameterized or property-based tests where they help.
- For material financial changes, independently reconcile a representative case
  and check multi-year effects, including cumulative cash flow. Challenge assumptions
  and try a counterexample before finalizing. State what remains unverified and
  seek independent review for consequential rule or architecture changes.
- Run targeted tests and `make pre` in the active WSL virtual environment.
  Preflight runs formatting, linting, type checks, and the complete test suite
  with coverage. Verify at least **95% aggregate line coverage** from the report
  and review relevant branch gaps. A passing `make pre` alone does not enforce the
  coverage target. Preserve test strength and quality gates.
- Inspect the final Git diff. Report status (PASS, PARTIAL, or FAIL), material
  changes, commands and results, coverage, rule sources and assumptions when
  applicable, unresolved risks, and Git status. Report verification only when
  the check ran.

## Agent workflow

The primary Codex agent acts as Technical Lead. Use the [agent workflow](docs/agent-workflow.md)
for task handoffs to the Financial Domain Analyst, Software Engineer, and
Independent Verifier. Use the read-only review session by default and a separate,
owner-scoped session for engineering writes. Keep private inputs out of both
handoffs and agent context. The owner retains approval authority, and an
independent verification failure blocks acceptance.
