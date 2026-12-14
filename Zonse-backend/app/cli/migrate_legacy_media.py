import argparse
import json

from app.services.media_migration import (
    cleanup_migrated_legacy_images,
    migrate_legacy_property_images,
)
from app.storage import get_storage_provider


def _add_execution_options(command: argparse.ArgumentParser) -> None:
    mode = command.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report without modifying storage or database records (default)",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        help="Apply this operation",
    )
    command.add_argument(
        "--batch-size",
        type=int,
        default=100,
        help="Maximum records processed per database batch",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate legacy local property images to configured object storage"
    )
    subparsers = parser.add_subparsers(dest="operation", required=True)
    migrate_parser = subparsers.add_parser(
        "migrate",
        help="Upload legacy originals and switch verified database references",
    )
    _add_execution_options(migrate_parser)
    cleanup_parser = subparsers.add_parser(
        "cleanup",
        help="Remove local originals only after remote and processed media verification",
    )
    _add_execution_options(cleanup_parser)
    arguments = parser.parse_args(argv)
    if arguments.batch_size < 1:
        parser.error("--batch-size must be positive")

    dry_run = not arguments.execute
    provider = None
    if arguments.operation == "cleanup" or not dry_run:
        provider = get_storage_provider()

    if arguments.operation == "migrate":
        report = migrate_legacy_property_images(
            storage=provider,
            batch_size=arguments.batch_size,
            dry_run=dry_run,
        )
    else:
        report = cleanup_migrated_legacy_images(
            storage=provider,
            batch_size=arguments.batch_size,
            dry_run=dry_run,
        )

    print(json.dumps(report.as_dict(), sort_keys=True))
    failures = (
        report.missing_files
        + report.invalid_sources
        + report.failed_validation
        + report.failed_transfers
        + report.failed_database
        + report.changed_rows
        if arguments.operation == "migrate"
        else report.verification_failed
        + report.failed_storage
        + report.failed_filesystem
        + report.failed_database
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
