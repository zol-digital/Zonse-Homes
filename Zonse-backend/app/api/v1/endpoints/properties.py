import logging
from datetime import timedelta
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.database import get_db
from app.api.v1.reference_data import require_active_category
from app.models.image import PropertyImage
from app.models.media import MediaAsset
from app.models.property import (
    Property,
    PropertyStatus,
    validate_property_status_transition,
)
from app.models.rate_limit import AbuseRateLimitEvent
from app.models.user import User
from app.schemas.property import (
    PropertyCreate,
    PropertyImageResponse,
    PropertyResponse,
    PropertyUpdate,
)
from app.security.authorization import require_listing_manager, require_property_owner
from app.security.csrf import validate_csrf_origin
from app.security.rate_limiting import (
    RateLimitScope,
    digest_client_ip,
    enforce_rate_limits,
    new_rate_limit_event,
)
from app.services.listing_signals import record_duplicate_listing_signals
from app.services.media import request_media_deletion, upload_property_media
from app.storage import managed_image_path

router = APIRouter(
    prefix="/properties",
    dependencies=[Depends(validate_csrf_origin), Depends(require_listing_manager)],
)

_EDITABLE_STATUSES = frozenset(
    {PropertyStatus.DRAFT, PropertyStatus.CHANGES_REQUESTED}
)
logger = logging.getLogger(__name__)
PROPERTY_CREATION_WINDOW = timedelta(hours=24)
PROPERTY_CREATION_ACCOUNT_LIMIT = 20
PROPERTY_CREATION_IP_LIMIT = 50


def _require_editable_listing(listing: Property) -> None:
    if PropertyStatus(listing.status) not in _EDITABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Listing cannot be edited in its current status",
        )


def _save_listing(
    db: Session,
    listing: Property,
    *,
    rate_limit_event: AbuseRateLimitEvent | None = None,
) -> Property:
    try:
        db.add(listing)
        if rate_limit_event is not None:
            db.add(rate_limit_event)
        db.commit()
        db.refresh(listing)
    except SQLAlchemyError:
        db.rollback()
        raise
    return listing


def _transition_listing(
    db: Session,
    listing: Property,
    target_status: PropertyStatus,
) -> Property:
    try:
        validate_property_status_transition(listing.status, target_status)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Listing status transition is not permitted",
        ) from exc

    listing.status = target_status.value
    return _save_listing(db, listing)


@router.post("", response_model=PropertyResponse, status_code=status.HTTP_201_CREATED)
def create_listing(
    payload: PropertyCreate,
    request: Request,
    user: User = Depends(require_listing_manager),
    db: Session = Depends(get_db),
) -> Property:
    require_active_category(db, payload.property_type)
    source_ip_digest = digest_client_ip(request)
    enforce_rate_limits(
        db,
        action="property_creation",
        window=PROPERTY_CREATION_WINDOW,
        scopes=(
            RateLimitScope(
                dimension="user_id",
                value=user.id,
                limit=PROPERTY_CREATION_ACCOUNT_LIMIT,
            ),
            RateLimitScope(
                dimension="source_ip_digest",
                value=source_ip_digest,
                limit=PROPERTY_CREATION_IP_LIMIT,
            ),
        ),
        detail="Property creation limit reached. Try again later.",
    )
    listing = Property(**payload.model_dump(), owner_id=user.id)
    return _save_listing(
        db,
        listing,
        rate_limit_event=new_rate_limit_event(
            action="property_creation",
            user_id=user.id,
            source_ip_digest=source_ip_digest,
        ),
    )


