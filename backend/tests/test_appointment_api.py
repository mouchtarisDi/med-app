from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.models import Appointment, DoctorProfile, MembershipRole, MembershipRoleValue, Patient, User
from app.db.session import get_db
from app.main import app
from test_patient_api import data, headers


START = datetime(2027, 1, 5, 8, tzinfo=timezone.utc)
FIELDS = {"id", "patient_id", "doctor_profile_id", "starts_at", "ends_at", "duration_minutes", "status"}


@pytest.fixture(autouse=True)
def freeze_booking_clock(monkeypatch):
    monkeypatch.setattr("app.services.appointment.utc_now", lambda: START - timedelta(days=1))


@pytest.fixture
def client(db_session):
    def session():
        yield db_session

    app.dependency_overrides[get_db] = session
    try:
        with TestClient(app) as http:
            yield http
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def schedule(db_session, data):
    from app.db.models import ClinicMembership

    owner, clinics, memberships, _ = data
    staff = {}
    for index, (label, clinic, roles) in enumerate([
        ("doctor", clinics[0], ("DOCTOR",)),
        ("other", clinics[0], ("DOCTOR",)),
        ("secretary", clinics[0], ("SECRETARY",)),
        ("combined", clinics[0], ("DOCTOR", "SECRETARY")),
        ("empty", clinics[0], ()),
        ("foreign", clinics[1], ("DOCTOR",)),
    ]):
        user = User(email=f"scheduling{index}@example.test", full_name=f"Synthetic {label}", hashed_password="unused")
        membership = ClinicMembership(user=user, clinic=clinic)
        db_session.add(membership)
        for role in roles:
            db_session.add(MembershipRole(membership=membership, role=MembershipRoleValue(role)))
        profile = DoctorProfile(clinic=clinic, user=user) if "DOCTOR" in roles else None
        if profile:
            db_session.add(profile)
        staff[label] = (user, membership, profile)
    # An active profile alone does not make this OWNER a doctor.
    owner_profile = DoctorProfile(clinic=clinics[0], user=owner)
    db_session.add(owner_profile)
    patients = [Patient(clinic=clinic, first_name="Synthetic", last_name="Patient", amka="01234567890")
                for clinic in clinics]
    db_session.add_all(patients)
    db_session.commit()
    return owner, clinics, memberships, staff, patients, owner_profile


def url(schedule, suffix="appointments"):
    return f"/clinics/{schedule[1][0].id}/{suffix}"


def payload(schedule, **changes):
    values = dict(patient_id=schedule[4][0].id, doctor_profile_id=schedule[3]["doctor"][2].id,
                  starts_at=START.isoformat(), duration_minutes=30)
    return values | changes


def book(client, schedule, actor=None, **changes):
    return client.post(url(schedule), headers=headers(actor or schedule[0]), json=payload(schedule, **changes))


def listing(client, schedule, actor=None, **params):
    bounds = {"from": START.isoformat(), "to": (START + timedelta(days=1)).isoformat()}
    return client.get(url(schedule), headers=headers(actor or schedule[0]), params=bounds | params)


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("auth", [{}, {"Authorization": "Bearer synthetic-invalid"}])
def test_authentication(client, schedule, method, auth):
    response = client.request(method, url(schedule), headers=auth)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_provision_and_discover_doctors(client, schedule, db_session):
    owner, _, _, staff, _, _ = schedule
    doctor, _, profile = staff["doctor"]
    profile.is_active = False
    db_session.commit()
    path = url(schedule, f"doctor-profiles/{doctor.id}")
    assert client.put(path, headers=headers(staff["secretary"][0])).status_code == 403
    assert client.put(url(schedule, f"doctor-profiles/{owner.id}"), headers=headers(owner)).status_code == 404
    assert client.put(url(schedule, f"doctor-profiles/{staff['foreign'][0].id}"), headers=headers(owner)).status_code == 404
    for _ in range(2):
        response = client.put(path, headers=headers(owner))
        assert response.status_code == 200
        assert response.json() == {"id": profile.id, "user_id": doctor.id, "is_active": True}
    other_user, _, other_profile = staff["other"]
    db_session.delete(other_profile)
    db_session.commit()
    provisioned = client.put(url(schedule, f"doctor-profiles/{other_user.id}"), headers=headers(owner))
    assert provisioned.status_code == 200
    assert provisioned.json()["user_id"] == other_user.id and provisioned.json()["is_active"]
    doctors = client.get(url(schedule, "doctor-profiles"), headers=headers(owner)).json()
    assert {item["id"] for item in doctors} == {profile.id, provisioned.json()["id"], staff["combined"][2].id}
    assert all(set(item) == {"id", "full_name"} for item in doctors)
    assert client.get(url(schedule, "doctor-profiles"), headers=headers(doctor)).json() == [
        {"id": profile.id, "full_name": doctor.full_name}
    ]


