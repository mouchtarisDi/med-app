from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db.models import (
    Appointment, AppointmentEvent, AppointmentEventType, AppointmentStatus, ClinicMembership, DoctorProfile, MembershipRole, MembershipRoleValue, Patient, User,
)
from app.schemas.appointment import (
    AppointmentCreate, AppointmentEventRead, AppointmentHistory, AppointmentList, AppointmentRead,
    AppointmentReschedule, AppointmentSlot, DoctorProfileRead, SchedulableDoctor,
)


class AppointmentError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def doctor_not_found() -> AppointmentError:
    return AppointmentError(404, "Doctor not found or inaccessible")


def clinic_wide(membership: ClinicMembership) -> bool:
    return any(role.role in {MembershipRoleValue.OWNER, MembershipRoleValue.SECRETARY}
               for role in membership.roles)


def eligible_staff(statement, clinic_id: int):
    return (
        statement.join(ClinicMembership, and_(
            ClinicMembership.user_id == User.id, ClinicMembership.clinic_id == clinic_id,
        ))
        .join(MembershipRole, MembershipRole.membership_id == ClinicMembership.id)
        .where(User.is_active.is_(True), MembershipRole.role == MembershipRoleValue.DOCTOR)
    )


def eligible_profiles(statement, clinic_id: int):
    return eligible_staff(statement.join(User, User.id == DoctorProfile.user_id), clinic_id).where(
        DoctorProfile.clinic_id == clinic_id, DoctorProfile.is_active.is_(True),
    )


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def slot_end(data: AppointmentSlot) -> datetime:
    try:
        return data.end_time()
    except OverflowError:
        raise AppointmentError(422, "Invalid appointment time") from None


def own_profile(clinic_id: int, user_id: int):
    return eligible_profiles(select(DoctorProfile.id), clinic_id).where(DoctorProfile.user_id == user_id)


def lock_eligible_doctor(db: Session, clinic_id: int, doctor_id: int, user_id: int | None = None) -> bool:
    doctor = eligible_profiles(select(DoctorProfile.id), clinic_id).where(DoctorProfile.id == doctor_id)
    if user_id is not None:
        doctor = doctor.where(DoctorProfile.user_id == user_id)
    # Shared locks allow concurrent bookings; updates and deletes of eligibility rows wait.
    return db.scalar(doctor.with_for_update(read=True)) is not None


@contextmanager
def appointment_write(db: Session):
    try:
        yield
    except DBAPIError as error:
        db.rollback()
        state = getattr(error.orig, "pgcode", None)
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if state == "23P01" and constraint == "ex_appointments_doctor_slot":
            raise AppointmentError(409, "Appointment scheduling conflict") from None
        if state == "23503" and constraint == "fk_appointments_clinic_patient":
            raise AppointmentError(404, "Patient not found or inaccessible") from None
        raise
    except Exception:
        db.rollback()
        raise


def save_appointment(
    db: Session, membership: ClinicMembership, appointment: Appointment, event_type: AppointmentEventType,
    previous: tuple[str, datetime, datetime] | None = None,
) -> AppointmentRead:
    previous_status, previous_start, previous_end = previous or (None, None, None)
    db.add(AppointmentEvent(
        clinic_id=appointment.clinic_id, appointment_id=appointment.id, actor_user_id=membership.user_id,
        event_type=event_type.value, previous_status=previous_status, resulting_status=appointment.status,
        previous_starts_at=previous_start, previous_ends_at=previous_end,
        resulting_starts_at=appointment.starts_at, resulting_ends_at=appointment.ends_at,
    ))
    db.flush()
    result = AppointmentRead.model_validate(appointment)
    db.commit()
    return result


