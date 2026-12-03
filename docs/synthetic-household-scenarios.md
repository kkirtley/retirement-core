# Synthetic household scenarios

All balances, people, events, and policy choices in these examples are fictional.
The cases can be developed and accepted without a household data bundle.

## Run the supported cases

- [Original cutover request](../examples/synthetic_household_cutover.json)
  covers opening balances, payroll, withholding, and a dated loan payment.
- [Extended cutover request](../examples/synthetic_household_extended.json)
  keeps that cutover and adds an internal reserve transfer, taxable and
  tax-exempt interest, gross Social Security, separate Part B and Part D
  charges, a cash gift, a QCD before RMD age, and a Roth conversion. Submit
  either complete request to `POST /api/v1/runs`.

In the extended case, the post-start cash inflows are 70 in wages, 120 in
interest, 1,000 in Social Security, and a 12 tax refund. Cash outflows are
45 in loan service, 10 in cash giving, and 220.90 in Medicare charges. Cash
increases by 926.10 to a combined 1,106.10. The 25 internal transfer
changes where the cash sits. The IRA ends at 9,400 after a 100 QCD and a
500 transfer to the Roth IRA. AGI is 732, comprising 132 of full-year taxable
wages, the 500 conversion, and 100 of taxable interest. MAGI for the same
tax year is 752 after adding tax-exempt interest.

Run the API tests from the repository root in the configured Python environment.

```sh
python -m pytest tests/test_synthetic_household_cutover.py tests/test_synthetic_household_extended.py
```

## Check input readiness

Submit the extended projection and the [fictional evidence packet](../examples/synthetic_household_preflight.json)
as `projection` and `evidence` in a JSON object to `POST /api/v1/plans/preflight`.
The four checks cover dated opening balances and historical replay, account
ownership and tax type, pre-start payroll and full-year tax reconciliation, and
scheduled debt principal and payments. Missing or conflicting inputs give a
blocked check without hiding independent results. A year with no pre-start
payroll and a plan with no debt can report those checks as not applicable.

Evidence is supplied as typed values with source references. The endpoint never
opens the referenced records and does not authenticate them. Its status describes
the checks performed, which are prerequisites to running a projection.

## Check rule coverage by year

The same preflight response lists each checked year and rule type, with the
dataset ID and status when available. It checks federal ordinary-income coverage
for the full horizon, Missouri rules for Missouri plans, durable RMD rules for
traditional retirement accounts, potential annual QCD limits, and Medicare
premium rules from enrollment. The QCD scan checks years with a possible
configured gift before the projection evaluates actual eligibility and funds.

Missing or invalid datasets block the check. To use an explicitly selected
projected dataset for a planning case, add its exact ID to
`projected_rule_dataset_ids` in the preflight request. An enacted replacement
can pass without that selection. The preflight can evaluate the approved rule
scope without using household records. Selection applies to the preflight
request. The separate projection request uses its configured rule provider.
The report covers rule availability. A projection can still reject unsupported
inputs or calculation features.

## Exercise adaptive spending

Set `plan.adaptive_spending` with the IDs of discretionary spending
transactions, observed annual returns keyed by year, a trigger return, and a
reduction rate. The projection applies the reduction when the preceding
calendar year's observed return is at or below the trigger. The rule evaluates
each year independently, uses caller-supplied observations, and reports original
and adjusted amounts on the annual household row. All other spending, debt
payments, gifts, premiums, and taxes follow their normal treatment and order.
Insufficient cash remains a projection error under the default cash settings.

The synthetic acceptance case exercises both the inclusive threshold and
a value just above it. Run `python -m pytest tests/test_spending_policy.py`.

## Exercise year-end cash reserves for a Roth conversion

Set `plan.roth_conversion_backoff` with the ID of one declared, fully taxable
Roth conversion, each owner's cash reserve, and optional lower fallback amounts
and federal taxable-income ceiling. Include the projected cash flows through
December 31 of the conversion year. The engine tries the requested amount and
supplied alternatives from largest to smallest, then zero. Each candidate uses
the same plan, rules, dates, and normal projection engine. The decision sums
each configured owner's cash accounts at year-end, after spending, required
distributions, taxes, and premiums. Each balance counts toward the
minimum of the owner who holds it.

The result includes tried amounts, their outcomes, and the selected amount.
A zero conversion can be selected when a positive conversion would break a
constraint. If no candidate meets the floor, including zero conversion,
the projection reports `owner_cash_reserve_unmet`. The candidate amounts come
from the request, so add the fallback amounts you want evaluated.

## Exercise a confirmed survivor transition

Enter each confirmed gross benefit period under `plan.social_security`.
Use `claim_date` for its first entitlement month and the optional inclusive
`last_entitlement_month` for its last. Enter the confirmed total for each
period, including any spousal top-up. The survivor period starts the next
entitlement month and carries its own gross total. Overlapping periods for the
same person are rejected. The receipt lag still applies, including to the final
entitlement month. Any spending change is supplied as dated transactions.

Use `filing_status_by_year` to override the plan's default. In a single year
with multiple people in the plan, supply the survivor's ID in
`federal_filer_by_year`. The engine rejects any other person's tax sources in
that single-filer year. The example uses a joint federal year followed by a
single federal year. State survivor tax, eligibility for survivor benefits,
and Medicare coverage termination are outside this example.

