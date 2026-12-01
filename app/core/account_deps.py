from typing import Annotated

from fastapi import Depends

from app.core.deps import ChatEventsDep, SessionDep, UserRepositoryDep
from app.repositories.account import AccountRepository, SqlAccountRepository
from app.services.account import AccountService


def get_account_repository(session: SessionDep) -> AccountRepository:
    return SqlAccountRepository(session)


AccountRepositoryDep = Annotated[AccountRepository, Depends(get_account_repository)]


def get_account_service(
    users: UserRepositoryDep, accounts: AccountRepositoryDep, events: ChatEventsDep
) -> AccountService:
    return AccountService(users, accounts, events)


AccountServiceDep = Annotated[AccountService, Depends(get_account_service)]
