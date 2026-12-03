from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core import db
from app.core.config import get_settings
from app.main import create_app
from app.models import UserInterest
from seeds.__main__ import seed

pytestmark = pytest.mark.postgres


@pytest.fixture
async def v3_client(pg_factory, settings, monkeypatch) -> AsyncIterator[AsyncClient]:
    async with pg_factory.begin() as session:
        await seed(session)
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_factory)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_all_branches_and_resubmit_are_atomic(v3_client, pg_factory):
    client = v3_client
    registered = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "branches@example.com",
            "password": "survey-v2-test-password",
            "name": "Branches",
            "office_id": 1,
        },
    )
    assert registered.status_code == 201
    headers = {"Authorization": "Bearer " + registered.json()["access_token"]}
    survey = (await client.get("/api/v1/survey", headers=headers)).json()
    questions = {q["code"]: q for q in survey}
    options = {(q["code"], o["text"]): o for q in survey for o in q["options"]}

    def choice(code, *labels):
        return {
            "question_id": questions[code]["id"],
            "option_ids": [options[(code, label)]["id"] for label in labels],
        }

    def free(code, value):
        return {"question_id": questions[code]["id"], "text_value": value}

    assert len(survey) == 36
    full = [choice("v3_directions", *(o["text"] for o in questions["v3_directions"]["options"]))]
    expected_interests = set()
    for question in survey[1:]:
        code = question["code"]
        if question["type"] == "multi":
            first = question["options"][0]
            full.append(choice(code, first["text"], "Другое"))
            expected_interests.add(first["interest_id"])
        else:
            full.append(free(code, "Вымышленный текст"))
    # Request order must not determine whether a condition is satisfied.
    response = await client.put("/api/v1/survey/answers", headers=headers, json=full[::-1])
    assert response.status_code == 200
    assert response.json()["survey_completed"] is True
    assert response.json()["about"] is None
    async with pg_factory() as session:
        actual = set((await session.scalars(select(UserInterest.interest_id))).all())
        assert actual == expected_interests
    saved = (await client.get("/api/v1/survey/answers", headers=headers)).json()
    invalid = [choice("v3_directions", "Экология и растения"), free("v3_sport_other", "Hidden")]
    response = await client.put("/api/v1/survey/answers", headers=headers, json=invalid)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "question_not_applicable"
    assert (await client.get("/api/v1/survey/answers", headers=headers)).json() == saved
    missing = [choice("v3_directions", "Экология и растения")]
    response = await client.put("/api/v1/survey/answers", headers=headers, json=missing)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "required_question_missing"
    changed = [
        choice("v3_directions", "Экология и растения"),
        choice("v3_ecology", "Комнатные растения"),
    ]
    response = await client.put("/api/v1/survey/answers", headers=headers, json=changed)
    assert response.status_code == 200
    result = (await client.get("/api/v1/survey/answers", headers=headers)).json()
    assert len(result) == 2 and result[0]["question_id"] == questions["v3_directions"]["id"]
    async with pg_factory() as session:
        assert set((await session.scalars(select(UserInterest.interest_id))).all()) == {
            options[("v3_ecology", "Комнатные растения")]["interest_id"]
        }
        await seed(session)
    assert (await client.get("/api/v1/survey/answers", headers=headers)).json() == result
