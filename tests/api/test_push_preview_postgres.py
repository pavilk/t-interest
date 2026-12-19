from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from app.core import db
from app.core.config import get_settings
from app.core.security import create_token
from app.core.web_push_worker import deliver_one
from app.main import create_app
from app.models import (
    AuthSession,
    ChatMember,
    Group,
    GroupMember,
    GroupStatus,
    PushJob,
    PushSubscription,
    User,
)
from app.repositories.chat import SqlChatRepository
from app.repositories.user import SqlUserRepository
from app.repositories.web_push import SqlPushRepository
from app.services.web_push import WebPushService
from app.services.web_push_delivery import DeliveryResult
from tests.repositories.test_web_push import subscription

pytestmark = pytest.mark.postgres

SUBS = "/api/v1/me/push/subscriptions"
PREVIEW = "/api/v1/push/previews/"
PREFERENCES = dict(messages_enabled=True, events_enabled=True, show_sender=True)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def push(pg_data, settings, monkeypatch):
    settings.web_push_enabled = True
    settings.web_push_allowed_hosts = "push.example.com"
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    sid = UUID(int=2)
    async with pg_data.begin() as s:
        await s.execute(update(User).values(survey_completed=True))
        await s.execute(update(User).where(User.id == 1).values(last_name="Фантазёр"))
        group = Group(name="Забег", interest_id=11, created_by=1, status=GroupStatus.APPROVED)
        s.add(group)
        await s.flush()
        s.add_all([GroupMember(group_id=group.id, user_id=i) for i in [1, 2]])
        chats = SqlChatRepository(s)
        chat_id, _ = await chats.get_or_create_group_chat(group.id)
        await chats.add_members(chat_id, [1, 2])
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        auth = bearer(create_token(2, "access", settings, session_id=sid))
        body = subscription().model_dump(by_alias=True)
        response = await client.post(SUBS, json=body, headers=auth)
        assert response.status_code == 200
        data = response.json()
        pref_url = f"{SUBS}/{data['id']}/preferences"
        assert (await client.patch(pref_url, json=PREFERENCES, headers=auth)).status_code == 204
        async with pg_data.begin() as s:
            message, _ = await SqlChatRepository(s).add_message(
                chat_id, 1, "Личное сообщение", uuid4()
            )
            await SqlPushRepository(s).enqueue(message.id, chat_id, 1)
            job_id = await s.scalar(
                update(PushJob).values(next_attempt_at=datetime.now(UTC)).returning(PushJob.id)
            )
        yield SimpleNamespace(
            client=client,
            auth=auth,
            body=body,
            data=data,
            pref_url=pref_url,
            preview=bearer(data["preview_token"]),
            url=PREVIEW + str(job_id),
            id=job_id,
            chat=chat_id,
            db=pg_data,
            settings=settings,
            sid=sid,
            message_id=message.id,
            transport=SimpleNamespace(send=AsyncMock(return_value=DeliveryResult(201))),
        )


async def test_completed_job_preview_lives_until_ttl_without_resend(push):
    assert await deliver_one(push.transport, Counter())
    assert not await deliver_one(push.transport, Counter())
    response = await push.client.get(push.url, headers=push.preview)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    async with push.db.begin() as s:
        job = await s.get(PushJob, push.id)
        assert job.completed_at and job.lease_token is None
        job.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert (await push.client.get(push.url, headers=push.preview)).status_code == 404
    assert not await deliver_one(push.transport, Counter())
    async with push.db() as s:
        assert await s.get(PushJob, push.id) is None


async def test_preview_credential_cannot_access_other_channel_or_regular_api(push):
    assert (
        await push.client.get("/api/v1/me/push/config", headers=push.preview)
    ).status_code == 401
    assert (await push.client.get(push.url, headers=push.auth)).status_code == 404
    assert (await push.client.get(push.url)).status_code == 401
    body = push.body | {"endpoint": "https://push.example.com/another"}
    data = (await push.client.post(SUBS, json=body, headers=push.auth)).json()
    assert (
        await push.client.get(push.url, headers=bearer(data["preview_token"]))
    ).status_code == 404


