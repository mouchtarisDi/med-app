from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, update

from app.db.models import Appointment, ClinicMembership, MembershipRole, MedicalVisit, PaymentReversal
from test_appointment_api import client, data, headers, schedule
from test_billing_api import assert_created, charge, correction, payment

NOW = datetime(2026, 3, 29, 12, tzinfo=timezone.utc)
PERIOD = {"from_date": "2026-03-29", "to_date": "2026-03-30"}


@pytest.fixture(autouse=True)
def dashboard_clock(monkeypatch):
    monkeypatch.setattr("app.services.dashboard.utc_now", lambda: NOW)


def dashboard(client, schedule, actor=None, params=None, clinic=0):
    return client.get(f"/clinics/{schedule[1][clinic].id}/dashboard", params=params,
                      headers=headers(actor or schedule[0]))


def test_dashboard_empty_and_permissions(client, schedule, db_session):
    owner, clinics, memberships, staff, _, _ = schedule
    url = f"/clinics/{clinics[0].id}/dashboard"
    assert client.get(url).status_code == 401
    assert dashboard(client, schedule, clinic=1).status_code == 403
    assert dashboard(client, schedule, staff["foreign"][0]).status_code == 404
    assert dashboard(client, schedule, staff["empty"][0]).status_code == 403
    for role, sections, scopes in (
        ("doctor", {"administrative", "clinical"}, ("assigned", "personal")),
        ("secretary", {"administrative"}, ("clinic", None)),
        ("combined", {"administrative", "clinical"}, ("clinic", "personal")),
        ("owner", {"administrative", "clinical", "financial"}, ("clinic", "clinic")),
    ):
        actor = owner if role == "owner" else staff[role][0]
        response = dashboard(client, schedule, actor)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        page = response.json()
        assert set(page) & {"administrative", "clinical", "financial"} == sections
        admin = page["administrative"]
        assert admin["scope"] == scopes[0]
        assert admin["today_appointments"] == 0 and admin["upcoming_appointments"] == []
        if role == "doctor":
            assert "total_patients" not in admin
        if "clinical" in page:
            assert page["clinical"] == {"scope": scopes[1], "draft_visits": 0,
                                        "finalized_visits": 0, "finalized_in_period": 0}
        if role == "owner":
            assert page["financial"]["net_collections"] == "0.00"
            assert len(page["financial"]["daily_collections"]) == 7

    token = headers(staff["combined"][0])
    member = staff["combined"][1]
    db_session.execute(delete(MembershipRole).where(
        MembershipRole.membership_id == member.id, MembershipRole.role == "DOCTOR"))
    db_session.commit()
    assert "clinical" not in client.get(url, headers=token).json()
    db_session.execute(delete(MembershipRole).where(MembershipRole.membership_id == member.id))
    db_session.execute(delete(ClinicMembership).where(ClinicMembership.id == member.id))
    db_session.commit()
    assert client.get(url, headers=token).status_code == 404


