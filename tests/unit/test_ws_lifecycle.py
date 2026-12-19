import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.connections import Connection, ConnectionManager
from app.api.ws import chat_ws
from app.schemas.ws import PongFrame
from app.services.identity import AuthenticatedUser
from app.services.notifier import SessionRevoked


class Socket:
    def __init__(self, manager):
        self.app = SimpleNamespace(state=SimpleNamespace(connections=manager))
        self.state = SimpleNamespace()
        self.receives = 0
        self.closed_with = None

    async def accept(self):
        pass

    async def receive(self):
        self.receives += 1
        frame = (
            {"type": "auth", "token": "fictional-token"} if self.receives == 1 else {"type": "ping"}
        )
        return {"type": "websocket.receive", "text": json.dumps(frame)}

    async def send_text(self, text):
        pass

    async def close(self, code, reason=""):
        self.closed_with = code


@pytest.mark.parametrize(
    ("stalled", "reason"),
    [
        ("send", "revoked"),
        ("send", "evicted"),
        ("send", "overflow"),
        ("send", "timeout"),
        ("close", "revoked"),
        ("close", "evicted"),
        ("close", "overflow"),
    ],
)
async def test_stalled_transport_releases_endpoint_and_preserves_other_connections(
    settings, stalled, reason
):
    manager = ConnectionManager()
    sid = uuid4()
    sent = asyncio.Event()
    blocked = asyncio.Event()

    class StalledSocket(Socket):
        closes = 0

        async def receive(self):
            if self.receives == 0:
                return await super().receive()
            await asyncio.Event().wait()

        async def send_text(self, text):
            sent.set()
            if stalled == "send":
                blocked.set()
                await asyncio.Event().wait()

        async def close(self, code, reason=""):
            self.closed_with = code
            self.closes += 1
            if stalled == "close" and self.closes == 1:
                blocked.set()
                await asyncio.Event().wait()

    class Units:
        async def authenticate(self, token):
            return AuthenticatedUser(1, datetime.now(UTC) + timedelta(minutes=5), sid)

    configured = settings.model_copy(
        update={
            "ws_send_timeout_seconds": 0.05,
            "ws_close_timeout_seconds": 0.05,
            "ws_send_queue_size": 1,
        }
    )
    socket = StalledSocket(manager)
    task = asyncio.create_task(chat_ws(socket, Units(), configured))
    healthy = Connection(Socket(manager), 1, queue_size=10)
    try:
        await asyncio.wait_for(sent.wait(), 1)
        if reason == "evicted":
            manager.register(healthy, max_per_user=1)
        else:
            manager.register(healthy, max_per_user=5)
        if reason == "revoked":
            manager.publish(SessionRevoked(1, sid))
        elif reason == "overflow":
            conn = manager.connections_of(1)[0]
            manager.send_to(conn, PongFrame())
            manager.send_to(conn, PongFrame())
        await asyncio.wait_for(blocked.wait(), 1)
        await asyncio.wait_for(asyncio.shield(task), 1)
        assert manager.connections_of(1) == [healthy]
        assert healthy.close_code is None
        assert (
            socket.closed_with
            == {
                "revoked": 4401,
                "evicted": 4000,
                "overflow": 1013,
                "timeout": 1013,
            }[reason]
        )
    finally:
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)


async def test_failed_auth_cleanup_has_bounded_close(settings):
    manager = ConnectionManager()

    class StalledClose(Socket):
        async def close(self, code, reason=""):
            await asyncio.Event().wait()

    class Units:
        calls = 0

        async def authenticate(self, token):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("synthetic failure")
            return AuthenticatedUser(1, datetime.now(UTC) + timedelta(minutes=5), uuid4())

    configured = settings.model_copy(update={"ws_close_timeout_seconds": 0.05})
    with pytest.raises(RuntimeError, match="synthetic failure"):
        await asyncio.wait_for(chat_ws(StalledClose(manager), Units(), configured), 1)
    assert manager.connections_of(1) == []


async def test_rejected_handshake_has_bounded_close(settings):
    from app.core.errors import UnauthorizedError

    manager = ConnectionManager()

    class StalledClose(Socket):
        async def close(self, code, reason=""):
            await asyncio.Event().wait()

    class Units:
        async def authenticate(self, token):
            raise UnauthorizedError("invalid_token", "Fixture")

    configured = settings.model_copy(update={"ws_close_timeout_seconds": 0.05})
    await asyncio.wait_for(chat_ws(StalledClose(manager), Units(), configured), 1)
    assert manager.connections_of(1) == []


@pytest.mark.parametrize("fail_at", [2, 3])
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_auth_failure_cleans_registered_socket(settings, fail_at, error_type):
    manager = ConnectionManager()
    socket = Socket(manager)
    healthy = Connection(Socket(manager), 1, queue_size=10)
    manager.register(healthy, max_per_user=5)

    class Units:
        calls = 0

        async def authenticate(self, token):
            self.calls += 1
            if self.calls == fail_at:
                raise error_type("simulated authentication failure")
            return AuthenticatedUser(1, datetime.now(UTC) + timedelta(minutes=5), uuid4())

    with pytest.raises(error_type):
        await asyncio.wait_for(chat_ws(socket, Units(), settings), timeout=1)
    assert manager.connections_of(1) == [healthy]
    assert healthy.close_code is None
    assert socket.closed_with == 1011
