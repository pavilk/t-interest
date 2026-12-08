import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core import db
from app.core.config import get_settings
from app.main import create_app

pytestmark = pytest.mark.postgres


async def test_groups_full_lifecycle_and_retry(pg_factory, settings, monkeypatch):
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_factory)
    async with pg_factory.begin() as session:
        await session.execute(text("INSERT INTO offices(id,city,name) VALUES(1,'Test','Test')"))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = []
        for i in range(3):
            response = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"group-{i}@example.com",
                    "password": "fictional-password-123",
                    "name": "Test",
                    "office_id": 1,
                },
            )
            assert response.status_code == 201
            headers.append({"Authorization": "Bearer " + response.json()["access_token"]})
        async with pg_factory.begin() as session:
            await session.execute(text("UPDATE users SET survey_completed=true WHERE id IN (1,2)"))
            await session.execute(text("UPDATE users SET role='moderator' WHERE id=3"))
            parent = await session.scalar(
                text(
                    "SELECT id FROM interests "
                    "WHERE name='Спорт и активный отдых' AND parent_id IS NULL"
                )
            )
        payload = {
            "name": " Test group ",
            "new_interest": {"name": "Test interest", "parent_id": parent},
        }
        created = await client.post("/api/v1/groups", headers=headers[0], json=payload)
        assert created.status_code == 201, created.text
        group = created.json()
        gid = group["id"]
        assert group["name"] == "Test group" and group["members_count"] == 0
        assert (await client.get(f"/api/v1/groups/{gid}", headers=headers[1])).status_code == 404
        assert (
            await client.post(f"/api/v1/moderation/groups/{gid}/approve", headers=headers[1])
        ).status_code == 403
        rejected = await client.post(
            f"/api/v1/moderation/groups/{gid}/reject",
            headers=headers[2],
            json={"reason": " Review "},
        )
        assert rejected.status_code == 200 and rejected.json()["reject_reason"] == "Review"
        assert (
            await client.post("/api/v1/groups", headers=headers[1], json=payload)
        ).status_code == 409
        retry = await client.post("/api/v1/groups", headers=headers[0], json=payload)
        assert retry.status_code == 201, retry.text
        assert retry.json()["interest"]["id"] == group["interest"]["id"]
        gid = retry.json()["id"]
        approved = await client.post(f"/api/v1/moderation/groups/{gid}/approve", headers=headers[2])
        assert approved.status_code == 200, approved.text
        assert approved.json()["members_count"] == 1
        assert (
            await client.post(f"/api/v1/moderation/groups/{gid}/approve", headers=headers[2])
        ).status_code == 409
        joined = await client.post(f"/api/v1/groups/{gid}/join", headers=headers[1])
        assert joined.status_code == 200, joined.text
        chat = joined.json()["chat_id"]
        assert (
            await client.post(f"/api/v1/groups/{gid}/join", headers=headers[1])
        ).status_code == 409
        sent = await client.post(
            f"/api/v1/chats/{chat}/messages", headers=headers[1], json={"text": "Hello"}
        )
        assert sent.status_code == 201, sent.text
        assert (
            await client.post(f"/api/v1/groups/{gid}/leave", headers=headers[0])
        ).status_code == 409
        assert (
            await client.post(f"/api/v1/groups/{gid}/leave", headers=headers[1])
        ).status_code == 204
        assert (
            await client.get(f"/api/v1/chats/{chat}/messages", headers=headers[1])
        ).status_code == 404
        assert (
            await client.post(f"/api/v1/groups/{gid}/leave", headers=headers[1])
        ).status_code == 409
        queue = await client.get("/api/v1/moderation/groups?status=rejected", headers=headers[2])
        assert queue.status_code == 200 and queue.json()[0]["id"] == group["id"]
