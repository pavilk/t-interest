"""Survey v3 frozen catalogue and unambiguous answer transfer."""

import json
from itertools import groupby

import sqlalchemy as sa

from alembic import op

revision = "4ea6b079d213"
down_revision = "a739f6d21c08"
branch_labels = None
depends_on = None

OLD_DIRECTIONS = {
    "Спорт": ["Волейбол", "Баскетбол", "Бег", "Футбол"],
    "Культура и искусство": ["Рисование", "Театр", "Музыка", "Фотография", "Кино"],
    "Экология": [],
    "Животные": [],
    "Отдых": ["Клуб", "Шашлык", "Бар", "Прогулки"],
    "Настольные игры": [],
    "Технологии": [],
}
# code, text, type, stage, required, trigger (question code, option label), options
OLD_CATALOGUE = [
    (
        "v2_directions",
        "Что тебе интересно?",
        "multi",
        1,
        True,
        None,
        [(label, None) for label in [*OLD_DIRECTIONS, "Другое"]],
    ),
    (
        "v2_sport",
        "Какой спорт тебе интересен?",
        "multi",
        2,
        True,
        ("v2_directions", "Спорт"),
        [(label, ("Спорт", label)) for label in OLD_DIRECTIONS["Спорт"]] + [("Другое", None)],
    ),
    (
        "v2_sport_other",
        "Какой другой спорт тебе интересен?",
        "text",
        2,
        True,
        ("v2_sport", "Другое"),
        [],
    ),
    (
        "v2_art",
        "Какое искусство тебе ближе?",
        "multi",
        2,
        True,
        ("v2_directions", "Культура и искусство"),
        [
            (label, ("Культура и искусство", label))
            for label in OLD_DIRECTIONS["Культура и искусство"]
        ]
        + [("Другое", None)],
    ),
    (
        "v2_art_other",
        "Какое другое искусство тебе ближе?",
        "text",
        2,
        True,
        ("v2_art", "Другое"),
        [],
    ),
    (
        "v2_rest",
        "Что ты любишь в отдыхе?",
        "multi",
        2,
        True,
        ("v2_directions", "Отдых"),
        [(label, ("Отдых", label)) for label in OLD_DIRECTIONS["Отдых"]] + [("Другое", None)],
    ),
    (
        "v2_rest_other",
        "Какой другой отдых тебе нравится?",
        "text",
        2,
        True,
        ("v2_rest", "Другое"),
        [],
    ),
    ("v2_animal", "Какое у тебя животное?", "text", 2, False, ("v2_directions", "Животные"), []),
    ("v2_other", "Что тебе интересно?", "text", 2, True, ("v2_directions", "Другое"), []),
    ("v2_about", "Расскажи о себе", "text", 3, False, None, []),
]


