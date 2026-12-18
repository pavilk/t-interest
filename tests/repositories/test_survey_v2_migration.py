import pytest
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.models import AnswerOption, Interest, Question, UserAnswer, UserInterest

pytestmark = pytest.mark.postgres


async def migrate(session: AsyncSession, target: str, *, down: bool = False) -> None:
    connection = await session.connection()

    def run(sync_connection):
        config = Config("alembic.ini")
        config.attributes["connection"] = sync_connection
        (command.downgrade if down else command.upgrade)(config, target)

    await connection.run_sync(run)


@pytest.fixture
async def v2_factory(pg_factory):
    # Historical v2 migration tests intentionally run against the last v2 revision.
    async with pg_factory.begin() as session:
        await migrate(session, "a739f6d21c08", down=True)
        await session.execute(
            text("INSERT INTO offices(id,city,name) VALUES(1,'Вымышленный город','Fixture')")
        )
    return pg_factory


async def test_frozen_v2_catalogue_is_consistent(v2_factory):
    async with v2_factory.begin() as session:
        questions = list((await session.scalars(select(Question).order_by(Question.order))).all())
        assert len(questions) == 10
        assert len({q.code for q in questions}) == 10
        assert len([q for q in questions if q.is_required]) == 8
        assert questions[0].text == "Что тебе интересно?"
        assert [
            o.text
            for o in (
                await session.scalars(
                    select(AnswerOption)
                    .where(AnswerOption.question_id == questions[0].id)
                    .order_by(AnswerOption.order)
                )
            ).all()
        ] == [
            "Спорт",
            "Культура и искусство",
            "Экология",
            "Животные",
            "Отдых",
            "Настольные игры",
            "Технологии",
            "Другое",
        ]
        assert len((await session.scalars(select(Interest))).all()) == 20


async def test_category_links_upgrade_and_rollback_preserve_existing_answers(v2_factory):
    async with v2_factory.begin() as session:
        await migrate(session, "b762e95c1a83", down=True)
        await session.execute(text("INSERT INTO offices(id,city,name) VALUES(50,'Test','Test')"))
        await session.execute(
            text("""
            INSERT INTO users(id,email,password_hash,name,office_id,survey_completed)
            VALUES(50,'category@example.com','unused','Category',50,true)
            """)
        )
        answer_id = await session.scalar(
            text("""
            INSERT INTO user_answers(user_id,question_id,option_id)
            SELECT 50,q.id,o.id FROM questions q JOIN answer_options o ON o.question_id=q.id
            WHERE q.code='v2_directions' AND o.text='Технологии' RETURNING id
            """)
        )
        selected_category = text("""
            SELECT i.name FROM user_answers a
            JOIN answer_options o ON o.id=a.option_id
            JOIN interests i ON i.id=o.category_interest_id
            WHERE a.id=:answer_id
        """)
        for _ in range(2):
            await migrate(session, "a739f6d21c08")
            assert await session.scalar(selected_category, {"answer_id": answer_id}) == "Технологии"
            assert (
                await session.scalar(
                    text(
                        "SELECT count(*) FROM answer_options WHERE category_interest_id IS NOT NULL"
                    )
                )
                == 7
            )
            await migrate(session, "b762e95c1a83", down=True)
            assert (
                await session.scalar(
                    text("SELECT id FROM user_answers WHERE id=:answer_id"),
                    {"answer_id": answer_id},
                )
                == answer_id
            )
            assert (
                await session.scalar(text("SELECT survey_completed FROM users WHERE id=50")) is True
            )


async def test_upgrade_preserves_legacy_answers_and_completion(v2_factory):
    async with v2_factory.begin() as session:
        await migrate(session, "5f3ad79d9033", down=True)
        await session.execute(
            text("""
            INSERT INTO offices(id, city, name) VALUES(50, 'Test', 'Test');
        """)
        )
        await session.execute(
            text("""
            INSERT INTO users(id,email,password_hash,name,office_id,survey_completed)
            VALUES(50,'old@example.com','unused','Old',50,true)
        """)
        )
        await session.execute(
            text("""
            INSERT INTO interests(id,name,parent_id) VALUES(100,'Спорт',NULL),
            (101,'Бег',100),(110,'Искусство',NULL),(111,'Музыка',110)
        """)
        )
        await session.execute(
            text("""
            INSERT INTO questions(id,text,type,"order",is_active) VALUES
            (100,'Какой формат знакомства вам удобнее?','single',1,true),
            (101,'Какие занятия вам интересны?','multi',2,true),
            (102,'Какие ещё увлечения вы хотите указать?','text',3,false)
        """)
        )
        await session.execute(
            text("""
            INSERT INTO answer_options(id,question_id,text,"order",interest_id)
            VALUES(100,101,'Бег',1,101)
        """)
        )
        await session.execute(
            text("""
            INSERT INTO user_answers(user_id,question_id,option_id) VALUES(50,101,100)
        """)
        )
        await session.execute(text("INSERT INTO user_interests VALUES(50,101)"))
        await migrate(session, "a739f6d21c08")
    async with v2_factory.begin() as session:
        assert await session.scalar(text("SELECT survey_completed FROM users WHERE id=50")) is True
        assert len((await session.scalars(select(UserAnswer))).all()) == 1
        assert (await session.scalars(select(UserInterest))).all() == []
        assert not (await session.get(Question, 101)).is_active
        assert (await session.get(Interest, 110)).name == "Культура и искусство"
        assert (await session.get(Interest, 101)).name == "Бег"
        await migrate(session, "5f3ad79d9033", down=True)
        assert (
            await session.execute(text("SELECT is_active FROM questions WHERE id=100"))
        ).scalar()
        assert not (
            await session.execute(text("SELECT is_active FROM questions WHERE id=102"))
        ).scalar()
        assert (
            await session.execute(text("SELECT name FROM interests WHERE id=110"))
        ).scalar() == "Искусство"
        assert (
            await session.execute(text("SELECT interest_id FROM user_interests"))
        ).scalar() == 101
        await migrate(session, "a739f6d21c08")