## Exercise regular self-employment tax

Use a typed `self_employment_net_income` source with its owner, business ID,
calendar-year net business profit, and spendable cash. When a W-2 source is
active in the same year, supply its calendar-year Social Security and Medicare
payroll tax bases. Use explicit annual overrides for changed tax bases or a
partial-year cutover. Each active business year requires an exact rule dataset,
currently available for 2026.

The engine computes owner-level regular self-employment tax, applies the
deductible employer-equivalent amount to ordinary income, AGI and IRMAA MAGI,
and reconciles the federal tax settlement with W-2 withholding. It rejects a run
that requires state self-employment tax, Additional Medicare Tax settlement, or
prepayments supplied as business-income withholding.

## Exercise qualified business income (QBI)

Set `plan.qbi_by_year` on a projection request. To calculate the deduction,
list eligible modeled self-employment businesses by their
`self_employment_tax_base.business_id` for each relevant year.

```json
{
  "qbi_by_year": {
    "2026": {
      "qualified_businesses": {
        "fictional-business": {"materially_participates": true}
      }
    }
  }
}
```

The calculation starts with projected qualified net business profit after the
deductible share of regular self-employment tax. It applies the federal
taxable-income cap and the applicable minimum for active businesses. Above
the filing-status threshold, supply `specified_service_business`,
`wages_paid_by_business`, and `qualified_property_ubia` where applicable.
Use explicit zeroes for wages or property basis if the business has none.
Business wages are wages paid by that business.

To override the result for a year, supply a confirmed amount and its
reference. The confirmed amount, including zero, takes precedence and does
not require the calculation's business fields or QBI rules dataset.

```json
{
  "qbi_by_year": {
    "2026": {
      "confirmed_deduction": {"amount": "800.00", "source_id": "confirmed-worksheet"}
    }
  }
}
```

The annual household result reports the amount, its source, and the
pre-deduction taxable income. QBI affects taxable income, federal tax, and
cash settlement. AGI, IRMAA MAGI, and regular self-employment tax are computed
before it. Without a QBI entry for the year, the existing calculation applies.
The versioned QBI rules cover 2026 and 2027. An automatically calculated
projection also needs a supported self-employment dataset for that year and
filing status. The current self-employment projection supports 2026 joint
filing. Use a confirmed amount for separate QBI calculations involving
loss carryforwards, REIT or PTP items, business aggregation, or other tax
items beyond the ordinary-income projection's scope.

## Develop the remaining cases

Executable tests now cover `readiness-evidence`, `rule-horizon`,
`adaptive-spending`, `reserve-and-conversion-backoff`,
`spousal-and-survivor-transition`, `self-employment-settlement`, `partial-year-rmd-and-qcd`, and
`deferred-first-rmd`. The remaining catalog cases specify future behavior.

The [development cases](../examples/synthetic_household_development_cases.json)
specify concrete inputs, expected outcomes, and a counterexample for each gap.
These are independent test scenarios. Use each case's inputs as an overlay on the
extended request or as a smaller independent fixture when its scope warrants it.
The catalog uses proposed concepts such as reserve floors and deferral
elections. It has its own schema and cannot be submitted to the projection API.

Start with readiness evidence and rule-year behavior. Follow with
self-employment settlement, retirement distribution and withholding cases,
and the policies that depend on their output. Storage, replay, and reporting
can use the existing extended projection while the calculation cases are being
built. The return-path examples use explicit values so results are reproducible.

Where a case supplies a test-only rate, liability, or policy, use that input
to test composition or decision logic. Use separately sourced, versioned rules
when implementing statutory calculation behavior. While a case is blocked,
assert its current error where the existing schema can represent its inputs.
Once implemented, add an executable test for its expected result and
counterexample and retire any corresponding assertion for the old blocker.

### Partial-year RMD and QCD reconciliation

The [catalog regression](../tests/test_partial_year_rmd_and_qcd.py) replays the
May 15 IRA debit as a $270 checking deposit and $30 federal withholding. It
replays the May 20 $200 direct QCD separately. At the July 1 cutover, checking
holds $270, the IRA holds $25,000, and the former-employer Traditional 401(k)
holds $25,500.

Each $25,500 prior December 31 balance divided by the catalog's 25.5 produces
a $1,000 obligation. The 2026 versioned rules also use 25.5 for this owner's
age. The May IRA distributions satisfy $500 of the IRA obligation. Neither
May payment satisfies the workplace obligation. On November 15 the projection
posts $500 from the IRA and $1,000 from the Traditional 401(k).

Full-year federal AGI is $1,800, including the $300 historical taxable
distribution and the $1,500 generated payments. The $200 qualified gift uses
$200 of the owner's annual QCD limit and is excluded from AGI. With no other
income, the federal liability is $0 and the $30 withholding produces one $30
refund. The two generated payments and refund increase checking by $1,530
from July 1 to year-end. Checking ends at $1,800, and the two retirement
accounts end at $24,500 each. See the [dated projection inputs](calculators.md).
