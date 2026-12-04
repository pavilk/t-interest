import asyncio
import runpy

import pytest
from sqlalchemy import event, select, text

from app.models import AnswerOption, Interest, Question, UserAnswer
from app.repositories.survey import SqlSurveyRepository
from seeds.__main__ import seed
from seeds.data import INTERESTS, QUESTIONS
from tests.repositories.test_survey_v2_migration import migrate

pytestmark = pytest.mark.postgres
OLD_HEAD = "a739f6d21c08"


async def test_v3_preserves_swimming_from_standard_legacy_seeds(pg_factory):
    async with pg_factory.begin() as session:
        await migrate(session, "5f3ad79d9033", down=True)
        await add_user(session)
        sport = await session.scalar(
            text("INSERT INTO interests(name) VALUES('Спорт') RETURNING id")
        )
        swimming = await session.scalar(
            text("INSERT INTO interests(name,parent_id) VALUES('Плавание',:sport) RETURNING id"),
            {"sport": sport},
        )
        question = await session.scalar(
            text("""
            INSERT INTO questions(text,type,"order",is_active)
            VALUES('Какие занятия вам интересны?','multi',2,true) RETURNING id
        """)
        )
        option = await session.scalar(
            text("""
            INSERT INTO answer_options(question_id,text,"order",interest_id)
            VALUES(:question,'Плавание',1,:interest) RETURNING id
        """),
            {"question": question, "interest": swimming},
        )
        await session.execute(
            text("""
            INSERT INTO user_answers(user_id,question_id,option_id) VALUES(50,:question,:option)
        """),
            {"question": question, "option": option},
        )
        await session.execute(
            text("""
            INSERT INTO groups(name,interest_id,created_by,status)
            VALUES('Вымышленная группа плавания',:interest,50,'approved')
        """),
            {"interest": swimming},
        )
        await migrate(session, OLD_HEAD)
        await migrate(session, "head")
        assert await session.scalar(text("SELECT interest_id FROM groups")) == swimming
        assert (
            await session.scalar(
                text("""
            SELECT o.interest_id FROM answer_options o JOIN questions q ON q.id=o.question_id
            WHERE q.code='v3_sport' AND o.text='Плавание'
        """)
            )
            == swimming
        )
        assert await session.scalar(text("SELECT count(*) FROM user_answers")) == 1
        assert (
            await session.scalar(
                text("SELECT is_active FROM questions WHERE id=:id"), {"id": question}
            )
            is False
        )


async def test_v3_locks_allow_authenticated_reader_to_finish(pg_factory):
    module = runpy.run_path("alembic/versions/2026_12_04_1000-4ea6b079d213_survey_v3_catalogue.py")
    started = asyncio.Event()
    pid = None

    async def lock_catalogue():
        nonlocal pid
        async with pg_factory.begin() as session:
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            started.set()
            connection = await session.connection()
            await connection.run_sync(module["_lock"])

    async with pg_factory() as reader, pg_factory() as observer:
        await reader.execute(text("SELECT id FROM users WHERE id=1"))
        task = asyncio.create_task(lock_catalogue())
        try:
            await started.wait()

            async def waiting():
                while True:
                    state = await observer.scalar(
                        text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"),
                        {"pid": pid},
                    )
                    await observer.rollback()
                    if state == "Lock":
                        return
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(waiting(), timeout=10)
            await asyncio.wait_for(
                reader.execute(text("SELECT id FROM questions WHERE is_active")), timeout=5
            )
            await reader.commit()
            await asyncio.wait_for(task, timeout=10)
        finally:
            await reader.rollback()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("change", ["archived_option", "active_question"])
async def test_v3_downgrade_rejects_catalogue_additions(pg_factory, change):
    async with pg_factory.begin() as session:
        previous_revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
        if change == "archived_option":
            await session.execute(
                text("""
                INSERT INTO answer_options(question_id,text,"order")
                SELECT id,'Вымышленный вариант',99 FROM questions WHERE code='v2_directions'
            """)
            )
        else:
            await session.execute(
                text("""
                INSERT INTO questions(code,text,type,"order",is_required,is_active,stage)
                VALUES('custom','Вымышленный вопрос','text',99,false,true,3)
            """)
            )
    with pytest.raises(RuntimeError, match="restore a backup"):
        async with pg_factory.begin() as session:
            await migrate(session, OLD_HEAD, down=True)
    async with pg_factory() as session:
        assert (
            await session.scalar(text("SELECT version_num FROM alembic_version"))
            == previous_revision
        )


