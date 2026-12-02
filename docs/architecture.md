# Architecture

## Layers

- **Domain:** pure Pydantic and Python domain types.
- **Engine:** pure deterministic calculations.
- **Application:** use-case orchestration.
- **Infrastructure:** PostgreSQL, SQLAlchemy, Alembic and rule-data loaders.
- **API:** FastAPI adapter only.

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

The current projection engine uses a temporary deterministic annual convention:

1. Apply annual growth to each beginning-of-year account balance.
2. Apply generated income transactions.
3. Apply plan transactions in their declared order.
4. Calculate supported federal ordinary-income tax and apply its cash payment.

This convention is intentionally simple and must be replaced or made configurable before
modeling intra-year transaction dates or sequence-of-returns effects.

Cash accounts default to a zero annual return. They receive spendable income and fund
spending, contributions, and cash charitable gifts. Negative cash balances are rejected
unless a plan explicitly enables them. Roth conversions and internal transfers move value
between accounts without affecting household spendable cash.

For 2026 married-filing-jointly projections, federally taxable pension income and
Roth conversions form the supported ordinary-income subtotal. Roth conversions are
taxable but not spendable. Federal tax is paid from the explicitly configured cash
account and participates in household cash-flow reconciliation.

Social Security entitlement and cash receipt are distinct. Receipt defaults to the
following month; projections filter receipts by the active date window and tax year.
COLA follows the entitlement month, so a December benefit received in January
does not get January's COLA. A confirmed benefit period can end at an explicit
entitlement month and a replacement period can start afterward. Exact payment
days and entitlement calculations remain unmodeled. Recurring income is clipped to the projection period; partial boundary
months require an explicit annual override when the model cannot infer the amount.

Social Security taxation uses the plan's effective filing status and supported
provisional-income components for that tax year, including half of gross Social
Security. A single-filer year rejects tax sources belonging to another person.
Only the taxable benefit enters federal ordinary income.

## Reproducibility

Every run records engine, plan-schema and rule-dataset versions.
