from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

VerificationCheckType = Literal[
    "agent_identity",
    "property_ownership",
    "property_title",
    "listing_accuracy",
    "authority_to_sell",
    "authority_to_rent",
]
VerificationDecision = Literal["reviewed", "rejected", "revoked"]
BusinessVerificationDecision = Literal[
    "certify",
    "reject",
    "suspend",
    "expire",
    "reinstate",
]

EvidenceReference = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=512),
]
ReviewReason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000),
]


class VerificationDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_type: VerificationCheckType
    decision: VerificationDecision
    evidence_references: list[EvidenceReference] = Field(
        default_factory=list,
        max_length=20,
    )
    reason: ReviewReason

    @field_validator("evidence_references")
    @classmethod
    def validate_private_evidence_references(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("Evidence references must be unique")
        if any(
            value.lower().startswith(("http://", "https://"))
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
            for value in values
        ):
            raise ValueError("Evidence references must be private storage identifiers")
        return values

    @model_validator(mode="after")
    def reviewed_decision_requires_evidence(self):
        if self.decision == "reviewed" and not self.evidence_references:
            raise ValueError("A reviewed decision requires supporting evidence")
        return self


class VerificationReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    property_id: int | None
    user_id: int | None
    check_type: VerificationCheckType
    decision: VerificationDecision
    reviewer_user_id: int
    reviewed_at: datetime


class VerificationReviewDetailResponse(VerificationReviewResponse):
    evidence_references: list[str]
    reason: str
    subject_fingerprint: str | None


class BusinessVerificationDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: BusinessVerificationDecision
    submission_id: int | None = Field(default=None, gt=0)
    evidence_document_ids: list[int] = Field(default_factory=list, max_length=20)
    reason: ReviewReason

    @field_validator("evidence_document_ids")
    @classmethod
    def validate_unique_documents(cls, values: list[int]) -> list[int]:
        if any(document_id <= 0 for document_id in values):
            raise ValueError("Evidence document IDs must be positive")
        if len(set(values)) != len(values):
            raise ValueError("Evidence document IDs must be unique")
        return values

    @model_validator(mode="after")
    def validate_submission_evidence(self):
        if self.decision in {"certify", "reinstate"}:
            if self.submission_id is None or not self.evidence_document_ids:
                raise ValueError(
                    "Certification requires a submission and reviewed documents"
                )
        elif self.decision == "reject" and self.submission_id is None:
            raise ValueError("A rejected decision requires a submission")
        elif self.decision == "reject" and self.evidence_document_ids:
            raise ValueError(
                "Evidence document IDs are only accepted for certification "
                "or reinstatement"
            )
        elif self.decision in {"suspend", "expire"} and (
            self.submission_id is not None or self.evidence_document_ids
        ):
            raise ValueError("Suspension and expiry decisions cannot reference evidence")
        return self


class BusinessVerificationReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    verification_id: int
    submission_id: int | None
    reviewer_user_id: int
    previous_status: str | None
    new_status: str
    decision: BusinessVerificationDecision
    reviewed_at: datetime


class VerificationDocumentReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_type: str
    private_storage_ref: str
    document_status: str
    uploaded_at: datetime


class VerificationSubmissionReviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    submitted_by_user_id: int
    submission_status: str
    submitted_at: datetime
    documents: list[VerificationDocumentReviewResponse]
