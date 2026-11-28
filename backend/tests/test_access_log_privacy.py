"""Real h11 HTTP records through Uvicorn's configured AccessFormatter."""

from copy import deepcopy
import io
import logging
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.core.access_logging import SafeAccessFilter, configure_access_log_privacy
from app.db.session import get_db
from app.main import app
import app.api.patients as patients_api


@pytest.fixture
def live_server(monkeypatch):
    output = io.StringIO()
    config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["handlers"]["access"]["stream"] = output
    config["formatters"]["access"]["use_colors"] = False
    loggers = [logging.getLogger(name) for name in ("uvicorn", "uvicorn.error", "uvicorn.access")]
    saved = [(logger, logger.handlers[:], logger.filters[:], logger.level, logger.propagate)
             for logger in loggers]
    overrides = app.dependency_overrides.copy()
    received = []
    route = next(route for route in patients_api.router.routes
                 if getattr(route, "endpoint", None) is patients_api.read_patients)
    app.dependency_overrides[route.dependant.dependencies[0].call] = lambda: object()
    app.dependency_overrides[get_db] = lambda: None

    def search(db, membership, q, limit, offset):
        received.append(q)
        return {"items": [], "total": 0, "limit": limit, "offset": offset}

    monkeypatch.setattr(patients_api, "list_patients", search)
    patch_route = next(route for route in patients_api.router.routes
                       if getattr(route, "endpoint", None) is patients_api.patch_patient)
    app.dependency_overrides[patch_route.dependant.dependencies[0].call] = lambda: object()

    def update(db, membership, patient_id, data):
        received.append(data.model_dump(exclude_unset=True))
        return {"id": patient_id, "first_name": data.first_name or "Synthetic",
                "last_name": "Patient", "phone": None, "email": None, "date_of_birth": None,
                "created_at": "2000-01-01T00:00:00Z", "updated_at": "2000-01-01T00:00:00Z"}

    monkeypatch.setattr(patients_api, "update_patient", update)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_config=config, http="h11", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    try:
        # Config must retain the application's logger filter; no test-only install.
        assert sum(isinstance(f, SafeAccessFilter) for f in loggers[-1].filters) == 1
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}") as client:
            yield client, output, received
    finally:
        server.should_exit = True
        if thread.ident is not None:
            thread.join(timeout=5)
        sock.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)
        for logger, handlers, filters, level, propagate in saved:
            logger.handlers = handlers
            logger.filters = filters
            logger.setLevel(level)
            logger.propagate = propagate
        assert not thread.is_alive()


@pytest.mark.parametrize("query,original", [
    ("q=synthetic-phone", "synthetic-phone"),
    ("q=synthetic-name", "synthetic-name"),
    ("q=synthetic%20name%2B%25", "synthetic name+%"),
    ("unexpected=synthetic-private&%73ecret=synthetic-other", None),
])
def test_actual_patient_list_access_log(live_server, query, original):
    client, output, received = live_server
    response = client.get(f"/clinics/279/patients?{query}")
    assert response.status_code == 200
    assert received == [original]
    lines = output.getvalue().splitlines()
    assert len(lines) == 1
    assert '"GET /clinics/{clinic_id}/patients HTTP/1.1" 200 OK' in lines[0]
    assert "?" not in lines[0]
    assert "synthetic" not in lines[0]
    assert "unexpected" not in lines[0] and "%73ecret" not in lines[0]


