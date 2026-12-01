import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_session
from app.core.deps import SessionDep, get_current_user, get_identity_service
from app.main import create_app
from app.models import User


@pytest.mark.parametrize("outcome", ["success", "error", "cancel", "cancel_waiter"])
async def test_password_queue_waits_before_db_and_releases_after_transaction(outcome):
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
            if self.number == 2:
                assert 0 in closed  # transaction completed before the next admission
            await started.put(self.number)
            await finishes[self.number].wait()
            if self.number == 0 and outcome == "error":
                raise RuntimeError("synthetic failure")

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
                "/api/v1/auth/change-password",
                json={"current_password": "old-password", "new_password": "new-password"},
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
                assert [r.status_code for r in results[1:]] == [204, 204]
            else:
                assert sorted(r.status_code for r in results) == (
                    [204, 204, 500] if outcome == "error" else [204, 204, 204]
                )
            assert active_sessions == 0
            assert max_active == 2
        finally:
            for finish in finishes:
                finish.set()
            await asyncio.gather(*tasks, return_exceptions=True)
