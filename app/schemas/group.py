from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models import GroupMemberRole, GroupStatus
from app.schemas.user import PublicIdentityOut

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
    interest_ids: (
        Annotated[
            list[PositiveId],
            Field(min_length=1, max_length=100, description="Первый интерес основной"),
        ]
        | None
    ) = None
    new_interest: NewInterest | None = None

    @model_validator(mode="after")
    def validate_interests(self) -> Self:
        if (
            sum(
                value is not None
                for value in (self.interest_id, self.interest_ids, self.new_interest)
            )
            != 1
        ):
            raise ValueError(
                "Укажите один из вариантов: interest_id, interest_ids или new_interest"
            )
        if self.interest_ids is not None and len(set(self.interest_ids)) != len(self.interest_ids):
            raise ValueError("Интересы не должны повторяться")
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
    interests: list[GroupInterest]
    created_by: int
    status: GroupStatus
    reject_reason: str | None
    created_at: datetime
    members_count: int
    is_member: bool
    my_role: GroupMemberRole | None = None
    chat_id: int | None = None
    avatar_url: str | None = None
    version: int = 0


class GroupChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    description: Description = ""
    interest_ids: Annotated[list[PositiveId], Field(min_length=1, max_length=100)]
    expected_version: Annotated[int, Field(ge=0)] = 0
    remove_avatar: bool = False

    @model_validator(mode="after")
    def unique_interests(self) -> Self:
        if len(set(self.interest_ids)) != len(self.interest_ids):
            raise ValueError("Интересы не должны повторяться")
        return self


class GroupChangeOut(BaseModel):
    id: int
    group_id: int
    author_id: int
    base_version: int
    name: str
    description: str
    interest_ids: list[int]
    avatar_url: str | None
    status: str
    reject_reason: str | None
    created_at: datetime


class GroupMemberOut(BaseModel):
    user: PublicIdentityOut
    role: GroupMemberRole


class JoinGroupOut(BaseModel):
    chat_id: int
