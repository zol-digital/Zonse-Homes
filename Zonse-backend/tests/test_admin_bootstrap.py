from datetime import datetime, timezone
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.api.v1.endpoints.admin import router as admin_router
from app.cli import bootstrap_admin as bootstrap_cli
from app.database import Base
from app.models.admin_bootstrap import AdminBootstrapAudit
from app.models.identity import UserRole
from app.models.user import User
from app.services.admin_bootstrap import AdminBootstrapError, bootstrap_first_admin

_SECRET = "approved-bootstrap-secret-with-at-least-32-bytes"
_OPERATOR = "zonse-deployment-operator"


@pytest.fixture
def bootstrap_environment():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as db:
        accounts = {
            "eligible": User(
                email="bootstrap@example.test",
                canonical_email="bootstrap@example.test",
                hashed_password="not-used-in-bootstrap-tests",
                full_name="Bootstrap Target",
                account_status="active",
                email_verified_at=datetime.now(timezone.utc),
                is_active=True,
            ),
            "unverified": User(
                email="unverified@example.test",
                canonical_email="unverified@example.test",
                hashed_password="not-used-in-bootstrap-tests",
                full_name="Unverified Target",
                account_status="pending_verification",
                email_verified_at=None,
                is_active=True,
            ),
            "disabled": User(
                email="disabled@example.test",
                canonical_email="disabled@example.test",
                hashed_password="not-used-in-bootstrap-tests",
                full_name="Disabled Target",
                account_status="disabled",
                email_verified_at=datetime.now(timezone.utc),
                is_active=False,
            ),
        }
        db.add_all(accounts.values())
        db.commit()
        account_ids = {name: account.id for name, account in accounts.items()}

    yield engine, session_factory, account_ids
    engine.dispose()


def _bootstrap(
    db,
    *,
    email="bootstrap@example.test",
    configured_secret=_SECRET,
    supplied_secret=_SECRET,
    operator_identity=_OPERATOR,
):
    return bootstrap_first_admin(
        db,
        email=email,
        configured_secret=configured_secret,
        supplied_secret=supplied_secret,
        operator_identity=operator_identity,
    )


def test_bootstrap_grants_first_admin_and_records_operator_atomically(
    bootstrap_environment,
):
    _, session_factory, account_ids = bootstrap_environment

    with session_factory() as db:
        audit = _bootstrap(db, email="  BOOTSTRAP@EXAMPLE.TEST ")

    assert audit.id == 1
    assert audit.operator_identity == _OPERATOR
    assert audit.target_user_id == account_ids["eligible"]
    assert audit.created_at is not None
    with session_factory() as db:
        assert db.get(UserRole, (account_ids["eligible"], "admin")) is not None
        assert db.get(AdminBootstrapAudit, 1).target_user_id == account_ids["eligible"]


@pytest.mark.parametrize(
    ("configured_secret", "supplied_secret"),
    [
        (None, _SECRET),
        ("too-short", "too-short"),
        (_SECRET, "incorrect-bootstrap-secret"),
    ],
)
def test_bootstrap_rejects_missing_weak_or_incorrect_secret(
    bootstrap_environment,
    configured_secret,
    supplied_secret,
):
    _, session_factory, account_ids = bootstrap_environment

    with session_factory() as db, pytest.raises(AdminBootstrapError):
        _bootstrap(
            db,
            configured_secret=configured_secret,
            supplied_secret=supplied_secret,
        )

    with session_factory() as db:
        assert db.get(UserRole, (account_ids["eligible"], "admin")) is None
        assert db.get(AdminBootstrapAudit, 1) is None


@pytest.mark.parametrize(
    "operator_identity",
    [None, "", " \t ", "invalid\nidentity", "x" * 256],
)
def test_bootstrap_rejects_missing_or_invalid_operator_identity(
    bootstrap_environment,
    operator_identity,
):
    _, session_factory, account_ids = bootstrap_environment

    with session_factory() as db, pytest.raises(AdminBootstrapError):
        _bootstrap(db, operator_identity=operator_identity)

    with session_factory() as db:
        assert db.get(UserRole, (account_ids["eligible"], "admin")) is None
        assert db.get(AdminBootstrapAudit, 1) is None


@pytest.mark.parametrize(
    "email",
    [
        "missing@example.test",
        "unverified@example.test",
        "disabled@example.test",
        "not-an-email",
    ],
)
def test_bootstrap_rejects_missing_or_ineligible_target(
    bootstrap_environment,
    email,
):
    _, session_factory, account_ids = bootstrap_environment

    with session_factory() as db, pytest.raises(AdminBootstrapError):
        _bootstrap(db, email=email)

    with session_factory() as db:
        assert db.get(UserRole, (account_ids["eligible"], "admin")) is None
        assert db.get(UserRole, (account_ids["unverified"], "admin")) is None
        assert db.get(UserRole, (account_ids["disabled"], "admin")) is None
        assert db.get(AdminBootstrapAudit, 1) is None