@pytest.mark.parametrize("method,path,logged", [
    ("GET", "/", "/"),
    ("GET", "/clinics/279/patients/1", "/clinics/{clinic_id}/patients/{patient_id}"),
    ("POST", "/clinics/279/patients", "/clinics/{clinic_id}/patients"),
    ("DELETE", "/clinics/279/patients/1", "/clinics/{clinic_id}/patients/{patient_id}"),
    ("GET", "/clinics/0/patients", "/clinics/{clinic_id}/patients"),
    ("GET", "/clinics/-1/patients", "/[redacted]"),
    ("GET", "/clinics/279/patients-extra", "/[redacted]"),
    ("GET", "/clinics/synthetic-name/patients", "/[redacted]"),
    ("PATCH", "/clinics/279/patients/synthetic-name", "/[redacted]"),
    ("PATCH", "/clinics/279/patients/1/synthetic-extra", "/[redacted]"),
    ("GET", "/clinics/279/patients/", "/[redacted]"),
    ("GET", "/clinics/279/p%61tients/synthetic%40example.test", "/[redacted]"),
    ("GET", "/synthetic-misspelling", "/[redacted]"),
    ("GET", "/clinics/279/appointments", "/clinics/{clinic_id}/appointments"),
    ("POST", "/clinics/279/appointments", "/clinics/{clinic_id}/appointments"),
    ("PUT", "/clinics/279/doctor-profiles/123", "/clinics/{clinic_id}/doctor-profiles/{user_id}"),
    ("GET", "/clinics/279/doctor-profiles", "/clinics/{clinic_id}/doctor-profiles"),
    ("POST", "/clinics/synthetic-id/appointments", "/[redacted]"),
    ("GET", "/clinics/279/appointments/53", "/clinics/{clinic_id}/appointments/{appointment_id}"),
    ("GET", "/clinics/279/appointments/53/history", "/clinics/{clinic_id}/appointments/{appointment_id}/history"),
    ("POST", "/clinics/279/appointments/53/reschedule", "/clinics/{clinic_id}/appointments/{appointment_id}/reschedule"),
    ("POST", "/clinics/279/appointments/53/no-show", "/clinics/{clinic_id}/appointments/{appointment_id}/no-show"),
    ("POST", "/clinics/279/appointments/53/synthetic-action", "/[redacted]"),
    ("GET", "/clinics/279/patients/83/medical-record", "/clinics/{clinic_id}/patients/{patient_id}/medical-record"),
    ("POST", "/clinics/279/patients/83/visits", "/clinics/{clinic_id}/patients/{patient_id}/visits"),
    ("PATCH", "/clinics/279/patients/83/visits/10", "/clinics/{clinic_id}/patients/{patient_id}/visits/{visit_id}"),
    ("GET", "/clinics/279/patients/83/visits/10/history", "/clinics/{clinic_id}/patients/{patient_id}/visits/{visit_id}/history"),
    ("POST", "/clinics/279/patients/83/visits/10/finalize", "/clinics/{clinic_id}/patients/{patient_id}/visits/{visit_id}/finalize"),
    ("GET", "/clinics/279/patients/83/visits/synthetic-detail", "/[redacted]"),
    ("POST", "/clinics/279/patients/83/charges", "/clinics/{clinic_id}/patients/{patient_id}/charges"),
    ("GET", "/clinics/279/patients/83/billing-summary", "/clinics/{clinic_id}/patients/{patient_id}/billing-summary"),
    ("GET", "/clinics/279/charges/83", "/clinics/{clinic_id}/charges/{charge_id}"),
    ("POST", "/clinics/279/charges/83/payments", "/clinics/{clinic_id}/charges/{charge_id}/payments"),
    ("POST", "/clinics/279/charges/83/cancel", "/clinics/{clinic_id}/charges/{charge_id}/cancel"),
    ("POST", "/clinics/279/payments/83/reverse", "/clinics/{clinic_id}/payments/{payment_id}/reverse"),
    ("GET", "/clinics/279/billing/summary", "/clinics/{clinic_id}/billing/summary"),
    ("GET", "/clinics/279/dashboard", "/clinics/{clinic_id}/dashboard"),
    ("GET", "/clinics/synthetic/dashboard", "/[redacted]"),
    ("GET", "/auth/clinics", "/auth/clinics"),
    ("POST", "/clinics/279/charges/synthetic-id/payments", "/[redacted]"),
])
def test_actual_access_logs_use_safe_targets(live_server, method, path, logged):
    client, output, _ = live_server
    response = client.request(method, path + "?q=synthetic-private")
    lines = output.getvalue().splitlines()
    assert len(lines) == 1
    assert f'"{method} {logged} HTTP/1.1" {response.status_code}' in lines[0]
    assert "synthetic" not in lines[0] and "?" not in lines[0]


def test_filter_sanitizes_args_and_generic_message():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0,
                               '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:123", "GET", "/clinics/00042/patients?q=synthetic", "1.1", 401), None)
    record.message = record.getMessage()
    assert SafeAccessFilter().filter(record)
    assert record.args[2] == "/clinics/{clinic_id}/patients"
    assert "synthetic" not in logging.Formatter("%(message)s").format(record)
    assert 'GET /clinics/{clinic_id}/patients HTTP/1.1" 401' in record.getMessage()


def test_configuration_is_idempotent():
    logger = logging.getLogger("uvicorn.access")
    handlers = logger.handlers[:]
    configure_access_log_privacy()
    configure_access_log_privacy()
    assert logger.handlers == handlers
    assert sum(isinstance(f, SafeAccessFilter) for f in logger.filters) == 1


