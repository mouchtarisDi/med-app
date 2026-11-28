from datetime import datetime, timedelta, timezone
import secrets

import pytest

from app.db.models import MembershipRole, User
from test_appointment_api import client, data, headers, schedule


def test_clinic_discovery_is_current_and_user_scoped(client, schedule, db_session):
    owner, clinics, memberships, staff, _, _ = schedule
    assert client.get("/auth/clinics").status_code == 401
    token = headers(owner)
    response = client.get("/auth/clinics", headers=token)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    first, second = response.json()
    assert {entry["id"] for entry in (first, second)} == {clinic.id for clinic in clinics}
    assert first["roles"] == ["OWNER"] and "payments.reverse" in first["permissions"]
    assert second["roles"] == second["permissions"] == []
    combined = client.get("/auth/clinics", headers=headers(staff["combined"][0])).json()
    assert len(combined) == 1 and combined[0]["roles"] == ["DOCTOR", "SECRETARY"]
    assert "payments.manage" in combined[0]["permissions"] and "payments.reverse" not in combined[0]["permissions"]
    assert "medical_records.read" in combined[0]["permissions"]
    db_session.delete(db_session.get(MembershipRole, schedule[2][0].roles[0].id))
    db_session.commit()
    assert client.get("/auth/clinics", headers=token).json()[0]["permissions"] == []
    unassigned = User(email="unassigned@example.test", full_name="Unassigned", hashed_password="unused")
    db_session.add(unassigned)
    db_session.commit()
    assert client.get("/auth/clinics", headers=headers(unassigned)).json() == []


def test_openapi_has_staff_routes_and_runtime_formats(client):
    from app.main import app

    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert {"/auth/clinics", "/clinics/{clinic_id}/dashboard",
            "/clinics/{clinic_id}/patients/{patient_id}/medical-record"} <= paths.keys()
    assert schema["components"]["securitySchemes"]["OAuth2PasswordBearer"]["flows"]["password"]["tokenUrl"] == "/auth/login"
    tracked = []
    for path, operations in paths.items():
        for verb, operation in operations.items():
            tracked.append(operation["operationId"])
            if path.startswith("/clinics/") or path in {"/auth/me", "/auth/clinics"}:
                assert operation["security"] == [{"OAuth2PasswordBearer": []}]
    assert len(set(tracked)) == len(tracked)
    models = schema["components"]["schemas"]
    assert models["AppointmentCreate"]["properties"]["starts_at"]["format"] == "date-time"
    assert models["AppointmentCreate"]["properties"]["starts_at"]["pattern"].startswith("^")
    assert "expected_version" in models["VisitUpdate"]["required"]
    assert "expected_version" in models["VisitVersion"]["required"]
    assert models["ChargeCreate"]["properties"]["amount"]["type"] == "string"
    assert models["ChargeCreate"]["properties"]["amount"]["pattern"]
    for path in ("/clinics/{clinic_id}/patients/{patient_id}/charges", "/clinics/{clinic_id}/charges/{charge_id}/payments"):
        assert any(item["name"] == "Idempotency-Key" and item["required"]
                   for item in paths[path]["post"]["parameters"])
    assert app.openapi() == schema


