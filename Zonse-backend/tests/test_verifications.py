from datetime import datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.identity import (
    BusinessVerification,
    BusinessVerificationReview,
    Organization,
    UserRole,
    VerificationDocument,
    VerificationSubmission,
)
from app.models.property import Property, PropertyStatus
from app.models.user import User
from app.models.verification import VerificationReview
from app.security.sessions import create_user_session


@pytest.fixture
def verification_environment(monkeypatch):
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

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(connection, _):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        accounts = {
            "admin": User(
                id=1,
                email="verification-admin@example.test",
                hashed_password="private-admin-hash",
                account_status="active",
                email_verified_at=now,
            ),
            "moderator": User(
                id=2,
                email="verification-moderator@example.test",
                hashed_password="private-moderator-hash",
                account_status="active",
                email_verified_at=now,
            ),
            "agent": User(
                id=3,
                email="verification-agent@example.test",
                hashed_password="private-agent-hash",
                account_status="active",
                email_verified_at=now,
            ),
            "owner": User(
                id=4,
                email="verification-owner@example.test",
                hashed_password="private-owner-hash",
                account_status="active",
                email_verified_at=now,
            ),
        }
        db.add_all(accounts.values())
        db.flush()
        db.add_all(
            [
                UserRole(user_id=accounts["admin"].id, role="admin"),
                UserRole(user_id=accounts["moderator"].id, role="moderator"),
                UserRole(user_id=accounts["agent"].id, role="agent"),
                UserRole(user_id=accounts["owner"].id, role="owner"),
            ]
        )
        listing = Property(
            id=1,
            title="Reviewed house",
            description="A property for verification review",
            price=Decimal("1000.00"),
            currency="MWK",
            city="Lilongwe",
            property_type="house",
            intent="sale",
            floor_area_unit="sqm",
            land_area_unit="sqm",
            amenities=[],
            utilities=[],
            owner_id=accounts["owner"].id,
            status=PropertyStatus.PUBLISHED.value,
        )
        organization = Organization(
            id=1,
            registered_business_name="Example Agency",
            business_type="agency",
            registration_number="REG-100",
            country_of_registration="MW",
            business_contact_email="agency@example.test",
            account_status="active",
        )
        db.add_all([listing, organization])
        db.flush()
        submission = VerificationSubmission(
            id=1,
            organization_id=organization.id,
            submitted_by_user_id=accounts["agent"].id,
        )
        db.add(submission)
        db.flush()
        document = VerificationDocument(
            id=1,
            submission_id=submission.id,
            document_type="business-registration",
            private_storage_ref="private/business-registration-001",
        )
        db.add(document)
        db.commit()
        account_ids = {name: account.id for name, account in accounts.items()}

    def override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, session_factory, account_ids
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _session_token(session_factory, user_id: int) -> str:
    with session_factory() as db:
        token, _ = create_user_session(db, user_id=user_id)
        return token


def _authenticate(client: TestClient, token: str) -> None:
    client.cookies.set(settings.SESSION_COOKIE_NAME, token)
    client.headers.update({"Origin": "http://testserver"})


def test_property_verification_reviews_are_admin_only_and_audited(
    verification_environment,
):
    client, session_factory, account_ids = verification_environment
    payload = {
        "check_type": "property_title",
        "decision": "reviewed",
        "evidence_references": ["private/title-record-001"],
        "reason": "Title documents reviewed within the stated scope",
    }

    assert client.post("/api/v1/admin/verifications/properties/1", json=payload).status_code == 401

    _authenticate(client, _session_token(session_factory, account_ids["moderator"]))
    assert (
        client.post("/api/v1/admin/verifications/properties/1", json=payload).status_code
        == 403
    )

    _authenticate(client, _session_token(session_factory, account_ids["admin"]))
    response = client.post("/api/v1/admin/verifications/properties/1", json=payload)
    assert response.status_code == 201
    assert response.json()["check_type"] == "property_title"
    assert "evidence_references" not in response.json()
    assert "reason" not in response.json()

    history = client.get("/api/v1/admin/verifications/properties/1")
    assert history.status_code == 200
    assert history.json()[0]["evidence_references"] == ["private/title-record-001"]
    assert history.json()[0]["reason"] == payload["reason"]

    with session_factory() as db:
        review = db.query(VerificationReview).one()
        assert review.reviewer_user_id == account_ids["admin"]
        assert review.subject_fingerprint == db.get(Property, 1).verification_fingerprint()


