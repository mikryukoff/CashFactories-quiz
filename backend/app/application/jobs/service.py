"""Durable generation requests and editor-facing status."""

from dataclasses import dataclass

from backend.app.application.exceptions import ConflictError, NotFoundError
from backend.app.domain.enums import GenerationStatus, GeneratorType
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.catalog import GenerationJobORM, QuizORM
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.infrastructure.repositories.topic_repository import TopicRepository


@dataclass(frozen=True, slots=True)
class JobDetails:
    job: GenerationJobORM
    quizzes: tuple[QuizORM, ...] = ()


class GenerationJobService:
    def __init__(self, *, llm_enabled: bool = False) -> None:
        self.llm_enabled = llm_enabled

    def _effective_generator(self, generator: GeneratorType) -> GeneratorType:
        return generator if self.llm_enabled else GeneratorType.RULES

    async def submit(
        self,
        topic_id: int,
        user_id: int,
        request_id: str,
        generator_type: GeneratorType = GeneratorType.RULES,
    ) -> JobDetails:
        async with get_session_factory().begin() as session:
            if await TopicRepository(session).get_by_id(topic_id) is None:
                raise NotFoundError("Topic not found")
            job = await GenerationJobRepository(session).create_or_get(
                topic_id, user_id, request_id, self._effective_generator(generator_type)
            )
            if (job.request_id, job.topic_id, job.user_id) != (
                request_id,
                topic_id,
                user_id,
            ):
                raise ConflictError("Request ID already belongs to another request")
            quizzes = (
                await QuizRepository(session).list_for_job(job.id, for_update=True)
                if job.status == GenerationStatus.COMPLETED
                else []
            )
            return JobDetails(job, tuple(quizzes))

    async def retry(
        self,
        job_id: int,
        user_id: int,
        generator_type: GeneratorType | None = None,
        expected_retry_count: int | None = None,
    ) -> JobDetails:
        async with get_session_factory().begin() as session:
            job = await GenerationJobRepository(session).get_by_id(
                job_id, for_update=True
            )
            if job is None or job.user_id != user_id:
                raise NotFoundError("Generation job not found")
            if (
                expected_retry_count is not None
                and expected_retry_count > job.retry_count
            ):
                raise ConflictError("Generation retry counter does not match")
            quizzes = await QuizRepository(session).list_for_job(
                job.id, for_update=True
            )
            if job.status != GenerationStatus.FAILED or (
                expected_retry_count is not None
                and expected_retry_count < job.retry_count
            ):
                return JobDetails(
                    job,
                    tuple(quizzes) if job.status == GenerationStatus.COMPLETED else (),
                )
            if quizzes:
                raise ConflictError("Generation job already has saved results")
            job.generator_type = self._effective_generator(
                generator_type or job.generator_type
            )
            job.retry_count += 1
            job.status = GenerationStatus.PENDING
            job.stage = None
            job.progress = 0
            job.error_message = None
            job.started_at = None
            job.finished_at = None
            return JobDetails(job)

    async def status(self, job_id: int, user_id: int) -> JobDetails:
        async with get_session_factory()() as session:
            job = await GenerationJobRepository(session).get_by_id(job_id)
            if job is None or job.user_id != user_id:
                raise NotFoundError("Generation job not found")
            quizzes = (
                await QuizRepository(session).list_for_job(job_id)
                if job.status == GenerationStatus.COMPLETED
                else []
            )
            return JobDetails(job, tuple(quizzes))
