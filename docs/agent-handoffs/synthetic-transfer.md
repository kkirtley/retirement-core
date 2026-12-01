# Synthetic transfer handoff

## Technical Lead intake

Task `SYN-XFR-01` checks an existing transfer invariant with invented values.
The source opens at 100.00 and the destination at 25.00. Transfer 10.00
from source to destination. Assume zero growth, fees, and external cash flow.
Acceptance requires both accounts and the combined balance to reconcile and the
transfer to contribute zero spendable cash. No implementation or source inputs
are needed for this exercise.

## Financial Domain Analyst specification

A transfer debits the source and credits the destination by the same amount.
It creates neither household income nor household spending. The expected
ending balances are 90.00 and 35.00. The combined balance remains 125.00
and the spendable household cash delta is 0.00. Counting the transfer as
spendable cash is a counterexample even when the accounts reconcile.

## Software Engineer handoff

| Exercise candidate | Source ending | Destination ending | Combined ending | Spendable cash delta |
| --- | ---: | ---: | ---: | ---: |
| A | 90.00 | 35.00 | 125.00 | 0.00 |
| B | 90.00 | 35.00 | 125.00 | 10.00 |

These are synthetic candidate results for the workflow exercise. Changed
application paths and application test results are outside this packet.

## Independent Verifier response

Before comparing the candidates, derive the debit and credit from the opening
values and compute the net movement across both accounts. The opening total is
125.00. A debit of 10.00 from the source and a credit of 10.00 to the
destination cancel, yielding the same total. Neither leg crosses the household
boundary, so external spendable cash is 0.00.

- Candidate A passes account reconciliation and the household cash check.
- Candidate B fails the household cash check despite reconciling both accounts.

The Lead can recommend acceptance of candidate A. Candidate B goes back to the
Engineer with the failed invariant. This packet exercises the handoff contract
using synthetic values. It does not validate the retirement engine.
