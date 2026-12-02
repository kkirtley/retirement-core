"""Build the catalog requests and check the financial fields returned by the real API."""

import json
import sys
from copy import deepcopy
from decimal import Decimal

TASK = "partial-year-rmd-and-qcd"
RUN_PATH = "/api/v1/runs"
RULE_ID = "US-FED-RMD-QCD-2026-v2"
# The enacted owner limit in data/rules/rmd_qcd/US-FED/2026.json.
QCD_LIMIT = Decimal("111000.00")
REGRESSION = "tests/test_partial_year_rmd_and_qcd.py"


def request_for(case: dict) -> dict:
    inputs = case["inputs"]
    owner, year = inputs["owner_id"], inputs["tax_year"]
    payment, gift = inputs["ira_payment"], inputs["ira_qcd"]
    if gift["qualified"] is not True or Decimal(inputs["workplace_ytd_distributions"]) != 0:
        raise ValueError("The catalog inputs do not match the approved case.")
    ira_prior = inputs["ira_prior_year_end"]
    workplace_prior = inputs["traditional_401k_prior_year_end"]
    ira_opening = Decimal(ira_prior) - Decimal(payment["gross_taxable"]) - Decimal(gift["amount"])
    accounts = [
        {"id": account, "owner_id": owner, "account_type": kind, "starting_balance": balance}
        for account, kind, balance in (
            ("cash", "cash", payment["net_cash"]),
            ("ira", "traditional_ira", str(ira_opening)),
            ("workplace", "traditional_401k", workplace_prior),
        )
    ]
    accounts[2]["workplace_plan_rmd"] = {
        "employer_status": inputs["workplace_status"],
        "rmd_timing_rule": "standard_statutory_age",
        "taxable_rmd_destination_account_id": "cash",
    }
    return {
        "plan": {
            "household_name": "Synthetic partial-year IRA, QCD and 401(k)",
            "filing_status": "married_filing_jointly",
            "start_date": inputs["projection_start"],
            "end_date": f"{year}-12-31",
            "people": [
                {
                    "id": owner,
                    "name": "Synthetic owner",
                    "date_of_birth": inputs["owner_date_of_birth"],
                }
            ],
            "accounts": accounts,
            "opening_history": {
                "source_id": "synthetic-statements",
                "prior_year_end_balances": {
                    "cash": "0.00",
                    "ira": ira_prior,
                    "workplace": workplace_prior,
                },
                "postings": [
                    {
                        "id": "ira-net",
                        "posting_date": payment["date"],
                        "amount": payment["net_cash"],
                        "source_account_id": "ira",
                        "destination_account_id": "cash",
                    },
                    {
                        "id": "ira-withholding",
                        "posting_date": payment["date"],
                        "amount": payment["federal_withholding"],
                        "source_account_id": "ira",
                    },
                    {
                        "id": "ira-gift",
                        "posting_date": gift["date"],
                        "amount": gift["amount"],
                        "source_account_id": "ira",
                    },
                ],
                "ira_activity": {
                    "rmd_distributions": [
                        {
                            "owner_id": owner,
                            "cash_posting_id": "ira-net",
                            "gross_taxable": payment["gross_taxable"],
                            "federal_withholding_posting_id": "ira-withholding",
                        }
                    ],
                    "qualified_charitable_distributions": [
                        {"owner_id": owner, "posting_id": "ira-gift"}
                    ],
                },
            },
            "rmd_qcd_payment_dates_by_year": {str(year): inputs["residual_payment_date"]},
            "taxable_rmd_destination_account_by_owner": {owner: "cash"},
            "taxable_rmd_source_policy": {"allocation_method": "proportional_to_account_rmd"},
            "federal_tax_payment_account_id": "cash",
        },
        "options": {"transaction_timing": "dated", "persist_results": False, "scenario_id": TASK},
    }


