from enum import Enum

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import relationship

from app.db.session import Base


class VisitStatus(str, Enum):
    DRAFT = "DRAFT"
    FINALIZED = "FINALIZED"


class VisitEventType(str, Enum):
    CREATED = "CREATED"
    UPDATED = "UPDATED"
    FINALIZED = "FINALIZED"


class MedicalVisit(Base):
    __tablename__ = "medical_visits"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    patient_id = Column(Integer, nullable=False)
    doctor_profile_id = Column(Integer, nullable=False)
    appointment_id = Column(Integer, nullable=True)
    created_by_user_id = Column(Integer, nullable=False)
    visited_at = Column(DateTime(timezone=True), nullable=False)
    reason = Column(String(500), nullable=False)
    symptoms = Column(String(4000), nullable=True)
    diagnosis = Column(String(4000), nullable=True)
    treatment = Column(String(4000), nullable=True)
    notes = Column(String(4000), nullable=True)
    status = Column(String(12), nullable=False, server_default="DRAFT")
    version = Column(Integer, nullable=False, server_default=text("1"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    finalized_at = Column(DateTime(timezone=True), nullable=True)
    finalized_by_user_id = Column(Integer, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["clinic_id", "patient_id"], ["patients.clinic_id", "patients.id"],
            name="fk_medical_visits_clinic_patient", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["clinic_id", "doctor_profile_id"], ["doctor_profiles.clinic_id", "doctor_profiles.id"],
            name="fk_medical_visits_clinic_doctor", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["clinic_id", "patient_id", "doctor_profile_id", "appointment_id"],
            ["appointments.clinic_id", "appointments.patient_id", "appointments.doctor_profile_id", "appointments.id"],
            name="fk_medical_visits_appointment_identity", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["created_by_user_id"], ["users.id"], name="fk_medical_visits_creator", ondelete="RESTRICT"),
        ForeignKeyConstraint(["finalized_by_user_id"], ["users.id"], name="fk_medical_visits_finalizer", ondelete="RESTRICT"),
        UniqueConstraint("clinic_id", "id", name="uq_medical_visits_clinic_id"),
        UniqueConstraint("clinic_id", "patient_id", "id", name="uq_medical_visits_billing_identity"),
        UniqueConstraint("appointment_id", name="uq_medical_visits_appointment"),
        CheckConstraint("char_length(reason) > 0", name="ck_medical_visits_reason"),
        CheckConstraint("isfinite(visited_at)", name="ck_medical_visits_visited_at"),
        CheckConstraint("version >= 1", name="ck_medical_visits_version"),
        CheckConstraint(
            "(status = 'DRAFT' AND finalized_at IS NULL AND finalized_by_user_id IS NULL) OR "
            "(status = 'FINALIZED' AND finalized_at IS NOT NULL AND isfinite(finalized_at) "
            "AND finalized_at >= visited_at AND finalized_by_user_id IS NOT NULL)",
            name="ck_medical_visits_finalization",
        ),
        Index("ix_medical_visits_patient_history", "clinic_id", "patient_id", "visited_at", "id"),
        Index("ix_medical_visits_clinic_doctor", "clinic_id", "doctor_profile_id"),
        Index("ix_medical_visits_creator", "created_by_user_id"),
        Index("ix_medical_visits_finalizer", "finalized_by_user_id"),
    )

    patient = relationship("Patient", viewonly=True)
    doctor_profile = relationship("DoctorProfile", viewonly=True)
    appointment = relationship("Appointment", viewonly=True)
    creator = relationship("User", foreign_keys=[created_by_user_id], viewonly=True)
    finalizer = relationship("User", foreign_keys=[finalized_by_user_id], viewonly=True)


class MedicalVisitEvent(Base):
    __tablename__ = "medical_visit_events"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    visit_id = Column(Integer, nullable=False)
    actor_user_id = Column(Integer, nullable=False)
    event_type = Column(String(12), nullable=False)
    version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())

    __table_args__ = (
        ForeignKeyConstraint(
            ["clinic_id", "visit_id"], ["medical_visits.clinic_id", "medical_visits.id"],
            name="fk_medical_visit_events_clinic_visit", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["actor_user_id"], ["users.id"], name="fk_medical_visit_events_actor", ondelete="RESTRICT"),
        UniqueConstraint("clinic_id", "visit_id", "version", name="uq_medical_visit_events_version"),
        CheckConstraint(
            "(event_type = 'CREATED' AND version = 1) OR "
            "(event_type IN ('UPDATED', 'FINALIZED') AND version > 1)",
            name="ck_medical_visit_events_type_version",
        ),
        Index("ix_medical_visit_events_actor", "actor_user_id"),
    )

    visit = relationship("MedicalVisit", viewonly=True)
    actor = relationship("User", viewonly=True)
