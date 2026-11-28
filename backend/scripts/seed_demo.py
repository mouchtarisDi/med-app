"""Explicit provisioning for the isolated Compose demo database."""

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


def demo_url(raw: str):
    url = make_url(raw)
    if (url.drivername not in {"postgresql", "postgresql+psycopg2"} or
            (url.host, url.port, url.database, url.username) != ("db-demo", 5432, "med_demo", "med_demo")
            or not url.password or url.query):
        raise ValueError("Expected the isolated db-demo endpoint")
    return url


def verify_target(connection):
    identity = connection.execute(text(
        "SELECT current_database(), current_user, current_setting('med_app.demo', true)"
    )).one()
    if tuple(identity) != ("med_demo", "med_demo", "dashboard-demo"):
        raise ValueError("Database lacks the isolated demo marker")


def seed(connection, password):
    from app.core.security import get_password_hash
    from app.db.models import (
        Appointment, AppointmentEvent, Clinic, ClinicMembership, DoctorProfile, MembershipRole,
        MembershipRoleValue, Patient, User,
    )
    from app.schemas.billing import ChargeCreate, PaymentCreate
    from app.schemas.medical_visit import VisitCreate
    from app.services.billing import cancel_charge, create_charge, record_payment, reverse_payment
    from app.services.medical_visit import create_visit, finalize_visit

    # Preserve the outer transaction when domain services commit their savepoints.
    with Session(connection, join_transaction_mode="create_savepoint") as db:
        if db.scalar(select(User.id).where(User.email == "owner-a@example.com")) is not None:
            return False
        if db.scalar(select(Clinic.id).limit(1)) is not None or db.scalar(select(User.id).limit(1)) is not None:
            raise ValueError("Demo seed requires an empty staff database")
        password_hash = get_password_hash(password)
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=1)

        for label in ("a", "b"):
            clinic = Clinic(name=f"Synthetic Clinic {label.upper()}")
            members = {}
            for name, roles in {
                "owner": ("OWNER",), "doctor": ("DOCTOR",), "secretary": ("SECRETARY",),
                "combined": ("OWNER", "DOCTOR"),
            }.items():
                user = User(email=f"{name}-{label}@example.com", full_name=f"Demo {name.title()} {label.upper()}",
                            hashed_password=password_hash)
                member = ClinicMembership(clinic=clinic, user=user)
                db.add(member)
                db.add_all(MembershipRole(membership=member, role=MembershipRoleValue(role)) for role in roles)
                members[name] = member
            doctor = DoctorProfile(clinic=clinic, user=members["doctor"].user)
            combined = DoctorProfile(clinic=clinic, user=members["combined"].user)
            patients = [Patient(clinic=clinic, first_name="Synthetic", last_name=f"Patient {index}")
                        for index in range(1, 5)]
            db.add_all([doctor, combined, *patients])
            db.flush()
            clinic_id, doctor_id = clinic.id, doctor.id
            owner, secretary = members["owner"].user_id, members["secretary"].user_id
            patient_ids = [patient.id for patient in patients]
            completed = None
            schedules = (
                ("COMPLETED", now - timedelta(days=1)), ("NO_SHOW", now - timedelta(days=2)),
                ("CANCELLED", now + timedelta(hours=1)), ("SCHEDULED", now + timedelta(hours=2)),
                ("SCHEDULED", now + timedelta(days=1)),
            )
            for index, (status, start) in enumerate(schedules):
                end = start + timedelta(minutes=30)
                booking = Appointment(clinic_id=clinic_id, patient_id=patient_ids[index % len(patients)],
                                      doctor_profile_id=doctor_id, starts_at=start, ends_at=end, status=status,
                                      created_at=min(start - timedelta(days=2), now))
                db.add(booking)
                db.flush()
                history = [("CREATED", None, "SCHEDULED", owner, booking.created_at)]
                if status == "COMPLETED":
                    completed = booking.id
                    history.extend([
                        ("CHECKED_IN", "SCHEDULED", "CHECKED_IN", secretary, start),
                        ("COMPLETED", "CHECKED_IN", "COMPLETED", members["doctor"].user_id, end),
                    ])
                if status == "NO_SHOW":
                    history.append(("NO_SHOW", "SCHEDULED", status, secretary, end))
                if status == "CANCELLED":
                    history.append(("CANCELLED", "SCHEDULED", status, secretary, now))
                for kind, previous, result, actor, when in history:
                    db.add(AppointmentEvent(
                        clinic_id=clinic_id, appointment_id=booking.id, actor_user_id=actor,
                        event_type=kind, previous_status=previous, resulting_status=result,
                        previous_starts_at=start if previous else None, previous_ends_at=end if previous else None,
                        resulting_starts_at=start, resulting_ends_at=end, created_at=when,
                    ))
            db.commit()
            visit = create_visit(db, members["owner"], patient_ids[0], VisitCreate(
                doctor_profile_id=doctor_id, appointment_id=completed,
                visited_at=(now - timedelta(days=1)).isoformat(), reason="Synthetic consultation",
            ))
            finalized = finalize_visit(db, members["doctor"], patient_ids[0], visit.id, 1)
            create_visit(db, members["owner"], patient_ids[1], VisitCreate(
                doctor_profile_id=combined.id, visited_at=now.isoformat(), reason="Synthetic follow-up",
            ))
            for index, paid in enumerate((None, "20.00", "50.00", "10.00")):
                charge = create_charge(db, clinic_id, secretary, patient_ids[index], f"demo-charge-{index}", ChargeCreate(
                    amount="50.00", description="CONSULTATION", charged_at=now.isoformat(),
                    medical_visit_id=finalized.id if index == 0 else None,
                ))
                if paid is not None:
                    payment = record_payment(db, clinic_id, secretary, charge.id, f"demo-payment-{index}", PaymentCreate(
                        amount=paid, payment_method="CARD" if index == 2 else "CASH", paid_at=now.isoformat(),
                    ))
                    if index == 3:
                        reverse_payment(db, clinic_id, owner, payment.id)
                        cancel_charge(db, clinic_id, owner, charge.id)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    if not parser.parse_args().apply:
        parser.error("--apply is required")
    try:
        url = demo_url(os.environ["DEMO_DATABASE_URL"])
        password = os.environ["DEMO_STAFF_PASSWORD"]
        if not 12 <= len(password.encode("utf-8")) <= 72:
            raise ValueError("Invalid demo password length")
        os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
        backend = Path(__file__).resolve().parents[1]
        config = Config(str(backend / "alembic.ini"))
        config.set_main_option("script_location", str(backend / "alembic"))
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                verify_target(connection)
                connection.execute(text("SELECT pg_advisory_xact_lock(6160601)"))
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                created = seed(connection, password)
        finally:
            engine.dispose()
    except Exception:
        parser.exit(1, "Demo provisioning failed. Check the selected demo target, environment and database state.\n")
    print("Synthetic demo data created." if created else "Synthetic demo already provisioned.")


if __name__ == "__main__":
    main()
