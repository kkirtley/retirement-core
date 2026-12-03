import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from retirement_core.api.app import create_app
from retirement_core.api.routers.plans import PlanRequestValidationErrorResponse


def test_health() -> None:
    client = TestClient(create_app())
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_openapi_covers_developer_routes() -> None:
    client = TestClient(create_app())
    swagger = client.get("/docs")
    assert swagger.status_code == 200
    assert "text/html" in swagger.headers["content-type"]
    assert "/openapi.json" in swagger.text

    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert "Quick start" in schema["info"]["description"]
    expected = {
        "/api/v1/health": ("get", "health_api_v1_health_get"),
        "/api/v1/plans/preflight": ("post", "preflight_plan_api_v1_plans_preflight_post"),
        "/api/v1/plans/validate": ("post", "validate_plan_api_v1_plans_validate_post"),
        "/api/v1/runs": ("post", "create_run_api_v1_runs_post"),
        "/api/v1/calculations/growth": ("post", "growth_api_v1_calculations_growth_post"),
        "/api/v1/calculations/rmd": ("post", "rmd_api_v1_calculations_rmd_post"),
        "/api/v1/calculations/rmd/ytd": ("post", "rmd_ytd_api_v1_calculations_rmd_ytd_post"),
        "/api/v1/calculations/qcd": ("post", "qcd_api_v1_calculations_qcd_post"),
        "/api/v1/calculations/tax/federal-ordinary": (
            "post",
            "federal_tax_api_v1_calculations_tax_federal_ordinary_post",
        ),
        "/api/v1/calculations/tax/missouri": (
            "post",
            "missouri_tax_api_v1_calculations_tax_missouri_post",
        ),
        "/api/v1/calculations/roth-conversion": (
            "post",
            "roth_conversion_api_v1_calculations_roth_conversion_post",
        ),
        "/api/v1/calculations/social-security/cash": (
            "post",
            "social_security_cash_api_v1_calculations_social_security_cash_post",
        ),
        "/api/v1/calculations/social-security/tax": (
            "post",
            "social_security_tax_api_v1_calculations_social_security_tax_post",
        ),
        "/api/v1/calculations/medicare/irmaa": (
            "post",
            "medicare_api_v1_calculations_medicare_irmaa_post",
        ),
    }
    assert schema["paths"].keys() == expected.keys()
    documented_tags = {tag["name"] for tag in schema["tags"]}
    for path, (method, operation_id) in expected.items():
        operations = schema["paths"][path]
        assert operations.keys() == {method}
        operation = operations[method]
        assert operation["operationId"] == operation_id
        assert operation["summary"]
        assert operation["description"]
        assert operation["tags"] and set(operation["tags"]) <= documented_tags
        assert operation["responses"]["200"]["content"]["application/json"]["schema"]
        if method == "post":
            assert operation["requestBody"]["content"]["application/json"]["schema"]
            assert operation["responses"]["422"]["content"]["application/json"]["schema"]


def test_openapi_growth_example_matches_behavior() -> None:
    client = TestClient(create_app())
    path = "/api/v1/calculations/growth"
    operation = client.get("/openapi.json").json()["paths"][path]["post"]
    request_doc = operation["requestBody"]["content"]["application/json"]
    response_doc = operation["responses"]["200"]["content"]["application/json"]
    response = client.post(path, json=request_doc["examples"]["half_year"]["value"])
    assert response.status_code == 200, response.text
    assert (
        response.json()
        == response_doc["example"]
        == {
            "growth": "50.00",
            "ending_balance": "1050.00",
        }
    )


def test_openapi_rmd_ytd_example_reconciles_ira_payment() -> None:
    client = TestClient(create_app())
    path = "/api/v1/calculations/rmd/ytd"
    operation = client.get("/openapi.json").json()["paths"][path]["post"]
    examples = operation["requestBody"]["content"]["application/json"]["examples"]

    response = client.post(path, json=examples["ira_partial_payment"]["value"])

    assert response.status_code == 200, response.text
    [obligation] = response.json()["calculation"]
    assert obligation["required"] == "10000.00"
    assert obligation["paid"] == "3000.00"
    assert obligation["remaining"] == "7000.00"
    assert obligation["source_posting_ids"] == ["paid"]


