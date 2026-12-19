import base64
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import func, select, update

from app.core.errors import ConflictError, UnauthorizedError
from app.models import AuthSession, ChatMember, Message, PushJob, PushSubscription
from app.repositories.chat import SqlChatRepository
from app.repositories.user import SqlUserRepository
from app.repositories.web_push import SqlPushRepository
from app.schemas.web_push import PushSubscriptionIn

pytestmark = pytest.mark.postgres


def subscription():
    key = (
        generate_private_key(SECP256R1())
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    return PushSubscriptionIn(
        endpoint="https://push.example.com/test",
        keys={
            "p256dh": base64.urlsafe_b64encode(key).decode().rstrip("="),
            "auth": base64.urlsafe_b64encode(b"fictional-secret").decode().rstrip("="),
        },
    )


async def setup_data(session, make_user):
    sender = await make_user("PushSender")
    recipient = await make_user("PushRecipient")
    from app.models import User

    await session.execute(update(User).values(survey_completed=True))
    sid = uuid4()
    session.add(
        AuthSession(id=sid, user_id=recipient, expires_at=datetime.now(UTC) + timedelta(days=1))
    )
    await session.flush()
    chats = SqlChatRepository(session)
    chat_id, _ = await chats.get_or_create_direct(f"{sender}:{recipient}", (sender, recipient))
    return sender, recipient, sid, chat_id


async def test_subscriptions_jobs_and_logout(session, make_user):
    sender, recipient, sid, chat_id = await setup_data(session, make_user)
    repo = SqlPushRepository(session)
    data = subscription()
    sub_id = await repo.subscribe(recipient, sid, data)
    assert await repo.subscribe(recipient, sid, data) == sub_id
    other_sid = uuid4()
    session.add(
        AuthSession(
            id=other_sid, user_id=recipient, expires_at=datetime.now(UTC) + timedelta(days=1)
        )
    )
    await session.flush()
    with pytest.raises(ConflictError):
        await repo.subscribe(recipient, other_sid, data)
    message, _ = await SqlChatRepository(session).add_message(chat_id, sender, "fictional", uuid4())
    await repo.enqueue(message.id, chat_id, sender)
    await repo.enqueue(message.id, chat_id, sender)
    assert await session.scalar(select(func.count()).select_from(PushJob)) == 1
    await session.execute(
        update(PushJob).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    claimed = await repo.claim()
    assert claimed is not None
    await session.commit()
    assert await repo.claim() is None
    assert await repo.delivery(*claimed) is not None
    await session.execute(
        update(ChatMember)
        .where(ChatMember.user_id == recipient)
        .values(last_read_message_id=message.id)
    )
    assert await repo.delivery(*claimed) is None
    await SqlUserRepository(session).revoke_auth_session(sid, datetime.now(UTC))
    assert await session.scalar(select(func.count()).select_from(PushSubscription)) == 0
    assert await session.scalar(select(func.count()).select_from(PushJob)) == 0
    with pytest.raises(UnauthorizedError):
        await repo.subscribe(recipient, sid, data)


async def test_rollback_and_unsubscribe(session, make_user):
    sender, recipient, sid, chat_id = await setup_data(session, make_user)
    repo = SqlPushRepository(session)
    sub_id = await repo.subscribe(recipient, sid, subscription())
    await session.commit()
    message, _ = await SqlChatRepository(session).add_message(chat_id, sender, "fictional", uuid4())
    await repo.enqueue(message.id, chat_id, sender)
    await session.rollback()
    assert await session.scalar(select(func.count()).select_from(PushJob)) == 0
    assert await session.scalar(select(func.count()).select_from(Message)) == 0
    await repo.unsubscribe(uuid4(), sub_id)
    assert await session.get(PushSubscription, sub_id) is not None
    await repo.unsubscribe(sid, sub_id)
    await repo.unsubscribe(sid, sub_id)
    assert await session.scalar(select(func.count()).select_from(PushSubscription)) == 0


async def test_leases_retries_and_expired_subscription(session, make_user):
    sender, recipient, sid, chat_id = await setup_data(session, make_user)
    repo = SqlPushRepository(session)
    await repo.subscribe(recipient, sid, subscription())
    message, _ = await SqlChatRepository(session).add_message(chat_id, sender, "fictional", uuid4())
    await repo.enqueue(message.id, chat_id, sender)
    await session.execute(
        update(PushJob).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    first = await repo.claim()
    assert first is not None
    await session.execute(
        update(PushJob).values(lease_until=datetime.now(UTC) - timedelta(seconds=1))
    )
    second = await repo.claim()
    assert second is not None and second[1] != first[1]
    await repo.finish(*first, expired=True)
    assert await session.scalar(select(func.count()).select_from(PushSubscription)) == 1
    await repo.finish(*second, retry_seconds=0)
    third = await repo.claim()
    assert third is not None
    await repo.finish(*third, expired=True)
    assert await session.scalar(select(func.count()).select_from(PushSubscription)) == 0
    assert await session.scalar(select(func.count()).select_from(PushJob)) == 0


async def test_unsubscribe_waits_for_enqueue_selection(session, make_user, session_factory):
    import asyncio
    from unittest.mock import patch

    from sqlalchemy.sql.dml import Insert

    sender, recipient, sid, chat_id = await setup_data(session, make_user)
    sub_id = await SqlPushRepository(session).subscribe(recipient, sid, subscription())
    message, _ = await SqlChatRepository(session).add_message(chat_id, sender, "fictional", uuid4())
    await session.commit()
    selected = asyncio.Event()
    proceed = asyncio.Event()
    original_execute = session.execute

    async def execute(statement, *args, **kwargs):
        if isinstance(statement, Insert) and statement.table.name == "push_jobs":
            selected.set()
            await proceed.wait()
        return await original_execute(statement, *args, **kwargs)

    async def enqueue():
        with patch.object(session, "execute", side_effect=execute):
            await SqlPushRepository(session).enqueue(message.id, chat_id, sender)
        await session.commit()

    async with session_factory() as other:
        await other.connection()

        async def unsubscribe():
            await SqlPushRepository(other).unsubscribe(sid, sub_id)
            await other.commit()

        enqueue_task = asyncio.create_task(enqueue())
        await asyncio.wait_for(selected.wait(), 5)
        delete_task = asyncio.create_task(unsubscribe())
        try:
            done, _ = await asyncio.wait({delete_task}, timeout=0.5)
            assert not done
        finally:
            proceed.set()
            await asyncio.gather(enqueue_task, delete_task)
    assert await session.scalar(select(func.count()).select_from(PushJob)) == 0


@pytest.mark.parametrize("reason", ["membership", "session", "account", "expiry"])
async def test_delivery_checks_current_access(session, make_user, reason):
    from sqlalchemy import delete

    from app.models import User

    sender, recipient, sid, chat_id = await setup_data(session, make_user)
    repo = SqlPushRepository(session)
    await repo.subscribe(recipient, sid, subscription())
    message, _ = await SqlChatRepository(session).add_message(chat_id, sender, "fictional", uuid4())
    await repo.enqueue(message.id, chat_id, sender)
    await session.execute(
        update(PushJob).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    claimed = await repo.claim()
    assert claimed is not None
    if reason == "membership":
        await session.execute(delete(ChatMember).where(ChatMember.user_id == recipient))
    elif reason == "session":
        await session.execute(
            update(AuthSession).where(AuthSession.id == sid).values(revoked_at=datetime.now(UTC))
        )
    elif reason == "account":
        await session.execute(update(User).where(User.id == recipient).values(is_deleted=True))
    else:
        await session.execute(
            update(PushJob).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert await repo.delivery(*claimed) is None


async def test_rest_ws_factory_and_worker_end_to_end(
    session, make_user, session_factory, settings, monkeypatch
):
    from collections import Counter
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from httpx import ASGITransport, AsyncClient

    from app.core import db
    from app.core.config import get_settings
    from app.core.deps import ChatUnitFactory
    from app.core.rate_limit import TokenBucketLimiter
    from app.core.security import create_token
    from app.core.web_push_worker import deliver_one
    from app.main import create_app
    from app.services.web_push_delivery import DeliveryResult

    sender, recipient, sid, chat_id = await setup_data(session, make_user)
    sender_sid = uuid4()
    session.add(
        AuthSession(id=sender_sid, user_id=sender, expires_at=datetime.now(UTC) + timedelta(days=1))
    )
    await session.commit()
    settings.web_push_enabled = True
    settings.web_push_allowed_hosts = "push.example.com"
    monkeypatch.setattr(db, "get_session_factory", lambda: session_factory)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    recipient_auth = {
        "Authorization": "Bearer " + create_token(recipient, "access", settings, session_id=sid)
    }
    sender_auth = {
        "Authorization": "Bearer " + create_token(sender, "access", settings, session_id=sender_sid)
    }
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        subscribed = await client.post(
            "/api/v1/me/push/subscriptions",
            json=subscription().model_dump(by_alias=True),
            headers=recipient_auth,
        )
        assert subscribed.status_code == 200
        key = str(uuid4())
        sent = await client.post(
            f"/api/v1/chats/{chat_id}/messages",
            json={"text": "fictional", "client_msg_id": key},
            headers=sender_auth,
        )
        assert sent.status_code == 201
        units = ChatUnitFactory(settings, None, TokenBucketLimiter(5, 10))
        async with units.chat_service() as service:
            repeated = await service.send_message(sender, chat_id, "fictional", UUID(key))
        assert repeated.id == sent.json()["id"]
        assert await session.scalar(select(func.count()).select_from(PushJob)) == 1
        await session.execute(
            update(PushJob).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
        transport = SimpleNamespace(send=AsyncMock(return_value=DeliveryResult(201)))
        assert await deliver_one(transport, Counter())
        transport.send.assert_awaited_once()
        job = await session.scalar(select(PushJob))
        assert job.completed_at is not None
        assert not await deliver_one(transport, Counter())
        assert (await client.post("/api/v1/auth/logout", headers=recipient_auth)).status_code == 204
        assert await session.scalar(select(func.count()).select_from(PushSubscription)) == 0


async def test_account_delete_and_logout_have_consistent_locks(
    session, make_user, session_factory, monkeypatch
):
    import asyncio

    from app.repositories.account import SqlAccountRepository
    from app.schemas.account import DeleteAccountRequest
    from app.services.account import AccountService
    from tests.fakes.repositories import FakeChatEventSink

    _, recipient, sid, _ = await setup_data(session, make_user)
    await SqlPushRepository(session).subscribe(recipient, sid, subscription())
    await session.commit()
    logout_locked = asyncio.Event()
    deletion_revoking = asyncio.Event()
    monkeypatch.setattr("app.services.account.verify_password", lambda *args: True)

    async def logout():
        async with session_factory.begin() as other:
            users = SqlUserRepository(other)
            await users.get_auth_session_for_update(sid)
            logout_locked.set()
            await deletion_revoking.wait()
            await users.revoke_auth_session(sid, datetime.now(UTC))

    async def delete_account():
        await logout_locked.wait()
        async with session_factory.begin() as other:
            users = SqlUserRepository(other)
            original = users.revoke_all_auth_sessions

            async def revoke(user_id, now):
                deletion_revoking.set()
                await original(user_id, now)

            monkeypatch.setattr(users, "revoke_all_auth_sessions", revoke)
            service = AccountService(users, SqlAccountRepository(other), FakeChatEventSink())
            await service.delete_account(
                recipient, DeleteAccountRequest(current_password="fictional-password")
            )

    async with asyncio.timeout(10):
        await asyncio.gather(logout(), delete_account())
    assert await session.scalar(select(func.count()).select_from(PushSubscription)) == 0