def test_scoped_counts_upcoming_order_and_dst(client, schedule, db_session):
    owner, clinics, _, staff, patients, _ = schedule
    doctor = staff["doctor"][2]
    other = staff["other"][2]
    foreign = staff["foreign"][2]
    before = datetime(2026, 3, 28, 21, 59, tzinfo=timezone.utc)
    start = before + timedelta(minutes=1)
    end = datetime(2026, 3, 29, 21, tzinfo=timezone.utc)

    def appointment(profile, slot, status, index=0):
        row = Appointment(clinic_id=clinics[index].id, patient_id=patients[index].id, doctor_profile_id=profile.id,
                          starts_at=slot, ends_at=slot + timedelta(minutes=15), status=status)
        db_session.add(row)
        db_session.flush()
        return row.id

    appointment(doctor, before, "CANCELLED")
    appointment(doctor, start, "COMPLETED")
    appointment(other, start, "NO_SHOW")
    appointment(other, end, "CHECKED_IN")
    appointment(foreign, start, "COMPLETED", 1)
    earliest = appointment(other, NOW + timedelta(minutes=1), "SCHEDULED")
    tied = appointment(doctor, NOW + timedelta(minutes=1), "SCHEDULED")
    for hour in range(1, 12):
        appointment(doctor, NOW + timedelta(hours=hour), "SCHEDULED")

    def visit(profile, state, instant=None, index=0):
        db_session.add(MedicalVisit(
            clinic_id=clinics[index].id, patient_id=patients[index].id, doctor_profile_id=profile.id,
            created_by_user_id=owner.id, visited_at=before, reason="synthetic-private-visit",
            status=state, finalized_at=instant, finalized_by_user_id=owner.id if instant else None,
        ))

    visit(doctor, "FINALIZED", start)
    visit(other, "FINALIZED", end)
    visit(doctor, "DRAFT")
    visit(other, "DRAFT")
    visit(foreign, "FINALIZED", start, 1)
    db_session.commit()
    response = dashboard(client, schedule, params=PERIOD)
    assert response.status_code == 200, response.text
    assert "synthetic-private-visit" not in response.text and "01234567890" not in response.text
    page = response.json()
    admin = page["administrative"]
    assert admin["total_patients"] == 1
    assert admin["today_appointments"] == 12
    assert admin["appointment_counts_by_status"] == {
        "SCHEDULED": 10, "CHECKED_IN": 0, "COMPLETED": 1, "CANCELLED": 0, "NO_SHOW": 1,
    }
    assert admin["daily_appointments"] == [{"date": "2026-03-29", "count": 12}]
    upcoming = admin["upcoming_appointments"]
    assert len(upcoming) == 10
    assert [row["id"] for row in upcoming[:2]] == [earliest, tied]
    assert set(upcoming[0]) == {"id", "patient_id", "doctor_profile_id", "starts_at", "ends_at", "status"}
    assert page["clinical"] == {"scope": "clinic", "draft_visits": 2, "finalized_visits": 2,
                                "finalized_in_period": 1}

    own = dashboard(client, schedule, staff["doctor"][0], params=PERIOD).json()
    assert own["administrative"]["appointment_counts_by_status"]["NO_SHOW"] == 0
    assert all(row["doctor_profile_id"] == doctor.id for row in own["administrative"]["upcoming_appointments"])
    assert own["clinical"] == {"scope": "personal", "draft_visits": 1, "finalized_visits": 1,
                               "finalized_in_period": 1}
    combined = dashboard(client, schedule, staff["combined"][0], params=PERIOD).json()
    assert combined["administrative"] == admin and combined["clinical"]["draft_visits"] == 0
    db_session.execute(update(type(doctor)).where(type(doctor).id == doctor.id).values(is_active=False))
    db_session.commit()
    deactivated = dashboard(client, schedule, staff["doctor"][0], params=PERIOD).json()
    assert deactivated["clinical"]["finalized_visits"] == 0
    assert deactivated["administrative"]["upcoming_appointments"] == []


def test_dashboard_and_billing_use_same_events(client, schedule, db_session):
    owner = schedule[0]
    charge_id = assert_created(charge(client, schedule))["id"]
    old = assert_created(payment(client, schedule, charge_id, paid_at="2026-03-28T21:59:59Z"))
    assert_created(correction(client, schedule, "reverse", old["id"]))
    db_session.execute(update(PaymentReversal).values(reversed_at=NOW))
    assert_created(payment(client, schedule, charge_id, key="new", amount="10"))
    db_session.commit()
    financial = dashboard(client, schedule, params=PERIOD).json()["financial"]
    report = client.get(f"/clinics/{schedule[1][0].id}/billing/summary", params=PERIOD, headers=headers(owner))
    assert report.status_code == 200
    assert financial.pop("daily_collections") == [{
        "date": "2026-03-29", "gross_payments": "10.00", "reversals": "40.00", "net_collections": "-30.00",
    }]
    assert financial == report.json()
    assert financial["current_outstanding"] == "40.00"


@pytest.mark.parametrize("params", [
    {"from_date": "2026-03-29"},
    {"to_date": "2026-03-30"},
    {"from_date": "2026-03-30", "to_date": "2026-03-29"},
    {"from_date": "2026-03-29", "to_date": "2026-03-29"},
    {"from_date": "2026-03-29", "to_date": "2026-04-30"},
    {"from_date": "2026-02-30", "to_date": "2026-03-01"},
    {"from_date": "synthetic-private", "to_date": "2026-03-30"},
])
def test_invalid_dashboard_dates(client, schedule, params):
    response = dashboard(client, schedule, params=params)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid dashboard request"}
    assert response.headers["cache-control"] == "no-store"
