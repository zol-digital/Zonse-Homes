from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import math
import struct
from typing import Literal

from fastapi import HTTPException, Request, status
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.models.rate_limit import AbuseRateLimitEvent


RateLimitDimension = Literal["source_ip_digest", "user_id"]


@dataclass(frozen=True)
class RateLimitScope:
    dimension: RateLimitDimension
    value: str | int
    limit: int


def digest_client_ip(
    request: Request,
    *,
    missing_source_detail: str = "Unable to determine request source",
) -> str:
    if request.client is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=missing_source_detail,
        )

    try:
        normalized_ip = str(ipaddress.ip_address(request.client.host))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=missing_source_detail,
        ) from exc

    return hmac.new(
        settings.REPORT_IP_HASH_SECRET.encode("utf-8"),
        normalized_ip.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _lock_key(namespace: str, scope: str, value: str) -> tuple[int, int]:
    lock_digest = hashlib.sha256(
        f"{namespace}:{scope}:{value}".encode("utf-8")
    ).digest()
    return struct.unpack(">ii", lock_digest[:8])


def lock_rate_limit_subjects(
    db: Session,
    *,
    namespace: str,
    subjects: Sequence[tuple[str, str]],
) -> None:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return

    lock_keys = sorted(
        _lock_key(namespace, scope, value) for scope, value in subjects
    )
    for key_one, key_two in lock_keys:
        db.execute(
            text("SELECT pg_advisory_xact_lock(:key_one, :key_two)"),
            {"key_one": key_one, "key_two": key_two},
        )


def enforce_rate_limits(
    db: Session,
    *,
    action: str,
    window: timedelta,
    scopes: Sequence[RateLimitScope],
    detail: str,
    now: datetime | None = None,
) -> None:
    lock_rate_limit_subjects(
        db,
        namespace=action,
        subjects=tuple((scope.dimension, str(scope.value)) for scope in scopes),
    )

    current_time = now or datetime.now(timezone.utc)
    cutoff = current_time - window
    active_limits: list[datetime] = []

    for scope in scopes:
        column = getattr(AbuseRateLimitEvent, scope.dimension)
        count, oldest = db.execute(
            select(
                func.count(AbuseRateLimitEvent.id),
                func.min(AbuseRateLimitEvent.created_at),
            ).where(
                AbuseRateLimitEvent.action == action,
                column == scope.value,
                AbuseRateLimitEvent.created_at > cutoff,
            )
        ).one()
        if oldest is None or count < scope.limit:
            continue
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        active_limits.append(oldest + window)

    if not active_limits:
        return

    retry_after = max(
        1,
        math.ceil((max(active_limits) - current_time).total_seconds()),
    )
    db.rollback()
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=detail,
        headers={"Retry-After": str(retry_after)},
    )


def new_rate_limit_event(
    *,
    action: str,
    source_ip_digest: str,
    user_id: int | None = None,
    created_at: datetime | None = None,
) -> AbuseRateLimitEvent:
    return AbuseRateLimitEvent(
        action=action,
        user_id=user_id,
        source_ip_digest=source_ip_digest,
        created_at=created_at or datetime.now(timezone.utc),
    )
