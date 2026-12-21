import asyncio
import ipaddress
import socket
import time
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, TCPConnector
from aiohttp.abc import AbstractResolver, ResolveResult
from py_vapid import Vapid  # type: ignore[import-untyped]
from pywebpush import WebPusher  # type: ignore[import-untyped]

from app.core.config import Settings
from app.services.web_push import validate_endpoint
from app.services.web_push_delivery import DeliveryResult

SEND_TIMEOUT_SECONDS = 10


class FixedResolver(AbstractResolver):
    """Use only the vetted DNS result, preserving the original TLS hostname."""

    def __init__(self, addresses: list[ResolveResult]):
        self.addresses = addresses

    async def resolve(
        self, host: str, port: int = 0, family: int = socket.AF_INET
    ) -> list[ResolveResult]:
        return self.addresses

    async def close(self) -> None:
        pass


class WebPushTransport:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def send(
        self, endpoint: str, p256dh: str, auth: str, ttl: int, payload: bytes
    ) -> DeliveryResult:
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                return await self._send(endpoint, p256dh, auth, ttl, payload)
        except Exception:
            # Exceptions can contain capability URLs or keys. Never log their contents.
            return DeliveryResult(0)

    async def _send(
        self, endpoint: str, p256dh: str, auth: str, ttl: int, payload: bytes
    ) -> DeliveryResult:
        validate_endpoint(endpoint, self.settings.web_push_hosts)
        url = urlsplit(endpoint)
        assert url.hostname is not None
        addresses = await asyncio.get_running_loop().getaddrinfo(
            url.hostname, 443, type=socket.SOCK_STREAM
        )
        if not addresses or any(
            not ipaddress.ip_address(item[4][0]).is_global for item in addresses
        ):
            return DeliveryResult(400)
        resolver = FixedResolver(
            [
                ResolveResult(
                    hostname=url.hostname,
                    host=str(item[4][0]),
                    port=443,
                    family=item[0],
                    proto=item[2],
                    flags=socket.AI_NUMERICHOST,
                )
                for item in addresses
            ]
        )
        encoded = WebPusher(
            {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}
        ).encode(payload)
        headers = Vapid.from_string(self.settings.web_push_private_key).sign(
            {
                "aud": f"{url.scheme}://{url.netloc}",
                "sub": self.settings.web_push_subject,
                "exp": int(time.time()) + 3600,
            }
        )
        headers.update(
            {
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(ttl),
                # User-visible notifications should wake sleeping mobile devices.
                "Urgency": "high",
            }
        )
        async with ClientSession(
            connector=TCPConnector(resolver=resolver),
            timeout=ClientTimeout(total=SEND_TIMEOUT_SECONDS),
            trust_env=False,
        ) as session:
            async with session.post(
                endpoint, data=encoded["body"], headers=headers, allow_redirects=False
            ) as response:
                # Only status and Retry-After are needed. Do not download provider bodies.
                return DeliveryResult(response.status, response.headers.get("Retry-After"))
