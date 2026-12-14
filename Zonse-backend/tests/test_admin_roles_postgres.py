from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.models
from app.api.v1.endpoints.admin import router as admin_router
from app.config import settings
from app.database import Base, get_db
from app.models.admin_audit import AdminActionLog
from app.models.identity import UserRole
from app.models.user import User
from app.security.sessions import create_user_session


def _postgres_url() -> str:
    url = os.getenv("ADMIN_ROLES_POSTGRES_TEST_URL")
    if not url:
        pytest.skip(
            "Set ADMIN_ROLES_POSTGRES_TEST_URL to a dedicated local test DB"
        )

    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("The admin-role concurrency database must be on loopback")
    if not parsed.database or not parsed.database.startswith("admin_roles_test"):
        pytest.fail("Use a dedicated database named admin_roles_test*")
    return url


@pytest.fixture
def postgres_admin_environment(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_COOKIE_NAME", "zonse_session")
    monkeypatch.setattr(settings, "SESSION_LIFETIME_SECONDS", 86400)
    monkeypatch.setattr(settings, "SESSION_COOKIE_SAMESITE", "lax")
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "SESSION_CSRF_TRUSTED_ORIGINS", ())
    engine = create_engine(_postgres_url(), pool_size=8, max_overflow=0)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as db:
        accounts = []
        for index in range(2):
            user = User(
                email=f"admin-race-{index}@example.test",
                canonical_email=f"admin-race-{index}@example.test",
                hashed_password="not-used-in-admin-race-tests",
                full_name="Admin Race",
                account_status="active",
                email_verified_at=datetime.now(timezone.utc),
                is_active=True,
            )
            db.add(user)
            db.flush()
            db.add(UserRole(user_id=user.id, role="admin"))
            accounts.append(user)
        db.commit()
        account_ids = [account.id for account in accounts]

    tokens = []
    for account_id in account_ids:
        with session_factory() as db:
            token, _ = create_user_session(db, user_id=account_id)
            tokens.append(token)

    app = FastAPI()
    app.include_router(admin_router, prefix="/api/v1")

    def override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    yield app, session_factory, account_ids, tokens
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_concurrent_admin_role_removals_preserve_an_active_administrator(
    postgres_admin_environment,
):
    app, session_factory, account_ids, tokens = postgres_admin_environment
    barrier = Barrier(2)

    def remove_admin(index: int) -> int:
        with TestClient(app) as client:
            client.cookies.set("zonse_session", tokens[index])
            barrier.wait(timeout=20)
            response = client.delete(
                f"/api/v1/admin/accounts/{account_ids[1 - index]}/roles/admin",
                headers={"Origin": "http://testserver"},
            )
            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(remove_admin, range(2)))

    assert statuses.count(200) == 1
    assert sum(status in {403, 409} for status in statuses) == 1
    with session_factory() as db:
        active_admins = db.query(UserRole).filter_by(role="admin").count()
        audit_entries = db.query(AdminActionLog).filter_by(
            action="remove_role"
        ).count()
        assert active_admins == 1
        assert audit_entries == 1
