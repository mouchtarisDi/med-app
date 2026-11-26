from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import delete, inspect, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Appointment, AppointmentStatus, DoctorProfile, MedicalVisit, MedicalVisitEvent, MembershipRole
from app.schemas.medical_visit import VisitCreate, VisitUpdate
from app.services.appointment import AppointmentError, transition_appointment
from app.services.medical_visit import VisitError, create_visit, finalize_visit, update_visit
from test_appointment_api import START, data, schedule
from test_appointment_database import committed_schedule
from test_appointment_lifecycle_database import run_contended, seed_appointment
from test_medical_visit_api import clinical_clock, seed_appointment as seed_api_appointment


@pytest.fixture
def committed_clinic(migrated_engine, committed_schedule):
    yield committed_schedule
    with migrated_engine.begin() as connection:
        connection.execute(delete(MedicalVisitEvent).where(MedicalVisitEvent.clinic_id == committed_schedule[0]))
        connection.execute(delete(MedicalVisit).where(MedicalVisit.clinic_id == committed_schedule[0]))


def test_migration_cycle_and_model_parity(migrated_engine):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    try:
        command.downgrade(config, "e53c74a618bd")
        with migrated_engine.connect() as connection:
            schema = inspect(connection)
            assert MigrationContext.configure(connection).get_current_revision() == "e53c74a618bd"
            assert schema.has_table("appointment_events")
            assert not schema.has_table("medical_visits") and not schema.has_table("medical_visit_events")
    finally:
        command.upgrade(config, "head")
    with migrated_engine.connect() as connection:
        schema = inspect(connection)
        assert MigrationContext.configure(connection).get_current_revision() == "b437d8a9f021"
        for model in (MedicalVisit, MedicalVisitEvent):
            table = model.__table__
            columns = schema.get_columns(table.name)
            assert [(c["name"], c["nullable"], c["type"].compile(dialect=connection.dialect)) for c in columns] == [
                (c.name, c.nullable, c.type.compile(dialect=connection.dialect)) for c in table.columns
            ]
            checks = schema.get_check_constraints(table.name)
            uniques = schema.get_unique_constraints(table.name)
            keys = schema.get_foreign_keys(table.name)
            assert {c["name"] for c in checks + uniques + keys} == {c.name for c in table.constraints if c.name}
            assert {i["name"] for i in schema.get_indexes(table.name) if not i.get("duplicates_constraint")} == {
                i.name for i in table.indexes
            }
            for fk in keys:
                model_fk = next(c for c in table.foreign_key_constraints if c.name == fk["name"])
                assert fk["constrained_columns"] == list(model_fk.column_keys)
                assert fk["referred_columns"] == [element.column.name for element in model_fk.elements]
                assert fk["options"]["ondelete"] == "RESTRICT"


def test_database_enforces_link_identity(db_session, schedule):
    appointment_id = seed_api_appointment(db_session, schedule)
    fields = dict(
        clinic_id=schedule[1][0].id, patient_id=schedule[4][0].id,
        doctor_profile_id=schedule[3]["doctor"][2].id, appointment_id=appointment_id,
        created_by_user_id=schedule[0].id, visited_at=START, reason="Synthetic",
    )
    for changes, constraint in [
        ({"appointment_id": None, "patient_id": schedule[4][1].id}, "fk_medical_visits_clinic_patient"),
        ({"appointment_id": None, "doctor_profile_id": schedule[3]["foreign"][2].id}, "fk_medical_visits_clinic_doctor"),
        ({"doctor_profile_id": schedule[3]["other"][2].id}, "fk_medical_visits_appointment_identity"),
        ({"status": "FINALIZED"}, "ck_medical_visits_finalization"),
    ]:
        with pytest.raises(IntegrityError) as error, db_session.begin_nested():
            db_session.add(MedicalVisit(**(fields | changes)))
            db_session.flush()
        assert error.value.orig.diag.constraint_name == constraint


def visit_data(ids, appointment_id=None):
    return VisitCreate(
        doctor_profile_id=ids[4], appointment_id=appointment_id,
        visited_at=START.isoformat(), reason="Synthetic reason",
    )


def race(engine, ids, first, second):
    def adapt(operation):
        def execute(db, member):
            try:
                return operation(db, member)
            except VisitError as error:
                # Reuse the independent-connection harness and its recovery assertion.
                raise AppointmentError(error.status_code, error.detail) from error
        return execute

    return run_contended(engine, ids[2], adapt(first), adapt(second))


def persisted_events(engine):
    with Session(engine) as db:
        return db.execute(select(MedicalVisitEvent.event_type, MedicalVisitEvent.version)
                          .order_by(MedicalVisitEvent.version)).all()


def test_concurrent_linked_creation(migrated_engine, committed_clinic):
    ids = committed_clinic
    with migrated_engine.begin() as connection:
        appointment_id = seed_appointment(connection, ids)
        connection.execute(update(Appointment).where(Appointment.id == appointment_id).values(status="COMPLETED"))

    def create(db, member):
        return create_visit(db, member, ids[5], visit_data(ids, appointment_id))

    first, second = race(migrated_engine, ids, create, create)
    assert first.appointment_id == appointment_id and second == 409
    assert persisted_events(migrated_engine) == [("CREATED", 1)]
    with Session(migrated_engine) as db:
        assert db.scalars(select(MedicalVisit.id)).all() == [first.id]


