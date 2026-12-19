import json
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.api.connections import Connection
from app.core import db
from app.core.config import get_settings
from app.core.security import hash_password, run_password_work
from app.main import create_app
from app.models import Match, MatchStatus, User, UserRole
from tests.tokens import create_token

pytestmark = pytest.mark.postgres
HISTORY = "/api/v1/me/notifications"


@pytest.fixture
async def inbox(pg_data, settings, monkeypatch):
    async with pg_data.begin() as session:
        for user in await session.scalars(select(User)):
            user.survey_completed = True
            if user.id == 2:
                user.role = UserRole.MODERATOR
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings

    def auth(uid):
        return {"Authorization": f"Bearer {create_token(uid, 'access', settings)}"}

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield client, auth(1), auth(2), app.state.connections


async def history(client, headers, **params):
    result = await client.get(HISTORY, headers=headers, params=params)
    assert result.status_code == 200, result.text
    return result.json()


async def test_notification_recipient_isolation(inbox):
    client, first, second, _ = inbox
    assert (await client.get(HISTORY)).status_code == 401
    assert (await client.get(HISTORY, headers=first, params={"cursor": "!"})).status_code == 422
    for limit in [0, 51]:
        assert (
            await client.get(HISTORY, headers=first, params={"limit": limit})
        ).status_code == 422
    await client.post("/api/v1/matches/2/like", headers=first)
    assert (await history(client, first))["items"] == []
    (item,) = (await history(client, second))["items"]
    response = await client.post(f"{HISTORY}/{item['id']}/read", headers=first)
    assert response.status_code == 404
    assert (await history(client, second))["unread_count"] == 1


async def test_notification_event_key_is_unique(pg_data):
    from app.models import NotificationKind
    from app.repositories.notification import SqlNotificationRepository
    from app.services.notifications import NotificationService

    async with pg_data.begin() as session:
        sink = db.get_outbox(session)
        service = NotificationService(SqlNotificationRepository(session), sink)
        assert await service.record(1, NotificationKind.GROUP_CLOSED, "same")
        assert await service.record(1, NotificationKind.GROUP_CLOSED, "same") is None
        assert await service.record(2, NotificationKind.GROUP_CLOSED, "same")
        assert len(sink.events) == 2


async def test_notification_read_is_idempotent(inbox):
    client, first, second, manager = inbox
    tabs = [Connection(AsyncMock(), uid, 8) for uid in (2, 2, 1)]
    for conn in tabs:
        manager.register(conn, 3)
    await client.post("/api/v1/matches/2/like", headers=first)
    (item,) = (await history(client, second))["items"]
    assert item["read_at"] is None
    path = f"{HISTORY}/{item['id']}/read"
    read_times = []
    for _ in range(2):
        assert (await client.post(path, headers=second)).status_code == 204
        page = await history(client, second)
        assert page["unread_count"] == 0
        read_times.append(page["items"][0]["read_at"])
    assert read_times[0] and read_times[0] == read_times[1]
    for conn in tabs:
        frames = []
        while not conn._queue.empty():
            frame = json.loads(conn._queue.get_nowait())
            if frame["type"].startswith("notification_"):
                frames.append(frame)
        assert frames == (
            [
                {"type": "notification_created", "notification_id": item["id"]},
                {"type": "notification_read", "notification_id": item["id"]},
            ]
            if conn.user_id == 2
            else []
        )


async def test_notification_cursor_same_timestamp(inbox, pg_data):
    client, first, second, _ = inbox
    await client.post("/api/v1/matches/2/like", headers=first)
    await client.delete("/api/v1/matches/2?expected_version=0", headers=first)
    async with pg_data.begin() as session:
        await session.execute(text("UPDATE notifications SET created_at=now()"))
    page = await history(client, second, limit=1)
    assert page["unread_count"] == 2 and page["next_cursor"]
    following = await history(client, second, cursor=page["next_cursor"], limit=1)
    assert following["next_cursor"] is None and following["unread_count"] == 2
    assert UUID(page["items"][0]["id"]) > UUID(following["items"][0]["id"])


