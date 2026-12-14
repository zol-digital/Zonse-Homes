"""Track local source URLs until migrated-media cleanup is explicitly run.

Revision ID: 20261109_0019
Revises: 20261103_0018
Create Date: 2026-11-09
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261109_0019"
down_revision: Union[str, None] = "20261103_0018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "media_assets",
        sa.Column("legacy_source_url", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("media_assets", "legacy_source_url")
