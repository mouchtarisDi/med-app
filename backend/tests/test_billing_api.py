from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, event, func, select, update

from app.db.models import Charge, MembershipRole, MembershipRoleValue, Patient, Payment, PaymentReversal
from test_appointment_api import client, data, headers, schedule
from test_medical_visit_api import clinical_clock, create as create_visit, seed_appointment, visit_request

CHARGED_AT = "2026-03-28T22:00:00Z"
PAYMENT_AT = "2026-03-29T20:59:59Z"
RANGE = {"from_date": "2026-03-29", "to_date": "2026-03-30"}
CHARGE = {"amount": "50.00", "description": "SERVICE", "charged_at": CHARGED_AT}
PAYMENT = {"amount": "40.00", "payment_method": "CARD", "paid_at": PAYMENT_AT}


def billing_path(schedule, suffix="", *, clinic_index=0):
    return f"/clinics/{schedule[1][clinic_index].id}/{suffix}"


def charge_path(schedule, patient_id=None):
    patient = schedule[4][0].id if patient_id is None else patient_id
    return billing_path(schedule, f"patients/{patient}/charges")


def charge(client, schedule, key="charge-1", actor=None, patient_id=None, **fields):
    return client.post(charge_path(schedule, patient_id), json=CHARGE | fields,
                       headers=headers(actor or schedule[0]) | {"Idempotency-Key": key})


def payment(client, schedule, charge_id, key="payment-1", actor=None, **fields):
    return client.post(billing_path(schedule, f"charges/{charge_id}/payments"), json=PAYMENT | fields,
                       headers=headers(actor or schedule[0]) | {"Idempotency-Key": key})


def detail(client, schedule, charge_id, actor=None):
    return client.get(billing_path(schedule, f"charges/{charge_id}"), headers=headers(actor or schedule[0]))


def correction(client, schedule, operation, identifier, actor=None, *, clinic_index=0):
    segment = f"charges/{identifier}/cancel" if operation == "cancel" else f"payments/{identifier}/reverse"
    return client.post(billing_path(schedule, segment, clinic_index=clinic_index), headers=headers(actor or schedule[0]))


def assert_created(response):
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


@pytest.mark.parametrize("invalid", [0.1, 1, "0", "-1", "+1", "1.001", "1e2", "NaN", " 1", "10000000000", "1\n"])
def test_amount_validation_is_strict_and_sanitized(client, schedule, invalid):
    response = charge(client, schedule, amount=invalid)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid billing request"}
    charge_id = assert_created(charge(client, schedule))["id"]
    assert payment(client, schedule, charge_id, amount=invalid).status_code == 422


def test_precision_limit_and_offset_normalization(client, schedule):
    first = assert_created(charge(client, schedule, amount="9999999999.99"))
    replay = assert_created(charge(client, schedule, amount="9999999999.99", charged_at="2026-03-29T00:00:00+02:00"))
    assert replay == first
    assert first["amount"] == "9999999999.99"


def test_decimal_settlement_and_corrections(client, schedule, db_session):
    secretary = schedule[3]["secretary"][0]
    created = assert_created(charge(client, schedule, actor=secretary, amount="0.30"))
    charge_id = created["id"]
    assert created["created_by_user_id"] == secretary.id
    assert created["currency"] == "EUR"
    assert created["settlement_status"] == "UNPAID"
    assert created["outstanding_balance"] == "0.30"

    first = assert_created(payment(client, schedule, charge_id, actor=secretary, amount="0.1"))
    assert first["recorded_by_user_id"] == secretary.id
    assert first["amount"] == "0.10"
    partial = detail(client, schedule, charge_id, secretary).json()
    assert partial["settlement_status"] == "PARTIALLY_PAID"
    assert partial["outstanding_balance"] == "0.20"
    assert correction(client, schedule, "cancel", charge_id).status_code == 409
    assert payment(client, schedule, charge_id, key="too-large", amount="0.21").status_code == 409
    second = assert_created(payment(client, schedule, charge_id, key="too-large", amount="0.20"))
    assert detail(client, schedule, charge_id).json()["settlement_status"] == "PAID"

    reversal = assert_created(correction(client, schedule, "reverse", first["id"]))
    assert reversal["reversed_by_user_id"] == schedule[0].id
    assert correction(client, schedule, "reverse", first["id"]).status_code == 409
    assert detail(client, schedule, charge_id).json()["outstanding_balance"] == "0.10"
    assert db_session.scalar(select(func.count()).select_from(PaymentReversal)) == 1
    assert_created(correction(client, schedule, "reverse", second["id"]))
    cancelled = correction(client, schedule, "cancel", charge_id)
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled_by_user_id"] == schedule[0].id
    assert cancelled.json()["outstanding_balance"] == "0.00"
    assert cancelled.json()["settlement_status"] == "UNPAID"
    assert correction(client, schedule, "cancel", charge_id).json() == cancelled.json()
    assert payment(client, schedule, charge_id, key="closed", amount="0.01").status_code == 409

    history = client.get(billing_path(schedule, f"charges/{charge_id}/payments"), headers=headers(secretary)).json()
    assert [item["id"] for item in history["items"]] == [second["id"], first["id"]]
    assert history["items"][1]["reversal"] == reversal
    assert db_session.get(Payment, first["id"]).amount == Decimal("0.10")


