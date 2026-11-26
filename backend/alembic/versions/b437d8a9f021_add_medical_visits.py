"""Add clinic-scoped medical visits and attributable change history."""

from alembic import op
import sqlalchemy as sa


revision = "b437d8a9f021"
down_revision = "e53c74a618bd"


def upgrade():
    op.create_unique_constraint(
        "uq_appointments_visit_identity", "appointments", ["clinic_id", "patient_id", "doctor_profile_id", "id"]
    )
    op.create_table(
        "medical_visits",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("clinic_id", sa.Integer, nullable=False),
        sa.Column("patient_id", sa.Integer, nullable=False),
        sa.Column("doctor_profile_id", sa.Integer, nullable=False),
        sa.Column("appointment_id", sa.Integer, nullable=True),
        sa.Column("created_by_user_id", sa.Integer, nullable=False),
        sa.Column("visited_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("symptoms", sa.String(4000), nullable=True),
        sa.Column("diagnosis", sa.String(4000), nullable=True),
        sa.Column("treatment", sa.String(4000), nullable=True),
        sa.Column("notes", sa.String(4000), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="DRAFT"),
        sa.Column("version", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finalized_by_user_id", sa.Integer, nullable=True),
        sa.ForeignKeyConstraint(
            ["clinic_id", "patient_id"], ["patients.clinic_id", "patients.id"],
            name="fk_medical_visits_clinic_patient", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["clinic_id", "doctor_profile_id"], ["doctor_profiles.clinic_id", "doctor_profiles.id"],
            name="fk_medical_visits_clinic_doctor", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["clinic_id", "patient_id", "doctor_profile_id", "appointment_id"],
            ["appointments.clinic_id", "appointments.patient_id", "appointments.doctor_profile_id", "appointments.id"],
            name="fk_medical_visits_appointment_identity", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], name="fk_medical_visits_creator", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["finalized_by_user_id"], ["users.id"], name="fk_medical_visits_finalizer", ondelete="RESTRICT"),
        sa.UniqueConstraint("clinic_id", "id", name="uq_medical_visits_clinic_id"),
        sa.UniqueConstraint("appointment_id", name="uq_medical_visits_appointment"),
        sa.CheckConstraint("char_length(reason) > 0", name="ck_medical_visits_reason"),
        sa.CheckConstraint("isfinite(visited_at)", name="ck_medical_visits_visited_at"),
        sa.CheckConstraint("version >= 1", name="ck_medical_visits_version"),
        sa.CheckConstraint(
            "(status = 'DRAFT' AND finalized_at IS NULL AND finalized_by_user_id IS NULL) OR "
            "(status = 'FINALIZED' AND finalized_at IS NOT NULL AND isfinite(finalized_at) "
            "AND finalized_at >= visited_at AND finalized_by_user_id IS NOT NULL)",
            name="ck_medical_visits_finalization",
        ),
    )
    op.create_index("ix_medical_visits_patient_history", "medical_visits", ["clinic_id","patient_id","visited_at","id"])
    op.create_index("ix_medical_visits_clinic_doctor", "medical_visits", ["clinic_id","doctor_profile_id"])
    op.create_index("ix_medical_visits_creator", "medical_visits", ["created_by_user_id"])
    op.create_index("ix_medical_visits_finalizer", "medical_visits", ["finalized_by_user_id"])
    op.create_table(
        "medical_visit_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("clinic_id", sa.Integer, nullable=False),
        sa.Column("visit_id", sa.Integer, nullable=False),
        sa.Column("actor_user_id", sa.Integer, nullable=False),
        sa.Column("event_type", sa.String(12), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.ForeignKeyConstraint(
            ["clinic_id", "visit_id"], ["medical_visits.clinic_id", "medical_visits.id"],
            name="fk_medical_visit_events_clinic_visit", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], name="fk_medical_visit_events_actor", ondelete="RESTRICT"),
        sa.UniqueConstraint("clinic_id", "visit_id", "version", name="uq_medical_visit_events_version"),
        sa.CheckConstraint(
            "(event_type = 'CREATED' AND version = 1) OR "
            "(event_type IN ('UPDATED', 'FINALIZED') AND version > 1)",
            name="ck_medical_visit_events_type_version",
        ),
    )
    op.create_index("ix_medical_visit_events_actor", "medical_visit_events", ["actor_user_id"])


def downgrade():
    op.drop_table("medical_visit_events")
    op.drop_table("medical_visits")
    op.drop_constraint("uq_appointments_visit_identity", "appointments", type_="unique")
