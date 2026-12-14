import hashlib
import logging
import warnings
from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import SessionLocal
from app.models.image import PropertyImage
from app.models.media import MediaAsset, MediaAssetVariant, MediaProcessingJob
from app.models.property import Property, PropertyStatus
from app.storage import ObjectStorage, StorageError, get_storage_provider

logger = logging.getLogger(__name__)

_SUPPORTED_IMAGE_FORMATS = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}
_IMAGE_VARIANT_MAX_WIDTHS = {
    "thumbnail": 320,
    "medium": 960,
    "large": 1600,
}
_UPLOAD_CHUNK_SIZE = 64 * 1024
_MAX_PROCESSING_ATTEMPTS = 5
_JOB_LEASE = timedelta(minutes=10)
_ORPHAN_GRACE_PERIOD = timedelta(hours=24)


def image_variant_url(asset_id: UUID, variant: str = "thumbnail") -> str:
    route = f"{settings.API_V1_STR}/media/{asset_id}/{variant}"
    return f"{settings.MEDIA_PUBLIC_BASE_URL}{route}"


def _read_and_validate_upload(
    upload: UploadFile,
) -> tuple[bytes, str, int, int, str]:
    content = bytearray()
    while chunk := upload.file.read(_UPLOAD_CHUNK_SIZE):
        content.extend(chunk)
        if len(content) > settings.MAX_IMAGE_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Image exceeds the configured upload-size limit",
            )
    if not content:
        raise HTTPException(status_code=400, detail="Image file is empty")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as image:
                image_format = image.format
                width, height = image.size
                if image_format not in _SUPPORTED_IMAGE_FORMATS:
                    raise HTTPException(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        detail="Supported image formats are JPEG, PNG, and WebP",
                    )
                if (
                    image.width > settings.MAX_IMAGE_WIDTH
                    or image.height > settings.MAX_IMAGE_HEIGHT
                ):
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Image dimensions exceed the configured limit",
                    )
                if getattr(image, "n_frames", 1) != 1:
                    raise HTTPException(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        detail="Animated images are not supported",
                    )
                image.verify()
            with Image.open(BytesIO(content)) as image:
                image.load()
    except HTTPException:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        UnidentifiedImageError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Image content is malformed or unsafe",
        ) from exc

    return (
        bytes(content),
        _SUPPORTED_IMAGE_FORMATS[image_format],
        width,
        height,
        hashlib.sha256(content).hexdigest(),
    )


def upload_property_media(
    db: Session,
    listing: Property,
    upload: UploadFile,
) -> PropertyImage:
    content, mime_type, width, height, digest = _read_and_validate_upload(upload)
    locked_listing = db.execute(
        select(Property)
        .where(Property.id == listing.id)
        .with_for_update()
    ).scalar_one()
    if PropertyStatus(locked_listing.status) not in {
        PropertyStatus.DRAFT,
        PropertyStatus.CHANGES_REQUESTED,
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Listing cannot be edited in its current status",
        )
    image_count = db.execute(
        select(func.count(PropertyImage.id)).where(
            PropertyImage.property_id == locked_listing.id
        )
    ).scalar_one()
    if image_count >= settings.MAX_IMAGES_PER_LISTING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Listing image limit reached",
        )

    asset_id = uuid4()
    storage_key = f"media/{asset_id}/original"
    storage = get_storage_provider()
    try:
        storage.put(storage_key, content, mime_type)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Media storage is temporarily unavailable",
        ) from exc

    asset = MediaAsset(
        id=asset_id,
        uploaded_by_user_id=locked_listing.owner_id,
        storage_key=storage_key,
        media_type="image",
        mime_type=mime_type,
        byte_size=len(content),
        width=width,
        height=height,
        processing_status="pending",
        moderation_status="pending",
    )
    image = PropertyImage(
        property_id=locked_listing.id,
        image_url=image_variant_url(asset_id),
        content_digest=digest,
        media_asset_id=asset_id,
        is_primary=False,
    )
    job = MediaProcessingJob(media_asset_id=asset_id, action="process")
    try:
        db.add_all((asset, image, job))
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        try:
            storage.delete(storage_key)
        except StorageError:
            logger.exception(
                "Could not remove an uploaded object after its metadata transaction failed"
            )
        raise
    db.refresh(image)
    return image


def request_media_deletion(db: Session, asset: MediaAsset) -> None:
    asset.deletion_requested = True
    job = db.execute(
        select(MediaProcessingJob)
        .where(MediaProcessingJob.media_asset_id == asset.id)
        .with_for_update()
    ).scalar_one_or_none()
    if job is None:
        job = MediaProcessingJob(
            media_asset_id=asset.id,
            action="delete",
            status="queued",
        )
        db.add(job)
    else:
        job.action = "delete"
        job.status = "queued"
        job.attempts = 0
        job.available_at = datetime.now(timezone.utc)
        job.locked_at = None
        job.last_error = None


