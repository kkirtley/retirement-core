# Standalone calculation API

Each `POST /api/v1/calculations/...` endpoint accepts a typed request. Nothing is
persisted. The projection engine and the calculator endpoints use the same
financial primitives; do not chain HTTP requests from inside the engine. See
`/docs` for request and response schemas. Send decimal inputs as strings.

| Path suffix | Inputs and output |
| --- | --- |
| `growth` | Starting balance, return, optional growth fraction → growth and ending balance. |
| `rmd` | Tax year, owners and last December 31 balances → IRA calculations and separate workplace obligations. |
| `rmd/ytd` | RMD inputs, projection start, and caller-confirmed pre-start gross cash distributions → paid, remaining, and excess by owner and obligation. Does not post cash or calculate tax. |
| `qcd` | RMD inputs, policy, payment date, live balances and any known exclusion reductions → owner allocations, residual IRA RMDs and household giving shortfall. |
| `tax/federal-ordinary` | Tax year, filing status and already-assembled gross ordinary income → federal ordinary-income calculation, not full tax liability. |
| `tax/missouri` | Owner income components, year and federal income tax → supported Missouri combined-return calculation. The current Missouri dataset is provisional. |
| `roth-conversion` | Same-owner eligible account types, available source balance after RMDs, taxable conversion amount and ordinary-income base → before/after federal ordinary income tax. This is not a complete conversion recommendation. |
| `social-security/cash` | Benefit enrollment month, monthly amount, COLA, and timing window → entitlement and receipt rows. |
| `social-security/tax` | Previously calculated gross benefits and other provisional income → taxable benefit. |
| `medicare/irmaa` | Premium year, member enrollment and prior tax records → premium and surcharge breakdown. |

Rule-backed responses disclose the dataset ID and status. Known capability errors
return 422 with an error code and available information about the year and source.
Missing rules and a calculated zero are different results.

In Swagger UI, the `rmd/ytd` example uses a 2026 IRA with a $237,000 prior
December 31 balance and a $3,000 gross payment before the December 3
projection start. Expect $10,000 required, $3,000 paid, and $7,000 remaining.
Use a supported tax year matching the projection start year. Omit
`workplace_plan_rmd` for an IRA and use an empty `payments` array if nothing
has been paid.

## Composition and scenarios

- For an RMD/QCD comparison, calculate the RMD once. Submit those same inputs to
  QCD along with the actual available balances and optional `expected_rmd` result.
  The service rejects a result inconsistent with the request or selected rules.
  Compare a disabled policy against a `$15,000` household target with
  `max_of_floor_and_household_rmd` and `cover_owner_rmd_first: true`. The flag
  prioritizes coverage from each owner's eligible IRA before allocating extra
  giving. It cannot override legal limits, available funds or a 401(k) obligation.
- For a conversion comparison, hold the ordinary-income base and rules fixed and
  vary the conversion amount. Treat the result as a federal ordinary-tax estimate:
  recompute taxable Social Security and assess state tax, tax funding, and future
  IRMAA separately. The calculator does not verify external plan eligibility or basis.
- For a household comparison, post the same synthetic plan with separate overrides
  and scenario labels. Labels are not saved user scenarios. Persisted per-user
  baselines, typed scenario overrides, and promotion are separate application work.

## Release boundary

Use `options.transaction_timing: "dated"` with `posting_date` on every declared
transaction and explicit `dated_receipts` on scheduled income. Receipt cash,
taxable amounts and withholding must reconcile to the resolved year totals.
Social Security posts by receipt month. On the same date ordinary income posts
before Social Security, then Medicare, then declared transactions in input order.
Generated IRA and Traditional 401(k) RMDs and planned QCDs post on the
period's last day by default. Set `plan.rmd_qcd_payment_dates_by_year`, for
example `{"2026": "2026-11-15"}`, to choose a date in the plan for that year.
The engine processes these payments before other entries on the selected day.
Tax settlement posts at period end. A dated conversion or rollover is rejected
if it precedes a modeled RMD obligation for that owner. Medicare posts one full
charge per covered month: first on the later of enrollment and period start,
then on the first of each subsequent month by default. For known dates, use
`plan.medicare.billing_dates_by_owner[owner].part_b_by_year` or `part_d_by_year`.
Each supplied year and part must contain one date per active coverage month,
within that month and the projection period. Unspecified years or parts keep the
default. This does not model combined bills, bills shifted into a different month,
or offsets against net Social Security deposits. The [synthetic dated baseline](../examples/dated_baseline.json)
and scenario regression tests demonstrate the supported cash ordering.