@pytest.mark.parametrize(
    "payload",
    [
        {
            "check_type": "property_ownership",
            "decision": "reviewed",
            "evidence_references": [],
            "reason": "No evidence was supplied",
        },
        {
            "check_type": "property_ownership",
            "decision": "reviewed",
            "evidence_references": ["https://public.example.test/title.pdf"],
            "reason": "Evidence must not be a public URL",
        },
        {
            "check_type": "agent_identity",
            "decision": "reviewed",
            "evidence_references": ["private/agent-id"],
            "reason": "The check type must match the subject",
        },
    ],
)
def test_verification_request_rejects_missing_or_mis_scoped_evidence(
    verification_environment,
    payload,
):
    client, session_factory, account_ids = verification_environment
    _authenticate(client, _session_token(session_factory, account_ids["admin"]))

    response = client.post("/api/v1/admin/verifications/properties/1", json=payload)

    assert response.status_code == 422
    with session_factory() as db:
        assert db.query(VerificationReview).count() == 0


def test_agent_identity_review_requires_agent_role_and_keeps_rejection_audited(
    verification_environment,
):
    client, session_factory, account_ids = verification_environment
    _authenticate(client, _session_token(session_factory, account_ids["admin"]))

    response = client.post(
        f"/api/v1/admin/verifications/agents/{account_ids['owner']}",
        json={
            "check_type": "agent_identity",
            "decision": "reviewed",
            "evidence_references": ["private/agent-id"],
            "reason": "Identity evidence reviewed",
        },
    )
    assert response.status_code == 404

    first = client.post(
        f"/api/v1/admin/verifications/agents/{account_ids['agent']}",
        json={
            "check_type": "agent_identity",
            "decision": "reviewed",
            "evidence_references": ["private/agent-id"],
            "reason": "Identity evidence reviewed",
        },
    )
    assert first.status_code == 201
    second = client.post(
        f"/api/v1/admin/verifications/agents/{account_ids['agent']}",
        json={
            "check_type": "agent_identity",
            "decision": "revoked",
            "reason": "Review withdrawn after new information",
        },
    )
    assert second.status_code == 201
    with session_factory() as db:
        reviews = (
            db.query(VerificationReview)
            .filter_by(user_id=account_ids["agent"])
            .order_by(VerificationReview.id)
            .all()
        )
        assert [review.decision for review in reviews] == ["reviewed", "revoked"]


def test_business_certification_requires_reviewed_submission_evidence(
    verification_environment,
):
    client, session_factory, account_ids = verification_environment
    _authenticate(client, _session_token(session_factory, account_ids["admin"]))

    submissions = client.get(
        "/api/v1/admin/verifications/businesses/1/submissions"
    )
    assert submissions.status_code == 200
    assert (
        submissions.json()[0]["documents"][0]["private_storage_ref"]
        == "private/business-registration-001"
    )

    response = client.post(
        "/api/v1/admin/verifications/businesses/1",
        json={
            "decision": "certify",
            "submission_id": 1,
            "evidence_document_ids": [1],
            "reason": "Business certification evidence reviewed",
        },
    )
    assert response.status_code == 201
    assert response.json()["new_status"] == "certified"
    assert "reason" not in response.json()
    assert "private_storage_ref" not in response.json()

    with session_factory() as db:
        verification = db.query(BusinessVerification).one()
        review = db.query(BusinessVerificationReview).one()
        document = db.query(VerificationDocument).one()
        submission = db.query(VerificationSubmission).one()
        assert verification.current_status == "certified"
        assert review.reviewer_user_id == account_ids["admin"]
        assert review.reason == "Business certification evidence reviewed"
        assert document.document_status == "accepted"
        assert submission.submission_status == "approved"


def test_business_certification_submission_and_documents_must_match(
    verification_environment,
):
    client, session_factory, account_ids = verification_environment
    _authenticate(client, _session_token(session_factory, account_ids["admin"]))

    response = client.post(
        "/api/v1/admin/verifications/businesses/1",
        json={
            "decision": "certify",
            "submission_id": 1,
            "evidence_document_ids": [999],
            "reason": "Unrelated evidence cannot be used",
        },
    )
    assert response.status_code == 422
    with session_factory() as db:
        assert db.query(BusinessVerification).count() == 0
        assert db.query(BusinessVerificationReview).count() == 0
