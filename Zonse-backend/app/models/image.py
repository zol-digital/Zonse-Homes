import builtins

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class PropertyImage(Base):
    __tablename__ = "property_images"
    __table_args__ = (
        Index("ix_property_images_content_digest", "content_digest"),
        Index("ix_property_images_media_asset_id", "media_asset_id", unique=True),
    )

    id = Column(Integer, primary_key=True, index=True)
    property_id = Column(Integer, ForeignKey("properties.id"), nullable=False)
    image_url = Column(String, nullable=False)
    content_digest = Column(String(64), nullable=True)
    media_asset_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("media_assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_primary = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    property = relationship(
        "Property",
        back_populates="images",
        foreign_keys=[property_id],
    )
    media_asset = relationship("MediaAsset", lazy="joined")

    @builtins.property
    def variants(self) -> dict[str, str]:
        if self.media_asset_id is None:
            return {}
        base_url = self.image_url.rsplit("/", 1)[0]
        return {
            name: f"{base_url}/{name}"
            for name in ("thumbnail", "medium", "large")
        }

    @builtins.property
    def processing_status(self) -> str | None:
        return (
            self.media_asset.processing_status
            if self.media_asset is not None
            else None
        )