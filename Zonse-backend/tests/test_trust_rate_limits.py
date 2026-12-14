from datetime import datetime, timedelta, timezone
import hashlib
import hmac

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.properties import router as properties_router
from app.config import settings
from app.database import Base, get_db
from app.models.identity import UserRole
from app.models.property import Property
from app.models.rate_limit import AbuseRateLimitEvent
from app.models.reference_data import DEFAULT_PROPERTY_CATEGORIES, PropertyCategory
from app.models.user import User
from app.security.sessions import create_user_session


_COOKIE_NAME = "zonse_session"
_IP_HASH_SECRET = "test-trust-rate-limit-secret-32-bytes"
_DEFAULT_IP = "198.51.100.10"
_REGISTRATION_PAYLOAD = {
    "email": "duplicate@example.test",
    "password": "correct horse battery staple",
}
_LISTING_PAYLOAD = {
    "title": "Trust-limit listing",
    "price": "250000.00",
    "city": "Lilongwe",
    "property_type": "house",
}


@pytest.fixture
def trust_rate_limit_environment(monkeypatch):
    monkeypatch.setattr(settings, "SESSION_COOKIE_NAME", _COOKIE_NAME)
    monkeypatch.setattr(settings, "SESSION_LIFETIME_SECONDS", 86400)
    monkeypatch.setattr(settings, "SESSION_COOKIE_SAMESITE", "lax")
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "SESSION_CSRF_TRUSTED_ORIGINS", ())
    monkeypatch.setattr(settings, "REPORT_IP_HASH_SECRET", _IP_HASH_SECRET)

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(connection, _):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        db.add_all(
            PropertyCategory(slug=slug, name=name)
            for slug, name in DEFAULT_PROPERTY_CATEGORIES.items()
        )
        db.commit()

    app = FastAPI()
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(properties_router, prefix="/api/v1")

    @app.middleware("http")
    async def set_test_client_ip(request, call_next):
        request.scope["client"] = (
            request.headers.get("x-test-source-ip", _DEFAULT_IP),
            12345,
        )
        return await call_next(request)

    def override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, session_factory

    app.dependency_overrides.clear()
    engine.dispose()


def _create_user(session_factory, *, email: str, role: str = "owner") -> tuple[int, str]:
    with session_factory() as db:
        user = User(
            email=email,
            canonical_email=email,
            hashed_password="not-used-in-trust-rate-limit-tests",
            full_name="Example User",
            account_status="active",
            email_verified_at=datetime.now(timezone.utc),
            is_active=True,
        )
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role=role))
        db.commit()
        user_id = user.id

    with session_factory() as db:
        token, _ = create_user_session(db, user_id=user_id)
    return user_id, token


def _authenticate(client, token: str) -> None:
    client.cookies.set(_COOKIE_NAME, token)
    client.headers.update({"Origin": "http://testserver"})


def _request_headers(ip: str = _DEFAULT_IP, *, forwarded_for: str | None = None):
    headers = {
        "X-Test-Source-IP": ip,
        "Origin": "http://testserver",
    }
    if forwarded_for is not None:
        headers["X-Forwarded-For"] = forwarded_for
    return headers


def _register(client, *, email: str, headers=None):
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": _REGISTRATION_PAYLOAD["password"]},
        headers=headers or _request_headers(),
    )


def _create_property(client, *, title: str, headers=None):
    return client.post(
        "/api/v1/properties",
        json={**_LISTING_PAYLOAD, "title": title},
        headers=headers or _request_headers(),
    )


