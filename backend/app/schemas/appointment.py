from datetime import datetime, timedelta, timezone
import re
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_serializer
from pydantic.json_schema import WithJsonSchema

from app.db.models import AppointmentEventType, AppointmentStatus


_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value) or value.endswith("-00:00"):
        raise ValueError("Invalid timestamp")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError("Invalid timestamp") from None


AppointmentTimestamp = Annotated[
    datetime, BeforeValidator(parse_timestamp),
    WithJsonSchema({
        "type": "string", "format": "date-time", "pattern": f"^(?:{_TIMESTAMP.pattern})$",
        "description": "Offset-aware timestamp. Use Z or an explicit UTC offset other than -00:00.",
    }, mode="validation"),
]
PositiveID = Annotated[int, Field(strict=True, gt=0, le=2147483647)]


class AppointmentSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: AppointmentTimestamp
    duration_minutes: Annotated[int, Field(strict=True, ge=5, le=480)]

    def end_time(self) -> datetime:
        return self.starts_at + timedelta(minutes=self.duration_minutes)


class AppointmentCreate(AppointmentSlot):
    patient_id: PositiveID
    doctor_profile_id: PositiveID


class AppointmentReschedule(AppointmentSlot):
    pass


class AppointmentStatusCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppointmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    patient_id: int
    doctor_profile_id: int
    starts_at: datetime
    ends_at: datetime
    duration_minutes: int
    status: AppointmentStatus

    @field_serializer("starts_at", "ends_at")
    def serialize_utc(self, value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class AppointmentList(BaseModel):
    items: list[AppointmentRead]
    limit: int
    offset: int


class DoctorProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    is_active: bool


class SchedulableDoctor(BaseModel):
    id: int
    full_name: str



class AppointmentEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_user_id: int
    event_type: AppointmentEventType
    previous_status: AppointmentStatus | None
    resulting_status: AppointmentStatus
    previous_starts_at: datetime | None
    previous_ends_at: datetime | None
    resulting_starts_at: datetime
    resulting_ends_at: datetime
    created_at: datetime


class AppointmentHistory(BaseModel):
    has_creation_event: bool
    items: list[AppointmentEventRead]
    limit: int
    offset: int
