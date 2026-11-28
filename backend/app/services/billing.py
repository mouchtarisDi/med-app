from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Appointment, Charge, MedicalVisit, Patient, Payment, PaymentMethod, PaymentReversal, VisitStatus
from app.schemas.billing import (
    BillingPage, BillingSummary, ChargeCreate, ChargeRead, Collections, PaymentCreate, PaymentRead,
    ReversalRead, Settlement,
)

ZERO = Decimal("0.00")
REPORT_TIMEZONE = "Europe/Athens"


class BillingError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@contextmanager
def billing_write(db: Session):
    try:
        yield
        db.commit()
    except IntegrityError as error:
        db.rollback()
        name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if name == "uq_charges_visit":
            raise BillingError(409, "Visit already has a charge") from None
        if name in {"uq_payment_reversals_payment", "uq_charges_request", "uq_payments_request"}:
            raise BillingError(409, "Billing operation conflicts with an existing record") from None
        if name in {"fk_charges_patient", "fk_charges_visit", "fk_charges_appointment"}:
            raise BillingError(404, "Billing reference not found or inaccessible") from None
        raise
    except Exception:
        db.rollback()
        raise


def require_patient(db: Session, clinic_id: int, patient_id: int) -> None:
    if db.scalar(select(Patient.id).where(Patient.clinic_id == clinic_id, Patient.id == patient_id)) is None:
        raise BillingError(404, "Patient not found or inaccessible")


def request_scope(db: Session, model, actor_column, clinic: int, actor: int, key: str, target: int, data):
    # Serialize matching keys before taking any charge lock. A hash collision
    # causes extra waiting only. The stored scope compares the full key.
    lock_scope = f"billing:{model.__tablename__}:{clinic}:{actor}:{key}"
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_scope, 0))))
    fingerprint = sha256(f"{target}:{data.model_dump_json()}".encode()).hexdigest()
    existing = db.scalar(select(model).where(
        model.clinic_id == clinic, actor_column == actor, model.idempotency_key == key,
    ))
    if existing is not None and existing.request_fingerprint != fingerprint:
        raise BillingError(409, "Idempotency key was used for a different request")
    return existing, fingerprint


def require_past(value: datetime) -> None:
    if value > datetime.now(timezone.utc):
        raise BillingError(422, "Billing event time cannot be in the future")


def linked_appointment(db: Session, clinic: int, patient: int, data: ChargeCreate) -> int | None:
    appointment_id = data.appointment_id
    if data.medical_visit_id is not None:
        visit = db.execute(select(MedicalVisit.status, MedicalVisit.appointment_id).where(
            MedicalVisit.clinic_id == clinic, MedicalVisit.patient_id == patient,
            MedicalVisit.id == data.medical_visit_id,
        )).one_or_none()
        if visit is None:
            raise BillingError(404, "Visit not found or inaccessible")
        if visit.status != VisitStatus.FINALIZED:
            raise BillingError(409, "Visit must be finalized")
        if appointment_id is not None and visit.appointment_id is not None and visit.appointment_id != appointment_id:
            raise BillingError(409, "Appointment conflicts with the linked visit")
        appointment_id = visit.appointment_id if appointment_id is None else appointment_id
    if appointment_id is not None and db.scalar(select(Appointment.id).where(
        Appointment.clinic_id == clinic, Appointment.patient_id == patient, Appointment.id == appointment_id,
    )) is None:
        raise BillingError(404, "Appointment not found or inaccessible")
    return appointment_id


def reversal_join():
    return and_(PaymentReversal.clinic_id == Payment.clinic_id, PaymentReversal.payment_id == Payment.id)


def effective_for_charge():
    return (
        select(func.coalesce(func.sum(Payment.amount), ZERO))
        .select_from(Payment).outerjoin(PaymentReversal, reversal_join())
        .where(Payment.clinic_id == Charge.clinic_id, Payment.charge_id == Charge.id, PaymentReversal.id.is_(None))
        .correlate(Charge).scalar_subquery()
    )


def charge_response(charge: Charge, effective: Decimal) -> ChargeRead:
    if not effective:
        settlement = Settlement.UNPAID
    elif effective == charge.amount:
        settlement = Settlement.PAID
    else:
        settlement = Settlement.PARTIALLY_PAID
    return ChargeRead.model_validate({
        **{field: getattr(charge, field) for field in ChargeRead.model_fields
           if field not in {"effective_payments", "outstanding_balance", "settlement_status"}},
        "effective_payments": effective,
        "outstanding_balance": charge.amount - effective if charge.cancelled_at is None else ZERO,
        "settlement_status": settlement,
    })


def payment_response(payment: Payment, reversal: PaymentReversal | None) -> PaymentRead:
    fields = {field: getattr(payment, field) for field in PaymentRead.model_fields if field != "reversal"}
    return PaymentRead.model_validate({**fields, "reversal": reversal})


