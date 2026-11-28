from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Date, String, cast, func, literal, select
from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.core.permissions import Permission, get_permissions_for_roles
from app.db.models import Appointment, AppointmentStatus, MedicalVisit, MembershipRoleValue, Patient, VisitStatus
from app.schemas.dashboard import AdministrativeMetrics, ClinicalMetrics, DashboardFinancial, DashboardRead
from app.services.appointment import clinic_wide, own_profile
from app.services.billing import REPORT_TIMEZONE, ZERO, billing_report_query, build_billing_summary, report_boundaries


class DashboardError(Exception):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local_day(timestamp):
    return cast(func.timezone(REPORT_TIMEZONE, timestamp), Date)


def json_rows(statement, *order_by):
    rows = statement.subquery()
    item = func.row_to_json(rows.table_valued())
    if order_by:
        item = aggregate_order_by(item, *(rows.c[name] for name in order_by))
    return select(func.json_agg(item)).select_from(rows).scalar_subquery()


def administrative_columns(membership, today_start, today_end, now, upcoming_end, start, end):
    clinic = membership.clinic_id
    scope = [Appointment.clinic_id == clinic]
    wide = clinic_wide(membership)
    if not wide:
        scope.append(Appointment.doctor_profile_id.in_(own_profile(clinic, membership.user_id)))
    period = (*scope, Appointment.starts_at >= start, Appointment.starts_at < end)
    status_counts = select(Appointment.status, func.count().label("count")).where(*period).group_by(Appointment.status)
    day = local_day(Appointment.starts_at)
    activity = select(day.label("date"), func.count().label("count")).where(*period).group_by(day)
    upcoming = select(
        Appointment.id, Appointment.patient_id, Appointment.doctor_profile_id,
        Appointment.starts_at, Appointment.ends_at, Appointment.status,
    ).where(
        *scope, Appointment.starts_at >= now, Appointment.starts_at < upcoming_end,
        Appointment.status == AppointmentStatus.SCHEDULED,
    ).order_by(Appointment.starts_at, Appointment.id).limit(10)
    today = select(func.count()).select_from(Appointment).where(
        *scope, Appointment.starts_at >= today_start, Appointment.starts_at < today_end,
    ).scalar_subquery()
    columns = [today.label("today_appointments"), json_rows(status_counts).label("statuses"),
               json_rows(activity).label("activity"), json_rows(upcoming, "starts_at", "id").label("upcoming")]
    if wide:
        patients = select(func.count()).select_from(Patient).where(Patient.clinic_id == clinic)
        columns.append(patients.scalar_subquery().label("total_patients"))
    return columns


def clinical_columns(membership, owner: bool, start, end):
    scope = [MedicalVisit.clinic_id == membership.clinic_id]
    if not owner:
        scope.append(MedicalVisit.doctor_profile_id.in_(own_profile(membership.clinic_id, membership.user_id)))
    finalized = MedicalVisit.status == VisitStatus.FINALIZED
    metrics = {
        "draft_visits": func.count().filter(MedicalVisit.status == VisitStatus.DRAFT),
        "finalized_visits": func.count().filter(finalized),
        "finalized_in_period": func.count().filter(
            finalized, MedicalVisit.finalized_at >= start, MedicalVisit.finalized_at < end,
        ),
    }
    snapshot = select(func.json_build_object(
        *(item for name, metric in metrics.items() for item in (literal(name), metric))
    )).select_from(MedicalVisit).where(*scope)
    return snapshot.scalar_subquery().label("clinical")


def collection_days(payments, start, end):
    def by_event(timestamp):
        day = local_day(timestamp)
        return select(day.label("date"), cast(func.sum(payments.c.amount), String).label("amount")).where(
            timestamp >= start, timestamp < end,
        ).group_by(day)

    return [
        json_rows(by_event(payments.c.paid_at)).label("daily_gross"),
        json_rows(by_event(payments.c.reversed_at)).label("daily_reversed"),
    ]


def day_values(rows, key):
    return {date.fromisoformat(row["date"]): row[key] for row in rows or []}


def read_dashboard(db, membership, from_date: date | None, to_date: date | None) -> DashboardRead:
    now = utc_now()
    today = now.astimezone(ZoneInfo(REPORT_TIMEZONE)).date()
    tomorrow = today + timedelta(days=1)
    if from_date is None and to_date is None:
        from_date, to_date = today - timedelta(days=6), tomorrow
    if (from_date is None or to_date is None or not 0 < (to_date - from_date).days <= 31
            or from_date.year < 2 or to_date.year > 9998):
        raise DashboardError("Invalid dashboard date range")
    start, end = report_boundaries(from_date, to_date)
    today_start, today_end = report_boundaries(today, tomorrow)
    _, upcoming_end = report_boundaries(today, today + timedelta(days=7))
    roles = {item.role for item in membership.roles}
    permissions = get_permissions_for_roles(roles)
    owner = MembershipRoleValue.OWNER in roles
    administrative = Permission.APPOINTMENTS_READ in permissions
    clinical = Permission.MEDICAL_RECORDS_READ in permissions
    financial = owner and Permission.PAYMENTS_READ in permissions

    columns = [literal(membership.clinic_id).label("clinic_id")]
    if administrative:
        columns.extend(administrative_columns(membership, today_start, today_end, now, upcoming_end, start, end))
    if clinical:
        columns.append(clinical_columns(membership, owner, start, end))
    statement = select(*columns)
    if financial:
        billing, payments = billing_report_query(membership.clinic_id, start, end)
        billing_rows = billing.subquery()
        statement = statement.add_columns(*billing_rows.c, *collection_days(payments, start, end)).select_from(billing_rows)
    rows = db.execute(statement).mappings().all()

    row = rows[0]
    days = [from_date + timedelta(days=offset) for offset in range((to_date - from_date).days)]
    result = DashboardRead(clinic_id=row.clinic_id, timezone=REPORT_TIMEZONE, today=today,
                           from_date=from_date, to_date=to_date)
    if administrative:
        counts = {item["status"]: item["count"] for item in row.statuses or []}
        activity = day_values(row.activity, "count")
        result.administrative = AdministrativeMetrics(
            scope="clinic" if clinic_wide(membership) else "assigned",
            total_patients=row.get("total_patients"), today_appointments=row.today_appointments,
            appointment_counts_by_status={status: counts.get(status, 0) for status in AppointmentStatus},
            upcoming_appointments=row.upcoming or [],
            daily_appointments=[{"date": day, "count": activity.get(day, 0)} for day in days],
        )
    if clinical:
        result.clinical = ClinicalMetrics(scope="clinic" if owner else "personal", **row.clinical)
    if financial:
        gross = day_values(row.daily_gross, "amount")
        reversed_amount = day_values(row.daily_reversed, "amount")
        daily = []
        for day in days:
            received = Decimal(gross.get(day, ZERO))
            reversals = Decimal(reversed_amount.get(day, ZERO))
            daily.append({"date": day, "gross_payments": received, "reversals": reversals,
                          "net_collections": received - reversals})
        result.financial = DashboardFinancial(
            **build_billing_summary(rows, from_date, to_date).model_dump(), daily_collections=daily,
        )
    return result
