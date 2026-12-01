from app.core.errors import NotFoundError
from app.schemas.survey import MatchingInterests
from app.schemas.user import PublicProfile
from app.services.identity import IdentityService
from app.services.survey import SurveyService


class ProfileService:
    def __init__(self, identity: IdentityService, survey: SurveyService) -> None:
        self._identity = identity
        self._survey = survey

    async def get_public_profile(self, user_id: int) -> PublicProfile:
        identities = await self._identity.get_public_profiles([user_id])
        identity = identities.get(user_id)
        if identity is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        interests = await self._survey.get_matching_interests([user_id])
        answers = await self._survey.get_free_answers([user_id])
        return PublicProfile(
            **identity.model_dump(),
            interests=interests[user_id].interests,
            free_answers=answers[user_id],
        )

    async def get_interests(self, user_id: int) -> MatchingInterests:
        return (await self._survey.get_matching_interests([user_id]))[user_id]
