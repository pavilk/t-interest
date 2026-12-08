import asyncio
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.api.connections import CLOSE_UNAUTHORIZED, Connection
from app.core import db
from app.core.config import get_settings
from app.core.deps import ChatUnitFactory
from app.core.errors import ForbiddenError
from app.core.rate_limit import TokenBucketLimiter
from app.main import create_app
from app.models import AuthSession

pytestmark = pytest.mark.postgres


async def test_report_queue_and_ban_revoke_existing_sessions(pg_factory, settings, monkeypatch):
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_factory)
    async with pg_factory.begin() as session:
        await session.execute(text("INSERT INTO offices(id,city,name) VALUES(1,'Test','Test')"))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        def headers(tokens):
            return {"Authorization": "Bearer " + tokens["access_token"]}

        password = "fictional-password-123"

        async def register(name):
            response = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"{name}@example.com",
                    "password": password,
                    "name": name,
                    "office_id": 1,
                },
            )
            assert response.status_code == 201, response.text
            return response.json()

        reporter, target, moderator = [await register(name) for name in ("sender", "target", "mod")]
        async with pg_factory.begin() as session:
            await session.execute(text("UPDATE users SET role='moderator' WHERE id=3"))
            await session.execute(text("UPDATE users SET survey_completed=true WHERE id=2"))

        payload = {"target_user_id": 2, "reason": "Спам", "comment": "  Много сообщений  "}
        invalid = await client.post(
            "/api/v1/reports", headers=headers(reporter), json={**payload, "target_user_id": 1}
        )
        assert (
            invalid.status_code == 422 and invalid.json()["error"]["code"] == "cannot_report_self"
        )
        submitted = await asyncio.gather(
            *(
                client.post("/api/v1/reports", headers=headers(reporter), json=payload)
                for _ in range(2)
            )
        )
        assert sorted(response.status_code for response in submitted) == [201, 409]
        report_id = next(
            response.json()["id"] for response in submitted if response.status_code == 201
        )
        queue_url = "/api/v1/moderation/reports"
        assert (await client.get(queue_url, headers=headers(target))).status_code == 403
        queue = await client.get(queue_url, headers=headers(moderator))
        assert queue.status_code == 200 and queue.json()[0]["comment"] == "Много сообщений"

        resolve_url = f"{queue_url}/{report_id}/resolve"
        dismissed = await client.post(
            resolve_url, headers=headers(moderator), json={"action": "dismiss"}
        )
        assert dismissed.status_code == 200 and dismissed.json()["status"] == "dismissed"
        assert (await client.get("/api/v1/me", headers=headers(target))).status_code == 200
        new_report = await client.post("/api/v1/reports", headers=headers(reporter), json=payload)
        assert new_report.status_code == 201
        resolve_url = f"{queue_url}/{new_report.json()['id']}/resolve"

        app_connections = app.state.connections
        units = ChatUnitFactory(settings, app_connections, TokenBucketLimiter(1, 1))
        identity = await units.authenticate(target["access_token"])
        connection = Connection(AsyncMock(), identity.user_id, 4, identity.session_id)
        app_connections.register(connection, 2)
        try:
            banned = await client.post(
                resolve_url, headers=headers(moderator), json={"action": "ban"}
            )
            assert banned.status_code == 200, banned.text
            assert banned.json()["status"] == "banned" and banned.json()["resolved_by"] == 3
            assert connection.close_code == CLOSE_UNAUTHORIZED
        finally:
            app_connections.unregister(connection)
        replay = await client.post(resolve_url, headers=headers(moderator), json={"action": "ban"})
        assert replay.status_code == 409 and replay.json()["error"]["code"] == "report_not_pending"

        assert (await client.get(queue_url, headers=headers(moderator))).json() == []
        assert (
            await client.get(f"{queue_url}?status=banned", headers=headers(moderator))
        ).json() == [banned.json()]
        for response in (
            await client.get("/api/v1/me", headers=headers(target)),
            await client.post(
                "/api/v1/auth/refresh", json={"refresh_token": target["refresh_token"]}
            ),
            await client.post(
                "/api/v1/auth/login", json={"email": "target@example.com", "password": password}
            ),
        ):
            assert (
                response.status_code == 403 and response.json()["error"]["code"] == "account_banned"
            )
        bad_password = await client.post(
            "/api/v1/auth/login", json={"email": "target@example.com", "password": "wrong-password"}
        )
        assert bad_password.status_code == 401
        with pytest.raises(ForbiddenError, match="Аккаунт заблокирован"):
            await units.authenticate(target["access_token"])

    async with pg_factory() as session:
        target_session = await session.scalar(select(AuthSession).where(AuthSession.user_id == 2))
        assert target_session is not None and target_session.revoked_at is not None
