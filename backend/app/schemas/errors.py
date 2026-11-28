from typing import Literal

from pydantic import BaseModel


class ErrorRead(BaseModel):
    detail: str


class PatientValidationIssue(BaseModel):
    loc: list[Literal["request"]]
    type: Literal["invalid_patient_request"]
    msg: Literal["Invalid patient request"]


class PatientValidationErrorRead(BaseModel):
    detail: str | list[PatientValidationIssue]