def _claim_job(session_factory: sessionmaker) -> tuple[int, UUID, str] | None:
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        job = db.execute(
            select(MediaProcessingJob)
            .where(
                or_(
                    MediaProcessingJob.status == "queued",
                    (
                        (MediaProcessingJob.status == "retrying")
                        & (MediaProcessingJob.available_at <= now)
                    ),
                    (
                        (MediaProcessingJob.status == "processing")
                        & (MediaProcessingJob.locked_at <= now - _JOB_LEASE)
                    ),
                )
            )
            .order_by(MediaProcessingJob.available_at, MediaProcessingJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if job is None:
            return None
        job.status = "processing"
        job.attempts = min(job.attempts + 1, _MAX_PROCESSING_ATTEMPTS)
        job.locked_at = now
        db.commit()
        return job.id, job.media_asset_id, job.action


def _encode_variants(original: bytes) -> tuple[int, int, dict[str, tuple[bytes, int, int]]]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(original)) as opened_image:
                if opened_image.format not in _SUPPORTED_IMAGE_FORMATS:
                    raise ValueError("Unsupported image format in stored original")
                if (
                    opened_image.width > settings.MAX_IMAGE_WIDTH
                    or opened_image.height > settings.MAX_IMAGE_HEIGHT
                ):
                    raise ValueError("Stored original exceeds configured dimensions")
                image = ImageOps.exif_transpose(opened_image)
                image.load()
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        UnidentifiedImageError,
        ValueError,
    ) as exc:
        raise ValueError("Stored original cannot be safely processed") from exc

    width, height = image.size
    has_alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
    color_mode = "RGBA" if has_alpha else "RGB"
    clean_image = Image.new(color_mode, image.size)
    clean_image.paste(image.convert(color_mode))
    encoded: dict[str, tuple[bytes, int, int]] = {}
    for name, max_width in _IMAGE_VARIANT_MAX_WIDTHS.items():
        variant = clean_image.copy()
        variant.thumbnail((max_width, max_width), Image.Resampling.LANCZOS)
        output = BytesIO()
        variant.save(
            output,
            format="WEBP",
            quality=82,
            method=6,
            exif=b"",
            xmp=b"",
        )
        encoded[name] = (output.getvalue(), variant.width, variant.height)
    return width, height, encoded


def _process_asset(
    session_factory: sessionmaker,
    asset_id: UUID,
    storage: ObjectStorage,
) -> None:
    with session_factory() as db:
        asset = db.get(MediaAsset, asset_id)
        if asset is None:
            raise RuntimeError("Processing job references a missing media asset")
        original_key = asset.storage_key
    original = storage.get(original_key)
    width, height, encoded_variants = _encode_variants(original)

    variant_rows = []
    for name, (content, variant_width, variant_height) in encoded_variants.items():
        key = f"media/{asset_id}/variants/{name}.webp"
        storage.put(key, content, "image/webp")
        variant_rows.append(
            MediaAssetVariant(
                media_asset_id=asset_id,
                name=name,
                storage_key=key,
                mime_type="image/webp",
                byte_size=len(content),
                width=variant_width,
                height=variant_height,
            )
        )

    with session_factory() as db:
        asset = db.get(MediaAsset, asset_id)
        job = db.execute(
            select(MediaProcessingJob)
            .where(MediaProcessingJob.media_asset_id == asset_id)
            .with_for_update()
        ).scalar_one_or_none()
        if asset is None or job is None:
            return
        if asset.deletion_requested or job.action == "delete":
            job.action = "delete"
            job.status = "queued"
            job.available_at = datetime.now(timezone.utc)
            job.locked_at = None
            db.commit()
            return
        db.query(MediaAssetVariant).filter(
            MediaAssetVariant.media_asset_id == asset_id
        ).delete(synchronize_session=False)
        db.add_all(variant_rows)
        asset.width = width
        asset.height = height
        asset.processing_status = "ready"
        job.status = "completed"
        job.locked_at = None
        job.last_error = None
        db.commit()


