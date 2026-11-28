from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.api.billing import ReportDate, parse_report_date
from app.api.deps import require_permission
from app.core.permissions import Permission
from app.db.models import ClinicMembership
from app.db.session import get_db
from app.schemas.errors import ErrorRead
from app.schemas.dashboard import DashboardRead
from app.services.billing import BillingError
from app.services.dashboard import DashboardError, read_dashboard


class DashboardRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except (RequestValidationError, DashboardError, BillingError):
                response = JSONResponse(status_code=422, content={"detail": "Invalid dashboard request"})
            except HTTPException as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail},
                                        headers=error.headers)
            except Exception:
                response = JSONResponse(status_code=500, content={"detail": "Dashboard operation failed"})
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(prefix="/clinics/{clinic_id}", tags=["Dashboard"], route_class=DashboardRoute,
                   responses={422: {"model": ErrorRead}})


@router.get("/dashboard", response_model=DashboardRead, response_model_exclude_none=True)
def dashboard(
    membership: Annotated[ClinicMembership, Depends(require_permission(Permission.APPOINTMENTS_READ))],
    db: Annotated[Session, Depends(get_db)],
    from_date: ReportDate = None,
    to_date: ReportDate = None,
):
    return read_dashboard(db, membership, parse_report_date(from_date) if from_date is not None else None,
                          parse_report_date(to_date) if to_date is not None else None)
