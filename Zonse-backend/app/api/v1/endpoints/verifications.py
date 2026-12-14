from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.models.identity import (
    BusinessVerification,
    BusinessVerificationReview,
    Organization,
    UserRole,
    VerificationDocument,
    VerificationSubmission,
)
from app.models.property import Property
from app.models.user import User
from app.models.verification import PROPERTY_VERIFICATION_CHECKS, VerificationReview
from app.schemas.verification import (
    BusinessVerificationDecisionRequest,
    BusinessVerificationReviewResponse,
    VerificationDecisionRequest,
    VerificationReviewDetailResponse,
    VerificationReviewResponse,
    VerificationSubmissionReviewResponse,
)
from app.security.authorization import require_admin
from app.security.csrf import validate_csrf_origin

router = APIRouter(
    prefix="/admin/verifications",
    dependencies=[Depends(validate_csrf_origin), Depends(require_admin)],
)

_BUSINESS_STATUS_BY_DECISION = {
    "certify": "certified",
    "reject": "rejected",
    "suspend": "suspended",
    "expire": "expired",
    "reinstate": "certified",
}


def _lock_review_subject(db: Session, lock_key: str) -> None:
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": lock_key},
        )


def _get_verification_reviews(
    db: Session,
    *,
    property_id: int | None = None,
    user_id: int | None = None,
) -> list[VerificationReview]:
    statement = select(VerificationReview).order_by(VerificationReview.id.desc())
    if property_id is not None:
        statement = statement.where(VerificationReview.property_id == property_id)
    if user_id is not None:
        statement = statement.where(VerificationReview.user_id == user_id)
    return list(db.execute(statement).scalars())


@router.get(
    "/properties/{property_id}",
    response_model=list[VerificationReviewDetailResponse],
)
def list_property_verification_reviews(
    property_id: int,
    db: Session = Depends(get_db),
) -> list[VerificationReview]:
    if db.get(Property, property_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Property not found",
        )
    return _get_verification_reviews(db, property_id=property_id)


@router.post(
    "/properties/{property_id}",
    response_model=VerificationReviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def review_property_verification(
    property_id: int,
    payload: VerificationDecisionRequest,
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> VerificationReview:
    if payload.check_type not in PROPERTY_VERIFICATION_CHECKS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This verification check does not apply to a property",
        )

    _lock_review_subject(db, f"property-verification:{property_id}:{payload.check_type}")
    listing = db.execute(
        select(Property)
        .where(Property.id == property_id)
        .with_for_update()
    ).scalar_one_or_none()
    if listing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Property not found",
        )

    review = VerificationReview(
        property_id=listing.id,
        check_type=payload.check_type,
        decision=payload.decision,
        evidence_references=payload.evidence_references,
        reason=payload.reason,
        subject_fingerprint=listing.verification_fingerprint(),
        reviewer_user_id=actor.id,
    )
    return _commit_verification_review(db, review)


@router.get(
    "/agents/{user_id}",
    response_model=list[VerificationReviewDetailResponse],
)
def list_agent_verification_reviews(
    user_id: int,
    db: Session = Depends(get_db),
) -> list[VerificationReview]:
    if not _is_agent(db, user_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent account not found",
        )
    return _get_verification_reviews(db, user_id=user_id)


