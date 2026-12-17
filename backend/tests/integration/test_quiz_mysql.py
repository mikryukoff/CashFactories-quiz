import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, inspect, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from backend.app.api.dependencies import (
    get_adaptation_repository,
    get_attempt_repository,
    get_generation_job_repository,
    get_quiz_repository,
    get_source_repository,
    get_topic_repository,
)
from backend.app.config import get_config
from backend.app.domain.enums import (
    AdaptationEventType,
    QuestionType,
    SourceStatus,
    SourceType,
)
from backend.app.infrastructure.db.database import (
    Base,
    close_database,
    get_engine,
    get_session_factory,
)
from backend.app.infrastructure.db.models import (
    AdaptationEventORM,
    AdaptationProfileORM,
    AttemptORM,
    AttemptQuestionORM,
    GenerationJobORM,
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
    SourceORM,
    TopicORM,
    UserORM,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("COMMON_TEST_PASSWORD"),
        reason="Requires disposable common_test database",
    ),
]
NOW = datetime.now(UTC).replace(tzinfo=None, microsecond=0)


@pytest.fixture(autouse=True)
async def isolated() -> AsyncIterator[None]:
    db = get_config().database
    assert (db.host, db.db_name, db.user) == ("127.0.0.1", "common_test", "common_test")
    assert db.db_port not in (3306, 3317)
    try:
        yield
    finally:
        await close_database()


def topic_data() -> TopicORM:
    return TopicORM(
        external_id=uuid4().hex,
        title="Test topic",
        description="",
        category="science",
        source_url="https://example.org",
        popularity_value=100,
        popularity_rank=1,
        popularity_date=NOW.date(),
        fetched_at=NOW,
    )


@pytest.fixture
async def graph() -> dict[str, int]:
    async with get_session_factory().begin() as session:
        user = UserORM(username=uuid4().hex, password_hash="unusable-fixture")
        session.add(user)
        await session.flush()
        topic = await get_topic_repository(session).add(topic_data())
        source = await get_source_repository(session).add(
            SourceORM(
                topic_id=topic.id,
                type=SourceType.FACT,
                title="Fact",
                url="https://example.org",
                content="Evidence",
                source_metadata={"nested": {"items": [1, "факт"]}},
                status=SourceStatus.READY,
                fetched_at=NOW,
            )
        )
        job = await get_generation_job_repository(session).add(
            GenerationJobORM(
                topic_id=topic.id,
                user_id=user.id,
                request_id=uuid4().hex,
            )
        )
        quizzes = get_quiz_repository(session)
        quiz = await quizzes.add(
            QuizORM(
                topic_id=topic.id,
                generation_job_id=job.id,
                title="Quiz",
                description="",
                variant=1,
            )
        )
        question = await quizzes.add_question(
            QuestionORM(
                quiz_id=quiz.id,
                text="Original?",
                explanation="Fact",
                type=QuestionType.MULTIPLE_CHOICE,
                difficulty=2,
                position=1,
            )
        )
        option = await quizzes.add_option(
            QuestionOptionORM(
                question_id=question.id,
                text="Original answer",
                is_correct=True,
                position=1,
            )
        )
        link = await quizzes.add_source(
            QuestionSourceORM(
                question_id=question.id,
                source_id=source.id,
                evidence="Evidence",
            )
        )
        attempts = get_attempt_repository(session)
        attempt = await attempts.add(
            AttemptORM(quiz_id=quiz.id, user_id=user.id, started_at=NOW)
        )
        snapshot = await attempts.add_question(
            AttemptQuestionORM(
                attempt_id=attempt.id,
                question_id=question.id,
                question_revision=question.revision,
                question_snapshot={
                    "text": question.text,
                    "type": question.type.value,
                    "difficulty": 2,
                    "image": None,
                    "options": [{"id": option.id, "text": option.text}],
                    "correct_option_id": option.id,
                    "explanation": question.explanation,
                    "sources": [
                        {"id": source.id, "url": source.url, "evidence": link.evidence}
                    ],
                },
                difficulty=2,
                shown_position=1,
                selected_option_id=option.id,
                is_correct=True,
                answered_at=NOW,
            )
        )
        adaptation = get_adaptation_repository(session)
        profile = await adaptation.add_profile(
            AdaptationProfileORM(user_id=user.id, topic_id=topic.id)
        )
        event = await adaptation.add_event(
            AdaptationEventORM(
                profile_id=profile.id,
                attempt_question_id=snapshot.id,
                event_type=AdaptationEventType.ANSWER,
                old_difficulty=2,
                new_difficulty=2,
                reason="answer",
            )
        )
        return {
            row.__tablename__: row.id
            for row in (
                user,
                topic,
                source,
                job,
                quiz,
                question,
                option,
                link,
                attempt,
                snapshot,
                profile,
                event,
            )
        }