def _delete_asset(
    session_factory: sessionmaker,
    asset_id: UUID,
    storage: ObjectStorage,
) -> None:
    with session_factory() as db:
        asset = db.get(MediaAsset, asset_id)
        if asset is None:
            return
        keys = [asset.storage_key]
        keys.extend(
            db.execute(
                select(MediaAssetVariant.storage_key).where(
                    MediaAssetVariant.media_asset_id == asset_id
                )
            ).scalars()
        )
    for key in keys:
        storage.delete(key)
    with session_factory() as db:
        asset = db.get(MediaAsset, asset_id)
        if asset is not None:
            db.delete(asset)
            db.commit()


def _record_job_failure(
    session_factory: sessionmaker,
    job_id: int,
    asset_id: UUID,
    action: str,
    error: Exception,
    storage: ObjectStorage,
) -> None:
    with session_factory() as db:
        job = db.get(MediaProcessingJob, job_id)
        asset = db.get(MediaAsset, asset_id)
        if job is None:
            return
        action = job.action
        if asset is not None and asset.deletion_requested:
            action = "delete"
            job.action = "delete"
        job.last_error = type(error).__name__
        job.locked_at = None
        if action == "delete" or job.attempts < _MAX_PROCESSING_ATTEMPTS:
            job.status = "retrying"
            delay_seconds = min(60 * 2 ** (job.attempts - 1), 3600)
            job.available_at = datetime.now(timezone.utc) + timedelta(
                seconds=delay_seconds
            )
            db.commit()
            logger.error(
                "Media job %s failed; retry %s of %s is scheduled",
                job_id,
                job.attempts,
                _MAX_PROCESSING_ATTEMPTS,
                exc_info=(type(error), error, error.__traceback__),
            )
            return
        job.status = "failed"
        if action == "process" and asset is not None:
            asset.processing_status = "rejected"
        db.commit()

    if action == "process" and asset is not None:
        keys = [asset.storage_key]
        with session_factory() as db:
            keys.extend(
                db.execute(
                    select(MediaAssetVariant.storage_key).where(
                        MediaAssetVariant.media_asset_id == asset_id
                    )
                ).scalars()
            )
        for key in keys:
            try:
                storage.delete(key)
            except StorageError:
                logger.exception("Could not clean a rejected media object")
    logger.error(
        "Media job %s permanently failed after %s attempts (%s)",
        job_id,
        _MAX_PROCESSING_ATTEMPTS,
        type(error).__name__,
    )


def process_next_media_job(
    session_factory: sessionmaker = SessionLocal,
    storage: ObjectStorage | None = None,
) -> bool:
    claimed = _claim_job(session_factory)
    if claimed is None:
        return False
    job_id, asset_id, action = claimed
    provider = storage or get_storage_provider()
    try:
        if action == "delete":
            _delete_asset(session_factory, asset_id, provider)
        else:
            _process_asset(session_factory, asset_id, provider)
    except Exception as exc:
        _record_job_failure(
            session_factory,
            job_id,
            asset_id,
            action,
            exc,
            provider,
        )
    return True


def reconcile_orphaned_objects(
    session_factory: sessionmaker = SessionLocal,
    storage: ObjectStorage | None = None,
    *,
    now: datetime | None = None,
    grace_period: timedelta = _ORPHAN_GRACE_PERIOD,
) -> int:
    provider = storage or get_storage_provider()
    cutoff = (now or datetime.now(timezone.utc)) - grace_period
    with session_factory() as db:
        assets = db.execute(
            select(
                MediaAsset.id,
                MediaAsset.storage_key,
                MediaAsset.processing_status,
                MediaAsset.deletion_requested,
            )
        ).all()
        variants = db.execute(
            select(MediaAssetVariant.media_asset_id, MediaAssetVariant.storage_key)
        ).all()

    assets_by_id = {str(row.id): row for row in assets}
    known_keys_by_id: dict[str, set[str]] = {}
    for asset_id, key in variants:
        known_keys_by_id.setdefault(str(asset_id), set()).add(key)
    for asset in assets:
        if asset.deletion_requested or asset.processing_status == "rejected":
            continue
        known_keys_by_id.setdefault(str(asset.id), set()).add(asset.storage_key)

    removed = 0
    for stored_object in provider.list("media/"):
        parts = stored_object.key.split("/")
        if len(parts) < 3 or stored_object.last_modified > cutoff:
            continue
        asset = assets_by_id.get(parts[1])
        if asset is not None and asset.processing_status == "pending" and not asset.deletion_requested:
            continue
        if stored_object.key in known_keys_by_id.get(parts[1], set()):
            continue
        provider.delete(stored_object.key)
        removed += 1
    return removed


def authorize_private_preview(
    image: PropertyImage,
    *,
    user_id: int | None,
    user_roles: set[str],
) -> bool:
    return user_id == image.property.owner_id or bool(
        {"admin", "moderator"}.intersection(user_roles)
    )