@router.post(
    "/agents/{user_id}",
    response_model=VerificationReviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def review_agent_identity(
    user_id: int,
    payload: VerificationDecisionRequest,
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> VerificationReview:
    if payload.check_type != "agent_identity":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only agent identity reviews apply to an agent account",
        )
    _lock_review_subject(db, f"agent-verification:{user_id}")
    agent = db.execute(
        select(User).where(User.id == user_id).with_for_update()
    ).scalar_one_or_none()
    if agent is None or not _is_agent(db, user_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent account not found",
        )
    review = VerificationReview(
        user_id=agent.id,
        check_type=payload.check_type,
        decision=payload.decision,
        evidence_references=payload.evidence_references,
        reason=payload.reason,
        subject_fingerprint=agent.verification_fingerprint(),
        reviewer_user_id=actor.id,
    )
    return _commit_verification_review(db, review)


@router.get(
    "/businesses/{organization_id}/submissions",
    response_model=list[VerificationSubmissionReviewResponse],
)
def list_business_verification_submissions(
    organization_id: int,
    db: Session = Depends(get_db),
) -> list[VerificationSubmission]:
    if db.get(Organization, organization_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )
    statement = (
        select(VerificationSubmission)
        .options(selectinload(VerificationSubmission.documents))
        .where(VerificationSubmission.organization_id == organization_id)
        .order_by(VerificationSubmission.submitted_at.desc())
    )
    return list(db.execute(statement).scalars())


@router.post(
    "/businesses/{organization_id}",
    response_model=BusinessVerificationReviewResponse,
    status_code=status.HTTP_201_CREATED,
)
def review_business_verification(
    organization_id: int,
    payload: BusinessVerificationDecisionRequest,
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> BusinessVerificationReview:
    _lock_review_subject(db, f"business-verification:{organization_id}")
    organization = db.execute(
        select(Organization)
        .where(Organization.id == organization_id)
        .with_for_update()
    ).scalar_one_or_none()
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )

    verification = db.execute(
        select(BusinessVerification)
        .where(BusinessVerification.organization_id == organization_id)
        .with_for_update()
    ).scalar_one_or_none()
    previous_status = (
        verification.current_status if verification is not None else "not_submitted"
    )
    new_status = _BUSINESS_STATUS_BY_DECISION[payload.decision]
    submission = None

    if payload.decision in {"certify", "reject", "reinstate"}:
        submission = db.execute(
            select(VerificationSubmission)
            .where(
                VerificationSubmission.id == payload.submission_id,
                VerificationSubmission.organization_id == organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if submission is None or submission.submission_status != "pending_review":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A pending submission for this organization is required",
            )

    if payload.decision in {"certify", "reinstate"}:
        if payload.decision == "certify" and previous_status not in {
            "not_submitted",
            "pending_review",
            "rejected",
        }:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The current certification status cannot be certified again",
            )
        if payload.decision == "reinstate" and previous_status not in {
            "suspended",
            "expired",
        }:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only suspended or expired certifications can be reinstated",
            )
        documents = list(
            db.execute(
                select(VerificationDocument).where(
                    VerificationDocument.submission_id == submission.id,
                    VerificationDocument.id.in_(payload.evidence_document_ids),
                    VerificationDocument.document_status.in_(("received", "accepted")),
                )
            ).scalars()
        )
        if len(documents) != len(payload.evidence_document_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Evidence documents must belong to the pending submission",
            )
        for document in documents:
            document.document_status = "accepted"
        submission.submission_status = "approved"
    elif payload.decision == "reject":
        if previous_status == "certified":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A current certification must be suspended or expired",
            )
        submission.submission_status = "rejected"
    elif previous_status != "certified":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a current certification can be suspended or expired",
        )

    if verification is None:
        verification = BusinessVerification(
            organization_id=organization_id,
            current_status=previous_status,
        )
        db.add(verification)
        db.flush()

    now = datetime.now(timezone.utc)
    verification.current_status = new_status
    verification.reviewed_at = now
    if submission is not None:
        verification.submitted_at = submission.submitted_at
    if new_status == "certified":
        verification.expires_at = None

    review = BusinessVerificationReview(
        verification_id=verification.id,
        submission_id=submission.id if submission is not None else None,
        reviewer_user_id=actor.id,
        previous_status=previous_status,
        new_status=new_status,
        decision=payload.decision,
        reason=payload.reason,
        reviewed_at=now,
    )
    db.add(review)
    try:
        db.commit()
        db.refresh(review)
        return review
    except SQLAlchemyError:
        db.rollback()
        raise


def _is_agent(db: Session, user_id: int) -> bool:
    return (
        db.execute(
            select(UserRole.user_id).where(
                UserRole.user_id == user_id,
                UserRole.role == "agent",
            )
        ).scalar_one_or_none()
        is not None
    )


def _commit_verification_review(
    db: Session,
    review: VerificationReview,
) -> VerificationReview:
    try:
        db.add(review)
        db.commit()
        db.refresh(review)
        return review
    except SQLAlchemyError:
        db.rollback()
        raise