def render_access_record(record):
    """Apply the filter before the real Uvicorn formatter, as a logger does."""
    output = io.StringIO()
    logger = logging.Logger("uvicorn.access", logging.INFO)
    logger.propagate = False
    logger.addFilter(SafeAccessFilter())
    handler = logging.StreamHandler(output)
    handler.setFormatter(uvicorn.logging.AccessFormatter(
        fmt='%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False,
    ))
    logger.addHandler(handler)
    logger.handle(record)
    return output.getvalue()


@pytest.mark.parametrize("message", [
    '%s - "%s %s HTTP/%s" %d',
    'Changed template: %s %s %s %s %s',
    'Already formatted GET /clinics/42/patients?q=synthetic-template',
])
@pytest.mark.parametrize("method,target", [("GET", "/clinics/42/patients"),
                                          ("PATCH", "/clinics/42/patients/007")])
def test_compatible_args_use_safe_template_and_real_formatter(message, method, target):
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, message,
                               ("127.0.0.1:123", method,
                                target + "?q=synthetic%20private&other=synthetic-other",
                                "1.1", 422), None)
    record.message = "synthetic-cached"
    record.color_message = "synthetic-colored"
    rendered = render_access_record(record)
    logged = "/clinics/{clinic_id}/patients"
    if method == "PATCH":
        logged += "/{patient_id}"
    assert rendered.splitlines() == [f'127.0.0.1:123 - "{method} {logged} HTTP/1.1" 422 Unprocessable Entity']
    assert "synthetic" not in rendered and "?" not in rendered
    assert "synthetic" not in record.getMessage()


@pytest.mark.parametrize("args", [
    (),
    ("GET", "/clinics/42/patients?q=synthetic-short", "1.1", 200),
    ("127.0.0.1", "GET", "/clinics/42/patients?q=synthetic-extra", "1.1", 200, "extra"),
    ["127.0.0.1", "GET", "/clinics/42/patients?q=synthetic-list", "1.1", 200],
    {"target": "/clinics/42/patients?q=synthetic-dict"},
    "GET /clinics/42/patients?q=synthetic-string",
    ("127.0.0.1", "GET", b"/clinics/42/patients?q=synthetic-bytes", "1.1", 200),
    ("127.0.0.1", "GET", "/clinics/42/patients?q=synthetic-status", "1.1", "200"),
    ("127.0.0.1", "/clinics/42/patients?q=synthetic-moved", "GET", "1.1", 200),
])
def test_unrecognized_records_are_not_emitted(args):
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0,
                               "GET /clinics/42/patients?q=synthetic-unrecognized", (), None)
    record.args = args
    assert render_access_record(record) == ""


def test_installed_uvicorn_matches_pin():
    assert uvicorn.__version__ == "0.52.4"


@pytest.mark.parametrize("query", ["q=synthetic-phone", "q=synthetic%20name%2B%25",
                                  "unexpected=synthetic-private&%73ecret=synthetic-other"])
def test_actual_patch_access_log_and_original_body(live_server, query):
    client, output, received = live_server
    response = client.patch(f"/clinics/279/patients/53?{query}", json={"first_name": "SyntheticBody"})
    assert response.status_code == 200
    assert received == [{"first_name": "SyntheticBody"}]
    lines = output.getvalue().splitlines()
    assert len(lines) == 1
    assert '"PATCH /clinics/{clinic_id}/patients/{patient_id} HTTP/1.1" 200 OK' in lines[0]
    assert "?" not in lines[0] and "synthetic" not in lines[0].lower()
    assert "unexpected" not in lines[0] and "%73ecret" not in lines[0]


def test_unrecognized_patch_record_is_not_emitted():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0,
                               "PATCH /clinics/42/patients/7?q=synthetic-unknown", (), None)
    assert render_access_record(record) == ""



def test_appointment_access_log_omits_body_and_validation_input(live_server):
    client, output, _ = live_server
    response = client.post(
        "/clinics/279/appointments?value=synthetic-query",
        content='{"private":"synthetic-body",',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid scheduling request"}
    assert output.getvalue().count('"POST /clinics/{clinic_id}/appointments HTTP/1.1" 422') == 1
    assert "synthetic" not in output.getvalue()



def test_clinical_access_log_omits_body_and_validation_input(live_server):
    client, output, _ = live_server
    response = client.post(
        "/clinics/279/patients/83/visits?value=synthetic-query",
        content='{"diagnosis":"synthetic-body",',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid clinical request"}
    assert '"POST /clinics/{clinic_id}/patients/{patient_id}/visits HTTP/1.1" 422' in output.getvalue()
    assert "synthetic" not in output.getvalue()
