import base64
import binascii
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePublicKey
from pydantic import BaseModel, Field, ValidationInfo, field_validator


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=100)
    auth: str = Field(max_length=32)

    @field_validator("p256dh", "auth")
    @classmethod
    def valid_key(cls, value: str, info: ValidationInfo) -> str:
        try:
            raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
            if info.field_name == "p256dh":
                if len(raw) != 65 or raw[0] != 4:
                    raise ValueError
                EllipticCurvePublicKey.from_encoded_point(SECP256R1(), raw)
            elif len(raw) != 16:
                raise ValueError
        except ValueError, binascii.Error:
            raise ValueError("Invalid push key") from None
        return value


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    keys: PushKeys
    expiration_time: int | None = Field(
        default=None, alias="expirationTime", ge=0, le=253402300799000
    )


class PushSubscriptionOut(BaseModel):
    id: UUID


class PushConfigOut(BaseModel):
    enabled: bool
    vapid_public_key: str | None
