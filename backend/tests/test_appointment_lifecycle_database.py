from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from queue import Queue
from threading import Event

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import event, inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Appointment, AppointmentEvent, AppointmentStatus, ClinicMembership, DoctorProfile
from app.schemas.appointment import AppointmentCreate, AppointmentReschedule
from app.services.appointment import AppointmentError, create_appointment, reschedule_appointment, transition_appointment
from test_appointment_api import START, data, freeze_booking_clock, schedule
from test_appointment_database import appointment_insert, committed_schedule, wait_for_blocker


def seed_appointment(connection, ids, start=START):
    return connection.scalar(appointment_insert(ids, start).returning(Appointment.id))


def test_history_migration_preserves_legacy_data(migrated_engine, committed_schedule):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    try:
        command.downgrade(config, "d81a9c2e47f0")
        with migrated_engine.begin() as connection:
            assert not inspect(connection).has_table("appointment_events")
            appointment_id = seed_appointment(connection, committed_schedule)
        command.upgrade(config, "e53c74a618bd")
        with Session(migrated_engine) as db:
            assert MigrationContext.configure(db.connection()).get_current_revision() == "e53c74a618bd"
            assert db.get(Appointment, appointment_id).status == "SCHEDULED"
            assert db.scalars(select(AppointmentEvent)).all() == []
            assert {fk["name"] for fk in inspect(db.connection()).get_foreign_keys("appointment_events")} == {
                "fk_appointment_events_actor", "fk_appointment_events_clinic_appointment",
            }
    finally:
        command.upgrade(config, "head")


def test_history_foreign_key_and_typed_transition(db_session, schedule):
    appointment_id = seed_appointment(db_session, (
        schedule[1][0].id, None, None, None, schedule[3]["doctor"][2].id, schedule[4][0].id,
    ))
    fields = dict(
        clinic_id=schedule[1][0].id, appointment_id=appointment_id, actor_user_id=schedule[0].id,
        event_type="CREATED", resulting_status="SCHEDULED", resulting_starts_at=START,
        resulting_ends_at=START + timedelta(minutes=30),
    )
    for changes, constraint in [
        ({"clinic_id": schedule[1][1].id}, "fk_appointment_events_clinic_appointment"),
        ({
            "event_type": "NO_SHOW", "previous_status": "SCHEDULED",
            "previous_starts_at": START, "previous_ends_at": START + timedelta(minutes=30),
        }, "ck_appointment_events_statuses"),
    ]:
        with pytest.raises(IntegrityError) as error, db_session.begin_nested():
            db_session.add(AppointmentEvent(**(fields | changes)))
            db_session.flush()
        assert error.value.orig.diag.constraint_name == constraint


def run_contended(migrated_engine, membership_id, first_operation, second_operation):
    first_pid = Queue()
    second_pid = Queue()
    release = Event()

    def run(operation, pids, hold=False):
        with Session(migrated_engine) as db:
            db.execute(text("SET LOCAL statement_timeout = '12s'"))
            pid = db.scalar(text("SELECT pg_backend_pid()"))
            membership = db.get(ClinicMembership, membership_id)
            if hold:
                @event.listens_for(db, "before_commit")
                def hold_commit(_session):
                    pids.put(pid)
                    assert release.wait(timeout=10)
            else:
                pids.put(pid)

            try:
                return operation(db, membership)
            except AppointmentError as error:
                assert db.scalar(text("SELECT 1")) == 1
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run, first_operation, first_pid, True)
        try:
            blocker = first_pid.get(timeout=5)
            second = executor.submit(run, second_operation, second_pid)
            with migrated_engine.connect() as observer:
                wait_for_blocker(observer, blocker, second_pid.get(timeout=5))
        finally:
            release.set()
        return first.result(timeout=5), second.result(timeout=5)


def test_incompatible_transitions_serialize(migrated_engine, committed_schedule, monkeypatch):
    monkeypatch.setattr("app.services.appointment.utc_now", lambda: START)
    with migrated_engine.begin() as connection:
        appointment_id = seed_appointment(connection, committed_schedule)

    def cancel(db, membership):
        return transition_appointment(db, membership, appointment_id, AppointmentStatus.CANCELLED)

    def check_in(db, membership):
        return transition_appointment(db, membership, appointment_id, AppointmentStatus.CHECKED_IN)

    first, second = run_contended(migrated_engine, committed_schedule[2], cancel, check_in)
    assert first.status == "CANCELLED" and second == 409
    with Session(migrated_engine) as db:
        assert db.get(Appointment, appointment_id).status == "CANCELLED"
        assert db.scalars(select(AppointmentEvent.event_type)).all() == ["CANCELLED"]


def test_concurrent_reschedules_compete_for_slot(migrated_engine, committed_schedule):
    with migrated_engine.begin() as connection:
        first_id = seed_appointment(connection, committed_schedule)
        second_id = seed_appointment(connection, committed_schedule, START + timedelta(hours=1))
    slot = AppointmentReschedule(starts_at=(START + timedelta(hours=2)).isoformat(), duration_minutes=30)

    first, second = run_contended(
        migrated_engine, committed_schedule[2],
        lambda db, member: reschedule_appointment(db, member, first_id, slot),
        lambda db, member: reschedule_appointment(db, member, second_id, slot),
    )
    assert first.starts_at == slot.starts_at and second == 409
    with Session(migrated_engine) as db:
        assert db.get(Appointment, second_id).starts_at == START + timedelta(hours=1)
        assert db.scalars(select(AppointmentEvent.appointment_id)).all() == [first_id]


def test_booking_waits_for_cancellation_to_release_slot(migrated_engine, committed_schedule):
    _, _, membership_id, _, doctor_id, patient_id = committed_schedule
    with migrated_engine.begin() as connection:
        appointment_id = seed_appointment(connection, committed_schedule)
    booking = AppointmentCreate(
        starts_at=START.isoformat(), duration_minutes=30, doctor_profile_id=doctor_id, patient_id=patient_id,
    )
    first, second = run_contended(
        migrated_engine, membership_id,
        lambda db, member: transition_appointment(db, member, appointment_id, AppointmentStatus.CANCELLED),
        lambda db, member: create_appointment(db, member, booking),
    )
    assert first.status == "CANCELLED" and second.status == "SCHEDULED" and first.id != second.id
    with Session(migrated_engine) as db:
        assert db.scalars(select(AppointmentEvent.event_type).order_by(AppointmentEvent.id)).all() == [
            "CANCELLED", "CREATED",
        ]


def test_reschedule_waits_for_eligibility_revocation(migrated_engine, committed_schedule):
    _, _, membership_id, _, doctor_id, _ = committed_schedule
    with migrated_engine.begin() as connection:
        appointment_id = seed_appointment(connection, committed_schedule)
    slot = AppointmentReschedule(starts_at=(START + timedelta(hours=1)).isoformat(), duration_minutes=30)

    def revoke(db, _membership):
        db.execute(update(DoctorProfile).where(DoctorProfile.id == doctor_id).values(is_active=False))
        db.commit()

    _, second = run_contended(
        migrated_engine, membership_id, revoke,
        lambda db, member: reschedule_appointment(db, member, appointment_id, slot),
    )
    assert second == 404
    with Session(migrated_engine) as db:
        assert db.get(Appointment, appointment_id).starts_at == START
        assert db.scalars(select(AppointmentEvent)).all() == []
