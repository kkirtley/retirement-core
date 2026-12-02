.PHONY: install test coverage format format-check lint typecheck pre run migrate verify-api-docs review-api-docs
install:
	pip install -e ".[dev]"
test:
	pytest
coverage:
	pytest --cov=retirement_core --cov-report=term
format:
	ruff format .
format-check:
	ruff format --check .
lint:
	ruff check .
typecheck:
	mypy src
pre: format-check lint typecheck coverage
run:
	uvicorn retirement_core.api.app:create_app --factory --reload
migrate:
	alembic upgrade head

verify-api-docs:
	python scripts/api_docs_workflow.py verify $(if $(filter 1,$(BROWSER_ATTESTED)),--browser-attested)
review-api-docs:
	python scripts/api_docs_workflow.py review

start-engineer:
	.venv/bin/python scripts/start_engineering.py
