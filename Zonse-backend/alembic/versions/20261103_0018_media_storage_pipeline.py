"""Add private media assets and durable image-processing jobs.

Revision ID: 20261103_0018
Revises: 20261103_0017
Create Date: 2026-11-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261103_0018"
down_revision: Union[str, None] = "20261103_0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "media_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by_user_id", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("media_type", sa.String(length=16), nullable=False),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column(
            "processing_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "moderation_status",
            sa.String(length=16),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "deletion_requested",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "media_type IN ('image')",
            name="ck_media_assets_media_type",
        ),
        sa.CheckConstraint(
            "processing_status IN ('pending', 'ready', 'rejected')",
            name="ck_media_assets_processing_status",
        ),
        sa.CheckConstraint(
            "moderation_status IN ('pending', 'approved', 'rejected')",
            name="ck_media_assets_moderation_status",
        ),
        sa.CheckConstraint("byte_size > 0", name="ck_media_assets_positive_size"),
        sa.ForeignKeyConstraint(
            ["uploaded_by_user_id"],
            ["users.id"],
            name="fk_media_assets_uploaded_by_user_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_media_assets"),
        sa.UniqueConstraint("storage_key", name="uq_media_assets_storage_key"),
    )
    op.create_table(
        "media_asset_variants",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("media_asset_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=16), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_asset_id"],
            ["media_assets.id"],
            name="fk_media_asset_variants_media_asset_id_media_assets",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_media_asset_variants"),
        sa.UniqueConstraint(
            "media_asset_id",
            "name",
            name="uq_media_asset_variants_asset_name",
        ),
        sa.UniqueConstraint("storage_key", name="uq_media_asset_variants_storage_key"),
    )
    op.create_table(
        "media_processing_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("media_asset_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="queued",
            nullable=False,
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "action IN ('process', 'delete')",
            name="ck_media_processing_jobs_action",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'retrying', 'completed', 'failed')",
            name="ck_media_processing_jobs_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_media_processing_jobs_attempts"),
        sa.ForeignKeyConstraint(
            ["media_asset_id"],
            ["media_assets.id"],
            name="fk_media_processing_jobs_media_asset_id_media_assets",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_media_processing_jobs"),
        sa.UniqueConstraint(
            "media_asset_id",
            name="uq_media_processing_jobs_media_asset",
        ),
    )
    op.create_index(
        "ix_media_processing_jobs_status_available",
        "media_processing_jobs",
        ["status", "available_at"],
    )
    op.add_column(
        "property_images",
        sa.Column("media_asset_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_property_images_media_asset_id_media_assets",
        "property_images",
        "media_assets",
        ["media_asset_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_property_images_media_asset_id",
        "property_images",
        ["media_asset_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_property_images_media_asset_id", table_name="property_images")
    op.drop_constraint(
        "fk_property_images_media_asset_id_media_assets",
        "property_images",
        type_="foreignkey",
    )
    op.drop_column("property_images", "media_asset_id")
    op.drop_index(
        "ix_media_processing_jobs_status_available",
        table_name="media_processing_jobs",
    )
    op.drop_table("media_processing_jobs")
    op.drop_table("media_asset_variants")
    op.drop_table("media_assets")
