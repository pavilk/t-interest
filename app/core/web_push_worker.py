import asyncio
import inspect
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI

from app.core.config import Settings, get_settings
from app.core.db import session_scope
from app.core.web_push_transport import WebPushTransport
from app.repositories.web_push import SqlPushRepository
from app.services.web_push_delivery import PushTransport, retry_delay

logger = logging.getLogger(__name__)


async def deliver_one(transport: PushTransport, counters: Counter[str]) -> bool:
    async with session_scope() as session:
        claimed = await SqlPushRepository(session).claim()
    if claimed is None:
        return False
    job_id, token = claimed
    async with session_scope() as session:
        delivery = await SqlPushRepository(session).delivery(job_id, token)
    if delivery is None:
        async with session_scope() as session:
            await SqlPushRepository(session).finish(job_id, token)
        counters["skipped"] += 1
        return True
    subscription, ttl, expires_at, kind = delivery
    payload = json.dumps(
        {
            "version": 2,
            "type": kind,
            "event_id": str(job_id),
            "channel_id": str(subscription.id),
            "expires_at": expires_at.isoformat(),
        }
    ).encode()
    result = await transport.send(
        subscription.endpoint, subscription.p256dh, subscription.auth, ttl, payload
    )
    retry = result.status == 0 or result.status == 429 or result.status >= 500
    async with session_scope() as session:
        await SqlPushRepository(session).finish(
            job_id,
            token,
            accepted=200 <= result.status < 300,
            expired=result.status == 410
            or (
                result.status == 404
                and not (urlsplit(subscription.endpoint).hostname or "").endswith(".push.apple.com")
            ),
            retry_seconds=retry_delay(result.retry_after) if retry else None,
        )
    counters["accepted" if 200 <= result.status < 300 else "failed"] += 1
    return True


async def run_delivery_loop(transport: PushTransport, counters: Counter[str]) -> None:
    while True:
        try:
            if await deliver_one(transport, counters):
                continue
        except Exception:
            counters["worker_errors"] += 1
            logger.warning("Web Push worker iteration failed")
        await asyncio.sleep(1)


async def run_worker(settings: Settings, counters: Counter[str]) -> None:
    transport = WebPushTransport(settings)
    async with asyncio.TaskGroup() as group:
        for _ in range(4):
            group.create_task(run_delivery_loop(transport, counters))


@asynccontextmanager
async def push_lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = app.dependency_overrides.get(get_settings, get_settings)()
    if inspect.isawaitable(settings):
        settings = await settings
    counters: Counter[str] = Counter()
    app.state.push_counters = counters
    if not settings.web_push_enabled:
        yield
        return
    task = asyncio.create_task(run_worker(settings, counters))
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
