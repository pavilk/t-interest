import asyncio

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core import db
from app.core.config import get_settings
from app.main import create_app
from tests.tokens import create_token

pytestmark = pytest.mark.postgres


async def test_multiple_interests_appear_in_group_cards_search_and_recommendations(
    pg_data, settings, monkeypatch
):
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    async with pg_data.begin() as session:
        await session.execute(text("UPDATE users SET survey_completed = true"))
        await session.execute(text("UPDATE users SET role = 'moderator' WHERE id = 2"))
        await session.execute(
            text("INSERT INTO user_interests (user_id, interest_id) VALUES (2, 12)")
        )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    member = {"Authorization": f"Bearer {create_token(1, 'access', settings)}"}
    moderator = {"Authorization": f"Bearer {create_token(2, 'access', settings)}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        path = "/api/v1/groups"
        invalid = await client.post(
            path, headers=member, json={"name": "Клуб", "interest_ids": [11, 13]}
        )
        assert invalid.status_code == 404
        response = await client.post(
            path, headers=member, json={"name": "Клуб", "interest_ids": [11, 12]}
        )
        assert response.status_code == 201, response.text
        group = response.json()
        group_id = group["id"]
        assert group["interest"]["id"] == 11
        assert [interest["id"] for interest in group["interests"]] == [11, 12]
        assert group["status"] == "pending"

        recommendations = "/api/v1/recommendations/groups"
        assert (await client.get(recommendations, headers=moderator)).json() == []
        approved = await client.post(
            f"/api/v1/moderation/groups/{group_id}/approve", headers=moderator
        )
        assert approved.status_code == 200, approved.text

        recommended = await client.get(recommendations, headers=moderator)
        assert [card["id"] for card in recommended.json()] == [group_id]
        search = await client.get(
            "/api/v1/search", headers=moderator, params={"type": "groups", "q": "Плавание"}
        )
        assert [card["id"] for card in search.json()["items"]] == [group_id]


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
        complaint = {"reason": "Спам", "comment": "  Test comment  "}
        assert (
            await client.post(f"/api/v1/groups/{gid}/reports", headers=headers[1], json=complaint)
        ).status_code == 404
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
        report_url = f"/api/v1/groups/{gid}/reports"
        submissions = await asyncio.gather(
            *(client.post(report_url, headers=headers[1], json=complaint) for _ in range(2))
        )
        assert sorted(response.status_code for response in submissions) == [201, 409]
        report_id = next(r.json()["id"] for r in submissions if r.status_code == 201)
        report_queue = "/api/v1/moderation/group-reports"
        assert (await client.get(report_queue, headers=headers[1])).status_code == 403
        reports = await client.get(report_queue, headers=headers[2])
        assert reports.status_code == 200, reports.text
        report = reports.json()[0]
        assert report["id"] == report_id and report["target_group_id"] == gid
        assert report["target_group"]["name"] == "Test group"
        assert report["comment"] == "Test comment"
        user_reports = "/api/v1/moderation/reports"
        assert (await client.get(user_reports, headers=headers[2])).json() == []
        assert (
            await client.post(
                f"{user_reports}/{report_id}/resolve", headers=headers[2], json={"action": "ban"}
            )
        ).status_code == 404
        dismissed = await client.post(f"{report_queue}/{report_id}/dismiss", headers=headers[2])
        assert dismissed.status_code == 200, dismissed.text
        assert dismissed.json()["status"] == "dismissed"
        assert (await client.get(report_queue, headers=headers[2])).json() == []
        assert (await client.get(f"/api/v1/groups/{gid}", headers=headers[1])).status_code == 200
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
