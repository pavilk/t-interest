from unittest.mock import AsyncMock

import pytest

from app.core.errors import DomainValidationError
from app.schemas.user import OfficeOut, PublicIdentityOut
from app.services.search import SearchService


@pytest.mark.parametrize("query", ["", " ", " а ", "ab\x00cd"])
async def test_invalid_query_does_not_read_repository(query):
    repo = AsyncMock()
    service = SearchService(repo, AsyncMock(), AsyncMock())
    with pytest.raises(DomainValidationError) as exc:
        await service.search(query, "people", 1)
    assert exc.value.code == "validation_error"
    repo.find_people.assert_not_called()


async def test_people_are_loaded_in_repository_order_and_missing_profiles_are_omitted():
    repo = AsyncMock()
    repo.find_people.return_value = [3, 2, 4]
    identity = AsyncMock()

    def card(uid):
        return PublicIdentityOut(
            id=uid,
            name="Вымышленный",
            last_name=None,
            position=None,
            age=None,
            about=None,
            office=OfficeOut(id=1, name="Тест", city="Тест"),
        )

    identity.get_public_profiles.return_value = {2: card(2), 3: card(3)}
    service = SearchService(repo, identity, AsyncMock())
    result = await service.search("  ан  ", "people", 1)
    repo.find_people.assert_awaited_once_with("ан", 1)
    identity.get_public_profiles.assert_awaited_once_with([3, 2, 4])
    assert result.type == "people"
    assert [item.id for item in result.items] == [3, 2]


async def test_group_cards_are_loaded_in_one_batch():
    repo, groups = AsyncMock(), AsyncMock()
    repo.find_groups.return_value = []
    groups.get_cards.return_value = []
    result = await SearchService(repo, AsyncMock(), groups).search("  спорт ", "groups", 7)
    repo.find_groups.assert_awaited_once_with("спорт")
    groups.get_cards.assert_awaited_once_with([], 7)
    assert result.type == "groups" and result.items == []
