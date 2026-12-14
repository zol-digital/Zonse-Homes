from datetime import datetime, timezone
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.config import settings
from app.database import Base
from app.models.image import PropertyImage
from app.models.media import MediaAsset, MediaProcessingJob
from app.models.property import Property
from app.models.user import User
from app.cli import migrate_legacy_media as migration_cli
from app.services.media import process_next_media_job
from app.services.media_migration import (
    LegacyMediaMigrationReport,
    cleanup_migrated_legacy_images,
    migrate_legacy_property_images,
)
from app.storage import StorageError


class MemoryStorage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.put_keys: list[str] = []
        self.fail_get_count = 0

    def put(self, key: str, content: bytes, content_type: str) -> None:
        del content_type
        self.put_keys.append(key)
        self.objects[key] = content

    def get(self, key: str) -> bytes:
        if self.fail_get_count:
            self.fail_get_count -= 1
            raise StorageError("synthetic read failure")
        try:
            return self.objects[key]
        except KeyError as exc:
            raise StorageError("object not found") from exc

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def list(self, prefix: str):
        del prefix
        return []


class InterruptOnceStorage(MemoryStorage):
    def __init__(self):
        super().__init__()
        self.interrupt_once = True

    def get(self, key: str) -> bytes:
        if self.interrupt_once:
            self.interrupt_once = False
            raise KeyboardInterrupt
        return super().get(key)


@pytest.fixture
def migration_environment(tmp_path, monkeypatch):
    upload_directory = tmp_path / "uploads"
    upload_directory.mkdir()
    monkeypatch.setattr(settings, "UPLOAD_DIR", upload_directory)
    monkeypatch.setattr(settings, "MAX_IMAGE_UPLOAD_BYTES", 10 * 1024 * 1024)
    monkeypatch.setattr(settings, "MAX_IMAGE_WIDTH", 4000)
    monkeypatch.setattr(settings, "MAX_IMAGE_HEIGHT", 4000)
    monkeypatch.setattr(settings, "API_V1_STR", "/api/v1")
    monkeypatch.setattr(settings, "MEDIA_PUBLIC_BASE_URL", "")

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(connection, _):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    with session_factory() as db:
        user = User(
            email="migration-owner@example.test",
            canonical_email="migration-owner@example.test",
            hashed_password="test-hash",
            account_status="active",
            is_active=True,
            email_verified_at=datetime.now(timezone.utc),
        )
        db.add(user)
        db.flush()
        listing = Property(
            title="Legacy listing",
            price=100000,
            currency="MWK",
            city="Lilongwe",
            property_type="house",
            intent="sale",
            owner_id=user.id,
            status="published",
        )
        db.add(listing)
        db.commit()
        owner_id = user.id
        property_id = listing.id

    storage = MemoryStorage()

    def add_image(*, primary=False, filename=None):
        content = _image_bytes()
        image_name = filename or f"{uuid4().hex}.png"
        image_path = upload_directory / image_name
        image_path.write_bytes(content)
        with session_factory() as db:
            image = PropertyImage(
                property_id=property_id,
                image_url=f"/uploads/{image_name}",
                is_primary=primary,
            )
            db.add(image)
            db.commit()
            return image.id, content, image_path

    try:
        yield (
            session_factory,
            engine,
            upload_directory,
            storage,
            owner_id,
            property_id,
            add_image,
        )
    finally:
        engine.dispose()


def _image_bytes():
    image = Image.new("RGB", (12, 8), (20, 120, 200))
    data = BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def test_cli_defaults_to_dry_run_and_requires_execute_for_writes(
    monkeypatch,
    capsys,
):
    observed = {}

    def fake_migrate(**kwargs):
        observed.update(kwargs)
        return LegacyMediaMigrationReport(dry_run=kwargs["dry_run"])

    monkeypatch.setattr(migration_cli, "migrate_legacy_property_images", fake_migrate)
    monkeypatch.setattr(
        migration_cli,
        "get_storage_provider",
        lambda: pytest.fail("dry-run must not initialize a storage provider"),
    )

    assert migration_cli.main(["migrate"]) == 0
    assert observed["dry_run"] is True
    assert '"dry_run": true' in capsys.readouterr().out


