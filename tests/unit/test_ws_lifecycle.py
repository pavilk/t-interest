import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.connections import Connection, ConnectionManager
from app.api.ws import chat_ws
from app.services.identity import AuthenticatedUser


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

    async def close(self, code):
        self.closed_with = code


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
