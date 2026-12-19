from anyio import CapacityLimiter
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    auth,
    avatars,
    chats,
    groups,
    matching,
    me,
    notifications,
    reports,
    search,
    survey,
    web_push,
    ws,
)
from app.api.connections import ConnectionManager
from app.api.errors import register_error_handlers
from app.api.upload_limit import AvatarUploadLimit
from app.core.config import CorsSettings
from app.core.web_push_worker import push_lifespan


def create_app() -> FastAPI:
    app = FastAPI(title="Tinterest API", version="0.1.0", lifespan=push_lifespan)
    register_error_handlers(app)
    app.state.password_change_slots = CapacityLimiter(2)
    app.add_middleware(AvatarUploadLimit)
    origins = CorsSettings().origins
    if origins:
        # cookie не используются: токен идёт в заголовке Authorization
        app.add_middleware(
            CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"]
        )
    # один менеджер на процесс: события из REST и WS доходят до всех соединений
    app.state.connections = ConnectionManager()
    app.state.event_publisher = app.state.connections
    ws.add_ws_schemas(app)

    api = APIRouter(prefix="/api/v1")
    api.include_router(auth.router)
    api.include_router(me.router)
    api.include_router(notifications.router)
    api.include_router(avatars.router)
    api.include_router(survey.router)
    api.include_router(matching.router)
    api.include_router(chats.router)
    api.include_router(groups.router)
    api.include_router(reports.router)
    api.include_router(ws.router)
    api.include_router(search.router)
    api.include_router(web_push.router)
    app.include_router(api)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