def counterexamples(payload: dict):
    wrong_owner, duplicate, net_as_gross = (deepcopy(payload) for _ in range(3))
    wrong_owner["plan"]["people"].append(
        {"id": "b", "name": "Second synthetic owner", "date_of_birth": "1950-01-01"}
    )
    owner_activity = wrong_owner["plan"]["opening_history"]["ira_activity"]
    owner_activity["qualified_charitable_distributions"][0]["owner_id"] = "b"
    postings = duplicate["plan"]["opening_history"]["postings"]
    postings.append(postings[0].copy())
    net_history = net_as_gross["plan"]["opening_history"]
    net_history["ira_activity"]["rmd_distributions"][0]["gross_taxable"] = net_history["postings"][
        0
    ]["amount"]
    year = int(payload["plan"]["start_date"][:4])
    return {
        "wrong_owner_qcd": (wrong_owner, "invalid_opening_qcd", year, ["ira-gift"]),
        "duplicate_cash_posting": (duplicate, "duplicate_opening_posting", None, []),
        "net_as_gross": (net_as_gross, "opening_ira_gross_mismatch", year, ["ira-net"]),
    }


def money_fields(row: dict, *fields: str) -> dict:
    return {field: money_text(Decimal(row[field])) for field in fields}


def money_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def positive_result(status: int, result: dict, case: dict) -> dict:
    evidence = {"status": status, "passed": False}
    if status != 200:
        return evidence
    try:
        actual, checks = projection_checks(result, case)
    except ArithmeticError, KeyError, TypeError, ValueError:
        return {**evidence, "reason": "Missing or malformed projection fields"}
    return {**evidence, "passed": all(checks.values()), "checks": checks, "projection": actual}


