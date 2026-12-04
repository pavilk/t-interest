import pytest
from httpx import ASGITransport, AsyncClient

from app.core import db
from app.core.config import get_settings
from app.main import create_app
from app.models import Group, GroupMember, GroupStatus, User
from tests.tokens import create_token

pytestmark = pytest.mark.postgres


async def test_real_search_cards_and_member_groups(pg_data, settings, monkeypatch):
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)
    async with pg_data.begin() as session:
        for uid in (1, 2):
            user = await session.get(User, uid)
            user.survey_completed = True
        colleague = await session.get(User, 2)
        colleague.name = "Анна"
        colleague.last_name = "Тестова"
        colleague.age = 35
        colleague.show_age = False
        group = Group(name="Бег вместе", interest_id=11, created_by=1, status=GroupStatus.APPROVED)
        session.add(group)
        await session.flush()
        gid = group.id
        session.add(GroupMember(group_id=gid, user_id=1))
        session.add(GroupMember(group_id=gid, user_id=2))
        session.add(
            Group(name="Бег скрытый", interest_id=12, created_by=1, status=GroupStatus.PENDING)
        )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        headers = {"Authorization": "Bearer " + create_token(1, "access", settings)}
        response = await client.get("/api/v1/search?q=анна тест&type=people", headers=headers)
        assert response.status_code == 200, response.text
        assert [p["id"] for p in response.json()["items"]] == [2]
        assert response.json()["items"][0]["age"] is None
        response = await client.get("/api/v1/search?q=бег&type=groups", headers=headers)
        assert response.status_code == 200, response.text
        cards = response.json()["items"]
        assert len(cards) == 1 and cards[0]["id"] == gid
        assert cards[0]["is_member"] is True and cards[0]["members_count"] == 2
        assert cards[0]["interest"]["id"] == 11