def test_finalized_visit_and_independent_appointment(client, schedule, db_session):
    secretary = schedule[3]["secretary"][0]
    appointment = seed_appointment(db_session, schedule)
    other_appointment = seed_appointment(db_session, schedule, clinic_index=1, doctor_label="foreign")
    independent = assert_created(charge(client, schedule, actor=secretary, appointment_id=appointment))
    assert independent["medical_visit_id"] is None and independent["appointment_id"] == appointment
    draft = create_visit(client, schedule, appointment_id=appointment)
    assert draft.status_code == 201, draft.text
    visit_id = draft.json()["id"]
    assert charge(client, schedule, "linked", actor=secretary, medical_visit_id=visit_id).status_code == 409
    finalized = visit_request(client, schedule, "POST", f"visits/{visit_id}/finalize",
                              schedule[3]["doctor"][0], json={"expected_version": 1})
    assert finalized.status_code == 200, finalized.text
    linked = assert_created(charge(client, schedule, "linked", actor=secretary, medical_visit_id=visit_id))
    assert linked["appointment_id"] == appointment
    assert linked["medical_visit_id"] == visit_id
    assert not ({"amka", "reason", "notes", "diagnosis", "symptoms", "treatment", "idempotency_key"} & linked.keys())
    assert visit_request(client, schedule, "GET", f"visits/{visit_id}", secretary).status_code == 403
    assert charge(client, schedule, "duplicate", medical_visit_id=visit_id).status_code == 409
    assert correction(client, schedule, "cancel", linked["id"]).status_code == 200
    assert charge(client, schedule, "duplicate", medical_visit_id=visit_id).status_code == 409
    assert charge(client, schedule, "foreign", appointment_id=other_appointment).status_code == 404
    other_patient = Patient(clinic_id=schedule[1][0].id, first_name="Different", last_name="Synthetic")
    db_session.add(other_patient)
    db_session.commit()
    assert charge(client, schedule, "bad-visit", patient_id=other_patient.id, medical_visit_id=visit_id).status_code == 404
    assert charge(client, schedule, "bad-appt", patient_id=other_patient.id, appointment_id=appointment).status_code == 404
    assert charge(client, schedule, "bad-patient", patient_id=schedule[4][1].id).status_code == 404


