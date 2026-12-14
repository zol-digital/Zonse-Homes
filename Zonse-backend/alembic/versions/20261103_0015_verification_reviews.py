"""Add scoped verification review records.

Revision ID: 20261103_0015
Revises: 20261103_0014
Create Date: 2026-11-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261103_0015"
down_revision: Union[str, None] = "20261103_0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "verification_reviews",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("property_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("check_type", sa.String(length=32), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column(
            "evidence_references",
            sa.JSON(),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("subject_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("reviewer_user_id", sa.Integer(), nullable=False),
        sa.Column(
            "reviewed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "check_type IN ('agent_identity', 'property_ownership', "
            "'property_title', 'listing_accuracy', 'authority_to_sell', "
            "'authority_to_rent')",
            name="ck_verification_reviews_check_type",
        ),
        sa.CheckConstraint(
            "decision IN ('reviewed', 'rejected', 'revoked')",
            name="ck_verification_reviews_decision",
        ),
        sa.CheckConstraint(
            "(user_id IS NOT NULL AND property_id IS NULL "
            "AND check_type = 'agent_identity') OR "
            "(user_id IS NULL AND property_id IS NOT NULL "
            "AND check_type != 'agent_identity')",
            name="ck_verification_reviews_subject_matches_check",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_verification_reviews_reason_not_empty",
        ),
        sa.CheckConstraint(
            "length(subject_fingerprint) = 64",
            name="ck_verification_reviews_fingerprint_length",
        ),
        sa.ForeignKeyConstraint(
            ["property_id"],
            ["properties.id"],
            name="fk_verification_reviews_property_id_properties",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_user_id"],
            ["users.id"],
            name="fk_verification_reviews_reviewer_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_verification_reviews_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_verification_reviews"),
    )
    op.create_index(
        "ix_verification_reviews_property_check",
        "verification_reviews",
        ["property_id", "check_type", "id"],
    )
    op.create_index(
        "ix_verification_reviews_user_check",
        "verification_reviews",
        ["user_id", "check_type", "id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_verification_reviews_user_check",
        table_name="verification_reviews",
    )
    op.drop_index(
        "ix_verification_reviews_property_check",
        table_name="verification_reviews",
    )
    op.drop_table("verification_reviews")
