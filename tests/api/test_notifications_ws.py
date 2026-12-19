from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.core.deps import get_chat_units
from app.core.errors import ForbiddenError
from app.main import create_app
from app.services.identity import AuthenticatedUser
from app.services.notifier import SessionRevoked


@pytest.mark.parametrize("ban_at", [1, 2, 3, "revoked"])
def test_account_ban_always_closes_with_distinct_reason(settings, ban_at):
    app = create_app()
    sid = uuid4()

    class Units:
        calls = 0

        async def authenticate(self, token):
            self.calls += 1
            if self.calls == ban_at:
                raise ForbiddenError("account_banned", "Аккаунт заблокирован")
            return AuthenticatedUser(1, datetime.now(UTC) + timedelta(minutes=1), sid)

    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_chat_units] = Units
    with TestClient(app) as client, client.websocket_connect("/api/v1/ws") as ws:
        ws.send_json({"type": "auth", "token": "fictional-token"})
        if ban_at in (3, "revoked"):
            assert ws.receive_json()["type"] == "auth_ok"
            if ban_at == 3:
                ws.send_json({"type": "ping"})
            else:
                client.portal.call(
                    app.state.connections.publish, SessionRevoked(1, reason="account_banned")
                )
        with pytest.raises(WebSocketDisconnect) as close:
            ws.receive_json()
        assert (close.value.code, close.value.reason) == (4403, "account_banned")
