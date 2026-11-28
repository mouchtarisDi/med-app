from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Appointment, Charge, MedicalVisit, Patient, Payment, PaymentReversal
from app.schemas.billing import ChargeCreate, PaymentCreate
from app.services.appointment import AppointmentError
from app.services.billing import BillingError, cancel_charge, create_charge, get_charge, record_payment, reverse_payment
from test_appointment_api import START, data, schedule
from test_appointment_database import committed_schedule
from test_appointment_lifecycle_database import run_contended
from test_billing_api import CHARGE, PAYMENT
from test_medical_visit_api import seed_appointment


@pytest.fixture
def committed_billing(migrated_engine, committed_schedule):
    yield committed_schedule
    clinic_id = committed_schedule[0]
    with migrated_engine.begin() as connection:
        for model in (PaymentReversal, Payment, Charge):
            connection.execute(delete(model).where(model.clinic_id == clinic_id))


def test_billing_migration_cycle_and_metadata(migrated_engine, committed_billing):
    clinic, actor, _, _, _, patient = committed_billing
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    models = (Charge, Payment, PaymentReversal)
    with Session(migrated_engine) as db:
        charge_id = create_charge(db, clinic, actor, patient, "migration", ChargeCreate(**CHARGE)).id
        payment = record_payment(db, clinic, actor, charge_id, "migration", PaymentCreate(**PAYMENT))
        reverse_payment(db, clinic, actor, payment.id)
    try:
        command.downgrade(config, "b437d8a9f021")
        with migrated_engine.connect() as connection:
            schema = inspect(connection)
            assert MigrationContext.configure(connection).get_current_revision() == "b437d8a9f021"
            assert all(not schema.has_table(model.__tablename__) for model in models)
            assert schema.has_table("appointment_events") and schema.has_table("medical_visits")
            assert connection.scalar(select(Patient.id).where(Patient.id == patient)) == patient
    finally:
        command.upgrade(config, "head")
    with migrated_engine.connect() as connection:
        schema = inspect(connection)
        assert MigrationContext.configure(connection).get_current_revision() == "62f28c4a9d10"
        assert connection.scalar(select(Charge.id)) is None
        for model in models:
            table = model.__table__
            assert [(c["name"], c["nullable"], c["type"].compile(dialect=connection.dialect))
                    for c in schema.get_columns(table.name)] == [
                (c.name, c.nullable, c.type.compile(dialect=connection.dialect)) for c in table.columns
            ]
            checks = schema.get_check_constraints(table.name)
            uniques = schema.get_unique_constraints(table.name)
            keys = schema.get_foreign_keys(table.name)
            assert {c["name"] for c in checks + uniques + keys} == {c.name for c in table.constraints if c.name}
            assert {i["name"]: i["column_names"] for i in schema.get_indexes(table.name)
                    if not i.get("duplicates_constraint")} == {i.name: list(i.columns.keys()) for i in table.indexes}
            for fk in keys:
                model_fk = next(c for c in table.foreign_key_constraints if c.name == fk["name"])
                assert fk["constrained_columns"] == list(model_fk.column_keys)
                assert fk["referred_table"] == model_fk.referred_table.name
                assert fk["referred_columns"] == [el.column.name for el in model_fk.elements]
                assert fk["options"]["ondelete"] == "RESTRICT"
        for parent in (Appointment, MedicalVisit):
            key = next(c for c in schema.get_unique_constraints(parent.__tablename__)
                       if c["name"].endswith("_billing_identity"))
            assert key["column_names"] == ["clinic_id", "patient_id", "id"]


def test_relationship_and_value_constraints(db_session, schedule):
    owner, clinics, _, staff, patients, _ = schedule
    clinic = clinics[0].id
    patient = patients[0].id
    appointment = seed_appointment(db_session, schedule)
    visit = MedicalVisit(
        clinic_id=clinic, patient_id=patient, doctor_profile_id=staff["doctor"][2].id,
        created_by_user_id=owner.id, visited_at=START, reason="Synthetic",
    )
    other = Patient(clinic_id=clinic, first_name="Other", last_name="Synthetic")
    db_session.add_all([visit, other])
    db_session.commit()
    fields = dict(clinic_id=clinic, patient_id=patient, amount=Decimal("50.00"),
                  description="SERVICE", charged_at=ChargeCreate(**CHARGE).charged_at,
                  created_by_user_id=owner.id, idempotency_key="direct", request_fingerprint="test")
    for overrides, constraint in [
        ({"patient_id": patients[1].id}, "fk_charges_patient"),
        ({"patient_id": other.id, "medical_visit_id": visit.id}, "fk_charges_visit"),
        ({"patient_id": other.id, "appointment_id": appointment}, "fk_charges_appointment"),
        ({"clinic_id": clinics[1].id, "patient_id": patients[1].id, "medical_visit_id": visit.id}, "fk_charges_visit"),
        ({"clinic_id": clinics[1].id, "patient_id": patients[1].id, "appointment_id": appointment}, "fk_charges_appointment"),
        ({"amount": Decimal("0")}, "ck_charges_amount"),
        ({"amount": Decimal("NaN")}, "ck_charges_amount"),
        ({"currency": "USD"}, "ck_charges_currency"),
    ]:
        with pytest.raises(IntegrityError) as caught, db_session.begin_nested():
            db_session.add(Charge(**(fields | overrides)))
            db_session.flush()
        assert caught.value.orig.diag.constraint_name == constraint
    charge = Charge(**fields)
    db_session.add(charge)
    db_session.flush()
    payment_fields = dict(charge_id=charge.id, amount=Decimal("1.00"), payment_method="CASH",
                          recorded_by_user_id=owner.id, paid_at=PaymentCreate(**PAYMENT).paid_at,
                          idempotency_key="direct-payment", request_fingerprint="test")
    with pytest.raises(IntegrityError) as caught, db_session.begin_nested():
        db_session.add(Payment(clinic_id=clinics[1].id, **payment_fields))
        db_session.flush()
    assert caught.value.orig.diag.constraint_name == "fk_payments_charge"
    payment = Payment(clinic_id=clinic, **payment_fields)
    db_session.add(payment)
    db_session.flush()
    with pytest.raises(IntegrityError) as caught, db_session.begin_nested():
        db_session.add(PaymentReversal(clinic_id=clinics[1].id, payment_id=payment.id, reversed_by_user_id=owner.id))
        db_session.flush()
    assert caught.value.orig.diag.constraint_name == "fk_payment_reversals_payment"