def test_assignment_and_combined_roles(client, schedule):
    _, _, _, staff, patients, owner_profile = schedule
    doctor, _, own = staff["doctor"]
    other = staff["other"][2]
    assert book(client, schedule, staff["empty"][0]).status_code == 403
    assert listing(client, schedule, staff["empty"][0]).status_code == 403
    assert book(client, schedule, doctor, doctor_profile_id=other.id).status_code == 404
    assert book(client, schedule, doctor, doctor_profile_id=2147483647).json() == {
        "detail": "Doctor not found or inaccessible"
    }
    assert book(client, schedule, doctor, doctor_profile_id=own.id).status_code == 201
    assert book(client, schedule, staff["combined"][0], doctor_profile_id=other.id).status_code == 201
    assert book(client, schedule, doctor_profile_id=owner_profile.id).status_code == 404
    assert len(listing(client, schedule, staff["secretary"][0]).json()["items"]) == 2
    assert len(listing(client, schedule, staff["combined"][0]).json()["items"]) == 2
    assert len(listing(client, schedule, doctor).json()["items"]) == 1
    assert listing(client, schedule, doctor, doctor_profile_id=other.id).status_code == 404
    assert listing(client, schedule, doctor, patient_id=patients[1].id).json()["items"] == []


def test_owner_doctor_with_all_eligibility_can_be_assigned(client, schedule, db_session):
    owner, _, memberships, _, _, owner_profile = schedule
    db_session.add(MembershipRole(membership=memberships[0], role=MembershipRoleValue.DOCTOR))
    db_session.commit()
    assert book(client, schedule, owner, doctor_profile_id=owner_profile.id).status_code == 201


@pytest.mark.parametrize("revoke", ["account", "profile", "role", "membership"])
def test_revocation_stops_bookings_and_preserves_history(client, schedule, db_session, revoke):
    doctor, membership, profile = schedule[3]["doctor"]
    assert book(client, schedule, doctor).status_code == 201
    if revoke == "account":
        doctor.is_active = False
    elif revoke == "profile":
        profile.is_active = False
    else:
        db_session.delete(membership.roles[0])
        db_session.flush()
        if revoke == "membership":
            db_session.delete(membership)
    db_session.commit()
    assert book(client, schedule, starts_at=(START + timedelta(hours=1)).isoformat()).status_code == 404
    assert len(listing(client, schedule).json()["items"]) == 1
    assert not any(item["id"] == profile.id for item in client.get(
        url(schedule, "doctor-profiles"), headers=headers(schedule[0]),
    ).json())
    assert listing(client, schedule, doctor).status_code == {
        "profile": 404, "account": 403, "role": 403, "membership": 404,
    }[revoke]


def test_endpoint_and_database_tenant_relationships(client, schedule, db_session):
    _, clinics, _, staff, patients, _ = schedule
    foreign_doctor = staff["foreign"][2]
    assert book(client, schedule, patient_id=patients[1].id).status_code == 404
    assert book(client, schedule, doctor_profile_id=foreign_doctor.id).status_code == 404
    for patient_id, doctor_id, constraint in [
        (patients[1].id, staff["doctor"][2].id, "fk_appointments_clinic_patient"),
        (patients[0].id, foreign_doctor.id, "fk_appointments_clinic_doctor"),
    ]:
        with pytest.raises(IntegrityError) as exc, db_session.begin_nested():
            db_session.add(Appointment(clinic_id=clinics[0].id, patient_id=patient_id, doctor_profile_id=doctor_id,
                                       starts_at=START, ends_at=START + timedelta(minutes=30)))
            db_session.flush()
        assert exc.value.orig.diag.constraint_name == constraint
    with pytest.raises(IntegrityError) as exc, db_session.begin_nested():
        db_session.add(DoctorProfile(clinic=clinics[0], user=staff["doctor"][0]))
        db_session.flush()
    assert exc.value.orig.diag.constraint_name == "uq_doctor_profiles_clinic_user"


