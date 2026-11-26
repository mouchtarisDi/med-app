"""Synthetic PATCH HTTP tests with real PostgreSQL, JWT and permissions."""

from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from app.core.security import create_access_token
from app.db.models import MembershipRole, MembershipRoleValue, Patient
from app.schemas.patient import PatientRead
from test_patient_api import (
    INVALID_CHANGES, PUBLIC_FIELDS, client, data, headers, path,
)


SENTINEL = datetime(2000, 1, 1, tzinfo=timezone.utc)
INVALID_RESPONSE = {"detail": [{"loc": ["request"], "type": "invalid_patient_request",
                                "msg": "Invalid patient request"}]}


def snapshot(db):
    return list(db.execute(select(Patient.__table__).order_by(Patient.id)))


@pytest.fixture
def records(db_session, data):
    _, clinics, _, _ = data
    rows = [Patient(clinic_id=clinic.id, first_name="Synthetic", last_name="Patient",
                    phone="+44 123", email="synthetic@example.com", amka=amka,
                    date_of_birth=datetime(1990, 1, 1).date(), updated_at=SENTINEL)
            for clinic, amka in ((clinics[0], "01234567890"),
                                 (clinics[0], "01234567891"),
                                 (clinics[1], "01234567890"))]
    db_session.add_all(rows)
    db_session.commit()
    return [row.id for row in rows]


@pytest.mark.parametrize("role_value", list(MembershipRoleValue))
def test_roles_can_patch_and_commit(client, data, records, db_session, monkeypatch, role_value):
    user, clinics, _, role = data
    role.role = role_value
    db_session.commit()
    commits = []
    original = db_session.commit

    def commit():
        original()
        commits.append(True)

    monkeypatch.setattr(db_session, "commit", commit)
    response = client.patch(path(clinics[0], records[0]), json={"first_name": "Changed"}, headers=headers(user))
    assert response.status_code == 200
    assert set(response.json()) == PUBLIC_FIELDS
    assert response.json()["first_name"] == "Changed"
    assert "01234567890" not in response.text
    assert commits == [True]
    db_session.expire_all()
    assert db_session.get(Patient, records[0]).first_name == "Changed"


@pytest.mark.parametrize("credential", ["missing", "invalid", "expired", "nonexistent", "inactive"])
def test_authentication_rejects_without_mutation(client, data, records, db_session, credential):
    user, clinics, _, _ = data
    auth = {}
    if credential == "invalid":
        auth = {"Authorization": "Bearer synthetic-invalid"}
    elif credential == "expired":
        auth = {"Authorization": "Bearer " + create_access_token(
            {"sub": str(user.id)}, expires_delta=timedelta(minutes=-1))}
    elif credential == "nonexistent":
        auth = {"Authorization": "Bearer " + create_access_token({"sub": "2147483647"})}
    elif credential == "inactive":
        auth = headers(user)
        user.is_active = False
        db_session.commit()
    before = snapshot(db_session)
    response = client.patch(path(clinics[0], records[0]), json={"first_name": "Denied"}, headers=auth)
    assert response.status_code == (403 if credential == "inactive" else 401)
    assert snapshot(db_session) == before


@pytest.mark.parametrize("denial", ["membership", "roles"])
def test_no_superuser_or_owner_bypass(client, data, records, db_session, denial):
    user, clinics, memberships, role = data
    auth = headers(user)
    user.is_superuser = True
    if denial == "membership":
        db_session.delete(memberships[1])  # User still owns A, but has no authority in B.
        url = path(clinics[1], records[2])
    else:
        db_session.delete(role)
        url = path(clinics[0], records[0])
    db_session.commit()
    before = snapshot(db_session)
    response = client.patch(url, json={"first_name": "Denied"}, headers=auth)
    assert response.status_code == (404 if denial == "membership" else 403)
    assert response.json() == {"detail": "Clinic not found or inaccessible" if denial == "membership" else "Forbidden"}
    assert snapshot(db_session) == before


def test_two_memberships_and_indistinguishable_patient_404(client, data, records, db_session):
    user, clinics, memberships, _ = data
    user.is_superuser = True
    db_session.add(MembershipRole(membership_id=memberships[1].id, role=MembershipRoleValue.SECRETARY))
    db_session.commit()
    auth = headers(user)
    before = snapshot(db_session)
    for clinic, patient_id in ((clinics[0], records[2]), (clinics[1], records[0]),
                               (clinics[0], 2147483647)):
        response = client.patch(path(clinic, patient_id), json={"first_name": "Denied"}, headers=auth)
        assert response.status_code == 404
        assert response.json() == {"detail": "Patient not found or inaccessible"}
        assert snapshot(db_session) == before
    assert client.patch(path(clinics[1], records[2]), json={"first_name": "Allowed"}, headers=auth).status_code == 200
    assert db_session.get(Patient, records[0]).first_name == "Synthetic"


