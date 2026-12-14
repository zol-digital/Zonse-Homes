"""Support digest-only one-time phone verification tokens.

Revision ID: 20261103_0016
Revises: 20261103_0015
Create Date: 2026-11-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261103_0016"
down_revision: Union[str, None] = "20261103_0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "user_action_tokens",
        sa.Column("target_phone_number", sa.String(length=32), nullable=True),
    )
    op.drop_constraint(
        "ck_user_action_tokens_purpose",
        "user_action_tokens",
        type_="check",
    )
    op.create_check_constraint(
        "ck_user_action_tokens_purpose",
        "user_action_tokens",
        "purpose IN ('email_verification', 'password_recovery', "
        "'phone_verification')",
    )
    op.create_check_constraint(
        "ck_user_action_tokens_phone_target_matches_purpose",
        "user_action_tokens",
        "(purpose = 'phone_verification' AND target_phone_number IS NOT NULL) "
        "OR (purpose != 'phone_verification' AND target_phone_number IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_user_action_tokens_phone_target_matches_purpose",
        "user_action_tokens",
        type_="check",
    )
    op.drop_constraint(
        "ck_user_action_tokens_purpose",
        "user_action_tokens",
        type_="check",
    )
    op.create_check_constraint(
        "ck_user_action_tokens_purpose",
        "user_action_tokens",
        "purpose IN ('email_verification', 'password_recovery')",
    )
    op.drop_column("user_action_tokens", "target_phone_number")
