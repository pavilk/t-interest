from fastapi import APIRouter

from app.core.deps import SearchServiceDep, SurveyCompletedUser
from app.schemas.errors import error_responses
from app.schemas.search import SearchOut, SearchType

router = APIRouter(tags=["search"], responses=error_responses(401, 403, 422))


@router.get("/search", response_model=SearchOut)
async def search(
    q: str, type: SearchType, user: SurveyCompletedUser, service: SearchServiceDep
) -> SearchOut:
    return await service.search(q, type, user.id)