async def add_user(session):
    await session.execute(text("INSERT INTO offices(id,city,name) VALUES(50,'Test','Test')"))
    await session.execute(
        text("""
        INSERT INTO users(id,email,password_hash,name,office_id,survey_completed)
        VALUES(50,'migration@example.com','unused','Test',50,true)
    """)
    )


async def choose(session, code, label):
    await session.execute(
        text("""
        INSERT INTO user_answers(user_id,question_id,option_id)
        SELECT 50,q.id,o.id FROM questions q JOIN answer_options o ON o.question_id=q.id
        WHERE q.code=:code AND o.text=:label
    """),
        {"code": code, "label": label},
    )


async def free(session, code, value):
    await session.execute(
        text("""
        INSERT INTO user_answers(user_id,question_id,text_value)
        SELECT 50,id,:value FROM questions WHERE code=:code
    """),
        {"code": code, "value": value},
    )


async def selections(session):
    return set(
        (
            await session.execute(
                text("""
        SELECT q.code,o.text FROM user_answers a JOIN questions q ON q.id=a.question_id
        JOIN answer_options o ON o.id=a.option_id WHERE q.is_active
    """)
            )
        ).all()
    )


async def test_v3_frozen_catalogue_and_seed_match(pg_factory):
    async with pg_factory.begin() as session:
        questions = (
            await session.scalars(
                select(Question).where(Question.is_active).order_by(Question.order)
            )
        ).all()
        assert [q.code for q in questions] == [q[0] for q in QUESTIONS]
        assert len(questions) == 36
        by_id = {q.id: q.code for q in questions}
        options = (
            await session.scalars(
                select(AnswerOption)
                .where(AnswerOption.question_id.in_(by_id))
                .order_by(AnswerOption.order)
            )
        ).all()
        option_keys = {o.id: (by_id[o.question_id], o.text) for o in options}
        interests = {i.id: i for i in (await session.scalars(select(Interest))).all()}
        for question, expected in zip(questions, QUESTIONS, strict=True):
            code, label, kind, stage, required, trigger, choices = expected
            assert (question.text, question.type, question.stage, question.is_required) == (
                label,
                kind,
                stage,
                required,
            )
            assert option_keys.get(question.show_if_option_id) == trigger
            actual = [o for o in options if o.question_id == question.id]
            assert [o.text for o in actual] == [o[0] for o in choices]
            for option, (_, leaf) in zip(actual, choices, strict=True):
                if leaf:
                    interest = interests[option.interest_id]
                    assert (interests[interest.parent_id].name, interest.name) == leaf
                else:
                    assert option.interest_id is None
                category = interests.get(option.category_interest_id)
                assert (category.name if category else None) == (
                    option.text if code == "v3_directions" and option.text in INTERESTS else None
                )
        before = [(q.id, q.code) for q in questions]
        await seed(session)
        await seed(session)
        after = (
            await session.execute(
                select(Question.id, Question.code)
                .where(Question.is_active)
                .order_by(Question.order)
            )
        ).all()
        assert after == before


