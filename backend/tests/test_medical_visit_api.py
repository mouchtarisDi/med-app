from datetime import timedelta
import json

import pytest
from sqlalchemy import event, select

from app.db.models import Appointment, MedicalVisit, MedicalVisitEvent, Patient
from test_appointment_api import START, client, data, headers, schedule


@pytest.fixture(autouse=True)
def clinical_clock(monkeypatch):
    monkeypatch.setattr("app.services.medical_visit.utc_now", lambda: START + timedelta(days=1))


def clinical_path(schedule, suffix="visits", patient=None, clinic=None):
    clinic_id = schedule[1][0].id if clinic is None else clinic
    patient_id = schedule[4][0].id if patient is None else patient
    return f"/clinics/{clinic_id}/patients/{patient_id}/{suffix}"


def draft(schedule, **changes):
    return {
        "doctor_profile_id": schedule[3]["doctor"][2].id, "visited_at": START.isoformat(),
        "reason": " Synthetic reason ", "notes": "Synthetic notes",
    } | changes


def create(client, schedule, actor=None, **changes):
    return client.post(
        clinical_path(schedule), headers=headers(actor or schedule[0]) | {"content-type": "application/json"},
        content=json.dumps(draft(schedule, **changes)),
    )


def visit_request(client, schedule, method, suffix, actor=None, **kwargs):
    return client.request(method, clinical_path(schedule, suffix), headers=headers(actor or schedule[0]), **kwargs)


def seed_appointment(db, schedule, status="COMPLETED", *, clinic_index=0, doctor_label="doctor"):
    row = Appointment(
        clinic_id=schedule[1][clinic_index].id, patient_id=schedule[4][clinic_index].id,
        doctor_profile_id=schedule[3][doctor_label][2].id, starts_at=START,
        ends_at=START + timedelta(minutes=30), status=status,
    )
    db.add(row)
    db.flush()
    result = row.id
    db.commit()
    return result


@pytest.mark.parametrize("auth", [{}, {"Authorization": "Bearer synthetic-invalid"}])
def test_clinical_credentials(client, schedule, auth):
    for method, path in [("GET", "medical-record"), ("POST", "visits"), ("GET", "visits/1/history")]:
        response = client.request(method, clinical_path(schedule, path), headers=auth, json=draft(schedule))
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.headers["Cache-Control"] == "no-store"


def test_clinical_roles_and_attribution(client, schedule):
    owner, _, _, staff, _, _ = schedule
    response = create(client, schedule)
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    visit = response.json()
    assert visit["created_by_user_id"] == owner.id
    assert visit["doctor_profile_id"] == staff["doctor"][2].id
    assert visit["reason"] == "Synthetic reason" and visit["version"] == 1
    path = f"visits/{visit['id']}"
    for actor in [staff["doctor"][0], staff["other"][0], staff["combined"][0]]:
        assert visit_request(client, schedule, "GET", path, actor).status_code == 200
    assert create(client, schedule, staff["combined"][0]).status_code == 201
    secretary = staff["secretary"][0]
    assert create(client, schedule, secretary).status_code == 403
    for suffix in [path, path + "/history", "visits", "medical-record"]:
        assert visit_request(client, schedule, "GET", suffix, secretary).status_code == 403
    assert visit_request(client, schedule, "PATCH", path, secretary, json={"expected_version": 1, "reason": "x"}).status_code == 403
    assert visit_request(client, schedule, "POST", path + "/finalize", secretary, json={"expected_version": 1}).status_code == 403
    admin_patient = client.get(f"/clinics/{schedule[1][0].id}/patients/{schedule[4][0].id}", headers=headers(secretary))
    assert "diagnosis" not in admin_patient.json()


def test_linked_creation_duplicate_and_other_references(client, db_session, schedule):
    appointment_id = seed_appointment(db_session, schedule)
    response = create(client, schedule, appointment_id=appointment_id)
    assert response.status_code == 201 and response.json()["appointment_id"] == appointment_id
    duplicate = create(client, schedule, appointment_id=appointment_id)
    assert duplicate.status_code == 409 and duplicate.json() == {"detail": "Appointment already has a visit"}
    assert create(client, schedule, appointment_id=appointment_id, doctor_profile_id=schedule[3]["other"][2].id).status_code == 404
    foreign = seed_appointment(db_session, schedule, clinic_index=1, doctor_label="foreign")
    assert create(client, schedule, appointment_id=foreign).status_code == 404
    assert create(client, schedule, doctor_profile_id=schedule[3]["foreign"][2].id).status_code == 404
    assert create(client, schedule, doctor_profile_id=schedule[-1].id).status_code == 404
    assert create(client, schedule, appointment_id=appointment_id, visited_at=(START - timedelta(seconds=1)).isoformat()).status_code == 422
    target = f"visits/{response.json()['id']}/finalize"
    finalized = visit_request(client, schedule, "POST", target, schedule[3]["doctor"][0], json={"expected_version": 1})
    assert finalized.status_code == 200
    assert db_session.get(Appointment, appointment_id).status == "COMPLETED"


