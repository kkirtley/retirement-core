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

## Develop the remaining cases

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
