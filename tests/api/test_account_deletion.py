import json
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.account_deps import get_account_repository
from app.core.config import Settings, get_settings
from app.core.deps import (
    get_avatar_repository,
    get_chat_events,
    get_office_repository,
    get_user_repository,
)
from app.main import create_app
from app.models import Office
from tests.fakes.repositories import (
    FakeAvatarRepository,
    FakeChatEventSink,
    FakeOfficeRepository,
    FakeUserRepository,
)


class FakeAccountRepository:
    def __init__(self) -> None:
        self.cleaned: list[int] = []

    async def lock_groups_for_deletion(self, user_id: int) -> None:
        pass

    async def remove_personal_data(self, user_id: int) -> None:
        self.cleaned.append(user_id)


@pytest.fixture
async def account_client(settings: Settings) -> AsyncIterator[AsyncClient]:
    app = create_app()
    users = FakeUserRepository()
    offices = FakeOfficeRepository([Office(id=1, city="Test city", name="Test office")])
    accounts = FakeAccountRepository()
    events = FakeChatEventSink()
    avatars = FakeAvatarRepository()
    app.dependency_overrides[get_avatar_repository] = lambda: avatars
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_user_repository] = lambda: users
    app.dependency_overrides[get_office_repository] = lambda: offices
    app.dependency_overrides[get_account_repository] = lambda: accounts
    app.dependency_overrides[get_chat_events] = lambda: events
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


REGISTRATION = dict(
    email="fictional@example.com", password="fictional-password", name="Fictional", office_id=1
)


async def test_delete_requires_password_revokes_all_logins_and_releases_email(
    account_client: AsyncClient,
) -> None:
    client = account_client
    first = await client.post("/api/v1/auth/register", json=REGISTRATION)
    assert first.status_code == 201
    second = await client.post(
        "/api/v1/auth/login",
        json={
            "email": REGISTRATION["email"],
            "password": REGISTRATION["password"],
        },
    )
    assert second.status_code == 200
    headers = {"Authorization": f"Bearer {first.json()['access_token']}"}
    wrong = await client.request(
        "DELETE", "/api/v1/me", headers=headers, json={"current_password": "wrong"}
    )
    assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "invalid_current_password"
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200
    deleted = await client.request(
        "DELETE", "/api/v1/me", headers=headers, json={"current_password": REGISTRATION["password"]}
    )
    assert deleted.status_code == 204 and not deleted.content
    for token_pair in (first.json(), second.json()):
        assert (
            await client.get(
                "/api/v1/me", headers={"Authorization": f"Bearer {token_pair['access_token']}"}
            )
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/auth/refresh", json={"refresh_token": token_pair["refresh_token"]}
            )
        ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={
                "email": REGISTRATION["email"],
                "password": REGISTRATION["password"],
            },
        )
    ).status_code == 401
    assert (await client.post("/api/v1/auth/register", json=REGISTRATION)).status_code == 201


@pytest.mark.parametrize(
    "body",
    [{}, {"current_password": ""}, {"current_password": "x" * 129}, {"current_password": "\ud800"}],
)
async def test_delete_validates_secret_before_mutation(
    account_client: AsyncClient, body: dict[str, str]
) -> None:
    response = await account_client.post("/api/v1/auth/register", json=REGISTRATION)
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    response = await account_client.request(
        "DELETE",
        "/api/v1/me",
        headers={**headers, "Content-Type": "application/json"},
        content=json.dumps(body).encode("ascii"),
    )
    assert response.status_code == 422
    assert (await account_client.get("/api/v1/me", headers=headers)).status_code == 200


async def test_delete_requires_authentication(account_client: AsyncClient) -> None:
    response = await account_client.request(
        "DELETE", "/api/v1/me", json={"current_password": "fictional"}
    )
    assert response.status_code == 401