def projection_checks(result: dict, case: dict) -> tuple[dict, dict]:
    inputs, expected = case["inputs"], case["expected"]
    year, owner = inputs["tax_year"], inputs["owner_id"]
    net = Decimal(inputs["ira_payment"]["net_cash"])
    gift = Decimal(inputs["ira_qcd"]["amount"])
    gross = Decimal(expected["prior_taxable_ira_amount"])
    withheld = Decimal(expected["prior_withholding_credit"])
    ira_prior = Decimal(inputs["ira_prior_year_end"])
    workplace_prior = Decimal(inputs["traditional_401k_prior_year_end"])
    divisor = Decimal(inputs["test_only_divisor_for_both"])
    ira_left = Decimal(expected["remaining_ira_rmd"])
    workplace_left = Decimal(expected["remaining_401k_rmd"])
    residual = ira_left + workplace_left

    audit = result["opening_reconciliation"]
    [household] = result["annual_household"]
    rmd, agi = household["rmd_qcd_result"], household["federal_agi_result"]
    starts = {
        row["account_id"]: money_fields(row, "replayed_balance", "difference")
        for row in audit["accounts"]
    }
    balances = {
        row["account_id"]: money_fields(row, "beginning_balance", "ending_balance")
        for row in result["annual_accounts"]
    }
    groups = {tuple(row["account_ids"]): row for row in rmd["obligation_groups"]}
    payments = [
        [
            row["source_account_id"],
            row["destination_account_id"],
            row["posting_date"],
            money_fields(row, "amount")["amount"],
        ]
        for row in result["transactions"]
        if row["transaction_type"] == "rmd_distribution"
    ]
    history_ids = {"ira-net", "ira-withholding", "ira-gift"}
    historical = [
        row
        for row in result["transactions"]
        if row["transaction_id"] in history_ids
        or row["is_opening_actual"]
        or (row["posting_date"] or "") < inputs["projection_start"]
    ]
    settlement = money_fields(
        household,
        "federal_withholding",
        "federal_tax_refund",
        "total_federal_liability",
        "federal_tax_payment",
        "cash_withdrawals",
        "cash_surplus",
    )
    agi_totals = money_fields(agi, "taxable_rmd_distributions", "federal_adjusted_gross_income")
    components = {
        row["source_transaction_ids"][0]: {
            **money_fields(row, "amount"),
            "type": row["component_type"],
            "agi": row["included_in_federal_agi"],
            "irmaa": row["included_in_irmaa_magi"],
        }
        for row in agi["components"]
        if len(row["source_transaction_ids"]) == 1
        and row["source_transaction_ids"][0] in history_ids
    }
    group_values = {
        account: {
            "owner": groups[(account,)]["owner_id"],
            **money_fields(
                groups[(account,)], "required_amount", "divisor", "ytd_paid", "taxable_amount"
            ),
        }
        for account in ("ira", "workplace")
    }
    opening = {"cash": net, "ira": ira_prior - gross - gift, "workplace": workplace_prior}
    ending = {
        "cash": net + residual + withheld,
        "ira": opening["ira"] - ira_left,
        "workplace": opening["workplace"] - workplace_left,
    }
    payment_date = inputs["residual_payment_date"]
    checks = {
        "case": result["scenario_id"] == TASK and household["year"] == year,
        "opening": audit["projection_start_date"] == inputs["projection_start"]
        and len(audit["accounts"]) == 3
        and starts.keys() == opening.keys()
        and {row["id"] for row in audit["postings"]} == history_ids
        and len(audit["postings"]) == 3
        and all(
            Decimal(starts[key]["replayed_balance"]) == value
            and Decimal(starts[key]["difference"]) == 0
            for key, value in opening.items()
        ),
        "obligations": rmd["rule_dataset_id"] == RULE_ID
        and len(rmd["obligation_groups"]) == 2
        and all(
            row["owner"] == owner
            and Decimal(row["divisor"]) == divisor
            and Decimal(row["required_amount"]) == prior / divisor
            and Decimal(row["ytd_paid"]) == paid
            and Decimal(row["taxable_amount"]) == remaining
            for row, prior, paid, remaining in (
                (group_values["ira"], ira_prior, gross + gift, ira_left),
                (group_values["workplace"], workplace_prior, Decimal(0), workplace_left),
            )
        ),
        "dated_residuals": sorted(payments)
        == [
            ["ira", "cash", payment_date, money_text(ira_left)],
            ["workplace", "cash", payment_date, money_text(workplace_left)],
        ],
        "balances": len(result["annual_accounts"]) == 3
        and balances.keys() == opening.keys()
        and all(
            Decimal(balances[key]["beginning_balance"]) == value
            and Decimal(balances[key]["ending_balance"]) == ending[key]
            for key, value in opening.items()
        ),
        "agi": all(Decimal(value) == gross + residual for value in agi_totals.values())
        and components
        == {
            "ira-net": {
                "amount": money_text(gross),
                "type": "taxable_rmd_distribution",
                "agi": True,
                "irmaa": True,
            },
            "ira-gift": {
                "amount": money_text(gift),
                "type": "qcd",
                "agi": False,
                "irmaa": False,
            },
        },
        "settlement": {key: Decimal(value) for key, value in settlement.items()}
        == {
            "federal_withholding": withheld,
            "federal_tax_refund": withheld,
            "total_federal_liability": Decimal(0),
            "federal_tax_payment": Decimal(0),
            "cash_withdrawals": residual,
            "cash_surplus": residual + withheld,
        },
        "no_repost": not historical and Decimal(expected["historical_cash_reposted"]) == 0,
    }
    return {
        "opening": starts,
        "balances": balances,
        "rule_dataset_id": rmd["rule_dataset_id"],
        "obligations": group_values,
        "dated_residuals": payments,
        "historical_ledger_rows": len(historical),
        "agi": agi_totals,
        "opening_agi_components": components,
        "settlement": settlement,
    }, checks


