from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models import GroupStatus

PositiveId = Annotated[int, Field(ge=1, le=2_147_483_647)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]*$"),
]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=1000, pattern=r"^[^\x00]*$")
]
Reason = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^[^\x00]*$")
]


class NewInterest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    parent_id: PositiveId


class CreateGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: Description = ""
    interest_id: PositiveId | None = None
    new_interest: NewInterest | None = None

    @model_validator(mode="after")
    def one_interest(self) -> Self:
        if (self.interest_id is None) == (self.new_interest is None):
            raise ValueError("Укажите interest_id или new_interest")
        return self


class RejectGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Reason | None = None


class GroupInterest(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    parent_id: int | None


class GroupOut(BaseModel):
    id: int
    name: str
    description: str
    interest: GroupInterest
    created_by: int
    status: GroupStatus
    reject_reason: str | None
    created_at: datetime
    members_count: int
    is_member: bool


class JoinGroupOut(BaseModel):
    chat_id: int