def test_bootstrap_is_one_time_and_cannot_reprovision_an_admin(
    bootstrap_environment,
):
    _, session_factory, account_ids = bootstrap_environment

    with session_factory() as db:
        _bootstrap(db)

    with session_factory() as db, pytest.raises(
        AdminBootstrapError,
        match="already used",
    ):
        _bootstrap(db, email="unverified@example.test")

    with session_factory() as db:
        assert db.get(UserRole, (account_ids["eligible"], "admin")) is not None
        assert db.get(UserRole, (account_ids["unverified"], "admin")) is None
        assert db.query(AdminBootstrapAudit).count() == 1


def test_bootstrap_refuses_existing_admin_without_audit_marker(
    bootstrap_environment,
):
    _, session_factory, account_ids = bootstrap_environment
    with session_factory() as db:
        db.add(UserRole(user_id=account_ids["eligible"], role="admin"))
        db.commit()

    with session_factory() as db, pytest.raises(
        AdminBootstrapError,
        match="administrator already exists",
    ):
        _bootstrap(db)

    with session_factory() as db:
        assert db.get(AdminBootstrapAudit, 1) is None


def test_bootstrap_role_and_audit_insert_roll_back_together(
    bootstrap_environment,
):
    _, session_factory, account_ids = bootstrap_environment

    def fail_commit(_session):
        raise SQLAlchemyError("simulated commit failure")

    event.listen(Session, "before_commit", fail_commit)
    try:
        with session_factory() as db, pytest.raises(SQLAlchemyError):
            _bootstrap(db)
    finally:
        event.remove(Session, "before_commit", fail_commit)

    with session_factory() as db:
        assert db.get(UserRole, (account_ids["eligible"], "admin")) is None
        assert db.get(AdminBootstrapAudit, 1) is None


def test_operator_cli_prompts_secret_and_uses_configured_operator_identity(
    bootstrap_environment,
    monkeypatch,
    capsys,
):
    _, session_factory, account_ids = bootstrap_environment
    configured_operator = f" {_OPERATOR} "
    monkeypatch.setenv("ADMIN_BOOTSTRAP_SECRET", _SECRET)
    monkeypatch.setenv("ZONSE_BOOTSTRAP_OPERATOR_ID", configured_operator)
    monkeypatch.setattr(bootstrap_cli, "SessionLocal", session_factory)
    monkeypatch.setattr(bootstrap_cli.getpass, "getpass", lambda _: _SECRET)

    assert bootstrap_cli.main(["bootstrap@example.test"]) == 0
    captured = capsys.readouterr()
    assert "bootstrap secret" not in captured.out.lower()
    assert _SECRET not in captured.out
    assert os.getenv("ADMIN_BOOTSTRAP_SECRET") is None

    with session_factory() as db:
        audit = db.get(AdminBootstrapAudit, 1)
        assert audit.operator_identity == configured_operator
        assert audit.target_user_id == account_ids["eligible"]


@pytest.mark.parametrize(
    "operator_identity",
    [None, "", " \t ", "invalid\nidentity"],
)
def test_operator_cli_fails_closed_before_secret_prompt_for_invalid_identity(
    bootstrap_environment,
    monkeypatch,
    capsys,
    operator_identity,
):
    _, session_factory, _ = bootstrap_environment
    monkeypatch.setenv("ADMIN_BOOTSTRAP_SECRET", _SECRET)
    if operator_identity is None:
        monkeypatch.delenv("ZONSE_BOOTSTRAP_OPERATOR_ID", raising=False)
    else:
        monkeypatch.setenv("ZONSE_BOOTSTRAP_OPERATOR_ID", operator_identity)
    monkeypatch.setattr(bootstrap_cli, "SessionLocal", session_factory)
    monkeypatch.setattr(
        bootstrap_cli.getpass,
        "getpass",
        lambda _: pytest.fail("The secret prompt must not run"),
    )

    assert bootstrap_cli.main(["bootstrap@example.test"]) == 1
    assert "ZONSE_BOOTSTRAP_OPERATOR_ID" in capsys.readouterr().err


def test_bootstrap_is_not_exposed_as_an_api_endpoint(bootstrap_environment):
    app = FastAPI()
    app.include_router(admin_router, prefix="/api/v1")
    paths = TestClient(app).get("/openapi.json").json()["paths"]

    assert not any("bootstrap" in path.lower() for path in paths)
