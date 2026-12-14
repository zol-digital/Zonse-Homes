from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from app.database import Base


class AdminBootstrapAudit(Base):
    __tablename__ = "admin_bootstrap_audits"
    __table_args__ = (
        CheckConstraint(
            "id = 1",
            name="ck_admin_bootstrap_audits_single_record",
        ),
    )

    id = Column(Integer, primary_key=True)
    operator_identity = Column(String(255), nullable=False)
    target_user_id = Column(
        ForeignKey(
            "users.id",
            name="fk_admin_bootstrap_audits_target_user_id_users",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