@pytest.mark.parametrize("field,value,expected", [
    ("first_name", " \t\n\r\f\vChanged \t", "Changed"),
    ("last_name", "F" * 100, "F" * 100),
    ("phone", " \t+44 456\n", "+44 456"),
    ("phone", "1" * 25, "1" * 25),
    ("phone", " \t\n\r\f\v", None),
    ("email", "changed@example.com", "changed@example.com"),
    ("amka", "01234567892", "01234567892"),
    ("date_of_birth", "2001-02-03", datetime(2001, 2, 3).date()),
    ("first_name", "\u00a0Name\u00a0", "\u00a0Name\u00a0"),
])
def test_partial_update_preserves_every_omitted_field(client, data, records, db_session, field, value, expected):
    user, clinics, _, _ = data
    before = snapshot(db_session)
    response = client.patch(path(clinics[0], records[0]), json={field: value}, headers=headers(user))
    assert response.status_code == 200
    db_session.expire_all()
    after = snapshot(db_session)
    assert after[1:] == before[1:]
    for column in Patient.__table__.columns.keys():
        if column == field:
            assert after[0]._mapping[column] == expected
        elif column != "updated_at":
            assert after[0]._mapping[column] == before[0]._mapping[column]
    assert "amka" not in response.json()


def test_explicit_null_clears_all_optional_fields(client, data, records, db_session):
    user, clinics, _, _ = data
    response = client.patch(path(clinics[0], records[0]), headers=headers(user),
                            json={field: None for field in ("phone", "email", "amka", "date_of_birth")})
    assert response.status_code == 200
    db_session.expire_all()
    stored = db_session.get(Patient, records[0])
    assert all(getattr(stored, field) is None for field in ("phone", "email", "amka", "date_of_birth"))
    assert stored.first_name == "Synthetic" and stored.last_name == "Patient"


@pytest.mark.parametrize("payload", [*INVALID_CHANGES, {"last_name": None}, {"last_name": " \t"}, {}])
def test_invalid_fields_are_private_and_atomic(client, data, records, db_session, caplog, payload):
    user, clinics, _, _ = data
    before = snapshot(db_session)
    response = client.patch(path(clinics[0], records[0]), json=payload, headers=headers(user))
    assert response.status_code == 422
    assert response.json() == INVALID_RESPONSE
    assert snapshot(db_session) == before
    for sensitive in ("01234567890", "attacker-sensitive-value", "secret-field-name", "private-invalid-email"):
        assert sensitive not in response.text and sensitive not in caplog.text


