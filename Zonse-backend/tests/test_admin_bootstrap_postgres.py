from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from threading import Barrier

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.models
from app.database import Base
from app.models.admin_bootstrap import AdminBootstrapAudit
from app.models.identity import UserRole
from app.models.user import User
from app.services.admin_bootstrap import (
    AdminBootstrapError,
    bootstrap_first_admin,
)

_SECRET = "approved-bootstrap-secret-with-at-least-32-bytes"
_OPERATOR = "deployment-node\\operator"


def _postgres_url() -> str:
    url = os.getenv("ADMIN_BOOTSTRAP_POSTGRES_TEST_URL")
    if not url:
        pytest.skip(
            "Set ADMIN_BOOTSTRAP_POSTGRES_TEST_URL to a dedicated local test DB"
        )

    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("The admin-bootstrap concurrency database must be on loopback")
    if not parsed.database or not parsed.database.startswith("admin_bootstrap_test"):
        pytest.fail("Use a dedicated database named admin_bootstrap_test*")
    return url


@pytest.fixture
def postgres_bootstrap_environment():
    engine = create_engine(_postgres_url(), pool_size=4, max_overflow=0)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as db:
        accounts = []
        for index in range(2):
            user = User(
                email=f"bootstrap-race-{index}@example.test",
                canonical_email=f"bootstrap-race-{index}@example.test",
                hashed_password="not-used-in-admin-bootstrap-race-tests",
                full_name="Bootstrap Race Target",
                account_status="active",
                email_verified_at=datetime.now(timezone.utc),
                is_active=True,
            )
            db.add(user)
            db.flush()
            accounts.append(user)
        db.commit()
        targets = [(account.id, account.email) for account in accounts]

    yield session_factory, targets
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_concurrent_bootstrap_commands_create_only_one_admin_and_audit(
    postgres_bootstrap_environment,
):
    session_factory, targets = postgres_bootstrap_environment
    barrier = Barrier(2)

    def attempt(target: tuple[int, str]) -> str:
        user_id, email = target
        barrier.wait(timeout=20)
        with session_factory() as db:
            try:
                audit = bootstrap_first_admin(
                    db,
                    email=email,
                    configured_secret=_SECRET,
                    supplied_secret=_SECRET,
                    operator_identity=_OPERATOR,
                )
                assert audit.target_user_id == user_id
                return "created"
            except AdminBootstrapError:
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, targets))

    assert outcomes.count("created") == 1
    assert outcomes.count("rejected") == 1
    with session_factory() as db:
        admins = db.query(UserRole).filter_by(role="admin").all()
        audit_records = db.query(AdminBootstrapAudit).all()
        assert len(admins) == 1
        assert len(audit_records) == 1
        assert audit_records[0].operator_identity == _OPERATOR
        assert audit_records[0].target_user_id == admins[0].user_id
