from datetime import date, datetime
from decimal import Decimal
from enum import Enum
import re
from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict
from pydantic.json_schema import WithJsonSchema

from app.db.models import ChargeDescription, PaymentMethod
from app.schemas.appointment import AppointmentTimestamp, PositiveID


MONEY_PATTERN = r"^[0-9]{1,10}(?:\.[0-9]{1,2})?$"


def parse_money(value: object) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(MONEY_PATTERN, value):
        raise ValueError("Invalid amount")
    amount = Decimal(value).quantize(Decimal("0.01"))
    if amount <= 0:
        raise ValueError("Invalid amount")
    return amount


MoneyInput = Annotated[
    Decimal, BeforeValidator(parse_money),
    WithJsonSchema({"type": "string", "pattern": MONEY_PATTERN}, mode="validation"),
]


class ChargeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: MoneyInput
    description: ChargeDescription
    charged_at: AppointmentTimestamp
    medical_visit_id: PositiveID | None = None
    appointment_id: PositiveID | None = None


class PaymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: MoneyInput
    payment_method: PaymentMethod
    paid_at: AppointmentTimestamp


class Settlement(str, Enum):
    UNPAID = "UNPAID"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"


class ChargeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    patient_id: int
    medical_visit_id: int | None
    appointment_id: int | None
    amount: Decimal
    currency: str
    description: ChargeDescription
    charged_at: datetime
    created_at: datetime
    created_by_user_id: int
    cancelled_at: datetime | None
    cancelled_by_user_id: int | None
    effective_payments: Decimal
    outstanding_balance: Decimal
    settlement_status: Settlement


class ReversalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    payment_id: int
    reversed_at: datetime
    reversed_by_user_id: int


class PaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    charge_id: int
    amount: Decimal
    payment_method: PaymentMethod
    paid_at: datetime
    created_at: datetime
    recorded_by_user_id: int
    reversal: ReversalRead | None


Item = TypeVar("Item")


class BillingPage(BaseModel, Generic[Item]):
    items: list[Item]
    limit: int
    offset: int


class Collections(BaseModel):
    gross_payments: Decimal
    reversals: Decimal
    net_collections: Decimal


class BillingSummary(Collections):
    from_date: date
    to_date: date
    timezone: str
    currency: str
    charges_issued: Decimal
    current_outstanding: Decimal
    current_unpaid_count: int
    current_partially_paid_count: int
    payment_methods: dict[PaymentMethod, Collections]
