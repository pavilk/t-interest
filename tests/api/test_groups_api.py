from unittest.mock import AsyncMock

import pytest

from app.core.deps import get_group_service
from app.models import UserRole
from app.services.groups import GroupService


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v1/groups/1"),
        ("POST", "/api/v1/groups"),
        ("POST", "/api/v1/groups/1/join"),
        ("POST", "/api/v1/groups/1/leave"),
        ("GET", "/api/v1/recommendations/groups"),
        ("GET", "/api/v1/moderation/groups"),
        ("POST", "/api/v1/moderation/groups/1/approve"),
        ("POST", "/api/v1/moderation/groups/1/reject"),
    ],
)
async def test_groups_require_authentication(client, method, path):
    response = await client.request(method, path)
    assert response.status_code == 401


async def test_groups_require_survey_and_moderation_role(client, users):
    app = client._transport.app
    service = AsyncMock(spec=GroupService)
    service.moderation.return_value = []
    app.dependency_overrides[get_group_service] = lambda: service
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "group-api@example.com",
            "password": "fictional-password-123",
            "name": "Test",
            "office_id": 1,
        },
    )
    assert response.status_code == 201
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    response = await client.get("/api/v1/recommendations/groups", headers=headers)
    assert response.status_code == 403 and response.json()["error"]["code"] == "survey_required"
    response = await client.get("/api/v1/moderation/groups", headers=headers)
    assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden"
    user = next(iter(users.items.values()))
    for role in (UserRole.MODERATOR, UserRole.ADMIN):
        user.role = role
        response = await client.get("/api/v1/moderation/groups", headers=headers)
        assert response.status_code == 200 and response.json() == []
    user.role = UserRole.USER
    user.survey_completed = True
    assert (await client.get("/api/v1/moderation/groups", headers=headers)).status_code == 403
    response = await client.post("/api/v1/groups", headers=headers, json={"name": "Test"})
    assert response.status_code == 422
    response = await client.get("/api/v1/recommendations/groups?limit=21", headers=headers)
    assert response.status_code == 422