def charge_query(clinic: int):
    return select(Charge, effective_for_charge()).where(Charge.clinic_id == clinic)


def get_charge(db: Session, clinic: int, charge_id: int) -> ChargeRead:
    row = db.execute(charge_query(clinic).where(Charge.id == charge_id)).one_or_none()
    if row is None:
        raise BillingError(404, "Charge not found or inaccessible")
    return charge_response(*row)


def list_charges(db: Session, clinic: int, patient: int, limit: int, offset: int) -> BillingPage[ChargeRead]:
    require_patient(db, clinic, patient)
    rows = db.execute(charge_query(clinic).where(Charge.patient_id == patient)
                      .order_by(Charge.charged_at.desc(), Charge.id.desc()).limit(limit).offset(offset))
    return BillingPage(items=[charge_response(*row) for row in rows], limit=limit, offset=offset)


def create_charge(db: Session, clinic: int, actor: int, patient: int, key: str, data: ChargeCreate) -> ChargeRead:
    with billing_write(db):
        charge, fingerprint = request_scope(db, Charge, Charge.created_by_user_id, clinic, actor, key, patient, data)
        if charge is not None:
            return get_charge(db, clinic, charge.id)
        require_patient(db, clinic, patient)
        require_past(data.charged_at)
        appointment = linked_appointment(db, clinic, patient, data)
        charge = Charge(clinic_id=clinic, patient_id=patient, created_by_user_id=actor,
                        amount=data.amount, description=data.description.value, charged_at=data.charged_at,
                        medical_visit_id=data.medical_visit_id, appointment_id=appointment,
                        idempotency_key=key, request_fingerprint=fingerprint)
        db.add(charge)
        db.flush()
        return charge_response(charge, ZERO)


def lock_charge(db: Session, clinic: int, charge_id: int) -> Charge:
    charge = db.scalar(select(Charge).where(Charge.clinic_id == clinic, Charge.id == charge_id)
                       .with_for_update().execution_options(populate_existing=True))
    if charge is None:
        raise BillingError(404, "Charge not found or inaccessible")
    return charge


def settled_amount(db: Session, charge: Charge) -> Decimal:
    # A separate statement after locking sees transactions committed while we waited.
    return db.scalar(select(effective_for_charge()).select_from(Charge)
                     .where(Charge.clinic_id == charge.clinic_id, Charge.id == charge.id))


def find_reversal(db: Session, clinic: int, payment_id: int) -> PaymentReversal | None:
    return db.scalar(select(PaymentReversal).where(
        PaymentReversal.clinic_id == clinic, PaymentReversal.payment_id == payment_id,
    ))


def record_payment(db: Session, clinic: int, actor: int, charge_id: int, key: str, data: PaymentCreate) -> PaymentRead:
    with billing_write(db):
        payment, fingerprint = request_scope(
            db, Payment, Payment.recorded_by_user_id, clinic, actor, key, charge_id, data,
        )
        if payment is not None:
            return payment_response(payment, find_reversal(db, clinic, payment.id))
        charge = lock_charge(db, clinic, charge_id)
        if charge.cancelled_at is not None:
            raise BillingError(409, "Charge is cancelled")
        if data.amount > charge.amount - settled_amount(db, charge):
            raise BillingError(409, "Payment exceeds the outstanding balance")
        require_past(data.paid_at)
        payment = Payment(clinic_id=clinic, charge_id=charge_id, recorded_by_user_id=actor,
                          amount=data.amount, payment_method=data.payment_method.value, paid_at=data.paid_at,
                          idempotency_key=key, request_fingerprint=fingerprint)
        db.add(payment)
        db.flush()
        return payment_response(payment, None)


def list_payments(db: Session, clinic: int, charge_id: int, limit: int, offset: int) -> BillingPage[PaymentRead]:
    if db.scalar(select(Charge.id).where(Charge.clinic_id == clinic, Charge.id == charge_id)) is None:
        raise BillingError(404, "Charge not found or inaccessible")
    rows = db.execute(select(Payment, PaymentReversal).outerjoin(PaymentReversal, reversal_join())
                      .where(Payment.clinic_id == clinic, Payment.charge_id == charge_id)
                      .order_by(Payment.paid_at.desc(), Payment.id.desc()).limit(limit).offset(offset))
    return BillingPage(items=[payment_response(*row) for row in rows], limit=limit, offset=offset)


def cancel_charge(db: Session, clinic: int, actor: int, charge_id: int) -> ChargeRead:
    with billing_write(db):
        charge = lock_charge(db, clinic, charge_id)
        if settled_amount(db, charge):
            raise BillingError(409, "Charge has effective payments")
        if charge.cancelled_at is None:
            charge.cancelled_at = db.scalar(select(func.clock_timestamp()))
            charge.cancelled_by_user_id = actor
            db.flush()
        return charge_response(charge, ZERO)