async def test_message_preview_uses_sender_and_group_name(push):
    response = await push.client.get(push.url, headers=push.preview)
    assert response.status_code == 200
    assert "Первый Фантазёр" in response.text and "Забег" in response.text
    assert response.json()["generic_title"] == "Tinterest"
    assert response.json()["generic_body"] == "Новое сообщение"
    assert response.json()["target"] == f"/chats?chat_id={push.chat}"
    assert "Личное сообщение" not in response.text
    await push.client.patch(
        push.pref_url, json=PREFERENCES | {"show_sender": False}, headers=push.auth
    )
    response = await push.client.get(push.url, headers=push.preview)
    assert "Первый" not in response.text and "Забег" not in response.text


@pytest.mark.parametrize("reason", ["read", "leave", "closed"])
async def test_preview_after_read_or_leave_is_generic(push, reason):
    async with push.db.begin() as s:
        if reason == "read":
            await s.execute(update(ChatMember).values(last_read_message_id=push.message_id))
        elif reason == "closed":
            await s.execute(update(Group).values(status=GroupStatus.CLOSED))
        else:
            await s.execute(delete(ChatMember).where(ChatMember.user_id == 2))
    response = await push.client.get(push.url, headers=push.preview)
    assert response.status_code == 200
    assert "Первый" not in response.text and "Забег" not in response.text
    assert response.json()["target"] == "/notifications"
    assert await deliver_one(push.transport, Counter())
    push.transport.send.assert_not_awaited()


async def test_payload_has_no_personal_data(push):
    import json

    assert await deliver_one(push.transport, Counter())
    data = json.loads(push.transport.send.call_args.args[4])
    assert set(data) == {"version", "type", "event_id", "channel_id", "expires_at"}
    assert data["version"] == 2 and data["type"] == "new_message"
    assert UUID(data["event_id"]) == push.id and data["channel_id"] == push.data["id"]
    assert datetime.fromisoformat(data["expires_at"]) > datetime.now(UTC)


async def test_push_preferences_are_session_scoped(push):
    other = uuid4()
    async with push.db.begin() as s:
        s.add(AuthSession(id=other, user_id=2, expires_at=datetime.now(UTC) + timedelta(days=1)))
    headers = bearer(create_token(2, "access", push.settings, session_id=other))
    assert (
        await push.client.patch(push.pref_url, json=PREFERENCES, headers=headers)
    ).status_code == 404
    prefs = PREFERENCES | {"messages_enabled": False}
    assert (
        await push.client.patch(push.pref_url, json=prefs, headers=push.auth)
    ).status_code == 204
    data = (await push.client.post(SUBS, json=push.body, headers=push.auth)).json()
    assert data["id"] == push.data["id"] and data["preferences"] == prefs
    assert data["preview_token"] == push.data["preview_token"]
    assert await deliver_one(push.transport, Counter())
    push.transport.send.assert_not_awaited()


async def ban(push):
    from app.models.notification import Notification, NotificationKind

    async with push.db.begin() as s:
        now = datetime.now(UTC)
        await s.execute(update(User).where(User.id == 2).values(banned_at=now))
        event = Notification(user_id=2, kind=NotificationKind.ACCOUNT_BANNED, event_key="ban1")
        s.add(event)
        await s.flush()
        await WebPushService(SqlPushRepository(s), push.settings).prepare_ban(2, event.id)
        await SqlUserRepository(s).revoke_all_auth_sessions(2, now)
    return event.id


async def test_ban_revokes_auth_but_allows_only_terminal_push(push):
    import json

    event = await ban(push)
    assert (await push.client.get("/api/v1/me/push/config", headers=push.auth)).status_code in (
        401,
        403,
    )
    async with push.db() as s:
        job = (await s.scalars(select(PushJob))).one()
        sub = await s.get(PushSubscription, job.subscription_id)
        assert sub.terminal_notification_id == job.notification_id == event
        assert datetime.now(UTC) < sub.terminal_until <= datetime.now(UTC) + timedelta(minutes=5)
        assert sub.preview_digest is None
    assert await deliver_one(push.transport, Counter())
    assert json.loads(push.transport.send.call_args.args[4])["type"] == "account_banned"
    async with push.db() as s:
        assert await s.scalar(select(PushSubscription)) is None


async def test_logout_never_preserves_terminal_delivery(push):
    await ban(push)
    async with push.db.begin() as s:
        await SqlUserRepository(s).revoke_auth_session(push.sid, datetime.now(UTC))
    assert not await deliver_one(push.transport, Counter())