DIRECTIONS = {
    "Спорт и активный отдых": [
        "Волейбол",
        "Велоспорт",
        "Футбол",
        "Теннис",
        "Баскетбол",
        "Бадминтон",
        "Бег",
        "Настольный теннис",
        "Плавание",
        "Походы",
        "Тренажёрный зал",
        "Лыжи",
        "Йога",
        "Коньки",
    ],
    "Культура и искусство": [
        "Рисование",
        "Скульптура",
        "Живопись",
        "Архитектура",
        "Театр",
        "Танцы",
        "Музеи",
        "Дизайн",
        "Выставки",
        "Современное искусство",
        "Фотография",
    ],
    "Музыка": [
        "Поп",
        "Классическая музыка",
        "Рок",
        "K-pop",
        "Инди",
        "Концерты",
        "Рэп и хип-хоп",
        "Караоке",
        "Электронная музыка",
        "Игра на инструментах",
        "Джаз",
        "Вокал",
    ],
    "Кино и сериалы": [
        "Комедии",
        "Аниме",
        "Драмы",
        "Мультфильмы",
        "Фантастика",
        "Документальное кино",
        "Фэнтези",
        "Мелодрамы",
        "Детективы",
        "Совместные кинопросмотры",
        "Ужасы",
    ],
    "Игры": [
        "Настольные игры",
        "Киберспорт",
        "Dungeons & Dragons",
        "Квизы",
        "Видеоигры",
        "Шахматы",
        "Minecraft",
        "Квесты",
        "Кооперативные игры",
        "Карточные игры",
        "Стратегии",
    ],
    "Путешествия": [
        "Путешествия по России",
        "Горы",
        "Зарубежные путешествия",
        "Море",
        "Походы с палатками",
        "Городские прогулки",
        "Экскурсии",
        "Поездки выходного дня",
        "Автопутешествия",
        "Культурный туризм",
    ],
    "Животные": [
        "Собаки",
        "Рептилии",
        "Кошки",
        "Дрессировка",
        "Птицы",
        "Прогулки с питомцами",
        "Рыбки",
        "Помощь приютам",
        "Грызуны",
        "Дикая природа",
    ],
    "Экология и растения": [
        "Комнатные растения",
        "Переработка",
        "Садоводство",
        "Экоактивности",
        "Огород",
        "Защита природы",
        "Озеленение",
        "Уход за растениями",
        "Сортировка отходов",
        "Обмен растениями",
    ],
    "Еда и кулинария": [
        "Домашняя кухня",
        "Кофе",
        "Выпечка",
        "Чай",
        "Десерты",
        "Рестораны и кафе",
        "Азиатская кухня",
        "Пикники",
        "Итальянская кухня",
        "Кулинарные мастер-классы",
    ],
    "Технологии и IT": [
        "Программирование",
        "Кибербезопасность",
        "Веб-разработка",
        "Разработка игр",
        "Искусственный интеллект",
        "Дизайн интерфейсов",
        "Робототехника",
        "3D-моделирование",
        "Гаджеты",
        "Технологические новинки",
    ],
    "Книги и литература": [
        "Фэнтези",
        "Манга",
        "Фантастика",
        "Нон-фикшн",
        "Детективы",
        "Поэзия",
        "Классика",
        "Книжные клубы",
        "Романы",
        "Совместное чтение",
        "Комиксы",
    ],
    "Наука и образование": [
        "История",
        "Изучение языков",
        "Астрономия",
        "Экономика",
        "Психология",
        "Философия",
        "Биология",
        "Научные лекции",
        "Физика",
        "Образовательные встречи",
    ],
    "Рукоделие и творчество": [
        "Вязание",
        "Создание украшений",
        "Шитьё",
        "DIY-проекты",
        "Керамика",
        "Декорирование",
        "Лепка",
        "Скрапбукинг",
        "Оригами",
        "Реставрация вещей",
    ],
    "Отдых и развлечения": [
        "Встречи в кафе",
        "Прогулки",
        "Пикники и шашлыки",
        "Квизы",
        "Караоке",
        "Тематические вечеринки",
        "Клубы по интересам",
        "Разговорные клубы",
        "Фестивали",
        "Совместный просмотр фильмов",
        "Концерты",
    ],
    "Автомобили и транспорт": [
        "Автомобили",
        "Мотоциклы",
        "Автопутешествия",
        "История транспорта",
        "Автоспорт",
        "Автомобильные выставки",
        "Электромобили",
    ],
    "Волонтёрство и общество": [
        "Помощь животным",
        "Образовательное волонтёрство",
        "Благотворительность",
        "Организация мероприятий",
        "Экологические акции",
        "Социальные проекты",
        "Помощь пожилым",
    ],
}

DIRECTION_CODES = (
    "sport",
    "art",
    "music",
    "cinema",
    "games",
    "travel",
    "animals",
    "ecology",
    "food",
    "technology",
    "books",
    "science",
    "crafts",
    "rest",
    "transport",
    "volunteering",
)

CATALOGUE = [
    (
        "v3_directions",
        "Что тебе интересно?",
        "multi",
        1,
        True,
        None,
        [(label, None) for label in [*DIRECTIONS, "Другое"]],
    ),
]
for slug, (direction, children) in zip(DIRECTION_CODES, DIRECTIONS.items(), strict=True):
    code = f"v3_{slug}"
    CATALOGUE.extend(
        [
            (
                code,
                f"Что тебе интересно в направлении «{direction}»?",
                "multi",
                2,
                True,
                ("v3_directions", direction),
                [(label, (direction, label)) for label in children] + [("Другое", None)],
            ),
            (
                f"{code}_other",
                f"Что ещё тебе интересно в направлении «{direction}»?",
                "text",
                2,
                True,
                (code, "Другое"),
                [],
            ),
        ]
    )
CATALOGUE.extend(
    [
        (
            "v3_animal",
            "Какое у тебя животное?",
            "text",
            2,
            False,
            ("v3_directions", "Животные"),
            [],
        ),
        ("v3_other", "Что тебе интересно?", "text", 2, True, ("v3_directions", "Другое"), []),
        ("v3_about", "Расскажи о себе", "text", 3, False, None, []),
    ]
)


