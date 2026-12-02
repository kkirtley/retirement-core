# API-DOCS-01 verification and review

Run these commands from the repository root in an authorized Ubuntu/WSL
terminal with a reviewed synthetic checkout, no local `.env`, and the Python
3.14 virtual environment activated. The terminal needs write access to
`docs/agent-handoffs/generated/` to record the evidence.

## Verify the candidate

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

## Record the browser check and start review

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
