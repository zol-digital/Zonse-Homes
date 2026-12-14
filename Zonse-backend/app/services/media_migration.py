import hashlib
import logging
import warnings
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from io import BytesIO
from uuid import UUID, uuid5

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import SessionLocal
from app.models.image import PropertyImage
from app.models.media import MediaAsset, MediaProcessingJob
from app.models.property import Property, PropertyStatus
from app.services.media import image_variant_url
from app.storage import (
    ObjectStorage,
    StorageError,
    get_storage_provider,
    managed_image_source_path,
)

logger = logging.getLogger(__name__)
_LEGACY_ASSET_NAMESPACE = UUID("2ee09c19-892c-4c8f-a2df-70d5649dfdc4")
_SUPPORTED_IMAGE_FORMATS = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}
_REQUIRED_VARIANTS = {"thumbnail", "medium", "large"}


@dataclass
class LegacyMediaMigrationReport:
    dry_run: bool
    scanned: int = 0
    candidates: int = 0
    migrated: int = 0
    already_migrated: int = 0
    missing_files: int = 0
    invalid_sources: int = 0
    failed_validation: int = 0
    failed_transfers: int = 0
    failed_database: int = 0
    changed_rows: int = 0
    missing_image_ids: list[int] = field(default_factory=list)
    invalid_image_ids: list[int] = field(default_factory=list)
    failed_validation_image_ids: list[int] = field(default_factory=list)
    failed_transfer_image_ids: list[int] = field(default_factory=list)
    failed_database_image_ids: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass
class LegacyMediaCleanupReport:
    dry_run: bool
    scanned: int = 0
    eligible: int = 0
    removed: int = 0
    already_missing: int = 0
    not_ready: int = 0
    verification_failed: int = 0
    failed_storage: int = 0
    failed_filesystem: int = 0
    failed_database: int = 0
    failed_image_ids: list[int] = field(default_factory=list)
    not_ready_image_ids: list[int] = field(default_factory=list)
    verification_failed_image_ids: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _inspect_image(content: bytes) -> tuple[str, int, int, str]:
    if not content:
        raise ValueError("Image file is empty")
    if len(content) > settings.MAX_IMAGE_UPLOAD_BYTES:
        raise ValueError("Image exceeds the configured upload-size limit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as image:
                image_format = image.format
                width, height = image.size
                if image_format not in _SUPPORTED_IMAGE_FORMATS:
                    raise ValueError("Unsupported image format")
                if width > settings.MAX_IMAGE_WIDTH or height > settings.MAX_IMAGE_HEIGHT:
                    raise ValueError("Image dimensions exceed the configured limit")
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("Animated images are not supported")
                image.verify()
            with Image.open(BytesIO(content)) as image:
                image.load()
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        SyntaxError,
        UnidentifiedImageError,
        ValueError,
    ) as exc:
        raise ValueError("Image content is malformed or unsafe") from exc
    return (
        _SUPPORTED_IMAGE_FORMATS[image_format],
        width,
        height,
        hashlib.sha256(content).hexdigest(),
    )


def _legacy_image_batches(
    session_factory: sessionmaker,
    batch_size: int,
) -> Iterator[list[PropertyImage]]:
    last_id = 0
    while True:
        with session_factory() as db:
            rows = db.execute(
                select(PropertyImage)
                .where(
                    PropertyImage.id > last_id,
                    PropertyImage.media_asset_id.is_(None),
                    PropertyImage.image_url.like("/uploads/%"),
                )
                .order_by(PropertyImage.id)
                .limit(batch_size)
            ).scalars().all()
        if not rows:
            return
        last_id = rows[-1].id
        yield rows


