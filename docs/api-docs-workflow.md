# Developer API verification and review

## Developer API smoke test

Start the development server from the [WSL/Linux setup](../README.md#setup)
with `make run`. Open [Swagger UI](http://localhost:8000/docs) and confirm it
loads the [generated OpenAPI schema](http://localhost:8000/openapi.json). A
deployment may use a different API prefix or require access at its network
boundary. Use synthetic inputs in interactive docs.

Run **health** first, then **calculations → Calculate account growth**.
Select **Try it out**, keep the built-in example, and execute it. Expect HTTP
200 with `{"growth":"50.00","ending_balance":"1050.00"}`. The **plans** and
**runs** operations also provide synthetic examples.

For a fuller smoke test, POST [baseline_plan.json](../examples/baseline_plan.json)
to `/api/v1/runs`. POSTing
[unsupported_tax_year.json](../examples/unsupported_tax_year.json) to the same
endpoint should return HTTP 422 with `missing_federal_rules` for 2033. A
`detail` array describes request validation. A `detail` object gives the
calculation error code, message, and related year or input identifiers.

Keep operation IDs stable and maintain summaries, typed requests and
responses, status and error responses, applicable access requirements, and
synthetic examples. Update the quick start and document material compatibility
effects when API behavior changes. During implementation, use
`pytest tests/test_api.py tests/test_calculator_api.py` for targeted checks.
Verify the generated schema, exercise the documented request, and validate
Swagger in a browser. The automated workflow below includes the targeted tests
and the full `make pre` gate.

## API-DOCS-01 verification and review

Run these commands from the repository root in an authorized Ubuntu/WSL
terminal with a reviewed synthetic checkout, no local `.env`, and the Python
3.14 virtual environment activated. The terminal needs write access to
`docs/agent-handoffs/generated/` to record the evidence.

### Verify the candidate

```bash
. .venv/bin/activate
make verify-api-docs
```

The command writes `docs/agent-handoffs/generated/API-DOCS-01.json`. It records
the active interpreter and virtual environment, executed command arguments and
exit codes, same-run coverage counts, the generated OpenAPI document, and the
exact in-process synthetic HTTP requests. It includes the original Git
revision and 13 operation IDs, the approved plan preflight addition, and the
422 response bodies. Successful automation prints the tested scope SHA-256.
The packet is `awaiting_browser` until the owner records the browser check.

### Record the browser check and start review

Use `make run` in an authorized local terminal if a server is needed. Open
`http://127.0.0.1:8000/docs`, confirm that Swagger loads the schema, and execute
its built-in growth example on the tested candidate. After observing HTTP 200,
`growth` of `50.00`, and an `ending_balance` of `1050.00`, the owner records
that result with the SHA-256 printed by verification.

```bash
python scripts/api_docs_workflow.py attest --fingerprint TESTED_SCOPE_SHA256
make review-api-docs
```

The attestation completes an existing successful packet without rerunning
preflight. The earlier `BROWSER_ATTESTED=1` Make invocation is superseded by the
separate command. Candidate changes require fresh automated evidence and a
fresh browser check. A packet from the earlier format needs regeneration.

Review validates packet completeness, records the expected and recomputed
fingerprints and their match, and checks that the same fingerprint has the
owner's browser attestation. The launcher opens a separate read-only session
and includes the successful fingerprint check in the verifier handoff. The
owner records final acceptance after independent review.

## Start engineering

```bash
python scripts/start_engineering.py 'Owner-approved task and sanitized handoff'
```

Use this entry point when the directory grants defined for
`retirement-engineer` in `.codex/config.toml` match the approved engineering
scope. Both launchers resolve the native Linux Codex executable from `PATH`,
including the WSL standalone shim, or from `RETIREMENT_CODEX_BINARY`. They pass
the selected profile and its inherited definitions together. Each smoke-tests
shell access under those permissions before opening the chat. Engineering
keeps the Makefile read-only.

## Verify the partial-year RMD and QCD case

Run from the repository root in a normal WSL terminal with the project's
Python 3.14 `.venv`, development dependencies, Git, Make, and native Codex.
Use the reviewed synthetic checkout with no local `.env`. Git must ignore
`scenarios/private/`, `.pytest_cache/`, and
`docs/agent-handoffs/generated/`.

```bash
.venv/bin/python scripts/partial_year_rmd_qcd_workflow.py
```

The command runs automation, derives blind independent expectations, and
compares those expectations with the observations. It holds one local lock
across all three stages and stops at the first failure or blocker.

Automation reads the original case from Git revision `856fbd8`. It runs
`tests/test_partial_year_rmd_and_qcd.py` for the opening QCD limit and other
financial regressions, then reruns `make pre`. It takes line counts from a
fresh coverage file and checks `100 * covered >= 95 * total`. It sends the
positive request and the original wrong-owner QCD, duplicate cash posting,
and net-as-gross variants to `POST /api/v1/runs`. The checks cover the dated
residual distributions, opening and ending balances, AGI and withholding,
cash reconciliation, and the absence of reposted opening activity. It also
records the inputs and API outcomes for the enacted 2026 owner QCD limit,
one cent above the limit, and historical gifts that reduce the remaining
limit or annual target, including a target reduction to zero.

The browser step starts a temporary API server on an ephemeral IPv4 loopback
port. A local HTML page uses a same-origin POST to the real projection route,
and the workflow checks the response rendered by headless Chromium against
the direct API observations. The packet records the browser-observed page
and response URLs, request method, and HTTP status. Both URLs must match the
temporary loopback server. The page has no external assets. Its content
security policy permits only the inline harness and same-origin connections,
and Chromium starts with background networking disabled and an offline proxy
for non-loopback requests. This check uses a fresh disposable browser profile.

The browser can be Linux Chromium, Chrome, or Edge on `PATH`, or Windows
Chrome or Edge via WSL interop. Windows use requires a mounted Windows drive,
`cmd.exe`, `wslpath`, a writable Windows `TEMP`, and Windows-to-WSL
localhost forwarding. Use `--browser /path/to/executable` or set
`RETIREMENT_BROWSER` if detection misses your installation. A missing browser,
a loopback permission error, or unavailable forwarding yields `BLOCKED`.

Automation prints the candidate SHA-256, the API and browser statuses, and
the line coverage status and counts. It writes selected synthetic observations
and check results to
`.pytest_cache/partial-year-rmd-and-qcd/evidence.json`. The SHA-256 binds
HEAD, the index, and Git-visible file content and modes, including unstaged
and nonignored untracked files. The workflow checks it before and after
verification. A new run replaces the previous record before it starts and
invalidates the prior derivation and verdict. Keep the record local. It
contains no raw command output.

Both independent stages use fresh Codex sessions with the named
`independent-verifier` instructions and a scoped read-only
`retirement-review` profile. The first stage receives the original catalog
case and acceptance criteria in
`docs/agent-handoffs/generated/partial-year-rmd-and-qcd-criteria.json`.
The launcher checks that the criteria are read-only and that implementation
files, Git metadata, and the evidence directory are inaccessible. The first
stage records a structured independent derivation bound to the tested
fingerprint. The second stage requires that derivation and passes it with
the sanitized observations to a fresh verifier. Each stage recomputes the
fingerprint immediately before invoking Codex and after it returns.

The review writes `verdict.json` next to the evidence, with the independent
`PASS`, `FAIL`, or `BLOCKED` verdict and the separate Codex process exit
code. A zero Codex exit without a usable structured response is `BLOCKED`.
The workflow command exits 0 for `PASS`, 1 for `FAIL`, and 2 for `BLOCKED`.
The owner records final acceptance.

To diagnose one stage at a time, run these commands in order. Each command
acquires the lock for its own stage, and both review stages require current,
passing automation evidence.

```bash
.venv/bin/python scripts/partial_year_rmd_qcd_workflow.py verify
.venv/bin/python scripts/partial_year_rmd_qcd_workflow.py expectations
.venv/bin/python scripts/partial_year_rmd_qcd_workflow.py review
```
