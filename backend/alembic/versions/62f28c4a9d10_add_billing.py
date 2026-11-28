"""Add clinic-scoped billing.

Revision ID: 62f28c4a9d10
Revises: b437d8a9f021
"""

from alembic import op
from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKeyConstraint, Integer,
    Numeric, String, UniqueConstraint, func,
)

revision = "62f28c4a9d10"
down_revision = "b437d8a9f021"
branch_labels = None
depends_on = None

MAX_AMOUNT = "9999999999.99"


def upgrade():
    op.create_unique_constraint(
        "uq_appointments_billing_identity", "appointments", ["clinic_id", "patient_id", "id"],
    )
    op.create_unique_constraint(
        "uq_medical_visits_billing_identity", "medical_visits", ["clinic_id", "patient_id", "id"],
    )
    op.create_table(
        "charges",
        Column("id", Integer, primary_key=True),
        Column("clinic_id", Integer, nullable=False),
        Column("patient_id", Integer, nullable=False),
        Column("medical_visit_id", Integer),
        Column("appointment_id", Integer),
        Column("amount", Numeric(12, 2), nullable=False),
        Column("currency", String(3), nullable=False, server_default="EUR"),
        Column("description", String(12), nullable=False),
        Column("created_by_user_id", Integer, nullable=False),
        Column("charged_at", DateTime(timezone=True), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()),
        Column("cancelled_at", DateTime(timezone=True)),
        Column("cancelled_by_user_id", Integer),
        Column("idempotency_key", String(128), nullable=False),
        Column("request_fingerprint", String(64), nullable=False),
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
    )
    op.create_index("ix_charges_patient_history", "charges", ["clinic_id", "patient_id", "charged_at", "id"])
    op.create_index("ix_charges_clinic_date", "charges", ["clinic_id", "charged_at"])
    op.create_index("ix_charges_appointment", "charges", ["clinic_id", "patient_id", "appointment_id"])
    op.create_table(
        "payments",
        Column("id", Integer, primary_key=True),
        Column("clinic_id", Integer, nullable=False),
        Column("charge_id", Integer, nullable=False),
        Column("amount", Numeric(12, 2), nullable=False),
        Column("payment_method", String(13), nullable=False),
        Column("paid_at", DateTime(timezone=True), nullable=False),
        Column("recorded_by_user_id", Integer, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()),
        Column("idempotency_key", String(128), nullable=False),
        Column("request_fingerprint", String(64), nullable=False),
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
    )
    op.create_index("ix_payments_charge_history", "payments", ["clinic_id", "charge_id", "paid_at", "id"])
    op.create_index("ix_payments_clinic_date", "payments", ["clinic_id", "paid_at"])
    op.create_table(
        "payment_reversals",
        Column("id", Integer, primary_key=True),
        Column("clinic_id", Integer, nullable=False),
        Column("payment_id", Integer, nullable=False),
        Column("reversed_by_user_id", Integer, nullable=False),
        Column("reversed_at", DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()),
        ForeignKeyConstraint(
            ["clinic_id", "payment_id"], ["payments.clinic_id", "payments.id"],
            name="fk_payment_reversals_payment", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reversed_by_user_id"], ["users.id"], name="fk_payment_reversals_actor", ondelete="RESTRICT",
        ),
        UniqueConstraint("clinic_id", "payment_id", name="uq_payment_reversals_payment"),
        CheckConstraint("isfinite(reversed_at)", name="ck_payment_reversals_time"),
    )
    op.create_index("ix_payment_reversals_clinic_date", "payment_reversals", ["clinic_id", "reversed_at"])


def downgrade():
    op.drop_table("payment_reversals")
    op.drop_table("payments")
    op.drop_table("charges")
    op.drop_constraint("uq_medical_visits_billing_identity", "medical_visits", type_="unique")
    op.drop_constraint("uq_appointments_billing_identity", "appointments", type_="unique")
