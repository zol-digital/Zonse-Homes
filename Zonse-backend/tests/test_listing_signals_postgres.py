from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.models
from app.database import Base
from app.models.listing_signal import ListingSignal
from app.models.property import Property, PropertyStatus
from app.models.user import User
from app.services.listing_signals import record_duplicate_listing_signals


def _postgres_url() -> str:
    url = os.getenv("LISTING_SIGNAL_POSTGRES_TEST_URL")
    if not url:
        pytest.skip(
            "Set LISTING_SIGNAL_POSTGRES_TEST_URL to a dedicated local test DB"
        )

    parsed = make_url(url)
    if parsed.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Listing-signal concurrency database must be on loopback")
    if not parsed.database or not parsed.database.startswith("listing_signal_test"):
        pytest.fail("Use a dedicated database named listing_signal_test*")
    return url


@pytest.fixture
def postgres_listing_signal_environment():
    engine = create_engine(_postgres_url(), pool_size=4, max_overflow=0)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as db:
        owner = User(
            id=1,
            email="listing-signal-owner@example.test",
            hashed_password="not-used-in-listing-signal-concurrency-tests",
        )
        db.add(owner)
        db.flush()
        db.add_all(
            [
                Property(
                    id=1,
                    title="Exact duplicate test listing",
                    description="Identical text for concurrency testing.",
                    price=250000,
                    currency="MWK",
                    city="Lilongwe",
                    property_type="house",
                    intent="sale",
                    owner_id=owner.id,
                    status=PropertyStatus.PENDING_REVIEW.value,
                ),
                Property(
                    id=2,
                    title="Exact duplicate test listing",
                    description="Identical text for concurrency testing.",
                    price=250000,
                    currency="MWK",
                    city="Lilongwe",
                    property_type="house",
                    intent="sale",
                    owner_id=owner.id,
                    status=PropertyStatus.PENDING_REVIEW.value,
                ),
            ]
        )
        db.commit()

    yield session_factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_concurrent_duplicate_detection_records_one_event(
    postgres_listing_signal_environment,
):
    session_factory = postgres_listing_signal_environment
    barrier = Barrier(2)

    def detect(listing_id: int) -> None:
        barrier.wait(timeout=20)
        with session_factory() as db:
            listing = db.get(Property, listing_id)
            record_duplicate_listing_signals(db, listing)
            db.commit()

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(detect, (1, 2)))

    with session_factory() as db:
        signals = list(db.execute(select(ListingSignal)).scalars())
        assert len(signals) == 1
        assert {signals[0].listing_id, signals[0].related_listing_id} == {1, 2}
        assert signals[0].signal_type == "duplicate_text"
        assert signals[0].status == "new"