def test_cli_execute_uses_configured_provider(monkeypatch):
    observed = {}
    provider = object()

    def fake_migrate(**kwargs):
        observed.update(kwargs)
        return LegacyMediaMigrationReport(dry_run=kwargs["dry_run"])

    monkeypatch.setattr(migration_cli, "migrate_legacy_property_images", fake_migrate)
    monkeypatch.setattr(migration_cli, "get_storage_provider", lambda: provider)

    assert migration_cli.main(["migrate", "--execute"]) == 0
    assert observed["dry_run"] is False
    assert observed["storage"] is provider


def test_dry_run_reports_candidates_without_writing_or_changing_records(
    migration_environment,
):
    session_factory, _, _, storage, _, _, add_image = migration_environment
    image_id, original, source_path = add_image()

    report = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        batch_size=1,
        dry_run=True,
    )

    assert report.scanned == 1
    assert report.candidates == 1
    assert report.migrated == 0
    assert storage.objects == {}
    assert source_path.read_bytes() == original
    with session_factory() as db:
        image = db.get(PropertyImage, image_id)
        assert image.media_asset_id is None
        assert image.image_url == f"/uploads/{source_path.name}"


def test_success_preserves_image_row_order_and_cover_selection(migration_environment):
    session_factory, _, _, storage, _, property_id, add_image = migration_environment
    first_id, first_bytes, first_path = add_image(primary=True)
    second_id, second_bytes, second_path = add_image()
    with session_factory() as db:
        listing = db.get(Property, property_id)
        listing.cover_image_id = second_id
        db.commit()

    report = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        batch_size=1,
        dry_run=False,
    )

    assert report.migrated == 2
    assert report.failed_transfers == report.failed_database == 0
    with session_factory() as db:
        listing = db.get(Property, property_id)
        images = list(
            db.execute(
                select(PropertyImage)
                .where(PropertyImage.property_id == property_id)
                .order_by(PropertyImage.id)
            ).scalars()
        )
        assert [image.id for image in images] == [first_id, second_id]
        assert [image.is_primary for image in images] == [True, False]
        assert listing.cover_image_id == second_id
        for image in images:
            asset = db.get(MediaAsset, image.media_asset_id)
            assert asset is not None
            assert asset.legacy_source_url.startswith("/uploads/")
            assert asset.moderation_status == "approved"
            assert db.execute(
                select(MediaProcessingJob).where(
                    MediaProcessingJob.media_asset_id == asset.id
                )
            ).scalar_one().action == "process"
            assert image.image_url.endswith(f"/{asset.id}/thumbnail")
    assert first_path.read_bytes() == first_bytes
    assert second_path.read_bytes() == second_bytes
    assert len(storage.objects) == 2
    assert all(storage.objects[key] in {first_bytes, second_bytes} for key in storage.objects)


def test_interrupted_transfer_retries_idempotently(migration_environment):
    session_factory, _, _, _, _, _, add_image = migration_environment
    storage = InterruptOnceStorage()
    image_id, original, source_path = add_image()

    with pytest.raises(KeyboardInterrupt):
        migrate_legacy_property_images(
            session_factory=session_factory,
            storage=storage,
            dry_run=False,
        )
    assert source_path.read_bytes() == original
    with session_factory() as db:
        assert db.get(PropertyImage, image_id).media_asset_id is None

    retried = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )
    repeated = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    assert retried.migrated == 1
    assert repeated.scanned == 0
    assert len(storage.objects) == 1
    assert storage.put_keys[0] == storage.put_keys[1]


def test_storage_failure_is_reported_and_retryable(migration_environment):
    session_factory, _, _, storage, _, _, add_image = migration_environment
    image_id, _, source_path = add_image()
    storage.fail_get_count = 1

    failed = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    assert failed.failed_transfers == 1
    assert failed.failed_transfer_image_ids == [image_id]
    assert source_path.is_file()
    retried = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )
    assert retried.migrated == 1


def test_missing_local_file_is_reported_without_reference_changes(
    migration_environment,
):
    session_factory, _, _, storage, _, _, add_image = migration_environment
    image_id, _, source_path = add_image()
    source_path.unlink()

    report = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    assert report.missing_files == 1
    assert report.missing_image_ids == [image_id]
    assert report.migrated == 0
    assert storage.objects == {}
    with session_factory() as db:
        image = db.get(PropertyImage, image_id)
        assert image.media_asset_id is None
        assert image.image_url == f"/uploads/{source_path.name}"