def test_openapi_preflight_example_reports_missing_evidence() -> None:
    client = TestClient(create_app())
    path = "/api/v1/plans/preflight"
    operation = client.get("/openapi.json").json()["paths"][path]["post"]
    request = operation["requestBody"]["content"]["application/json"]["examples"]
    response = client.post(path, json=request["missing_evidence"]["value"])

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ready"] is False
    assert any(
        check["status"] == "blocked" and check["code"] == "opening_evidence_required"
        for check in result["checks"]
    )


def test_openapi_plan_and_projection_examples_work_together() -> None:
    client = TestClient(create_app())
    paths = client.get("/openapi.json").json()["paths"]
    validation_path = "/api/v1/plans/validate"
    run_path = "/api/v1/runs"
    plan_content = paths[validation_path]["post"]["requestBody"]["content"]["application/json"]
    run_content = paths[run_path]["post"]["requestBody"]["content"]["application/json"]
    plan = plan_content["examples"]["synthetic"]["value"]
    run = run_content["examples"]["synthetic"]["value"]

    assert run["plan"] == plan
    validated = client.post(validation_path, json=plan)
    assert validated.status_code == 200, validated.text
    assert validated.json()["valid"] is True
    result = client.post(run_path, json=run)
    assert result.status_code == 200, result.text
    assert result.json()["scenario_id"] == "swagger-example"
    assert result.json()["annual_accounts"][0]["ending_balance"] == "1000.00"


@pytest.mark.parametrize("path", ["/api/v1/plans/validate", "/api/v1/plans/preflight"])
def test_openapi_plan_422_requires_validation_issues(path: str) -> None:
    client = TestClient(create_app())
    schema = client.get("/openapi.json").json()
    response_doc = schema["paths"][path]["post"]["responses"]["422"]["content"]["application/json"]
    schemas = schema["components"]["schemas"]
    response_name = response_doc["schema"]["$ref"].rsplit("/", 1)[-1]
    documented = schemas[response_name]
    assert "detail" in documented["required"]
    assert documented["properties"]["detail"]["type"] == "array"

    # Match the generated components before using the response model to validate payloads.
    model_schema = PlanRequestValidationErrorResponse.model_json_schema(
        ref_template="#/components/schemas/{model}", mode="serialization"
    )
    definitions = model_schema.pop("$defs")
    assert documented == model_schema
    for name, definition in definitions.items():
        assert schemas[name] == definition

    with pytest.raises(ValidationError) as error:
        PlanRequestValidationErrorResponse.model_validate({}, strict=True)
    issue = error.value.errors()[0]
    assert (issue["loc"], issue["type"]) == (("detail",), "missing")

    response = client.post(path)
    assert response.status_code == 422, response.text
    payload = response.json()
    validated = PlanRequestValidationErrorResponse.model_validate(payload, strict=True)
    assert validated.model_dump(mode="json") == payload
    assert [(issue.loc, issue.type) for issue in validated.detail] == [(["body"], "missing")]


def test_openapi_calculation_errors_match_both_runtime_shapes() -> None:
    client = TestClient(create_app())
    path = "/api/v1/calculations/tax/federal-ordinary"
    schema = client.get("/openapi.json").json()
    operation = schema["paths"][path]["post"]
    request_doc = operation["requestBody"]["content"]["application/json"]
    response_doc = operation["responses"]["422"]["content"]["application/json"]
    run_responses = schema["paths"]["/api/v1/runs"]["post"]["responses"]
    assert run_responses["422"]["content"]["application/json"]["schema"] == response_doc["schema"]
    error_name = response_doc["schema"]["$ref"].rsplit("/", 1)[-1]
    documented_detail = schema["components"]["schemas"][error_name]["properties"]["detail"]
    assert len(documented_detail["anyOf"]) == 2

    invalid = client.post(path)
    assert invalid.status_code == 422
    actual_issue = invalid.json()["detail"][0]
    documented_issue = response_doc["examples"]["invalid_request"]["value"]["detail"][0]
    assert {field: actual_issue[field] for field in ("loc", "msg", "type")} == {
        field: documented_issue[field] for field in ("loc", "msg", "type")
    }

    payload = request_doc["examples"]["ordinary_income"]["value"]
    success = client.post(path, json=payload)
    assert success.status_code == 200, success.text
    assert success.json()["calculation"]["total_federal_tax"] == "1680.00"

    unsupported = client.post(path, json={**payload, "tax_year": 2028})
    assert unsupported.status_code == 422
    assert unsupported.json()["detail"] == {
        "code": "missing_rule_dataset",
        "message": "No US-FED federal_tax dataset for 2028",
        "year": 2028,
        "source_ids": [],
    }
