from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel
from pydantic.json_schema import SkipJsonSchema

from app.db.models import AppointmentStatus
from app.schemas.billing import BillingSummary, Collections


class AppointmentDay(BaseModel):
    date: date
    count: int


class UpcomingAppointment(BaseModel):
    id: int
    patient_id: int
    doctor_profile_id: int
    starts_at: datetime
    ends_at: datetime
    status: AppointmentStatus


class AdministrativeMetrics(BaseModel):
    scope: Literal["clinic", "assigned"]
    total_patients: int | SkipJsonSchema[None] = None
    today_appointments: int
    appointment_counts_by_status: dict[AppointmentStatus, int]
    upcoming_appointments: list[UpcomingAppointment]
    daily_appointments: list[AppointmentDay]


class ClinicalMetrics(BaseModel):
    scope: Literal["clinic", "personal"]
    draft_visits: int
    finalized_visits: int
    finalized_in_period: int


class CollectionDay(Collections):
    date: date


class DashboardFinancial(BillingSummary):
    daily_collections: list[CollectionDay]


class DashboardRead(BaseModel):
    clinic_id: int
    timezone: str
    today: date
    from_date: date
    to_date: date
    administrative: AdministrativeMetrics | SkipJsonSchema[None] = None
    clinical: ClinicalMetrics | SkipJsonSchema[None] = None
    financial: DashboardFinancial | SkipJsonSchema[None] = None
