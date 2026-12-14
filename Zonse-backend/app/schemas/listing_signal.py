from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

ListingSignalType = Literal[
    "duplicate_text",
    "duplicate_image",
    "reported_suspected_scam",
    "reported_duplicate",
]
ListingSignalStatus = Literal["new", "investigating", "reviewed", "dismissed"]


class ListingSignalReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["investigating", "reviewed", "dismissed"]
    reason: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    ]
    moderator_notes: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=2000),
    ] = None


class ListingSignalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    listing_id: int
    related_listing_id: int | None
    source_report_id: UUID | None
    signal_type: ListingSignalType
    evidence_summary: dict[str, str | int | list[str]]
    status: ListingSignalStatus
    reviewer_user_id: int | None
    resolution_reason: str | None
    created_at: datetime
    reviewed_at: datetime | None