def race(engine, ids, first, second):
    def adapt(operation):
        def execute(db, member):
            try:
                return operation(db, member.clinic_id, member.user_id)
            except BillingError as error:
                raise AppointmentError(error.status_code, error.detail) from error
        return execute

    return run_contended(engine, ids[2], adapt(first), adapt(second))


def seed_charge(engine, ids):
    with Session(engine) as db:
        return create_charge(db, ids[0], ids[1], ids[5], "seed", ChargeCreate(**CHARGE)).id


@pytest.mark.parametrize("second_command", ["payment", "cancel"])
def test_payment_blocks_competing_settlement(migrated_engine, committed_billing, second_command):
    ids = committed_billing
    charge_id = seed_charge(migrated_engine, ids)

    def pay(db, clinic, actor):
        return record_payment(db, clinic, actor, charge_id, "first", PaymentCreate(**PAYMENT))

    def compete(db, clinic, actor):
        if second_command == "cancel":
            return cancel_charge(db, clinic, actor, charge_id)
        return record_payment(db, clinic, actor, charge_id, "second", PaymentCreate(**PAYMENT))

    first, second = race(migrated_engine, ids, pay, compete)
    assert first.amount == Decimal("40.00") and second == 409
    with Session(migrated_engine) as db:
        assert db.scalars(select(Payment.id)).all() == [first.id]
        charge = get_charge(db, ids[0], charge_id)
        assert charge.cancelled_at is None and charge.outstanding_balance == Decimal("10.00")


def test_cancellation_blocks_waiting_payment(migrated_engine, committed_billing):
    ids = committed_billing
    charge_id = seed_charge(migrated_engine, ids)
    first, second = race(
        migrated_engine, ids,
        lambda db, clinic, actor: cancel_charge(db, clinic, actor, charge_id),
        lambda db, clinic, actor: record_payment(db, clinic, actor, charge_id, "pay", PaymentCreate(**PAYMENT)),
    )
    assert first.cancelled_by_user_id == ids[1] and second == 409
    with Session(migrated_engine) as db:
        assert db.scalars(select(Payment.id)).all() == []
        assert get_charge(db, ids[0], charge_id).outstanding_balance == Decimal("0.00")


@pytest.mark.parametrize("second_command", ["reverse", "cancel"])
def test_reversal_serializes_other_corrections(migrated_engine, committed_billing, second_command):
    ids = committed_billing
    charge_id = seed_charge(migrated_engine, ids)
    with Session(migrated_engine) as db:
        payment_id = record_payment(db, ids[0], ids[1], charge_id, "pay", PaymentCreate(**PAYMENT)).id

    def reverse(db, clinic, actor):
        return reverse_payment(db, clinic, actor, payment_id)

    def cancel(db, clinic, actor):
        return cancel_charge(db, clinic, actor, charge_id)

    first, second = race(migrated_engine, ids, reverse, reverse if second_command == "reverse" else cancel)
    assert first.reversed_by_user_id == ids[1]
    with Session(migrated_engine) as db:
        assert db.scalars(select(PaymentReversal.id)).all() == [first.id]
        assert db.get(Payment, payment_id).amount == Decimal("40.00")
        current = get_charge(db, ids[0], charge_id)
        if second_command == "reverse":
            assert second == 409
            assert current.cancelled_at is None and current.outstanding_balance == Decimal("50.00")
        else:
            assert second.cancelled_by_user_id == ids[1]
            assert current.cancelled_at is not None and current.outstanding_balance == Decimal("0.00")


@pytest.mark.parametrize("operation", ["charge", "payment"])
@pytest.mark.parametrize("mismatched", [False, True])
def test_duplicate_key_requests_actually_wait(migrated_engine, committed_billing, operation, mismatched):
    ids = committed_billing
    charge_id = seed_charge(migrated_engine, ids) if operation == "payment" else None

    def submit(amount):
        def execute(db, clinic, actor):
            if operation == "charge":
                command = ChargeCreate(**(CHARGE | {"amount": amount}))
                return create_charge(db, clinic, actor, ids[5], "same-key", command)
            command = PaymentCreate(**(PAYMENT | {"amount": amount}))
            return record_payment(db, clinic, actor, charge_id, "same-key", command)
        return execute

    first, second = race(migrated_engine, ids, submit("40.00"), submit("39.00" if mismatched else "40"))
    if mismatched:
        assert second == 409
    else:
        assert first == second
    model = Charge if operation == "charge" else Payment
    with Session(migrated_engine) as db:
        assert db.scalars(select(model.id).where(model.idempotency_key == "same-key")).all() == [first.id]
        assert db.get(model, first.id).request_fingerprint
