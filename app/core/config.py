import base64
import time
from functools import lru_cache

from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, derive_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid, VapidException  # type: ignore[import-untyped]
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки из переменных окружения и .env. Секреты только здесь, не в коде."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = "postgresql+asyncpg://tinterest:tinterest@localhost:5432/tinterest"
    jwt_secret: str = Field(repr=False)
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30
    refresh_token_ttl_days: int = 14
    allowed_email_domains: str = "example.com"

    # чат и WebSocket
    ws_auth_timeout_seconds: float = 5
    ws_idle_timeout_seconds: float = 60
    ws_send_timeout_seconds: float = Field(default=5, gt=0, allow_inf_nan=False)
    ws_close_timeout_seconds: float = Field(default=1, gt=0, allow_inf_nan=False)
    ws_max_connections_per_user: int = 5
    ws_send_queue_size: int = 100
    chat_rate_per_second: float = 5
    chat_rate_burst: int = 10

    web_push_enabled: bool = False
    web_push_public_key: str = ""
    web_push_private_key: str = Field(default="", repr=False)
    web_push_subject: str = ""
    web_push_allowed_hosts: str = ""

    @property
    def web_push_hosts(self) -> frozenset[str]:
        return frozenset(
            h.strip().lower() for h in self.web_push_allowed_hosts.split(",") if h.strip()
        )

    @model_validator(mode="after")
    def require_push_configuration(self) -> Settings:
        if self.web_push_enabled and not all(
            (
                self.web_push_public_key,
                self.web_push_private_key,
                self.web_push_subject,
                self.web_push_hosts,
            )
        ):
            raise ValueError("Web Push requires VAPID keys, subject and allowed hosts")
        if self.web_push_enabled:
            try:
                private = base64.b64decode(
                    self.web_push_private_key + "=" * (-len(self.web_push_private_key) % 4),
                    altchars=b"-_",
                    validate=True,
                )
                public = base64.b64decode(
                    self.web_push_public_key + "=" * (-len(self.web_push_public_key) % 4),
                    altchars=b"-_",
                    validate=True,
                )
                if len(private) != 32:
                    raise ValueError
                expected = (
                    derive_private_key(int.from_bytes(private, "big"), SECP256R1())
                    .public_key()
                    .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
                )
                if public != expected:
                    raise ValueError
                Vapid.from_string(self.web_push_private_key).sign(
                    {
                        "aud": "https://push.invalid",
                        "sub": self.web_push_subject,
                        "exp": int(time.time()) + 3600,
                    }
                )
            except ValueError, OverflowError, VapidException:
                raise ValueError("Invalid Web Push VAPID configuration") from None
        return self

    @property
    def allowed_domains(self) -> frozenset[str]:
        return frozenset(
            d.strip().lower() for d in self.allowed_email_domains.split(",") if d.strip()
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # jwt_secret приходит из окружения


class CorsSettings(BaseSettings):
    """Отдельно от Settings: читается при создании приложения, где JWT_SECRET ещё не нужен."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # origin'ы веба через запятую (например http://localhost:5173); пусто — CORS выключен
    cors_origins: str = ""

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]
