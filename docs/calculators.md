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
On the period's last day generated RMD/QCD posts before those same-day entries;
tax settlement posts last. A dated conversion or rollover is rejected if it
precedes an outstanding modeled RMD for that owner. Medicare posts one full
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
start date to the supplied opening balances. It reports the replay separately and
does not post historical activity again. It is a balance check, not a tax or RMD
classification by itself. In partial first years with dated mode, optional
`opening_history.income_tax_by_source` can tie continuing income's pre-start
taxable amount and withholding plus future receipts to a full-year override.
The override's spendable cash is post-start only. Income that ended before the
start date, prior Social Security and other distributions, YTD RMD forecast integration,
flexible RMD payment dates and actual premium billing remain outside
this feature's scope. The standalone RMD audit does not classify distributions,
QCDs, or withholding or verify the postings against bank statements. The forecast
has one opt-in exception to the partial-year RMD guard: `opening_history.fully_taxable_ira_rmd_posting_ids`
lists reconciled Traditional IRA-to-cash postings explicitly confirmed to be fully
taxable gross distributions with no withholding. The forecast uses the prior
December 31 balance, posts only the residual requirement, and includes the prior
distribution in federal AGI without posting cash again. This path requires dated
mode through at least December 31, no Traditional 401(k), and no QCD, Social Security
or state tax. An empty list explicitly declares no pre-start IRA distributions.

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
