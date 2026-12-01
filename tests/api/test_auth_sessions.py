from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.core.security import create_token
from app.models import AuthSession
from app.services.notifier import SessionRevoked
from tests.api.test_identity_api import REGISTER
from tests.fakes.repositories import FakeChatEventSink, FakeUserRepository


async def test_logout_only_revokes_current_login(
    client: AsyncClient,
    users: FakeUserRepository,
    chat_events: FakeChatEventSink,
) -> None:
    first = (await client.post("/api/v1/auth/register", json=REGISTER)).json()
    second = (
        await client.post(
            "/api/v1/auth/login",
            json={
                "email": REGISTER["email"],
                "password": REGISTER["password"],
            },
        )
    ).json()
    headers = {"Authorization": f"Bearer {first['access_token']}"}
    response = await client.post("/api/v1/auth/logout", headers=headers)
    assert response.status_code == 204 and response.content == b""
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            json={
                "refresh_token": first["refresh_token"],
            },
        )
    ).status_code == 401
    assert (
        await client.get(
            "/api/v1/me",
            headers={
                "Authorization": f"Bearer {second['access_token']}",
            },
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            json={
                "refresh_token": second["refresh_token"],
            },
        )
    ).status_code == 200
    assert sum(s.revoked_at is not None for s in users.auth_sessions.values()) == 1
    assert len(chat_events.events) == 1
    assert isinstance(chat_events.events[0], SessionRevoked)


async def test_refresh_preserves_session_and_original_deadline(
    client: AsyncClient,
    users: FakeUserRepository,
    settings: Settings,
) -> None:
    original = (await client.post("/api/v1/auth/register", json=REGISTER)).json()
    session = next(iter(users.auth_sessions.values()))
    session.expires_at = datetime.now(UTC) + timedelta(minutes=2)
    refreshed = (
        await client.post(
            "/api/v1/auth/refresh",
            json={
                "refresh_token": original["refresh_token"],
            },
        )
    ).json()
    for token in refreshed.values():
        if token == "bearer":
            continue
        claims = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        assert claims["sid"] == str(session.id)
        assert claims["exp"] <= session.expires_at.timestamp()
    assert len(users.auth_sessions) == 1


@pytest.mark.parametrize("case", ["legacy", "missing", "owner", "expired", "revoked", "deleted"])
async def test_access_and_refresh_reject_invalid_sessions(
    client: AsyncClient,
    users: FakeUserRepository,
    settings: Settings,
    case: str,
) -> None:
    await client.post("/api/v1/auth/register", json=REGISTER)
    sid = uuid4()
    row = AuthSession(id=sid, user_id=1, expires_at=datetime.now(UTC) + timedelta(days=1))
    if case != "missing":
        users.auth_sessions[sid] = row
    if case == "owner":
        row.user_id = 2
    elif case == "expired":
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    elif case == "revoked":
        row.revoked_at = datetime.now(UTC)
    elif case == "deleted":
        users.items[1].is_deleted = True
    token_sid = None if case == "legacy" else sid
    access = create_token(1, "access", settings, session_id=token_sid)
    refresh = create_token(1, "refresh", settings, session_id=token_sid)
    assert (
        await client.get(
            "/api/v1/me",
            headers={
                "Authorization": f"Bearer {access}",
            },
        )
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            json={
                "refresh_token": refresh,
            },
        )
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/logout",
            headers={
                "Authorization": f"Bearer {access}",
            },
        )
    ).status_code == 401


async def test_logout_requires_access_token(client: AsyncClient) -> None:
    pair = (await client.post("/api/v1/auth/register", json=REGISTER)).json()
    assert (await client.post("/api/v1/auth/logout")).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/logout",
            headers={
                "Authorization": f"Bearer {pair['refresh_token']}",
            },
        )
    ).status_code == 401
