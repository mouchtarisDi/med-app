from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import func, select, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db.models import (
    Appointment, AppointmentStatus, ClinicMembership, MedicalVisit, MedicalVisitEvent, Patient, VisitEventType, VisitStatus,
)
from app.schemas.medical_visit import (
    MedicalRecordRead, VisitCreate, VisitEventPage, VisitEventRead, VisitPage, VisitRead, VisitSummary, VisitUpdate,
)
from app.services.appointment import lock_eligible_doctor


class VisitError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def visit_write(db: Session):
    try:
        yield
    except DBAPIError as error:
        db.rollback()
        state = getattr(error.orig, "pgcode", None)
        name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if state == "23505" and name == "uq_medical_visits_appointment":
            raise VisitError(409, "Appointment already has a visit") from None
        if state == "23503" and name == "fk_medical_visits_clinic_patient":
            raise VisitError(404, "Patient not found or inaccessible") from None
        raise
    except Exception:
        db.rollback()
        raise


def patient_scope(clinic_id: int, patient_id: int):
    return Patient.clinic_id == clinic_id, Patient.id == patient_id


def visit_scope(clinic_id: int, patient_id: int):
    return MedicalVisit.clinic_id == clinic_id, MedicalVisit.patient_id == patient_id


def require_patient(db: Session, clinic_id: int, patient_id: int) -> None:
    if db.scalar(select(Patient.id).where(*patient_scope(clinic_id, patient_id))) is None:
        raise VisitError(404, "Patient not found or inaccessible")


def get_visit(db: Session, clinic_id: int, patient_id: int, visit_id: int, *, lock: bool = False) -> MedicalVisit:
    statement = select(MedicalVisit).where(*visit_scope(clinic_id, patient_id), MedicalVisit.id == visit_id)
    if lock:
        statement = statement.with_for_update(of=MedicalVisit).execution_options(populate_existing=True)
    visit = db.scalar(statement)
    if visit is None:
        raise VisitError(404, "Visit not found or inaccessible")
    return visit


def completed_appointment(
    db: Session, clinic_id: int, patient_id: int, doctor_id: int, appointment_id: int | None, *, lock: bool = False,
) -> Appointment | None:
    if appointment_id is None:
        return None
    statement = select(Appointment).where(
        Appointment.id == appointment_id, Appointment.clinic_id == clinic_id,
        Appointment.patient_id == patient_id, Appointment.doctor_profile_id == doctor_id,
    )
    if lock:
        statement = statement.with_for_update(of=Appointment).execution_options(populate_existing=True)
    appointment = db.scalar(statement)
    if appointment is None:
        raise VisitError(404, "Appointment not found or inaccessible")
    if appointment.status != AppointmentStatus.COMPLETED:
        raise VisitError(409, "Appointment cannot be linked to a visit")
    return appointment


def create_event_and_commit(
    db: Session, visit: MedicalVisit, actor_id: int, event_type: VisitEventType,
) -> VisitRead:
    db.add(MedicalVisitEvent(
        clinic_id=visit.clinic_id, visit_id=visit.id, actor_user_id=actor_id,
        event_type=event_type.value, version=visit.version,
    ))
    db.flush()
    result = VisitRead.model_validate(visit)
    db.commit()
    return result


def check_visit_time(visited_at: datetime, now: datetime, appointment: Appointment | None) -> None:
    if visited_at > now or (appointment is not None and visited_at < appointment.starts_at):
        raise VisitError(422, "Invalid visit time")


def create_visit(db: Session, membership: ClinicMembership, patient_id: int, data: VisitCreate) -> VisitRead:
    clinic_id = membership.clinic_id
    with visit_write(db):
        require_patient(db, clinic_id, patient_id)
        appointment = completed_appointment(
            db, clinic_id, patient_id, data.doctor_profile_id, data.appointment_id, lock=True,
        )
        if not lock_eligible_doctor(db, clinic_id, data.doctor_profile_id):
            raise VisitError(404, "Doctor not found or inaccessible")
        check_visit_time(data.visited_at, utc_now(), appointment)
        visit = MedicalVisit(clinic_id=clinic_id, patient_id=patient_id, created_by_user_id=membership.user_id,
                             **data.model_dump())
        db.add(visit)
        db.flush()
        return create_event_and_commit(db, visit, membership.user_id, VisitEventType.CREATED)


def check_version(visit: MedicalVisit, version: int) -> None:
    if visit.version != version:
        raise VisitError(409, "Visit version conflict")


