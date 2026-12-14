from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import hmac
import os
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.models
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.properties import router as properties_router
from app.config import settings
from app.database import Base, get_db
from app.models.identity import UserRole
from app.models.rate_limit import AbuseRateLimitEvent
from app.models.reference_data import DEFAULT_PROPERTY_CATEGORIES, PropertyCategory
from app.models.user import User
from app.security.sessions import create_user_session


_IP = "198.51.100.10"
_IP_HASH_SECRET = "test-trust-rate-limit-secret-32-bytes"
_IP_DIGEST = hmac.new(
    _IP_HASH_SECRET.encode("utf-8"),
    _IP.encode("ascii"),
    hashlib.sha256,
).hexdigest()
_LISTING_PAYLOAD = {
    "title": "Concurrent listing",
    "price": "250000.00",
    "city": "Lilongwe",
    "property_type": "house",
}


def _postgres_url() -> str:
    url = os.getenv("TRUST_RATE_LIMIT_POSTGRES_TEST_URL")
    if not url:
        pytest.skip(
            "Set TRUST_RATE_LIMIT_POSTGRES_TEST_URL to an isolated local test DB"
        )

    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("The TRUST-06 concurrency database must be on loopback")
    if not parsed.database or not parsed.database.startswith("trust_rate_limit_test"):
        pytest.fail("Use a dedicated database named trust_rate_limit_test*")
    return url


@pytest.fixture
def postgres_environment(monkeypatch):
    monkeypatch.setattr(settings, "REPORT_IP_HASH_SECRET", _IP_HASH_SECRET)
    engine = create_engine(_postgres_url(), pool_size=24, max_overflow=0)
    Base.metadata.drop_all(engine)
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
            request.headers.get("x-test-source-ip", _IP),
            12345,
        )
        return await call_next(request)

    def override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    yield app, session_factory
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _create_user(session_factory, email: str, role: str = "owner") -> tuple[int, str]:
    with session_factory() as db:
        user = User(
            email=email,
            canonical_email=email,
            hashed_password="not-used-in-concurrency-tests",
            full_name="Concurrent User",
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


def _run_concurrent_requests(app, count: int, request_builder):
    barrier = Barrier(count)

    def submit(index: int):
        with TestClient(app) as client:
            barrier.wait(timeout=20)
            response = request_builder(client, index)
            return response.status_code

    with ThreadPoolExecutor(max_workers=count) as executor:
        return list(executor.map(submit, range(count)))


def test_concurrent_registration_attempts_cannot_exceed_ip_limit(
    postgres_environment,
):
    app, session_factory = postgres_environment
    _create_user(
        session_factory,
        email="already-registered@example.test",
        role="seeker",
    )

    def request_builder(client, _):
        return client.post(
            "/api/v1/auth/register",
            json={
                "email": "already-registered@example.test",
                "password": "correct horse battery staple",
            },
            headers={
                "X-Test-Source-IP": _IP,
                "Origin": "http://testserver",
            },
        )

    statuses = _run_concurrent_requests(app, 11, request_builder)

    assert statuses.count(409) == 10
    assert statuses.count(429) == 1
    with session_factory() as db:
        assert (
            db.query(AbuseRateLimitEvent)
            .filter_by(action="registration")
            .count()
            == 10
        )


def test_concurrent_property_creation_cannot_exceed_account_limit(
    postgres_environment,
):
    app, session_factory = postgres_environment
    user_id, token = _create_user(session_factory, "concurrent-owner@example.test")

    def request_builder(client, index: int):
        client.cookies.set("zonse_session", token)
        return client.post(
            "/api/v1/properties",
            json={**_LISTING_PAYLOAD, "title": f"Concurrent listing {index}"},
            headers={
                "X-Test-Source-IP": _IP,
                "Origin": "http://testserver",
            },
        )

    statuses = _run_concurrent_requests(app, 21, request_builder)

    assert statuses.count(201) == 20
    assert statuses.count(429) == 1
    with session_factory() as db:
        assert db.query(AbuseRateLimitEvent).filter_by(
            action="property_creation",
            user_id=user_id,
        ).count() == 20


def test_concurrent_property_creation_ip_limit_is_shared_across_accounts(
    postgres_environment,
):
    app, session_factory = postgres_environment
    seeded_accounts = [
        _create_user(session_factory, f"seeded-owner-{number}@example.test")[0]
        for number in range(3)
    ]
    for user_id, event_count in zip(seeded_accounts, (17, 16, 16)):
        with session_factory() as db:
            db.add_all(
                AbuseRateLimitEvent(
                    action="property_creation",
                    user_id=user_id,
                    source_ip_digest=_IP_DIGEST,
                )
                for _ in range(event_count)
            )
            db.commit()

    new_accounts = [
        _create_user(session_factory, f"racing-owner-{number}@example.test")
        for number in range(2)
    ]

    def request_builder(client, index: int):
        client.cookies.set("zonse_session", new_accounts[index][1])
        return client.post(
            "/api/v1/properties",
            json={**_LISTING_PAYLOAD, "title": f"IP race {index}"},
            headers={
                "X-Test-Source-IP": _IP,
                "Origin": "http://testserver",
            },
        )

    statuses = _run_concurrent_requests(app, 2, request_builder)

    assert statuses.count(201) == 1
    assert statuses.count(429) == 1
    with session_factory() as db:
        assert db.query(AbuseRateLimitEvent).filter_by(
            action="property_creation",
            source_ip_digest=_IP_DIGEST,
        ).count() == 50
