from enum import Enum

from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, Integer,
    Numeric, String, UniqueConstraint, func,
)
from sqlalchemy.orm import relationship

from app.db.session import Base

MAX_AMOUNT = "9999999999.99"


class PaymentMethod(str, Enum):
    CASH = "CASH"
    CARD = "CARD"
    BANK_TRANSFER = "BANK_TRANSFER"
    OTHER = "OTHER"


class ChargeDescription(str, Enum):
    CONSULTATION = "CONSULTATION"
    SERVICE = "SERVICE"
    OTHER = "OTHER"


class Charge(Base):
    __tablename__ = "charges"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    patient_id = Column(Integer, nullable=False)
    medical_visit_id = Column(Integer)
    appointment_id = Column(Integer)
    amount = Column(Numeric(12, 2), nullable=False)
    currency = Column(String(3), nullable=False, server_default="EUR")
    description = Column(String(12), nullable=False)
    created_by_user_id = Column(Integer, nullable=False)
    charged_at = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    cancelled_at = Column(DateTime(timezone=True))
    cancelled_by_user_id = Column(Integer)
    idempotency_key = Column(String(128), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["clinic_id", "patient_id"], ["patients.clinic_id", "patients.id"],
            name="fk_charges_patient", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["clinic_id", "patient_id", "medical_visit_id"],
            ["medical_visits.clinic_id", "medical_visits.patient_id", "medical_visits.id"],
            name="fk_charges_visit", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["clinic_id", "patient_id", "appointment_id"],
            ["appointments.clinic_id", "appointments.patient_id", "appointments.id"],
            name="fk_charges_appointment", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["created_by_user_id"], ["users.id"], name="fk_charges_creator", ondelete="RESTRICT"),
        ForeignKeyConstraint(["cancelled_by_user_id"], ["users.id"], name="fk_charges_canceller", ondelete="RESTRICT"),
        UniqueConstraint("clinic_id", "id", name="uq_charges_clinic_id"),
        UniqueConstraint("medical_visit_id", name="uq_charges_visit"),
        UniqueConstraint("clinic_id", "created_by_user_id", "idempotency_key", name="uq_charges_request"),
        CheckConstraint(f"amount > 0 AND amount <= {MAX_AMOUNT}", name="ck_charges_amount"),
        CheckConstraint("currency = 'EUR'", name="ck_charges_currency"),
        CheckConstraint("description IN ('CONSULTATION', 'SERVICE', 'OTHER')", name="ck_charges_description"),
        CheckConstraint("isfinite(charged_at) AND charged_at <= created_at", name="ck_charges_time"),
        CheckConstraint(
            "(cancelled_at IS NULL AND cancelled_by_user_id IS NULL) OR "
            "(cancelled_at IS NOT NULL AND isfinite(cancelled_at) AND cancelled_at >= created_at "
            "AND cancelled_by_user_id IS NOT NULL)",
            name="ck_charges_cancellation",
        ),
        Index("ix_charges_patient_history", "clinic_id", "patient_id", "charged_at", "id"),
        Index("ix_charges_clinic_date", "clinic_id", "charged_at"),
        Index("ix_charges_appointment", "clinic_id", "patient_id", "appointment_id"),
    )

    patient = relationship("Patient", viewonly=True)
    medical_visit = relationship("MedicalVisit", viewonly=True)
    appointment = relationship("Appointment", viewonly=True)
    creator = relationship("User", foreign_keys=[created_by_user_id], viewonly=True)
    canceller = relationship("User", foreign_keys=[cancelled_by_user_id], viewonly=True)


class Payment(Base):
    __tablename__ = "payments"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    charge_id = Column(Integer, nullable=False)
    amount = Column(Numeric(12, 2), nullable=False)
    payment_method = Column(String(13), nullable=False)
    paid_at = Column(DateTime(timezone=True), nullable=False)
    recorded_by_user_id = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    idempotency_key = Column(String(128), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["clinic_id", "charge_id"], ["charges.clinic_id", "charges.id"],
            name="fk_payments_charge", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], name="fk_payments_recorder", ondelete="RESTRICT"),
        UniqueConstraint("clinic_id", "id", name="uq_payments_clinic_id"),
        UniqueConstraint("clinic_id", "recorded_by_user_id", "idempotency_key", name="uq_payments_request"),
        CheckConstraint(f"amount > 0 AND amount <= {MAX_AMOUNT}", name="ck_payments_amount"),
        CheckConstraint("payment_method IN ('CASH', 'CARD', 'BANK_TRANSFER', 'OTHER')", name="ck_payments_method"),
        CheckConstraint("isfinite(paid_at) AND paid_at <= created_at", name="ck_payments_time"),
        Index("ix_payments_charge_history", "clinic_id", "charge_id", "paid_at", "id"),
        Index("ix_payments_clinic_date", "clinic_id", "paid_at"),
    )

    charge = relationship("Charge", viewonly=True)
    recorder = relationship("User", viewonly=True)


class PaymentReversal(Base):
    __tablename__ = "payment_reversals"

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, nullable=False)
    payment_id = Column(Integer, nullable=False)
    reversed_by_user_id = Column(Integer, nullable=False)
    reversed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())

    __table_args__ = (
        ForeignKeyConstraint(
            ["clinic_id", "payment_id"], ["payments.clinic_id", "payments.id"],
            name="fk_payment_reversals_payment", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reversed_by_user_id"], ["users.id"], name="fk_payment_reversals_actor", ondelete="RESTRICT",
        ),
        UniqueConstraint("clinic_id", "payment_id", name="uq_payment_reversals_payment"),
        CheckConstraint("isfinite(reversed_at)", name="ck_payment_reversals_time"),
        Index("ix_payment_reversals_clinic_date", "clinic_id", "reversed_at"),
    )

    payment = relationship("Payment", viewonly=True)
    actor = relationship("User", viewonly=True)
