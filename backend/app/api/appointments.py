from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.permissions import Permission
from app.db.models import AppointmentStatus, ClinicMembership
from app.db.session import get_db
from app.schemas.errors import ErrorRead
from app.schemas.appointment import (
    AppointmentCreate, AppointmentHistory, AppointmentList, AppointmentRead, AppointmentReschedule,
    AppointmentStatusCommand, AppointmentTimestamp, DoctorProfileRead, SchedulableDoctor,
)
from app.services.appointment import (
    AppointmentError, activate_doctor_profile, create_appointment, list_appointments, list_schedulable_doctors,
    read_appointment, read_appointment_history, reschedule_appointment, transition_appointment,
)


class SchedulingRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": "Invalid scheduling request"})
            except AppointmentError as error:
                return JSONResponse(status_code=error.status_code, content={"detail": error.detail})
            except HTTPException:
                raise
            except Exception:
                return JSONResponse(status_code=500, content={"detail": "Scheduling operation failed"})

        return handler


router = APIRouter(prefix="/clinics/{clinic_id}", tags=["Scheduling"], route_class=SchedulingRoute,
                   responses={422: {"model": ErrorRead}})
ReadContext = Annotated[ClinicMembership, Depends(require_permission(Permission.APPOINTMENTS_READ))]
WriteContext = Annotated[ClinicMembership, Depends(require_permission(Permission.APPOINTMENTS_MANAGE))]
ProfileAdmin = Annotated[ClinicMembership, Depends(require_permission(Permission.CLINIC_MANAGE_MEMBERS))]
Database = Annotated[Session, Depends(get_db)]
FilterID = Annotated[int | None, Query(gt=0, le=2147483647)]


@router.post("/appointments", response_model=AppointmentRead, status_code=201)
def post_appointment(data: AppointmentCreate, membership: WriteContext, db: Database):
    return create_appointment(db, membership, data)


@router.get("/appointments", response_model=AppointmentList)
def get_appointments(
    membership: ReadContext,
    db: Database,
    start: Annotated[AppointmentTimestamp, Query(alias="from")],
    end: Annotated[AppointmentTimestamp, Query(alias="to")],
    doctor_profile_id: FilterID = None,
    patient_id: FilterID = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    return list_appointments(db, membership, start, end, doctor_profile_id, patient_id, limit, offset)


@router.put("/doctor-profiles/{user_id}", response_model=DoctorProfileRead)
def provision_doctor_profile(
    user_id: Annotated[int, Path(gt=0, le=2147483647)], membership: ProfileAdmin, db: Database,
):
    return activate_doctor_profile(db, membership, user_id)


@router.get("/doctor-profiles", response_model=list[SchedulableDoctor])
def discover_doctor_profiles(membership: ReadContext, db: Database):
    return list_schedulable_doctors(db, membership)



AppointmentID = Annotated[int, Path(gt=0, le=2147483647)]


@router.get("/appointments/{appointment_id}", response_model=AppointmentRead)
def get_appointment(appointment_id: AppointmentID, membership: ReadContext, db: Database):
    return read_appointment(db, membership, appointment_id)


@router.get("/appointments/{appointment_id}/history", response_model=AppointmentHistory)
def get_appointment_history(
    appointment_id: AppointmentID, membership: ReadContext, db: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    return read_appointment_history(db, membership, appointment_id, limit, offset)


@router.post("/appointments/{appointment_id}/reschedule", response_model=AppointmentRead)
def post_reschedule(
    appointment_id: AppointmentID, data: AppointmentReschedule, membership: WriteContext, db: Database,
):
    return reschedule_appointment(db, membership, appointment_id, data)


@router.post("/appointments/{appointment_id}/cancel", response_model=AppointmentRead)
def post_cancel(
    appointment_id: AppointmentID, membership: WriteContext, db: Database,
    command: AppointmentStatusCommand | None = None,
):
    return transition_appointment(db, membership, appointment_id, AppointmentStatus.CANCELLED)


@router.post("/appointments/{appointment_id}/check-in", response_model=AppointmentRead)
def post_check_in(
    appointment_id: AppointmentID, membership: WriteContext, db: Database,
    command: AppointmentStatusCommand | None = None,
):
    return transition_appointment(db, membership, appointment_id, AppointmentStatus.CHECKED_IN)


@router.post("/appointments/{appointment_id}/complete", response_model=AppointmentRead)
def post_complete(
    appointment_id: AppointmentID, membership: WriteContext, db: Database,
    command: AppointmentStatusCommand | None = None,
):
    return transition_appointment(db, membership, appointment_id, AppointmentStatus.COMPLETED)


@router.post("/appointments/{appointment_id}/no-show", response_model=AppointmentRead)
def post_no_show(
    appointment_id: AppointmentID, membership: WriteContext, db: Database,
    command: AppointmentStatusCommand | None = None,
):
    return transition_appointment(db, membership, appointment_id, AppointmentStatus.NO_SHOW)