def test_end_to_end_staff_handoff(client, schedule, db_session, monkeypatch):
    from app.core.security import get_password_hash

    owner, clinics, _, staff, _, _ = schedule
    doctor, _, profile = staff["doctor"]
    secretary = staff["secretary"][0]
    password = secrets.token_urlsafe(20)
    hashed = get_password_hash(password)
    for label, user in (("owner", owner), ("doctor", doctor), ("secretary", secretary)):
        user.email = f"staff-workflow-{label}@example.com"
        user.hashed_password = hashed
    db_session.commit()

    def login(user):
        response = client.post("/auth/login", data={"username": user.email, "password": password})
        assert response.status_code == 200
        auth = {"Authorization": "Bearer " + response.json()["access_token"]}
        assert client.get("/auth/me", headers=auth).json()["id"] == user.id
        return auth

    owner_auth, doctor_auth, secretary_auth = [login(user) for user in (owner, doctor, secretary)]
    selection = client.get("/auth/clinics", headers=secretary_auth).json()
    assert [entry["id"] for entry in selection] == [clinics[0].id]
    base = f"/clinics/{selection[0]['id']}"
    patient = client.post(base + "/patients", headers=secretary_auth,
                          json={"first_name": "Synthetic", "last_name": "Workflow"})
    assert patient.status_code == 201
    patient_id = patient.json()["id"]
    assert client.get(f"/clinics/{clinics[1].id}/patients/{patient_id}", headers=secretary_auth).status_code == 404
    now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
    monkeypatch.setattr("app.services.appointment.utc_now", lambda: now)
    monkeypatch.setattr("app.services.medical_visit.utc_now", lambda: now + timedelta(minutes=1))
    appointment = client.post(base + "/appointments", headers=secretary_auth, json={
        "patient_id": patient_id, "doctor_profile_id": profile.id, "starts_at": now.isoformat(), "duration_minutes": 30,
    })
    assert appointment.status_code == 201, appointment.text
    appointment_id = appointment.json()["id"]
    appointment_path = f"{base}/appointments/{appointment_id}"
    assert client.post(appointment_path + "/check-in", headers=secretary_auth).status_code == 200
    assert client.post(appointment_path + "/complete", headers=doctor_auth).status_code == 200
    patient_path = f"{base}/patients/{patient_id}"
    visit = client.post(patient_path + "/visits", headers=doctor_auth, json={
        "doctor_profile_id": profile.id, "appointment_id": appointment_id,
        "visited_at": now.isoformat(), "reason": "Synthetic examination",
    })
    assert visit.status_code == 201
    visit_id = visit.json()["id"]
    assert client.post(f"{patient_path}/visits/{visit_id}/finalize", headers=doctor_auth,
                       json={"expected_version": 1}).status_code == 200
    charge = client.post(patient_path + "/charges", headers=secretary_auth | {"Idempotency-Key": "workflow-charge"},
                         json={"medical_visit_id": visit_id, "amount": "50", "description": "SERVICE",
                               "charged_at": now.isoformat()})
    assert charge.status_code == 201, charge.text
    payment = client.post(f"{base}/charges/{charge.json()['id']}/payments",
                          headers=secretary_auth | {"Idempotency-Key": "workflow-payment"},
                          json={"amount": "20", "payment_method": "CASH", "paid_at": now.isoformat()})
    assert payment.status_code == 201
    result = client.get(base + "/dashboard", headers=owner_auth)
    assert result.status_code == 200, result.text
    assert result.json()["clinical"]["finalized_visits"] == 1
    assert result.json()["financial"]["current_outstanding"] == "30.00"


@pytest.mark.parametrize("target", [
    "postgresql://med_demo:synthetic@db:5432/med_demo",
    "postgresql://med_demo:synthetic@db-demo:5432/med_db",
    "postgresql://postgres:synthetic@db-demo:5432/med_demo",
    "postgresql://med_demo:synthetic@db-demo:5432/med_demo?host=db",
])
def test_demo_url_refuses_other_targets(target):
    from scripts.seed_demo import demo_url

    with pytest.raises(ValueError, match="isolated"):
        demo_url(target)


def test_demo_refuses_disposable_test_database_without_demo_marker(migrated_engine):
    from scripts.seed_demo import verify_target

    with migrated_engine.connect() as connection, pytest.raises(ValueError, match="marker"):
        verify_target(connection)


def test_seed_builds_consistent_clinics_and_repeats_without_writes(migrated_engine):
    import secrets

    from sqlalchemy import func, select

    from app.db.models import Appointment, AppointmentEvent, Charge, Clinic, DoctorProfile, MedicalVisit, PaymentReversal
    from scripts.seed_demo import seed

    with migrated_engine.connect() as connection, connection.begin() as transaction:
        password = secrets.token_urlsafe(20)
        assert seed(connection, password) is True
        assert seed(connection, password) is False
        for model, count in ((Clinic, 2), (DoctorProfile, 4), (Appointment, 10), (AppointmentEvent, 18),
                             (MedicalVisit, 4), (Charge, 8), (PaymentReversal, 2)):
            assert connection.scalar(select(func.count()).select_from(model)) == count
        assert connection.scalar(select(func.count()).select_from(Charge).where(Charge.cancelled_at.is_not(None))) == 2
        transaction.rollback()


def test_auth_validation_does_not_reflect_submitted_credentials(client):
    value = secrets.token_urlsafe(20)
    for route, args in (
        ("/auth/register", {"json": {"password": value}}),
        ("/auth/login", {"data": {"password": value}}),
    ):
        response = client.post(route, **args)
        assert response.status_code == 422
        assert response.json() == {"detail": "Invalid authentication request"}
        assert response.headers["Cache-Control"] == "no-store"


def test_full_migration_chain_downgrades_to_base_and_reapplies(migrated_engine):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from sqlalchemy import inspect

    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    try:
        command.downgrade(config, "base")
        with migrated_engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == ()
            assert set(inspect(connection).get_table_names()) <= {"alembic_version"}
    finally:
        command.upgrade(config, "head")
    with migrated_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_heads() == ("62f28c4a9d10",)
