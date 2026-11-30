from datetime import datetime

from pydantic import BaseModel, Field


class AvatarOut(BaseModel):
    id: int
    url: str
    created_at: datetime


class AvatarGallery(BaseModel):
    current_avatar: AvatarOut | None
    previous_avatars: list[AvatarOut]


class SelectAvatarRequest(BaseModel):
    avatar_id: int | None = Field(ge=1)
