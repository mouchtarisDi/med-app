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
from app.schemas.errors import ErrorRead
from app.schemas.medical_visit import (
    MedicalRecordRead, VisitCreate, VisitEventPage, VisitPage, VisitRead, VisitUpdate, VisitVersion,
)
from app.services.medical_visit import (
    VisitError, create_visit, finalize_visit, get_visit, list_visit_history, list_visits, read_medical_record, update_visit,
)


class ClinicalRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": "Invalid clinical request"})
            except VisitError as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail})
            except HTTPException as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail},
                                        headers=error.headers)
            except Exception:
                response = JSONResponse(status_code=500, content={"detail": "Clinical operation failed"})
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(prefix="/clinics/{clinic_id}/patients/{patient_id}", tags=["Clinical"], route_class=ClinicalRoute,
                   responses={422: {"model": ErrorRead}})
ReadContext = Annotated[ClinicMembership, Depends(require_permission(Permission.MEDICAL_RECORDS_READ))]
WriteContext = Annotated[ClinicMembership, Depends(require_permission(Permission.MEDICAL_RECORDS_WRITE))]
Database = Annotated[Session, Depends(get_db)]
PathID = Annotated[int, Path(gt=0, le=2147483647)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10000)]


@router.post("/visits", response_model=VisitRead, status_code=201)
def post_visit(patient_id: PathID, data: VisitCreate, membership: WriteContext, db: Database):
    return create_visit(db, membership, patient_id, data)


@router.get("/visits", response_model=VisitPage)
def get_visits(patient_id: PathID, membership: ReadContext, db: Database, limit: Limit = 20, offset: Offset = 0):
    return list_visits(db, membership.clinic_id, patient_id, limit, offset)


@router.get("/visits/{visit_id}", response_model=VisitRead)
def read_visit(patient_id: PathID, visit_id: PathID, membership: ReadContext, db: Database):
    return VisitRead.model_validate(get_visit(db, membership.clinic_id, patient_id, visit_id))


@router.patch("/visits/{visit_id}", response_model=VisitRead)
def patch_visit(patient_id: PathID, visit_id: PathID, data: VisitUpdate, membership: WriteContext, db: Database):
    return update_visit(db, membership, patient_id, visit_id, data)


@router.post("/visits/{visit_id}/finalize", response_model=VisitRead)
def post_finalize(patient_id: PathID, visit_id: PathID, data: VisitVersion, membership: WriteContext, db: Database):
    return finalize_visit(db, membership, patient_id, visit_id, data.expected_version)


@router.get("/visits/{visit_id}/history", response_model=VisitEventPage)
def get_history(
    patient_id: PathID, visit_id: PathID, membership: ReadContext, db: Database,
    limit: Limit = 20, offset: Offset = 0,
):
    return list_visit_history(db, membership.clinic_id, patient_id, visit_id, limit, offset)


@router.get("/medical-record", response_model=MedicalRecordRead)
def get_medical_record(patient_id: PathID, membership: ReadContext, db: Database):
    return read_medical_record(db, membership.clinic_id, patient_id)
