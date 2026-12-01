import pytest

from app.models import AnswerOption, Interest, Question, QuestionType, UserAnswer
from tests.api.test_identity_api import REGISTER, register


@pytest.mark.parametrize("path", ["/api/v1/users/1", "/api/v1/me/interests"])
async def test_profile_reads_require_auth(client, path):
    assert (await client.get(path)).status_code == 401


async def test_public_profile_has_only_public_fields(client, users, interests, surveys):
    token = await register(client)
    headers = {"Authorization": f"Bearer {token}"}
    response = await client.post(
        "/api/v1/auth/register", json={**REGISTER, "email": "other@example.com", "name": "Коллега"}
    )
    assert response.status_code == 201
    interests.items[10] = Interest(id=10, name="Спорт", parent_id=None, is_approved=True)
    interests.items[11] = Interest(id=11, name="Бег", parent_id=10, is_approved=True)
    interests.items[12] = Interest(id=12, name="Скрытый", parent_id=10, is_approved=False)
    interests.user_interests[2] = {11, 12}
    surveys.questions = [
        Question(id=1, text="О себе", type=QuestionType.TEXT, order=1, is_active=True),
        Question(id=2, text="Архив", type=QuestionType.TEXT, order=2, is_active=False),
    ]
    surveys.answers = [
        UserAnswer(user_id=2, question_id=1, text_value="Текст анкеты"),
        UserAnswer(user_id=2, question_id=2, text_value="Архивный текст"),
    ]
    response = await client.get("/api/v1/users/2", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "id",
        "name",
        "last_name",
        "position",
        "age",
        "about",
        "office",
        "avatar",
        "interests",
        "free_answers",
    }
    assert body["name"] == "Коллега"
    assert body["interests"] == [{"id": 11, "name": "Бег"}]
    assert body["free_answers"] == [
        {"question_id": 1, "question_text": "О себе", "text_value": "Текст анкеты"}
    ]
    assert (await client.get("/api/v1/users/1", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/users/999", headers=headers)).json()["error"][
        "code"
    ] == "user_not_found"
    assert (await client.get("/api/v1/users/2147483648", headers=headers)).status_code == 422


async def test_my_interests_include_explicit_categories(client, interests, surveys):
    token = await register(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/api/v1/me/interests", headers=headers)).json() == {
        "interests": [],
        "categories": [],
    }
    interests.items[10] = Interest(id=10, name="Спорт", parent_id=None, is_approved=True)
    surveys.questions = [
        Question(
            id=1,
            code="v2_directions",
            text="Направления",
            type=QuestionType.MULTI,
            order=1,
            is_active=True,
        )
    ]
    surveys.options = [AnswerOption(id=1, question_id=1, category_interest_id=10)]
    surveys.answers = [UserAnswer(user_id=1, question_id=1, option_id=1)]
    assert (await client.get("/api/v1/me/interests", headers=headers)).json() == {
        "interests": [],
        "categories": [{"id": 10, "name": "Спорт"}],
    }


async def test_change_password_requires_auth(client):
    response = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "old-password", "new_password": "new-password"},
    )
    assert response.status_code == 401


@pytest.mark.parametrize(
    "new_password", ["new-password-123", "  новый🔐пароль  "], ids=["ascii", "unicode-spaces"]
)
async def test_change_password_checks_old_password_and_updates_login(client, users, new_password):
    token = await register(client)
    headers = {"Authorization": f"Bearer {token}"}
    old_hash = users.items[1].password_hash
    data = {"current_password": "wrong-password", "new_password": new_password}
    response = await client.post("/api/v1/auth/change-password", headers=headers, json=data)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_current_password"
    assert users.items[1].password_hash == old_hash
    data["current_password"] = REGISTER["password"]
    response = await client.post("/api/v1/auth/change-password", headers=headers, json=data)
    assert response.status_code == 204
    assert response.content == b""
    assert users.items[1].password_hash != old_hash
    assert users.items[1].password_hash != data["new_password"]
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": REGISTER["email"], "password": REGISTER["password"]},
        )
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": REGISTER["email"], "password": data["new_password"]},
        )
    ).status_code == 200
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200


@pytest.mark.parametrize("password", ["Qx7#zPw", "x" * 129])
async def test_change_password_validation_does_not_echo_password(client, password):
    token = await register(client)
    response = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": REGISTER["password"], "new_password": password},
    )
    assert response.status_code == 422
    assert password not in response.text


@pytest.mark.parametrize("field", ["current_password", "new_password"])
async def test_change_password_rejects_invalid_unicode(client, users, field):
    import json

    token = await register(client)
    old_hash = users.items[1].password_hash
    data = {"current_password": REGISTER["password"], "new_password": "replacement-password"}
    data[field] = "malformed" + chr(0xD800)
    response = await client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        content=json.dumps(data),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert "malformed" not in response.text
    assert users.items[1].password_hash == old_hash