async def test_like_retry_notifies_peer_once(inbox, pg_data):
    client, first, second, _ = inbox
    for _ in range(2):
        response = await client.post("/api/v1/matches/2/like", headers=first)
        assert response.status_code == 200
    (item,) = (await history(client, second))["items"]
    assert item["kind"] == "chat_created" and "Первый" in item["body"]
    assert item["target"] == f"/chats?chat_id={response.json()['chat_id']}"
    async with pg_data.begin() as session:
        (await session.get(User, 1)).is_deleted = True
    assert "Первый" not in (await history(client, second))["items"][0]["body"]


async def test_no_notification_for_legacy_chat_read(inbox, pg_data):
    client, first, second, _ = inbox
    async with pg_data.begin() as session:
        session.add(Match(user_a_id=1, user_b_id=2, score=0, a_status=MatchStatus.ACCEPTED))
    result = await client.get("/api/v1/matches/2", headers=first)
    assert result.json()["chat_id"]
    assert (await history(client, second))["items"] == []


async def test_remove_notifies_peer_once_per_version(inbox):
    client, first, second, _ = inbox
    await client.post("/api/v1/matches/2/like", headers=first)
    for version in (0, 0, 1):
        response = await client.delete(
            f"/api/v1/matches/2?expected_version={version}", headers=first
        )
        assert response.status_code == 204
    for target, auth in [(2, first), (1, second)]:
        result = await client.post(
            f"/api/v1/matches/{target}/restore?expected_version=1", headers=auth
        )
        assert result.status_code == 200
    await client.delete("/api/v1/matches/2?expected_version=2", headers=first)
    items = (await history(client, second))["items"]
    assert [i["kind"] for i in items] == [
        "relationship_removed",
        "relationship_removed",
        "chat_created",
    ]
    assert all(i["target"] == items[0]["target"] for i in items)


async def approved_group(client, first, second):
    response = await client.post(
        "/api/v1/groups", headers=first, json={"interest_id": 11, "name": "Бег"}
    )
    group_id = response.json()["id"]
    result = await client.post(f"/api/v1/moderation/groups/{group_id}/approve", headers=second)
    assert result.status_code == 200
    return f"/api/v1/groups/{group_id}"


async def test_group_approval_notifies_owner(inbox):
    client, first, second, _ = inbox
    group = await approved_group(client, first, second)
    (item,) = (await history(client, first))["items"]
    assert item["kind"] == "chat_created" and "Бег" in item["body"]
    assert item["target"].startswith("/chats?chat_id=")
    assert (await client.post(group + "/join", headers=second)).status_code == 200
    assert (await history(client, second))["items"] == []


async def test_close_notifies_members_before_hiding_chat(inbox):
    client, first, second, _ = inbox
    group = await approved_group(client, first, second)
    for _ in range(2):
        assert (await client.post(group + "/close", headers=second)).status_code == 204
    closed, created = (await history(client, first))["items"]
    assert closed["kind"] == "group_closed" and "Бег" in closed["body"]
    for item in (closed, created):
        assert item["target"] == f"/notifications?id={item['id']}"
    assert (await history(client, second))["items"] == []


async def test_ban_records_target_notification(inbox, pg_data):
    client, first, second, _ = inbox
    password = "fictional-password-123"
    async with pg_data.begin() as session:
        target = await session.get(User, 1)
        target.password_hash = await run_password_work(hash_password, password)
    result = await client.post(
        "/api/v1/reports", headers=second, json={"target_user_id": 1, "reason": "Спам"}
    )
    path = f"/api/v1/moderation/reports/{result.json()['id']}/resolve"
    assert (await client.post(path, headers=second, json={"action": "ban"})).status_code == 200
    assert (await client.get(HISTORY, headers=first)).status_code == 403
    async with pg_data() as session:
        result = await session.execute(text("SELECT user_id,kind FROM notifications"))
        assert result.all() == [(1, "account_banned")]

    unban = await client.post("/api/v1/moderation/users/1/unban", headers=second)
    assert unban.status_code == 204
    assert (await client.get(HISTORY, headers=first)).status_code == 401
    login = await client.post(
        "/api/v1/auth/login", json={"email": "first@example.com", "password": password}
    )
    assert login.status_code == 200
    fresh = {"Authorization": f"Bearer {login.json()['access_token']}"}
    (item,) = (await history(client, fresh))["items"]
    assert item["kind"] == "account_banned"
    assert item["target"] == f"/notifications?id={item['id']}"
    detail = await client.get(f"{HISTORY}/{item['id']}", headers=fresh)
    assert detail.json() == item


