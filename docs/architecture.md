# Architecture

## Layers

- **Domain:** pure Pydantic and Python domain types.
- **Engine:** pure deterministic calculations.
- **Application:** use-case orchestration.
- **Infrastructure:** PostgreSQL, SQLAlchemy, Alembic and rule-data loaders.
- **API:** FastAPI adapter only.

The engine and domain are independent of FastAPI, SQLAlchemy, PostgreSQL,
reporting, and UI code. Frontend, CLI, and notebook callers use the adapter or
application services. Preserve immutable plan inputs and generated ledger
results.

## Persistence

Relational tables hold households, plans, immutable plan versions, runs and
ledger results. JSONB holds immutable input snapshots, scenario overrides,
optimizer settings, warnings, summaries and provenance.

## Precision

Use `Decimal` in Python and `NUMERIC` in PostgreSQL. Never use binary floating
point for money or tax calculations.

## Calculator boundaries

The typed HTTP endpoints in the [calculator guide](calculators.md) are adapters
to Python calculation functions. Projection orchestration calls those functions
directly and never depends on sibling HTTP calls or a stored user account.

## Transaction timing

Opening balances are as of `plan.start_date`. The engine applies the full
configured annual return in a complete calendar year and simple inclusive
actual-day proration in a partial year, using the number of days in that calendar
year. A year-specific return overrides the account default. Growth posts before
generated and declared transactions in both annual and dated modes. Dated
postings follow the [projection timing rules](calculators.md#release-boundary),
with no investment accrual between transactions.

Cash accounts default to zero return. They receive spendable income and fund
spending, contributions, and cash charitable gifts. Negative cash balances are
rejected unless the plan explicitly enables them. Roth conversions are explicit
account transfers with no spendable household cash. Spendable W-2 cash already
reflects withholding. Credit that withholding once in tax settlement and keep
gross income, taxable income, AGI, MAGI, and tax liability distinct.

## Reconciliation

The engine reconciles account balances and household cash annually and fails
the projection when the difference exceeds $0.01.

```text
Account ending balance =
  beginning balance + growth + income + contributions + transfers in
  - spending - withdrawals - transfers out

Household surplus or deficit =
  spendable income + cash withdrawals + federal refunds + Missouri refunds
  - spending - contributions - federal tax payments - Missouri tax payments
  - Medicare costs
```

Account aggregates include income in contributions and spending in withdrawals.
Ledger entries retain explicit transaction types and link material results to
inputs, transactions, and applied rule versions.

## Social Security timing

Social Security entitlement and cash receipt are distinct. Receipt defaults to the
following month; projections filter receipts by the active date window and tax year.
COLA follows the entitlement month, so a December benefit received in January
does not get January's COLA. A confirmed benefit period can end at an explicit
entitlement month and a replacement period can start afterward. Exact payment
days and entitlement calculations remain unmodeled. Recurring income is clipped
to the projection period. Partial boundary months require an explicit annual override when the model cannot infer the amount.

Social Security taxation uses the plan's effective filing status and supported
provisional-income components for that tax year, including half of gross Social
Security. A single-filer year rejects tax sources belonging to another person.
Only the taxable benefit enters federal ordinary income.

## Reproducibility

Every run records engine, plan-schema and rule-dataset versions. Financial
calculations are deterministic unless explicitly defined as stochastic.
Identical inputs, assumptions, and rule versions produce identical results.
See the [rule dataset guide](../data/rules/README.md) for rule selection and
provenance.
