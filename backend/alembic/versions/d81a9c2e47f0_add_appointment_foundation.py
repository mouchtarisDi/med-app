"""Add clinic doctor profiles and appointment scheduling constraints."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ExcludeConstraint


revision = "d81a9c2e47f0"
down_revision = "c62f8b4e19a0"


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_unique_constraint("uq_patients_clinic_id", "patients", ["clinic_id", "id"])
    op.create_table(
        "doctor_profiles",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("clinic_id", sa.Integer, nullable=False),
        sa.Column("user_id", sa.Integer, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(["clinic_id"], ["clinics.id"], name="fk_doctor_profiles_clinic", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_doctor_profiles_user", ondelete="RESTRICT"),
        sa.UniqueConstraint("clinic_id", "user_id", name="uq_doctor_profiles_clinic_user"),
        sa.UniqueConstraint("clinic_id", "id", name="uq_doctor_profiles_clinic_id"),
    )
    op.create_index("ix_doctor_profiles_user_id", "doctor_profiles", ["user_id"])
    op.create_table(
        "appointments",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("clinic_id", sa.Integer, nullable=False),
        sa.Column("patient_id", sa.Integer, nullable=False),
        sa.Column("doctor_profile_id", sa.Integer, nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="SCHEDULED"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["clinic_id", "patient_id"], ["patients.clinic_id", "patients.id"],
            name="fk_appointments_clinic_patient", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["clinic_id", "doctor_profile_id"], ["doctor_profiles.clinic_id", "doctor_profiles.id"],
            name="fk_appointments_clinic_doctor", ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('SCHEDULED', 'CHECKED_IN', 'COMPLETED', 'CANCELLED', 'NO_SHOW')",
            name="ck_appointments_status",
        ),
        sa.CheckConstraint(
            "CASE WHEN isfinite(starts_at) AND isfinite(ends_at) THEN "
            "EXTRACT(EPOCH FROM (ends_at - starts_at)) BETWEEN 300 AND 28800 "
            "AND mod(EXTRACT(EPOCH FROM (ends_at - starts_at)), 60) = 0 ELSE false END",
            name="ck_appointments_duration",
        ),
        ExcludeConstraint(
            ("clinic_id", "="), ("doctor_profile_id", "="),
            (sa.func.tstzrange(sa.column("starts_at"), sa.column("ends_at"), "[)"), "&&"),
            where=sa.text("status <> 'CANCELLED'"), using="gist", name="ex_appointments_doctor_slot",
        ),
    )
    op.create_index("ix_appointments_clinic_start_id", "appointments", ["clinic_id", "starts_at", "id"])
    op.create_index(
        "ix_appointments_clinic_doctor_start", "appointments", ["clinic_id", "doctor_profile_id", "starts_at"]
    )
    op.create_index("ix_appointments_clinic_patient_start", "appointments", ["clinic_id", "patient_id", "starts_at"])


def downgrade():
    op.drop_table("appointments")
    op.drop_table("doctor_profiles")
    op.drop_constraint("uq_patients_clinic_id", "patients", type_="unique")
    # btree_gist may be shared by other schemas or applications.
