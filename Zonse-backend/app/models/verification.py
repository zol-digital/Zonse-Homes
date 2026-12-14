from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


PROPERTY_VERIFICATION_CHECKS = frozenset(
    {
        "property_ownership",
        "property_title",
        "listing_accuracy",
        "authority_to_sell",
        "authority_to_rent",
    }
)


class VerificationReview(Base):
    __tablename__ = "verification_reviews"
    __table_args__ = (
        CheckConstraint(
            "check_type IN ('agent_identity', 'property_ownership', "
            "'property_title', 'listing_accuracy', 'authority_to_sell', "
            "'authority_to_rent')",
            name="ck_verification_reviews_check_type",
        ),
        CheckConstraint(
            "decision IN ('reviewed', 'rejected', 'revoked')",
            name="ck_verification_reviews_decision",
        ),
        CheckConstraint(
            "(user_id IS NOT NULL AND property_id IS NULL "
            "AND check_type = 'agent_identity') OR "
            "(user_id IS NULL AND property_id IS NOT NULL "
            "AND check_type != 'agent_identity')",
            name="ck_verification_reviews_subject_matches_check",
        ),
        CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_verification_reviews_reason_not_empty",
        ),
        CheckConstraint(
            "length(subject_fingerprint) = 64",
            name="ck_verification_reviews_fingerprint_length",
        ),
        Index(
            "ix_verification_reviews_property_check",
            "property_id",
            "check_type",
            "id",
        ),
        Index(
            "ix_verification_reviews_user_check",
            "user_id",
            "check_type",
            "id",
        ),
    )

    id = Column(Integer, primary_key=True)
    property_id = Column(
        Integer,
        ForeignKey("properties.id", ondelete="RESTRICT"),
        nullable=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    check_type = Column(String(32), nullable=False)
    decision = Column(String(16), nullable=False)
    evidence_references = Column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    reason = Column(Text, nullable=False)
    subject_fingerprint = Column(String(64), nullable=False)
    reviewer_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reviewed_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    property = relationship(
        "Property",
        back_populates="verification_reviews",
        foreign_keys=[property_id],
    )
    user = relationship(
        "User",
        back_populates="verification_reviews",
        foreign_keys=[user_id],
    )