Use gross Social Security benefits before Medicare or other deductions. Dated
plans with Medicare for the same person must explicitly confirm `benefit_basis:
"gross"` on the Social Security input. The ledger posts the gross receipt and
the modeled premium separately, not a net deposit plus another premium charge.
This declaration cannot detect an incorrectly labeled dollar amount. Legacy
annual plans continue to interpret an omitted basis as gross.

The engine still applies investment growth to opening balances before postings;
it does not accrue returns between dated events. Optional `plan.opening_history`
reconciles the prior December 31 balances plus actual postings before the projection
start date to the supplied opening balances. The opening audit reports those
movements separately from projected cash activity. In partial first years with
dated mode, optional `opening_history.income_tax_by_source` can tie continuing
income's pre-start taxable amount and withholding plus future receipts to a
full-year override.
The override's spendable cash is post-start only.

Use `opening_history.ira_activity` to classify partial-year opening IRA activity.

- Each `rmd_distributions` record supplies `owner_id`, `gross_taxable`, and
  `cash_posting_id` for the IRA-to-cash net deposit. If federal withholding
  applies, `federal_withholding_posting_id` references a separate external debit
  from the same IRA on the same date. The statement gross must equal the deposit
  plus withholding. Federal AGI includes the gross and settlement credits the
  withholding once.
- Each `qualified_charitable_distributions` record supplies `owner_id` and
  `posting_id` for a caller-confirmed qualified direct distribution to charity.
  The posting debits the owner's eligible Traditional IRA and has no plan
  destination. The engine checks age on the payment date and the owner's
  annual exclusion limit. The qualified amount is excluded from federal AGI,
  reduces the owner's remaining QCD exclusion, and counts toward the annual
  giving target and eligible IRA RMD.

The forecast uses prior December 31 balances and generates the residual
payments. The IRA obligation group's `ytd_paid` includes gross IRA RMDs and
the eligible historical QCD credit. The annual federal AGI components retain
the historical posting IDs. Annual projected cash and RMD/QCD posting totals
reflect transactions from the plan start onward.

This audit requires dated mode through December 31 of the first year and
supports federal-only settlement without Social Security. It supports a separate
Traditional 401(k) obligation when the opening history has zero pre-start
workplace debits. Every pre-start Traditional IRA debit must reference distinct
evidence. Use empty activity lists to declare zero pre-start IRA debits.
`opening_history.fully_taxable_ira_rmd_posting_ids` remains available for IRA-only
plans without QCDs. Those postings represent fully taxable gross cash distributions
with zero withholding, and an empty list explicitly declares zero pre-start
distributions. Supply one IRA evidence format per plan.

### Deferred first Traditional 401(k) RMD

In dated mode, set `workplace_plan_rmd.first_rmd_payment_timing` to
`defer_to_following_year`. An optional `first_rmd_payment_date` selects the
posting date in that following calendar year. It defaults to the inclusive
April 1 deadline. The ordinary payment date for that year remains controlled
by `plan.rmd_qcd_payment_dates_by_year`, with the deferred payment first when
both post on the same day. The original distribution year and its valuation
are required in the projection.

Each obligation keeps its own distribution year, prior December 31 balance,
divisor, deadline, and rule version. In the ledger, the first obligation uses
a separate ID. Cash and taxable income follow the posting year, and annual
gross RMD totals describe obligations arising in that year. A deferred
obligation outside the current projection period is pending. A following-year
payment after April 1 posts as scheduled and is flagged as paid late. The
projection does not calculate excise tax. The dated workplace obligation
result exposes `payment_date` and `payment_status`.

The deadline and valuation rules come from [Treasury Decision 10001,
26 CFR 1.401(a)(9)-5](https://www.govinfo.gov/content/pkg/FR-2024-07-19/html/2024-14542.htm).

### Scheduled debt payments

In dated mode, declare `plan.debts` with `id` and `starting_principal` as of the
projection start. Each `debt_payment` transaction supplies a cash source, posting
date, and `debt_payment: {debt_id, principal, interest}`. Cash leaves the plan once
as spending; only principal reduces the debt. `annual_debts` reports the two
components, cash paid, closing principal, and posting IDs. Do not also enter the
same payments as expenses. This model does not infer interest, amortization, fees,
new draws or tax deductions. Opening debt balances are supplied independently;
the asset opening reconciliation does not verify them against lender statements.
The model does not substitute future-year financial rules or
certify an approved household projection. No private files are required by the
examples or tests.

### Private r3 readiness check

From the checkout, use `python -B -m retirement_core.preflight_r3 --retirement-root /path/to/Retirement`.
The command executes the trusted local `engine/sources.py` loader from that folder;
do not point it at downloaded or untrusted directories. `--end-year` can shorten
the check without changing the approved horizon. It reads sources locally, prints
redacted statuses, and does not run a forecast or write an input snapshot. Exit
code 2 means blocked. It does not certify statements or infer account mappings.