def create_appointment(db: Session, membership: ClinicMembership, data: AppointmentCreate) -> AppointmentRead:
    ends_at = slot_end(data)
    clinic_id = membership.clinic_id
    with appointment_write(db):
        user_id = None if clinic_wide(membership) else membership.user_id
        if not lock_eligible_doctor(db, clinic_id, data.doctor_profile_id, user_id):
            raise doctor_not_found()
        if db.scalar(select(Patient.id).where(Patient.clinic_id == clinic_id, Patient.id == data.patient_id)) is None:
            raise AppointmentError(404, "Patient not found or inaccessible")
        if data.starts_at < utc_now():
            raise AppointmentError(422, "Invalid appointment time")

        appointment = Appointment(
            clinic_id=clinic_id, doctor_profile_id=data.doctor_profile_id, patient_id=data.patient_id,
            starts_at=data.starts_at, ends_at=ends_at,
        )
        db.add(appointment)
        db.flush()
        return save_appointment(db, membership, appointment, AppointmentEventType.CREATED)


def list_appointments(
    db: Session, membership: ClinicMembership, start: datetime, end: datetime,
    doctor_id: int | None, patient_id: int | None, limit: int, offset: int,
) -> AppointmentList:
    if not timedelta(0) < end - start <= timedelta(days=31):
        raise AppointmentError(422, "Invalid appointment date range")

    clinic_id = membership.clinic_id
    statement = select(Appointment).where(
        Appointment.clinic_id == clinic_id, Appointment.starts_at < end, Appointment.ends_at > start,
    )
    if not clinic_wide(membership):
        assigned = own_profile(clinic_id, membership.user_id)
        own_id = db.scalar(assigned)
        if own_id is None or (doctor_id is not None and doctor_id != own_id):
            raise doctor_not_found()
        # Recheck live eligibility in the schedule query itself.
        statement = statement.where(Appointment.doctor_profile_id.in_(assigned))
    if doctor_id is not None:
        statement = statement.where(Appointment.doctor_profile_id == doctor_id)
    if patient_id is not None:
        statement = statement.where(Appointment.patient_id == patient_id)
    rows = db.scalars(statement.order_by(Appointment.starts_at, Appointment.id).limit(limit).offset(offset))
    return AppointmentList(items=[AppointmentRead.model_validate(row) for row in rows], limit=limit, offset=offset)


def activate_doctor_profile(db: Session, membership: ClinicMembership, user_id: int) -> DoctorProfileRead:
    clinic_id = membership.clinic_id
    try:
        target = eligible_staff(select(User.id), clinic_id).where(User.id == user_id)
        if db.scalar(target.with_for_update(read=True)) is None:
            raise doctor_not_found()

        statement = insert(DoctorProfile).values(clinic_id=clinic_id, user_id=user_id, is_active=True)
        statement = statement.on_conflict_do_update(
            constraint="uq_doctor_profiles_clinic_user", set_={"is_active": True},
        ).returning(DoctorProfile)
        profile = db.scalars(statement, execution_options={"populate_existing": True}).one()
        result = DoctorProfileRead.model_validate(profile)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def list_schedulable_doctors(db: Session, membership: ClinicMembership) -> list[SchedulableDoctor]:
    statement = eligible_profiles(select(DoctorProfile.id, User.full_name), membership.clinic_id)
    if not clinic_wide(membership):
        statement = statement.where(DoctorProfile.user_id == membership.user_id)
    rows = db.execute(statement.order_by(DoctorProfile.id))
    return [SchedulableDoctor(id=row.id, full_name=row.full_name) for row in rows]



def appointment_not_found() -> AppointmentError:
    return AppointmentError(404, "Appointment not found or inaccessible")


def scoped_appointment(db: Session, membership: ClinicMembership, appointment_id: int, *, lock: bool = False):
    statement = select(Appointment).where(
        Appointment.clinic_id == membership.clinic_id, Appointment.id == appointment_id,
    )
    if not clinic_wide(membership):
        statement = statement.where(
            Appointment.doctor_profile_id.in_(own_profile(membership.clinic_id, membership.user_id))
        )
    if lock:
        statement = statement.with_for_update(of=Appointment).execution_options(populate_existing=True)
    appointment = db.scalar(statement)
    if appointment is None:
        raise appointment_not_found()
    return appointment


def read_appointment(db: Session, membership: ClinicMembership, appointment_id: int) -> AppointmentRead:
    return AppointmentRead.model_validate(scoped_appointment(db, membership, appointment_id))