@pytest.mark.parametrize("status", ["SCHEDULED", "CHECKED_IN", "CANCELLED", "NO_SHOW"])
def test_linkage_rejects_other_appointment_states(client, db_session, schedule, status):
    appointment_id = seed_appointment(db_session, schedule, status)
    assert create(client, schedule, appointment_id=appointment_id).status_code == 409


@pytest.mark.parametrize("changes", [
    {"reason": None}, {"reason": "  "}, {"reason": "x" * 501}, {"notes": "x" * 4001}, {"notes": 123},
    {"notes": "includes\u0000nul"}, {"diagnosis": "\ud800"}, {"visited_at": "2027-01-05T08:00:00"},
    {"visited_at": "2027-01-07T08:00:00Z"}, {"visited_at": "2027-02-30T08:00:00Z"}, {"status": "synthetic-private"},
])
def test_input_errors_are_sanitized(client, schedule, changes):
    response = create(client, schedule, **changes)
    assert response.status_code == 422
    assert response.json()["detail"] in {"Invalid clinical request", "Invalid visit time"}
    assert visit_request(client, schedule, "GET", "visits").json()["items"] == []


def test_patch_version_omission_and_history(client, schedule):
    visit = create(client, schedule, symptoms="kept", diagnosis="  ").json()
    path = f"visits/{visit['id']}"
    assert visit["diagnosis"] is None
    assert visit_request(client, schedule, "PATCH", path, json={"expected_version": 1, "reason": None}).status_code == 422
    assert visit_request(client, schedule, "PATCH", path, json={"expected_version": 1, "visited_at": None}).status_code == 422
    assert visit_request(client, schedule, "PATCH", path, json={"expected_version": 1, "patient_id": 1}).status_code == 422
    no_op = visit_request(client, schedule, "PATCH", path, json={"expected_version": 1, "reason": " Synthetic reason "})
    assert no_op.json() == visit
    doctor = schedule[3]["other"][0]
    edited = visit_request(client, schedule, "PATCH", path, doctor, json={"expected_version": 1, "notes": None}).json()
    assert edited["reason"] == visit["reason"] and edited["symptoms"] == "kept"
    assert edited["notes"] is None and edited["version"] == 2
    assert visit_request(client, schedule, "PATCH", path, json={"expected_version": 1, "notes": "stale"}).status_code == 409
    history = visit_request(client, schedule, "GET", path + "/history").json()
    assert [(e["event_type"], e["actor_user_id"], e["version"]) for e in history["items"]] == [
        ("CREATED", schedule[0].id, 1), ("UPDATED", doctor.id, 2),
    ]
    assert set(history["items"][0]) == {"id", "actor_user_id", "event_type", "version", "created_at"}
    assert visit_request(client, schedule, "GET", path + "/history", params={"limit": 1, "offset": 1}).json()["items"] == history["items"][1:]


def test_finalize_requires_current_responsible_doctor(client, db_session, schedule):
    owner, _, _, staff, _, _ = schedule
    doctor, _, profile = staff["doctor"]
    visit = create(client, schedule).json()
    path = f"visits/{visit['id']}"
    for actor in [owner, staff["other"][0], staff["combined"][0]]:
        assert visit_request(client, schedule, "POST", path + "/finalize", actor, json={"expected_version": 1}).status_code == 403
    profile.is_active = False
    db_session.commit()
    assert visit_request(client, schedule, "POST", path + "/finalize", doctor, json={"expected_version": 1}).status_code == 403
    profile.is_active = True
    db_session.commit()
    finalized = visit_request(client, schedule, "POST", path + "/finalize", doctor, json={"expected_version": 1})
    assert finalized.status_code == 200
    assert finalized.json()["status"] == "FINALIZED" and finalized.json()["finalized_by_user_id"] == doctor.id
    assert visit_request(client, schedule, "POST", path + "/finalize", doctor, json={"expected_version": 2}).json() == finalized.json()
    assert visit_request(client, schedule, "POST", path + "/finalize", doctor, json={"expected_version": 1}).status_code == 409
    assert visit_request(client, schedule, "PATCH", path, json={"expected_version": 2, "reason": "change"}).status_code == 409
    assert [e["event_type"] for e in visit_request(client, schedule, "GET", path + "/history").json()["items"]] == [
        "CREATED", "FINALIZED",
    ]


