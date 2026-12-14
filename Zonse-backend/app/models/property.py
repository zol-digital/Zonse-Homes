import hashlib
import json
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models.user import User
from app.models.verification import VerificationReview


class PropertyStatus(StrEnum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    PUBLISHED = "published"
    CHANGES_REQUESTED = "changes_requested"
    REJECTED = "rejected"
    PAUSED = "paused"
    RENTED = "rented"
    SOLD = "sold"
    EXPIRED = "expired"
    REMOVED = "removed"
    ARCHIVED = "archived"


PROPERTY_STATUS_TRANSITIONS = {
    PropertyStatus.DRAFT: frozenset(
        {PropertyStatus.PENDING_REVIEW, PropertyStatus.REMOVED}
    ),
    PropertyStatus.PENDING_REVIEW: frozenset(
        {
            PropertyStatus.PUBLISHED,
            PropertyStatus.CHANGES_REQUESTED,
            PropertyStatus.REJECTED,
            PropertyStatus.REMOVED,
        }
    ),
    PropertyStatus.PUBLISHED: frozenset(
        {
            PropertyStatus.PAUSED,
            PropertyStatus.RENTED,
            PropertyStatus.SOLD,
            PropertyStatus.EXPIRED,
            PropertyStatus.REMOVED,
        }
    ),
    PropertyStatus.CHANGES_REQUESTED: frozenset(
        {PropertyStatus.DRAFT, PropertyStatus.PENDING_REVIEW, PropertyStatus.REMOVED}
    ),
    PropertyStatus.REJECTED: frozenset(
        {PropertyStatus.DRAFT, PropertyStatus.ARCHIVED, PropertyStatus.REMOVED}
    ),
    PropertyStatus.PAUSED: frozenset(
        {PropertyStatus.PUBLISHED, PropertyStatus.ARCHIVED, PropertyStatus.REMOVED}
    ),
    PropertyStatus.RENTED: frozenset({PropertyStatus.ARCHIVED, PropertyStatus.REMOVED}),
    PropertyStatus.SOLD: frozenset({PropertyStatus.ARCHIVED, PropertyStatus.REMOVED}),
    PropertyStatus.EXPIRED: frozenset(
        {PropertyStatus.ARCHIVED, PropertyStatus.REMOVED}
    ),
    PropertyStatus.REMOVED: frozenset({PropertyStatus.ARCHIVED}),
    PropertyStatus.ARCHIVED: frozenset(),
}


def validate_property_status_transition(
    current_status: str | PropertyStatus,
    new_status: str | PropertyStatus,
) -> None:
    try:
        current = PropertyStatus(current_status)
        target = PropertyStatus(new_status)
    except ValueError as exc:
        raise ValueError("Unknown property status") from exc

    if target not in PROPERTY_STATUS_TRANSITIONS[current]:
        raise ValueError(
            f"Cannot transition property from {current.value} to {target.value}"
        )


class Property(Base):
    __tablename__ = "properties"
    __table_args__ = (
        CheckConstraint(
            "intent IN ('sale', 'rent')",
            name="ck_properties_intent",
        ),
        CheckConstraint(
            "status IN ('draft', 'pending_review', 'published', "
            "'changes_requested', 'rejected', 'paused', 'rented', 'sold', "
            "'expired', 'removed', 'archived')",
            name="ck_properties_status",
        ),
        CheckConstraint(
            "rental_period IS NULL OR rental_period IN "
            "('day', 'week', 'month', 'year')",
            name="ck_properties_rental_period",
        ),
        CheckConstraint(
            "deposit IS NULL OR deposit >= 0",
            name="ck_properties_deposit_nonnegative",
        ),
        CheckConstraint(
            "floor_area IS NULL OR floor_area > 0",
            name="ck_properties_floor_area_positive",
        ),
        CheckConstraint(
            "land_area IS NULL OR land_area > 0",
            name="ck_properties_land_area_positive",
        ),
        CheckConstraint(
            "floor_area_unit IN ('sqm', 'sqft')",
            name="ck_properties_floor_area_unit",
        ),
        CheckConstraint(
            "land_area_unit IN ('sqm', 'sqft', 'acre', 'hectare')",
            name="ck_properties_land_area_unit",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, nullable=False, index=True)
    description = Column(Text, nullable=True)
    price = Column(Numeric(12, 2), nullable=False)
    currency = Column(String(3), nullable=False, default="MWK")
    city = Column(String, nullable=False, index=True)
    property_type = Column(String, nullable=False)
    intent = Column(String(8), nullable=False, default="sale", server_default="sale")
    bedrooms = Column(Integer, nullable=True)
    bathrooms = Column(Integer, nullable=True)
    negotiable = Column(Boolean, nullable=False, default=False, server_default="false")
    rental_period = Column(String(16), nullable=True)
    deposit = Column(Numeric(12, 2), nullable=True)
    floor_area = Column(Numeric(12, 2), nullable=True)
    floor_area_unit = Column(
        String(8), nullable=False, default="sqm", server_default="sqm"
    )
    land_area = Column(Numeric(12, 2), nullable=True)
    land_area_unit = Column(
        String(8), nullable=False, default="sqm", server_default="sqm"
    )
    amenities = Column(JSON, nullable=False, default=list)
    utilities = Column(JSON, nullable=False, default=list)
    district = Column(String, nullable=True)
    neighborhood = Column(String, nullable=True)
    available_from = Column(Date, nullable=True)
    advertiser_name = Column(String, nullable=True)
    contact_phone = Column(String(32), nullable=True)
    contact_email = Column(String(254), nullable=True)
    show_contact_details = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    cover_image_id = Column(
        Integer,
        ForeignKey(
            "property_images.id",
            name="fk_properties_cover_image_id_property_images",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    status = Column(
        String(24),
        nullable=False,
        default=PropertyStatus.DRAFT.value,
        server_default=PropertyStatus.DRAFT.value,
    )
    moderator_hidden = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    owner = relationship("User", backref="properties")
    images = relationship(
        "PropertyImage",
        back_populates="property",
        foreign_keys="PropertyImage.property_id",
        cascade="all, delete-orphan",
    )
    verification_reviews = relationship(
        "VerificationReview",
        back_populates="property",
        foreign_keys="VerificationReview.property_id",
        order_by="VerificationReview.id.desc()",
    )

    @property
    def verification_labels(self) -> list[str]:
        labels = []
        owner = self.owner
        if owner is not None:
            if owner.email_verified_at is not None:
                labels.append("Email confirmed")
            if owner.phone_number is not None and owner.phone_verified_at is not None:
                labels.append("Phone confirmed")

            assigned_roles = {role.role for role in owner.assigned_roles}
            latest_user_reviews = {}
            for review in owner.verification_reviews:
                latest_user_reviews.setdefault(review.check_type, review)
            agent_review = latest_user_reviews.get("agent_identity")
            if (
                "agent" in assigned_roles
                and _review_is_approved(agent_review)
                and agent_review.subject_fingerprint
                == owner.verification_fingerprint()
            ):
                labels.append("Agent identity reviewed")

            if _has_certified_organization(owner):
                labels.append("Business/agency certified")

        latest_property_reviews = {}
        for review in self.verification_reviews:
            latest_property_reviews.setdefault(review.check_type, review)

        property_labels = {
            "property_ownership": "Property ownership documents reviewed",
            "property_title": (
                "Property title documents reviewed — not legal title certification"
            ),
            "listing_accuracy": "Listing accuracy reviewed",
            "authority_to_sell": "Authority to sell reviewed",
            "authority_to_rent": "Authority to rent reviewed",
        }
        fingerprint = self.verification_fingerprint()
        for check_type, label in property_labels.items():
            review = latest_property_reviews.get(check_type)
            if (
                _review_is_approved(review)
                and review.subject_fingerprint == fingerprint
                and (
                    check_type != "authority_to_sell"
                    or self.intent == "sale"
                )
                and (
                    check_type != "authority_to_rent"
                    or self.intent == "rent"
                )
            ):
                labels.append(label)
        return labels

    def verification_fingerprint(self) -> str:
        values = {
            column.name: getattr(self, column.name)
            for column in self.__table__.columns
            if column.name
            not in {"id", "status", "moderator_hidden", "created_at", "updated_at"}
        }
        values["image_ids"] = sorted(image.id for image in self.images)
        encoded = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _review_is_approved(review: VerificationReview | None) -> bool:
    return review is not None and review.decision == "reviewed"


def _has_certified_organization(owner: User) -> bool:
    now = datetime.now(timezone.utc)
    for membership in owner.organization_memberships:
        if (
            membership.membership_status != "active"
            or membership.membership_role
            not in {"organization_admin", "authorized_representative"}
        ):
            continue
        organization = membership.organization
        verification = organization.verification
        if (
            organization.account_status != "active"
            or verification is None
            or verification.current_status != "certified"
        ):
            continue
        latest_review = max(verification.reviews, key=lambda review: review.id, default=None)
        if (
            latest_review is None
            or latest_review.new_status != "certified"
            or latest_review.decision not in {"certify", "reinstate"}
        ):
            continue
        expires_at = verification.expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at is None or expires_at > now:
            return True
    return False
