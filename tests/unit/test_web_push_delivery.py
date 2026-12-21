from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import patch

import pytest

from app.core.config import Settings
from app.core.web_push_transport import WebPushTransport
from app.services.web_push_delivery import retry_delay


def test_retry_after():
    assert retry_delay("30") == 30
    assert retry_delay("nonsense") == 10
    assert retry_delay("-5") == 10
    assert retry_delay(format_datetime(datetime.now(UTC) + timedelta(minutes=1))) > 50


async def test_transport_rejects_private_dns(settings):
    import asyncio
    from unittest.mock import AsyncMock

    settings.web_push_allowed_hosts = "push.example.com"
    with patch.object(
        asyncio.get_running_loop(),
        "getaddrinfo",
        new=AsyncMock(return_value=[(2, 1, 6, "", ("127.0.0.1", 443))]),
    ):
        result = await WebPushTransport(settings).send(
            "https://push.example.com/test", "x", "y", 60, b'{"type":"new_message"}'
        )
    assert result.status == 400


async def test_transport_deadline_includes_dns(settings, monkeypatch):
    import asyncio

    from app.core import web_push_transport as transport

    settings.web_push_allowed_hosts = "push.example.com"
    monkeypatch.setattr(transport, "SEND_TIMEOUT_SECONDS", 0.02)
    cancelled = asyncio.Event()

    async def stalled_dns(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", stalled_dns)
    async with asyncio.timeout(1):
        assert (
            await WebPushTransport(settings).send("https://push.example.com/x", "x", "y", 60, b"{}")
        ).status == 0
    assert cancelled.is_set()


def test_enabled_requires_configuration():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret="fictional", web_push_enabled=True)


async def test_transport_encrypts_and_signs(settings):
    import asyncio
    import base64
    from unittest.mock import AsyncMock, MagicMock

    from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    def b64(data):
        return base64.urlsafe_b64encode(data).decode().rstrip("=")

    private = generate_private_key(SECP256R1())
    settings.web_push_private_key = b64(private.private_numbers().private_value.to_bytes(32, "big"))
    settings.web_push_subject = "mailto:fictional@example.com"
    settings.web_push_allowed_hosts = "push.example.com"
    public = b64(private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    response = MagicMock(status=201, headers={})
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response)
    context.__aexit__ = AsyncMock(return_value=False)
    with (
        patch.object(
            asyncio.get_running_loop(),
            "getaddrinfo",
            new=AsyncMock(return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]),
        ),
        patch("aiohttp.ClientSession.post", return_value=context) as request,
    ):
        result = await WebPushTransport(settings).send(
            "https://push.example.com/test",
            public,
            b64(b"fictional-secret"),
            60,
            b'{"type":"new_message"}',
        )
    assert result.status == 201
    assert request.call_args.args[0] == "https://push.example.com/test"
    assert request.call_args.kwargs["headers"]["Content-Encoding"] == "aes128gcm"
    assert request.call_args.kwargs["headers"]["Urgency"] == "high"
    assert request.call_args.kwargs["headers"]["Authorization"].startswith("vapid ")
    assert b"new_message" not in request.call_args.kwargs["data"]
    assert request.call_args.kwargs["allow_redirects"] is False
    response.read.assert_not_called()


async def test_fixed_resolver_preserves_vetted_addresses():
    from app.core.web_push_transport import FixedResolver

    addresses = [
        {
            "hostname": "push.example.com",
            "host": "8.8.8.8",
            "port": 443,
            "family": 2,
            "proto": 6,
            "flags": 0,
        }
    ]
    resolver = FixedResolver(addresses)
    assert await resolver.resolve("push.example.com", 443) == addresses
    await resolver.close()


