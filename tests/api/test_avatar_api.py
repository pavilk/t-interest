from io import BytesIO

import pytest
from PIL import Image

from tests.api.test_identity_api import REGISTER, register
from tests.unit.test_avatar_service import photo


async def test_avatar_gallery_lifecycle_and_access(client, users):
    token = await register(client)
    owner = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/api/v1/me/avatar", headers=owner)).json() is None
    first = await client.post(
        "/api/v1/me/avatars", headers=owner, files={"file": ("one.png", photo(), "image/png")}
    )
    assert first.status_code == 201
    first = first.json()
    second = await client.post(
        "/api/v1/me/avatars", headers=owner, files={"file": ("two.png", photo(), "image/png")}
    )
    assert second.status_code == 201
    second = second.json()
    assert (await client.get("/api/v1/me", headers=owner)).json()["avatar"] == second
    other = await client.post(
        "/api/v1/auth/register", json={**REGISTER, "email": "other@example.com"}
    )
    colleague = {"Authorization": "Bearer " + other.json()["access_token"]}
    gallery = (await client.get("/api/v1/users/1/avatars", headers=colleague)).json()
    assert gallery == {"current_avatar": second, "previous_avatars": [first]}
    image = await client.get(first["url"], headers=colleague)
    assert image.status_code == 200
    users.items[1].survey_completed = True
    users.items[2].survey_completed = True
    recommendations = (await client.get("/api/v1/recommendations/people", headers=colleague)).json()
    assert recommendations[0]["user"]["avatar"] == second
    match = (await client.post("/api/v1/matches/1/like", headers=colleague)).json()
    chat = (await client.get(f"/api/v1/chats/{match['chat_id']}", headers=colleague)).json()
    assert chat["peer"]["avatar"] == second
    assert (await client.get("/api/v1/chats", headers=colleague)).json()[0]["peer"][
        "avatar"
    ] == second
    assert image.headers["content-type"] == "image/webp"
    assert image.headers["cache-control"] == "private, no-store"
    assert Image.open(BytesIO(image.content)).size == (480, 480)
    assert (await client.get(first["url"])).status_code == 401
    assert (
        await client.put("/api/v1/me/avatar", headers=colleague, json={"avatar_id": first["id"]})
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/me/avatars/{first['id']}", headers=colleague)
    ).status_code == 404
    assert (
        await client.put("/api/v1/me/avatar", headers=owner, json={"avatar_id": first["id"]})
    ).json() == first
    assert (
        await client.put("/api/v1/me/avatar", headers=owner, json={"avatar_id": None})
    ).json() is None
    assert (
        len((await client.get("/api/v1/users/1/avatars", headers=owner)).json()["previous_avatars"])
        == 2
    )
    await client.put("/api/v1/me/avatar", headers=owner, json={"avatar_id": first["id"]})
    assert (
        await client.delete(f"/api/v1/me/avatars/{first['id']}", headers=owner)
    ).status_code == 204
    assert (await client.get(first["url"], headers=owner)).status_code == 404
    assert (await client.get("/api/v1/me/avatar", headers=owner)).json() is None
    assert (await client.get("/api/v1/users/999/avatars", headers=owner)).status_code == 404


async def test_avatar_validation_and_limit(client):
    token = await register(client)
    headers = {"Authorization": f"Bearer {token}"}
    for _ in range(20):
        response = await client.post(
            "/api/v1/me/avatars", headers=headers, files={"file": ("a.png", photo())}
        )
        assert response.status_code == 201
    current = (await client.get("/api/v1/me/avatar", headers=headers)).json()
    assert (
        await client.post("/api/v1/me/avatars", headers=headers, files={"file": ("a.png", photo())})
    ).status_code == 409
    assert (
        await client.post(
            "/api/v1/me/avatars", headers=headers, files={"file": ("bad.png", b"invalid")}
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/me/avatars",
            headers=headers,
            files={"file": ("big.png", b"x" * (5 * 1024 * 1024 + 1))},
        )
    ).status_code == 413
    assert (await client.get("/api/v1/me/avatar", headers=headers)).json() == current
    assert (
        await client.post("/api/v1/me/avatars", headers=headers, content=b"x" * (6 * 1024 * 1024))
    ).status_code == 413


@pytest.mark.parametrize("body", [{"name": "   "}, {"name": "a\u0000"}, {"about": "a\u0000"}])
async def test_profile_rejects_invalid_text(client, body):
    token = await register(client)
    response = await client.patch(
        "/api/v1/me", headers={"Authorization": f"Bearer {token}"}, json=body
    )
    assert response.status_code == 422


async def test_chunked_upload_size_limit(client):
    token = await register(client)

    async def chunks():
        for _ in range(6):
            yield b"x" * (1024 * 1024)

    response = await client.post(
        "/api/v1/me/avatars", headers={"Authorization": f"Bearer {token}"}, content=chunks()
    )
    assert response.status_code == 413


@pytest.mark.parametrize("prefix", ["", "/mounted"])
async def test_group_change_body_limit_is_applied_before_multipart_parsing(prefix):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.upload_limit import AvatarUploadLimit

    app = FastAPI()
    app.add_middleware(AvatarUploadLimit)

    @app.post("/api/v1/groups/{group_id}/changes", status_code=204)
    async def accept_upload(group_id: str) -> None:
        pass

    if prefix:
        mounted = FastAPI()
        mounted.mount(prefix, app)
        app = mounted

    async def chunks():
        for _ in range(6):
            yield b"x" * (1024 * 1024)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(prefix + "/api/v1/groups/701/changes", content=chunks())
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "avatar_too_large"


@pytest.mark.parametrize("prefix", ["/mounted", "/mounted/nested"])
async def test_upload_body_limit_applies_under_mount(prefix):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app

    app = FastAPI()
    app.mount(prefix, create_app())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            prefix + "/api/v1/me/avatars", content=b"x" * (6 * 1024 * 1024)
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "avatar_too_large"


async def test_upload_body_limit_applies_with_root_path():
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app

    transport = ASGITransport(app=create_app(), root_path="/proxy")
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/proxy/api/v1/me/avatars", content=b"x" * (6 * 1024 * 1024))
    assert response.status_code == 413


async def test_damaged_png_returns_422_and_preserves_current_avatar(client):
    token = await register(client)
    headers = {"Authorization": f"Bearer {token}"}
    response = await client.post(
        "/api/v1/me/avatars", headers=headers, files={"file": ("valid.png", photo(), "image/png")}
    )
    assert response.status_code == 201
    current = response.json()
    response = await client.post(
        "/api/v1/me/avatars",
        headers=headers,
        files={"file": ("broken.png", photo()[:-12], "image/png")},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_avatar"
    assert (await client.get("/api/v1/me/avatar", headers=headers)).json() == current


async def test_swagger_describes_avatar_as_binary_file(client):
    schema = (await client.get("/openapi.json")).json()
    request = schema["paths"]["/api/v1/me/avatars"]["post"]["requestBody"]
    ref = request["content"]["multipart/form-data"]["schema"]["$ref"].rsplit("/", 1)[-1]
    file_schema = schema["components"]["schemas"][ref]["properties"]["file"]
    assert file_schema["type"] == "string"
    assert file_schema.get("format") == "binary"