async def test_old_message_preview_is_denied_after_ban(push):
    await ban(push)
    assert (await push.client.get(push.url, headers=push.preview)).status_code == 404


async def test_terminal_channel_expires(push):
    await ban(push)
    async with push.db.begin() as s:
        await s.execute(
            update(PushSubscription).values(terminal_until=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert not await deliver_one(push.transport, Counter())
    async with push.db() as s:
        assert await s.scalar(select(PushSubscription)) is None


async def test_event_delivery_rechecks_read_and_consent(push):
    import json

    from app.models.notification import Notification, NotificationKind

    async with push.db.begin() as s:
        await s.execute(delete(PushJob))
        group_id = await s.scalar(select(Group.id))
        await s.execute(update(Group).values(status=GroupStatus.CLOSED))
        event = Notification(
            user_id=2, kind=NotificationKind.GROUP_CLOSED, event_key="close", group_id=group_id
        )
        s.add(event)
        await s.flush()
        service = WebPushService(SqlPushRepository(s), push.settings)
        await service.enqueue_notification(event.id)
        await service.enqueue_notification(event.id)
        job = (await s.scalars(select(PushJob))).one()
        assert job.notification_id == event.id and job.message_id is None
        url = PREVIEW + str(job.id)
    response = await push.client.get(url, headers=push.preview)
    assert response.json()["target"] == f"/notifications?id={event.id}"
    assert "Забег" in response.text
    assert response.json()["generic_title"] == "Группа закрыта"
    assert response.json()["generic_body"] == "Группа закрыта"
    for enabled in (False, True):
        prefs = PREFERENCES | {"events_enabled": enabled}
        await push.client.patch(push.pref_url, json=prefs, headers=push.auth)
        response = await push.client.get(url, headers=push.preview)
        assert ("Забег" in response.text) == enabled
    assert await deliver_one(push.transport, Counter())
    data = json.loads(push.transport.send.call_args.args[4])
    assert data["type"] == "group_closed" and UUID(data["event_id"]) == job.id
    async with push.db.begin() as s:
        await s.execute(update(Notification).values(read_at=datetime.now(UTC)))
    response = await push.client.get(url, headers=push.preview)
    assert "Забег" not in response.text and response.json()["target"] == "/notifications"


async def test_ban_racing_enqueue_and_logout_never_revives_session(push):
    import asyncio

    locked = asyncio.Event()
    started = asyncio.Event()

    async def logout():
        async with push.db.begin() as s:
            users = SqlUserRepository(s)
            await users.get_auth_session_for_update(push.sid)
            locked.set()
            await started.wait()
            await users.revoke_auth_session(push.sid, datetime.now(UTC))

    async def enqueue():
        await locked.wait()
        async with push.db.begin() as s:
            await SqlPushRepository(s).enqueue(push.message_id, push.chat, 1)
            started.set()

    async def block():
        await locked.wait()
        await ban(push)

    async with asyncio.timeout(15):
        await asyncio.gather(logout(), enqueue(), block())
    assert not await deliver_one(push.transport, Counter())
    async with push.db() as s:
        assert await s.scalar(select(PushSubscription)) is None


async def test_ban_without_consent_removes_subscription(push):
    await push.client.patch(
        push.pref_url, json=PREFERENCES | {"events_enabled": False}, headers=push.auth
    )
    await ban(push)
    async with push.db() as s:
        assert await s.scalar(select(PushSubscription)) is None
        assert await s.scalar(select(PushJob)) is None


async def test_direct_chat_preview_uses_current_name_and_never_message_text(push):
    async with push.db.begin() as s:
        chats = SqlChatRepository(s)
        chat_id, _ = await chats.get_or_create_direct("1:2", (1, 2))
        message, _ = await chats.add_message(chat_id, 1, "Закрытый текст", uuid4())
        await SqlPushRepository(s).enqueue(message.id, chat_id, 1)
        job_id = await s.scalar(select(PushJob.id).where(PushJob.message_id == message.id))
    url = PREVIEW + str(job_id)
    response = await push.client.get(url, headers=push.preview)
    assert response.json()["title"] == "Первый Фантазёр"
    assert response.json()["target"] == f"/chats?chat_id={chat_id}"
    assert "Закрытый текст" not in response.text
    async with push.db.begin() as s:
        await s.execute(update(User).where(User.id == 1).values(is_deleted=True))
    response = await push.client.get(url, headers=push.preview)
    assert response.json()["title"] == "Tinterest" and "Первый" not in response.text


async def test_new_account_cannot_inherit_terminal_channel_or_device_consent(push):
    await ban(push)
    headers = bearer(create_token(1, "access", push.settings, session_id=UUID(int=1)))
    data = (await push.client.post(SUBS, json=push.body, headers=headers)).json()
    assert data["channel_id"] != push.data["channel_id"]
    assert data["preview_token"] != push.data["preview_token"]
    assert data["preferences"] == dict(
        messages_enabled=True, events_enabled=False, show_sender=False
    )
    assert not await deliver_one(push.transport, Counter())
    assert (await push.client.get(push.url, headers=push.preview)).status_code == 404


@pytest.mark.parametrize("removed_again", [None, "first", "second"])
async def test_restored_relationship_suppresses_stale_removal_push(push, removed_again):
    first = bearer(create_token(1, "access", push.settings, session_id=UUID(int=1)))
    client = push.client
    async with push.db.begin() as s:
        await s.execute(delete(PushJob).where(PushJob.id == push.id))
    like = await client.post("/api/v1/matches/1/like", headers=push.auth)
    assert like.status_code == 200
    removed = await client.delete("/api/v1/matches/2?expected_version=0", headers=first)
    assert removed.status_code == 204
    async with push.db() as s:
        job = (await s.scalars(select(PushJob))).one()
        url = PREVIEW + str(job.id)
    initial = await client.get(url, headers=push.preview)
    assert initial.json()["target"] == f"/chats?chat_id={like.json()['chat_id']}"
    assert "Первый" in initial.json()["body"]
    assert "Первый" not in initial.json()["generic_body"]
    for target, headers in [(2, first), (1, push.auth)]:
        response = await client.post(
            f"/api/v1/matches/{target}/restore?expected_version=1", headers=headers
        )
        assert response.status_code == 200
    if removed_again:
        target, headers = (2, first) if removed_again == "first" else (1, push.auth)
        removed = await client.delete(
            f"/api/v1/matches/{target}?expected_version=2", headers=headers
        )
        assert removed.status_code == 204
    await client.patch(push.pref_url, json=PREFERENCES | {"show_sender": False}, headers=push.auth)
    preview = await client.get(url, headers=push.preview)
    assert preview.json()["target"] == "/notifications"
    assert preview.json()["generic_title"] == "Tinterest"
    assert preview.json()["generic_body"] == "Новое уведомление"
    assert "Первый" not in preview.text
    assert await deliver_one(push.transport, Counter())
    push.transport.send.assert_not_awaited()
    if removed_again == "first":
        assert await deliver_one(push.transport, Counter())
        push.transport.send.assert_awaited_once()
    history = (await client.get("/api/v1/me/notifications", headers=push.auth)).json()
    assert any(item["id"] == str(job.notification_id) for item in history["items"])


async def test_declined_restore_keeps_removal_push_current(push):
    first = bearer(create_token(1, "access", push.settings, session_id=UUID(int=1)))
    client = push.client
    async with push.db.begin() as s:
        await s.execute(delete(PushJob).where(PushJob.id == push.id))
    like = await client.post("/api/v1/matches/1/like", headers=push.auth)
    assert like.status_code == 200
    removed = await client.delete("/api/v1/matches/2?expected_version=0", headers=first)
    assert removed.status_code == 204
    offer = await client.post("/api/v1/matches/2/restore?expected_version=1", headers=first)
    assert offer.status_code == 200
    declined = await client.delete(
        "/api/v1/matches/1/restore?expected_version=1", headers=push.auth
    )
    assert declined.json()["state"] == "removed" and declined.json()["version"] == 2
    async with push.db() as s:
        job = (await s.scalars(select(PushJob))).one()
    preview = await client.get(PREVIEW + str(job.id), headers=push.preview)
    assert preview.json()["target"] == f"/chats?chat_id={like.json()['chat_id']}"
    assert await deliver_one(push.transport, Counter())
    push.transport.send.assert_awaited_once()