def _ip_digest(ip: str) -> str:
    return hmac.new(
        _IP_HASH_SECRET.encode("utf-8"),
        ip.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _seed_event(
    session_factory,
    *,
    action: str,
    ip: str,
    user_id: int | None = None,
    created_at: datetime | None = None,
) -> None:
    with session_factory() as db:
        db.add(
            AbuseRateLimitEvent(
                action=action,
                user_id=user_id,
                source_ip_digest=_ip_digest(ip),
                created_at=created_at or datetime.now(timezone.utc),
            )
        )
        db.commit()


def _event_count(session_factory, action: str) -> int:
    with session_factory() as db:
        return db.scalar(
            select(func.count(AbuseRateLimitEvent.id)).where(
                AbuseRateLimitEvent.action == action
            )
        )


def test_registration_counts_authenticated_and_failed_attempts_and_limits_by_ip(
    trust_rate_limit_environment,
):
    client, session_factory = trust_rate_limit_environment

    accepted = _register(client, email="duplicate@example.test")
    assert accepted.status_code == 201
    user_id = accepted.json()["id"]
    with session_factory() as db:
        user = db.get(User, user_id)
        user.account_status = "active"
        user.email_verified_at = datetime.now(timezone.utc)
        db.commit()
        token, _ = create_user_session(db, user_id=user_id)
    _authenticate(client, token)

    for _ in range(9):
        duplicate = _register(client, email="DUPLICATE@example.test")
        assert duplicate.status_code == 409

    limited = _register(
        client,
        email="another@example.test",
        headers=_request_headers(forwarded_for="198.51.100.11"),
    )
    assert limited.status_code == 429
    assert 1 <= int(limited.headers["Retry-After"]) <= 3600
    assert _event_count(session_factory, "registration") == 10

    other_ip = _register(
        client,
        email="another@example.test",
        headers=_request_headers("198.51.100.11"),
    )
    assert other_ip.status_code == 201

    with session_factory() as db:
        events = db.execute(
            select(AbuseRateLimitEvent).where(
                AbuseRateLimitEvent.action == "registration"
            )
        ).scalars()
        assert {item.source_ip_digest for item in events} == {
            _ip_digest(_DEFAULT_IP),
            _ip_digest("198.51.100.11"),
        }
        assert all(_DEFAULT_IP not in item.source_ip_digest for item in events)


def test_registration_rolling_window_allows_attempts_after_events_expire(
    trust_rate_limit_environment,
):
    client, session_factory = trust_rate_limit_environment
    _create_user(session_factory, email="duplicate@example.test", role="seeker")
    expired = datetime.now(timezone.utc) - timedelta(hours=1, seconds=1)

    for _ in range(10):
        _seed_event(
            session_factory,
            action="registration",
            ip=_DEFAULT_IP,
            created_at=expired,
        )

    response = _register(client, email="DUPLICATE@example.test")

    assert response.status_code == 409
    assert _event_count(session_factory, "registration") == 11


def test_property_account_limit_and_independent_account_ip(
    trust_rate_limit_environment,
):
    client, session_factory = trust_rate_limit_environment
    owner_id, owner_token = _create_user(
        session_factory,
        email="property-owner@example.test",
    )
    _authenticate(client, owner_token)

    for number in range(20):
        response = _create_property(client, title=f"Owner listing {number}")
        assert response.status_code == 201

    limited = _create_property(client, title="Owner listing 21")
    assert limited.status_code == 429
    assert 1 <= int(limited.headers["Retry-After"]) <= 86400

    different_ip_same_owner = _create_property(
        client,
        title="Different IP, same owner",
        headers=_request_headers("198.51.100.11"),
    )
    assert different_ip_same_owner.status_code == 429

    other_owner_id, other_owner_token = _create_user(
        session_factory,
        email="other-property-owner@example.test",
    )
    _authenticate(client, other_owner_token)
    independent_account = _create_property(
        client,
        title="Independent account",
    )
    assert independent_account.status_code == 201

    with session_factory() as db:
        assert db.scalar(
            select(func.count(Property.id)).where(Property.owner_id == owner_id)
        ) == 20
        assert db.scalar(
            select(func.count(Property.id)).where(Property.owner_id == other_owner_id)
        ) == 1


def test_property_ip_limit_aggregates_accounts_and_ignores_forwarded_headers(
    trust_rate_limit_environment,
):
    client, session_factory = trust_rate_limit_environment
    accounts = [
        _create_user(session_factory, email=f"ip-owner-{number}@example.test")
        for number in range(5)
    ]
    for user_id, _ in accounts[:3]:
        for _ in range(17 if user_id == accounts[0][0] else 16):
            _seed_event(
                session_factory,
                action="property_creation",
                ip=_DEFAULT_IP,
                user_id=user_id,
            )

    _authenticate(client, accounts[3][1])
    fiftieth = _create_property(client, title="Fiftieth creation")
    assert fiftieth.status_code == 201

    _authenticate(client, accounts[4][1])
    limited = _create_property(
        client,
        title="Fifty-first creation",
        headers=_request_headers(forwarded_for="198.51.100.11"),
    )
    assert limited.status_code == 429
    assert 1 <= int(limited.headers["Retry-After"]) <= 86400
    assert _event_count(session_factory, "property_creation") == 50

    independent_ip = _create_property(
        client,
        title="Independent source IP",
        headers=_request_headers(
            "198.51.100.11",
            forwarded_for=_DEFAULT_IP,
        ),
    )
    assert independent_ip.status_code == 201


def test_property_rolling_window_and_authorization_behavior(
    trust_rate_limit_environment,
):
    client, session_factory = trust_rate_limit_environment
    owner_id, owner_token = _create_user(
        session_factory,
        email="rolling-owner@example.test",
    )
    stale = datetime.now(timezone.utc) - timedelta(hours=24, seconds=1)
    for _ in range(20):
        _seed_event(
            session_factory,
            action="property_creation",
            ip=_DEFAULT_IP,
            user_id=owner_id,
            created_at=stale,
        )

    _, seeker_token = _create_user(
        session_factory,
        email="seeker@example.test",
        role="seeker",
    )
    _authenticate(client, seeker_token)
    forbidden = _create_property(client, title="Unauthorized creation")
    assert forbidden.status_code == 403
    assert _event_count(session_factory, "property_creation") == 20

    _authenticate(client, owner_token)
    allowed = _create_property(client, title="Expired events no longer count")
    assert allowed.status_code == 201
    assert _event_count(session_factory, "property_creation") == 21

    with session_factory() as db:
        assert db.scalar(
            select(func.count(Property.id)).where(Property.owner_id == owner_id)
        ) == 1
