"""Explicit session-aware JWTs for test fixture sessions (UUID(int=user_id))."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.config import Settings
from app.core.security import TokenType
from app.core.security import create_token as _create_token
from app.models import AuthSession
from tests.fakes.repositories import FakeUserRepository


def create_token(user_id: int, token_type: TokenType, settings: Settings) -> str:
    return _create_token(user_id, token_type, settings, session_id=UUID(int=user_id))


def create_access_token(
    user_id: int, settings: Settings, users: FakeUserRepository, expires_at: datetime | None = None
) -> str:
    sid = UUID(int=user_id)
    users.auth_sessions.setdefault(
        sid, AuthSession(id=sid, user_id=user_id, expires_at=datetime.now(UTC) + timedelta(days=14))
    )
    return _create_token(user_id, "access", settings, session_id=sid, expires_at=expires_at)
