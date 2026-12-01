import pytest

from app.main import create_app
from tests.api.test_identity_api import REGISTER, register


def test_openapi_profile_response_fields_are_required_and_patch_fields_are_optional():
    schemas = create_app().openapi()["components"]["schemas"]
    nullable_fields = {"last_name", "position", "age"}
    for model in ("MeOut", "PublicProfile"):
        assert nullable_fields <= set(schemas[model]["required"])
        for field in nullable_fields:
            assert {"type": "null"} in schemas[model]["properties"][field]["anyOf"]
    assert "show_age" in schemas["MeOut"]["required"]
    assert schemas["MeOut"]["properties"]["show_age"]["type"] == "boolean"
    assert "show_age" not in schemas["PublicProfile"]["properties"]
    patch_required = set(schemas["UpdateMeRequest"].get("required", []))
    assert not (nullable_fields | {"show_age"}) & patch_required


async def test_profile_fields_partial_updates_and_age_privacy(client, users):
    token = await register(client)
    own = {"Authorization": f"Bearer {token}"}
    registered = await client.post(
        "/api/v1/auth/register", json={**REGISTER, "email": "colleague@example.com"}
    )
    other_token = registered.json()["access_token"]
    other = {"Authorization": f"Bearer {other_token}"}
    users.items[1].survey_completed = users.items[2].survey_completed = True
    initial = (await client.get("/api/v1/me", headers=own)).json()
    assert initial["show_age"] is False
    response = await client.patch(
        "/api/v1/me",
        headers=own,
        json={"last_name": "  Иванова  ", "position": "  Разработчик  ", "age": 26},
    )
    assert response.status_code == 200
    assert response.json()["last_name"] == "Иванова"
    assert response.json()["position"] == "Разработчик"
    assert response.json()["age"] == 26
    for visible in (False, True, False):
        response = await client.patch("/api/v1/me", headers=own, json={"show_age": visible})
        assert response.json()["age"] == 26
        assert response.json()["last_name"] == "Иванова"
        public = (await client.get("/api/v1/users/1", headers=other)).json()
        recommendations = (await client.get("/api/v1/recommendations/people", headers=other)).json()
        for profile in (public, recommendations[0]["user"]):
            assert profile["age"] == (26 if visible else None)
            assert profile["position"] == "Разработчик"
            assert profile["last_name"] == "Иванова"
            assert "show_age" not in profile
    response = await client.patch(
        "/api/v1/me", headers=own, json={"last_name": None, "position": None, "age": None}
    )
    assert response.status_code == 200
    assert all(response.json()[field] is None for field in ("last_name", "position", "age"))


@pytest.mark.parametrize(
    "body",
    [
        {"age": 0},
        {"age": 121},
        {"age": 25.5},
        {"age": True},
        {"age": "25"},
        {"show_age": None},
        {"show_age": 1},
        {"show_age": "false"},
        {"last_name": "   "},
        {"last_name": "x" * 101},
        {"last_name": "a\x00b"},
        {"position": ""},
        {"position": "x" * 201},
        {"position": "a\x00b"},
    ],
)
async def test_profile_fields_reject_invalid_values(client, body):
    token = await register(client)
    response = await client.patch(
        "/api/v1/me", headers={"Authorization": f"Bearer {token}"}, json=body
    )
    assert response.status_code == 422
