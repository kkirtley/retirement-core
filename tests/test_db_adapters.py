from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from retirement_core.infrastructure.db import session as db_session
from retirement_core.infrastructure.db.models import (
    AnnualAccountResultModel,
    HouseholdModel,
    PlanModel,
    PlanVersionModel,
    ScenarioRunModel,
)


def test_retirement_records_link_back_to_their_plan_and_household() -> None:
    household = HouseholdModel(name="Synthetic household")
    plan = PlanModel(name="Baseline", household=household)
    version = PlanVersionModel(
        version_number=1, schema_version="1", input_snapshot={"accounts": []}, plan=plan
    )
    run = ScenarioRunModel(
        scenario_id="baseline", status="complete", engine_version="test", plan_version=version
    )
    account = AnnualAccountResultModel(
        year=2026,
        account_id="cash",
        beginning_balance=Decimal("100.00"),
        investment_return=Decimal("1.50"),
        ending_balance=Decimal("101.50"),
        run=run,
    )

    assert household.plans == [plan]
    assert plan.versions == [version]
    assert version.runs == [run]
    assert run.annual_accounts == [account]
    assert account.run.plan_version.plan.household is household


@pytest.mark.parametrize(
    ("model", "constraints"),
    [
        (PlanModel, ("FOREIGN KEY(household_id) REFERENCES households (id) ON DELETE CASCADE",)),
        (PlanVersionModel, ("UNIQUE (plan_id, version_number)", "input_snapshot JSONB NOT NULL")),
        (
            ScenarioRunModel,
            ("FOREIGN KEY(plan_version_id) REFERENCES plan_versions (id) ON DELETE RESTRICT",),
        ),
        (
            AnnualAccountResultModel,
            ("UNIQUE (run_id, year, account_id)", "ending_balance NUMERIC(18, 2) NOT NULL"),
        ),
    ],
)
def test_postgresql_schema_preserves_record_identity_and_precision(model, constraints) -> None:
    ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))

    for constraint in constraints:
        assert constraint in ddl


@pytest.mark.parametrize("raise_during_use", [False, True])
def test_session_dependency_releases_uncommitted_work(monkeypatch, raise_during_use) -> None:
    engine = create_engine("sqlite://")
    monkeypatch.setattr(db_session, "SessionLocal", sessionmaker(bind=engine))
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE pending (id TEXT)"))

        dependency = db_session.get_db_session()
        session = next(dependency)
        session.execute(text("INSERT INTO pending VALUES (:id)"), {"id": "pending-write"})
        assert session.scalar(text("SELECT count(*) FROM pending")) == 1

        if raise_during_use:
            with pytest.raises(RuntimeError, match="request failed"):
                dependency.throw(RuntimeError("request failed"))
        else:
            with pytest.raises(StopIteration):
                next(dependency)

        assert not session.in_transaction()
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM pending")) == 0
    finally:
        engine.dispose()
