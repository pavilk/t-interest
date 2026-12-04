from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.schemas.group import GroupOut
from app.schemas.user import PublicIdentityOut

SearchType = Literal["people", "groups"]


class PeopleSearchOut(BaseModel):
    type: Literal["people"]
    items: list[PublicIdentityOut]


class GroupsSearchOut(BaseModel):
    type: Literal["groups"]
    items: list[GroupOut]


SearchOut = Annotated[PeopleSearchOut | GroupsSearchOut, Field(discriminator="type")]