@pytest.mark.parametrize(
    "status,expired,retry",
    [
        (201, False, False),
        (410, True, False),
        (404, True, False),
        (429, False, True),
        (503, False, True),
        (0, False, True),
    ],
)
@pytest.mark.parametrize("host", ["push.example.com", "web.push.apple.com"])
async def test_worker_outcomes(status, expired, retry, monkeypatch, host):
    from collections import Counter
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.core import web_push_worker as worker
    from app.services.web_push_delivery import DeliveryResult

    job, token, channel = uuid4(), uuid4(), uuid4()
    deadline = datetime.now(UTC) + timedelta(seconds=60)
    repository = SimpleNamespace(
        claim=AsyncMock(return_value=(job, token)),
        delivery=AsyncMock(
            return_value=(
                SimpleNamespace(id=channel, endpoint=f"https://{host}/x", p256dh="x", auth="y"),
                60,
                deadline,
                "new_message",
            )
        ),
        finish=AsyncMock(),
    )

    @asynccontextmanager
    async def scope():
        yield None

    monkeypatch.setattr(worker, "session_scope", scope)
    monkeypatch.setattr(worker, "SqlPushRepository", lambda session: repository)
    transport = SimpleNamespace(send=AsyncMock(return_value=DeliveryResult(status, "30")))
    counters = Counter()
    assert await worker.deliver_one(transport, counters)
    import json

    assert json.loads(transport.send.call_args.args[4]) == {
        "version": 2,
        "type": "new_message",
        "event_id": str(job),
        "channel_id": str(channel),
        "expires_at": deadline.isoformat(),
    }
    args = repository.finish.call_args.kwargs
    assert args["accepted"] is (status == 201)
    assert args["expired"] is (expired and not (status == 404 and host == "web.push.apple.com"))
    assert args["retry_seconds"] == (30 if retry else None)
    assert counters["accepted" if status == 201 else "failed"] == 1


async def test_lifespan_uses_overridden_disabled_settings(settings):
    from fastapi import FastAPI

    from app.core.config import get_settings
    from app.core.web_push_worker import push_lifespan

    app = FastAPI()
    app.dependency_overrides[get_settings] = lambda: settings
    with patch("app.core.web_push_worker.run_worker") as run:
        async with push_lifespan(app):
            assert app.state.push_counters == {}
        run.assert_not_called()


async def test_message_enqueues_once_and_skips_system_greeting():
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.services.chat import ChatService
    from tests.fakes.repositories import FakeChatEventSink, FakeChatRepository, FakeRateLimiter

    chats = FakeChatRepository(user_names={1: "fictional", 2: "fictional2"})
    push = AsyncMock()
    service = ChatService(chats, FakeChatEventSink(), FakeRateLimiter(), push=push)
    chat = await service.ensure_direct_chat(1, 2)
    push.enqueue.assert_not_awaited()
    key = uuid4()
    message = await service.send_message(1, chat, "fictional", key)
    await service.send_message(1, chat, "fictional", key)
    push.enqueue.assert_awaited_once_with(message.id, chat, 1)


def test_configuration_error_hides_secrets():
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as error:
        Settings(
            _env_file=None,
            jwt_secret="JWT-CANARY",
            web_push_enabled=True,
            web_push_private_key="VAPID-CANARY",
        )
    assert "JWT-CANARY" not in str(error.value)
    assert "VAPID-CANARY" not in str(error.value)


def test_configuration_rejects_mismatched_keys():
    import base64

    from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from pydantic import ValidationError

    def b64(data):
        return base64.urlsafe_b64encode(data).decode().rstrip("=")

    private = generate_private_key(SECP256R1())
    other = generate_private_key(SECP256R1()).public_key()
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            jwt_secret="fictional",
            web_push_enabled=True,
            web_push_allowed_hosts="push.example.com",
            web_push_subject="mailto:fictional@example.com",
            web_push_private_key=b64(private.private_numbers().private_value.to_bytes(32, "big")),
            web_push_public_key=b64(
                other.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
            ),
        )


async def test_worker_parallel_delivery(settings, monkeypatch):
    import asyncio
    from collections import Counter

    from app.core import web_push_worker as worker

    blocked = asyncio.Event()
    healthy = asyncio.Event()
    active = 0
    maximum = 0

    async def deliver(transport, counters):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        if active == 1:
            await blocked.wait()
        else:
            healthy.set()
            await asyncio.Event().wait()
        return True

    monkeypatch.setattr(worker, "deliver_one", deliver)
    task = asyncio.create_task(worker.run_worker(settings, Counter()))
    try:
        await asyncio.wait_for(healthy.wait(), 1)
        assert maximum <= 4
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_configuration_accepts_matching_keys_and_rejects_bad_contact():
    import base64

    from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from pydantic import ValidationError

    def b64(data):
        return base64.urlsafe_b64encode(data).decode().rstrip("=")

    key = generate_private_key(SECP256R1())
    data = dict(
        _env_file=None,
        jwt_secret="fictional",
        web_push_enabled=True,
        web_push_allowed_hosts="push.example.com",
        web_push_subject="mailto:fictional@example.com",
        web_push_private_key=b64(key.private_numbers().private_value.to_bytes(32, "big")),
        web_push_public_key=b64(
            key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        ),
    )
    assert Settings(**data).web_push_enabled
    data["web_push_subject"] = "mailto:invalid"
    with pytest.raises(ValidationError):
        Settings(**data)
