"""Persist private duplicate and reported-suspicion listing signals.

Revision ID: 20261103_0017
Revises: 20261103_0016
Create Date: 2026-11-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261103_0017"
down_revision: Union[str, None] = "20261103_0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "property_images",
        sa.Column("content_digest", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_property_images_content_digest",
        "property_images",
        ["content_digest"],
    )
    op.create_table(
        "listing_signals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.Integer(), nullable=False),
        sa.Column("related_listing_id", sa.Integer(), nullable=True),
        sa.Column("source_report_id", sa.Uuid(), nullable=True),
        sa.Column("signal_type", sa.String(length=32), nullable=False),
        sa.Column("event_key", sa.String(length=64), nullable=False),
        sa.Column(
            "evidence_summary",
            sa.JSON(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="new",
            nullable=False,
        ),
        sa.Column("reviewer_user_id", sa.Integer(), nullable=True),
        sa.Column("resolution_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "signal_type IN ('duplicate_text', 'duplicate_image', "
            "'reported_suspected_scam', 'reported_duplicate')",
            name="ck_listing_signals_signal_type",
        ),
        sa.CheckConstraint(
            "status IN ('new', 'investigating', 'reviewed', 'dismissed')",
            name="ck_listing_signals_status",
        ),
        sa.CheckConstraint(
            "(signal_type IN ('duplicate_text', 'duplicate_image') "
            "AND related_listing_id IS NOT NULL AND source_report_id IS NULL) "
            "OR (signal_type IN ('reported_suspected_scam', 'reported_duplicate') "
            "AND related_listing_id IS NULL AND source_report_id IS NOT NULL)",
            name="ck_listing_signals_source_matches_type",
        ),
        sa.CheckConstraint(
            "related_listing_id IS NULL OR listing_id != related_listing_id",
            name="ck_listing_signals_distinct_listings",
        ),
        sa.CheckConstraint(
            "length(event_key) = 64",
            name="ck_listing_signals_event_key_length",
        ),
        sa.CheckConstraint(
            "(status = 'new' AND reviewer_user_id IS NULL AND reviewed_at IS NULL "
            "AND resolution_reason IS NULL) OR "
            "(status != 'new' AND reviewer_user_id IS NOT NULL "
            "AND reviewed_at IS NOT NULL AND resolution_reason IS NOT NULL "
            "AND length(trim(resolution_reason)) > 0)",
            name="ck_listing_signals_review_state",
        ),
        sa.ForeignKeyConstraint(
            ["listing_id"],
            ["properties.id"],
            name="fk_listing_signals_listing_id_properties",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["related_listing_id"],
            ["properties.id"],
            name="fk_listing_signals_related_listing_id_properties",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_report_id"],
            ["property_reports.id"],
            name="fk_listing_signals_source_report_id_property_reports",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_user_id"],
            ["users.id"],
            name="fk_listing_signals_reviewer_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_listing_signals"),
        sa.UniqueConstraint("event_key", name="uq_listing_signals_event_key"),
    )
    op.create_index(
        "ix_listing_signals_status_created_at",
        "listing_signals",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_listing_signals_listing_status",
        "listing_signals",
        ["listing_id", "status"],
    )
    op.add_column(
        "moderation_action_logs",
        sa.Column("signal_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_moderation_action_logs_signal_id_listing_signals",
        "moderation_action_logs",
        "listing_signals",
        ["signal_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_moderation_action_logs_signal_matches_action",
        "moderation_action_logs",
        "(action = 'review_signal' AND signal_id IS NOT NULL) OR "
        "(action != 'review_signal' AND signal_id IS NULL)",
    )
    op.drop_constraint(
        "ck_moderation_action_logs_action",
        "moderation_action_logs",
        type_="check",
    )
    op.create_check_constraint(
        "ck_moderation_action_logs_action",
        "moderation_action_logs",
        "action IN ('approve', 'request_changes', 'reject', 'remove', 'hide', "
        "'restore', 'review_report', 'review_signal')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_moderation_action_logs_signal_matches_action",
        "moderation_action_logs",
        type_="check",
    )
    op.drop_constraint(
        "fk_moderation_action_logs_signal_id_listing_signals",
        "moderation_action_logs",
        type_="foreignkey",
    )
    op.drop_column("moderation_action_logs", "signal_id")
    op.drop_constraint(
        "ck_moderation_action_logs_action",
        "moderation_action_logs",
        type_="check",
    )
    op.create_check_constraint(
        "ck_moderation_action_logs_action",
        "moderation_action_logs",
        "action IN ('approve', 'request_changes', 'reject', 'remove', 'hide', "
        "'restore', 'review_report')",
    )
    op.drop_index(
        "ix_listing_signals_listing_status",
        table_name="listing_signals",
    )
    op.drop_index(
        "ix_listing_signals_status_created_at",
        table_name="listing_signals",
    )
    op.drop_table("listing_signals")
    op.drop_index(
        "ix_property_images_content_digest",
        table_name="property_images",
    )
    op.drop_column("property_images", "content_digest")
