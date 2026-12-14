from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.sql import func

from app.database import Base


class AbuseRateLimitEvent(Base):
    __tablename__ = "abuse_rate_limit_events"
    __table_args__ = (
        CheckConstraint(
            "action IN ('registration', 'property_creation')",
            name="ck_abuse_rate_limit_events_action",
        ),
        Index(
            "ix_abuse_rate_limit_events_action_ip_created",
            "action",
            "source_ip_digest",
            "created_at",
        ),
        Index(
            "ix_abuse_rate_limit_events_action_user_created",
            "action",
            "user_id",
            "created_at",
        ),
    )

    id = Column(Integer, primary_key=True)
    action = Column(String(32), nullable=False)
    user_id = Column(
        ForeignKey(
            "users.id",
            name="fk_abuse_rate_limit_events_user_id_users",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    source_ip_digest = Column(String(64), nullable=False)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
