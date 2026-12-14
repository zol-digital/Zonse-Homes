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
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class ListingSignal(Base):
    __tablename__ = "listing_signals"
    __table_args__ = (
        CheckConstraint(
            "signal_type IN ('duplicate_text', 'duplicate_image', "
            "'reported_suspected_scam', 'reported_duplicate')",
            name="ck_listing_signals_signal_type",
        ),
        CheckConstraint(
            "status IN ('new', 'investigating', 'reviewed', 'dismissed')",
            name="ck_listing_signals_status",
        ),
        CheckConstraint(
            "(signal_type IN ('duplicate_text', 'duplicate_image') "
            "AND related_listing_id IS NOT NULL AND source_report_id IS NULL) "
            "OR (signal_type IN ('reported_suspected_scam', 'reported_duplicate') "
            "AND related_listing_id IS NULL AND source_report_id IS NOT NULL)",
            name="ck_listing_signals_source_matches_type",
        ),
        CheckConstraint(
            "related_listing_id IS NULL OR listing_id != related_listing_id",
            name="ck_listing_signals_distinct_listings",
        ),
        CheckConstraint(
            "length(event_key) = 64",
            name="ck_listing_signals_event_key_length",
        ),
        CheckConstraint(
            "(status = 'new' AND reviewer_user_id IS NULL AND reviewed_at IS NULL "
            "AND resolution_reason IS NULL) OR "
            "(status != 'new' AND reviewer_user_id IS NOT NULL "
            "AND reviewed_at IS NOT NULL AND resolution_reason IS NOT NULL "
            "AND length(trim(resolution_reason)) > 0)",
            name="ck_listing_signals_review_state",
        ),
        UniqueConstraint("event_key", name="uq_listing_signals_event_key"),
        Index("ix_listing_signals_status_created_at", "status", "created_at"),
        Index("ix_listing_signals_listing_status", "listing_id", "status"),
    )

    id = Column(Integer, primary_key=True)
    listing_id = Column(
        ForeignKey(
            "properties.id",
            name="fk_listing_signals_listing_id_properties",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    related_listing_id = Column(
        ForeignKey(
            "properties.id",
            name="fk_listing_signals_related_listing_id_properties",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    source_report_id = Column(
        ForeignKey(
            "property_reports.id",
            name="fk_listing_signals_source_report_id_property_reports",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    signal_type = Column(String(32), nullable=False)
    event_key = Column(String(64), nullable=False)
    evidence_summary = Column(
        JSON,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    status = Column(
        String(16),
        nullable=False,
        default="new",
        server_default="new",
    )
    reviewer_user_id = Column(
        ForeignKey(
            "users.id",
            name="fk_listing_signals_reviewer_user_id_users",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    resolution_reason = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    reviewed_at = Column(DateTime(timezone=True), nullable=True)

    listing = relationship("Property", foreign_keys=[listing_id])
    related_listing = relationship("Property", foreign_keys=[related_listing_id])
    source_report = relationship("PropertyReport")
    reviewer = relationship("User", foreign_keys=[reviewer_user_id])
