import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.app.application.exceptions import (
    ConflictError,
    InsufficientGenerationMaterialsError,
    InvalidGeneratedPackageError,
)
from backend.app.application.services import generation_service
from backend.app.application.services.generation_service import GenerationService
from backend.app.config import get_config
from backend.app.domain.enums import QuestionType, QuizStatus, SourceStatus, SourceType
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialImage
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.quiz_generation import QuizPackage, generate_package
from backend.app.infrastructure.db.database import close_database, get_session_factory
from backend.app.infrastructure.db.models import (
    GenerationJobORM,
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
    SourceORM,
    TopicORM,
    UserORM,
)
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.source_repository import SourceRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("COMMON_TEST_PASSWORD"),
        reason="Requires disposable common_test database",
    ),
]


@pytest.fixture(autouse=True)
async def isolated() -> AsyncIterator[None]:
    db = get_config().database
    assert (db.host, db.db_name, db.user) == ("127.0.0.1", "common_test", "common_test")
    assert db.db_port not in (3306, 3317)
    try:
        yield
    finally:
        await close_database()


async def create_job(provider: FixtureProvider, slug: str) -> tuple[int, int]:
    bundle = await provider.load(f"synthetic:{slug}")
    now = datetime.now(UTC).replace(tzinfo=None)
    async with get_session_factory().begin() as session:
        user = UserORM(username=uuid4().hex, password_hash="unusable-fixture")
        session.add(user)
        await session.flush()
        topics = TopicRepository(session)
        topic = await topics.get_by_external_id(bundle.topic.id)
        if topic is None:
            topic = await topics.add(
                TopicORM(
                    external_id=bundle.topic.id,
                    title=bundle.topic.title,
                    description=bundle.topic.description,
                    category=bundle.topic.category,
                    source_url=bundle.topic.id,
                    popularity_value=0,
                    popularity_rank=1,
                    popularity_date=now.date(),
                    fetched_at=now,
                )
            )
        job = await GenerationJobRepository(session).add(
            GenerationJobORM(
                topic_id=topic.id,
                user_id=user.id,
                request_id=uuid4().hex,
            )
        )
        return topic.id, job.id


async def counts() -> tuple[int, ...]:
    async with get_session_factory()() as session:
        return tuple(
            [
                int(await session.scalar(select(func.count()).select_from(model)) or 0)
                for model in (
                    SourceORM,
                    QuizORM,
                    QuestionORM,
                    QuestionOptionORM,
                    QuestionSourceORM,
                )
            ]
        )


async def test_mid_save_failure_rolls_back_every_database_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FixtureProvider()
    _, job_id = await create_job(provider, "biography")
    baseline = await counts()
    original = QuizRepository.add_option
    calls = 0

    async def fail_after_partial_write(
        self: QuizRepository, entity: QuestionOptionORM
    ) -> QuestionOptionORM:
        nonlocal calls
        saved = await original(self, entity)
        calls += 1
        if calls == 22:
            raise RuntimeError("injected persistence failure")
        return saved

    monkeypatch.setattr(QuizRepository, "add_option", fail_after_partial_write)
    with pytest.raises(RuntimeError, match="injected persistence failure"):
        await GenerationService(provider, tmp_path).generate(job_id)
    assert calls == 22
    assert await counts() == baseline
    async with get_session_factory()() as session:
        assert await QuizRepository(session).list_for_job(job_id) == []
    # The same job can be used after rollback. Cached media are immutable.
    monkeypatch.setattr(QuizRepository, "add_option", original)
    assert len(await GenerationService(provider, tmp_path).generate(job_id)) == 5