def test_database_failure_keeps_original_and_retry_uses_same_object(
    migration_environment,
):
    session_factory, engine, _, storage, _, _, add_image = migration_environment
    image_id, original, source_path = add_image()

    class FailOnceSession(Session):
        fail_next_commit = False

        def commit(self):
            if self.fail_next_commit:
                self.fail_next_commit = False
                raise SQLAlchemyError("synthetic database failure")
            super().commit()

    failing_factory = sessionmaker(
        bind=engine,
        class_=FailOnceSession,
        expire_on_commit=False,
    )
    FailOnceSession.fail_next_commit = True
    failed = migrate_legacy_property_images(
        session_factory=failing_factory,
        storage=storage,
        dry_run=False,
    )

    assert failed.failed_database == 1
    assert failed.migrated == 0
    assert source_path.read_bytes() == original
    with session_factory() as db:
        assert db.get(PropertyImage, image_id).media_asset_id is None

    retried = migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    assert retried.migrated == 1
    assert len(storage.objects) == 1
    assert storage.put_keys[0] == storage.put_keys[1]


def test_cleanup_requires_ready_verified_media_and_is_separate(migration_environment):
    session_factory, _, _, storage, _, _, add_image = migration_environment
    image_id, original, source_path = add_image()
    migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    blocked = cleanup_migrated_legacy_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )
    assert blocked.not_ready == 1
    assert source_path.read_bytes() == original

    assert process_next_media_job(session_factory=session_factory, storage=storage)
    preview = cleanup_migrated_legacy_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=True,
    )
    assert preview.eligible == 1
    assert preview.removed == 0
    assert source_path.read_bytes() == original

    cleaned = cleanup_migrated_legacy_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )
    assert cleaned.removed == 1
    assert not source_path.exists()
    with session_factory() as db:
        image = db.get(PropertyImage, image_id)
        asset = db.get(MediaAsset, image.media_asset_id)
        assert image.media_asset_id == asset.id
        assert asset.legacy_source_url is None


def test_cleanup_refuses_to_delete_when_remote_original_differs(migration_environment):
    session_factory, _, _, storage, _, _, add_image = migration_environment
    image_id, original, source_path = add_image()
    migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )
    assert process_next_media_job(session_factory=session_factory, storage=storage)
    with session_factory() as db:
        asset = db.get(MediaAsset, db.get(PropertyImage, image_id).media_asset_id)
        storage.objects[asset.storage_key] = b"corrupted"

    report = cleanup_migrated_legacy_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    assert report.verification_failed == 1
    assert source_path.read_bytes() == original
    with session_factory() as db:
        asset = db.get(MediaAsset, db.get(PropertyImage, image_id).media_asset_id)
        assert asset.legacy_source_url is not None


def test_cleanup_recovers_when_database_update_fails_after_file_removal(
    migration_environment,
):
    session_factory, engine, _, storage, _, _, add_image = migration_environment
    image_id, _, source_path = add_image()
    migrate_legacy_property_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )
    assert process_next_media_job(session_factory=session_factory, storage=storage)

    class FailOnceSession(Session):
        fail_next_commit = False

        def commit(self):
            if self.fail_next_commit:
                self.fail_next_commit = False
                raise SQLAlchemyError("synthetic database failure")
            super().commit()

    failing_factory = sessionmaker(
        bind=engine,
        class_=FailOnceSession,
        expire_on_commit=False,
    )
    FailOnceSession.fail_next_commit = True
    failed = cleanup_migrated_legacy_images(
        session_factory=failing_factory,
        storage=storage,
        dry_run=False,
    )

    assert failed.failed_database == 1
    assert not source_path.exists()
    with session_factory() as db:
        asset = db.get(MediaAsset, db.get(PropertyImage, image_id).media_asset_id)
        assert asset.legacy_source_url is not None

    retried = cleanup_migrated_legacy_images(
        session_factory=session_factory,
        storage=storage,
        dry_run=False,
    )

    assert retried.already_missing == 1
    with session_factory() as db:
        asset = db.get(MediaAsset, db.get(PropertyImage, image_id).media_asset_id)
        assert asset.legacy_source_url is None
