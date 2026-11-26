from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from pydantic.json_schema import WithJsonSchema

from app.db.models import VisitEventType, VisitStatus
from app.schemas.appointment import AppointmentTimestamp, PositiveID, parse_timestamp


def normalize_text(value: object) -> object:
    if not isinstance(value, str):
        return value
    if "\x00" in value or any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValueError("Invalid clinical text")
    return value.strip()


def normalize_optional_text(value: object) -> object:
    value = normalize_text(value)
    return None if value == "" else value


Reason = Annotated[str, Field(strict=True, min_length=1, max_length=500), BeforeValidator(normalize_text)]
OptionalText = Annotated[
    Annotated[str, Field(strict=True, max_length=4000)] | None, BeforeValidator(normalize_optional_text),
]
PatchReason = Annotated[
    Reason | None,
    BeforeValidator(lambda value: normalize_text(value) if value is not None else ""),
    WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 500}, mode="validation"),
]
PatchTimestamp = Annotated[
    datetime | None, BeforeValidator(parse_timestamp),
    WithJsonSchema({"type": "string", "format": "date-time"}, mode="validation"),
]


class VisitDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visited_at: AppointmentTimestamp
    reason: Reason
    symptoms: OptionalText = None
    diagnosis: OptionalText = None
    treatment: OptionalText = None
    notes: OptionalText = None


class VisitCreate(VisitDraft):
    doctor_profile_id: PositiveID
    appointment_id: PositiveID | None = None


class VisitVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: PositiveID


class VisitUpdate(VisitVersion):
    visited_at: PatchTimestamp = Field(default_factory=lambda: None)
    reason: PatchReason = Field(default_factory=lambda: None)
    symptoms: OptionalText = None
    diagnosis: OptionalText = None
    treatment: OptionalText = None
    notes: OptionalText = None

    @model_validator(mode="after")
    def require_change_fields(self):
        if self.model_fields_set == {"expected_version"}:
            raise ValueError("Visit update requires a field")
        return self


class VisitSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    doctor_profile_id: int
    appointment_id: int | None
    visited_at: datetime
    status: VisitStatus


class VisitRead(VisitSummary):
    patient_id: int
    created_by_user_id: int
    reason: str
    symptoms: str | None
    diagnosis: str | None
    treatment: str | None
    notes: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    finalized_at: datetime | None
    finalized_by_user_id: int | None


class VisitPage(BaseModel):
    items: list[VisitSummary]
    limit: int
    offset: int


class VisitEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_user_id: int
    event_type: VisitEventType
    version: int
    created_at: datetime


class VisitEventPage(BaseModel):
    items: list[VisitEventRead]
    limit: int
    offset: int


class MedicalRecordRead(BaseModel):
    patient_id: int
    first_name: str
    last_name: str
    draft_count: int
    finalized_count: int
    last_finalized_visit_at: datetime | None
    recent_visits: list[VisitSummary]