@pytest.mark.parametrize("slug", ["biography", "culture", "cinema"])
async def test_complete_draft_package_round_trip(slug: str, tmp_path: Path) -> None:
    provider = FixtureProvider()
    topic_id, job_id = await create_job(provider, slug)
    snapshot = normalize_materials(await provider.load(f"synthetic:{slug}")).snapshot
    expected = generate_package(snapshot)
    service = GenerationService(provider, tmp_path)
    saved_ids = await service.generate(job_id)
    async with get_session_factory()() as session:
        repository = QuizRepository(session)
        sources = SourceRepository(session)
        quizzes = await repository.list_for_job(job_id)
        assert tuple(quiz.id for quiz in quizzes) == saved_ids
        assert len(quizzes) == 5
        for quiz, draft in zip(quizzes, expected.quizzes, strict=True):
            assert quiz.status == QuizStatus.DRAFT
            assert quiz.variant == draft.variant and quiz.topic_id == topic_id
            questions = await repository.list_questions(quiz.id)
            assert len(questions) == 5
            for position, (question, candidate) in enumerate(
                zip(questions, draft.questions, strict=True), 1
            ):
                assert question.position == position
                assert question.revision == 1 and not question.is_reviewed
                assert (
                    question.text,
                    question.type,
                    question.explanation,
                    question.difficulty,
                ) == (
                    candidate.text,
                    candidate.type,
                    candidate.explanation,
                    candidate.difficulty,
                )
                options = await repository.list_options(question.id)
                assert [
                    (option.position, option.text, option.is_correct)
                    for option in options
                ] == [
                    (i, o.text, o.id == candidate.correct_option_id)
                    for i, o in enumerate(candidate.options, 1)
                ]
                links = await repository.list_sources(question.id)
                evidence_ids = set()
                for link in links:
                    source = await sources.get_by_id(link.source_id)
                    assert source is not None and source.topic_id == topic_id
                    assert source.status == SourceStatus.READY
                    assert source.content == link.evidence
                    evidence_ids.add(source.source_metadata["material_evidence_id"])
                    assert source.source_metadata["origin"]["kind"] == "synthetic"
                assert evidence_ids == set(candidate.evidence_ids)
                if candidate.type == QuestionType.IMAGE_GUESS:
                    assert question.image_source_id is not None
                    image = await sources.get_by_id(question.image_source_id)
                    assert image is not None and image.type == SourceType.IMAGE
                    assert image.media_path and image.author and image.license
                    assert question.image_source_id in {
                        link.source_id for link in links
                    }
                    assert candidate.image is not None
                    data = (tmp_path / image.media_path).read_bytes()
                    assert (
                        hashlib.sha256(data).hexdigest()
                        == candidate.image.source.sha256
                    )
                else:
                    assert question.image_source_id is None


async def test_insufficient_materials_leave_no_partial_package(tmp_path: Path) -> None:
    provider = FixtureProvider(collection="negative")
    _, job_id = await create_job(provider, "insufficient-facts")
    baseline = await counts()
    with pytest.raises(InsufficientGenerationMaterialsError) as error:
        await GenerationService(provider, tmp_path).generate(job_id)
    assert error.value.error_code == "insufficient_generation_materials"
    assert await counts() == baseline
    assert not list(tmp_path.iterdir())


async def test_validation_precedes_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FixtureProvider()
    _, job_id = await create_job(provider, "cinema")
    baseline = await counts()

    def forged_package(snapshot: NormalizedSnapshot, *, seed: int) -> QuizPackage:
        package = generate_package(snapshot, seed=seed)
        first = package.quizzes[0]
        forged = replace(first.questions[0], explanation="Выдуманный факт")
        return replace(
            package,
            quizzes=(
                replace(first, questions=(forged, *first.questions[1:])),
                *package.quizzes[1:],
            ),
        )

    monkeypatch.setattr(generation_service, "generate_package", forged_package)
    with pytest.raises(InvalidGeneratedPackageError):
        await GenerationService(provider, tmp_path).generate(job_id)
    assert await counts() == baseline
    assert not list(tmp_path.iterdir())


async def test_image_bytes_are_verified_before_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FixtureProvider()
    _, job_id = await create_job(provider, "cinema")
    baseline = await counts()

    async def invalid_bytes(image: MaterialImage) -> bytes:
        return b"wrong image"

    monkeypatch.setattr(provider, "read_image", invalid_bytes)
    with pytest.raises(InvalidGeneratedPackageError):
        await GenerationService(provider, tmp_path).generate(job_id)
    assert await counts() == baseline
    assert not list(tmp_path.iterdir())


async def test_concurrent_package_saves_do_not_duplicate(tmp_path: Path) -> None:
    provider = FixtureProvider()
    _, job_id = await create_job(provider, "culture")
    service = GenerationService(provider, tmp_path)
    results = await asyncio.gather(
        service.generate(job_id), service.generate(job_id), return_exceptions=True
    )
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    successful = next(result for result in results if isinstance(result, tuple))
    assert len(successful) == 5
    async with get_session_factory()() as session:
        assert len(await QuizRepository(session).list_for_job(job_id)) == 5
