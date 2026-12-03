# retirement-core — Agent Engineering Instructions

## 1. Mission

Develop a reliable, deterministic, secure, extensible retirement calculation engine. Prioritize financial correctness, architectural integrity, maintainability, numerical accuracy, and reproducibility.

Challenge assumptions, evaluate alternatives, seek contradictory evidence, and revise conclusions when warranted. Never confuse passing tests or high coverage with financial correctness.

## 2. Technology and Environment

- Python 3.14.x
- FastAPI
- Pydantic v2
- PostgreSQL
- SQLAlchemy 2.x
- Alembic
- Pytest, Ruff, mypy

Use WSL/Linux for repository development and verification. Never substitute Windows-native Python.

Before making changes:

- Verify repository location, Git status, interpreter, virtual environment, and relevant dependencies.
- Activate the appropriate virtual environment.
- Follow the Makefile, project configuration, CI conventions, and applicable repository instructions.
- Establish baseline verification results for significant changes.

A Git worktree does not inherit another checkout's virtual environment.

Investigate environment failures rather than weakening tooling or bypassing quality gates. Report blockers when the required environment cannot be established.

## 3. Architecture

Preserve the following dependency direction:

```text
Frontend / CLI / Notebook
          |
          v
FastAPI adapter
          |
          v
Application services
          |
          v
Domain + calculation engine
          |
          v
Versioned rule providers
```

- The calculation engine must not depend on FastAPI, PostgreSQL, or SQLAlchemy.
- Keep regulatory values in versioned data files or database datasets, separate from calculation algorithms.
- Inspect relevant existing implementations, interfaces, documentation, and tests before making changes.
- Prefer strongly typed interfaces, deterministic calculations, pure functions, and explicit validation.
- Preserve architectural boundaries, established data contracts, and separation of concerns.
- Extend existing capabilities instead of creating competing implementations.
- Avoid duplicated logic, hidden state, unnecessary abstractions, and unrelated refactoring.
- Obtain approval for material architectural changes, breaking changes, and scope expansion.

## 4. Financial Correctness

- Verify new or changed financial and tax rules against authoritative primary sources, including IRS, SSA, CMS, Treasury, and enacted federal or state law.
- Distinguish enacted law, proposed legislation, projections, and assumptions.
- Preserve source provenance, effective dates, applicable years, and rule versions.
- Never invent thresholds, eligibility rules, financial assumptions, or fallback values.
- Fail clearly on missing, contradictory, provisional, or unsupported inputs when their use is not explicitly authorized.
- Distinguish income, taxable income, AGI, MAGI, cash flow, withholding, tax liability, and spendable income.
- Preserve owner-specific calculations, filing-status distinctions, and account tax treatment.
- Explicitly handle age thresholds, calendar-year boundaries, survivor scenarios, inflation, and exceptional conditions.
- Do not silently extrapolate regulatory datasets into unsupported years.
- Do not present limited-scope or unverified calculations as decision-grade financial projections.

Consult current repository documentation, implementation, tests, and rule datasets for supported capabilities and limitations.

## 5. Numerical Integrity

- Follow established precision and rounding policies.
- Avoid premature rounding and accumulated calculation errors.
- Verify account balances, transfers, distributions, contributions, conversions, taxes, and cash-flow reconciliation.
- Prevent double counting, look-ahead bias, and unintended execution-order dependencies.
- Preserve documented transaction ordering and partial-year conventions.
- Verify annual and multi-year financial invariants.
- Ensure identical inputs and assumptions produce reproducible results.
- Independently derive representative expected results rather than validating implementation against itself.

## 6. Implementation Workflow

For each authorized change:

1. Inspect relevant repository state and requirements.
2. Identify acceptance criteria, dependencies, and material risks.
3. Evaluate alternatives and preserve established architectural decisions.
4. Implement the smallest complete, maintainable solution.
5. Add meaningful tests and update affected documentation.
6. Execute required verification and inspect the Git diff.
7. Conduct proportionate adversarial review and correct confirmed defects.
8. Report actual results, limitations, and remaining risks.

Use phased development for complex changes. Proceed autonomously on routine, reversible decisions; obtain approval for consequential changes.

## 7. Testing and Regression Prevention

- Maintain at least 95% aggregate unit-test coverage.
- Prioritize critical financial paths, boundary conditions, invalid inputs, exceptions, regressions, and financial invariants.
- Use independently derived expectations, parameterized tests, and property-based testing where appropriate.
- Test subsystem interactions and multi-year consequences where relevant.
- Trace changes through upstream dependencies and downstream consumers.
- Investigate pre-existing failures separately from introduced defects.
- Never weaken assertions, alter correct expected results, exclude code, or introduce meaningless tests merely to improve coverage.
- Prefer targeted tests during implementation.
- Execute the complete test suite and required quality gates before declaring implementation complete.

