import argparse
import getpass
import os
import sys

from app.database import SessionLocal
from app.services.admin_bootstrap import (
    MIN_BOOTSTRAP_SECRET_BYTES,
    AdminBootstrapError,
    bootstrap_first_admin,
    validate_operator_identity,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap the first Zonse Homes administrator."
    )
    parser.add_argument(
        "email",
        help="Email address of an existing active account with confirmed email",
    )
    args = parser.parse_args(argv)

    configured_secret = os.environ.get("ADMIN_BOOTSTRAP_SECRET")
    if (
        configured_secret is None
        or len(configured_secret.encode("utf-8")) < MIN_BOOTSTRAP_SECRET_BYTES
    ):
        parser.error(
            "ADMIN_BOOTSTRAP_SECRET must be configured with at least 32 bytes"
        )

    try:
        operator_identity = validate_operator_identity(
            os.environ.get("ZONSE_BOOTSTRAP_OPERATOR_ID")
        )
    except AdminBootstrapError as exc:
        print(
            f"Administrator bootstrap denied: {exc}",
            file=sys.stderr,
        )
        return 1

    supplied_secret = getpass.getpass("One-time administrator bootstrap secret: ")
    try:
        with SessionLocal() as db:
            audit = bootstrap_first_admin(
                db,
                email=args.email,
                configured_secret=configured_secret,
                supplied_secret=supplied_secret,
                operator_identity=operator_identity,
            )
    except AdminBootstrapError as exc:
        print(f"Administrator bootstrap denied: {exc}", file=sys.stderr)
        return 1

    os.environ.pop("ADMIN_BOOTSTRAP_SECRET", None)
    print(
        "Administrator bootstrap completed for "
        f"{args.email.strip().lower()} (audit record {audit.id})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
