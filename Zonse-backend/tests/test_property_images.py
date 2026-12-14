from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.admin import router as admin_router
from app.api.v1.endpoints.media import router as media_router
from app.api.v1.endpoints.properties import router as properties_router
from app.config import settings
from app.database import Base, get_db
from app.exception_handlers import register_exception_handlers
from app.models.identity import UserRole
from app.models.image import PropertyImage
from app.models.media import MediaAsset, MediaAssetVariant, MediaProcessingJob
from app.models.property import Property
from app.models.reference_data import DEFAULT_PROPERTY_CATEGORIES, PropertyCategory
from app.models.user import User
from app.security.sessions import create_user_session
from app.services.media import process_next_media_job, reconcile_orphaned_objects
from app.storage import LocalObjectStorage, StorageError

_COOKIE_NAME = "zonse_session"
_ORIGIN_HEADERS = {"Origin": "http://testserver"}


class DelegatingStorage:
    def __init__(
        self,
        delegate,
        *,
        fail_put=False,
        fail_get=False,
        fail_delete_count=0,
    ):
        self.delegate = delegate
        self.fail_put = fail_put
        self.fail_get = fail_get
        self.fail_delete_count = fail_delete_count

    def put(self, key, content, content_type):
        if self.fail_put:
            raise StorageError("synthetic storage write failure")
        self.delegate.put(key, content, content_type)

    def get(self, key):
        if self.fail_get:
            raise StorageError("synthetic storage read failure")
        return self.delegate.get(key)

    def delete(self, key):
        if self.fail_delete_count:
            self.fail_delete_count -= 1
            raise StorageError("synthetic storage delete failure")
        self.delegate.delete(key)

    def list(self, prefix):
        return self.delegate.list(prefix)


@pytest.fixture
def media_environment(tmp_path, monkeypatch):
    upload_directory = tmp_path / "property-media"
    monkeypatch.setattr(settings, "UPLOAD_DIR", upload_directory)
    monkeypatch.setattr(settings, "MAX_IMAGE_UPLOAD_BYTES", 2048)
    monkeypatch.setattr(settings, "MAX_IMAGES_PER_LISTING", 20)
    monkeypatch.setattr(settings, "MAX_IMAGE_WIDTH", 4000)
    monkeypatch.setattr(settings, "MAX_IMAGE_HEIGHT", 4000)
    monkeypatch.setattr(settings, "MEDIA_STORAGE_PROVIDER", "local")
    monkeypatch.setattr(settings, "SESSION_COOKIE_NAME", _COOKIE_NAME)
    monkeypatch.setattr(settings, "SESSION_LIFETIME_SECONDS", 86400)
    monkeypatch.setattr(settings, "SESSION_COOKIE_SAMESITE", "lax")
    monkeypatch.setattr(settings, "SESSION_COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "SESSION_CSRF_TRUSTED_ORIGINS", ())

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
    assert app.models.PropertyImage.__table__ in Base.metadata.tables.values()
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with session_factory() as db:
        db.add_all(
            PropertyCategory(slug=slug, name=name)
            for slug, name in DEFAULT_PROPERTY_CATEGORIES.items()
        )
        db.commit()

    test_app = FastAPI()
    register_exception_handlers(test_app)
    test_app.include_router(auth_router, prefix="/api/v1")
    test_app.include_router(admin_router, prefix="/api/v1")
    test_app.include_router(properties_router, prefix="/api/v1")
    test_app.include_router(media_router, prefix="/api/v1")
    test_app.state.media_session_factory = session_factory

    def override_get_db():
        with session_factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = override_get_db
    with TestClient(test_app) as client:
        yield client, session_factory, upload_directory, test_app

    test_app.dependency_overrides.clear()
    engine.dispose()


def _create_user(session_factory, *, email, role="owner"):
    with session_factory() as db:
        user = User(
            email=email,
            canonical_email=email,
            hashed_password="test-hash",
            account_status="active",
            is_active=True,
            email_verified_at=datetime.now(timezone.utc),
            role="client",
        )
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role=role))
        db.commit()
        return user.id


def _issue_cookie(client, session_factory, user_id):
    with session_factory() as db:
        token, _ = create_user_session(db, user_id=user_id)
    client.cookies.set(_COOKIE_NAME, token)


