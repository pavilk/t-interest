import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient

from app.core import db
from app.core.config import get_settings
from app.core.errors import UnauthorizedError
from app.core.security import hash_password, verify_password
from app.main import create_app
from app.models import AuthSession, User
from app.repositories.office import SqlOfficeRepository
from app.repositories.user import SqlUserRepository
from app.schemas.auth import ChangePasswordRequest
from app.services.identity import IdentityService
from tests.tokens import create_token

pytestmark = pytest.mark.postgres
OLD_PASSWORD = "old-password-123"


async def test_profile_endpoints_commit_password_change(pg_data, settings, monkeypatch):
    async with pg_data.begin() as session:
        user = await session.get(User, 1)
        user.password_hash = hash_password(OLD_PASSWORD)
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    headers = {"Authorization": "Bearer " + create_token(1, "access", settings)}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/users/2", headers=headers)
        assert response.status_code == 200
        assert response.json()["id"] == 2
        assert "email" not in response.json()
        response = await client.get("/api/v1/me/interests", headers=headers)
        assert response.status_code == 200
        assert set(response.json()) == {"interests", "categories"}
        response = await client.post(
            "/api/v1/auth/change-password",
            headers=headers,
            json={"current_password": OLD_PASSWORD, "new_password": "replacement-password"},
        )
        assert response.status_code == 204
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": "first@example.com", "password": "replacement-password"},
        )
        assert response.status_code == 200
        response = await client.post(
            "/api/v1/auth/login", json={"email": "first@example.com", "password": OLD_PASSWORD}
        )
        assert response.status_code == 401
    async with pg_data() as session:
        user = await session.get(User, 1)
        assert verify_password("replacement-password", user.password_hash)


async def test_concurrent_password_changes_verify_latest_hash(pg_data, settings):
    async with pg_data.begin() as session:
        user = await session.get(User, 1)
        user.password_hash = hash_password(OLD_PASSWORD)
    ready = asyncio.Event()
    started = 0

    async def change(new_password):
        nonlocal started
        async with pg_data.begin() as session:
            # Authentication can load the user before another request commits a new hash.
            user = await session.get(User, 1)
            started += 1
            if started == 2:
                ready.set()
            await ready.wait()
            service = IdentityService(
                SqlUserRepository(session), SqlOfficeRepository(session), settings
            )
            await service.change_password(
                user.id,
                ChangePasswordRequest(current_password=OLD_PASSWORD, new_password=new_password),
            )
        return new_password

    results = await asyncio.wait_for(
        asyncio.gather(
            change("first-replacement"), change("second-replacement"), return_exceptions=True
        ),
        timeout=15,
    )
    successes = [r for r in results if isinstance(r, str)]
    failures = [r for r in results if isinstance(r, UnauthorizedError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code == "invalid_current_password"
    async with pg_data() as session:
        user = await session.get(User, 1)
        assert verify_password(successes[0], user.password_hash)


async def test_password_queue_leaves_db_connections_for_profile(pg_data, settings, monkeypatch):
    import threading

    from sqlalchemy import select

    from app.services import identity

    async with pg_data.begin() as session:
        password_hash = hash_password(OLD_PASSWORD)
        for user in await session.scalars(select(User)):
            user.password_hash = password_hash
        session.add(
            User(
                id=3,
                email="third@example.com",
                name="Третий",
                office_id=1,
                password_hash=password_hash,
            )
        )
        await session.flush()
        session.add(
            AuthSession(
                id=UUID(int=3), user_id=3, expires_at=datetime.now(UTC) + timedelta(days=14)
            )
        )
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    loop = asyncio.get_running_loop()
    started = asyncio.Queue()
    release = threading.Event()
    verify = identity.verify_password

    def hold_verification(password, stored_hash):
        loop.call_soon_threadsafe(started.put_nowait, None)
        assert release.wait(timeout=5)
        return verify(password, stored_hash)

    monkeypatch.setattr(identity, "verify_password", hold_verification)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def change(user_id):
            return await client.post(
                "/api/v1/auth/change-password",
                headers={"Authorization": "Bearer " + create_token(user_id, "access", settings)},
                json={"current_password": OLD_PASSWORD, "new_password": "replacement-password"},
            )

        tasks = [asyncio.create_task(change(user_id)) for user_id in (1, 2)]
        try:
            await asyncio.wait_for(started.get(), 3)
            await asyncio.wait_for(started.get(), 3)
            tasks.append(asyncio.create_task(change(3)))
            await asyncio.sleep(0.05)
            assert pg_data.kw["bind"].sync_engine.pool.checkedout() == 2
            response = await asyncio.wait_for(
                client.get(
                    "/api/v1/me",
                    headers={"Authorization": "Bearer " + create_token(1, "access", settings)},
                ),
                3,
            )
            assert response.status_code == 200
            assert pg_data.kw["bind"].sync_engine.pool.checkedout() == 2
        finally:
            release.set()
            results = await asyncio.gather(*tasks)
        assert [response.status_code for response in results] == [204, 204, 204]