def migrate_legacy_property_images(
    *,
    session_factory: sessionmaker = SessionLocal,
    storage: ObjectStorage | None = None,
    batch_size: int = 100,
    dry_run: bool = True,
) -> LegacyMediaMigrationReport:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    report = LegacyMediaMigrationReport(dry_run=dry_run)
    provider = None if dry_run else (storage or get_storage_provider())

    for batch in _legacy_image_batches(session_factory, batch_size):
        for image in batch:
            report.scanned += 1
            image_id = image.id
            source_url = image.image_url
            source_path = managed_image_source_path(source_url)
            if source_path is None:
                report.invalid_sources += 1
                report.invalid_image_ids.append(image_id)
                continue
            try:
                content = source_path.read_bytes()
            except FileNotFoundError:
                report.missing_files += 1
                report.missing_image_ids.append(image_id)
                continue
            except OSError:
                report.failed_validation += 1
                report.failed_validation_image_ids.append(image_id)
                logger.warning("Could not read legacy image record %s", image_id)
                continue

            try:
                mime_type, width, height, digest = _inspect_image(content)
            except ValueError:
                report.failed_validation += 1
                report.failed_validation_image_ids.append(image_id)
                logger.warning("Legacy image record %s failed image validation", image_id)
                continue
            if image.content_digest is not None and image.content_digest != digest:
                report.failed_validation += 1
                report.failed_validation_image_ids.append(image_id)
                logger.warning("Legacy image record %s digest did not match", image_id)
                continue

            report.candidates += 1
            if dry_run:
                continue

            asset_id = uuid5(_LEGACY_ASSET_NAMESPACE, str(image_id))
            storage_key = f"media/{asset_id}/original"
            if provider is None:
                raise RuntimeError("Object storage is required for migration execution")
            try:
                provider.put(storage_key, content, mime_type)
                uploaded_content = provider.get(storage_key)
                if (
                    len(uploaded_content) != len(content)
                    or hashlib.sha256(uploaded_content).hexdigest() != digest
                ):
                    raise StorageError("Uploaded object verification failed")
            except StorageError:
                report.failed_transfers += 1
                report.failed_transfer_image_ids.append(image_id)
                logger.warning("Legacy image transfer failed for record %s", image_id)
                continue

            try:
                with session_factory() as db:
                    locked_image = db.execute(
                        select(PropertyImage)
                        .where(PropertyImage.id == image_id)
                        .with_for_update()
                    ).scalar_one_or_none()
                    if locked_image is None:
                        report.changed_rows += 1
                        db.rollback()
                        continue
                    if locked_image.media_asset_id is not None:
                        report.already_migrated += 1
                        db.rollback()
                        continue
                    if locked_image.image_url != source_url:
                        report.changed_rows += 1
                        db.rollback()
                        continue

                    locked_listing = db.get(Property, locked_image.property_id)
                    if locked_listing is None:
                        report.changed_rows += 1
                        db.rollback()
                        continue

                    asset = db.get(MediaAsset, asset_id)
                    if asset is None:
                        asset = MediaAsset(
                            id=asset_id,
                            uploaded_by_user_id=locked_listing.owner_id,
                            storage_key=storage_key,
                            legacy_source_url=source_url,
                            media_type="image",
                            mime_type=mime_type,
                            byte_size=len(content),
                            width=width,
                            height=height,
                            processing_status="pending",
                            moderation_status=(
                                "approved"
                                if locked_listing.status == PropertyStatus.PUBLISHED.value
                                and not locked_listing.moderator_hidden
                                else "pending"
                            ),
                        )
                        db.add(asset)
                        db.flush()
                    elif (
                        asset.storage_key != storage_key
                        or asset.deletion_requested
                        or asset.processing_status == "rejected"
                    ):
                        raise RuntimeError("Existing deterministic media asset conflicts")

                    job = db.execute(
                        select(MediaProcessingJob).where(
                            MediaProcessingJob.media_asset_id == asset_id
                        )
                    ).scalar_one_or_none()
                    if job is None and asset.processing_status != "ready":
                        db.add(
                            MediaProcessingJob(
                                media_asset_id=asset_id,
                                action="process",
                                status="queued",
                            )
                        )
                    elif job is not None and job.action != "process":
                        raise RuntimeError("Existing media job conflicts")

                    locked_image.media_asset_id = asset_id
                    locked_image.image_url = image_variant_url(asset_id)
                    locked_image.content_digest = digest
                    db.commit()
                    report.migrated += 1
            except SQLAlchemyError:
                report.failed_database += 1
                report.failed_database_image_ids.append(image_id)
                logger.warning("Database update failed for legacy image %s", image_id)
            except RuntimeError:
                report.failed_database += 1
                report.failed_database_image_ids.append(image_id)
                logger.error("Media metadata conflict for legacy image %s", image_id)

    return report