def _create_property(session_factory, owner_id, *, status="draft"):
    with session_factory() as db:
        listing = Property(
            title="Test property",
            price=100000,
            currency="MWK",
            city="Lilongwe",
            property_type="house",
            intent="sale",
            owner_id=owner_id,
            status=status,
        )
        db.add(listing)
        db.commit()
        return listing.id


def _image_bytes(image_format="PNG"):
    image = Image.new("RGB", (4, 3), (20, 120, 200))
    data = BytesIO()
    image.save(data, format=image_format)
    return data.getvalue()


def _upload(
    client,
    property_id,
    *,
    content=None,
    filename="house.png",
    content_type="image/png",
    process=True,
):
    response = client.post(
        f"/api/v1/properties/{property_id}/images",
        files={
            "image_file": (
                filename,
                _image_bytes() if content is None else content,
                content_type,
            )
        },
        headers=_ORIGIN_HEADERS,
    )
    if process and response.status_code == 201:
        assert process_next_media_job(
            session_factory=client.app.state.media_session_factory
        )
    return response


def _stored_objects(upload_directory):
    return LocalObjectStorage(upload_directory).list("media/")


def _asset_path(session_factory, upload_directory, image_id):
    with session_factory() as db:
        image = db.get(PropertyImage, image_id)
        asset = db.get(MediaAsset, image.media_asset_id)
        return upload_directory.joinpath(*asset.storage_key.split("/"))


def _owned_draft(media_environment, *, email="owner@example.test"):
    client, session_factory, upload_directory, test_app = media_environment
    owner_id = _create_user(session_factory, email=email)
    _issue_cookie(client, session_factory, owner_id)
    property_id = _create_property(session_factory, owner_id)
    return client, session_factory, upload_directory, test_app, owner_id, property_id


@pytest.mark.parametrize(
    ("image_format", "filename"),
    (
        ("JPEG", "house.jpg"),
        ("PNG", "house.png"),
        ("WEBP", "house.webp"),
    ),
)
def test_upload_stores_supported_image_content_and_serves_it(
    media_environment,
    image_format,
    filename,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )

    response = _upload(
        client,
        property_id,
        content=_image_bytes(image_format),
        filename=filename,
        content_type="application/octet-stream",
    )

    assert response.status_code == 201
    image = response.json()
    assert image["processing_status"] == "pending"
    asset_id = UUID(image["image_url"].split("/media/", 1)[1].split("/", 1)[0])
    assert image["image_url"].endswith("/thumbnail")
    assert set(image["variants"]) == {"thumbnail", "medium", "large"}
    assert image["is_primary"] is False
    assert str(upload_directory) not in response.text
    served_image = client.get(image["image_url"])
    assert served_image.status_code == 200
    assert served_image.headers["content-type"] == "image/webp"
    with Image.open(BytesIO(served_image.content)) as processed:
        assert processed.format == "WEBP"
        assert processed.size == (4, 3)

    with session_factory() as db:
        stored_record = db.get(PropertyImage, image["id"])
        assert stored_record.property_id == property_id
        asset = db.get(MediaAsset, asset_id)
        original_key = asset.storage_key
        assert asset.processing_status == "ready"
        assert asset.moderation_status == "pending"
    assert Path(upload_directory, *original_key.split("/")).read_bytes() == _image_bytes(
        image_format
    )


def test_upload_uses_detected_format_instead_of_mime_type_or_filename(
    media_environment,
):
    client, _, upload_directory, _, _, property_id = _owned_draft(media_environment)

    response = _upload(
        client,
        property_id,
        content=_image_bytes("PNG"),
        filename="../../outside.jpg",
        content_type="text/plain",
    )

    assert response.status_code == 201
    assert response.json()["image_url"].endswith("/thumbnail")
    assert ".." not in response.json()["image_url"]
    assert not (upload_directory.parent / "outside.jpg").exists()


@pytest.mark.parametrize(
    ("filename", "content_type", "content", "expected_status"),
    (
        ("fake.png", "image/png", b"not an image", 400),
        ("broken.jpg", "image/jpeg", b"\x89PNG\r\n\x1a\nbroken", 400),
        ("empty.png", "image/png", b"", 400),
        ("animated.gif", "image/gif", None, 415),
        ("large.png", "image/png", b"x" * 2049, 413),
    ),
)
def test_upload_rejects_invalid_or_unsupported_content_without_files(
    media_environment,
    filename,
    content_type,
    content,
    expected_status,
):
    client, _, upload_directory, _, _, property_id = _owned_draft(media_environment)
    if filename == "animated.gif":
        content = _image_bytes("GIF")

    response = _upload(
        client,
        property_id,
        content=content,
        filename=filename,
        content_type=content_type,
    )

    assert response.status_code == expected_status
    assert _stored_objects(upload_directory) == []