def read_appointment_history(
    db: Session, membership: ClinicMembership, appointment_id: int, limit: int, offset: int,
) -> AppointmentHistory:
    scoped_appointment(db, membership, appointment_id)
    events = select(AppointmentEvent).where(
        AppointmentEvent.clinic_id == membership.clinic_id, AppointmentEvent.appointment_id == appointment_id,
    )
    has_creation_event = db.scalar(select(
        events.where(AppointmentEvent.event_type == AppointmentEventType.CREATED.value).exists()
    ))
    rows = db.scalars(events.order_by(AppointmentEvent.id).limit(limit).offset(offset))
    return AppointmentHistory(
        has_creation_event=has_creation_event, items=[AppointmentEventRead.model_validate(row) for row in rows],
        limit=limit, offset=offset,
    )


def reschedule_appointment(
    db: Session, membership: ClinicMembership, appointment_id: int, data: AppointmentReschedule,
) -> AppointmentRead:
    with appointment_write(db):
        appointment = scoped_appointment(db, membership, appointment_id, lock=True)
        user_id = None if clinic_wide(membership) else membership.user_id
        if not lock_eligible_doctor(db, appointment.clinic_id, appointment.doctor_profile_id, user_id):
            raise doctor_not_found() if user_id is None else appointment_not_found()
        if appointment.status != AppointmentStatus.SCHEDULED:
            raise AppointmentError(409, "Appointment cannot be rescheduled")
        ends_at = slot_end(data)
        if (data.starts_at, ends_at) == (appointment.starts_at, appointment.ends_at):
            return AppointmentRead.model_validate(appointment)
        now = utc_now()
        if appointment.starts_at <= now:
            raise AppointmentError(409, "Appointment cannot be rescheduled")
        if data.starts_at < now:
            raise AppointmentError(422, "Invalid appointment time")
        previous = appointment.status, appointment.starts_at, appointment.ends_at
        appointment.starts_at, appointment.ends_at = data.starts_at, ends_at
        return save_appointment(db, membership, appointment, AppointmentEventType.RESCHEDULED, previous)


_ALLOWED_TRANSITIONS = {
    AppointmentStatus.CHECKED_IN: {AppointmentStatus.SCHEDULED},
    AppointmentStatus.COMPLETED: {AppointmentStatus.CHECKED_IN},
    AppointmentStatus.CANCELLED: {AppointmentStatus.SCHEDULED, AppointmentStatus.CHECKED_IN},
    AppointmentStatus.NO_SHOW: {AppointmentStatus.SCHEDULED},
}


def within_transition_window(appointment: Appointment, target: AppointmentStatus, now: datetime) -> bool:
    if target == AppointmentStatus.CHECKED_IN:
        return appointment.starts_at <= now < appointment.ends_at
    if target == AppointmentStatus.NO_SHOW:
        return now >= appointment.ends_at
    if target == AppointmentStatus.CANCELLED and appointment.status == AppointmentStatus.SCHEDULED:
        return now < appointment.ends_at
    return True


def transition_appointment(
    db: Session, membership: ClinicMembership, appointment_id: int, target: AppointmentStatus,
) -> AppointmentRead:
    with appointment_write(db):
        appointment = scoped_appointment(db, membership, appointment_id, lock=True)
        wide = clinic_wide(membership)
        if target == AppointmentStatus.COMPLETED or not wide:
            if not lock_eligible_doctor(db, appointment.clinic_id, appointment.doctor_profile_id, membership.user_id):
                if wide:
                    raise AppointmentError(403, "Forbidden")
                raise appointment_not_found()
        if appointment.status == target:
            return AppointmentRead.model_validate(appointment)
        if appointment.status not in _ALLOWED_TRANSITIONS[target] or not within_transition_window(
            appointment, target, utc_now(),
        ):
            raise AppointmentError(409, "Appointment status transition unavailable")
        previous = appointment.status, appointment.starts_at, appointment.ends_at
        appointment.status = target.value
        return save_appointment(db, membership, appointment, AppointmentEventType(target.value), previous)
