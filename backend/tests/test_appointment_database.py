from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import delete, event, func, inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Appointment, AppointmentEvent, Clinic, ClinicMembership, DoctorProfile, MembershipRole, MembershipRoleValue, Patient, User
from app.schemas.appointment import AppointmentCreate
from app.services.appointment import AppointmentError, create_appointment
from test_appointment_api import START, freeze_booking_clock


def test_appointment_migration_cycle(migrated_engine):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    try:
        command.downgrade(config, "c62f8b4e19a0")
        with migrated_engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_revision() == "c62f8b4e19a0"
            assert inspect(connection).has_table("patients")
            assert not inspect(connection).has_table("appointments")
            assert not inspect(connection).has_table("doctor_profiles")
            assert connection.scalar(text("SELECT extname FROM pg_extension WHERE extname = 'btree_gist'"))
        command.upgrade(config, "d81a9c2e47f0")
        with migrated_engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_revision() == "d81a9c2e47f0"
            assert inspect(connection).has_table("doctor_profiles")
            assert connection.scalar(text(
                "SELECT contype FROM pg_constraint WHERE conrelid = 'appointments'::regclass "
                "AND conname = 'ex_appointments_doctor_slot'"
            )) == "x"
    finally:
        command.upgrade(config, "head")


@pytest.fixture
def committed_schedule(migrated_engine):
    with Session(migrated_engine) as db, db.begin():
        clinic = Clinic(name="Synthetic concurrency")
        user = User(email="concurrency@example.test", full_name="Synthetic Doctor", hashed_password="unused")
        membership = ClinicMembership(user=user, clinic=clinic)
        doctor_role = MembershipRole(membership=membership, role=MembershipRoleValue.DOCTOR)
        owner_role = MembershipRole(membership=membership, role=MembershipRoleValue.OWNER)
        profile = DoctorProfile(clinic=clinic, user=user)
        patient = Patient(clinic=clinic, first_name="Synthetic", last_name="Patient")
        db.add_all([doctor_role, owner_role, profile, patient])
        db.flush()
        ids = clinic.id, user.id, membership.id, doctor_role.id, profile.id, patient.id

    yield ids

    clinic_id, user_id, membership_id, _, _, _ = ids
    with migrated_engine.begin() as connection:
        connection.execute(delete(AppointmentEvent).where(AppointmentEvent.clinic_id == clinic_id))
        connection.execute(delete(Appointment).where(Appointment.clinic_id == clinic_id))
        connection.execute(delete(DoctorProfile).where(DoctorProfile.clinic_id == clinic_id))
        connection.execute(delete(Patient).where(Patient.clinic_id == clinic_id))
        connection.execute(delete(MembershipRole).where(MembershipRole.membership_id == membership_id))
        connection.execute(delete(ClinicMembership).where(ClinicMembership.id == membership_id))
        connection.execute(delete(User).where(User.id == user_id))
        connection.execute(delete(Clinic).where(Clinic.id == clinic_id))


def wait_for_blocker(connection, blocker_pid, waiting_pid):
    assert blocker_pid != waiting_pid
    deadline = monotonic() + 5
    while blocker_pid not in connection.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": waiting_pid}):
        assert monotonic() < deadline, "PostgreSQL did not report the expected lock wait"
        sleep(0.01)


def appointment_insert(ids, start):
    return Appointment.__table__.insert().values(
        clinic_id=ids[0], doctor_profile_id=ids[4], patient_id=ids[5],
        starts_at=start, ends_at=start + timedelta(minutes=30),
    )


@pytest.mark.parametrize("overlaps", [True, False])
def test_concurrent_booking_transactions(migrated_engine, committed_schedule, overlaps):
    pids = Queue()
    start = START + timedelta(minutes=10 if overlaps else 30)

    def second_booking():
        with migrated_engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '12s'"))
            pids.put(connection.scalar(text("SELECT pg_backend_pid()")))
            try:
                connection.execute(appointment_insert(committed_schedule, start))
                connection.commit()
                return None
            except IntegrityError as error:
                connection.rollback()
                assert connection.scalar(text("SELECT 1")) == 1
                return error.orig.pgcode, error.orig.diag.constraint_name

    with ThreadPoolExecutor(max_workers=1) as executor:
        with migrated_engine.begin() as first:
            first_pid = first.scalar(text("SELECT pg_backend_pid()"))
            first.execute(appointment_insert(committed_schedule, START))
            second = executor.submit(second_booking)
            second_pid = pids.get(timeout=5)
            assert first_pid != second_pid
            if overlaps:
                wait_for_blocker(first, first_pid, second_pid)
            else:
                # The second transaction commits while the first still holds its locks.
                assert second.result(timeout=5) is None
        if overlaps:
            assert second.result(timeout=5) == ("23P01", "ex_appointments_doctor_slot")
    with migrated_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(Appointment)) == (1 if overlaps else 2)


