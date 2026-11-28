from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.permissions import Permission
from app.db.models import ClinicMembership, MembershipRoleValue
from app.db.session import get_db
from app.schemas.errors import ErrorRead
from app.schemas.billing import BillingPage, BillingSummary, ChargeCreate, ChargeRead, PaymentCreate, PaymentRead, ReversalRead
from app.services.billing import (
    BillingError, billing_summary, cancel_charge, create_charge, get_charge, list_charges,
    list_payments, record_payment, reverse_payment,
)


class BillingRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": "Invalid billing request"})
            except BillingError as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail})
            except HTTPException as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail},
                                        headers=error.headers)
            except Exception:
                response = JSONResponse(status_code=500, content={"detail": "Billing operation failed"})
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(prefix="/clinics/{clinic_id}", tags=["Billing"], route_class=BillingRoute,
                   responses={422: {"model": ErrorRead}})
ReadContext = Annotated[ClinicMembership, Depends(require_permission(Permission.PAYMENTS_READ))]
WriteContext = Annotated[ClinicMembership, Depends(require_permission(Permission.PAYMENTS_MANAGE))]
CancelContext = Annotated[ClinicMembership, Depends(require_permission(Permission.CHARGES_CANCEL))]
ReverseContext = Annotated[ClinicMembership, Depends(require_permission(Permission.PAYMENTS_REVERSE))]
Database = Annotated[Session, Depends(get_db)]
PathID = Annotated[int, Path(gt=0, le=2147483647)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10000)]
IdempotencyKey = Annotated[str, Header(
    alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._~:-]+$",
)]
ReportDate = Annotated[str, Query(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


def parse_report_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise BillingError(422, "Invalid billing date range") from None


def clinic_report_context(membership: ReadContext) -> ClinicMembership:
    if not any(role.role == MembershipRoleValue.OWNER for role in membership.roles):
        raise HTTPException(status_code=403, detail="Forbidden")
    return membership


ClinicReportContext = Annotated[ClinicMembership, Depends(clinic_report_context)]


@router.post("/patients/{patient_id}/charges", response_model=ChargeRead, status_code=201)
def post_charge(patient_id: PathID, data: ChargeCreate, key: IdempotencyKey, membership: WriteContext, db: Database):
    return create_charge(db, membership.clinic_id, membership.user_id, patient_id, key, data)


@router.get("/patients/{patient_id}/charges", response_model=BillingPage[ChargeRead])
def patient_charges(patient_id: PathID, membership: ReadContext, db: Database, limit: Limit = 20, offset: Offset = 0):
    return list_charges(db, membership.clinic_id, patient_id, limit, offset)


@router.get("/charges/{charge_id}", response_model=ChargeRead)
def charge_detail(charge_id: PathID, membership: ReadContext, db: Database):
    return get_charge(db, membership.clinic_id, charge_id)


@router.post("/charges/{charge_id}/payments", response_model=PaymentRead, status_code=201)
def post_payment(charge_id: PathID, data: PaymentCreate, key: IdempotencyKey, membership: WriteContext, db: Database):
    return record_payment(db, membership.clinic_id, membership.user_id, charge_id, key, data)


@router.get("/charges/{charge_id}/payments", response_model=BillingPage[PaymentRead])
def charge_payments(charge_id: PathID, membership: ReadContext, db: Database, limit: Limit = 20, offset: Offset = 0):
    return list_payments(db, membership.clinic_id, charge_id, limit, offset)


@router.post("/charges/{charge_id}/cancel", response_model=ChargeRead)
def post_cancel(charge_id: PathID, membership: CancelContext, db: Database):
    return cancel_charge(db, membership.clinic_id, membership.user_id, charge_id)


@router.post("/payments/{payment_id}/reverse", response_model=ReversalRead, status_code=201)
def post_reversal(payment_id: PathID, membership: ReverseContext, db: Database):
    return reverse_payment(db, membership.clinic_id, membership.user_id, payment_id)


@router.get("/patients/{patient_id}/billing-summary", response_model=BillingSummary)
def patient_summary(patient_id: PathID, from_date: ReportDate, to_date: ReportDate, membership: ReadContext, db: Database):
    return billing_summary(db, membership.clinic_id, parse_report_date(from_date), parse_report_date(to_date), patient_id)


@router.get("/billing/summary", response_model=BillingSummary)
def clinic_summary(from_date: ReportDate, to_date: ReportDate, membership: ClinicReportContext, db: Database):
    return billing_summary(db, membership.clinic_id, parse_report_date(from_date), parse_report_date(to_date))