def read_body(response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def qcd_request(payload: dict, prior: Decimal, gift: Decimal, target: Decimal) -> dict:
    request = deepcopy(payload)
    plan = request["plan"]
    history = plan["opening_history"]
    ira = next(row for row in plan["accounts"] if row["id"] == "ira")
    gift_posting = next(row for row in history["postings"] if row["id"] == "ira-gift")
    gross = Decimal(history["ira_activity"]["rmd_distributions"][0]["gross_taxable"])
    history["prior_year_end_balances"]["ira"] = money_text(prior)
    gift_posting["amount"] = money_text(gift)
    ira["starting_balance"] = money_text(prior - gross - gift)
    plan["giving_policy"] = {
        "qcd_policy": {
            "enabled": True,
            "target_mode": "fixed_floor",
            "annual_qcd_floor": money_text(target),
            "cover_owner_rmd_first": True,
        }
    }
    return request


def observe_qcd(response, expected: tuple[str, str] | None, year: int) -> dict:
    status = response.status_code
    body = read_body(response)
    if expected is None:
        detail = body.get("detail")
        detail = detail if isinstance(detail, dict) else {}
        error = {key: detail.get(key) for key in ("code", "year", "source_ids")}
        return {
            "status": status,
            "error": error,
            "passed": status == 422
            and error
            == {
                "code": "opening_qcd_limit_exceeded",
                "year": year,
                "source_ids": ["ira-gift"],
            },
        }
    try:
        [household] = body["annual_household"]
        rmd = household["rmd_qcd_result"]
        actual = money_fields(rmd, "qcd", "qcd_capacity_shortfall")
    except ArithmeticError, KeyError, TypeError, ValueError:
        return {"status": status, "passed": False}
    return {
        "status": status,
        "new_qcd": actual["qcd"],
        "unmet_annual_target": actual["qcd_capacity_shortfall"],
        "rule_dataset_id": rmd.get("rule_dataset_id"),
        "passed": status == 200
        and tuple(actual.values()) == expected
        and rmd.get("rule_dataset_id") == RULE_ID,
    }


def probe_qcd_limits(client, case: dict, payload: dict) -> dict:
    inputs = case["inputs"]
    prior = Decimal(inputs["ira_prior_year_end"])
    gift = Decimal(inputs["ira_qcd"]["amount"])
    large_ira = prior * 5
    high_target = QCD_LIMIT + Decimal("1000")
    scenarios = {
        "at_limit": (large_ira, QCD_LIMIT, high_target, ("0", "1000")),
        "one_cent_over_limit": (large_ira, QCD_LIMIT + Decimal("0.01"), high_target, None),
        "opening_gift_reduces_limit": (large_ira, gift, high_target, ("110800", "1000")),
        "opening_gift_reduces_target": (prior, gift, Decimal("250"), ("50", "0")),
        "remaining_target_floored_at_zero": (prior, gift, Decimal("199.99"), ("0", "0")),
    }
    observations = {}
    for name, (balance, historical_gift, target, expected) in scenarios.items():
        request = qcd_request(payload, balance, historical_gift, target)
        response = client.post(RUN_PATH, json=request)
        observations[name] = {
            "inputs": {
                "ira_prior_year_end": money_text(balance),
                "historical_qcd": money_text(historical_gift),
                "annual_target": money_text(target),
            },
            **observe_qcd(response, expected, inputs["tax_year"]),
        }
    return {"owner_annual_limit": money_text(QCD_LIMIT), "cases": observations}


def run_http(case: dict, payload: dict) -> dict:
    from fastapi.testclient import TestClient

    from retirement_core.api.app import create_app

    with TestClient(create_app(), raise_server_exceptions=False) as client:
        response = client.post(RUN_PATH, json=payload)
        positive = positive_result(response.status_code, read_body(response), case)
        negatives = {}
        for name, (request, code, year, sources) in counterexamples(payload).items():
            response = client.post(RUN_PATH, json=request)
            detail = read_body(response).get("detail") if response.status_code == 422 else None
            actual = (
                {key: detail.get(key) for key in ("code", "year", "source_ids")}
                if isinstance(detail, dict)
                else {}
            )
            negatives[name] = {
                "status": response.status_code,
                **actual,
                "passed": response.status_code == 422
                and actual == {"code": code, "year": year, "source_ids": sources}
                and isinstance(detail.get("message"), str)
                and bool(detail["message"])
                and {"code", "year", "source_ids"} <= detail.keys(),
            }
        qcd_limits = probe_qcd_limits(client, case, payload)
    return {
        "method": "POST",
        "path": RUN_PATH,
        "positive": positive,
        "negative": negatives,
        "qcd_limits": qcd_limits,
    }


if __name__ == "__main__":
    case = json.load(sys.stdin)
    print(json.dumps(run_http(case, request_for(case))))