def test_clinic_and_patient_scope(client, db_session, schedule):
    visit_id = create(client, schedule).json()["id"]
    second = Patient(clinic=schedule[1][0], first_name="Synthetic", last_name="Other")
    db_session.add(second)
    db_session.commit()
    for method, suffix in [("GET", ""), ("GET", "/history"), ("PATCH", ""), ("POST", "/finalize")]:
        res = client.request(method, clinical_path(schedule, f"visits/{visit_id}{suffix}", patient=second.id),
                             headers=headers(schedule[0]), json={"expected_version": 1, **({"notes": "x"} if method == "PATCH" else {})})
        assert res.status_code == 404
    clinic = schedule[1][1].id
    actor = schedule[3]["foreign"][0]
    other_patient = schedule[4][1].id
    assert client.get(clinical_path(schedule, f"visits/{visit_id}", patient=other_patient, clinic=clinic),
                      headers=headers(actor)).status_code == 404
    assert client.post(clinical_path(schedule, patient=other_patient), headers=headers(schedule[0]),
                       json=draft(schedule)).status_code == 404


def test_record_and_visit_pagination(client, schedule):
    doctor = schedule[3]["doctor"][0]
    empty = visit_request(client, schedule, "GET", "medical-record").json()
    assert empty["draft_count"] == empty["finalized_count"] == 0
    assert empty["last_finalized_visit_at"] is None and empty["recent_visits"] == []
    final_ids = []
    for _ in range(6):
        response = create(client, schedule, visited_at="2027-01-05T10:00:00+02:00")
        assert response.status_code == 201
        visit_id = response.json()["id"]
        final_ids.append(visit_id)
        assert visit_request(client, schedule, "POST", f"visits/{visit_id}/finalize", doctor,
                             json={"expected_version": 1}).status_code == 200
    draft_id = create(client, schedule).json()["id"]
    record = visit_request(client, schedule, "GET", "medical-record").json()
    assert record["draft_count"] == 1 and record["finalized_count"] == 6
    assert record["last_finalized_visit_at"] == "2027-01-05T08:00:00Z"
    assert [v["id"] for v in record["recent_visits"]] == list(reversed(final_ids))[:5]
    assert all(set(v) == {"id", "doctor_profile_id", "appointment_id", "visited_at", "status"} for v in record["recent_visits"])
    result = visit_request(client, schedule, "GET", "visits", params={"limit": 2, "offset": 0}).json()
    assert [v["id"] for v in result["items"]] == [draft_id, final_ids[-1]]
    assert visit_request(client, schedule, "GET", "visits", params={"offset": 10001}).status_code == 422


@pytest.mark.parametrize("operation", ["create", "patch", "finalize"])
def test_event_write_failure_is_atomic(client, db_session, schedule, operation):
    visit_id = None if operation == "create" else create(client, schedule).json()["id"]
    doctor = schedule[3]["doctor"][0]

    def fail(_mapper, _connection, _target):
        raise RuntimeError("synthetic private internal value")

    event.listen(MedicalVisitEvent, "before_insert", fail)
    try:
        if operation == "create":
            response = create(client, schedule)
        elif operation == "patch":
            response = visit_request(client, schedule, "PATCH", f"visits/{visit_id}", json={"expected_version": 1, "notes": "changed"})
        else:
            response = visit_request(client, schedule, "POST", f"visits/{visit_id}/finalize", doctor, json={"expected_version": 1})
        assert response.status_code == 500
        assert response.json() == {"detail": "Clinical operation failed"}
    finally:
        event.remove(MedicalVisitEvent, "before_insert", fail)
    visits = db_session.scalars(select(MedicalVisit)).all()
    events = db_session.scalars(select(MedicalVisitEvent)).all()
    assert len(visits) == len(events) == (0 if visit_id is None else 1)
    if visits:
        assert visits[0].version == 1 and visits[0].status == "DRAFT" and visits[0].notes == "Synthetic notes"
    assert create(client, schedule).status_code == 201