def test_upload_requires_authentication_and_listing_manager_role(media_environment):
    client, session_factory, _, _, _, property_id = _owned_draft(media_environment)
    client.cookies.clear()

    assert _upload(client, property_id).status_code == 401

    seeker_id = _create_user(
        session_factory,
        email="seeker@example.test",
        role="seeker",
    )
    _issue_cookie(client, session_factory, seeker_id)
    assert _upload(client, property_id).status_code == 403


def test_image_retrieval_and_mutations_are_scoped_to_listing_owner(media_environment):
    client, session_factory, upload_directory, _, owner_id, owned_property_id = (
        _owned_draft(media_environment)
    )
    owned_image = _upload(client, owned_property_id).json()
    other_owner_id = _create_user(
        session_factory,
        email="another-owner@example.test",
    )
    other_property_id = _create_property(session_factory, other_owner_id)

    client.cookies.clear()
    _issue_cookie(client, session_factory, other_owner_id)
    foreign_upload = _upload(client, other_property_id)
    assert foreign_upload.status_code == 201
    foreign_image_id = foreign_upload.json()["id"]
    foreign_path = _asset_path(
        session_factory,
        upload_directory,
        foreign_upload.json()["id"],
    )

    client.cookies.clear()
    _issue_cookie(client, session_factory, owner_id)
    own_listing = client.get(f"/api/v1/properties/{owned_property_id}")
    assert own_listing.status_code == 200
    assert own_listing.json()["images"][0]["id"] == owned_image["id"]
    assert client.get(f"/api/v1/properties/{other_property_id}").status_code == 404
    assert _upload(client, other_property_id).status_code == 404
    assert client.get(foreign_upload.json()["image_url"]).status_code == 404
    assert client.put(
        f"/api/v1/properties/{other_property_id}/images/{foreign_image_id}/cover",
        headers=_ORIGIN_HEADERS,
    ).status_code == 404
    assert client.delete(
        f"/api/v1/properties/{other_property_id}/images/{foreign_image_id}",
        headers=_ORIGIN_HEADERS,
    ).status_code == 404

    with session_factory() as db:
        assert db.get(PropertyImage, foreign_image_id) is not None
    assert foreign_path.is_file()


def test_cover_selection_only_accepts_images_from_the_same_property(
    media_environment,
):
    client, session_factory, _, _, owner_id, first_property_id = _owned_draft(
        media_environment
    )
    second_property_id = _create_property(session_factory, owner_id)
    second_image = _upload(client, second_property_id).json()

    response = client.put(
        f"/api/v1/properties/{first_property_id}/images/{second_image['id']}/cover",
        headers=_ORIGIN_HEADERS,
    )

    assert response.status_code == 404
    assert client.delete(
        f"/api/v1/properties/{first_property_id}/images/{second_image['id']}",
        headers=_ORIGIN_HEADERS,
    ).status_code == 404
    with session_factory() as db:
        assert db.get(Property, first_property_id).cover_image_id is None
        assert db.get(PropertyImage, second_image["id"]).is_primary is False
        assert db.get(PropertyImage, second_image["id"]) is not None


