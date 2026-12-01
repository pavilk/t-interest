from pydantic import BaseModel, Field, SecretStr, field_validator

from app.schemas.auth import ChangePasswordRequest


class DeleteAccountRequest(BaseModel):
    current_password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("current_password")
    @classmethod
    def validate_password_unicode(cls, value: SecretStr) -> SecretStr:
        return ChangePasswordRequest.validate_password_unicode(value)
