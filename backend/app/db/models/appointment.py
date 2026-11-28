from datetime import timedelta
from enum import Enum

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import relationship

from app.db.session import Base


class AppointmentStatus(str, Enum):
    SCHEDULED = "SCHEDULED"
    CHECKED_IN = "CHECKED_IN"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    NO_SHOW = "NO_SHOW"


class Appointment(Base):
    __tablename__ = "appointments"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    patient_id = Column(Integer, nullable=False)
    doctor_profile_id = Column(Integer, nullable=False)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    status = Column(String(16), nullable=False, server_default=AppointmentStatus.SCHEDULED.value)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("clinic_id", "id", name="uq_appointments_clinic_id"),
        UniqueConstraint("clinic_id", "patient_id", "id", name="uq_appointments_billing_identity"),
        UniqueConstraint("clinic_id", "patient_id", "doctor_profile_id", "id", name="uq_appointments_visit_identity"),
        ForeignKeyConstraint(
            ("clinic_id", "patient_id"), ("patients.clinic_id", "patients.id"),
            name="fk_appointments_clinic_patient", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("clinic_id", "doctor_profile_id"), ("doctor_profiles.clinic_id", "doctor_profiles.id"),
            name="fk_appointments_clinic_doctor", ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('SCHEDULED', 'CHECKED_IN', 'COMPLETED', 'CANCELLED', 'NO_SHOW')",
            name="ck_appointments_status",
        ),
        CheckConstraint(
            "CASE WHEN isfinite(starts_at) AND isfinite(ends_at) THEN "
            "EXTRACT(EPOCH FROM (ends_at - starts_at)) BETWEEN 300 AND 28800 "
            "AND mod(EXTRACT(EPOCH FROM (ends_at - starts_at)), 60) = 0 ELSE false END",
            name="ck_appointments_duration",
        ),
        ExcludeConstraint(
            (clinic_id, "="), (doctor_profile_id, "="),
            (func.tstzrange(starts_at, ends_at, "[)"), "&&"),
            where=text("status <> 'CANCELLED'"), using="gist", name="ex_appointments_doctor_slot",
        ),
        Index("ix_appointments_clinic_start_id", "clinic_id", "starts_at", "id"),
        Index("ix_appointments_clinic_doctor_start", "clinic_id", "doctor_profile_id", "starts_at"),
        Index("ix_appointments_clinic_patient_start", "clinic_id", "patient_id", "starts_at"),
    )

    # Services assign scalar IDs; these relationships are for navigation.
    patient = relationship("Patient", viewonly=True)
    doctor_profile = relationship("DoctorProfile", viewonly=True)

    @property
    def duration_minutes(self) -> int:
        return (self.ends_at - self.starts_at) // timedelta(minutes=1)
