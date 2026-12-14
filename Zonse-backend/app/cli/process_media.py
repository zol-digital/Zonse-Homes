import argparse
import logging
import time
from datetime import datetime, timedelta, timezone

from app.services.media import process_next_media_job, reconcile_orphaned_objects

_RECONCILE_INTERVAL = timedelta(hours=6)


def main() -> None:
    parser = argparse.ArgumentParser(description="Process durable property-media jobs")
    parser.add_argument("--once", action="store_true", help="Process at most one job")
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=5.0,
        help="Delay between queue checks when running continuously",
    )
    arguments = parser.parse_args()
    if arguments.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    next_reconciliation = datetime.now(timezone.utc)
    while True:
        if process_next_media_job():
            if arguments.once:
                return
            continue
        now = datetime.now(timezone.utc)
        if now >= next_reconciliation:
            removed = reconcile_orphaned_objects()
            logging.getLogger(__name__).info(
                "Removed %s orphaned media objects", removed
            )
            next_reconciliation = now + _RECONCILE_INTERVAL
        if arguments.once:
            return
        time.sleep(arguments.poll_seconds)


if __name__ == "__main__":
    main()
