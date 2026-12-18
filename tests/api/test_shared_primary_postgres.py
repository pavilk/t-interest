import asyncio
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import text

from app.core import db
from app.core.config import get_settings
from app.main import create_app
from tests.tokens import create_token

pytestmark = pytest.mark.postgres


@asynccontextmanager
async def setup_client(pg_data, settings, monkeypatch):
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    async with pg_data.begin() as s:
        await s.execute(text("UPDATE users SET survey_completed=true"))
        await s.execute(text("UPDATE users SET role='moderator' WHERE id=2"))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield (
            c,
            [{"Authorization": f"Bearer {create_token(i, 'access', settings)}"} for i in (1, 2)],
        )


async def approved_group(c, h):
    r = await c.post(
        "/api/v1/groups", headers=h[0], json={"name": "Old club", "interest_ids": [11]}
    )
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    r = await c.post(f"/api/v1/moderation/groups/{gid}/approve", headers=h[1])
    assert r.status_code == 200, r.text
    return gid


async def test_group_revision_is_private_and_publication_atomic(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        gid = await approved_group(c, h)
        image = BytesIO()
        Image.new("RGB", (16, 16), "blue").save(image, format="PNG")
        path = f"/api/v1/groups/{gid}"
        r = await c.post(
            path + "/changes",
            headers=h[0],
            data={"name": "New club", "description": "New text", "interest_ids": ["12", "11"]},
            files={"file": ("club.png", image.getvalue(), "image/png")},
        )
        assert r.status_code == 201, r.text
        change = r.json()
        public = (await c.get(path, headers=h[1])).json()
        assert public["name"] == "Old club" and public["avatar_url"] is None
        assert (await c.get(change["avatar_url"], headers=h[0])).status_code == 200
        r = await c.post(f"/api/v1/moderation/group-changes/{change['id']}/approve", headers=h[1])
        assert r.status_code == 200, r.text
        public = (await c.get(path, headers=h[0])).json()
        assert public["name"] == "New club" and public["description"] == "New text"
        assert [x["id"] for x in public["interests"]] == [12, 11]
        assert public["my_role"] == "owner" and public["chat_id"]
        assert (await c.get(public["avatar_url"], headers=h[0])).status_code == 200
        members = await c.get(path + "/members", headers=h[1])
        assert members.status_code == 200, members.text
        assert members.json()[0]["role"] == "owner"


async def test_closed_group_hides_chat_and_releases_interest(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        gid = await approved_group(c, h)
        path = f"/api/v1/groups/{gid}"
        r = await c.post(path + "/join", headers=h[1])
        assert r.status_code == 200, r.text
        chat = r.json()["chat_id"]
        await c.post(f"/api/v1/chats/{chat}/messages", headers=h[0], json={"text": "History"})
        r = await c.post(path + "/close", headers=h[0])
        assert r.status_code == 204, r.text
        for headers in h:
            assert (
                await c.get(f"/api/v1/chats/{chat}/messages", headers=headers)
            ).status_code == 404
            assert all(
                x["id"] != chat for x in (await c.get("/api/v1/chats", headers=headers)).json()
            )
        assert (await c.get(path, headers=h[0])).status_code == 404
        assert (await c.post(path + "/join", headers=h[0])).status_code == 404
        r = await c.post(
            "/api/v1/groups", headers=h[0], json={"name": "Another", "interest_ids": [11]}
        )
        assert r.status_code == 201, r.text
        assert r.json()["id"] != gid
        async with pg_data() as s:
            assert (
                await s.scalar(
                    text("SELECT count(*) FROM messages WHERE chat_id=:id"), {"id": chat}
                )
                == 1
            )


async def test_unfriend_readonly_and_mutual_restore_cannot_be_bypassed_by_like(
    pg_data, settings, monkeypatch
):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        r = await c.post("/api/v1/matches/2/like", headers=h[0])
        assert r.status_code == 200, r.text
        chat = r.json()["chat_id"]
        r = await c.delete("/api/v1/matches/2", headers=h[0])
        assert r.status_code == 204, r.text
        for who, target in [(0, 2), (1, 1)]:
            card = (await c.get(f"/api/v1/chats/{chat}", headers=h[who])).json()
            assert card["can_send"] is False
            assert (
                await c.get(f"/api/v1/chats/{chat}/messages", headers=h[who])
            ).status_code == 200
            assert (
                await c.post(
                    f"/api/v1/chats/{chat}/messages", headers=h[who], json={"text": "blocked"}
                )
            ).status_code == 409
            assert (
                await c.post(f"/api/v1/matches/{target}/like", headers=h[who])
            ).status_code == 409
        r = await c.post("/api/v1/matches/2/restore", headers=h[0], params={"expected_version": 1})
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "removed" and r.json()["my_consent"] is True
        assert (await c.get(f"/api/v1/chats/{chat}", headers=h[1])).json()["can_send"] is False
        r = await c.post("/api/v1/matches/1/restore", headers=h[1], params={"expected_version": 1})
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "active" and r.json()["chat_id"] == chat
        assert (
            await c.post(f"/api/v1/chats/{chat}/messages", headers=h[0], json={"text": "restored"})
        ).status_code == 201
        assert (
            len((await c.get(f"/api/v1/chats/{chat}/messages", headers=h[0])).json()["items"]) == 2
        )


async def test_unban_does_not_revive_sessions(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        async with pg_data.begin() as s:
            await s.execute(text("UPDATE users SET banned_at=now() WHERE id=1"))
            await s.execute(text("UPDATE auth_sessions SET revoked_at=now() WHERE user_id=1"))
        r = await c.get("/api/v1/moderation/banned-users", headers=h[1])
        assert r.status_code == 200, r.text
        assert [x["id"] for x in r.json()] == [1]
        r = await c.post("/api/v1/moderation/users/1/unban", headers=h[1])
        assert r.status_code == 204, r.text
        assert (await c.get("/api/v1/me", headers=h[0])).status_code == 401
        async with pg_data() as s:
            assert await s.scalar(text("SELECT banned_at IS NULL FROM users WHERE id=1"))
            assert await s.scalar(
                text("SELECT revoked_at IS NOT NULL FROM auth_sessions WHERE user_id=1")
            )


async def test_group_report_can_close_group(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        gid = await approved_group(c, h)
        r = await c.post(f"/api/v1/groups/{gid}/reports", headers=h[1], json={"reason": "Spam"})
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        r = await c.post(f"/api/v1/moderation/group-reports/{rid}/close", headers=h[1])
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "closed"
        assert (await c.get(f"/api/v1/groups/{gid}", headers=h[0])).status_code == 404


async def test_stale_restore_cannot_consent_to_a_later_removal(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        await c.post("/api/v1/matches/2/like", headers=h[0])
        await c.delete("/api/v1/matches/2", headers=h[0])
        old = (await c.get("/api/v1/matches/2", headers=h[0])).json()
        r = await c.post(
            "/api/v1/matches/2/restore",
            headers=h[0],
            params={"expected_version": old.get("version", 1) - 1},
        )
        assert r.status_code == 409, r.text


async def third_user(pg_data, settings):
    async with pg_data.begin() as s:
        await s.execute(
            text(
                "INSERT INTO users(id,email,password_hash,name,office_id,survey_completed) "
                "VALUES(3,'third@example.com','unused','Третий',1,true)"
            )
        )
        await s.execute(
            text(
                "INSERT INTO auth_sessions(id,user_id,expires_at) "
                "VALUES('00000000-0000-0000-0000-000000000003',3,now()+interval '1 day')"
            )
        )
    return {"Authorization": f"Bearer {create_token(3, 'access', settings)}"}


async def test_group_member_visibility_and_current_owner_permissions(
    pg_data, settings, monkeypatch
):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        third = await third_user(pg_data, settings)
        gid = await approved_group(c, h)
        path = f"/api/v1/groups/{gid}"
        assert (await c.get(path + "/members", headers=third)).status_code == 200
        data = {"name": "Draft", "interest_ids": ["11"]}
        assert (await c.post(path + "/changes", headers=third, data=data)).status_code == 403
        assert (await c.post(path + "/close", headers=third)).status_code == 403
        async with pg_data.begin() as s:
            await s.execute(text("UPDATE users SET survey_completed=false WHERE id IN (2,3)"))
        assert (await c.get(path + "/members", headers=third)).status_code == 403
        assert (await c.get(path + "/members", headers=h[1])).status_code == 200
        assert (await c.get(path + "/members")).status_code == 401
        async with pg_data.begin() as s:
            await s.execute(text("UPDATE users SET survey_completed=true WHERE id IN (2,3)"))
        image = BytesIO()
        Image.new("RGB", (16, 16), "red").save(image, format="PNG")
        r = await c.post(
            path + "/changes",
            headers=h[0],
            data=data,
            files={"file": ("draft.png", image.getvalue(), "image/png")},
        )
        assert r.status_code == 201, r.text
        change = r.json()
        assert (await c.get(change["avatar_url"], headers=third)).status_code == 404
        async with pg_data.begin() as s:
            await s.execute(
                text("UPDATE group_members SET role='member' WHERE group_id=:gid"), {"gid": gid}
            )
            await s.execute(
                text("INSERT INTO group_members(group_id,user_id,role) VALUES(:gid,3,'owner')"),
                {"gid": gid},
            )
        assert (await c.post(path + "/close", headers=h[0])).status_code == 403
        assert (
            await c.post(f"/api/v1/moderation/group-changes/{change['id']}/approve", headers=h[1])
        ).status_code == 409
        r = await c.post(path + "/changes", headers=third, data=data)
        assert r.status_code == 201, r.text


async def test_group_change_rejection_and_interest_conflict_preserve_published_version(
    pg_data, settings, monkeypatch
):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        gid = await approved_group(c, h)
        path = f"/api/v1/groups/{gid}"
        change = (
            await c.post(
                path + "/changes", headers=h[0], data={"name": "Draft", "interest_ids": ["12"]}
            )
        ).json()
        other = await c.post(
            "/api/v1/groups", headers=h[0], json={"name": "Other", "interest_ids": [12]}
        )
        assert other.status_code == 201, other.text
        action = f"/api/v1/moderation/group-changes/{change['id']}"
        assert (await c.post(action + "/approve", headers=h[1])).status_code == 409
        r = await c.post(action + "/reject", headers=h[1], json={"reason": "Occupied"})
        assert r.status_code == 200, r.text
        assert r.json()["reject_reason"] == "Occupied"
        assert (await c.get(path, headers=h[0])).json()["name"] == "Old club"
        r = await c.post(
            path + "/changes", headers=h[0], data={"name": "Still draft", "interest_ids": ["12"]}
        )
        assert r.status_code == 409, r.text


async def test_close_races_with_join_send_and_change_approval(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        gid = await approved_group(c, h)
        path = f"/api/v1/groups/{gid}"
        card = (await c.get(path, headers=h[0])).json()
        chat = card["chat_id"]
        change = (
            await c.post(
                path + "/changes", headers=h[0], data={"name": "Draft", "interest_ids": ["11"]}
            )
        ).json()
        responses = await asyncio.wait_for(
            asyncio.gather(
                c.post(path + "/close", headers=h[0]),
                c.post(path + "/join", headers=h[1]),
                c.post(f"/api/v1/chats/{chat}/messages", headers=h[0], json={"text": "Concurrent"}),
                c.post(f"/api/v1/moderation/group-changes/{change['id']}/approve", headers=h[1]),
            ),
            20,
        )
        assert responses[0].status_code == 204, responses[0].text
        assert responses[1].status_code in (200, 404)
        assert responses[2].status_code in (201, 404)
        assert responses[3].status_code in (200, 409)
        assert (await c.get(path, headers=h[1])).json()["status"] == "closed"
        assert (
            await c.post(f"/api/v1/chats/{chat}/messages", headers=h[0], json={"text": "Too late"})
        ).status_code == 404
        assert (await c.get(path + "/members", headers=h[1])).status_code == 404


async def test_restore_cancel_resets_consents_and_new_removal_requires_both_again(
    pg_data, settings, monkeypatch
):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        await c.post("/api/v1/matches/2/like", headers=h[0])
        await c.delete("/api/v1/matches/2", headers=h[0])
        await c.post("/api/v1/matches/2/restore", headers=h[0], params={"expected_version": 1})
        r = await c.delete(
            "/api/v1/matches/1/restore", headers=h[1], params={"expected_version": 1}
        )
        assert r.status_code == 200, r.text
        state = r.json()
        assert not state["my_consent"] and not state["peer_consent"]
        version = state["version"]
        r = await c.post("/api/v1/matches/2/restore", headers=h[0], params={"expected_version": 1})
        assert r.status_code == 409, r.text
        await c.post(
            "/api/v1/matches/2/restore", headers=h[0], params={"expected_version": version}
        )
        active = (
            await c.post(
                "/api/v1/matches/1/restore", headers=h[1], params={"expected_version": version}
            )
        ).json()
        assert active["state"] == "active"
        await c.delete(
            "/api/v1/matches/2", headers=h[0], params={"expected_version": active["version"]}
        )
        state = (await c.get("/api/v1/matches/1", headers=h[1])).json()
        assert state["state"] == "removed" and not state["my_consent"] and not state["peer_consent"]
        async with pg_data.begin() as s:
            await s.execute(text("UPDATE users SET banned_at=now() WHERE id=1"))
        r = await c.post(
            "/api/v1/matches/1/restore", headers=h[1], params={"expected_version": state["version"]}
        )
        assert r.status_code == 404, r.text


@pytest.mark.parametrize("role", ["moderator", "admin"])
async def test_unban_staff_roles_and_normal_user_denial(pg_data, settings, monkeypatch, role):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        third = await third_user(pg_data, settings)
        async with pg_data.begin() as s:
            await s.execute(text("UPDATE users SET role=:role WHERE id=2"), {"role": role})
            await s.execute(text("UPDATE users SET banned_at=now() WHERE id=1"))
        assert (await c.get("/api/v1/moderation/banned-users", headers=third)).status_code == 403
        assert (await c.post("/api/v1/moderation/users/1/unban", headers=third)).status_code == 403
        assert (await c.post("/api/v1/moderation/users/1/unban", headers=h[1])).status_code == 204


async def test_closed_group_suppresses_previously_queued_push(pg_data, settings, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from uuid import UUID, uuid4

    from sqlalchemy import update

    from app.models import PushJob
    from app.repositories.chat import SqlChatRepository
    from app.repositories.web_push import SqlPushRepository
    from tests.repositories.test_web_push import subscription

    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        gid = await approved_group(c, h)
        chat = (await c.post(f"/api/v1/groups/{gid}/join", headers=h[1])).json()["chat_id"]
        async with pg_data.begin() as s:
            push = SqlPushRepository(s)
            await push.subscribe(2, UUID(int=2), subscription())
            message, _ = await SqlChatRepository(s).add_message(chat, 1, "Fictional", uuid4())
            await push.enqueue(message.id, chat, 1)
            await s.execute(
                update(PushJob).values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            claim = await push.claim()
            assert claim is not None
        async with pg_data() as s:
            assert await SqlPushRepository(s).delivery(*claim) is not None
        assert (await c.post(f"/api/v1/groups/{gid}/close", headers=h[0])).status_code == 204
        async with pg_data() as s:
            assert await SqlPushRepository(s).delivery(*claim) is None


async def test_close_does_not_replace_moderation_or_withdrawal_of_pending_application(
    pg_data, settings, monkeypatch
):
    async with setup_client(pg_data, settings, monkeypatch) as (c, h):
        pending = await c.post(
            "/api/v1/groups", headers=h[0], json={"name": "Pending", "interest_ids": [11]}
        )
        gid = pending.json()["id"]
        response = await c.post(f"/api/v1/groups/{gid}/close", headers=h[1])
        assert response.status_code == 409, response.text
        assert (await c.get(f"/api/v1/groups/{gid}", headers=h[1])).json()["status"] == "pending"
