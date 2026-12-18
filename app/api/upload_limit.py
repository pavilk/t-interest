"""Bound avatar request bodies before multipart parsing, including chunked uploads."""

import re

from starlette._utils import get_route_path
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.services.avatar import MAX_AVATAR_BYTES

MAX_UPLOAD_BODY = MAX_AVATAR_BYTES + 64 * 1024


class AvatarUploadLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not (
                get_route_path(scope) == "/api/v1/me/avatars"
                or re.fullmatch(r"/api/v1/groups/[^/]+/changes", get_route_path(scope))
            )
        ):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_UPLOAD_BODY:
                response = JSONResponse(
                    status_code=413,
                    content={
                        "error": {"code": "avatar_too_large", "message": "Файл превышает 5 МиБ"}
                    },
                )
                await response(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body: bytes | None = b"".join(chunks)

        async def replay() -> Message:
            nonlocal body
            if body is not None:
                data, body = body, None
                return {"type": "http.request", "body": data, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
