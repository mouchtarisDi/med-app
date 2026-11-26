from datetime import timedelta

import pytest
from sqlalchemy import event, select

from app.db.models import Appointment, AppointmentEvent
from test_appointment_api import START, book, client, data, headers, schedule, url


END = START + timedelta(minutes=30)
STATUSES = ["SCHEDULED", "CHECKED_IN", "COMPLETED", "CANCELLED", "NO_SHOW"]
COMMANDS = {"check-in": "CHECKED_IN", "complete": "COMPLETED", "cancel": "CANCELLED", "no-show": "NO_SHOW"}
ALLOWED = {
    ("SCHEDULED", "check-in"), ("SCHEDULED", "cancel"), ("SCHEDULED", "no-show"),
    ("CHECKED_IN", "complete"), ("CHECKED_IN", "cancel"),
}


@pytest.fixture
def clock(monkeypatch):
    now = [START - timedelta(hours=1)]
    monkeypatch.setattr("app.services.appointment.utc_now", lambda: now[0])
    return now


def command(client, schedule, appointment_id, suffix, actor=None, **kwargs):
    return client.post(url(schedule, f"appointments/{appointment_id}/{suffix}"),
                       headers=headers(actor or schedule[0]), **kwargs)


def read(client, schedule, appointment_id, suffix="", actor=None, **kwargs):
    return client.get(url(schedule, f"appointments/{appointment_id}{suffix}"),
                      headers=headers(actor or schedule[0]), **kwargs)


def legacy(db, schedule, status):
    row = Appointment(clinic_id=schedule[1][0].id, patient_id=schedule[4][0].id,
                      doctor_profile_id=schedule[3]["doctor"][2].id, starts_at=START, ends_at=END, status=status)
    db.add(row)
    db.flush()
    appointment_id = row.id
    db.commit()
    return appointment_id


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("action", COMMANDS)
def test_transition_matrix_and_repeat(client, db_session, schedule, clock, status, action):
    appointment_id = legacy(db_session, schedule, status)
    clock[0] = END if action in {"no-show", "complete"} else START
    doctor = schedule[3]["doctor"][0]
    response = command(client, schedule, appointment_id, action, doctor)
    changed = (status, action) in ALLOWED
    repeat = status == COMMANDS[action]
    assert response.status_code == (200 if changed or repeat else 409)
    history = read(client, schedule, appointment_id, "/history").json()
    assert history["has_creation_event"] is False
    assert len(history["items"]) == int(changed)
    if changed:
        assert response.json()["status"] == COMMANDS[action]
        row = history["items"][0]
        assert row["event_type"] == COMMANDS[action]
        assert row["previous_status"] == status
        assert row["resulting_status"] == COMMANDS[action]
        assert row["previous_starts_at"] == row["resulting_starts_at"]
        assert row["actor_user_id"] == doctor.id
        assert command(client, schedule, appointment_id, action, doctor).json() == response.json()
        assert read(client, schedule, appointment_id, "/history").json() == history


@pytest.mark.parametrize("action,now", [
    ("check-in", START - timedelta(microseconds=1)), ("check-in", END),
    ("no-show", END - timedelta(microseconds=1)), ("cancel", END),
])
def test_transition_time_boundaries(client, schedule, clock, action, now):
    appointment_id = book(client, schedule).json()["id"]
    clock[0] = now
    assert command(client, schedule, appointment_id, action).status_code == 409
    assert read(client, schedule, appointment_id).json()["status"] == "SCHEDULED"


def test_history_reschedule_identity_conflicts_and_noop(client, schedule, db_session, clock):
    appointment_id = book(client, schedule).json()["id"]
    assert book(client, schedule, starts_at=END.isoformat()).status_code == 201
    reschedule = f"appointments/{appointment_id}/reschedule"
    slot = {"starts_at": END.isoformat(), "duration_minutes": 30}
    assert command(client, schedule, appointment_id, "reschedule", json=slot).status_code == 409
    assert len(read(client, schedule, appointment_id, "/history").json()["items"]) == 1
    assert read(client, schedule, appointment_id).json()["starts_at"] == "2027-01-05T08:00:00Z"
    slot["starts_at"] = (END + timedelta(minutes=30)).isoformat()
    moved = command(client, schedule, appointment_id, "reschedule", json=slot)
    assert moved.status_code == 200 and moved.json()["id"] == appointment_id
    before = db_session.get(Appointment, appointment_id).updated_at
    assert client.post(url(schedule, reschedule), json=slot, headers=headers(schedule[0])).json() == moved.json()
    db_session.expire_all()
    assert db_session.get(Appointment, appointment_id).updated_at == before
    history = read(client, schedule, appointment_id, "/history").json()
    created, changed = history["items"]
    assert history["has_creation_event"]
    assert created["id"] < changed["id"]
    assert created["event_type"] == "CREATED" and created["previous_status"] is None
    assert created["previous_starts_at"] is None and created["actor_user_id"] == schedule[0].id
    assert changed["event_type"] == "RESCHEDULED" and changed["previous_status"] == "SCHEDULED"
    assert changed["previous_starts_at"] == created["resulting_starts_at"]
    assert changed["resulting_starts_at"] == moved.json()["starts_at"]
    page = read(client, schedule, appointment_id, "/history", params={"offset": 1, "limit": 1}).json()
    assert page == {"has_creation_event": True, "items": [changed], "offset": 1, "limit": 1}
    clock[0] = START + timedelta(hours=1)
    slot["starts_at"] = (START + timedelta(hours=2)).isoformat()
    assert command(client, schedule, appointment_id, "reschedule", json=slot).status_code == 409