def update_visit(
    db: Session, membership: ClinicMembership, patient_id: int, visit_id: int, data: VisitUpdate,
) -> VisitRead:
    with visit_write(db):
        visit = get_visit(db, membership.clinic_id, patient_id, visit_id, lock=True)
        check_version(visit, data.expected_version)
        if visit.status != VisitStatus.DRAFT:
            raise VisitError(409, "Finalized visit cannot be edited")
        supplied = data.model_dump(exclude_unset=True, exclude={"expected_version"})
        changes = {field: value for field, value in supplied.items() if getattr(visit, field) != value}
        if not changes:
            return VisitRead.model_validate(visit)
        now = utc_now()
        if "visited_at" in changes:
            appointment = completed_appointment(
                db, visit.clinic_id, patient_id, visit.doctor_profile_id, visit.appointment_id,
            )
            check_visit_time(changes["visited_at"], now, appointment)
        for field, value in changes.items():
            setattr(visit, field, value)
        visit.version += 1
        visit.updated_at = now
        return create_event_and_commit(db, visit, membership.user_id, VisitEventType.UPDATED)


def finalize_visit(
    db: Session, membership: ClinicMembership, patient_id: int, visit_id: int, version: int,
) -> VisitRead:
    with visit_write(db):
        visit = get_visit(db, membership.clinic_id, patient_id, visit_id, lock=True)
        if not lock_eligible_doctor(db, visit.clinic_id, visit.doctor_profile_id, membership.user_id):
            raise VisitError(403, "Forbidden")
        check_version(visit, version)
        if visit.status == VisitStatus.FINALIZED:
            return VisitRead.model_validate(visit)
        appointment = completed_appointment(
            db, visit.clinic_id, patient_id, visit.doctor_profile_id, visit.appointment_id,
        )
        now = utc_now()
        check_visit_time(visit.visited_at, now, appointment)
        visit.status = VisitStatus.FINALIZED.value
        visit.finalized_at = visit.updated_at = now
        visit.finalized_by_user_id = membership.user_id
        visit.version += 1
        return create_event_and_commit(db, visit, membership.user_id, VisitEventType.FINALIZED)


_SUMMARY_COLUMNS = (
    MedicalVisit.id, MedicalVisit.doctor_profile_id, MedicalVisit.appointment_id,
    MedicalVisit.visited_at, MedicalVisit.status,
)


def list_visits(db: Session, clinic_id: int, patient_id: int, limit: int, offset: int) -> VisitPage:
    require_patient(db, clinic_id, patient_id)
    rows = db.execute(select(*_SUMMARY_COLUMNS).where(*visit_scope(clinic_id, patient_id))
                      .order_by(MedicalVisit.visited_at.desc(), MedicalVisit.id.desc()).limit(limit).offset(offset))
    return VisitPage(items=[VisitSummary.model_validate(row) for row in rows], limit=limit, offset=offset)


def list_visit_history(
    db: Session, clinic_id: int, patient_id: int, visit_id: int, limit: int, offset: int,
) -> VisitEventPage:
    get_visit(db, clinic_id, patient_id, visit_id)
    rows = db.scalars(select(MedicalVisitEvent).where(
        MedicalVisitEvent.clinic_id == clinic_id, MedicalVisitEvent.visit_id == visit_id,
    ).order_by(MedicalVisitEvent.version).limit(limit).offset(offset))
    return VisitEventPage(items=[VisitEventRead.model_validate(row) for row in rows], limit=limit, offset=offset)


def read_medical_record(db: Session, clinic_id: int, patient_id: int) -> MedicalRecordRead:
    scope = visit_scope(clinic_id, patient_id)
    finalized = MedicalVisit.status == VisitStatus.FINALIZED
    totals = select(
        func.count().filter(MedicalVisit.status == VisitStatus.DRAFT).label("draft_count"),
        func.count().filter(finalized).label("finalized_count"),
        func.max(MedicalVisit.visited_at).filter(finalized).label("last_finalized_visit_at"),
    ).where(*scope).subquery()
    recent = select(*_SUMMARY_COLUMNS).where(*scope, finalized).order_by(
        MedicalVisit.visited_at.desc(), MedicalVisit.id.desc(),
    ).limit(5).subquery()
    rows = db.execute(select(
        Patient.id.label("patient_id"), Patient.first_name, Patient.last_name,
        totals.c.draft_count, totals.c.finalized_count, totals.c.last_finalized_visit_at, *recent.c,
    ).select_from(Patient).join(totals, true()).outerjoin(recent, true())
        .where(*patient_scope(clinic_id, patient_id)).order_by(recent.c.visited_at.desc(), recent.c.id.desc())).all()
    if not rows:
        raise VisitError(404, "Patient not found or inaccessible")
    first = rows[0]
    return MedicalRecordRead(
        patient_id=first.patient_id, first_name=first.first_name, last_name=first.last_name,
        draft_count=first.draft_count, finalized_count=first.finalized_count,
        last_finalized_visit_at=first.last_finalized_visit_at,
        recent_visits=[VisitSummary.model_validate(row) for row in rows if row.id is not None],
    )
