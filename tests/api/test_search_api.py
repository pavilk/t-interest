import pytest

from app.core.deps import get_group_repository, get_search_repository
from app.schemas.user import PublicIdentityOut
from tests.fakes.repositories import FakeSearchRepository
from tests.unit.test_groups_service import FakeGroupRepository


@pytest.fixture
def search_repo(client, users, interests):
    repo = FakeSearchRepository()
    app = client._transport.app
    app.dependency_overrides[get_search_repository] = lambda: repo
    app.dependency_overrides[get_group_repository] = lambda: FakeGroupRepository(interests, users)
    return repo


async def register(client, email, name):
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "fictional-password", "name": name, "office_id": 1},
    )
    assert response.status_code == 201
    return {"Authorization": "Bearer " + response.json()["access_token"]}


async def test_authentication_and_survey_gate(client, users, search_repo):
    assert (await client.get("/api/v1/search?q=ан&type=people")).status_code == 401
    headers = await register(client, "viewer@example.com", "Viewer")
    response = await client.get("/api/v1/search?q=ан&type=people", headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "survey_required"
    assert search_repo.calls == []


@pytest.mark.parametrize(
    "params",
    [
        {"type": "people"},
        {"q": "ан"},
        {"q": "ан", "type": "unknown"},
        {"q": " а ", "type": "people"},
        {"q": "ab\x00", "type": "people"},
    ],
)
async def test_validation(client, users, search_repo, params):
    headers = await register(client, "viewer@example.com", "Viewer")
    users.items[1].survey_completed = True
    response = await client.get("/api/v1/search", params=params, headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert search_repo.calls == []


async def test_public_cards_order_privacy_and_empty_groups(client, users, search_repo):
    headers = await register(client, "viewer@example.com", "Viewer")
    await register(client, "anna@example.com", "Анна")
    await register(client, "ivan@example.com", "Иван")
    for user in users.items.values():
        user.survey_completed = True
        user.age = 30
    users.items[3].show_age = True
    search_repo.people = [3, 2]
    response = await client.get(
        "/api/v1/search", params={"q": "  ан  ", "type": "people"}, headers=headers
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["type"] == "people"
    assert [item["id"] for item in data["items"]] == [3, 2]
    assert [item["age"] for item in data["items"]] == [30, None]
    assert all(set(item) == set(PublicIdentityOut.model_fields) for item in data["items"])
    assert search_repo.calls == [("people", "ан", 1)]
    response = await client.get("/api/v1/search?q=спорт&type=groups", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"type": "groups", "items": []}


async def test_openapi_contract(client, search_repo):
    schema = (await client.get("/openapi.json")).json()
    endpoint = schema["paths"]["/api/v1/search"]["get"]
    assert {p["name"] for p in endpoint["parameters"] if p["required"]} == {"q", "type"}
    result = endpoint["responses"]["200"]["content"]["application/json"]["schema"]
    assert result["discriminator"]["propertyName"] == "type"
    assert len(result["oneOf"]) == 2
    for variant in result["oneOf"]:
        name = variant["$ref"].rsplit("/", 1)[-1]
        assert {"type", "items"} <= set(schema["components"]["schemas"][name]["required"])
    assert {"401", "403", "422"} <= endpoint["responses"].keys()