@pytest.mark.parametrize("body", ["[]", "null", '"synthetic-body"', "123", '{"amka":"synthetic-malformed",', ""])
def test_malformed_and_wrong_body_types(client, data, records, db_session, caplog, body):
    user, clinics, _, _ = data
    before = snapshot(db_session)
    response = client.patch(path(clinics[0], records[0]), content=body,
                            headers={**headers(user), "Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json() == INVALID_RESPONSE
    assert "synthetic-body" not in response.text + caplog.text
    assert "synthetic-malformed" not in response.text + caplog.text
    assert snapshot(db_session) == before


@pytest.mark.parametrize("identifier", ["0", "-1", "2147483648", "synthetic-path"])
def test_invalid_patient_ids(client, data, records, db_session, identifier):
    user, clinics, _, _ = data
    before = snapshot(db_session)
    response = client.patch(path(clinics[0], identifier), json={"phone": None}, headers=headers(user))
    assert response.status_code == 422
    assert response.json() == INVALID_RESPONSE
    assert snapshot(db_session) == before


def test_amka_conflict_rolls_back_every_field_and_session_recovers(client, data, records, db_session, caplog):
    user, clinics, _, _ = data
    auth = headers(user)
    before = snapshot(db_session)
    response = client.patch(path(clinics[0], records[1]), headers=auth,
                            json={"amka": "01234567890", "first_name": "SyntheticConflict", "phone": None})
    assert response.status_code == 409
    assert response.json() == {"detail": "Patient data conflict"}
    assert "01234567890" not in response.text + caplog.text
    assert "SyntheticConflict" not in response.text + caplog.text
    db_session.expire_all()
    assert snapshot(db_session) == before
    assert client.patch(path(clinics[0], records[1]), json={"first_name": "Recovered"}, headers=auth).status_code == 200


def test_same_amka_in_other_clinic_allowed(client, data, records, db_session):
    user, clinics, _, _ = data
    # This value exists only in A; setting it on the record in B must succeed.
    _, _, memberships, _ = data
    db_session.add(MembershipRole(membership_id=memberships[1].id, role=MembershipRoleValue.SECRETARY))
    db_session.commit()
    response = client.patch(path(clinics[1], records[2]), json={"amka": "01234567891"}, headers=headers(user))
    assert response.status_code == 200
    assert "amka" not in response.json() and "01234567891" not in response.text
    db_session.expire_all()
    assert db_session.get(Patient, records[2]).amka == db_session.get(Patient, records[1]).amka


@pytest.mark.parametrize("payload", [{"amka": "01234567890"}, {"first_name": " \tSynthetic\n"},
                                     {"phone": " +44 123 "}])
def test_noop_has_no_update_or_timestamp_change(client, data, records, db_session, payload):
    user, clinics, _, _ = data
    before = snapshot(db_session)
    statements = []
    connection = db_session.connection()

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE"):
            statements.append(statement)

    event.listen(connection, "before_cursor_execute", capture)
    try:
        response = client.patch(path(clinics[0], records[0]), json=payload, headers=headers(user))
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert response.status_code == 200
    assert statements == []
    assert snapshot(db_session) == before
    assert datetime.fromisoformat(response.json()["updated_at"]) == SENTINEL


def test_real_change_updates_timestamp_and_preserves_created_at(client, data, records, db_session):
    user, clinics, _, _ = data
    before = snapshot(db_session)[0]
    response = client.patch(path(clinics[0], records[0]), json={"first_name": "Changed"}, headers=headers(user))
    assert response.status_code == 200
    db_session.expire_all()
    after = snapshot(db_session)[0]
    assert after.updated_at > SENTINEL and after.updated_at.utcoffset() is not None
    assert after.created_at == before.created_at
    assert datetime.fromisoformat(response.json()["updated_at"]) == after.updated_at


@pytest.mark.parametrize("removed", ["role", "membership"])
def test_authority_removal_with_same_jwt(client, data, records, db_session, removed):
    user, clinics, memberships, role = data
    auth = headers(user)
    url = path(clinics[0], records[0])
    assert client.patch(url, json={"first_name": "Allowed"}, headers=auth).status_code == 200
    # Existing membership relationships require explicit child-role removal.
    db_session.delete(role)
    db_session.commit()
    if removed == "membership":
        db_session.delete(memberships[0])
        db_session.commit()
    before = snapshot(db_session)
    response = client.patch(url, json={"first_name": "Denied"}, headers=auth)
    assert response.status_code == (403 if removed == "role" else 404)
    assert snapshot(db_session) == before


@pytest.mark.parametrize("stage", ["flush", "refresh", "commit", "response"])
def test_failure_rolls_back_and_session_remains_usable(client, data, records, db_session, monkeypatch, caplog, stage):
    user, clinics, _, _ = data
    auth = headers(user)
    url = path(clinics[0], records[0])
    before = snapshot(db_session)
    triggered = []
    failure = OperationalError("synthetic-sql", {"amka": "01234567892"}, Exception("synthetic-db-secret"))
    with monkeypatch.context() as patch:
        if stage == "response":
            original_validate = PatientRead.model_validate

            def invalid(*args, **kwargs):
                triggered.append(True)
                return original_validate({"id": {"amka": "01234567892"}})

            patch.setattr(PatientRead, "model_validate", invalid)
        else:
            original = getattr(db_session, stage)

            def fail(*args, **kwargs):
                # Authentication autoflush must remain real and successful.
                if stage == "flush" and not any(isinstance(row, Patient) for row in db_session.dirty):
                    return original(*args, **kwargs)
                triggered.append(True)
                raise failure

            patch.setattr(db_session, stage, fail)
        response = client.patch(url, json={"first_name": "SyntheticFailure", "amka": "01234567892"}, headers=auth)
    assert triggered
    assert response.status_code == 500
    assert response.json() == {"detail": "Patient operation failed"}
    for sensitive in ("01234567892", "SyntheticFailure", "synthetic-sql", "synthetic-db-secret"):
        assert sensitive not in response.text + caplog.text
    db_session.expire_all()
    assert snapshot(db_session) == before
    assert client.patch(url, json={"first_name": "Recovered"}, headers=auth).status_code == 200


@pytest.mark.parametrize("forced", [{"first_name": ""}, {"last_name": None}, {"amka": "invalid"}])
def test_real_input_constraint_failure_is_safe_and_atomic(client, data, records, db_session, forced):
    user, clinics, _, _ = data
    before = snapshot(db_session)

    def violate(session, context, instances):
        for row in session.dirty:
            if isinstance(row, Patient):
                for field, value in forced.items():
                    setattr(row, field, value)

    event.listen(db_session, "before_flush", violate)
    try:
        response = client.patch(path(clinics[0], records[0]), json={"first_name": "Changed"}, headers=headers(user))
    finally:
        event.remove(db_session, "before_flush", violate)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid patient data"}
    db_session.expire_all()
    assert snapshot(db_session) == before


def test_openapi_names_are_optional_nonnullable_strings():
    from app.main import app

    schema = app.openapi()["components"]["schemas"]["PatientUpdate"]
    for name in ("first_name", "last_name"):
        assert name not in schema.get("required", [])
        field = schema["properties"][name]
        assert field["type"] == "string"
        assert field["minLength"] == 1 and field["maxLength"] == 100
        assert "anyOf" not in field and "default" not in field
