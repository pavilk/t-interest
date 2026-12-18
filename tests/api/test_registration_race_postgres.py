import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.core import db
from app.core.config import get_settings
from app.main import create_app
from app.models import AuthSession, Office, User
from app.repositories.user import SqlUserRepository

pytestmark = pytest.mark.postgres


async def test_concurrent_registration_returns_conflict_without_extra_session(
    pg_factory, settings, monkeypatch
):
    async with pg_factory.begin() as session:
        session.add(Office(id=1, city="Test", name="Fixture"))
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_factory)
    barrier = asyncio.Barrier(2)
    original = SqlUserRepository.get_by_email

    async def synchronized_lookup(self, email):
        found = await original(self, email)
        await asyncio.wait_for(barrier.wait(), 5)
        return found

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        with monkeypatch.context() as race:
            race.setattr(SqlUserRepository, "get_by_email", synchronized_lookup)
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *[
                        client.post(
                            "/api/v1/auth/register",
                            json={
                                "email": email,
                                "password": "fictional-password",
                                "name": "Fixture",
                                "office_id": 1,
                            },
                        )
                        for email in ("race@example.com", "RACE@example.com")
                    ]
                ),
                15,
            )
        assert sorted(r.status_code for r in responses) == [201, 409]
        conflict = next(r for r in responses if r.status_code == 409)
        assert conflict.json()["error"]["code"] == "email_taken"
        repeated = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "race@example.com",
                "password": "fictional-password",
                "name": "Fixture",
                "office_id": 1,
            },
        )
        assert repeated.status_code == 409
    async with pg_factory() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
        assert await session.scalar(select(func.count()).select_from(AuthSession)) == 1
