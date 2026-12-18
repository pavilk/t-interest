import asyncio
import threading

import pytest
from anyio import CancelScope
from pydantic import ValidationError

from app.core.config import Settings
from app.core.security import run_password_work


@pytest.mark.parametrize("field", ["ws_send_timeout_seconds", "ws_close_timeout_seconds"])
@pytest.mark.parametrize("value", ["inf", "+inf", "1e1000", "nan", "-inf", "0", "-1"])
def test_transport_timeout_rejects_nonfinite_or_nonpositive_environment(
    settings, monkeypatch, field, value
):
    monkeypatch.setenv(field.upper(), value)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, jwt_secret=settings.jwt_secret)
    assert (field,) in [item["loc"] for item in error.value.errors()]


@pytest.mark.parametrize("field", ["ws_send_timeout_seconds", "ws_close_timeout_seconds"])
@pytest.mark.parametrize("value", ["0.05", "1", "5"])
def test_transport_timeout_accepts_finite_positive_environment(settings, monkeypatch, field, value):
    monkeypatch.setenv(field.upper(), value)
    configured = Settings(_env_file=None, jwt_secret=settings.jwt_secret)
    assert getattr(configured, field) == float(value)


@pytest.mark.parametrize("cancellation", ["asyncio", "repeated_asyncio", "anyio"])
async def test_cancelled_password_worker_failure_does_not_log_unhandled_error(cancellation):
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    scopes = []
    unhandled = []
    original_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _, context: unhandled.append(context))

    def failing_worker():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3), "Password worker was not released"
        raise RuntimeError("synthetic password worker failure")

    async def request():
        with CancelScope() as scope:
            scopes.append(scope)
            await run_password_work(failing_worker)

    task = asyncio.create_task(request())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        if cancellation == "anyio":
            scopes[0].cancel()
        else:
            task.cancel()
        await asyncio.sleep(0)
        if cancellation == "repeated_asyncio":
            task.cancel()
        await asyncio.sleep(0)
        assert not task.done(), "Cancellation released the request before the worker stopped"
        release.set()
        result = (await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1))[0]
        if cancellation == "anyio":
            assert result is None
        else:
            assert isinstance(result, asyncio.CancelledError)
        # Drain callbacks, including shield's Python 3.14 exception logger.
        for _ in range(3):
            await asyncio.sleep(0)
        assert unhandled == []
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        loop.set_exception_handler(original_handler)


async def test_password_worker_returns_value_and_propagates_uncancelled_failure():
    assert await run_password_work(lambda value: value + 1, 41) == 42

    def failing_worker():
        raise RuntimeError("synthetic password worker failure")

    with pytest.raises(RuntimeError, match="synthetic password worker failure"):
        await run_password_work(failing_worker)