ROOT_RENAMES = {
    "Спорт": "Спорт и активный отдых",
    "Экология": "Экология и растения",
    "Отдых": "Отдых и развлечения",
    "Технологии": "Технологии и IT",
}
QUESTION_MAP = {
    "v2_directions": "v3_directions",
    "v2_sport": "v3_sport",
    "v2_sport_other": "v3_sport_other",
    "v2_art": "v3_art",
    "v2_art_other": "v3_art_other",
    "v2_rest": "v3_rest",
    "v2_rest_other": "v3_rest_other",
    "v2_animal": "v3_animal",
    "v2_other": "v3_other",
    "v2_about": "v3_about",
}


def _lock(connection):
    connection.execute(sa.text("SELECT pg_advisory_xact_lock(87134019)"))
    # Authenticated requests read users before accessing the survey catalogue.
    connection.execute(
        sa.text(
            "LOCK TABLE users, questions, answer_options, interests, user_answers, "
            "user_interests, groups IN ACCESS EXCLUSIVE MODE"
        )
    )


def _rows(connection, table, ids):
    if not ids:
        return []
    return [
        dict(row)
        for row in connection.execute(
            sa.text(f'SELECT * FROM "{table}" WHERE id IN :ids ORDER BY id').bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": ids},
        ).mappings()
    ]


def _recalculate(connection):
    connection.execute(sa.text("DELETE FROM user_interests"))
    connection.execute(
        sa.text("""
        INSERT INTO user_interests(user_id,interest_id)
        SELECT DISTINCT a.user_id,leaf.id FROM user_answers a
        JOIN questions q ON q.id=a.question_id AND q.is_active
        JOIN answer_options o ON o.id=a.option_id AND o.question_id=q.id
        JOIN interests leaf ON leaf.id=o.interest_id AND leaf.is_approved
        JOIN interests root ON root.id=leaf.parent_id AND root.parent_id IS NULL
                            AND root.is_approved
    """)
    )


def _answer_rows(connection):
    # Keyset pages also allow later revisions to ALTER users in the same transaction.
    # asyncpg server cursors can retain their portal even after iteration is exhausted.
    cursor = None
    while True:
        after = "" if cursor is None else "AND (a.user_id,a.id) > (:user,:answer)"
        params = {"codes": list(QUESTION_MAP), "batch_size": 256}
        if cursor is not None:
            params.update(user=cursor[0], answer=cursor[1])
        rows = (
            connection.execute(
                sa.text(
                    """
                SELECT a.*,q.code FROM user_answers a JOIN questions q ON q.id=a.question_id
                JOIN users u ON u.id=a.user_id AND NOT u.is_deleted
                WHERE q.code IN :codes
            """
                    + after
                    + " ORDER BY a.user_id,a.id LIMIT :batch_size"
                ).bindparams(sa.bindparam("codes", expanding=True)),
                params,
            )
            .mappings()
            .all()
        )
        if not rows:
            return
        yield from rows
        cursor = (rows[-1]["user_id"], rows[-1]["id"])


