"""Persist keyed abuse-rate-limit events for registration and property creation.

Revision ID: 20261103_0013
Revises: 20261103_0012
Create Date: 2026-11-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261103_0013"
down_revision: Union[str, None] = "20261103_0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "abuse_rate_limit_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("source_ip_digest", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('registration', 'property_creation')",
            name="ck_abuse_rate_limit_events_action",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_abuse_rate_limit_events_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_abuse_rate_limit_events"),
    )
    op.create_index(
        "ix_abuse_rate_limit_events_action_ip_created",
        "abuse_rate_limit_events",
        ["action", "source_ip_digest", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_abuse_rate_limit_events_action_user_created",
        "abuse_rate_limit_events",
        ["action", "user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_abuse_rate_limit_events_action_user_created",
        table_name="abuse_rate_limit_events",
    )
    op.drop_index(
        "ix_abuse_rate_limit_events_action_ip_created",
        table_name="abuse_rate_limit_events",
    )
    op.drop_table("abuse_rate_limit_events")
