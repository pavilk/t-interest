from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.models import ReportStatus


class BannedUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    last_name: str | None
    banned_at: datetime


class CreateGroupReport(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None

    @field_validator("reason", "comment")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Символ U+0000 запрещён")
        return value or None


class CreateReport(CreateGroupReport):
    target_user_id: int = Field(ge=1, le=2_147_483_647)


class ResolveReport(BaseModel):
    action: Literal["dismiss", "ban"]


class CreatedReport(BaseModel):
    id: int


class ReportDetails(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    reporter_id: int
    reason: str
    comment: str | None
    status: ReportStatus
    resolved_by: int | None
    resolved_at: datetime | None
    created_at: datetime


class ReportOut(ReportDetails):
    target_user_id: int


class ReportedGroup(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    description: str


class GroupReportOut(ReportDetails):
    target_group_id: int
    target_group: ReportedGroup