def test_financial_roles_and_same_jwt_revocation(client, schedule, db_session):
    owner, clinics, membership, staff, patients, _ = schedule
    doctor, secretary, additive, foreign = [staff[name][0] for name in ("doctor", "secretary", "combined", "foreign")]
    secretary.is_superuser = True
    secretary_membership = staff["secretary"][1]
    db_session.add(MembershipRole(membership=staff["foreign"][1], role=MembershipRoleValue.OWNER))
    db_session.commit()
    assert charge(client, schedule, actor=doctor).status_code == 403
    charge_id = assert_created(charge(client, schedule, actor=additive))["id"]
    payment_id = assert_created(payment(client, schedule, charge_id, actor=secretary))["id"]

    for denied in (doctor, secretary, additive):
        for operation, identifier in (("cancel", charge_id), ("reverse", payment_id)):
            response = correction(client, schedule, operation, identifier, denied)
            assert response.status_code == 403 and response.headers["Cache-Control"] == "no-store"
    assert correction(client, schedule, "cancel", charge_id, foreign).status_code == 404
    assert correction(client, schedule, "reverse", payment_id, foreign).status_code == 404
    assert correction(client, schedule, "reverse", payment_id, foreign, clinic_index=1).status_code == 404
    assert correction(client, schedule, "cancel", charge_id, foreign, clinic_index=1).status_code == 404
    assert correction(client, schedule, "reverse", payment_id, owner, clinic_index=1).status_code == 403
    assert db_session.scalar(select(func.count()).select_from(PaymentReversal)) == 0
    assert detail(client, schedule, charge_id, secretary).json()["outstanding_balance"] == "10.00"
    assert detail(client, schedule, charge_id, doctor).status_code == 403
    summary = billing_path(schedule, "billing/summary")
    patient_summary = billing_path(schedule, f"patients/{patients[0].id}/billing-summary")
    assert client.get(summary, headers=headers(secretary), params=RANGE).status_code == 403
    assert client.get(patient_summary, headers=headers(secretary), params=RANGE).status_code == 200

    owner_role = MembershipRole(membership=secretary_membership, role=MembershipRoleValue.OWNER)
    db_session.add(owner_role)
    db_session.commit()
    token = headers(secretary)
    reverse_path = billing_path(schedule, f"payments/{payment_id}/reverse")
    cancel_path = billing_path(schedule, f"charges/{charge_id}/cancel")
    assert_created(client.post(reverse_path, headers=token))
    assert client.get(summary, headers=token, params=RANGE).status_code == 200
    assert client.post(cancel_path, headers=token).status_code == 200
    db_session.delete(owner_role)
    db_session.commit()
    assert client.post(reverse_path, headers=token).status_code == 403
    assert client.post(cancel_path, headers=token).status_code == 403
    assert client.get(summary, headers=token, params=RANGE).status_code == 403
    assert db_session.scalar(select(func.count()).select_from(PaymentReversal)) == 1
    assert detail(client, schedule, charge_id, secretary).json()["cancelled_by_user_id"] == secretary.id


@pytest.mark.parametrize("method,path", [
    ("POST", "patients/1/charges"), ("GET", "patients/1/charges"), ("GET", "charges/1"),
    ("POST", "charges/1/payments"), ("GET", "charges/1/payments"), ("POST", "charges/1/cancel"),
    ("POST", "payments/1/reverse"), ("GET", "patients/1/billing-summary"), ("GET", "billing/summary"),
])
def test_billing_routes_require_authentication(client, schedule, method, path):
    response = client.request(method, billing_path(schedule, path))
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["Cache-Control"] == "no-store"


def test_key_scope_replay_and_revocation(client, schedule, db_session):
    owner, clinics, memberships, staff, patients, _ = schedule
    secretary, secret_membership, _ = staff["secretary"]
    auth = headers(secretary) | {"Idempotency-Key": "shared"}
    first = assert_created(client.post(charge_path(schedule), headers=auth, json=CHARGE))
    assert assert_created(client.post(charge_path(schedule), headers=auth, json=CHARGE | {"amount": "50"})) == first
    assert client.post(charge_path(schedule), headers=auth, json=CHARGE | {"amount": "49"}).status_code == 409
    second = assert_created(charge(client, schedule, "shared"))
    assert second["id"] != first["id"]
    db_session.add(MembershipRole(membership=memberships[1], role=MembershipRoleValue.OWNER))
    db_session.commit()
    other_path = billing_path(schedule, f"patients/{patients[1].id}/charges", clinic_index=1)
    third = assert_created(client.post(other_path, headers=headers(owner) | {"Idempotency-Key": "shared"}, json=CHARGE))
    assert third["id"] not in {first["id"], second["id"]}
    pay_path = billing_path(schedule, f"charges/{first['id']}/payments")
    recorded = assert_created(client.post(pay_path, headers=auth, json=PAYMENT))
    assert assert_created(client.post(pay_path, headers=auth, json=PAYMENT)) == recorded
    assert client.post(pay_path, headers=auth, json=PAYMENT | {"payment_method": "CASH"}).status_code == 409
    assert payment(client, schedule, second["id"], "shared", actor=secretary).status_code == 409
    assert detail(client, schedule, third["id"]).status_code == 404
    db_session.execute(delete(MembershipRole).where(MembershipRole.membership_id == secret_membership.id))
    db_session.commit()
    assert client.post(pay_path, headers=auth, json=PAYMENT).status_code == 403
    assert client.post(charge_path(schedule), headers=auth, json=CHARGE).status_code == 403
    assert db_session.scalar(select(func.count()).select_from(Charge)) == 3
    assert db_session.scalar(select(func.count()).select_from(Payment)) == 1


