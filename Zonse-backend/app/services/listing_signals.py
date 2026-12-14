import hashlib
import logging
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.image import PropertyImage
from app.models.listing_signal import ListingSignal
from app.models.media import MediaAsset
from app.models.property import Property
from app.models.report import PropertyReport
from app.storage import StorageError, get_storage_provider, managed_image_path

logger = logging.getLogger(__name__)


def _insert_signal(db: Session, values: dict[str, Any]) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        statement = postgresql_insert(ListingSignal).values(**values)
        db.execute(statement.on_conflict_do_nothing(index_elements=["event_key"]))
    elif dialect == "sqlite":
        statement = sqlite_insert(ListingSignal).values(**values)
        db.execute(statement.on_conflict_do_nothing(index_elements=["event_key"]))
    else:
        db.add(ListingSignal(**values))


def _duplicate_event_key(signal_type: str, listing_ids: tuple[int, int]) -> str:
    first_id, second_id = sorted(listing_ids)
    event = f"{signal_type}:{first_id}:{second_id}"
    return hashlib.sha256(event.encode("utf-8")).hexdigest()


def _backfill_managed_image_digests(db: Session) -> None:
    unhashed_images = list(
        db.execute(
            select(PropertyImage).where(PropertyImage.content_digest.is_(None))
        ).scalars()
    )
    for image in unhashed_images:
        if image.media_asset_id is not None:
            asset = db.get(MediaAsset, image.media_asset_id)
            if asset is None:
                continue
            try:
                image.content_digest = hashlib.sha256(
                    get_storage_provider().get(asset.storage_key)
                ).hexdigest()
            except StorageError:
                logger.exception(
                    "Could not compute duplicate-image digest from object storage",
                    extra={"image_id": image.id},
                )
            continue
        image_path = managed_image_path(image.image_url)
        if image_path is None:
            continue
        try:
            with image_path.open("rb") as stored_image:
                image.content_digest = hashlib.file_digest(
                    stored_image,
                    "sha256",
                ).hexdigest()
        except OSError:
            logger.exception(
                "Could not compute duplicate-image digest",
                extra={"image_id": image.id},
            )
    db.flush()


def record_duplicate_listing_signals(db: Session, listing: Property) -> None:
    _backfill_managed_image_digests(db)

    text_predicates = []
    if listing.title:
        text_predicates.append(Property.title == listing.title)
    if listing.description:
        text_predicates.append(Property.description == listing.description)

    if text_predicates:
        matches = db.execute(
            select(Property.id, Property.title, Property.description).where(
                Property.id != listing.id,
                or_(*text_predicates),
            )
        )
        for related_id, related_title, related_description in matches:
            matching_fields = []
            if listing.title and listing.title == related_title:
                matching_fields.append("title")
            if listing.description and listing.description == related_description:
                matching_fields.append("description")
            _insert_signal(
                db,
                {
                    "listing_id": listing.id,
                    "related_listing_id": related_id,
                    "signal_type": "duplicate_text",
                    "event_key": _duplicate_event_key(
                        "duplicate_text",
                        (listing.id, related_id),
                    ),
                    "evidence_summary": {"matching_fields": matching_fields},
                },
            )

    image_digests = set(
        db.execute(
            select(PropertyImage.content_digest).where(
                PropertyImage.property_id == listing.id,
                PropertyImage.content_digest.is_not(None),
            )
        ).scalars()
    )
    if not image_digests:
        return

    matching_images = db.execute(
        select(PropertyImage.property_id, PropertyImage.content_digest)
        .join(Property, Property.id == PropertyImage.property_id)
        .where(
            Property.id != listing.id,
            PropertyImage.content_digest.in_(image_digests),
        )
    )
    matches_by_listing: dict[int, set[str]] = {}
    for related_id, digest in matching_images:
        if digest is not None:
            matches_by_listing.setdefault(related_id, set()).add(digest)
    for related_id, digests in matches_by_listing.items():
        _insert_signal(
            db,
            {
                "listing_id": listing.id,
                "related_listing_id": related_id,
                "signal_type": "duplicate_image",
                "event_key": _duplicate_event_key(
                    "duplicate_image",
                    (listing.id, related_id),
                ),
                "evidence_summary": {"matching_image_count": len(digests)},
            },
        )


def record_report_signal(db: Session, report: PropertyReport) -> None:
    signal_type = {
        "suspected_scam": "reported_suspected_scam",
        "duplicate": "reported_duplicate",
    }.get(report.reason_code)
    if signal_type is None:
        return
    if report.listing_id is None:
        raise ValueError("Reported listing signals require an associated listing")

    event = f"report:{report.id}"
    _insert_signal(
        db,
        {
            "listing_id": report.listing_id,
            "source_report_id": report.id,
            "signal_type": signal_type,
            "event_key": hashlib.sha256(event.encode("utf-8")).hexdigest(),
            "evidence_summary": {"report_reason": report.reason_code},
        },
    )