@router.get("", response_model=list[PropertyResponse])
def list_my_listings(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_listing_manager),
    db: Session = Depends(get_db),
) -> list[Property]:
    statement = (
        select(Property)
        .where(Property.owner_id == user.id)
        .order_by(Property.created_at.desc().nulls_last(), Property.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(db.execute(statement).scalars())


@router.get("/{property_id}", response_model=PropertyResponse)
def get_listing(
    listing: Property = Depends(require_property_owner),
) -> Property:
    return listing


@router.patch("/{property_id}", response_model=PropertyResponse)
def update_listing(
    payload: PropertyUpdate,
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    _require_editable_listing(listing)

    changes = payload.model_dump(exclude_unset=True)
    if "property_type" in changes:
        require_active_category(db, changes["property_type"])
    for field_name, value in changes.items():
        setattr(listing, field_name, value)
    return _save_listing(db, listing)


@router.post(
    "/{property_id}/images",
    response_model=PropertyImageResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_property_image(
    image_file: UploadFile = File(...),
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> PropertyImage:
    _require_editable_listing(listing)
    return upload_property_media(db, listing, image_file)


@router.put(
    "/{property_id}/images/{image_id}/cover",
    response_model=PropertyResponse,
)
def select_cover_image(
    image_id: int,
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    _require_editable_listing(listing)
    images = list(
        db.execute(
            select(PropertyImage).where(PropertyImage.property_id == listing.id)
        ).scalars()
    )
    selected_image = next((image for image in images if image.id == image_id), None)
    if selected_image is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Image not found",
        )

    listing.cover_image_id = selected_image.id
    for image in images:
        image.is_primary = image.id == selected_image.id
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return listing


@router.delete(
    "/{property_id}/images/{image_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_property_image(
    image_id: int,
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Response:
    _require_editable_listing(listing)
    image = db.execute(
        select(PropertyImage).where(
            PropertyImage.id == image_id,
            PropertyImage.property_id == listing.id,
        )
    ).scalar_one_or_none()
    if image is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Image not found",
        )

    asset = (
        db.get(MediaAsset, image.media_asset_id)
        if image.media_asset_id is not None
        else None
    )
    if asset is not None:
        if listing.cover_image_id == image.id:
            listing.cover_image_id = None
        try:
            request_media_deletion(db, asset)
            db.delete(image)
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    stored_path = managed_image_path(image.image_url)
    staged_delete_path = None
    if stored_path is not None:
        staged_delete_path = stored_path.with_name(
            f".{stored_path.name}.{uuid4().hex}.deleting"
        )
        try:
            stored_path.rename(staged_delete_path)
        except FileNotFoundError:
            staged_delete_path = None

    if listing.cover_image_id == image.id:
        listing.cover_image_id = None
    try:
        db.delete(image)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        if staged_delete_path is not None:
            try:
                staged_delete_path.rename(stored_path)
            except OSError:
                logger.exception("Could not restore a property image after rollback")
        raise

    if staged_delete_path is not None:
        try:
            staged_delete_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.exception("Could not remove a deleted property image file")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Image record was removed but file cleanup failed",
            ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{property_id}/submit", response_model=PropertyResponse)
def submit_listing(
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    record_duplicate_listing_signals(db, listing)
    return _transition_listing(db, listing, PropertyStatus.PENDING_REVIEW)


@router.post("/{property_id}/pause", response_model=PropertyResponse)
def pause_listing(
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    return _transition_listing(db, listing, PropertyStatus.PAUSED)


@router.post("/{property_id}/mark-rented", response_model=PropertyResponse)
def mark_listing_rented(
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    if listing.intent != "rent":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only rental listings can be marked rented",
        )
    return _transition_listing(db, listing, PropertyStatus.RENTED)


@router.post("/{property_id}/mark-sold", response_model=PropertyResponse)
def mark_listing_sold(
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    if listing.intent != "sale":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only sale listings can be marked sold",
        )
    return _transition_listing(db, listing, PropertyStatus.SOLD)


@router.post("/{property_id}/archive", response_model=PropertyResponse)
def archive_listing(
    listing: Property = Depends(require_property_owner),
    db: Session = Depends(get_db),
) -> Property:
    return _transition_listing(db, listing, PropertyStatus.ARCHIVED)