def upgrade() -> None:
    connection = op.get_bind()
    _lock(connection)
    previous = {
        q["code"]: dict(q)
        for q in connection.execute(sa.text("SELECT * FROM questions ORDER BY id")).mappings()
    }
    old_questions = {code: previous.get(code) for code in QUESTION_MAP}
    if (
        any(q is None for q in old_questions.values())
        or any(q["is_active"] and code not in QUESTION_MAP for code, q in previous.items())
        or any(code.startswith("v3_") for code in previous)
    ):
        raise RuntimeError("Unexpected survey configuration; review before upgrading")
    old_options = {}
    old_interest_keys = {
        i["id"]: (i["name"], i["parent_id"])
        for i in connection.execute(sa.text("SELECT * FROM interests")).mappings()
    }
    for ordering, (code, label, kind, stage, required, trigger, choices) in enumerate(
        OLD_CATALOGUE, 1
    ):
        question = old_questions[code]
        expected_trigger = old_options[trigger]["id"] if trigger else None
        if (
            question["text"],
            question["type"],
            question["order"],
            question["stage"],
            question["is_required"],
            question["show_if_option_id"],
        ) != (label, kind, ordering, stage, required, expected_trigger):
            raise RuntimeError("Unexpected survey question configuration")
        options = list(
            connection.execute(
                sa.text('SELECT * FROM answer_options WHERE question_id=:id ORDER BY "order",id'),
                {"id": question["id"]},
            ).mappings()
        )
        if len(options) != len(choices):
            raise RuntimeError("Unexpected survey option configuration")
        for rank, (option, (text, leaf)) in enumerate(zip(options, choices, strict=True), 1):
            interest = old_interest_keys.get(option["interest_id"])
            actual_leaf = (
                None
                if interest is None
                else (old_interest_keys.get(interest[1], (None, None))[0], interest[0])
            )
            category = old_interest_keys.get(option["category_interest_id"])
            expected_category = (
                (text, None) if code == "v2_directions" and text in OLD_DIRECTIONS else None
            )
            if (option["text"], option["order"], actual_leaf, category) != (
                text,
                rank,
                leaf,
                expected_category,
            ) or (leaf is None and option["interest_id"] is not None):
                raise RuntimeError("Unexpected survey option configuration")
            old_options[(code, text)] = dict(option)

    snapshot = {
        "questions_before": list(old_questions.values()),
        "interests_before": [],
        "created_questions": [],
        "created_options": [],
        "created_interests": [],
    }
    reusable_interests = {
        option[field]
        for option in old_options.values()
        for field in ("interest_id", "category_interest_id")
        if option[field] is not None
    }
    # The original standard seeds included swimming; v2 retained its archived link.
    reusable_interests.update(
        connection.execute(
            sa.text("""
        SELECT i.id FROM interests i
        JOIN interests root ON root.id=i.parent_id
        JOIN answer_options o ON o.interest_id=i.id AND o.text='Плавание'
        JOIN questions q ON q.id=o.question_id
        WHERE i.name='Плавание' AND root.name='Спорт' AND root.parent_id IS NULL
          AND q.text='Какие занятия вам интересны?' AND q.type='multi' AND NOT q.is_active
    """)
        ).scalars()
    )

    def find_interest(name, parent):
        return (
            connection.execute(
                sa.text(
                    "SELECT * FROM interests WHERE lower(name)=lower(:name) "
                    "AND parent_id IS NOT DISTINCT FROM :parent"
                ),
                {"name": name, "parent": parent},
            )
            .mappings()
            .first()
        )

    def ensure_interest(name, parent):
        row = find_interest(name, parent)
        if row:
            if not row["is_approved"] or (
                row["id"] not in reusable_interests
                and row["id"] not in snapshot["created_interests"]
            ):
                raise RuntimeError("Unexpected existing or unapproved catalogue interest")
            return row["id"]
        ident = connection.execute(
            sa.text(
                "INSERT INTO interests(name,parent_id,is_approved) "
                "VALUES(:name,:parent,true) RETURNING id"
            ),
            {"name": name, "parent": parent},
        ).scalar_one()
        snapshot["created_interests"].append(ident)
        return ident

    def move_interest(name, old_parent, target, new_parent):
        row = find_interest(name, old_parent)
        if row is None or not row["is_approved"] or find_interest(target, new_parent):
            raise RuntimeError("Unexpected interest conflict; review before upgrading")
        if (
            new_parent is not None
            and connection.execute(
                sa.text("SELECT 1 FROM interests WHERE parent_id=:id LIMIT 1"), {"id": row["id"]}
            ).first()
        ):
            raise RuntimeError("Unexpected child interests; review before changing the hierarchy")
        snapshot["interests_before"].append(dict(row))
        connection.execute(
            sa.text("UPDATE interests SET name=:name,parent_id=:parent WHERE id=:id"),
            {"name": target, "parent": new_parent, "id": row["id"]},
        )
        return row["id"]

    for old, new in ROOT_RENAMES.items():
        move_interest(old, None, new, None)
    art = ensure_interest("Культура и искусство", None)
    move_interest("Музыка", art, "Музыка", None)
    move_interest("Кино", art, "Кино и сериалы", None)
    games = ensure_interest("Игры", None)
    move_interest("Настольные игры", None, "Настольные игры", games)
    rest = ensure_interest("Отдых и развлечения", None)
    move_interest("Шашлык", rest, "Пикники и шашлыки", rest)
    interest_ids = {}
    roots = {}
    for direction, children in DIRECTIONS.items():
        roots[direction] = ensure_interest(direction, None)
        for child in children:
            interest_ids[(direction, child)] = ensure_interest(child, roots[direction])

    disabled = {new for old, new in QUESTION_MAP.items() if not old_questions[old]["is_active"]}
    new_questions = {}
    new_options = {}
    option_question = {}
    for ordering, (code, label, kind, stage, required, trigger, choices) in enumerate(CATALOGUE, 1):
        parent_active = not trigger or new_questions[trigger[0]]["is_active"]
        active = code not in disabled and parent_active
        ident = connection.execute(
            sa.text("""
            INSERT INTO questions
                (code,text,type,"order",stage,is_required,is_active,show_if_option_id)
            VALUES(:code,:text,CAST(:kind AS question_type),:rank,:stage,:required,:active,:trigger)
            RETURNING id
        """),
            {
                "code": code,
                "text": label,
                "kind": kind,
                "rank": ordering,
                "stage": stage,
                "required": required,
                "active": active,
                "trigger": new_options[trigger] if trigger else None,
            },
        ).scalar_one()
        snapshot["created_questions"].append(ident)
        new_questions[code] = {"id": ident, "is_active": active}
        for rank, (text, leaf) in enumerate(choices, 1):
            option_id = connection.execute(
                sa.text("""
                INSERT INTO answer_options
                    (question_id,text,"order",interest_id,category_interest_id)
                VALUES(:question,:text,:rank,:interest,:category) RETURNING id
            """),
                {
                    "question": ident,
                    "text": text,
                    "rank": rank,
                    "interest": interest_ids[leaf] if leaf else None,
                    "category": roots.get(text) if code == "v3_directions" else None,
                },
            ).scalar_one()
            new_options[(code, text)] = option_id
            option_question[option_id] = ident
            snapshot["created_options"].append(option_id)

    answers = _answer_rows(connection)
    by_option = {o["id"]: key for key, o in old_options.items()}
    for user_id, user_rows in groupby(answers, key=lambda a: a["user_id"]):
        rows = list(user_rows)
        selected = {row["option_id"] for row in rows if row["option_id"] is not None}
        applicable = set()
        for code, _, _, _, _, trigger, _ in OLD_CATALOGUE:
            if old_questions[code]["is_active"] and (
                trigger is None
                or (trigger[0] in applicable and old_options[trigger]["id"] in selected)
            ):
                applicable.add(code)
        choices = set()
        texts = {}

        def pick(code, label, choices=choices):
            if new_questions[code]["is_active"]:
                choices.add(new_options[(code, label)])

        for row in rows:
            code = row["code"]
            if code not in applicable:
                continue
            new = QUESTION_MAP[code]
            if row["option_id"] is None:
                if new_questions[new]["is_active"]:
                    if new in texts:
                        raise RuntimeError(
                            "Unexpected duplicate text answer; review before upgrading"
                        )
                    texts[new] = row["text_value"]
                continue
            key = by_option.get(row["option_id"])
            if key is None or key[0] != code:
                raise RuntimeError("Unexpected answer option; review before upgrading")
            label = key[1]
            if code == "v2_directions":
                if label == "Настольные игры":
                    pick("v3_directions", "Игры")
                    pick("v3_games", "Настольные игры")
                else:
                    pick(new, ROOT_RENAMES.get(label, label))
            elif code == "v2_art" and label in ("Музыка", "Кино"):
                pick("v3_directions", "Музыка" if label == "Музыка" else "Кино и сериалы")
            elif code == "v2_rest" and label in ("Клуб", "Бар"):
                continue
            else:
                pick(new, "Пикники и шашлыки" if label == "Шашлык" else label)
        payload = [
            {"user": user_id, "question": option_question[ident], "option": ident, "text": None}
            for ident in sorted(choices)
        ]
        payload += [
            {"user": user_id, "question": new_questions[code]["id"], "option": None, "text": value}
            for code, value in texts.items()
        ]
        if payload:
            connection.execute(
                sa.text("""
                INSERT INTO user_answers(user_id,question_id,option_id,text_value)
                VALUES(:user,:question,:option,:text)
            """),
                payload,
            )

    connection.execute(
        sa.text("UPDATE questions SET is_active=false WHERE id IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)
        ),
        {"ids": [q["id"] for q in old_questions.values()]},
    )
    watched = {
        "questions": list(connection.execute(sa.text("SELECT id FROM questions")).scalars()),
        "answer_options": list(
            connection.execute(sa.text("SELECT id FROM answer_options")).scalars()
        ),
        "interests": list(set(roots.values()) | set(interest_ids.values())),
    }
    snapshot["after"] = {table: _rows(connection, table, ids) for table, ids in watched.items()}
    connection.execute(
        sa.text(
            "INSERT INTO survey_migration_state(revision,snapshot) "
            "VALUES(:revision,CAST(:state AS jsonb))"
        ),
        {"revision": revision, "state": json.dumps(snapshot, ensure_ascii=False)},
    )
    _recalculate(connection)


