from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os
from threading import Barrier

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.models
from app.database import Base
from app.models.property import Property, PropertyStatus
from app.models.user import User
from app.models.verification import VerificationReview
from app.schemas.verification import VerificationDecisionRequest
from app.api.v1.endpoints.verifications import review_property_verification


def _postgres_url() -> str:
    url = os.getenv("VERIFICATION_POSTGRES_TEST_URL")
    if not url:
        pytest.skip(
            "Set VERIFICATION_POSTGRES_TEST_URL to a dedicated local test DB"
        )

    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Verification concurrency database must be on loopback")
    if not parsed.database or not parsed.database.startswith("verification_test"):
        pytest.fail("Use a dedicated database named verification_test*")
    return url


@pytest.fixture
def postgres_verification_environment():
    engine = create_engine(_postgres_url(), pool_size=4, max_overflow=0)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as db:
        reviewer = User(
            id=1,
            email="verification-reviewer@example.test",
            hashed_password="not-used-in-verification-concurrency-tests",
        )
        owner = User(
            id=2,
            email="verification-owner@example.test",
            hashed_password="not-used-in-verification-concurrency-tests",
        )
        db.add_all([reviewer, owner])
        db.flush()
        db.add(
            Property(
                id=1,
                title="Concurrency test listing",
                price=Decimal("1000.00"),
                currency="MWK",
                city="Lilongwe",
                property_type="house",
                intent="sale",
                floor_area_unit="sqm",
                land_area_unit="sqm",
                amenities=[],
                utilities=[],
                owner_id=owner.id,
                status=PropertyStatus.PUBLISHED.value,
            )
        )
        db.commit()

    yield session_factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_concurrent_verification_decisions_append_complete_audit_history(
    postgres_verification_environment,
):
    session_factory = postgres_verification_environment
    barrier = Barrier(2)

    def review(decision: str) -> int:
        barrier.wait(timeout=20)
        with session_factory() as db:
            row = review_property_verification(
                property_id=1,
                payload=VerificationDecisionRequest(
                    check_type="property_ownership",
                    decision=decision,
                    evidence_references=(
                        ["private/ownership-evidence"]
                        if decision == "reviewed"
                        else []
                    ),
                    reason=f"Concurrent {decision} review",
                ),
                actor=db.get(User, 1),
                db=db,
            )
            return row.id

    with ThreadPoolExecutor(max_workers=2) as executor:
        created_ids = list(executor.map(review, ("reviewed", "revoked")))

    with session_factory() as db:
        reviews = list(
            db.execute(
                select(VerificationReview)
                .where(
                    VerificationReview.property_id == 1,
                    VerificationReview.check_type == "property_ownership",
                )
                .order_by(VerificationReview.id)
            ).scalars()
        )
        assert len(reviews) == 2
        assert {review.id for review in reviews} == set(created_ids)
        assert [review.decision for review in reviews] in (
            ["reviewed", "revoked"],
            ["revoked", "reviewed"],
        )
        assert all(review.reviewer_user_id == 1 for review in reviews)
