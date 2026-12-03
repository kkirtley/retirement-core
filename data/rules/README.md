# Rule datasets

The engine does not hard-code tax, Medicare, RMD, Social Security, or IRMAA values.
Each dataset records its ID, type, jurisdiction, applicable year, version, legal
status, values, source provenance, and any projection assumptions.

Use projected rules only when explicitly selected for the planning run.
Record the selected dataset, provenance, and assumptions. Plan preflight
takes those selections in `projected_rule_dataset_ids`. An unselected
projected dataset is a readiness blocker.

RMD/QCD datasets use `effective_from` and `effective_to`. Projections select the latest
applicable version for each year for durable rules. QCD exclusion limits are
explicit for 2026 and 2027; an open-ended effective window never extrapolates an
annual cap. A gift that requires a missing year's cap fails closed.

The 2026 Missouri dataset is projected. Its rate component uses Missouri DOR's official
2026 withholding formula as a retirement-planning estimate, not a final MO-1040 chart.
Final-tax rounding and combined-return mechanics remain provisionally sourced from the
2025 MO-1040 instructions until the 2026 instructions confirm or replace them.
Taxable Roth conversions use a conservative planning interpretation: the federally
taxable portion enters Missouri AGI but is excluded from the private-retirement
subtraction under the rollover rule in RSMo 143.124. Review this classification if
Missouri DOR publishes conversion-specific guidance.

The 2026 and 2027 federal-tax datasets contain standard deductions and ordinary-income
brackets for married filing jointly and single from IRS Revenue Procedures 2025-32 and
2026-35, plus Social Security taxation thresholds and rates from 26 U.S.C. Section 86. Other filing statuses
and federal-tax features are not yet implemented.

Federal QBI datasets cover 2026 and 2027 for joint and single filers.
They record the section 199A deduction and wage/property rates, the annual
income phase-in limits, and the active-business minimum and qualifying
income floor. Preflight requires these datasets for calculated deductions.
A confirmed amount is supplied directly on the plan.

Medicare premium years 2026 and 2027 contain the published full Part B premium
and Part B/Part D IRMAA tables for single and joint filers. Part D plan premiums
are supplied by the caller. The rule tables do not model the separate-return
living-arrangement rules, immunosuppressive-only coverage, or an IRMAA appeal.