def downgrade() -> None:
    connection = op.get_bind()
    _lock(connection)
    snapshot = connection.execute(
        sa.text("SELECT snapshot FROM survey_migration_state WHERE revision=:revision"),
        {"revision": revision},
    ).scalar_one()

    def unsafe():
        raise RuntimeError(
            "Survey v3 data is in use or changed; restore a backup instead of downgrade"
        )

    for table, expected in snapshot["after"].items():
        if _rows(connection, table, [r["id"] for r in expected]) != expected:
            unsafe()
    question_ids = [q["id"] for q in snapshot["after"]["questions"]]
    option_ids = list(
        connection.execute(
            sa.text(
                "SELECT id FROM answer_options WHERE question_id IN :ids ORDER BY id"
            ).bindparams(sa.bindparam("ids", expanding=True)),
            {"ids": question_ids},
        ).scalars()
    )
    if option_ids != [o["id"] for o in snapshot["after"]["answer_options"]]:
        unsafe()
    if connection.execute(
        sa.text("SELECT 1 FROM questions WHERE is_active AND id NOT IN :ids LIMIT 1").bindparams(
            sa.bindparam("ids", expanding=True)
        ),
        {"ids": question_ids},
    ).first():
        unsafe()
    removal = {
        "questions": snapshot["created_questions"],
        "answer_options": snapshot["created_options"],
        "interests": snapshot["created_interests"],
    }
    former_leaves = [
        row["id"] for row in snapshot["interests_before"] if row["parent_id"] is not None
    ]
    if connection.execute(
        sa.text(
            "SELECT 1 FROM interests WHERE parent_id IN :parents AND id NOT IN :removed LIMIT 1"
        ).bindparams(
            sa.bindparam("parents", expanding=True), sa.bindparam("removed", expanding=True)
        ),
        {"parents": former_leaves, "removed": removal["interests"]},
    ).first():
        unsafe()
    # Future FK dependants are protected too, including newly added options or interests.
    inspector = sa.inspect(connection)
    for table in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(table):
            ids = removal.get(fk["referred_table"])
            if not ids or fk["referred_columns"] != ["id"]:
                continue
            column = fk["constrained_columns"][0]
            query = f'SELECT 1 FROM "{table}" WHERE "{column}" IN :ids'
            params = {"ids": ids}
            bindings = [sa.bindparam("ids", expanding=True)]
            if table in removal:
                query += " AND id NOT IN :own"
                params["own"] = removal[table]
                bindings.append(sa.bindparam("own", expanding=True))
            if table == "interests" and column == "parent_id":
                # Existing moved interests regain their original parents before deletion.
                query += " AND id NOT IN :restored"
                params["restored"] = [row["id"] for row in snapshot["interests_before"]]
                bindings.append(sa.bindparam("restored", expanding=True))
            if connection.execute(
                sa.text(query + " LIMIT 1").bindparams(*bindings), params
            ).first():
                unsafe()
    connection.execute(
        sa.text("UPDATE questions SET show_if_option_id=NULL WHERE id IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)
        ),
        {"ids": removal["questions"]},
    )
    for row in snapshot["interests_before"]:
        connection.execute(
            sa.text("UPDATE interests SET name=:name,parent_id=:parent_id WHERE id=:id"), row
        )
    for table in ("answer_options", "questions", "interests"):
        ids = removal[table]
        if ids:
            connection.execute(
                sa.text(f'DELETE FROM "{table}" WHERE id IN :ids').bindparams(
                    sa.bindparam("ids", expanding=True)
                ),
                {"ids": ids},
            )
    for row in snapshot["questions_before"]:
        connection.execute(sa.text("UPDATE questions SET is_active=:is_active WHERE id=:id"), row)
    _recalculate(connection)
    connection.execute(
        sa.text("DELETE FROM survey_migration_state WHERE revision=:revision"),
        {"revision": revision},
    )