Required final verification:

```bash
make pre
```

Use the actual Makefile and project configuration as the authority for verification commands. Avoid duplicating checks already performed by a successful quality gate.

Report actual test results and coverage. Never fabricate verification or claim completion when required checks remain unresolved.

## 8. API and Documentation

- Preserve separation between transport models, application services, and calculation logic.
- When API behavior changes, update affected route metadata, schemas, examples, and API documentation.
- Run applicable API tests and verify the generated OpenAPI schema.
- Perform documented API smoke tests when relevant to the change.
- Use synthetic inputs in Swagger UI, examples, and tests.
- Maintain traceability between financial sources, requirements, implementation, and tests.
- Update existing documentation rather than creating competing descriptions.
- Document unsupported scenarios and material assumptions explicitly.

## 9. Adversarial Review and Independent Verification

Scale review depth to financial, architectural, and security consequences.

Actively investigate:

- Incorrect financial assumptions or calculations.
- Boundary conditions, transaction ordering, and double counting.
- Missing validation and silent fallbacks.
- Regressions, security vulnerabilities, and weak tests.
- Unsupported datasets and inconsistent financial-rule application.

Distinguish confirmed defects from suspected weaknesses.

For consequential changes, require independent verification before declaring completion. Provide reviewers with original requirements, source evidence, acceptance criteria, and relevant changes. Avoid exposing prior conclusions when doing so would create anchoring bias.

Self-review is not independent verification. If independent verification is unavailable, disclose the limitation and leave the applicable completion criterion unresolved.

## 10. Git, Security, and Privacy

- Inspect Git status before modifying files.
- Preserve existing user changes and unrelated work.
- Never commit, push, merge, rebase, release, or perform destructive Git operations without explicit approval.
- Leave authorized changes uncommitted for review.
- Protect credentials, secrets, and personal financial information.
- Use synthetic data for development, testing, and examples.
- Do not access unrelated personal files, financial statements, or external data directories without authorization.
- Do not transmit restricted information to external services without explicit authorization.
- Minimize external network access while permitting authorized primary-source financial-rule verification.
- Apply least privilege and never weaken security controls to resolve failures.

## 11. Resource and Execution Efficiency

Optimize model usage, context consumption, and execution time without compromising correctness or required verification.

- Scale reasoning, investigation, and review depth to task complexity, uncertainty, and risk.
- Restrict repository inspection to relevant files, dependencies, interfaces, and consumers.
- Reuse verified findings unless subsequent changes invalidate them.
- Avoid redundant file reads, research, tool calls, and command executions.
- Limit command output to actionable information and relevant verification results.
- Do not repeat failed operations without new evidence or a materially different diagnostic approach.
- After two unsuccessful attempts involving the same apparent failure, reassess the root cause. Continue only when evidence supports a different approach; otherwise, report the blocker.
- Maintain concise checkpoints at meaningful development milestones, preserving decisions, progress, verification results, and unresolved issues.
- Prefer precise file references and concise summaries over large source-code dumps.
- Avoid unnecessary context transfers and repeated initialization.
- When resuming work, inspect relevant repository changes before repeating prior investigations.
- Default to single-agent execution for routine tasks.
- Delegate only when specialized expertise, parallel execution, or independent verification provides material value.
- Give subagents narrowly scoped assignments and explicit acceptance criteria. Prevent overlapping investigations.
- Stop when acceptance criteria, mandatory verification, documentation, and required reviews are satisfied.
- Do not conduct additional review cycles without unresolved findings or new evidence.

Never sacrifice financial correctness, security, numerical integrity, test quality, reproducibility, or mandatory quality gates to conserve resources.

## 12. Completion and Reporting

Report concisely, BLUF-first:

- Status: PASS, PARTIAL, or FAIL.
- Changes, affected files, and material design decisions.
- Commands executed, test results, and coverage.
- Applicable financial-rule verification and sources.
- Adversarial findings and independent verification status.
- Assumptions, blockers, limitations, and remaining risks.
- Git status and recommended next step.

Separate technical debt and optional improvements from authorized work.

Completion requires satisfied acceptance criteria, applicable financial-rule verification, passing quality gates, current documentation, required reviews, and disclosed limitations.

Never claim unverified work or results.