def test_cover_selection_and_deletion_keep_cover_relationship_consistent(
    media_environment,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    first_image = _upload(client, property_id).json()
    second_image = _upload(client, property_id).json()

    selected = client.put(
        f"/api/v1/properties/{property_id}/images/{first_image['id']}/cover",
        headers=_ORIGIN_HEADERS,
    )
    assert selected.status_code == 200
    assert selected.json()["cover_image_id"] == first_image["id"]
    assert {
        image["id"]: image["is_primary"] for image in selected.json()["images"]
    } == {first_image["id"]: True, second_image["id"]: False}

    first_path = _asset_path(session_factory, upload_directory, first_image["id"])
    deleted = client.delete(
        f"/api/v1/properties/{property_id}/images/{first_image['id']}",
        headers=_ORIGIN_HEADERS,
    )
    assert deleted.status_code == 204
    asset_id = UUID(
        first_image["image_url"].split("/media/", 1)[1].split("/", 1)[0]
    )
    with session_factory() as db:
        deletion_job = db.execute(
            select(MediaProcessingJob).where(
                MediaProcessingJob.media_asset_id == asset_id
            )
        ).scalar_one()
        assert deletion_job.action == "delete"
        assert deletion_job.status == "queued"
    assert process_next_media_job(session_factory=session_factory)
    assert not first_path.exists()

    with session_factory() as db:
        listing = db.get(Property, property_id)
        assert listing.cover_image_id is None
        assert db.get(PropertyImage, first_image["id"]) is None
        remaining_image = db.get(PropertyImage, second_image["id"])
        assert remaining_image.is_primary is False


def test_lifecycle_restrictions_apply_to_all_image_mutations(media_environment):
    client, session_factory, upload_directory, _, owner_id, property_id = _owned_draft(
        media_environment
    )
    image = _upload(client, property_id).json()
    with session_factory() as db:
        db.get(Property, property_id).status = "published"
        db.commit()

    assert _upload(client, property_id).status_code == 409
    assert client.put(
        f"/api/v1/properties/{property_id}/images/{image['id']}/cover",
        headers=_ORIGIN_HEADERS,
    ).status_code == 409
    assert client.delete(
        f"/api/v1/properties/{property_id}/images/{image['id']}",
        headers=_ORIGIN_HEADERS,
    ).status_code == 409
    assert len(_stored_objects(upload_directory)) == 4
    with session_factory() as db:
        assert db.get(Property, property_id).owner_id == owner_id
        assert db.get(Property, property_id).cover_image_id is None
        assert db.get(PropertyImage, image["id"]) is not None


def test_upload_database_failure_rolls_back_record_and_file(
    media_environment,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )

    def fail_commit(_session):
        del _session
        raise SQLAlchemyError("synthetic transaction failure")

    event.listen(session_factory, "before_commit", fail_commit)
    try:
        response = _upload(client, property_id)
    finally:
        event.remove(session_factory, "before_commit", fail_commit)

    assert response.status_code == 503
    assert _stored_objects(upload_directory) == []
    with session_factory() as db:
        assert db.execute(select(PropertyImage)).scalars().all() == []


def test_delete_database_failure_restores_file_and_cover_reference(
    media_environment,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    image = _upload(client, property_id).json()
    image_path = _asset_path(session_factory, upload_directory, image["id"])
    with session_factory() as db:
        listing = db.get(Property, property_id)
        listing.cover_image_id = image["id"]
        db.get(PropertyImage, image["id"]).is_primary = True
        db.commit()

    def fail_commit(_session):
        del _session
        raise SQLAlchemyError("synthetic transaction failure")

    event.listen(session_factory, "before_commit", fail_commit)
    try:
        response = client.delete(
            f"/api/v1/properties/{property_id}/images/{image['id']}",
            headers=_ORIGIN_HEADERS,
        )
    finally:
        event.remove(session_factory, "before_commit", fail_commit)

    assert response.status_code == 503
    assert image_path.is_file()
    assert len(_stored_objects(upload_directory)) == 4
    with session_factory() as db:
        assert db.get(Property, property_id).cover_image_id == image["id"]
        assert db.get(PropertyImage, image["id"]) is not None


def test_image_routes_are_documented_as_multipart_and_do_not_return_paths(
    media_environment,
):
    client, _, _, test_app, _, property_id = _owned_draft(media_environment)
    upload = _upload(client, property_id)
    assert upload.status_code == 201

    paths = test_app.openapi()["paths"]
    assert "post" in paths["/api/v1/properties/{property_id}/images"]
    assert "put" in paths[
        "/api/v1/properties/{property_id}/images/{image_id}/cover"
    ]
    assert "delete" in paths["/api/v1/properties/{property_id}/images/{image_id}"]
    upload_schema_ref = paths["/api/v1/properties/{property_id}/images"]["post"][
        "requestBody"
    ]["content"]["multipart/form-data"]["schema"]["$ref"]
    upload_schema = test_app.openapi()["components"]["schemas"][
        upload_schema_ref.rsplit("/", 1)[-1]
    ]
    assert upload_schema["properties"]["image_file"]["format"] == "binary"
    assert "property-media" not in upload.text


def test_unapproved_media_requires_owner_preview_and_approved_publication(
    media_environment,
):
    client, session_factory, _, _, owner_id, property_id = _owned_draft(
        media_environment
    )
    image = _upload(client, property_id, process=False).json()
    public_url = image["image_url"]

    client.cookies.clear()
    assert client.get(public_url).status_code == 404
    _issue_cookie(client, session_factory, owner_id)
    assert client.get(public_url).status_code == 404

    moderator_id = _create_user(
        session_factory,
        email="moderator@example.test",
        role="moderator",
    )
    with session_factory() as db:
        db.get(Property, property_id).status = "pending_review"
        db.commit()
    client.cookies.clear()
    _issue_cookie(client, session_factory, moderator_id)
    approval_path = f"/api/v1/admin/listings/{property_id}/approve"
    approval_payload = {"reason": "Image review passed"}
    blocked_approval = client.post(
        approval_path,
        json=approval_payload,
        headers=_ORIGIN_HEADERS,
    )
    assert blocked_approval.status_code == 409
    with session_factory() as db:
        assert db.execute(select(MediaProcessingJob)).scalar_one().status == "queued"
    assert process_next_media_job(session_factory=session_factory)

    client.cookies.clear()
    _issue_cookie(client, session_factory, owner_id)
    owner_preview = client.get(public_url)
    assert owner_preview.status_code == 200
    assert owner_preview.headers["cache-control"] == "private, no-store"
    assert owner_preview.headers["vary"] == "Cookie"

    client.cookies.clear()
    _issue_cookie(client, session_factory, moderator_id)
    approved = client.post(
        approval_path,
        json=approval_payload,
        headers=_ORIGIN_HEADERS,
    )
    assert approved.status_code == 200
    client.cookies.clear()
    public_response = client.get(public_url)
    assert public_response.status_code == 200
    assert "public" in public_response.headers["cache-control"]
    assert "s-maxage=300" in public_response.headers["cache-control"]

    with session_factory() as db:
        db.get(Property, property_id).moderator_hidden = True
        db.commit()
    assert client.get(public_url).status_code == 404


def test_upload_rejects_dimensions_and_count_above_configured_limits(
    media_environment,
    monkeypatch,
):
    client, _, _, _, _, property_id = _owned_draft(media_environment)
    wide_image = Image.new("RGB", (4001, 1), (12, 24, 36))
    data = BytesIO()
    wide_image.save(data, format="PNG")
    dimensions_response = _upload(
        client,
        property_id,
        content=data.getvalue(),
        process=False,
    )
    assert dimensions_response.status_code == 413

    monkeypatch.setattr(settings, "MAX_IMAGES_PER_LISTING", 1)
    assert _upload(client, property_id).status_code == 201
    assert _upload(client, property_id).status_code == 409


def test_storage_write_failure_leaves_no_database_rows(
    media_environment,
    monkeypatch,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    failing_storage = DelegatingStorage(
        LocalObjectStorage(upload_directory),
        fail_put=True,
    )
    monkeypatch.setattr(
        "app.services.media.get_storage_provider",
        lambda: failing_storage,
    )

    response = _upload(client, property_id, process=False)

    assert response.status_code == 503
    assert _stored_objects(upload_directory) == []
    with session_factory() as db:
        assert db.execute(select(PropertyImage)).scalars().all() == []
        assert db.execute(select(MediaAsset)).scalars().all() == []


def test_processing_failure_retries_then_rejects_and_cleans_objects(
    media_environment,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    upload = _upload(client, property_id, process=False)
    asset_id = UUID(
        upload.json()["image_url"].split("/media/", 1)[1].split("/", 1)[0]
    )
    failing_storage = DelegatingStorage(
        LocalObjectStorage(upload_directory),
        fail_get=True,
    )

    for attempt in range(5):
        with session_factory() as db:
            job = db.execute(
                select(MediaProcessingJob).where(
                    MediaProcessingJob.media_asset_id == asset_id
                )
            ).scalar_one()
            job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        assert process_next_media_job(
            session_factory=session_factory,
            storage=failing_storage,
        )
        with session_factory() as db:
            job = db.execute(
                select(MediaProcessingJob).where(
                    MediaProcessingJob.media_asset_id == asset_id
                )
            ).scalar_one()
            asset = db.get(MediaAsset, asset_id)
            if attempt < 4:
                assert job.status == "retrying"
                assert asset.processing_status == "pending"
            else:
                assert job.status == "failed"
                assert asset.processing_status == "rejected"

    assert _stored_objects(upload_directory) == []
    with session_factory() as db:
        assert db.execute(
            select(MediaAssetVariant).where(
                MediaAssetVariant.media_asset_id == asset_id
            )
        ).scalars().all() == []


def test_failed_database_upload_cleanup_is_reconciled(
    media_environment,
    monkeypatch,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    provider = DelegatingStorage(
        LocalObjectStorage(upload_directory),
        fail_delete_count=1,
    )
    monkeypatch.setattr("app.services.media.get_storage_provider", lambda: provider)

    def fail_commit(_session):
        del _session
        raise SQLAlchemyError("synthetic transaction failure")

    event.listen(session_factory, "before_commit", fail_commit)
    try:
        response = _upload(client, property_id, process=False)
    finally:
        event.remove(session_factory, "before_commit", fail_commit)

    assert response.status_code == 503
    assert len(_stored_objects(upload_directory)) == 1
    removed = reconcile_orphaned_objects(
        session_factory=session_factory,
        storage=provider,
        now=datetime.now(timezone.utc) + timedelta(days=2),
    )
    assert removed == 1
    assert _stored_objects(upload_directory) == []


def test_delete_storage_failure_is_retried_without_losing_metadata(
    media_environment,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    image = _upload(client, property_id).json()
    asset_id = UUID(
        image["image_url"].split("/media/", 1)[1].split("/", 1)[0]
    )
    provider = DelegatingStorage(
        LocalObjectStorage(upload_directory),
        fail_delete_count=6,
    )
    response = client.delete(
        f"/api/v1/properties/{property_id}/images/{image['id']}",
        headers=_ORIGIN_HEADERS,
    )
    assert response.status_code == 204
    assert process_next_media_job(
        session_factory=session_factory,
        storage=provider,
    )
    for _ in range(5):
        with session_factory() as db:
            job = db.execute(
                select(MediaProcessingJob).where(
                    MediaProcessingJob.media_asset_id == asset_id
                )
            ).scalar_one()
            assert job.status == "retrying"
            assert db.get(MediaAsset, asset_id).deletion_requested is True
            job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        assert process_next_media_job(
            session_factory=session_factory,
            storage=provider,
        )
    provider.fail_delete_count = 0
    with session_factory() as db:
        job = db.execute(
            select(MediaProcessingJob).where(
                MediaProcessingJob.media_asset_id == asset_id
            )
        ).scalar_one()
        job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    assert process_next_media_job(
        session_factory=session_factory,
        storage=provider,
    )
    assert _stored_objects(upload_directory) == []
    with session_factory() as db:
        assert db.get(MediaAsset, asset_id) is None


def test_processed_variants_remove_exif_and_preserve_original(
    media_environment,
    monkeypatch,
):
    client, session_factory, upload_directory, _, _, property_id = _owned_draft(
        media_environment
    )
    source = Image.new("RGB", (2400, 1200), (12, 34, 56))
    exif = Image.Exif()
    exif[0x010E] = "private location metadata"
    original_buffer = BytesIO()
    source.save(original_buffer, format="JPEG", exif=exif)
    original_bytes = original_buffer.getvalue()
    monkeypatch.setattr(settings, "MAX_IMAGE_UPLOAD_BYTES", 2 * 1024 * 1024)
    response = _upload(
        client,
        property_id,
        content=original_bytes,
    )
    assert response.status_code == 201
    with session_factory() as db:
        record = db.get(PropertyImage, response.json()["id"])
        asset = db.get(MediaAsset, record.media_asset_id)
        variants = {
            row.name: row
            for row in db.execute(
                select(MediaAssetVariant).where(
                    MediaAssetVariant.media_asset_id == asset.id
                )
            ).scalars()
        }
        original_key = asset.storage_key
    assert Path(upload_directory, *original_key.split("/")).read_bytes() == original_bytes
    assert {name: (row.width, row.height) for name, row in variants.items()} == {
        "thumbnail": (320, 160),
        "medium": (960, 480),
        "large": (1600, 800),
    }
    large_path = Path(upload_directory, *variants["large"].storage_key.split("/"))
    with Image.open(large_path) as processed:
        assert not processed.getexif()