def test_idempotency_key_is_required_and_bounded(client, schedule):
    for key in (None, "", "sensitive key with spaces", "x" * 129):
        auth = headers(schedule[0])
        if key is not None:
            auth["Idempotency-Key"] = key
        response = client.post(charge_path(schedule), headers=auth, json=CHARGE)
        assert response.status_code == 422 and response.json() == {"detail": "Invalid billing request"}


def test_replays_return_current_financial_state(client, schedule):
    charge_id = assert_created(charge(client, schedule))["id"]
    recorded = assert_created(payment(client, schedule, charge_id))
    reversal = assert_created(correction(client, schedule, "reverse", recorded["id"]))
    assert correction(client, schedule, "cancel", charge_id).status_code == 200
    replayed_charge = assert_created(charge(client, schedule))
    replayed_payment = assert_created(payment(client, schedule, charge_id))
    assert replayed_charge["id"] == charge_id and replayed_charge["cancelled_at"]
    assert replayed_payment["id"] == recorded["id"] and replayed_payment["reversal"] == reversal


def test_foreign_billing_resources_and_aggregates_are_scoped(client, schedule, db_session):
    owner, _, memberships, _, patients, _ = schedule
    db_session.add(MembershipRole(membership=memberships[1], role=MembershipRoleValue.OWNER))
    db_session.commit()
    auth = headers(owner)
    local = assert_created(charge(client, schedule))["id"]
    foreign_patient = patients[1].id
    foreign_collection = billing_path(schedule, f"patients/{foreign_patient}/charges", clinic_index=1)
    foreign = assert_created(client.post(foreign_collection, headers=auth | {"Idempotency-Key": "charge-1"},
                                         json=CHARGE | {"amount": "999"}))["id"]
    foreign_payments = billing_path(schedule, f"charges/{foreign}/payments", clinic_index=1)
    foreign_payment = assert_created(client.post(foreign_payments, headers=auth | {"Idempotency-Key": "payment-1"},
                                                 json=PAYMENT))["id"]
    for path in (f"charges/{foreign}", f"charges/{foreign}/payments",
                 f"patients/{foreign_patient}/charges", f"patients/{foreign_patient}/billing-summary"):
        assert client.get(billing_path(schedule, path), headers=auth, params=RANGE).status_code == 404
    assert payment(client, schedule, foreign).status_code == 404
    assert correction(client, schedule, "reverse", foreign_payment).status_code == 404
    assert correction(client, schedule, "cancel", foreign).status_code == 404
    assert detail(client, schedule, local).json()["effective_payments"] == "0.00"
    summary = client.get(billing_path(schedule, "billing/summary"), headers=auth, params=RANGE).json()
    assert summary["charges_issued"] == "50.00"
    assert summary["gross_payments"] == "0.00"
    assert summary["current_outstanding"] == "50.00"


@pytest.mark.parametrize("operation", ["charge", "payment", "reverse", "cancel"])
def test_mutations_roll_back_when_commit_fails(client, schedule, db_session, operation):
    charge_id = assert_created(charge(client, schedule))["id"]
    target = charge_id
    if operation == "reverse":
        target = assert_created(payment(client, schedule, charge_id))["id"]

    if operation == "charge":
        def request():
            return charge(client, schedule, "retry")
    elif operation == "payment":
        def request():
            return payment(client, schedule, charge_id, "retry")
    else:
        def request():
            return correction(client, schedule, operation, target)

    def fail_commit(_session):
        raise RuntimeError("synthetic-private-internal-error")

    event.listen(db_session, "before_commit", fail_commit, once=True)
    response = request()
    assert response.status_code == 500 and response.json() == {"detail": "Billing operation failed"}
    assert db_session.scalar(select(func.count()).select_from(Charge)) == 1
    assert db_session.scalar(select(func.count()).select_from(Payment)) == (operation == "reverse")
    assert db_session.scalar(select(func.count()).select_from(PaymentReversal)) == 0
    assert db_session.scalar(select(Charge.cancelled_at)) is None
    applied = request()
    assert applied.status_code == (200 if operation == "cancel" else 201), applied.text
    if operation in ("charge", "payment"):
        assert request().json() == applied.json()


