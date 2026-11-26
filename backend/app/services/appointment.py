from datetime import datetime, timedelta

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db.models import (
    Appointment, ClinicMembership, DoctorProfile, MembershipRole, MembershipRoleValue, Patient, User,
)
from app.schemas.appointment import (
    AppointmentCreate, AppointmentList, AppointmentRead, DoctorProfileRead, SchedulableDoctor,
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


def create_appointment(
    db: Session, membership: ClinicMembership, data: AppointmentCreate,
) -> AppointmentRead:
    try:
        ends_at = data.end_time()
    except OverflowError:
        raise AppointmentError(422, "Invalid appointment time") from None

    clinic_id = membership.clinic_id
    try:
        doctor = eligible_profiles(select(DoctorProfile.id), clinic_id).where(
            DoctorProfile.id == data.doctor_profile_id,
        )
        if not clinic_wide(membership):
            doctor = doctor.where(DoctorProfile.user_id == membership.user_id)
        # Shared locks allow concurrent bookings; updates and deletes of eligibility rows wait.
        if db.scalar(doctor.with_for_update(read=True)) is None:
            raise doctor_not_found()
        if db.scalar(select(Patient.id).where(Patient.clinic_id == clinic_id, Patient.id == data.patient_id)) is None:
            raise AppointmentError(404, "Patient not found or inaccessible")

        appointment = Appointment(
            clinic_id=clinic_id, doctor_profile_id=data.doctor_profile_id, patient_id=data.patient_id,
            starts_at=data.starts_at, ends_at=ends_at,
        )
        db.add(appointment)
        db.flush()
        result = AppointmentRead.model_validate(appointment)
        db.commit()
        return result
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
        assigned = eligible_profiles(select(DoctorProfile.id), clinic_id).where(
            DoctorProfile.user_id == membership.user_id,
        )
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
