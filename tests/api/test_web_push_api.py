from uuid import uuid4

from tests.api.test_chats_api import login_as


async def test_push_auth_config_and_delete(client, users):
    assert (await client.get("/api/v1/me/push/config")).status_code == 401
    _, headers = await login_as(client, users, "fictional_push")
    response = await client.get("/api/v1/me/push/config", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"enabled": False, "vapid_public_key": None}
    # The no-DB fixture replaces get_session, so use a fake service for delete.
    from app.core.web_push_deps import get_web_push_service
    from app.services.web_push import WebPushService

    class Repository:
        async def unsubscribe(self, sid, subscription_id):
            self.deleted = (sid, subscription_id)

    repo = Repository()
    from app.core.config import Settings

    app = client._transport.app
    app.dependency_overrides[get_web_push_service] = lambda: WebPushService(
        repo, Settings(_env_file=None, jwt_secret="fictional")
    )
    assert (
        await client.delete(f"/api/v1/me/push/subscriptions/{uuid4()}", headers=headers)
    ).status_code == 204


async def test_subscribe_enabled_disabled_and_validation(client, users, settings):
    import base64

    from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from app.core.web_push_deps import get_web_push_service
    from app.services.web_push import WebPushService

    class Repository:
        async def subscribe(self, user_id, sid, data):
            self.args = user_id, sid, data
            return subscription_id

        async def issue_preview(self, sid, channel_id, digest):
            from datetime import UTC, datetime
            from types import SimpleNamespace

            assert channel_id == subscription_id and len(digest) == 32
            return SimpleNamespace(
                messages_enabled=True, events_enabled=False, show_sender=False
            ), datetime.now(UTC)

    subscription_id = uuid4()
    repo = Repository()
    client._transport.app.dependency_overrides[get_web_push_service] = lambda: WebPushService(
        repo, settings
    )
    user_id, headers = await login_as(client, users, "fictional_subscriber")
    public = (
        generate_private_key(SECP256R1())
        .public_key()
        .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )
    data = {
        "endpoint": "https://push.example.com/test",
        "keys": {
            "p256dh": base64.urlsafe_b64encode(public).decode().rstrip("="),
            "auth": base64.urlsafe_b64encode(b"fictional-secret").decode().rstrip("="),
        },
    }
    assert (
        await client.post("/api/v1/me/push/subscriptions", json=data, headers=headers)
    ).status_code == 503
    settings.web_push_enabled = True
    settings.web_push_allowed_hosts = "push.example.com"
    response = await client.post("/api/v1/me/push/subscriptions", json=data, headers=headers)
    assert response.status_code == 200
    assert response.json()["id"] == response.json()["channel_id"] == str(subscription_id)
    assert response.json()["preview_token"]
    assert response.json()["preferences"] == {
        "messages_enabled": True,
        "events_enabled": False,
        "show_sender": False,
    }
    assert repo.args[0] == user_id
    data["endpoint"] = "https://internal.example.com/secret"
    response = await client.post("/api/v1/me/push/subscriptions", json=data, headers=headers)
    assert response.status_code == 422
    assert "internal.example.com" not in response.text
