import hmac
import re

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.admin_bootstrap import AdminBootstrapAudit
from app.models.identity import UserRole
from app.models.user import User
from app.security.credentials import email_match_filter, normalize_email

MIN_BOOTSTRAP_SECRET_BYTES = 32
_OPERATOR_IDENTITY_PATTERN = re.compile(r"^[^\r\n\t]{1,255}$")


class AdminBootstrapError(ValueError):
    """Raised when an initial administrator bootstrap cannot safely proceed."""


def validate_operator_identity(operator_identity: str | None) -> str:
    if (
        not isinstance(operator_identity, str)
        or not operator_identity.strip()
        or not _OPERATOR_IDENTITY_PATTERN.fullmatch(operator_identity)
    ):
        raise AdminBootstrapError(
            "ZONSE_BOOTSTRAP_OPERATOR_ID must be configured with a valid identity"
        )
    return operator_identity


def bootstrap_first_admin(
    db: Session,
    *,
    email: str,
    configured_secret: str | None,
    supplied_secret: str,
    operator_identity: str,
) -> AdminBootstrapAudit:
    validated_operator = validate_operator_identity(operator_identity)
    if (
        configured_secret is None
        or len(configured_secret.encode("utf-8")) < MIN_BOOTSTRAP_SECRET_BYTES
    ):
        raise AdminBootstrapError(
            "ADMIN_BOOTSTRAP_SECRET must be configured with at least 32 bytes"
        )
    if not hmac.compare_digest(
        configured_secret.encode("utf-8"),
        supplied_secret.encode("utf-8"),
    ):
        raise AdminBootstrapError("Bootstrap authorization failed")

    try:
        normalized_email = normalize_email(email)
    except ValueError as exc:
        raise AdminBootstrapError("The target email address is invalid") from exc

    try:
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('zonse-admin-bootstrap'))")
            )

        if db.get(AdminBootstrapAudit, 1) is not None:
            raise AdminBootstrapError("Initial administrator bootstrap was already used")
        if db.execute(
            select(UserRole.user_id).where(UserRole.role == "admin").limit(1)
        ).first() is not None:
            raise AdminBootstrapError(
                "An administrator already exists; bootstrap is unavailable"
            )

        target = db.execute(
            select(User).where(email_match_filter(normalized_email)).with_for_update()
        ).scalar_one_or_none()
        if target is None:
            raise AdminBootstrapError("The target account does not exist")
        if (
            target.account_status != "active"
            or not target.is_active
            or target.email_verified_at is None
        ):
            raise AdminBootstrapError(
                "The target account must be active and have a confirmed email"
            )

        db.add(UserRole(user_id=target.id, role="admin"))
        audit = AdminBootstrapAudit(
            id=1,
            operator_identity=validated_operator,
            target_user_id=target.id,
        )
        db.add(audit)
        db.commit()
        db.refresh(audit)
        return audit
    except SQLAlchemyError:
        db.rollback()
        raise
    except AdminBootstrapError:
        db.rollback()
        raise