async def test_downgrade_refuses_to_delete_v2_answers(v2_factory):
    async with v2_factory.begin() as session:
        office = (await session.execute(text("SELECT id FROM offices LIMIT 1"))).scalar_one()
        user_id = await session.scalar(
            text("""
                INSERT INTO users(email,name,password_hash,office_id)
                VALUES('new@example.com','New','unused',:office) RETURNING id
            """),
            {"office": office},
        )
        question = (
            await session.scalars(select(Question).where(Question.code == "v2_about"))
        ).one()
        session.add(UserAnswer(user_id=user_id, question_id=question.id, text_value="Keep me"))
    async with v2_factory.begin() as session:
        with pytest.raises(RuntimeError, match="restore a backup"):
            await migrate(session, "5f3ad79d9033", down=True)
    async with v2_factory() as session:
        assert (await session.scalars(select(UserAnswer.text_value))).one() == "Keep me"


async def test_unexpected_active_question_aborts_upgrade(v2_factory):
    async with v2_factory.begin() as session:
        await migrate(session, "5f3ad79d9033", down=True)
        await session.execute(
            text("""
            INSERT INTO questions(text,type,"order") VALUES('Custom','multi',1)
        """)
        )
    with pytest.raises(RuntimeError, match="Unexpected"):
        async with v2_factory.begin() as session:
            await migrate(session, "a739f6d21c08")
    async with v2_factory() as session:
        assert (await session.execute(text("SELECT text FROM questions"))).scalar_one() == "Custom"


@pytest.mark.parametrize("usage", ["changed_configuration", "group"])
async def test_downgrade_protects_changed_catalogue_and_groups(v2_factory, usage):
    async with v2_factory.begin() as session:
        if usage == "changed_configuration":
            await session.execute(
                text("UPDATE questions SET is_active=false WHERE code='v2_about'")
            )
        else:
            user_id = await session.scalar(
                text("""
                    INSERT INTO users(email,name,password_hash,office_id)
                    VALUES('owner@example.com','Owner','unused',1) RETURNING id
                """)
            )
            leaf = (
                await session.scalars(select(Interest).where(Interest.name == "Волейбол"))
            ).one()
            await session.execute(
                text("""
                INSERT INTO groups(name,description,interest_id,created_by,status)
                VALUES('Test group','Test',:interest,:user,'pending')
            """),
                {"interest": leaf.id, "user": user_id},
            )
    async with v2_factory.begin() as session:
        with pytest.raises(RuntimeError, match="restore a backup"):
            await migrate(session, "5f3ad79d9033", down=True)
    async with v2_factory() as session:
        assert len((await session.scalars(select(Question))).all()) == 10


@pytest.mark.parametrize("conflict", ["duplicate_art", "unapproved_interest"])
async def test_interest_conflict_rolls_back_catalogue_upgrade(v2_factory, conflict):
    async with v2_factory.begin() as session:
        await migrate(session, "5f3ad79d9033", down=True)
        if conflict == "duplicate_art":
            await session.execute(
                text("""
                INSERT INTO interests(name,is_approved)
                VALUES('Искусство',true),('Культура и искусство',true)
            """)
            )
        else:
            await session.execute(
                text("INSERT INTO interests(name,is_approved) VALUES('Спорт',false)")
            )
    with pytest.raises(RuntimeError, match="Unexpected"):
        async with v2_factory.begin() as session:
            await migrate(session, "a739f6d21c08")
    async with v2_factory() as session:
        assert (await session.execute(text("SELECT count(*) FROM questions"))).scalar_one() == 0


async def test_downgrade_preserves_legacy_question_changed_after_upgrade(v2_factory):
    async with v2_factory.begin() as session:
        await migrate(session, "5f3ad79d9033", down=True)
        legacy_id = (
            await session.execute(
                text("""
            INSERT INTO questions(text,type,"order",is_active)
            VALUES('Какие ещё увлечения вы хотите указать?','text',3,false) RETURNING id
        """)
            )
        ).scalar_one()
        await migrate(session, "a739f6d21c08")
        await session.execute(
            text("UPDATE questions SET is_active=true WHERE id=:id"), {"id": legacy_id}
        )
    async with v2_factory.begin() as session:
        with pytest.raises(RuntimeError, match="restore a backup"):
            await migrate(session, "91d04c247b51", down=True)
    async with v2_factory() as session:
        assert (
            await session.execute(
                text("SELECT is_active FROM questions WHERE id=:id"), {"id": legacy_id}
            )
        ).scalar_one() is True