async def test_v3_transfers_answers_and_preserves_originals_and_ids(pg_factory):
    async with pg_factory.begin() as session:
        await migrate(session, OLD_HEAD, down=True)
        await add_user(session)
        for label in [
            "Спорт",
            "Культура и искусство",
            "Экология",
            "Животные",
            "Отдых",
            "Настольные игры",
            "Технологии",
            "Другое",
        ]:
            await choose(session, "v2_directions", label)
        for code, labels in {
            "v2_sport": ["Волейбол", "Баскетбол", "Бег", "Футбол", "Другое"],
            "v2_art": ["Рисование", "Театр", "Фотография", "Музыка", "Кино", "Другое"],
            "v2_rest": ["Клуб", "Шашлык", "Бар", "Прогулки", "Другое"],
        }.items():
            for label in labels:
                await choose(session, code, label)
        for code in ["sport_other", "art_other", "rest_other", "other", "animal", "about"]:
            await free(session, "v2_" + code, "Текст " + code)
        original = (
            await session.execute(
                select(
                    UserAnswer.id,
                    UserAnswer.question_id,
                    UserAnswer.option_id,
                    UserAnswer.text_value,
                ).order_by(UserAnswer.id)
            )
        ).all()
        old_ids = dict((await session.execute(select(Interest.name, Interest.id))).all())
        await session.execute(
            text("""
            INSERT INTO groups(name,interest_id,created_by,status)
            VALUES('Board games',:interest,50,'approved')
        """),
            {"interest": old_ids["Настольные игры"]},
        )
        batches = []

        def check_bounded_read(conn, cursor, statement, params, context, many):
            if "SELECT a.*,q.code FROM user_answers" in statement:
                batches.append(context.compiled_parameters[0].get("batch_size"))
                assert "LIMIT" in statement

        connection = await session.connection()
        event.listen(connection.sync_connection, "before_cursor_execute", check_bounded_read)
        try:
            await migrate(session, "head")
        finally:
            event.remove(connection.sync_connection, "before_cursor_execute", check_bounded_read)
        assert batches and set(batches) == {256}
        actual = await selections(session)
        assert ("v3_games", "Настольные игры") in actual
        assert ("v3_directions", "Игры") in actual
        assert ("v3_directions", "Музыка") in actual
        assert ("v3_directions", "Кино и сериалы") in actual
        assert ("v3_rest", "Пикники и шашлыки") in actual
        assert ("v3_sport", "Волейбол") in actual
        assert actual == {
            ("v3_directions", label)
            for label in [
                "Спорт и активный отдых",
                "Культура и искусство",
                "Экология и растения",
                "Животные",
                "Отдых и развлечения",
                "Игры",
                "Технологии и IT",
                "Другое",
                "Музыка",
                "Кино и сериалы",
            ]
        } | {
            (code, label)
            for code, labels in {
                "v3_sport": ["Волейбол", "Баскетбол", "Бег", "Футбол", "Другое"],
                "v3_art": ["Рисование", "Театр", "Фотография", "Другое"],
                "v3_rest": ["Прогулки", "Пикники и шашлыки", "Другое"],
                "v3_games": ["Настольные игры"],
            }.items()
            for label in labels
        }
        assert not any(label in ("Клуб", "Бар") for _, label in actual)
        assert not any(code in ("v3_music", "v3_cinema") for code, _ in actual)
        originals_after = (
            await session.execute(
                select(
                    UserAnswer.id,
                    UserAnswer.question_id,
                    UserAnswer.option_id,
                    UserAnswer.text_value,
                )
                .where(UserAnswer.id.in_([r.id for r in original]))
                .order_by(UserAnswer.id)
            )
        ).all()
        assert originals_after == original
        texts = (
            await session.execute(
                text("""
            SELECT q.code,a.text_value FROM user_answers a JOIN questions q ON q.id=a.question_id
            WHERE q.is_active AND a.text_value IS NOT NULL
        """)
            )
        ).all()
        assert set(texts) == {
            ("v3_" + code, "Текст " + code)
            for code in ["sport_other", "art_other", "rest_other", "other", "animal", "about"]
        }
        matching = (await SqlSurveyRepository(session).get_user_matching_interests([50]))[50]
        assert {i.name for i in matching if i.parent_id is None} == {
            "Спорт и активный отдых",
            "Культура и искусство",
            "Экология и растения",
            "Животные",
            "Отдых и развлечения",
            "Игры",
            "Технологии и IT",
            "Музыка",
            "Кино и сериалы",
        }
        assert {i.id for i in matching if i.parent_id is not None} >= {
            old_ids["Волейбол"],
            old_ids["Настольные игры"],
            old_ids["Шашлык"],
        }
        assert await session.scalar(text("SELECT survey_completed FROM users WHERE id=50"))
        assert (
            await session.scalar(text("SELECT interest_id FROM groups"))
            == old_ids["Настольные игры"]
        )
    with pytest.raises(RuntimeError, match="restore a backup"):
        async with pg_factory.begin() as session:
            await migrate(session, OLD_HEAD, down=True)


async def test_v3_disabled_questions_and_unavailable_answers_stay_archived(pg_factory):
    async with pg_factory.begin() as session:
        await migrate(session, OLD_HEAD, down=True)
        await add_user(session)
        await choose(session, "v2_directions", "Спорт")
        await choose(session, "v2_sport", "Бег")
        await choose(session, "v2_art", "Музыка")  # hidden by missing parent selection
        await session.execute(text("UPDATE questions SET is_active=false WHERE code='v2_sport'"))
        await migrate(session, "head")
        await seed(session)
        assert await selections(session) == {("v3_directions", "Спорт и активный отдых")}
        assert (
            await session.scalar(text("SELECT is_active FROM questions WHERE code='v3_sport'"))
            is False
        )
        assert (
            await session.scalar(
                text("SELECT is_active FROM questions WHERE code='v3_sport_other'")
            )
            is False
        )
        assert await session.scalar(text("SELECT count(*) FROM user_interests")) == 0


