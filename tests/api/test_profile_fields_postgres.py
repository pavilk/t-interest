import pytest
from httpx import ASGITransport, AsyncClient

from app.core import db
from app.core.config import get_settings
from app.core.security import hash_password
from app.main import create_app
from app.models import User
from tests.tokens import create_token

pytestmark = pytest.mark.postgres


async def test_profile_fields_persist_and_are_cleared_on_deletion(pg_data, settings, monkeypatch):
    password = "fictional-profile-password"
    async with pg_data.begin() as session:
        (await session.get(User, 1)).password_hash = hash_password(password)
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    headers = {"Authorization": "Bearer " + create_token(1, "access", settings)}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = {"last_name": "Иванова", "position": "Разработчик", "age": 26, "show_age": True}
        response = await client.patch("/api/v1/me", headers=headers, json=body)
        assert response.status_code == 200
        me = (await client.get("/api/v1/me", headers=headers)).json()
        assert {field: me[field] for field in body} == body
        async with pg_data() as session:
            user = await session.get(User, 1)
            assert {field: getattr(user, field) for field in body} == body
        deleted = await client.request(
            "DELETE", "/api/v1/me", headers=headers, json={"current_password": password}
        )
        assert deleted.status_code == 204
    async with pg_data() as session:
        user = await session.get(User, 1)
        assert user.is_deleted
        assert user.last_name is None and user.position is None and user.age is None
        assert user.show_age is False