def create_walk_in(engine, ids):
    from app.db.models import ClinicMembership
    with Session(engine) as db:
        return create_visit(db, db.get(ClinicMembership, ids[2]), ids[5], visit_data(ids)).id


@pytest.mark.parametrize("second_command", ["finalize", "edit"])
def test_finalization_serializes_with_other_writes(migrated_engine, committed_clinic, second_command):
    ids = committed_clinic
    visit_id = create_walk_in(migrated_engine, ids)

    def finalize(db, member):
        return finalize_visit(db, member, ids[5], visit_id, 1)

    def edit(db, member):
        return update_visit(db, member, ids[5], visit_id, VisitUpdate(expected_version=1, reason="Synthetic stale"))

    first, second = race(migrated_engine, ids, finalize, finalize if second_command == "finalize" else edit)
    assert first.status == "FINALIZED" and second == 409
    assert persisted_events(migrated_engine) == [("CREATED", 1), ("FINALIZED", 2)]
    with Session(migrated_engine) as db:
        assert db.get(MedicalVisit, visit_id).reason == "Synthetic reason"


def test_concurrent_edit_rejects_stale_draft(migrated_engine, committed_clinic):
    ids = committed_clinic
    visit_id = create_walk_in(migrated_engine, ids)

    def edit(db, member, reason):
        return update_visit(db, member, ids[5], visit_id, VisitUpdate(expected_version=1, reason=reason))

    first, second = race(migrated_engine, ids, lambda db, member: edit(db, member, "First"),
                         lambda db, member: edit(db, member, "Second"))
    assert first.reason == "First" and second == 409
    assert persisted_events(migrated_engine) == [("CREATED", 1), ("UPDATED", 2)]


def test_cancellation_prevents_waiting_linked_visit(migrated_engine, committed_clinic, monkeypatch):
    ids = committed_clinic
    monkeypatch.setattr("app.services.appointment.utc_now", lambda: START)
    with migrated_engine.begin() as connection:
        appointment_id = seed_appointment(connection, ids)
        connection.execute(update(Appointment).where(Appointment.id == appointment_id).values(status="CHECKED_IN"))

    first, second = race(
        migrated_engine, ids,
        lambda db, member: transition_appointment(db, member, appointment_id, AppointmentStatus.CANCELLED),
        lambda db, member: create_visit(db, member, ids[5], visit_data(ids, appointment_id)),
    )
    assert first.status == "CANCELLED" and second == 409
    assert persisted_events(migrated_engine) == []


@pytest.mark.parametrize("revocation_first", [True, False])
def test_finalization_and_revocation_lock_order(migrated_engine, committed_clinic, revocation_first):
    ids = committed_clinic
    visit_id = create_walk_in(migrated_engine, ids)

    def finalize(db, member):
        return finalize_visit(db, member, ids[5], visit_id, 1)

    def revoke(db, _member):
        db.execute(delete(MembershipRole).where(MembershipRole.id == ids[3]))
        db.commit()

    operations = (revoke, finalize) if revocation_first else (finalize, revoke)
    first, second = race(migrated_engine, ids, *operations)
    if revocation_first:
        assert second == 403
        assert persisted_events(migrated_engine) == [("CREATED", 1)]
    else:
        assert first.status == "FINALIZED"
        assert persisted_events(migrated_engine) == [("CREATED", 1), ("FINALIZED", 2)]
    with Session(migrated_engine) as db:
        assert db.get(MembershipRole, ids[3]) is None
        assert db.get(DoctorProfile, ids[4]) is not None



def test_direct_concurrent_linked_inserts_contend_on_unique_constraint(migrated_engine, committed_clinic):
    ids = committed_clinic
    with migrated_engine.begin() as connection:
        appointment_id = seed_appointment(connection, ids)
        connection.execute(update(Appointment).where(Appointment.id == appointment_id).values(status="COMPLETED"))

    def insert_visit(db, _member):
        try:
            visit = MedicalVisit(
                clinic_id=ids[0], patient_id=ids[5], doctor_profile_id=ids[4], appointment_id=appointment_id,
                created_by_user_id=ids[1], visited_at=START, reason="Synthetic",
            )
            db.add(visit)
            db.flush()
            visit_id = visit.id
            db.commit()
            return visit_id
        except IntegrityError as error:
            db.rollback()
            assert db.scalar(text("SELECT 1")) == 1
            return error.orig.pgcode, error.orig.diag.constraint_name

    first, second = run_contended(migrated_engine, ids[2], insert_visit, insert_visit)
    assert second == ("23505", "uq_medical_visits_appointment")
    with Session(migrated_engine) as db:
        assert db.scalars(select(MedicalVisit.id)).all() == [first]