async def test_all_tables_and_constraints() -> None:
    async with get_engine().connect() as connection:

        def examine(sync_connection) -> None:
            inspector = inspect(sync_connection)
            assert set(inspector.get_table_names()) == {
                *Base.metadata.tables,
                "alembic_version",
            }
            for name in set(Base.metadata.tables) - {
                "users",
                "audit_log",
                "auth_grants",
                "login_windows",
            }:
                table = Base.metadata.tables[name]
                assert {
                    key["name"] for key in inspector.get_check_constraints(name)
                } == {
                    constraint.name
                    for constraint in table.constraints
                    if constraint.__class__.__name__ == "CheckConstraint"
                }
                assert {
                    tuple(key["constrained_columns"])
                    for key in inspector.get_foreign_keys(name)
                } == {
                    tuple(column.name for column in fk.columns)
                    for fk in table.foreign_key_constraints
                }

        await connection.run_sync(examine)


async def test_repository_round_trip(graph: dict[str, int]) -> None:
    async with get_session_factory()() as session:
        topics = get_topic_repository(session)
        topic = await topics.get_by_id(graph["topics"])
        assert topic and (await topics.get_by_external_id(topic.external_id)) is topic
        assert topic in await topics.list_popular(limit=1000)
        sources = get_source_repository(session)
        source = await sources.get_by_id(graph["sources"])
        assert source and source.source_metadata == {"nested": {"items": [1, "факт"]}}
        assert source in await sources.list_for_topic(topic.id)
        jobs = get_generation_job_repository(session)
        job = await jobs.get_by_id(graph["generation_jobs"], for_update=True)
        assert job and job.status.value == "pending" and job.stage is None
        assert (await jobs.get_by_request_id(job.request_id)) is job
        quizzes = get_quiz_repository(session)
        quiz = await quizzes.get_by_id(graph["quizzes"], for_update=True)
        assert quiz and quiz in await quizzes.list_for_topic(topic.id)
        question = await quizzes.get_question(graph["questions"], for_update=True)
        assert question and question in await quizzes.list_questions(quiz.id)
        assert [o.id for o in await quizzes.list_options(question.id)] == [
            graph["question_options"]
        ]
        assert [s.id for s in await quizzes.list_sources(question.id)] == [
            graph["question_sources"]
        ]
        attempts = get_attempt_repository(session)
        attempt = await attempts.get_by_id(graph["attempts"], for_update=True)
        snapshot = await attempts.get_question(
            graph["attempt_questions"], for_update=True
        )
        assert (
            attempt
            and snapshot
            and snapshot in await attempts.list_questions(attempt.id)
        )
        assert snapshot.question_snapshot["text"] == "Original?"
        adaptation = get_adaptation_repository(session)
        profile = await adaptation.get_profile(
            graph["users"], topic.id, for_update=True
        )
        assert (
            profile
            and profile.id == graph["adaptation_profiles"]
            and profile.difficulty_level == 2
        )
        assert [e.id for e in await adaptation.list_events(profile.id)] == [
            graph["adaptation_events"]
        ]
        await session.rollback()


@pytest.mark.parametrize(
    "table_name",
    [
        "topics",
        "generation_jobs",
        "quizzes",
        "questions",
        "question_options",
        "question_sources",
        "attempt_questions",
        "adaptation_profiles",
        "adaptation_events",
    ],
)
async def test_duplicate_rejected(graph: dict[str, int], table_name: str) -> None:
    table = Base.metadata.tables[table_name]
    async with get_session_factory()() as session:
        record = (
            (
                await session.execute(
                    select(table).where(table.c.id == graph[table_name])
                )
            )
            .mappings()
            .one()
        )
        with pytest.raises(IntegrityError) as error:
            await session.execute(
                insert(table).values({k: v for k, v in record.items() if k != "id"})
            )
        assert error.value.orig.args[0] == 1062
        await session.rollback()


