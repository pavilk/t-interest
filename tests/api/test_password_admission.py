import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_session
from app.core.deps import SessionDep, get_current_user, get_identity_service
from app.main import create_app
from app.models import User


@pytest.mark.parametrize("outcome", ["success", "error", "cancel", "cancel_waiter"])
@pytest.mark.parametrize("operation", ["change-password", "login", "register"])
async def test_password_queue_waits_before_db_and_releases_after_transaction(outcome, operation):
    app = create_app()
    started = asyncio.Queue()
    finishes = [asyncio.Event() for _ in range(3)]
    sessions = 0
    active_sessions = 0
    max_active = 0
    closed = []

    async def session_override():
        nonlocal sessions, active_sessions, max_active
        number = sessions
        sessions += 1
        active_sessions += 1
        max_active = max(max_active, active_sessions)
        try:
            yield number
        finally:
            closed.append(number)
            active_sessions -= 1

    class Service:
        def __init__(self, number):
            self.number = number

        async def change_password(self, user_id, data):
            return await self.finish()

        async def login(self, data):
            return await self.finish()

        async def register(self, data):
            return await self.finish()

        async def finish(self):
            if self.number == 2:
                assert 0 in closed  # transaction completed before the next admission
            await started.put(self.number)
            await finishes[self.number].wait()
            if self.number == 0 and outcome == "error":
                raise RuntimeError("synthetic failure")
            if operation != "change-password":
                return {
                    "access_token": "fixture",
                    "refresh_token": "fixture",
                    "token_type": "bearer",
                }

    def service_override(session: SessionDep):
        return Service(session)

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_current_user] = lambda: User(id=1)
    app.dependency_overrides[get_identity_service] = service_override
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:

        async def request():
            return await client.post(
                f"/api/v1/auth/{operation}",
                json=(
                    {"current_password": "old-password", "new_password": "new-password"}
                    if operation == "change-password"
                    else {
                        "email": "fixture@example.com",
                        "password": "fictional-password",
                        "name": "Fixture",
                        "office_id": 1,
                    }
                ),
            )

        tasks = [asyncio.create_task(request()) for _ in range(2)]
        try:
            assert {
                await asyncio.wait_for(started.get(), 3),
                await asyncio.wait_for(started.get(), 3),
            } == {0, 1}
            # With both workers held, a third request may queue but must not open a DB session.
            third = asyncio.create_task(request())
            tasks.append(third)
            await asyncio.sleep(0.05)
            assert sessions == 2
            if outcome == "cancel_waiter":
                third.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await third
                tasks.pop()
                tasks.append(asyncio.create_task(request()))
                await asyncio.sleep(0.05)
                assert sessions == 2
            if outcome == "cancel":
                tasks[0].cancel()
            else:
                finishes[0].set()
            assert await asyncio.wait_for(started.get(), 3) == 2
            finishes[1].set()
            finishes[2].set()
            results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 3)
            if outcome == "cancel":
                assert isinstance(results[0], asyncio.CancelledError)
                expected = (
                    204
                    if operation == "change-password"
                    else (201 if operation == "register" else 200)
                )
                assert [r.status_code for r in results[1:]] == [expected, expected]
            else:
                expected = (
                    204
                    if operation == "change-password"
                    else (201 if operation == "register" else 200)
                )
                assert sorted(r.status_code for r in results) == (
                    [expected, expected, 500] if outcome == "error" else [expected] * 3
                )
            assert active_sessions == 0
            assert max_active == 2
        finally:
            for finish in finishes:
                finish.set()
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("operation", ["login", "register"])
async def test_cancelled_auth_cannot_exceed_password_worker_capacity(
    settings, monkeypatch, operation
):
    import threading

    from app.models import Office
    from app.services import identity
    from tests.fakes.repositories import FakeOfficeRepository, FakeUserRepository

    users = FakeUserRepository()
    await users.add(
        User(email="fixture@example.com", name="Fixture", password_hash="unused", office_id=1)
    )
    offices = FakeOfficeRepository([Office(id=1, city="Test", name="Fixture")])
    app = create_app()
    entered = asyncio.Queue()
    release = [threading.Event() for _ in range(3)]
    loop = asyncio.get_running_loop()
    lock = threading.Lock()
    count = 0

    def held_verify(*args):
        nonlocal count
        with lock:
            number = count
            count += 1
        loop.call_soon_threadsafe(entered.put_nowait, number)
        assert release[number].wait(3), "Password worker was not released"
        return True if operation == "login" else "unused-fixture-hash"

    async def session_override():
        yield None

    def service_override(session: SessionDep):
        return identity.IdentityService(users, offices, settings)

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_identity_service] = service_override
    monkeypatch.setattr(
        identity, "verify_password" if operation == "login" else "hash_password", held_verify
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def request():
            return await client.post(
                f"/api/v1/auth/{operation}",
                json={
                    "email": "fixture@example.com" if operation == "login" else "new@example.com",
                    "password": "fixture-password",
                    "name": "Fixture",
                    "office_id": 1,
                },
            )

        tasks = [asyncio.create_task(request()) for _ in range(2)]
        try:
            assert {
                await asyncio.wait_for(entered.get(), 1),
                await asyncio.wait_for(entered.get(), 1),
            } == {0, 1}
            tasks[0].cancel()
            tasks.append(asyncio.create_task(request()))
            await asyncio.sleep(0.1)
            assert entered.empty(), "Cancelled request released capacity before its worker stopped"
        finally:
            for event in release:
                event.set()
            await asyncio.gather(*tasks, return_exceptions=True)
