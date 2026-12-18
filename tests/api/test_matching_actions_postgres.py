import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import db
from app.core.config import Settings, get_settings
from app.main import create_app
from app.models import Chat, Match, MatchStatus, Message, User
from app.repositories.user import SqlUserRepository
from app.services.chat import ChatService
from app.services.identity import IdentityService
from tests.tokens import create_token

pytestmark = pytest.mark.postgres
RECOMMENDATIONS = "/api/v1/recommendations/people"


@pytest.fixture
async def action_client(
    pg_data: async_sessionmaker[AsyncSession], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    async with pg_data.begin() as session:
        for user in await session.scalars(select(User)):
            user.survey_completed = True
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        yield client


def headers(settings: Settings, user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_token(user_id, 'access', settings)}"}


async def test_banned_people_disappear_from_search_and_recommendations(
    action_client, pg_data, settings
):
    auth = headers(settings, 1)
    assert [
        r["user"]["id"] for r in (await action_client.get(RECOMMENDATIONS, headers=auth)).json()
    ] == [2]
    search = "/api/v1/search?q=Второй&type=people"
    assert [r["id"] for r in (await action_client.get(search, headers=auth)).json()["items"]] == [2]
    async with pg_data.begin() as session:
        (await session.get(User, 2)).banned_at = datetime.now(UTC)
    response = await action_client.get(RECOMMENDATIONS, headers=auth)
    assert response.status_code == 200 and response.json() == []
    response = await action_client.get(search, headers=auth)
    assert response.status_code == 200 and response.json()["items"] == []


@pytest.mark.parametrize("action", ["like", "skip"])
@pytest.mark.parametrize("ban_while_waiting", [False, True])
async def test_banned_target_cannot_create_match_even_after_waiting_for_lock(
    action_client, pg_data, settings, monkeypatch, action, ban_while_waiting
):
    reached = asyncio.Event()
    original = SqlUserRepository.get_by_id_for_update

    async def observe_lock(self, user_id, *, no_key_update=False):
        if user_id == 2:
            reached.set()
        return await original(self, user_id, no_key_update=no_key_update)

    monkeypatch.setattr(SqlUserRepository, "get_by_id_for_update", observe_lock)
    async with pg_data.begin() as banning:
        target = await original(SqlUserRepository(banning), 2)
        target.banned_at = datetime.now(UTC)
        await banning.flush()
        if ban_while_waiting:
            task = asyncio.create_task(
                action_client.post(f"/api/v1/matches/2/{action}", headers=headers(settings, 1))
            )
            await asyncio.wait_for(reached.wait(), 3)
            await asyncio.sleep(0.05)
            assert not task.done()
    if not ban_while_waiting:
        task = asyncio.create_task(
            action_client.post(f"/api/v1/matches/2/{action}", headers=headers(settings, 1))
        )
    response = await asyncio.wait_for(task, 5)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "user_not_found"
    async with pg_data() as session:
        assert await session.scalar(select(func.count()).select_from(Match)) == 0
        assert await session.scalar(select(func.count()).select_from(Chat)) == 0


async def test_ban_does_not_hide_existing_chat_history(action_client, pg_data, settings):
    auth = headers(settings, 1)
    created = await action_client.post("/api/v1/matches/2/like", headers=auth)
    assert created.status_code == 200
    cid = created.json()["chat_id"]
    history = f"/api/v1/chats/{cid}/messages"
    before = (await action_client.get(history, headers=auth)).json()
    async with pg_data.begin() as session:
        (await session.get(User, 2)).banned_at = datetime.now(UTC)
    card = await action_client.get(f"/api/v1/chats/{cid}", headers=auth)
    assert card.status_code == 200 and card.json()["peer"]["id"] == 2
    after = await action_client.get(history, headers=auth)
    assert after.status_code == 200 and after.json() == before


@pytest.mark.parametrize("action", ["like", "skip"])
@pytest.mark.parametrize(
    ("target", "status", "code"),
    [
        (2147483647, 404, "user_not_found"),
        (2147483648, 422, "validation_error"),
        (9223372036854775808, 422, "validation_error"),
    ],
)
async def test_target_id_range_returns_domain_or_validation_error(
    action_client: AsyncClient,
    pg_data: async_sessionmaker[AsyncSession],
    settings: Settings,
    action: str,
    target: int,
    status: int,
    code: str,
) -> None:
    response = await action_client.post(
        f"/api/v1/matches/{target}/{action}", headers=headers(settings, 1)
    )
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    async with pg_data() as session:
        assert await session.scalar(select(func.count()).select_from(Match)) == 0


async def test_skip_then_like_persists_pair_and_excludes_both_users(
    action_client: AsyncClient, pg_data: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    first, second = headers(settings, 1), headers(settings, 2)
    response = await action_client.post("/api/v1/matches/2/skip", headers=first)
    assert response.status_code == 204 and response.content == b""
    assert (await action_client.get(RECOMMENDATIONS, headers=first)).json() == []
    assert [
        r["user"]["id"] for r in (await action_client.get(RECOMMENDATIONS, headers=second)).json()
    ] == [1]
    async with pg_data() as session:
        pair = (await session.scalars(select(Match))).one()
        original_id, original_created_at = pair.id, pair.created_at
        assert (pair.a_status, pair.b_status, pair.score) == (
            MatchStatus.DECLINED,
            MatchStatus.PENDING,
            0.0,
        )
    response = await action_client.post("/api/v1/matches/1/like", headers=second)
    assert response.status_code == 200
    chat_id = response.json()["chat_id"]
    assert response.json() == {"matched": True, "chat_id": chat_id}
    histories = []
    for auth in (first, second):
        history = (
            await action_client.get(f"/api/v1/chats/{chat_id}/messages", headers=auth)
        ).json()
        (welcome,) = history["items"]
        assert welcome["kind"] == "system" and welcome["sender"] is None
        assert welcome["client_msg_id"] is None
        assert welcome["text"] == "Вы в одном чате! Поздоровайтесь и расскажите немного о себе"
        card = (await action_client.get(f"/api/v1/chats/{chat_id}", headers=auth)).json()
        assert card["last_message"] == welcome and card["unread_count"] == 0
        histories.append(history)
    assert histories[0] == histories[1]
    for auth, target in [(first, 2), (second, 1)]:
        response = await action_client.post(f"/api/v1/matches/{target}/like", headers=auth)
        assert response.status_code == 200
        response = await action_client.post(f"/api/v1/matches/{target}/skip", headers=auth)
        assert response.status_code == 204
        assert (await action_client.get(RECOMMENDATIONS, headers=auth)).json() == []
    async with pg_data() as session:
        pair = (await session.scalars(select(Match))).one()
        assert (pair.id, pair.created_at) == (original_id, original_created_at)
        assert (pair.a_status, pair.b_status, pair.score) == (
            MatchStatus.DECLINED,
            MatchStatus.ACCEPTED,
            0.15,
        )
        (chat,) = await session.scalars(select(Chat))
        assert (chat.id, chat.direct_key) == (chat_id, "1:2")
        assert await session.scalar(select(func.count()).select_from(Message)) == 1
    sent = await action_client.post(
        f"/api/v1/chats/{chat_id}/messages", json={"text": "Привет"}, headers=first
    )
    assert sent.status_code == 201 and sent.json()["kind"] == "user"
    card = (await action_client.get(f"/api/v1/chats/{chat_id}", headers=second)).json()
    assert card["last_message"] == sent.json() and card["unread_count"] == 1


@pytest.mark.parametrize(
    ("first_actor", "first_action", "second_actor", "second_action"),
    [
        (1, "like", 1, "like"),
        (1, "like", 2, "like"),
        (1, "like", 1, "skip"),
        (1, "like", 2, "skip"),
        (1, "skip", 2, "skip"),
    ],
)
@pytest.mark.parametrize("existing_skip", [False, True])
async def test_concurrent_actions_serialize_one_pair(
    action_client: AsyncClient,
    pg_data: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    first_actor: int,
    first_action: str,
    second_actor: int,
    second_action: str,
    existing_skip: bool,
) -> None:
    if existing_skip:
        response = await action_client.post("/api/v1/matches/2/skip", headers=headers(settings, 1))
        assert response.status_code == 204
    ready = asyncio.Barrier(2)
    original = IdentityService.lock_active_users

    async def start_together(self: IdentityService, user_ids: Sequence[int]) -> None:
        await asyncio.wait_for(ready.wait(), timeout=5)
        await original(self, user_ids)

    monkeypatch.setattr(IdentityService, "lock_active_users", start_together)
    results = await asyncio.wait_for(
        asyncio.gather(
            *[
                action_client.post(
                    f"/api/v1/matches/{3 - actor}/{action}", headers=headers(settings, actor)
                )
                for actor, action in [(first_actor, first_action), (second_actor, second_action)]
            ]
        ),
        timeout=15,
    )
    for response, action in zip(results, [first_action, second_action], strict=True):
        assert response.status_code == (200 if action == "like" else 204), response.text
        if action == "like":
            assert response.json()["matched"] is True
            assert isinstance(response.json()["chat_id"], int)
    async with pg_data() as session:
        pair = (await session.scalars(select(Match))).one()
        assert (pair.user_a_id, pair.user_b_id) == (1, 2)
        if first_action == second_action == "skip":
            assert (pair.a_status, pair.b_status, pair.score) == (
                MatchStatus.DECLINED,
                MatchStatus.DECLINED,
                0.0,
            )
        else:
            assert MatchStatus.ACCEPTED in (pair.a_status, pair.b_status)
            assert pair.score == 0.15
            if second_action == "like":
                assert (pair.a_status, pair.b_status).count(MatchStatus.ACCEPTED) == 1
        liked = "like" in (first_action, second_action)
        # гонка двух like не создаёт второй личный чат
        assert await session.scalar(select(func.count()).select_from(Chat)) == int(liked)
        assert await session.scalar(select(func.count()).select_from(Message)) == int(liked)


@pytest.mark.parametrize("failure", ["integration", "commit"])
@pytest.mark.parametrize("existing_skip", [False, True])
async def test_failed_like_rolls_back_pair_changes(
    action_client: AsyncClient,
    pg_data: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    existing_skip: bool,
) -> None:
    if existing_skip:
        response = await action_client.post("/api/v1/matches/2/skip", headers=headers(settings, 1))
        assert response.status_code == 204

    async def fail_integration(self: ChatService, user_a: int, user_b: int) -> int:
        raise RuntimeError("integration failure")

    async def fail_commit(self: AsyncSession) -> None:
        await self.flush()
        raise RuntimeError("commit failure")

    if failure == "integration":
        monkeypatch.setattr(ChatService, "ensure_direct_chat", fail_integration)
    else:
        monkeypatch.setattr(AsyncSession, "commit", fail_commit)
    response = await action_client.post("/api/v1/matches/2/like", headers=headers(settings, 1))
    assert response.status_code == 500
    async with pg_data() as session:
        pairs = list(await session.scalars(select(Match)))
        if existing_skip:
            (pair,) = pairs
            assert (pair.a_status, pair.b_status, pair.score) == (
                MatchStatus.DECLINED,
                MatchStatus.PENDING,
                0.0,
            )
        else:
            assert pairs == []
        # чат откатывается вместе с парой: одна транзакция
        assert await session.scalar(select(func.count()).select_from(Chat)) == 0
        assert await session.scalar(select(func.count()).select_from(Message)) == 0
