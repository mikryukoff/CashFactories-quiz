"""Generate, validate and persist a complete rule-based draft package."""

import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.exceptions import (
    ConflictError,
    InsufficientGenerationMaterialsError,
    InvalidGeneratedPackageError,
    LLMGenerationError,
    NotFoundError,
)
from backend.app.application.jobs.state import STAGE_PROGRESS, complete, require_attempt
from backend.app.application.services.llm_generation import LLMGenerator
from backend.app.application.services.material_sources import (
    prepare_material_images,
    save_material_sources,
)
from backend.app.domain.enums import (
    GenerationStage,
    GeneratorType,
    QuizStatus,
)
from backend.app.domain.material_normalizer import normalize_materials
from backend.app.domain.models.generation_materials import MaterialsProvider
from backend.app.domain.models.normalized_materials import NormalizedSnapshot
from backend.app.domain.quiz_generation import (
    InsufficientMaterials,
    QuizPackage,
    generate_package,
)
from backend.app.domain.quiz_validation import PackageValidationError, validate_package
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.catalog import (
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
    SourceORM,
    TopicORM,
)
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository


class GenerationService:
    def __init__(
        self,
        provider: MaterialsProvider,
        media_root: Path,
        *,
        llm: LLMGenerator | None = None,
    ) -> None:
        self.provider = provider
        self.media_root = media_root
        self.llm = llm

    async def _advance(
        self, job_id: int, attempt: int | None, stage: GenerationStage
    ) -> None:
        if attempt is None:
            return
        async with get_session_factory().begin() as session:
            job = await GenerationJobRepository(session).get_by_id(
                job_id, for_update=True
            )
            if job is None:
                raise NotFoundError("Generation job not found")
            require_attempt(job, attempt)
            job.stage = stage
            job.progress = STAGE_PROGRESS[stage]

    async def generate(
        self, job_id: int, *, seed: int = 42, attempt: int | None = None
    ) -> tuple[int, ...]:
        """Prepare outside database transactions, then atomically save and complete."""
        async with get_session_factory()() as session:
            job = await GenerationJobRepository(session).get_by_id(job_id)
            if job is None:
                raise NotFoundError("Generation job not found")
            require_attempt(job, attempt)
            generator_type = job.generator_type
            topic = await TopicRepository(session).get_by_id(job.topic_id)
            if topic is None:
                raise NotFoundError("Generation topic not found")
            external_id = topic.external_id
        await self._advance(job_id, attempt, GenerationStage.FETCHING_SOURCES)
        bundle = await self.provider.load(external_id)
        if bundle.topic.id != external_id:
            raise InvalidGeneratedPackageError("Materials belong to another topic")
        await self._advance(job_id, attempt, GenerationStage.LOADING_MEDIA)
        media = {
            image.id: await self.provider.read_image(image) for image in bundle.images
        }
        await self._advance(job_id, attempt, GenerationStage.EXTRACTING_FACTS)
        snapshot = (await asyncio.to_thread(normalize_materials, bundle)).snapshot
        try:
            await self._advance(job_id, attempt, GenerationStage.GENERATING_QUESTIONS)
            if generator_type == GeneratorType.LLM:
                if self.llm is None:
                    raise LLMGenerationError("disabled")
                package = await self.llm.generate(snapshot, seed=seed)
            else:
                package = await asyncio.to_thread(generate_package, snapshot, seed=seed)
            await self._advance(job_id, attempt, GenerationStage.VALIDATING_QUESTIONS)
            await asyncio.to_thread(validate_package, package, snapshot)
        except InsufficientMaterials as exc:
            raise InsufficientGenerationMaterialsError(
                str(exc),
                details={"text_count": exc.text_count, "image_count": exc.image_count},
            ) from exc
        except PackageValidationError as exc:
            if generator_type == GeneratorType.LLM:
                raise LLMGenerationError("invalid_package") from exc
            raise InvalidGeneratedPackageError(
                str(exc), details={"reason": exc.code, "question_id": exc.question_id}
            ) from exc
        images = tuple(
            q.image.source
            for quiz in package.quizzes
            for q in quiz.questions
            if q.image is not None
        )
        image_metadata = await prepare_material_images(self.media_root, images, media)
        await self._advance(job_id, attempt, GenerationStage.SAVING_RESULTS)
        async with get_session_factory().begin() as session:
            job = await GenerationJobRepository(session).get_by_id(
                job_id, for_update=True
            )
            if job is None:
                raise NotFoundError("Generation job not found")
            require_attempt(job, attempt)
            if job.generator_type != generator_type:
                raise ConflictError("Generation mode changed")
            topic = await TopicRepository(session).get_by_id(
                job.topic_id, for_update=True
            )
            if topic is None or topic.external_id != external_id:
                raise ConflictError("Generation topic changed")
            quizzes = QuizRepository(session)
            if await quizzes.list_for_job(job_id):
                raise ConflictError("Generation job already has a package")
            evidence = await self._save_sources(
                session, topic, snapshot, package, image_metadata
            )
            ids = await self._save_quizzes(quizzes, topic, job_id, package, evidence)
            complete(job)
            return ids

    async def _save_sources(
        self,
        session: AsyncSession,
        topic: TopicORM,
        snapshot: NormalizedSnapshot,
        package: QuizPackage,
        image_metadata: dict[str, tuple[str, dict]],
    ) -> dict[str, SourceORM]:
        questions = tuple(q for quiz in package.quizzes for q in quiz.questions)
        used = {key for question in questions for key in question.evidence_ids}
        used.update(
            key
            for question in questions
            for option in question.options
            for key in option.provenance.evidence_ids
        )

        return await save_material_sources(
            session, topic.id, snapshot, used, image_metadata
        )

    async def _save_quizzes(
        self,
        repository: QuizRepository,
        topic: TopicORM,
        job_id: int,
        package: QuizPackage,
        evidence: dict[str, SourceORM],
    ) -> tuple[int, ...]:
        quiz_ids = []
        for variant in package.quizzes:
            quiz = await repository.add(
                QuizORM(
                    topic_id=topic.id,
                    generation_job_id=job_id,
                    title=f"{topic.title[:235]} — {variant.variant}",
                    description=topic.description,
                    variant=variant.variant,
                    status=QuizStatus.DRAFT,
                )
            )
            quiz_ids.append(quiz.id)
            for position, candidate in enumerate(variant.questions, 1):
                image_id = (
                    evidence[candidate.image.source.evidence_ids[0]].id
                    if candidate.image is not None
                    else None
                )
                question = await repository.add_question(
                    QuestionORM(
                        quiz_id=quiz.id,
                        image_source_id=image_id,
                        text=candidate.text,
                        explanation=candidate.explanation,
                        type=candidate.type,
                        difficulty=int(candidate.difficulty),
                        position=position,
                        revision=1,
                        is_reviewed=False,
                    )
                )
                for index, option in enumerate(candidate.options, 1):
                    await repository.add_option(
                        QuestionOptionORM(
                            question_id=question.id,
                            text=option.text,
                            is_correct=option.id == candidate.correct_option_id,
                            position=index,
                        )
                    )
                for key in candidate.evidence_ids:
                    source = evidence[key]
                    assert source.content is not None
                    await repository.add_source(
                        QuestionSourceORM(
                            question_id=question.id,
                            source_id=source.id,
                            evidence=source.content,
                        )
                    )
        return tuple(quiz_ids)