def cleanup_migrated_legacy_images(
    *,
    session_factory: sessionmaker = SessionLocal,
    storage: ObjectStorage | None = None,
    batch_size: int = 100,
    dry_run: bool = True,
) -> LegacyMediaCleanupReport:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    report = LegacyMediaCleanupReport(dry_run=dry_run)
    provider = storage or get_storage_provider()
    last_id = 0

    while True:
        with session_factory() as db:
            image_ids = db.execute(
                select(PropertyImage.id)
                .join(MediaAsset, MediaAsset.id == PropertyImage.media_asset_id)
                .where(
                    PropertyImage.id > last_id,
                    MediaAsset.legacy_source_url.is_not(None),
                )
                .order_by(PropertyImage.id)
                .limit(batch_size)
            ).scalars().all()
        if not image_ids:
            break
        last_id = image_ids[-1]

        for image_id in image_ids:
            report.scanned += 1
            try:
                with session_factory() as db:
                    result = db.execute(
                        select(PropertyImage, MediaAsset)
                        .join(
                            MediaAsset,
                            MediaAsset.id == PropertyImage.media_asset_id,
                        )
                        .where(PropertyImage.id == image_id)
                        .with_for_update()
                    ).one_or_none()
                    if result is None:
                        continue
                    image, asset = result
                    if asset.legacy_source_url is None:
                        continue
                    variant_names = {variant.name for variant in asset.variants}
                    if (
                        asset.processing_status != "ready"
                        or asset.deletion_requested
                        or not _REQUIRED_VARIANTS.issubset(variant_names)
                        or not image.content_digest
                    ):
                        report.not_ready += 1
                        report.not_ready_image_ids.append(image_id)
                        continue

                    source_path = managed_image_source_path(asset.legacy_source_url)
                    if source_path is None:
                        report.verification_failed += 1
                        report.verification_failed_image_ids.append(image_id)
                        continue
                    try:
                        remote_content = provider.get(asset.storage_key)
                    except StorageError:
                        report.failed_storage += 1
                        report.failed_image_ids.append(image_id)
                        logger.warning(
                            "Could not verify migrated object for image %s",
                            image_id,
                        )
                        continue
                    remote_digest = hashlib.sha256(remote_content).hexdigest()
                    if remote_digest != image.content_digest:
                        report.verification_failed += 1
                        report.verification_failed_image_ids.append(image_id)
                        continue

                    source_missing = not source_path.exists()
                    if not source_missing:
                        try:
                            source_content = source_path.read_bytes()
                        except OSError:
                            report.failed_filesystem += 1
                            report.failed_image_ids.append(image_id)
                            continue
                        if hashlib.sha256(source_content).hexdigest() != remote_digest:
                            report.verification_failed += 1
                            report.verification_failed_image_ids.append(image_id)
                            continue

                    report.eligible += 1
                    if dry_run:
                        if source_missing:
                            report.already_missing += 1
                        continue

                    if not source_missing:
                        try:
                            current_content = source_path.read_bytes()
                            if (
                                hashlib.sha256(current_content).hexdigest()
                                != remote_digest
                            ):
                                report.verification_failed += 1
                                report.verification_failed_image_ids.append(image_id)
                                continue
                            source_path.unlink()
                        except OSError:
                            report.failed_filesystem += 1
                            report.failed_image_ids.append(image_id)
                            continue

                    asset.legacy_source_url = None
                    db.commit()
                    if source_missing:
                        report.already_missing += 1
                    else:
                        report.removed += 1
            except SQLAlchemyError:
                report.failed_database += 1
                report.failed_image_ids.append(image_id)
                logger.warning("Cleanup metadata update failed for image %s", image_id)

    return report
