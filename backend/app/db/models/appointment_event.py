from enum import Enum

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, func, text
from sqlalchemy.orm import relationship

from app.db.session import Base


class AppointmentEventType(str, Enum):
    CREATED = "CREATED"
    RESCHEDULED = "RESCHEDULED"
    CHECKED_IN = "CHECKED_IN"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    NO_SHOW = "NO_SHOW"


class AppointmentEvent(Base):
    __tablename__ = "appointment_events"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    appointment_id = Column(Integer, nullable=False)
    actor_user_id = Column(Integer, ForeignKey("users.id", name="fk_appointment_events_actor", ondelete="RESTRICT"),
                           nullable=False)
    event_type = Column(String(16), nullable=False)
    previous_status = Column(String(16), nullable=True)
    resulting_status = Column(String(16), nullable=False)
    previous_starts_at = Column(DateTime(timezone=True), nullable=True)
    previous_ends_at = Column(DateTime(timezone=True), nullable=True)
    resulting_starts_at = Column(DateTime(timezone=True), nullable=False)
    resulting_ends_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())

    __table_args__ = (
        ForeignKeyConstraint(
            ("clinic_id", "appointment_id"), ("appointments.clinic_id", "appointments.id"),
            name="fk_appointment_events_clinic_appointment", ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(event_type = 'CREATED' AND previous_status IS NULL AND resulting_status = 'SCHEDULED') OR "
            "(event_type <> 'CREATED' AND previous_status IS NOT NULL AND ((event_type = 'RESCHEDULED' AND "
            "previous_status = 'SCHEDULED' AND resulting_status = 'SCHEDULED') OR (event_type = 'CHECKED_IN' "
            "AND previous_status = 'SCHEDULED' AND resulting_status = 'CHECKED_IN') OR (event_type = "
            "'COMPLETED' AND previous_status = 'CHECKED_IN' AND resulting_status = 'COMPLETED') OR "
            "(event_type = 'CANCELLED' AND previous_status IN ('SCHEDULED', 'CHECKED_IN') AND "
            "resulting_status = 'CANCELLED') OR (event_type = 'NO_SHOW' AND previous_status = 'SCHEDULED' AND "
            "resulting_status = 'NO_SHOW')))",
            name="ck_appointment_events_statuses",
        ),
        CheckConstraint(
            "isfinite(resulting_starts_at) AND isfinite(resulting_ends_at) AND resulting_starts_at < "
            "resulting_ends_at AND ((event_type = 'CREATED' AND previous_starts_at IS NULL AND "
            "previous_ends_at IS NULL) OR (event_type <> 'CREATED' AND previous_starts_at IS NOT NULL AND "
            "previous_ends_at IS NOT NULL AND isfinite(previous_starts_at) AND isfinite(previous_ends_at) AND "
            "previous_starts_at < previous_ends_at AND ((event_type = 'RESCHEDULED') = ((previous_starts_at, "
            "previous_ends_at) <> (resulting_starts_at, resulting_ends_at)))))",
            name="ck_appointment_events_slots",
        ),
        Index("ix_appointment_events_clinic_appointment_id", "clinic_id", "appointment_id", "id"),
        Index("ix_appointment_events_actor_user_id", "actor_user_id"),
        Index("uq_appointment_events_creation", "clinic_id", "appointment_id", unique=True,
              postgresql_where=text("event_type = 'CREATED'")),
    )

    appointment = relationship("Appointment", viewonly=True)
    actor = relationship("User", viewonly=True)
