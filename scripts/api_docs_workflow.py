"""Collect a local, synthetic API documentation handoff for the independent verifier."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from start_engineering import REVIEW_PROFILE, prepare_launch

TASK = "API-DOCS-01"
PACKET_VERSION = 2
PACKET = Path("docs/agent-handoffs/generated/API-DOCS-01.json")
WORKFLOW_SCRIPT = Path("scripts/api_docs_workflow.py")
SOURCES = (
    "src/retirement_core",
    "tests",
    "data/rules",
    "examples",
    str(WORKFLOW_SCRIPT),
    "scripts/start_engineering.py",
    ".codex/config.toml",
    "Makefile",
    "pyproject.toml",
)
TARGETED_TESTS = (
    "tests/test_api.py",
    "tests/test_calculator_api.py",
    "tests/test_api_docs_workflow.py",
)
SUCCESS_PROBES = ("docs", "openapi", "health", "growth", "preflight", "plan", "run")
GROWTH = {"starting_balance": "1000.00", "annual_return": "0.10", "growth_fraction": "0.5"}
EXPECTED_GROWTH = {"growth": "50.00", "ending_balance": "1050.00"}
UNSUPPORTED_TAX = {
    "tax_year": 9998,
    "filing_status": "married_filing_jointly",
    "ordinary_income": "50000.00",
}
PLAN_VALIDATE = "/api/v1/plans/validate"
PLAN_PREFLIGHT = "/api/v1/plans/preflight"
RUN = "/api/v1/runs"
TAX = "/api/v1/calculations/tax/federal-ordinary"
HTTP_REQUESTS = {
    "docs": ("GET", "/docs"),
    "openapi": ("GET", "/openapi.json"),
    "health": ("GET", "/api/v1/health"),
    "growth": ("POST", "/api/v1/calculations/growth"),
    "preflight": ("POST", PLAN_PREFLIGHT),
    "validate": ("POST", PLAN_VALIDATE),
    "run": ("POST", RUN),
    "missing_validate": ("POST", PLAN_VALIDATE),
    "missing_preflight": ("POST", PLAN_PREFLIGHT),
    "missing_calculation": ("POST", TAX),
    "unsupported_calculation": ("POST", TAX),
}
BASELINE_HEAD = "f878ee5e911a4131aa27d3d279f42d2a65dabcd0"
BASELINE_OPERATION_IDS = {
    "GET /api/v1/health": "health_api_v1_health_get",
    "POST /api/v1/calculations/growth": "growth_api_v1_calculations_growth_post",
    "POST /api/v1/calculations/medicare/irmaa": "medicare_api_v1_calculations_medicare_irmaa_post",
    "POST /api/v1/calculations/qcd": "qcd_api_v1_calculations_qcd_post",
    "POST /api/v1/calculations/rmd": "rmd_api_v1_calculations_rmd_post",
    "POST /api/v1/calculations/rmd/ytd": "rmd_ytd_api_v1_calculations_rmd_ytd_post",
    "POST /api/v1/calculations/roth-conversion": (
        "roth_conversion_api_v1_calculations_roth_conversion_post"
    ),
    "POST /api/v1/calculations/social-security/cash": (
        "social_security_cash_api_v1_calculations_social_security_cash_post"
    ),
    "POST /api/v1/calculations/social-security/tax": (
        "social_security_tax_api_v1_calculations_social_security_tax_post"
    ),
    "POST /api/v1/calculations/tax/federal-ordinary": (
        "federal_tax_api_v1_calculations_tax_federal_ordinary_post"
    ),
    "POST /api/v1/calculations/tax/missouri": "missouri_tax_api_v1_calculations_tax_missouri_post",
    "POST /api/v1/plans/validate": "validate_plan_api_v1_plans_validate_post",
    "POST /api/v1/runs": "create_run_api_v1_runs_post",
}
APPROVED_ADDITIONS = {f"POST {PLAN_PREFLIGHT}": "preflight_plan_api_v1_plans_preflight_post"}


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def candidate() -> dict[str, str]:
    """Bind the evidence to the current revision, including local candidate files."""
    revision = git("rev-parse", "HEAD").decode().strip()
    names = git("ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", *SOURCES)
    digest = hashlib.sha256()
    root = Path.cwd()
    for name in sorted(set(os.fsdecode(names).split("\0")) - {""}):
        path = Path(name)
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        if not path.resolve().is_relative_to(root):
            raise ValueError("A candidate path resolves outside the checkout.")
        digest.update(os.fsencode(name) + b"\0")
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        else:
            digest.update(b"missing")
    return {"head": revision, "scope_sha256": digest.hexdigest()}


def save_packet(record: dict[str, object]) -> None:
    allowed = Path.cwd() / "docs/agent-handoffs"
    if not PACKET.parent.resolve().is_relative_to(allowed):
        raise ValueError("The packet destination must stay within docs/agent-handoffs.")
    PACKET.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=PACKET.parent, delete=False
    ) as handle:
        staged = Path(handle.name)
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.write("\n")
    try:
        staged.replace(PACKET)
    finally:
        staged.unlink(missing_ok=True)


def coverage_result(output: Path) -> dict[str, int]:
    totals = json.loads(output.read_text(encoding="utf-8"))["totals"]
    return {"covered": totals["covered_lines"], "total": totals["num_statements"]}


def synthetic_responses_pass(http: dict) -> bool:
    return (
        http["docs_references_openapi"] is True
        and http["quick_start_present"] is True
        and http["preflight_ready"] is False
        and http["opening_evidence_blocked"] is True
        and all(http[f"{name}_status"] == 200 for name in SUCCESS_PROBES)
        and http["growth"] == EXPECTED_GROWTH
        and http["plan_valid"] is True
        and http["run_scenario"] == "swagger-example"
        and http["run_ending_balance"] == "1000.00"
        and http["request_validation"] == {"status": 422, "loc": ["body"], "type": "missing"}
        and http["calculation_rejection"]
        == {
            "status": 422,
            "code": "missing_rule_dataset",
            "year": UNSUPPORTED_TAX["tax_year"],
            "source_ids": [],
        }
    )


def probe() -> dict[str, object]:
    """Exercise the local ASGI application without opening a listening socket."""
    from fastapi.testclient import TestClient

    from retirement_core.api.app import create_app

    with TestClient(create_app()) as client:
        requests = {}

        def send(name, **kwargs):
            method, path = HTTP_REQUESTS[name]
            response = client.request(method, path, **kwargs)
            request = response.request
            requests[name] = {
                "method": request.method,
                "url": str(request.url),
                "headers": list(request.headers.multi_items()),
                "body": request.content.decode(),
            }
            return response

        docs = send("docs")
        schema_response = send("openapi")
        schema_response.raise_for_status()
        schema = schema_response.json()
        operations = []
        for path, methods in sorted(schema["paths"].items()):
            for method, operation in sorted(methods.items()):
                responses = operation["responses"]
                operations.append(
                    {
                        "method": method.upper(),
                        "path": path,
                        "operation_id": operation["operationId"],
                        "tags": operation.get("tags", []),
                        "has_description": bool(operation.get("description")),
                        "request_schema": bool(operation.get("requestBody")),
                        "responses": sorted(responses),
                    }
                )

        operation_ids = {
            f"{operation['method']} {operation['path']}": operation["operation_id"]
            for operation in operations
        }
        baseline_matches = all(
            operation_ids.get(route) == operation_id
            for route, operation_id in BASELINE_OPERATION_IDS.items()
        )
        added_operation_ids = {
            route: operation_id
            for route, operation_id in operation_ids.items()
            if route not in BASELINE_OPERATION_IDS
        }
        health = send("health")
        growth = send("growth", json=GROWTH)
        preflight_operation = schema["paths"][PLAN_PREFLIGHT]["post"]
        preflight_body = preflight_operation["requestBody"]["content"]["application/json"]
        preflight_request = preflight_body["examples"]["missing_evidence"]["value"]
        preflight = send("preflight", json=preflight_request)
        readiness = preflight.json()
        run_operation = schema["paths"][RUN]["post"]
        example = run_operation["requestBody"]["content"]["application/json"]["examples"]
        request = example["synthetic"]["value"]
        validated = send("validate", json=request["plan"])
        run = send("run", json=request)
        run_body = run.json()
        accounts = run_body.get("annual_accounts") or [{}]
        plan_request_validation = {}
        for name in ("missing_validate", "missing_preflight"):
            missing_plan = send(name)
            _, path = HTTP_REQUESTS[name]
            plan_request_validation[path] = {
                "status": missing_plan.status_code,
                "body": missing_plan.json(),
            }

        missing = send("missing_calculation")
        unsupported = send("unsupported_calculation", json=UNSUPPORTED_TAX)
        validation_body = missing.json()
        rejection_body = unsupported.json()
        request_issue = (validation_body.get("detail") or [{}])[0]
        capability = rejection_body.get("detail", {})
        result = {
            "docs_status": docs.status_code,
            "docs_references_openapi": "/openapi.json" in docs.text,
            "openapi_status": schema_response.status_code,
            "openapi": schema,
            "requests": requests,
            "quick_start_present": "Quick start" in schema["info"]["description"],
            "operations": operations,
            "operation_id_baseline": {
                "head": BASELINE_HEAD,
                "operation_ids": BASELINE_OPERATION_IDS,
                "matches": baseline_matches,
                "added_operation_ids": added_operation_ids,
                "approved_additions": APPROVED_ADDITIONS,
            },
            "health_status": health.status_code,
            "growth_status": growth.status_code,
            "growth": {field: growth.json().get(field) for field in EXPECTED_GROWTH},
            "preflight_status": preflight.status_code,
            "preflight_ready": readiness.get("ready"),
            "opening_evidence_blocked": any(
                check["status"] == "blocked" and check["code"] == "opening_evidence_required"
                for check in readiness.get("checks", [])
            ),
            "plan_status": validated.status_code,
            "plan_valid": validated.json().get("valid"),
            "plan_request_validation": plan_request_validation,
            "run_status": run.status_code,
            "run_scenario": run_body.get("scenario_id"),
            "run_ending_balance": accounts[0].get("ending_balance"),
            "request_validation_body": validation_body,
            "request_validation": {
                "status": missing.status_code,
                "loc": request_issue.get("loc"),
                "type": request_issue.get("type"),
            },
            "calculation_rejection_body": rejection_body,
            "calculation_rejection": {
                "status": unsupported.status_code,
                "code": capability.get("code"),
                "year": capability.get("year"),
                "source_ids": capability.get("source_ids"),
            },
        }
        result["passed"] = (
            baseline_matches
            and added_operation_ids == APPROVED_ADDITIONS
            and all(probe["status"] == 422 for probe in plan_request_validation.values())
            and synthetic_responses_pass(result)
        )
        return result


def read_packet() -> dict:
    if not PACKET.is_file():
        raise FileNotFoundError("Run make verify-api-docs first.")
    record = json.loads(PACKET.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("The evidence packet must be a JSON object.")
    return record


def check_commands(executable: str, coverage_output: Path) -> dict[str, list[str]]:
    return {
        "targeted": [executable, "-m", "pytest", *TARGETED_TESTS],
        "make_pre": ["make", "pre"],
        "coverage": [executable, "-m", "coverage", "json", "-o", str(coverage_output)],
        "http_probe": [executable, str(WORKFLOW_SCRIPT.resolve()), "probe"],
    }


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def validate_http(http: dict) -> None:
    openapi = http["openapi"]
    require(
        "Quick start" in openapi["info"]["description"] and bool(openapi["components"]["schemas"]),
        "The generated OpenAPI document is incomplete.",
    )
    operation_ids = {
        f"{method.upper()} {path}": operation["operationId"]
        for path, methods in openapi["paths"].items()
        for method, operation in methods.items()
    }
    inventory = {
        f"{item['method']} {item['path']}": item["operation_id"] for item in http["operations"]
    }
    require(
        http["passed"] is True
        and synthetic_responses_pass(http)
        and operation_ids == inventory == BASELINE_OPERATION_IDS | APPROVED_ADDITIONS
        and len(http["operations"]) == len(operation_ids),
        "The HTTP probes or OpenAPI inventory failed.",
    )
    require(
        http["operation_id_baseline"]
        == {
            "head": BASELINE_HEAD,
            "operation_ids": BASELINE_OPERATION_IDS,
            "matches": True,
            "added_operation_ids": APPROVED_ADDITIONS,
            "approved_additions": APPROVED_ADDITIONS,
        },
        "The original operation IDs or approved route additions are missing or inconsistent.",
    )

    paths = openapi["paths"]
    request = paths[RUN]["post"]["requestBody"]["content"]["application/json"]
    preflight = paths[PLAN_PREFLIGHT]["post"]["requestBody"]["content"]["application/json"]
    growth = paths[HTTP_REQUESTS["growth"][1]]["post"]["requestBody"]["content"]["application/json"]
    require(
        growth["examples"]["half_year"]["value"] == GROWTH,
        "The Swagger growth example differs from the tested request.",
    )
    run_body = request["examples"]["synthetic"]["value"]
    json_bodies = {
        "growth": GROWTH,
        "validate": run_body["plan"],
        "run": run_body,
        "preflight": preflight["examples"]["missing_evidence"]["value"],
        "unsupported_calculation": UNSUPPORTED_TAX,
    }
    requests = http["requests"]
    require(
        requests.keys() == HTTP_REQUESTS.keys(), "The synthetic HTTP request log is incomplete."
    )
    for name, (method, path) in HTTP_REQUESTS.items():
        request = requests[name]
        body = request["body"]
        headers = dict(request["headers"])
        require(
            request["method"] == method
            and request["url"] == f"http://testserver{path}"
            and headers.get("host") == "testserver"
            and (
                (
                    headers.get("content-type") == "application/json"
                    and json.loads(body) == json_bodies[name]
                )
                if name in json_bodies
                else body == ""
            ),
            f"The recorded synthetic HTTP request {name} is incomplete or inconsistent.",
        )

    for path in (PLAN_VALIDATE, PLAN_PREFLIGHT):
        response = http["plan_request_validation"][path]
        issue = response["body"]["detail"][0]
        require(
            response["status"] == 422
            and issue["type"] == "missing"
            and issue["loc"] == ["body"]
            and bool(issue["msg"]),
            f"The {path} missing-body probe failed.",
        )
    validation_issue = http["request_validation_body"]["detail"][0]
    calculation_rejection = http["calculation_rejection_body"]["detail"]
    require(
        validation_issue["loc"] == ["body"]
        and validation_issue["type"] == "missing"
        and bool(validation_issue["msg"])
        and calculation_rejection["code"] == "missing_rule_dataset"
        and calculation_rejection["year"] == UNSUPPORTED_TAX["tax_year"]
        and calculation_rejection["source_ids"] == []
        and bool(calculation_rejection["message"]),
        "The calculator 422 response bodies are incomplete or inconsistent.",
    )


def validate_automation(record: dict) -> None:
    require(
        record.get("task") == TASK and record.get("packet_version") == PACKET_VERSION,
        "The evidence packet is missing or uses an older format. Run make verify-api-docs.",
    )
    try:
        require(
            record["status"] in {"ready", "awaiting_browser", "blocked"},
            "The packet has no completed automated verification.",
        )
        identity = record["candidate"]
        require(
            identity.keys() == {"head", "scope_sha256"}
            and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", identity["head"]) is not None
            and re.fullmatch(r"[0-9a-f]{64}", identity["scope_sha256"]) is not None
            and record["candidate_unchanged"] is True,
            "The tested candidate fingerprint is missing or changed during verification.",
        )
        executable = record["python_executable"]
        require(
            re.fullmatch(r"3\.14\.\d+", record["python"]) is not None
            and Path(record["virtual_environment"]).is_absolute()
            and Path(executable).is_relative_to(record["virtual_environment"]),
            "The Python 3.14 executable or virtual environment is missing or inconsistent.",
        )
        commands = record["commands"]
        coverage_output = Path(commands["coverage"]["argv"][-1])
        expected = check_commands(executable, coverage_output)
        require(
            coverage_output.is_absolute()
            and coverage_output.name == "coverage.json"
            and commands.keys() == expected.keys()
            and all(
                commands[name] == {"argv": argv, "exit_code": 0}
                and type(commands[name]["exit_code"]) is int
                for name, argv in expected.items()
            )
            and record["targeted_exit"] == record["make_pre_exit"] == 0,
            "The automated commands are incomplete or failed.",
        )
        counts = record["coverage_statements"]
        covered, total = counts["covered"], counts["total"]
        require(
            type(covered) is int
            and type(total) is int
            and 0 < covered <= total
            and 100 * covered / total == record["aggregate_line_coverage"]
            and record["aggregate_line_coverage"] >= 95.0,
            "The same-run line coverage is incomplete or below 95%.",
        )
        validate_http(record["http"])
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError(f"The evidence packet is incomplete or malformed ({exc}).") from exc


def browser_attestation_matches(attestation: object, identity: dict) -> bool:
    return (
        isinstance(attestation, dict)
        and attestation.get("candidate") == identity
        and attestation.get("source") == "owner"
        and bool(attestation.get("recorded_at"))
        and attestation.get("path") == HTTP_REQUESTS["growth"][1]
        and attestation.get("request") == GROWTH
        and attestation.get("status") == 200
        and attestation.get("response") == EXPECTED_GROWTH
    )


def verify() -> int:
    if sys.platform != "linux" or sys.version_info[:2] != (3, 14) or sys.prefix == sys.base_prefix:
        raise ValueError("Activate a Python 3.14 virtual environment in WSL/Linux first.")
    if Path(".env").exists() or Path(".env").is_symlink():
        raise ValueError("Use a reviewed synthetic checkout without a local .env file.")
    if Path("data/rules").resolve() != Path.cwd() / "data/rules":
        raise ValueError("Use the checkout's reviewed rule directory.")

    identity = candidate()
    prior_attestation = None
    with suppress(FileNotFoundError, ValueError):
        prior_attestation = read_packet().get("browser_attestation")
    record = {
        "task": TASK,
        "packet_version": PACKET_VERSION,
        "candidate": identity,
        "status": "in_progress",
    }
    save_packet(record)
    inherited = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    with tempfile.TemporaryDirectory(prefix="retirement-api-docs-") as temp:
        work = Path(temp).resolve()
        env = {
            **inherited,
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), inherited.get("PATH", ""))),
            "RULES_PATH": str(Path("data/rules").resolve()),
            "PYTHONPATH": str(Path("src").resolve()),
            "PYTHONDONTWRITEBYTECODE": "1",
            "COVERAGE_FILE": str(work / ".coverage"),
            "MYPY_CACHE_DIR": str(work / "mypy_cache"),
            "RUFF_CACHE_DIR": str(work / "ruff_cache"),
        }
        commands = {}
        http = {"passed": False}
        coverage_output = work / "coverage.json"
        for name, argv in check_commands(sys.executable, coverage_output).items():
            try:
                result = subprocess.run(
                    argv, env=env, capture_output=name == "http_probe", text=True, check=False
                )
            except OSError as exc:
                commands[name] = {"argv": argv, "exit_code": None}
                print(f"{name} could not start: {exc}", file=sys.stderr)
                continue
            commands[name] = {"argv": argv, "exit_code": result.returncode}
            if name == "http_probe":
                try:
                    http = (
                        json.loads(result.stdout) if result.returncode == 0 else {"passed": False}
                    )
                except ValueError:
                    http = {"passed": False}
                if not http.get("passed"):
                    print(result.stderr, file=sys.stderr)
        coverage_statements = (
            coverage_result(coverage_output) if commands["coverage"]["exit_code"] == 0 else None
        )
        coverage = (
            100 * coverage_statements["covered"] / coverage_statements["total"]
            if coverage_statements and coverage_statements["total"]
            else None
        )
    record.update(
        status="awaiting_browser",
        python=".".join(map(str, sys.version_info[:3])),
        python_executable=sys.executable,
        virtual_environment=sys.prefix,
        candidate_unchanged=identity == candidate(),
        commands=commands,
        targeted_exit=commands["targeted"]["exit_code"],
        make_pre_exit=commands["make_pre"]["exit_code"],
        aggregate_line_coverage=coverage,
        coverage_statements=coverage_statements,
        http=http,
        browser_attestation=None,
    )
    try:
        validate_automation(record)
    except ValueError as exc:
        record["status"] = "blocked"
        save_packet(record)
        raise ValueError(f"{exc} See {PACKET}.") from exc
    if browser_attestation_matches(prior_attestation, identity):
        record["browser_attestation"] = prior_attestation
    record["status"] = "ready" if record["browser_attestation"] else "awaiting_browser"
    save_packet(record)
    print(f"{record['status']}: {PACKET}")
    print(f"Tested scope SHA-256: {identity['scope_sha256']}")
    return 0


def attest(fingerprint: str) -> int:
    record = read_packet()
    validate_automation(record)
    identity = record["candidate"]
    if identity != candidate():
        record["browser_attestation"] = None
        record["status"] = "blocked"
        save_packet(record)
        raise ValueError("The evidence is stale. Run make verify-api-docs again.")
    require(
        fingerprint == identity["scope_sha256"], "The browser fingerprint must match the packet."
    )
    record["browser_attestation"] = {
        "candidate": identity,
        "source": "owner",
        "recorded_at": datetime.now(UTC).isoformat(),
        "path": HTTP_REQUESTS["growth"][1],
        "request": GROWTH,
        "status": 200,
        "response": EXPECTED_GROWTH,
    }
    record["status"] = "ready"
    save_packet(record)
    print(f"ready for independent review: {PACKET}")
    return 0


def record_review_check(record: dict) -> dict:
    expected, actual = record["candidate"], candidate()
    check = {"expected": expected, "recomputed": actual, "match": expected == actual}
    record["review_fingerprint_check"] = check
    if not check["match"]:
        record["browser_attestation"] = None
        record["status"] = "blocked"
    save_packet(record)
    require(check["match"], "The evidence is stale. Run make verify-api-docs again.")
    return check


def check_review_packet() -> dict:
    record = read_packet()
    validate_automation(record)
    check = record_review_check(record)
    require(
        record["status"] == "ready"
        and browser_attestation_matches(record.get("browser_attestation"), record["candidate"]),
        "The packet needs owner browser attestation for the tested candidate.",
    )
    return check


def review() -> int:
    check_review_packet()
    command = prepare_launch(REVIEW_PROFILE, read_only_packet=PACKET)
    check = check_review_packet()
    prompt = (
        f"Act as Technical Lead for {TASK}. Verify the effective retirement-review profile. "
        "Spawn independent-verifier with fresh context and have it derive its expected checks "
        "for the OpenAPI contract, Swagger quick start, 422 contracts, and 95% coverage. "
        f"Then pass it the sanitized packet {PACKET} and the launcher's fingerprint check "
        f"{json.dumps(check, sort_keys=True)}. Have it report PASS, FAIL, or BLOCKED. "
        "Keep review read-only. The owner records final acceptance."
    )
    return subprocess.call([*command, prompt])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "probe", "review", "attest"))
    parser.add_argument("--browser-attested", action="store_true")
    parser.add_argument("--fingerprint", help="Tested scope SHA-256 seen by the browser owner")
    args = parser.parse_args()
    try:
        if args.browser_attested:
            raise ValueError("Record the browser check separately with attest --fingerprint.")
        if args.action == "attest":
            if not args.fingerprint:
                parser.error("attest requires --fingerprint")
            return attest(args.fingerprint)
        if args.fingerprint:
            parser.error("--fingerprint applies to attest")
        if args.action == "probe":
            print(json.dumps(probe()))
            return 0
        if args.action == "review":
            return review()
        return verify()
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"{TASK} blocked: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
