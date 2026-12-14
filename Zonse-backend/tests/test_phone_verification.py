from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.users import router as users_router
from app.config import settings
from app.database import Base, get_db
from app.models.action_token import UserActionToken
from app.models.user import User
from app.security.phone_delivery import (
    MemoryPhoneDelivery,
    UnconfiguredPhoneDelivery,
    get_phone_delivery,
)
from app.security.sessions import create_user_session


@pytest.fixture
def phone_verification_environment(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_COOKIE_NAME", "zonse_session")
    monkeypatch.setattr(settings, "SESSION_LIFETIME_SECONDS", 86400)
    monkeypatch.setattr(settings, "SESSION_COOKIE_SAMESITE", "lax")
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "SESSION_CSRF_TRUSTED_ORIGINS", ())
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        db.add_all(
            [
                User(
                    id=1,
                    email="phone-user@example.test",
                    hashed_password="private-hash",
                    account_status="active",
                    email_verified_at=datetime.now(timezone.utc),
                ),
                User(
                    id=2,
                    email="other-user@example.test",
                    hashed_password="private-hash",
                    account_status="active",
                    email_verified_at=datetime.now(timezone.utc),
                ),
            ]
        )
        db.commit()

    application = FastAPI()
    application.include_router(auth_router, prefix="/api/v1")
    application.include_router(users_router, prefix="/api/v1")

    def override_get_db():
        with session_factory() as db:
            yield db

    delivery = MemoryPhoneDelivery()
    application.dependency_overrides[get_db] = override_get_db
    application.dependency_overrides[get_phone_delivery] = lambda: delivery
    try:
        with TestClient(application) as client:
            yield client, session_factory, delivery, application
    finally:
        application.dependency_overrides.clear()
        engine.dispose()


def _session_token(session_factory, user_id: int) -> str:
    with session_factory() as db:
        token, _ = create_user_session(db, user_id=user_id)
        return token


def _authenticate(client: TestClient, token: str) -> None:
    client.cookies.set(settings.SESSION_COOKIE_NAME, token)
    client.headers.update({"Origin": "http://testserver"})


def test_phone_verification_updates_only_after_one_time_token_confirmation(
    phone_verification_environment,
):
    client, session_factory, delivery, _ = phone_verification_environment
    token = _session_token(session_factory, 1)

    assert (
        client.post(
            "/api/v1/auth/phone-verification/request",
            json={"phone_number": "+265 991 000 001"},
        ).status_code
        == 401
    )
    _authenticate(client, token)
    response = client.post(
        "/api/v1/auth/phone-verification/request",
        json={"phone_number": "+265 991 000 001"},
    )
    assert response.status_code == 202
    assert len(delivery.messages) == 1
    sent_code = delivery.messages[0].body.rsplit(" ", 1)[-1].rstrip(".")

    with session_factory() as db:
        user = db.get(User, 1)
        action_token = db.query(UserActionToken).one()
        assert user.phone_number == "+265 991 000 001"
        assert user.phone_verified_at is None
        assert action_token.target_phone_number == user.phone_number
        assert sent_code not in action_token.token_digest
        assert action_token.token_digest != sent_code

    confirmation = client.post(
        "/api/v1/auth/phone-verification/confirm",
        json={"token": sent_code},
    )
    assert confirmation.status_code == 200
    assert confirmation.json()["message"] == "Phone verified"
    assert (
        client.post(
            "/api/v1/auth/phone-verification/confirm",
            json={"token": sent_code},
        ).status_code
        == 400
    )

    with session_factory() as db:
        user = db.get(User, 1)
        action_token = db.query(UserActionToken).one()
        assert user.phone_verified_at is not None
        assert action_token.consumed_at is not None


def test_phone_token_is_bound_to_account_and_the_requested_number(
    phone_verification_environment,
):
    client, session_factory, delivery, application = phone_verification_environment
    _authenticate(client, _session_token(session_factory, 1))
    assert client.post(
        "/api/v1/auth/phone-verification/request",
        json={"phone_number": "+265 991 000 002"},
    ).status_code == 202
    sent_code = delivery.messages[0].body.rsplit(" ", 1)[-1].rstrip(".")

    _authenticate(client, _session_token(session_factory, 2))
    assert (
        client.post(
            "/api/v1/auth/phone-verification/confirm",
            json={"token": sent_code},
        ).status_code
        == 400
    )

    _authenticate(client, _session_token(session_factory, 1))
    assert client.patch(
        "/api/v1/users/me",
        json={"phone_number": "+265 991 000 003"},
    ).status_code == 200
    assert (
        client.post(
            "/api/v1/auth/phone-verification/confirm",
            json={"token": sent_code},
        ).status_code
        == 400
    )
    with session_factory() as db:
        assert db.get(User, 1).phone_verified_at is None
    assert application


def test_phone_verification_fails_closed_without_delivery_provider(
    phone_verification_environment,
):
    client, session_factory, _, application = phone_verification_environment
    application.dependency_overrides[get_phone_delivery] = UnconfiguredPhoneDelivery
    _authenticate(client, _session_token(session_factory, 1))

    response = client.post(
        "/api/v1/auth/phone-verification/request",
        json={"phone_number": "+265 991 000 004"},
    )

    assert response.status_code == 503
    with session_factory() as db:
        assert db.get(User, 1).phone_number is None
        assert db.query(UserActionToken).count() == 0


@pytest.mark.parametrize("phone_number", ["", " " * 2, "x" * 33])
def test_phone_verification_rejects_invalid_phone_input(
    phone_verification_environment,
    phone_number,
):
    client, session_factory, _, _ = phone_verification_environment
    _authenticate(client, _session_token(session_factory, 1))

    response = client.post(
        "/api/v1/auth/phone-verification/request",
        json={"phone_number": phone_number},
    )

    assert response.status_code == 422
    with session_factory() as db:
        assert db.get(User, 1).phone_number is None
        assert db.query(UserActionToken).count() == 0