@pytest.mark.parametrize("status", STATUSES[1:])
def test_reschedule_rejects_non_scheduled(client, db_session, schedule, clock, status):
    appointment_id = legacy(db_session, schedule, status)
    assert command(client, schedule, appointment_id, "reschedule", json={
        "starts_at": (START + timedelta(hours=1)).isoformat(), "duration_minutes": 30,
    }).status_code == 409


def test_past_booking_and_reschedule_rejected_and_eligibility_rechecked(client, schedule, db_session, clock):
    past = (clock[0] - timedelta(minutes=1)).isoformat()
    assert book(client, schedule, starts_at=past).status_code == 422
    appointment_id = book(client, schedule).json()["id"]
    payload = {"starts_at": past, "duration_minutes": 30}
    assert command(client, schedule, appointment_id, "reschedule", json=payload).status_code == 422
    schedule[3]["doctor"][2].is_active = False
    db_session.commit()
    payload["starts_at"] = END.isoformat()
    assert command(client, schedule, appointment_id, "reschedule", json=payload).status_code == 404
    assert len(read(client, schedule, appointment_id, "/history").json()["items"]) == 1


def test_detail_history_and_commands_enforce_scope(client, schedule, db_session, clock):
    owner, clinics, memberships, staff, _, _ = schedule
    appointment_id = book(client, schedule).json()["id"]
    other = staff["other"][0]
    assert read(client, schedule, appointment_id, actor=other).status_code == 404
    assert read(client, schedule, appointment_id, "/history", other).status_code == 404
    assert command(client, schedule, appointment_id, "cancel", other).status_code == 404
    assert read(client, schedule, appointment_id, "/history", staff["empty"][0]).status_code == 403
    assert read(client, schedule, appointment_id, "/history", staff["combined"][0]).status_code == 200
    assert client.get(f"/clinics/{clinics[1].id}/appointments/{appointment_id}/history",
                      headers=headers(staff["foreign"][0])).status_code == 404
    clock[0] = START
    assert command(client, schedule, appointment_id, "check-in", staff["secretary"][0]).status_code == 200
    assert command(client, schedule, appointment_id, "complete", owner).status_code == 403
    assert command(client, schedule, appointment_id, "complete", staff["secretary"][0]).status_code == 403
    assert command(client, schedule, appointment_id, "complete", staff["combined"][0]).status_code == 403
    assert command(client, schedule, appointment_id, "complete", staff["doctor"][0]).status_code == 200
    clock[0] = START - timedelta(minutes=1)
    assert book(client, schedule).status_code == 409


def test_cancellation_releases_slot_and_preserves_history(client, schedule, clock):
    appointment_id = book(client, schedule).json()["id"]
    assert command(client, schedule, appointment_id, "cancel").status_code == 200
    assert book(client, schedule).status_code == 201
    assert [item["event_type"] for item in read(client, schedule, appointment_id, "/history").json()["items"]] == [
        "CREATED", "CANCELLED",
    ]


@pytest.mark.parametrize("on_create", [True, False])
def test_event_failure_rolls_back_appointment_and_history(client, db_session, schedule, clock, on_create):
    appointment_id = None if on_create else book(client, schedule).json()["id"]

    def fail_event(_mapper, _connection, _target):
        raise RuntimeError("synthetic internal detail")

    event.listen(AppointmentEvent, "before_insert", fail_event)
    try:
        response = book(client, schedule) if on_create else command(client, schedule, appointment_id, "cancel")
        assert response.status_code == 500
        assert response.json() == {"detail": "Scheduling operation failed"}
    finally:
        event.remove(AppointmentEvent, "before_insert", fail_event)

    appointments = db_session.scalars(select(Appointment)).all()
    events = db_session.scalars(select(AppointmentEvent)).all()
    assert len(appointments) == len(events) == (0 if on_create else 1)
    if on_create:
        assert book(client, schedule).status_code == 201
    else:
        assert appointments[0].status == "SCHEDULED" and events[0].event_type == "CREATED"
        assert command(client, schedule, appointment_id, "cancel").status_code == 200


def test_command_validation_is_private(client, schedule, clock):
    appointment_id = book(client, schedule).json()["id"]
    response = command(client, schedule, appointment_id, "cancel", json={"status": "synthetic-sensitive"})
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid scheduling request"}
    assert read(client, schedule, appointment_id, "/history", params={"limit": 101}).status_code == 422
    assert client.patch(url(schedule, f"appointments/{appointment_id}"),
                        headers=headers(schedule[0]), json={"status": "CANCELLED"}).status_code == 405
