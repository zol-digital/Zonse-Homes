import hashlib
import logging
import mimetypes
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.image import PropertyImage
from app.models.media import MediaAsset, MediaAssetVariant
from app.models.property import Property, PropertyStatus
from app.models.user import User
from app.security.sessions import get_assigned_roles, get_optional_current_user
from app.services.media import authorize_private_preview
from app.storage import StorageError, get_storage_provider, managed_image_path

logger = logging.getLogger(__name__)
router = APIRouter()


def _media_response(
    content: bytes,
    *,
    media_type: str,
    cache_control: str,
    private: bool,
) -> Response:
    headers = {
        "Cache-Control": cache_control,
        "ETag": f'"{hashlib.sha256(content).hexdigest()}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    }
    if private:
        headers["Vary"] = "Cookie"
    return Response(content=content, media_type=media_type, headers=headers)


@router.get("/media/{asset_id}/{variant}")
def get_media_variant(
    asset_id: UUID,
    variant: str,
    user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> Response:
    if variant not in {"thumbnail", "medium", "large"}:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media variant not found",
        )
    result = db.execute(
        select(PropertyImage, Property, MediaAsset, MediaAssetVariant)
        .join(Property, Property.id == PropertyImage.property_id)
        .join(MediaAsset, MediaAsset.id == PropertyImage.media_asset_id)
        .join(
            MediaAssetVariant,
            MediaAssetVariant.media_asset_id == MediaAsset.id,
        )
        .where(
            MediaAsset.id == asset_id,
            MediaAssetVariant.name == variant,
            MediaAsset.processing_status == "ready",
            MediaAsset.deletion_requested.is_(False),
        )
    ).one_or_none()
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media not found",
        )
    image, listing, asset, stored_variant = result
    publicly_approved = (
        listing.status == PropertyStatus.PUBLISHED.value
        and not listing.moderator_hidden
        and asset.moderation_status == "approved"
    )
    user_roles = (
        set(get_assigned_roles(db, user.id))
        if user is not None and not publicly_approved
        else set()
    )
    if not publicly_approved and not authorize_private_preview(
        image,
        user_id=user.id if user is not None else None,
        user_roles=user_roles,
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media not found",
        )

    try:
        content = get_storage_provider().get(stored_variant.storage_key)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Media storage is temporarily unavailable",
        ) from exc
    if publicly_approved:
        return _media_response(
            content,
            media_type=stored_variant.mime_type,
            cache_control=(
                "public, max-age=60, s-maxage=300, "
                "stale-while-revalidate=60"
            ),
            private=False,
        )
    return _media_response(
        content,
        media_type=stored_variant.mime_type,
        cache_control="private, no-store",
        private=True,
    )


@router.get("/uploads/{filename}", include_in_schema=False)
def get_legacy_media(
    filename: str,
    user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> Response:
    image_url = f"/uploads/{filename}"
    image = db.execute(
        select(PropertyImage)
        .join(Property, Property.id == PropertyImage.property_id)
        .where(PropertyImage.image_url == image_url)
    ).scalar_one_or_none()
    if image is None:
        raise HTTPException(status_code=404, detail="Media not found")
    listing = image.property
    publicly_approved = (
        listing.status == PropertyStatus.PUBLISHED.value
        and not listing.moderator_hidden
    )
    user_roles = (
        set(get_assigned_roles(db, user.id))
        if user is not None and not publicly_approved
        else set()
    )
    if not publicly_approved and not authorize_private_preview(
        image,
        user_id=user.id if user is not None else None,
        user_roles=user_roles,
    ):
        raise HTTPException(status_code=404, detail="Media not found")
    path: Path | None = managed_image_path(image_url)
    if path is None:
        raise HTTPException(status_code=404, detail="Media not found")
    try:
        content = path.read_bytes()
    except OSError as exc:
        logger.exception("Could not read a legacy property image")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Media storage is temporarily unavailable",
        ) from exc
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    cache_control = (
        "public, max-age=60, s-maxage=300, stale-while-revalidate=60"
        if publicly_approved
        else "private, no-store"
    )
    return _media_response(
        content,
        media_type=media_type,
        cache_control=cache_control,
        private=not publicly_approved,
    )