def reverse_payment(db: Session, clinic: int, actor: int, payment_id: int) -> ReversalRead:
    with billing_write(db):
        charge_id = db.scalar(select(Payment.charge_id).where(Payment.clinic_id == clinic, Payment.id == payment_id))
        if charge_id is None:
            raise BillingError(404, "Payment not found or inaccessible")
        lock_charge(db, clinic, charge_id)
        # The original payment is immutable. Read correction state after the lock.
        if find_reversal(db, clinic, payment_id) is not None:
            raise BillingError(409, "Payment is already reversed")
        reversal = PaymentReversal(clinic_id=clinic, payment_id=payment_id, reversed_by_user_id=actor)
        db.add(reversal)
        db.flush()
        return ReversalRead.model_validate(reversal)


def report_boundaries(from_date: date, to_date: date) -> tuple[datetime, datetime]:
    if not 0 < (to_date - from_date).days <= 366 or from_date.year < 2 or to_date.year > 9998:
        raise BillingError(422, "Invalid billing date range")
    zone = ZoneInfo(REPORT_TIMEZONE)
    return tuple(datetime.combine(day, time.min, zone).astimezone(timezone.utc) for day in (from_date, to_date))


def billing_summary(
    db: Session, clinic: int, from_date: date, to_date: date, patient: int | None = None,
) -> BillingSummary:
    start, end = report_boundaries(from_date, to_date)
    if patient is not None:
        require_patient(db, clinic, patient)
    statement, _ = billing_report_query(clinic, start, end, patient)
    return build_billing_summary(db.execute(statement).mappings().all(), from_date, to_date)


def billing_report_query(clinic: int, start: datetime, end: datetime, patient: int | None = None):
    charge_scope = select(Charge.id, Charge.amount, Charge.charged_at, Charge.cancelled_at).where(
        Charge.clinic_id == clinic,
    )
    if patient is not None:
        charge_scope = charge_scope.where(Charge.patient_id == patient)
    charges = charge_scope.cte("scoped_charges")
    payments = (
        select(Payment.charge_id, Payment.amount, Payment.payment_method, Payment.paid_at, PaymentReversal.reversed_at)
        .select_from(Payment).join(charges, charges.c.id == Payment.charge_id).outerjoin(PaymentReversal, reversal_join())
        .where(Payment.clinic_id == clinic).cte("scoped_payments")
    )
    effective = (
        select(payments.c.charge_id, func.sum(payments.c.amount).label("paid"))
        .where(payments.c.reversed_at.is_(None)).group_by(payments.c.charge_id).cte("effective")
    )
    paid = func.coalesce(effective.c.paid, ZERO)
    active = charges.c.cancelled_at.is_(None)
    totals = select(
        func.coalesce(func.sum(charges.c.amount).filter(charges.c.charged_at >= start, charges.c.charged_at < end), ZERO)
        .label("charges_issued"),
        func.coalesce(func.sum(charges.c.amount - paid).filter(active), ZERO).label("current_outstanding"),
        func.count().filter(active, paid == ZERO).label("current_unpaid_count"),
        func.count().filter(active, paid > ZERO, paid < charges.c.amount).label("current_partially_paid_count"),
    ).select_from(charges.outerjoin(effective, effective.c.charge_id == charges.c.id)).subquery()
    methods = select(
        payments.c.payment_method,
        func.coalesce(func.sum(payments.c.amount).filter(payments.c.paid_at >= start, payments.c.paid_at < end), ZERO)
        .label("gross"),
        func.coalesce(func.sum(payments.c.amount).filter(
            payments.c.reversed_at >= start, payments.c.reversed_at < end,
        ), ZERO).label("reversed"),
    ).group_by(payments.c.payment_method).subquery()
    return select(totals, methods).select_from(totals.outerjoin(methods, true())), payments


def build_billing_summary(rows, from_date: date, to_date: date) -> BillingSummary:
    by_method = {method: Collections(gross_payments=ZERO, reversals=ZERO, net_collections=ZERO)
                 for method in PaymentMethod}
    for row in rows:
        if row.payment_method is not None:
            by_method[PaymentMethod(row.payment_method)] = Collections(
                gross_payments=row.gross, reversals=row.reversed, net_collections=row.gross - row.reversed,
            )
    gross = sum((item.gross_payments for item in by_method.values()), ZERO)
    reversals = sum((item.reversals for item in by_method.values()), ZERO)
    first = rows[0]
    return BillingSummary(
        from_date=from_date, to_date=to_date, timezone=REPORT_TIMEZONE, currency="EUR",
        charges_issued=first.charges_issued, current_outstanding=first.current_outstanding,
        current_unpaid_count=first.current_unpaid_count, current_partially_paid_count=first.current_partially_paid_count,
        gross_payments=gross, reversals=reversals, net_collections=gross - reversals, payment_methods=by_method,
    )
