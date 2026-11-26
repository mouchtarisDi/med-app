from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.permissions import Permission
from app.db.models import ClinicMembership
from app.db.session import get_db
from app.schemas.appointment import (
    AppointmentCreate, AppointmentList, AppointmentRead, AppointmentTimestamp, DoctorProfileRead, SchedulableDoctor,
)
from app.services.appointment import (
    AppointmentError, activate_doctor_profile, create_appointment, list_appointments, list_schedulable_doctors,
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


router = APIRouter(prefix="/clinics/{clinic_id}", tags=["Scheduling"], route_class=SchedulingRoute)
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
