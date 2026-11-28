"""Keep submitted request targets out of Uvicorn access logs."""

import logging
import re


_STATIC_PATHS = frozenset({
    "/", "/health/db", "/auth/login", "/auth/register", "/auth/me",
    "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/auth/clinics",
})
_DASHBOARD_PATH = re.compile(r"/clinics/[0-9]+/dashboard")
_PATIENT_PATH = re.compile(r"/clinics/[0-9]+/patients(?P<detail>/[0-9]+)?")
_SCHEDULING_PATH = re.compile(
    r"/clinics/[0-9]+/(?P<route>appointments|doctor-profiles)"
    r"(?:/(?P<id>[0-9]+)(?:/(?P<action>reschedule|cancel|check-in|complete|no-show|history))?)?"
)
_CLINICAL_PATH = re.compile(
    r"/clinics/[0-9]+/patients/[0-9]+/(?P<route>medical-record|visits(?:/(?P<id>[0-9]+)"
    r"(?:/(?P<action>finalize|history))?)?)"
)
_BILLING_TEMPLATES = tuple(
    (re.compile(re.sub(r"{[a-z_]+}", "[0-9]+", template)), template)
    for template in (
        "/clinics/{clinic_id}/patients/{patient_id}/charges",
        "/clinics/{clinic_id}/patients/{patient_id}/billing-summary",
        "/clinics/{clinic_id}/charges/{charge_id}",
        "/clinics/{clinic_id}/charges/{charge_id}/payments",
        "/clinics/{clinic_id}/charges/{charge_id}/cancel",
        "/clinics/{clinic_id}/payments/{payment_id}/reverse",
        "/clinics/{clinic_id}/billing/summary",
    )
)
_ACCESS_MESSAGE = '%s - "%s %s HTTP/%s" %d'


class SafeAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Pinned Uvicorn supplies five positional args. Do not format unknown
        # records to classify them: msg or args may themselves contain a URL.
        # Suppress only that record if its structure cannot be safely recognized.
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return False
        client, method, target, version, status = record.args
        if not (
            isinstance(client, str)
            and isinstance(method, str) and re.fullmatch(r"[A-Z]+", method)
            and isinstance(target, str) and target.startswith("/")
            and isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+", version)
            and type(status) is int and 100 <= status <= 599
        ):
            return False

        path = target.partition("?")[0]
        patient_match = _PATIENT_PATH.fullmatch(path)
        scheduling_match = _SCHEDULING_PATH.fullmatch(path)
        clinical_match = _CLINICAL_PATH.fullmatch(path)
        if patient_match:
            target = "/clinics/{clinic_id}/patients"
            if patient_match["detail"]:
                target += "/{patient_id}"
        elif scheduling_match:
            route, identifier, action = scheduling_match.group("route", "id", "action")
            target = "/clinics/{clinic_id}/" + route
            if identifier:
                target += "/{appointment_id}" if route == "appointments" else "/{user_id}"
            if action:
                target = target + "/" + action if route == "appointments" else "/[redacted]"
        elif clinical_match:
            route, _, _ = clinical_match["route"].partition("/")
            target = "/clinics/{clinic_id}/patients/{patient_id}/" + route
            if clinical_match["id"]:
                target += "/{visit_id}"
            if clinical_match["action"]:
                target += "/" + clinical_match["action"]
        elif _DASHBOARD_PATH.fullmatch(path):
            target = "/clinics/{clinic_id}/dashboard"
        elif path in _STATIC_PATHS:
            target = path
        else:
            target = next(
                (template for pattern, template in _BILLING_TEMPLATES if pattern.fullmatch(path)),
                "/[redacted]",
            )
        # Canonicalize even a changed template: sensitive URL text must not
        # survive in msg while AccessFormatter independently reads the args.
        record.msg = _ACCESS_MESSAGE
        record.args = (client, method, target, version, status)
        for field in ("message", "color_message"):
            record.__dict__.pop(field, None)
        # Access records have no exception payload in the verified protocol.
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


def configure_access_log_privacy() -> None:
    """Keep existing handlers/formatters and avoid duplicate filter installs."""
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, SafeAccessFilter) for item in logger.filters):
        logger.addFilter(SafeAccessFilter())
