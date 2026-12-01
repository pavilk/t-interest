import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core import db
from app.core.config import get_settings
from app.core.db import get_outbox
from app.core.errors import NotFoundError
from app.core.security import hash_password
from app.main import create_app
from app.models import AuthSession, Message, User
from app.repositories.account import SqlAccountRepository
from app.repositories.chat import SqlChatRepository
from app.repositories.office import SqlOfficeRepository
from app.repositories.user import SqlUserRepository
from app.schemas.account import DeleteAccountRequest
from app.schemas.user import UpdateMeRequest
from app.services.account import AccountService
from app.services.identity import IdentityService
from tests.tokens import create_token

pytestmark = pytest.mark.postgres
PASSWORD = "account-test-password"


async def test_logout_then_account_deletion_are_isolated_and_persistent(
    pg_data, settings, monkeypatch
):
    async with pg_data.begin() as session:
        for user in await session.scalars(select(User)):
            user.password_hash = hash_password(PASSWORD)
            user.survey_completed = True
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def login(email="first@example.com"):
            response = await client.post(
                "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
            )
            assert response.status_code == 200
            return response.json()

        first, second = await login(), await login()
        other = await login("second@example.com")

        def headers(tokens):
            return {"Authorization": "Bearer " + tokens["access_token"]}

        matched = await client.post("/api/v1/matches/2/like", headers=headers(second))
        assert matched.status_code == 200
        chat_id = matched.json()["chat_id"]
        sent = await client.post(
            f"/api/v1/chats/{chat_id}/messages",
            headers=headers(second),
            json={"text": "Сохранённое сообщение"},
        )
        assert sent.status_code == 201
        assert (await client.post("/api/v1/auth/logout", headers=headers(first))).status_code == 204
        assert (await client.get("/api/v1/me", headers=headers(first))).status_code == 401
        assert (
            await client.post(
                "/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}
            )
        ).status_code == 401
        assert (await client.get("/api/v1/me", headers=headers(second))).status_code == 200
        failed = await client.request(
            "DELETE",
            "/api/v1/me",
            headers=headers(second),
            json={"current_password": "wrong-password"},
        )
        assert failed.status_code == 401
        assert (await client.get("/api/v1/me", headers=headers(second))).status_code == 200
        deleted = await client.request(
            "DELETE", "/api/v1/me", headers=headers(second), json={"current_password": PASSWORD}
        )
        assert deleted.status_code == 204
        assert (await client.get("/api/v1/me", headers=headers(second))).status_code == 401
        assert (
            await client.post(
                "/api/v1/auth/refresh", json={"refresh_token": second["refresh_token"]}
            )
        ).status_code == 401
        assert (await client.get("/api/v1/users/1", headers=headers(other))).status_code == 404
        assert (
            await client.post(
                "/api/v1/auth/login", json={"email": "first@example.com", "password": PASSWORD}
            )
        ).status_code == 401
        history = await client.get(f"/api/v1/chats/{chat_id}/messages", headers=headers(other))
        message = next(m for m in history.json()["items"] if m["id"] == sent.json()["id"])
        assert message["kind"] == "user"
        assert message["sender"]["name"] == "Удалённый пользователь"
    async with pg_data() as session:
        user = await session.get(User, 1)
        assert user.is_deleted
        assert user.office_id is None
        assert user.about is None
        assert user.email != "first@example.com"
        assert all(
            s.revoked_at is not None
            for s in await session.scalars(select(AuthSession).where(AuthSession.user_id == 1))
        )


async def test_profile_update_waiting_for_deletion_cannot_restore_personal_data(pg_data, settings):
    async with pg_data.begin() as session:
        (await session.get(User, 1)).password_hash = hash_password(PASSWORD)
    updating = asyncio.Event()

    class ObservedUsers(SqlUserRepository):
        async def get_by_id(self, user_id):
            user = await super().get_by_id(user_id)
            updating.set()
            return user

        async def get_by_id_for_update(self, user_id):
            updating.set()
            return await super().get_by_id_for_update(user_id)

    async def update_profile():
        try:
            async with pg_data.begin() as session:
                identity = IdentityService(
                    ObservedUsers(session), SqlOfficeRepository(session), settings
                )
                await identity.update_me(
                    1, UpdateMeRequest(name="Private name", about="Private bio")
                )
        except NotFoundError:
            return "deleted"
        return "updated"

    async with pg_data.begin() as session:
        await AccountService(
            SqlUserRepository(session), SqlAccountRepository(session), get_outbox(session)
        ).delete_account(1, DeleteAccountRequest(current_password=PASSWORD))
        task = asyncio.create_task(update_profile())
        await asyncio.wait_for(updating.wait(), timeout=10)
    assert await asyncio.wait_for(task, timeout=10) == "deleted"
    async with pg_data() as session:
        user = await session.get(User, 1)
        assert user.is_deleted
        assert user.name == "Удалённый пользователь"
        assert user.about is None
        assert user.office_id is None


@pytest.mark.parametrize("action", ["send", "read"])
async def test_account_deletion_during_chat_mutation_returns_domain_error(
    pg_data, settings, monkeypatch, action
):
    async with pg_data.begin() as session:
        for user in await session.scalars(select(User)):
            user.password_hash = hash_password(PASSWORD)
            user.survey_completed = True
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    headers = {"Authorization": "Bearer " + create_token(1, "access", settings)}
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        matched = await client.post("/api/v1/matches/2/like", headers=headers)
        assert matched.status_code == 200
        chat_id = matched.json()["chat_id"]
        history = await client.get(f"/api/v1/chats/{chat_id}/messages", headers=headers)
        message_id = history.json()["items"][0]["id"]
        reached, resume = asyncio.Event(), asyncio.Event()
        method = "lock_chat" if action == "send" else "message_in_chat"
        original = getattr(SqlChatRepository, method)

        async def pause_after_membership_check(self, *args):
            reached.set()
            await resume.wait()
            return await original(self, *args)

        monkeypatch.setattr(SqlChatRepository, method, pause_after_membership_check)
        path, body = (
            ("messages", {"text": "Concurrent fictional message"})
            if action == "send"
            else ("read", {"message_id": message_id})
        )
        pending = asyncio.create_task(
            client.post(f"/api/v1/chats/{chat_id}/{path}", headers=headers, json=body)
        )
        try:
            await asyncio.wait_for(reached.wait(), timeout=10)
            deleted = await client.request(
                "DELETE", "/api/v1/me", headers=headers, json={"current_password": PASSWORD}
            )
            assert deleted.status_code == 204
            resume.set()
            response = await asyncio.wait_for(pending, timeout=10)
            assert response.status_code == 404, response.text
            assert response.json()["error"]["code"] == "chat_not_found"
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
    async with pg_data() as session:
        assert (await session.scalars(select(Message).where(Message.sender_id == 1))).all() == []
