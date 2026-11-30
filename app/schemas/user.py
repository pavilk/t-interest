from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models import UserRole
from app.schemas.avatar import AvatarOut
from app.schemas.survey import FreeAnswerOut, InterestOut


class OfficeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    city: str
    name: str


class PublicIdentityOut(BaseModel):
    id: int
    name: str
    about: str | None
    avatar: AvatarOut | None = None
    office: OfficeOut


class PublicProfile(PublicIdentityOut):
    interests: list[InterestOut]
    free_answers: list[FreeAnswerOut]


class MeOut(BaseModel):
    id: int
    email: str
    name: str
    about: str | None
    avatar: AvatarOut | None = None
    office: OfficeOut
    role: UserRole
    survey_completed: bool


class UpdateMeRequest(BaseModel):
    """Все поля необязательные: меняются только переданные."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    about: str | None = Field(default=None, max_length=500)
    office_id: int | None = None

    @field_validator("name", "about")
    @classmethod
    def validate_profile_text(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Символ U+0000 запрещён")
        return value

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Имя не должно быть пустым")
        return value