async def test_failed_commit_rolls_back_notifications_and_ws(inbox, pg_data, monkeypatch):
    client, first, _, manager = inbox
    conn = Connection(AsyncMock(), 2, 4)
    manager.register(conn, 1)

    async def fail(self):
        await self.flush()
        raise RuntimeError("commit failed")

    monkeypatch.setattr(AsyncSession, "commit", fail)
    assert (await client.post("/api/v1/matches/2/like", headers=first)).status_code == 500
    assert conn._queue.empty()
    async with pg_data() as session:
        assert await session.scalar(text("SELECT count(*) FROM notifications")) == 0


async def test_migration_protects_notification_history(pg_data):
    async with pg_data.begin() as session:
        connection = await session.connection()

        def verify(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "multigroup_01")
            command.upgrade(config, "head")
            sync_connection.execute(
                text(
                    "INSERT INTO notifications(id,user_id,kind,event_key) "
                    "VALUES (gen_random_uuid(),1,'account_banned','ban:1:example')"
                )
            )
            with pytest.raises(RuntimeError, match="notification history"):
                command.downgrade(config, "multigroup_01")
            assert sync_connection.scalar(text("SELECT count(*) FROM notifications")) == 1

        await connection.run_sync(verify)


async def test_notification_link_opens_older_item_for_recipient_only(inbox, pg_data):
    from app.models import Notification, NotificationKind

    client, first, second, _ = inbox
    async with pg_data.begin() as session:
        session.add_all(
            Notification(
                user_id=2,
                id=UUID(int=i),
                kind=NotificationKind.GROUP_CLOSED,
                event_key=f"group:{i}:closed:1",
            )
            for i in range(1, 22)
        )
    page = await history(client, second)
    target_id = str(UUID(int=1))
    assert len(page["items"]) == 20
    assert target_id not in {item["id"] for item in page["items"]}
    detail = f"{HISTORY}/{target_id}"
    assert (await client.get(detail, headers=first)).status_code == 404
    response = await client.get(detail, headers=second)
    assert response.status_code == 200
    older = await history(client, second, cursor=page["next_cursor"])
    assert older["items"] == [response.json()]
    assert response.json()["target"] == f"/notifications?id={target_id}"


async def test_real_ban_replaces_pending_chat_push_with_terminal_job(inbox, pg_data, settings):
    from app.models import Notification, NotificationKind, PushJob, PushSubscription

    client, first, second, _ = inbox
    settings.web_push_enabled = True
    async with pg_data.begin() as session:
        channel = PushSubscription(
            user_id=1,
            session_id=UUID(int=1),
            endpoint="https://push.example.com/history",
            p256dh="fixture",
            auth="fixture",
            events_enabled=True,
        )
        session.add(channel)
    assert (await client.post("/api/v1/matches/1/like", headers=second)).status_code == 200
    async with pg_data() as session:
        previous = (await session.scalars(select(PushJob))).one()
        created = await session.get(Notification, previous.notification_id)
        assert created.kind == NotificationKind.CHAT_CREATED and created.user_id == 1
    result = await client.post(
        "/api/v1/reports", headers=second, json={"target_user_id": 1, "reason": "Спам"}
    )
    path = f"/api/v1/moderation/reports/{result.json()['id']}/resolve"
    assert (await client.post(path, headers=second, json={"action": "ban"})).status_code == 200
    assert (await client.get(HISTORY, headers=first)).status_code == 403
    async with pg_data() as session:
        terminal = (await session.scalars(select(PushJob))).one()
        assert terminal.id != previous.id
        assert terminal.subscription_id == channel.id
        subscription = await session.get(PushSubscription, channel.id)
        assert terminal.notification_id == subscription.terminal_notification_id
        ban = await session.get(Notification, terminal.notification_id)
        assert ban.kind == NotificationKind.ACCOUNT_BANNED and ban.user_id == 1
