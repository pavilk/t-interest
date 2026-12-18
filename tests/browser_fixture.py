"""Prepare fictional browser-test data in a new random schema of a dedicated local DB.

Run only with an explicit TEST_DATABASE_URL whose database ends in _browser_test.
Point the local API at that same URL afterwards. Never uses application settings.
"""

import asyncio
import json
import os
import re
from uuid import uuid4

from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.core.security import hash_password
from app.models import User, UserInterest, UserRole
from tests.postgres import populate

PASSWORD = "fictional-browser-password-123"


async def prepare() -> dict[str, object]:
    raw = os.environ["TEST_DATABASE_URL"]
    url = make_url(raw)
    database = url.database or ""
    if (
        url.get_backend_name() != "postgresql"
        or url.host not in {"localhost", "127.0.0.1", "::1"}
        or not re.fullmatch(r"[a-z0-9_]+_browser_test", database)
    ):
        raise RuntimeError("Use a dedicated local *_browser_test database")
    schema = "browser_" + uuid4().hex
    admin = create_async_engine(raw, hide_parameters=True)
    engine = create_async_engine(
        raw, hide_parameters=True, connect_args={"server_settings": {"search_path": schema}}
    )
    try:
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.execute(
                text(f'ALTER DATABASE "{database}" SET search_path TO "{schema}"')
            )
            await connection.execute(text(f"ALTER DATABASE \"{database}\" SET timezone TO 'UTC'"))
        async with engine.begin() as connection:

            def migrate(connection):
                config = Config("alembic.ini")
                config.attributes["connection"] = connection
                command.upgrade(config, "head")

            await connection.run_sync(migrate)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        await populate(factory)
        password_hash = hash_password(PASSWORD)
        async with factory.begin() as session:
            for uid, name, email, role in (
                (1, "Владелец", "owner@example.com", UserRole.USER),
                (2, "Модератор", "moderator@example.com", UserRole.MODERATOR),
            ):
                user = await session.get(User, uid)
                assert user is not None
                user.name, user.last_name, user.email = name, "Тестовый", email
                user.role, user.password_hash, user.survey_completed = role, password_hash, True
            session.add(
                User(
                    id=3,
                    name="Участник",
                    last_name="Тестовый",
                    email="peer@example.com",
                    password_hash=password_hash,
                    office_id=1,
                    survey_completed=True,
                    role=UserRole.USER,
                )
            )
            await session.flush()
            session.add_all([UserInterest(user_id=uid, interest_id=11) for uid in (1, 3)])
        return {"schema": schema, "users": [1, 2, 3], "interests": [11, 12]}
    finally:
        await engine.dispose()
        await admin.dispose()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(prepare())))
