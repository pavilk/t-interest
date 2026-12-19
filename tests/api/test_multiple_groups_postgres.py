import asyncio

import pytest
from sqlalchemy import text

from tests.api.test_shared_primary_postgres import setup_client, third_user

pytestmark = pytest.mark.postgres


async def create_group(client, headers, name, interest_id=11):
    response = await client.post(
        "/api/v1/groups", headers=headers, json={"name": name, "interest_ids": [interest_id]}
    )
    assert response.status_code == 201, response.text
    card = response.json()
    assert card["status"] == "pending" and card["interest"]["id"] == interest_id
    return card["id"]


async def approve(client, headers, group_id):
    response = await client.post(f"/api/v1/moderation/groups/{group_id}/approve", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"


async def group_card(client, headers, group_id):
    response = await client.get(f"/api/v1/groups/{group_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_two_pending_groups_share_primary_interest(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        third = await third_user(pg_data, settings)
        first = await create_group(client, headers[0], "Morning runners")
        second = await create_group(client, third, "Evening runners")
        assert first != second
        queue = await client.get("/api/v1/moderation/groups", headers=headers[1])
        assert {card["id"] for card in queue.json()} == {first, second}


async def test_two_approved_groups_share_primary_interest(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        third = await third_user(pg_data, settings)
        first = await create_group(client, headers[0], "Morning runners")
        await approve(client, headers[1], first)
        second = await create_group(client, third, "Evening runners")
        await approve(client, headers[1], second)
        assert first != second
        assert (await group_card(client, headers[0], first))["status"] == "approved"
        assert (await group_card(client, third, second))["status"] == "approved"


async def test_same_author_can_create_two_groups(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        first = await create_group(client, headers[0], "Running club")
        second = await create_group(client, headers[0], "Running club")
        assert first != second
        await approve(client, headers[1], first)
        await approve(client, headers[1], second)
        first_card = await group_card(client, headers[0], first)
        second_card = await group_card(client, headers[0], second)
        assert first_card["my_role"] == second_card["my_role"] == "owner"
        assert first_card["chat_id"] != second_card["chat_id"]


async def test_concurrent_group_creation_same_interest(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        third = await third_user(pg_data, settings)
        first, second = await asyncio.wait_for(
            asyncio.gather(
                create_group(client, headers[0], "Morning runners"),
                create_group(client, third, "Evening runners"),
            ),
            10,
        )
        assert first != second
        await asyncio.wait_for(
            asyncio.gather(approve(client, headers[1], first), approve(client, headers[1], second)),
            10,
        )
        assert (await group_card(client, headers[0], first))["chat_id"] != (
            await group_card(client, third, second)
        )["chat_id"]


async def test_group_change_can_use_another_groups_primary_interest(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        first = await create_group(client, headers[0], "Morning runners")
        second = await create_group(client, headers[0], "Swimming club", interest_id=12)
        await approve(client, headers[1], first)
        await approve(client, headers[1], second)
        change = await client.post(
            f"/api/v1/groups/{second}/changes",
            headers=headers[0],
            data={"name": "Evening runners", "interest_ids": "11", "expected_version": 0},
        )
        assert change.status_code == 201, change.text
        response = await client.post(
            f"/api/v1/moderation/group-changes/{change.json()['id']}/approve", headers=headers[1]
        )
        assert response.status_code == 200, response.text
        first_card = await group_card(client, headers[0], first)
        second_card = await group_card(client, headers[0], second)
        assert first_card["interest"]["id"] == second_card["interest"]["id"] == 11
        assert (first_card["name"], first_card["version"]) == ("Morning runners", 0)
        assert (second_card["name"], second_card["version"]) == ("Evening runners", 1)


async def test_same_interest_groups_have_isolated_chats_and_members(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        third = await third_user(pg_data, settings)
        first = await create_group(client, headers[0], "Morning runners")
        second = await create_group(client, third, "Evening runners")
        await approve(client, headers[1], first)
        await approve(client, headers[1], second)
        first_chat = (await group_card(client, headers[0], first))["chat_id"]
        second_chat = (await group_card(client, third, second))["chat_id"]
        assert first_chat != second_chat
        assert (await client.post(f"/api/v1/groups/{first}/join", headers=headers[1])).json()[
            "chat_id"
        ] == first_chat
        assert (await group_card(client, headers[1], first))["members_count"] == 2
        second_card = await group_card(client, headers[1], second)
        assert second_card["members_count"] == 1 and not second_card["is_member"]
        sent = await client.post(
            f"/api/v1/chats/{first_chat}/messages", headers=headers[0], json={"text": "Our run"}
        )
        assert sent.status_code == 201, sent.text
        assert (
            await client.get(f"/api/v1/chats/{first_chat}/messages", headers=third)
        ).status_code == 404
        assert (await client.get(f"/api/v1/chats/{second_chat}/messages", headers=third)).json()[
            "items"
        ] == []


async def test_closing_one_group_preserves_other(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        first = await create_group(client, headers[0], "Morning runners")
        second = await create_group(client, headers[0], "Evening runners")
        await approve(client, headers[1], first)
        await approve(client, headers[1], second)
        second_chat = (await group_card(client, headers[0], second))["chat_id"]
        sent = await client.post(
            f"/api/v1/chats/{second_chat}/messages", headers=headers[0], json={"text": "Still here"}
        )
        assert sent.status_code == 201, sent.text
        assert (
            await client.post(f"/api/v1/groups/{first}/close", headers=headers[0])
        ).status_code == 204
        assert (await client.get(f"/api/v1/groups/{first}", headers=headers[0])).status_code == 404
        assert (await group_card(client, headers[0], second))["status"] == "approved"
        history = await client.get(f"/api/v1/chats/{second_chat}/messages", headers=headers[0])
        assert [message["text"] for message in history.json()["items"]] == ["Still here"]


async def test_same_interest_groups_are_both_discoverable(pg_data, settings, monkeypatch):
    async with setup_client(pg_data, settings, monkeypatch) as (client, headers):
        async with pg_data.begin() as session:
            await session.execute(
                text("INSERT INTO user_interests (user_id, interest_id) VALUES (2, 11)")
            )
        first = await create_group(client, headers[0], "Morning runners")
        second = await create_group(client, headers[0], "Evening runners")
        await approve(client, headers[1], first)
        await approve(client, headers[1], second)
        search = await client.get(
            "/api/v1/search", headers=headers[1], params={"type": "groups", "q": "Бег"}
        )
        assert [card["id"] for card in search.json()["items"]] == [first, second]
        path = "/api/v1/recommendations/groups"
        assert [card["id"] for card in (await client.get(path, headers=headers[1])).json()] == [
            first,
            second,
        ]
        assert (
            await client.post(f"/api/v1/groups/{first}/join", headers=headers[1])
        ).status_code == 200
        assert [card["id"] for card in (await client.get(path, headers=headers[1])).json()] == [
            second
        ]
