"""Add immutable audit record for one-time initial administrator bootstrap.

Revision ID: 20261103_0014
Revises: 20261103_0013
Create Date: 2026-11-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261103_0014"
down_revision: Union[str, None] = "20261103_0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "admin_bootstrap_audits",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("operator_identity", sa.String(length=255), nullable=False),
        sa.Column("target_user_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "id = 1",
            name="ck_admin_bootstrap_audits_single_record",
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["users.id"],
            name="fk_admin_bootstrap_audits_target_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_admin_bootstrap_audits"),
    )


def downgrade() -> None:
    op.drop_table("admin_bootstrap_audits")