def test_reporting_uses_athens_event_dates_and_current_balances(client, schedule, db_session):
    owner = schedule[0]
    local = assert_created(charge(client, schedule))["id"]
    old = assert_created(charge(client, schedule, "old", amount="100", charged_at="2026-03-28T21:59:59Z"))["id"]
    late = assert_created(charge(client, schedule, "late", amount="20", charged_at="2026-03-29T21:00:00Z"))["id"]
    cash = assert_created(payment(client, schedule, local, amount="10", payment_method="CASH"))
    assert_created(payment(client, schedule, old, "older-card", amount="30", paid_at="2026-03-28T21:59:59Z"))
    older_cash = assert_created(payment(client, schedule, old, "older-cash", amount="3", payment_method="CASH",
                                         paid_at="2026-03-28T21:59:59Z"))
    assert_created(payment(client, schedule, late, "end", amount="5", paid_at="2026-03-29T21:00:00Z"))
    for original in (cash, older_cash):
        assert_created(correction(client, schedule, "reverse", original["id"]))
    db_session.execute(update(PaymentReversal).values(reversed_at=datetime(2026, 3, 29, 20, tzinfo=timezone.utc)))
    db_session.commit()
    another = Patient(clinic_id=schedule[1][0].id, first_name="Other", last_name="Synthetic")
    db_session.add(another)
    db_session.commit()
    other_charge = assert_created(charge(client, schedule, "other", patient_id=another.id, amount="1"))["id"]
    assert correction(client, schedule, "cancel", other_charge).status_code == 200

    clinic = client.get(billing_path(schedule, "billing/summary"), headers=headers(owner), params=RANGE)
    assert clinic.status_code == 200, clinic.text
    result = clinic.json()
    assert result["timezone"] == "Europe/Athens" and result["currency"] == "EUR"
    assert result["charges_issued"] == "51.00"  # The cancelled charge was still issued.
    assert result["gross_payments"] == "10.00"
    assert result["reversals"] == "13.00"
    assert result["net_collections"] == "-3.00"
    assert result["current_outstanding"] == "135.00"
    assert result["current_unpaid_count"] == 1 and result["current_partially_paid_count"] == 2
    assert result["payment_methods"]["CASH"] == {
        "gross_payments": "10.00", "reversals": "13.00", "net_collections": "-3.00",
    }
    assert result["payment_methods"]["CARD"]["gross_payments"] == "0.00"
    scoped = client.get(charge_path(schedule).removesuffix("charges") + "billing-summary",
                        headers=headers(owner), params=RANGE)
    assert scoped.status_code == 200 and scoped.json()["charges_issued"] == "50.00"


@pytest.mark.parametrize("start,end", [
    ("2026-03-29", "2026-03-29"), ("2026-03-30", "2026-03-29"), ("2026-01-01", "2027-01-03"),
    ("2026-02-30", "2026-03-01"), ("1711756800", "2026-04-01"), ("0001-01-01", "0001-02-01"),
])
def test_report_rejects_invalid_ranges(client, schedule, start, end):
    response = client.get(billing_path(schedule, "billing/summary"), headers=headers(schedule[0]),
                          params={"from_date": start, "to_date": end})
    assert response.status_code == 422


def test_lists_are_bounded_and_deterministic(client, schedule):
    auth = headers(schedule[0])
    first = assert_created(charge(client, schedule, "first"))
    second = assert_created(charge(client, schedule, "second"))
    assert first["charged_at"] == second["charged_at"]
    query = charge_path(schedule)
    page = client.get(query, headers=auth, params={"limit": 1, "offset": 1})
    assert page.json() == {"items": [first], "limit": 1, "offset": 1}
    pay_query = billing_path(schedule, f"charges/{second['id']}/payments")
    first_pay = assert_created(payment(client, schedule, second["id"], "p1", amount="10"))
    second_pay = assert_created(payment(client, schedule, second["id"], "p2", amount="10"))
    assert [p["id"] for p in client.get(pay_query, headers=auth).json()["items"]] == [second_pay["id"], first_pay["id"]]
    for route in (query, pay_query):
        for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 10001}):
            assert client.get(route, headers=auth, params=params).status_code == 422
        assert client.get(route, headers=auth, params={"offset": 10000}).json()["items"] == []
