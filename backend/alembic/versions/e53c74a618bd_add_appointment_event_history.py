"""Add appointment event history without backfilling legacy appointments."""

from alembic import op
import sqlalchemy as sa


revision = "e53c74a618bd"
down_revision = "d81a9c2e47f0"


def upgrade():
    op.create_unique_constraint("uq_appointments_clinic_id", "appointments", ["clinic_id", "id"])
    op.create_table(
        "appointment_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("clinic_id", sa.Integer, nullable=False),
        sa.Column("appointment_id", sa.Integer, nullable=False),
        sa.Column("actor_user_id", sa.Integer, nullable=False),
        sa.Column("event_type", sa.String(16), nullable=False),
        sa.Column("previous_status", sa.String(16), nullable=True),
        sa.Column("resulting_status", sa.String(16), nullable=False),
        sa.Column("previous_starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("previous_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resulting_starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resulting_ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.ForeignKeyConstraint(
            ["clinic_id", "appointment_id"], ["appointments.clinic_id", "appointments.id"],
            name="fk_appointment_events_clinic_appointment", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name="fk_appointment_events_actor", ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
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
        sa.CheckConstraint(
            "isfinite(resulting_starts_at) AND isfinite(resulting_ends_at) AND resulting_starts_at < "
            "resulting_ends_at AND ((event_type = 'CREATED' AND previous_starts_at IS NULL AND "
            "previous_ends_at IS NULL) OR (event_type <> 'CREATED' AND previous_starts_at IS NOT NULL AND "
            "previous_ends_at IS NOT NULL AND isfinite(previous_starts_at) AND isfinite(previous_ends_at) AND "
            "previous_starts_at < previous_ends_at AND ((event_type = 'RESCHEDULED') = ((previous_starts_at, "
            "previous_ends_at) <> (resulting_starts_at, resulting_ends_at)))))",
            name="ck_appointment_events_slots",
        ),
    )
    op.create_index("ix_appointment_events_clinic_appointment_id", "appointment_events",
                    ["clinic_id", "appointment_id", "id"])
    op.create_index("ix_appointment_events_actor_user_id", "appointment_events", ["actor_user_id"])
    op.create_index("uq_appointment_events_creation", "appointment_events", ["clinic_id", "appointment_id"],
                    unique=True, postgresql_where=sa.text("event_type = 'CREATED'"))


def downgrade():
    op.drop_table("appointment_events")
    op.drop_constraint("uq_appointments_clinic_id", "appointments", type_="unique")