async def test_v3_answer_pages_preserve_every_user_at_batch_boundaries(pg_factory):
    async with pg_factory.begin() as session:
        await migrate(session, OLD_HEAD, down=True)
        await add_user(session)
        await session.execute(
            text("""
            INSERT INTO users(id,email,password_hash,name,office_id,survey_completed)
            SELECT n,'fictional-' || n || '@example.com','unused','Test',50,true
            FROM generate_series(51,150) n
        """)
        )
        await session.execute(
            text("""
            INSERT INTO user_answers(user_id,question_id,option_id)
            SELECT u.id,q.id,o.id FROM users u
            CROSS JOIN (VALUES
                ('v2_directions','Спорт'), ('v2_directions','Культура и искусство'),
                ('v2_directions','Отдых'), ('v2_sport','Бег'),
                ('v2_art','Рисование'), ('v2_rest','Прогулки')
            ) chosen(code,label)
            JOIN questions q ON q.code=chosen.code
            JOIN answer_options o ON o.question_id=q.id AND o.text=chosen.label
        """)
        )
        await migrate(session, "head")
        counts = (
            await session.execute(
                text("""
            SELECT a.user_id,count(*) FROM user_answers a JOIN questions q ON q.id=a.question_id
            WHERE q.is_active GROUP BY a.user_id ORDER BY a.user_id
        """)
            )
        ).all()
        assert counts == [(user, 6) for user in range(50, 151)]
        assert await session.scalar(text("SELECT count(*) FROM user_answers")) == 1212
        assert await session.scalar(text("SELECT count(*) FROM user_interests")) == 303


@pytest.mark.parametrize(
    "conflict",
    [
        "target_root",
        "unapproved",
        "unknown_question",
        "changed_option",
        "independent_games",
        "independent_leaf",
        "board_game_child",
    ],
)
async def test_v3_conflicts_abort_atomically(pg_factory, conflict):
    async with pg_factory.begin() as session:
        await migrate(session, OLD_HEAD, down=True)
        sql = {
            "target_root": "INSERT INTO interests(name) VALUES('Спорт и активный отдых')",
            "unapproved": "UPDATE interests SET is_approved=false WHERE name='Спорт'",
            "unknown_question": 'INSERT INTO questions(code,text,type,"order",is_required) '
            "VALUES('custom','Custom','multi',99,true)",
            "changed_option": "UPDATE answer_options SET text='Custom' WHERE text='Волейбол'",
            "independent_games": "INSERT INTO interests(name) VALUES('Игры')",
            "independent_leaf": "INSERT INTO interests(name,parent_id) "
            "SELECT 'Лыжи',id FROM interests WHERE name='Спорт' AND parent_id IS NULL",
            "board_game_child": "INSERT INTO interests(name,parent_id) "
            "SELECT 'Авторская игра',id FROM interests "
            "WHERE name='Настольные игры' AND parent_id IS NULL",
        }[conflict]
        await session.execute(text(sql))
    with pytest.raises(RuntimeError, match="Unexpected"):
        async with pg_factory.begin() as session:
            await migrate(session, "head")
    async with pg_factory() as session:
        assert await session.scalar(text("SELECT version_num FROM alembic_version")) == OLD_HEAD
        assert (
            await session.scalar(text("SELECT count(*) FROM questions WHERE code LIKE 'v3_%'")) == 0
        )


@pytest.mark.parametrize(
    "usage",
    [
        "changed_question",
        "extra_option",
        "new_group",
        "new_answer",
        "new_child_of_promoted_interest",
    ],
)
async def test_v3_downgrade_protects_usage_and_configuration(pg_factory, usage):
    async with pg_factory.begin() as session:
        await add_user(session)
        if usage == "changed_question":
            await session.execute(
                text("UPDATE questions SET is_active=false WHERE code='v3_about'")
            )
        elif usage == "extra_option":
            await session.execute(
                text("""
                INSERT INTO answer_options(question_id,text,"order")
                SELECT id,'Custom',99 FROM questions WHERE code='v3_directions'
            """)
            )
        elif usage == "new_answer":
            await free(session, "v3_about", "Keep")
        elif usage == "new_child_of_promoted_interest":
            await session.execute(
                text("""
                INSERT INTO interests(name,parent_id)
                SELECT 'Авторские песни',id FROM interests WHERE name='Музыка' AND parent_id IS NULL
            """)
            )
        else:
            await session.execute(
                text("""
                INSERT INTO groups(name,interest_id,created_by,status)
                SELECT 'Test',id,50,'pending' FROM interests WHERE name='Кошки'
            """)
            )
    with pytest.raises(RuntimeError, match="restore a backup"):
        async with pg_factory.begin() as session:
            await migrate(session, OLD_HEAD, down=True)
