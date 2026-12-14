from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        CheckConstraint(
            "media_type IN ('image')",
            name="ck_media_assets_media_type",
        ),
        CheckConstraint(
            "processing_status IN ('pending', 'ready', 'rejected')",
            name="ck_media_assets_processing_status",
        ),
        CheckConstraint(
            "moderation_status IN ('pending', 'approved', 'rejected')",
            name="ck_media_assets_moderation_status",
        ),
        CheckConstraint("byte_size > 0", name="ck_media_assets_positive_size"),
        UniqueConstraint("storage_key", name="uq_media_assets_storage_key"),
    )

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    uploaded_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    storage_key = Column(String(512), nullable=False)
    legacy_source_url = Column(String(512), nullable=True)
    media_type = Column(String(16), nullable=False, default="image")
    mime_type = Column(String(64), nullable=False)
    byte_size = Column(Integer, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    processing_status = Column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    moderation_status = Column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    deletion_requested = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    variants = relationship(
        "MediaAssetVariant",
        back_populates="media_asset",
        cascade="all, delete-orphan",
    )
    processing_job = relationship(
        "MediaProcessingJob",
        back_populates="media_asset",
        cascade="all, delete-orphan",
        uselist=False,
    )


class MediaAssetVariant(Base):
    __tablename__ = "media_asset_variants"
    __table_args__ = (
        UniqueConstraint(
            "media_asset_id",
            "name",
            name="uq_media_asset_variants_asset_name",
        ),
        UniqueConstraint("storage_key", name="uq_media_asset_variants_storage_key"),
    )

    id = Column(Integer, primary_key=True)
    media_asset_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("media_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    name = Column(String(16), nullable=False)
    storage_key = Column(String(512), nullable=False)
    mime_type = Column(String(64), nullable=False)
    byte_size = Column(Integer, nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)

    media_asset = relationship("MediaAsset", back_populates="variants")


class MediaProcessingJob(Base):
    __tablename__ = "media_processing_jobs"
    __table_args__ = (
        CheckConstraint(
            "action IN ('process', 'delete')",
            name="ck_media_processing_jobs_action",
        ),
        CheckConstraint(
            "status IN ('queued', 'processing', 'retrying', 'completed', 'failed')",
            name="ck_media_processing_jobs_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_media_processing_jobs_attempts"),
        Index(
            "ix_media_processing_jobs_status_available",
            "status",
            "available_at",
        ),
        UniqueConstraint(
            "media_asset_id",
            name="uq_media_processing_jobs_media_asset",
        ),
    )

    id = Column(Integer, primary_key=True)
    media_asset_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("media_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    action = Column(String(16), nullable=False, default="process")
    status = Column(String(16), nullable=False, default="queued", server_default="queued")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    available_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    locked_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)

    media_asset = relationship("MediaAsset", back_populates="processing_job")
