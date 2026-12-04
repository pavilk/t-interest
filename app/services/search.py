from app.core.errors import DomainValidationError
from app.repositories.interfaces import SearchRepository
from app.schemas.search import GroupsSearchOut, PeopleSearchOut, SearchOut, SearchType
from app.services.groups import GroupService
from app.services.identity import IdentityService


class SearchService:
    def __init__(
        self, search: SearchRepository, identity: IdentityService, groups: GroupService
    ) -> None:
        self._search = search
        self._identity = identity
        self._groups = groups

    async def search(self, query: str, kind: SearchType, viewer_id: int) -> SearchOut:
        query = query.strip()
        if len(query) < 2 or "\x00" in query:
            raise DomainValidationError(
                "validation_error", "Поисковая строка должна содержать минимум 2 символа без U+0000"
            )
        if kind == "people":
            ids = await self._search.find_people(query, viewer_id)
            profiles = await self._identity.get_public_profiles(ids)
            return PeopleSearchOut(
                type="people", items=[profiles[uid] for uid in ids if uid in profiles]
            )
        groups = await self._search.find_groups(query)
        return GroupsSearchOut(type="groups", items=await self._groups.get_cards(groups, viewer_id))
