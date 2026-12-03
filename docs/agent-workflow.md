# Retirement-core agent workflow

For consequential changes covered by the [engineering instructions](../AGENTS.md),
the Technical Lead is the primary Codex agent. It owns task scope, handoffs, and
the recommendation presented to the owner. The Financial Domain Analyst specifies
rule behavior, the Software Engineer implements approved changes, and the
Independent Verifier checks outcomes. The owner approves changes to scope,
assumptions, and any consequential action. An independent FAIL or BLOCKED stops
acceptance.

## Start a review

Start a fresh Codex session from the repository root in WSL.

```bash
codex --no-daemon --strict-config -a never -c 'default_permissions="retirement-review"'
```

Confirm that the session uses `retirement-review` before sharing a handoff.
Codex loads project configuration from a trusted checkout. If the profile is
unavailable, the checkout is untrusted, or the session shows legacy sandbox
permissions, mark the task BLOCKED and have the owner review the effective
configuration. Keep trust and global settings under the owner's control.

Start native Analyst and Verifier subagents with fresh context and supply only
the packet needed for their stage. Do not fork a context from a session with
write access or private inputs. Keep the Analyst and Verifier in the review
session, and pass each only the artifacts needed for the current task. Tools
such as MCP, browser, and connected apps have their own permissions. Check the
session's tools and keep external data connections disabled for handoffs.
The project defaults disable app and plugin features and web search. Shell
tools inherit only the executable search path, locale, and terminal settings.
A task that needs public-source research can use owner-approved primary sources
in a separate public-only research context.

`retirement-review` allows local commands to read the project instructions,
agent definitions, this guide, and `docs/agent-handoffs/`, alongside the minimal
system paths needed to run commands. It grants no writes or command network
access. Only put reviewed synthetic or otherwise approved sanitized material
under `docs/agent-handoffs/`. Private records, excerpts, paths to household
sources, credentials, and raw logs stay outside that directory and the chat.

## Start engineering

Use a separate WSL Codex session. Native subagents inherit their parent
session's permissions. A session with write grants must contain only the
Software Engineer task and its context. The Technical Lead coordinates across
sessions using handoffs, with the owner selecting the engineering grants.

Select `retirement-engineer`. It starts with the same restricted access as
review. The owner must supply exact read and write grants for the task and
verify the effective permissions before edits are made. Use the narrowest existing directory whose entire contents
the owner approves.
Codex CLI 0.172.0 did not accept a single-file write grant in the Linux sandbox
check. For a narrower task, use an isolated directory containing only the files
approved for that task and return a patch for the owner's review. Grant only
reviewed synthetic test inputs and any approved test output locations.
Never grant all workspace roots or use `--add-dir` for this workflow.

Use a task-specific permission override in a new session. For example, the
following shows how to grant writes after replacing the example path with an
existing, owner-approved directory.

```bash
codex --no-daemon --strict-config -a never \
  -c 'default_permissions="retirement-engineer"' \
  -c 'permissions.retirement-engineer.filesystem={":workspace_roots"={"src/retirement_core/approved_task_directory"="write"}}'
```

A directory grant permits creating, modifying, renaming, or deleting its files
at the filesystem level. The role still requires owner approval for destructive
actions and any change outside the task. Select the Software
Engineer role explicitly within that session. Review any other installed
configuration layers before relying on the permission boundary.

## Handoff sequence

| Stage | Required handoff | Acceptance |
| --- | --- | --- |
| Technical Lead | Task ID, approved scope and paths, sanitized inputs, acceptance criteria, and outstanding owner decisions | The role, inputs, permissions, and result expected from each stage are clear. |
| Financial Domain Analyst | Rule specification, effective dates and sources when relevant, synthetic boundary cases, and unresolved assumptions | The specification provides independently derived expected behavior and flags any missing authority. |
| Software Engineer | Approved task ID, changed paths, sanitized change summary or diff, results of checks, and known limitations | The change stays in scope and the recorded checks support its claims. |
| Independent Verifier | Expected results derived before seeing the engineer's reported outputs, counterexamples, and PASS, FAIL, or BLOCKED with evidence | The independent evidence addresses the acceptance criteria and material gaps are visible. |
| Technical Lead | Evidence and recommendation to the owner | Only PASS is eligible for acceptance. FAIL returns to the Engineer. BLOCKED goes to the owner for a decision. |

Use the same task ID for corrections. Keep one writer per task and reconcile
overlapping work before assigning another. If a handoff is incomplete, return
it to its author with the missing item. Stop when a decision, wider access,
external action, or additional spending requires owner approval.

The [synthetic transfer exercise](agent-handoffs/synthetic-transfer.md) is a
small packet for checking the sequence and acceptance rule.

## Repeat the synthetic checks

Run tests from an approved WSL engineering environment. Use an offline copy
containing the repository source, public rule datasets, synthetic examples, and
tests for the candidate under review. Verify that the copy has no private
sources, credentials, or local `.env` file. Keep generated coverage and caches
in that copy. From its root, use the configured Python 3.14 environment.

```bash
. .venv/bin/activate
python -m pytest tests/test_synthetic_household_cutover.py
make pre
python -m coverage report --precision=2
```

Record the task ID, code revision and any local changes, commands and results,
exact line coverage, and the Independent Verifier's verdict. Keep the task on
hold if a required check fails, aggregate line coverage is below 95%, or a
permission or evidence question remains open. Return failures to the Engineer
under the same task ID and send unresolved decisions to the owner. The owner
records the final acceptance decision. For material financial changes, reconcile
a representative case independently, compare annual and cumulative cash flow,
and exercise a counterexample. Review relevant coverage gaps even when the
aggregate passes. Check unfamiliar or version-sensitive behavior against
official documentation in an authorized research context.

## Validate and review API documentation

Follow the [API-DOCS-01 workflow](api-docs-workflow.md#api-docs-01-verification-and-review)
for automated evidence, browser attestation, and independent review. Run the
review launcher from a normal WSL terminal so the verifier gets a separate
read-only parent session. Subagents inherit the permissions of their own parent
session. Keep the engineering and review sessions scoped to their respective
handoffs, and confirm effective permissions before sharing evidence.