@pytest.mark.parametrize(
    ("table_name", "values"),
    [
        ("topics", {"popularity_rank": 0}),
        ("generation_jobs", {"progress": 101}),
        ("generation_jobs", {"retry_count": -1}),
        ("quizzes", {"variant": 6}),
        ("questions", {"difficulty": 0}),
        ("questions", {"revision": 0}),
        ("question_options", {"position": 5}),
        ("attempts", {"score": 6}),
        ("attempt_questions", {"difficulty": 4}),
        ("attempt_questions", {"selected_option_id": None}),
        ("attempt_questions", {"question_snapshot": []}),
        ("adaptation_profiles", {"difficulty_level": 4}),
        ("adaptation_profiles", {"correct_answers": 1}),
        ("adaptation_events", {"new_difficulty": 0}),
        ("sources", {"metadata": []}),
    ],
)
async def test_check_constraints(
    graph: dict[str, int], table_name: str, values: dict
) -> None:
    table = Base.metadata.tables[table_name]
    async with get_session_factory()() as session:
        with pytest.raises(DBAPIError) as error:
            await session.execute(
                update(table).where(table.c.id == graph[table_name]).values(**values)
            )
        assert error.value.orig.args[0] == 3819
        await session.rollback()


@pytest.mark.parametrize("status", ["bogus", "PENDING", "pending "])
async def test_database_rejects_unknown_status(
    graph: dict[str, int], status: str
) -> None:
    from sqlalchemy import text

    async with get_session_factory()() as session:
        with pytest.raises(DBAPIError) as error:
            await session.execute(
                text("UPDATE generation_jobs SET status=:status WHERE id=:id"),
                {"id": graph["generation_jobs"], "status": status},
            )
        assert error.value.orig.args[0] == 3819
        await session.rollback()


async def test_rollback_on_invalid_fk() -> None:
    topic = topic_data()
    with pytest.raises(IntegrityError) as error:
        async with get_session_factory().begin() as session:
            await get_topic_repository(session).add(topic)
            await get_source_repository(session).add(
                SourceORM(
                    topic_id=-1,
                    type=SourceType.FACT,
                    title="Fact",
                    url="https://example.org",
                    status=SourceStatus.READY,
                    source_metadata={},
                    fetched_at=NOW,
                )
            )
    assert error.value.orig.args[0] == 1452
    async with get_session_factory()() as session:
        assert (
            await get_topic_repository(session).get_by_external_id(topic.external_id)
            is None
        )


@pytest.mark.parametrize(
    "model",
    [
        SourceORM,
        QuestionORM,
        QuizORM,
        AttemptORM,
        AttemptQuestionORM,
        AdaptationProfileORM,
    ],
)
async def test_referenced_rows_cannot_be_deleted(
    graph: dict[str, int], model: type[Base]
) -> None:
    async with get_session_factory()() as session:
        with pytest.raises(IntegrityError) as error:
            await session.execute(
                delete(model).where(model.id == graph[model.__tablename__])
            )
        assert error.value.orig.args[0] == 1451
        await session.rollback()


async def test_snapshot_survives_question_and_option_edit(
    graph: dict[str, int],
) -> None:
    async with get_session_factory().begin() as session:
        q = await get_quiz_repository(session).get_question(
            graph["questions"], for_update=True
        )
        assert q
        q.text = "Edited?"
        q.revision += 1
        await session.execute(
            delete(QuestionOptionORM).where(
                QuestionOptionORM.id == graph["question_options"]
            )
        )
    async with get_session_factory()() as session:
        saved = await get_attempt_repository(session).get_question(
            graph["attempt_questions"]
        )
        assert saved and saved.question_revision == 1
        assert saved.question_snapshot["text"] == "Original?"
        assert saved.question_snapshot["correct_option_id"] == graph["question_options"]
        assert saved.selected_option_id == graph["question_options"]
        assert await session.get(QuestionOptionORM, saved.selected_option_id) is None


async def test_question_lock_serializes_revision_updates(graph: dict[str, int]) -> None:
    async def second_writer(entered: asyncio.Event) -> int:
        async with get_session_factory().begin() as session:
            entered.set()
            q = await get_quiz_repository(session).get_question(
                graph["questions"], for_update=True
            )
            assert q
            previous = q.revision
            q.revision += 1
            return previous

    async with get_session_factory().begin() as session:
        q = await get_quiz_repository(session).get_question(
            graph["questions"], for_update=True
        )
        assert q
        q.revision += 1
        entered = asyncio.Event()
        task = asyncio.create_task(second_writer(entered))
        await entered.wait()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.2)
    assert await asyncio.wait_for(task, timeout=5) == 2
    async with get_session_factory()() as session:
        q = await get_quiz_repository(session).get_question(graph["questions"])
        assert q and q.revision == 3