@pytest.mark.parametrize("duration", [5, 480])
def test_duration_boundaries_and_utc(client, schedule, duration):
    response = book(client, schedule, starts_at="2027-01-05T10:00:00+02:00", duration_minutes=duration)
    assert response.status_code == 201
    body = response.json()
    assert set(body) == FIELDS
    assert body["starts_at"] == "2027-01-05T08:00:00Z"
    assert body["ends_at"] == (START + timedelta(minutes=duration)).isoformat().replace("+00:00", "Z")
    assert body["status"] == "SCHEDULED"


@pytest.mark.parametrize("changes", [
    {"duration_minutes": 4}, {"duration_minutes": 481}, {"duration_minutes": 5.5},
    {"duration_minutes": "30"}, {"starts_at": "2027-01-05T08:00:00"},
    {"starts_at": "2027-01-05T08:00:00-00:00"}, {"starts_at": "2027-02-30T08:00:00Z"},
    {"starts_at": "2027-01-05T08:00:00+02:99"}, {"starts_at": "9999-12-31T23:59:59Z"},
    {"ends_at": "synthetic-private"}, {"status": "CANCELLED"}, {"patient_id": 0},
])
def test_invalid_booking_is_safe(client, schedule, changes):
    response = book(client, schedule, **changes)
    assert response.status_code == 422
    assert "synthetic-private" not in response.text
    assert listing(client, schedule).json()["items"] == []


@pytest.mark.parametrize("params", [
    {"from": "synthetic-private"}, {"to": "2027-01-05T08:00:00Z"},
    {"to": "2027-02-06T08:00:00Z"}, {"limit": 101}, {"offset": 10001}, {"patient_id": -1},
])
def test_invalid_listing_is_safe(client, schedule, params):
    response = listing(client, schedule, **params)
    assert response.status_code == 422
    assert "synthetic-private" not in response.text


def test_interval_filter_pagination_and_order(client, schedule):
    staff = schedule[3]
    assert book(client, schedule, starts_at=(START - timedelta(minutes=15)).isoformat()).status_code == 201
    first = book(client, schedule, starts_at=(START + timedelta(minutes=15)).isoformat()).json()
    second = book(client, schedule, starts_at=(START + timedelta(minutes=15)).isoformat(),
                  doctor_profile_id=staff["other"][2].id).json()
    end = (START + timedelta(minutes=45)).isoformat()
    assert book(client, schedule, starts_at=end).status_code == 201
    results = listing(client, schedule, **{"to": end, "limit": 2, "offset": 1}).json()
    assert results == {"items": [first, second], "limit": 2, "offset": 1}
    assert len(listing(client, schedule, **{"to": (START + timedelta(days=31)).isoformat()}).json()["items"]) == 4
    assert listing(client, schedule, patient_id=schedule[4][1].id).json()["items"] == []


def test_overlap_adjacent_and_rollback(client, schedule, db_session):
    original = book(client, schedule)
    assert original.status_code == 201
    conflict = book(client, schedule, starts_at=(START + timedelta(minutes=10)).isoformat())
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "Appointment scheduling conflict"}
    assert book(client, schedule, starts_at=(START + timedelta(minutes=30)).isoformat()).status_code == 201
    assert book(client, schedule, doctor_profile_id=schedule[3]["other"][2].id).status_code == 201

    row = db_session.get(Appointment, original.json()["id"])
    row.status = "COMPLETED"
    db_session.commit()
    assert book(client, schedule).status_code == 409
    row.status = "CANCELLED"
    db_session.commit()
    assert book(client, schedule).status_code == 201
    assert len(db_session.scalars(select(Appointment)).all()) == 4


@pytest.mark.parametrize("delta", [timedelta(minutes=4), timedelta(minutes=481), timedelta(seconds=301)])
def test_database_duration_check(db_session, schedule, delta):
    with pytest.raises(IntegrityError) as exc, db_session.begin_nested():
        db_session.add(Appointment(
            clinic_id=schedule[1][0].id, patient_id=schedule[4][0].id, doctor_profile_id=schedule[3]["doctor"][2].id,
            starts_at=START, ends_at=START + delta,
        ))
        db_session.flush()
    assert exc.value.orig.diag.constraint_name == "ck_appointments_duration"