@pytest.mark.parametrize("revocation_kind", ["role", "membership", "account", "profile"])
def test_revocation_commits_before_waiting_booking(migrated_engine, committed_schedule, revocation_kind):
    _, user_id, membership_id, role_id, profile_id, patient_id = committed_schedule
    pids = Queue()
    attempt_booking = Event()

    def book():
        with Session(migrated_engine) as db:
            db.execute(text("SET LOCAL statement_timeout = '12s'"))
            membership = db.get(ClinicMembership, membership_id)
            assert membership.roles
            pids.put(db.scalar(text("SELECT pg_backend_pid()")))
            assert attempt_booking.wait(timeout=10)
            with pytest.raises(AppointmentError) as error:
                create_appointment(db, membership, AppointmentCreate(
                    patient_id=patient_id, doctor_profile_id=profile_id,
                    starts_at=START.isoformat(), duration_minutes=30,
                ))
            assert db.scalar(text("SELECT 1")) == 1
            return error.value.status_code

    with ThreadPoolExecutor(max_workers=1) as executor:
        booking = executor.submit(book)
        booking_pid = pids.get(timeout=5)
        with migrated_engine.begin() as revocation:
            revoker_pid = revocation.scalar(text("SELECT pg_backend_pid()"))
            if revocation_kind == "account":
                revocation.execute(update(User).where(User.id == user_id).values(is_active=False))
            elif revocation_kind == "profile":
                revocation.execute(update(DoctorProfile).where(DoctorProfile.id == profile_id).values(is_active=False))
            else:
                revocation.execute(delete(MembershipRole).where(MembershipRole.id == role_id))
                if revocation_kind == "membership":
                    revocation.execute(delete(MembershipRole).where(MembershipRole.membership_id == membership_id))
                    revocation.execute(delete(ClinicMembership).where(ClinicMembership.id == membership_id))
            attempt_booking.set()
            wait_for_blocker(revocation, revoker_pid, booking_pid)
        assert booking.result(timeout=5) == 404
    with migrated_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(Appointment)) == 0


def test_booking_commits_before_waiting_revocation(migrated_engine, committed_schedule):
    _, _, membership_id, role_id, profile_id, patient_id = committed_schedule
    booking_pids = Queue()
    revocation_pids = Queue()
    release_booking = Event()

    def book():
        with Session(migrated_engine) as db:
            booking_pid = db.scalar(text("SELECT pg_backend_pid()"))

            @event.listens_for(db, "after_flush")
            def hold_booking(*_):
                booking_pids.put(booking_pid)
                assert release_booking.wait(timeout=10)

            return create_appointment(db, db.get(ClinicMembership, membership_id), AppointmentCreate(
                patient_id=patient_id, doctor_profile_id=profile_id,
                starts_at=START.isoformat(), duration_minutes=30,
            )).id

    def revoke():
        with migrated_engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '12s'"))
            revocation_pids.put(connection.scalar(text("SELECT pg_backend_pid()")))
            connection.execute(delete(MembershipRole).where(MembershipRole.id == role_id))

    with ThreadPoolExecutor(max_workers=2) as executor:
        booking = executor.submit(book)
        try:
            booking_pid = booking_pids.get(timeout=5)
            revocation = executor.submit(revoke)
            revocation_pid = revocation_pids.get(timeout=5)
            with migrated_engine.connect() as observer:
                wait_for_blocker(observer, booking_pid, revocation_pid)
        finally:
            release_booking.set()
        appointment_id = booking.result(timeout=5)
        revocation.result(timeout=5)
    with Session(migrated_engine) as db:
        assert db.get(Appointment, appointment_id).doctor_profile_id == profile_id
        assert db.get(MembershipRole, role_id) is None
