"""Single in-process worker consuming the persistent MySQL queue."""

import asyncio
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from backend.app.application.exceptions import (
    InsufficientGenerationMaterialsError,
    InvalidGeneratedPackageError,
    LLMGenerationError,
    NotFoundError,
    ValidationError,
)
from backend.app.application.jobs.state import STAGE_PROGRESS, complete, fail, now
from backend.app.application.services.generation_service import GenerationService
from backend.app.domain.enums import GenerationStage, GenerationStatus, GeneratorType
from backend.app.infrastructure.db.database import get_session_factory
from backend.app.infrastructure.db.models.catalog import GenerationJobORM
from backend.app.infrastructure.repositories.generation_job_repository import (
    GenerationJobRepository,
)
from backend.app.infrastructure.repositories.quiz_repository import QuizRepository
from backend.app.shared.logging_config import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: int
    attempt: int


def safe_error(error: Exception) -> str:
    if isinstance(error, LLMGenerationError):
        return error.message
    if isinstance(error, InsufficientGenerationMaterialsError):
        text = error.details.get("text_count")
        image = error.details.get("image_count")
        return (
            f"Insufficient unique materials: {text} text, {image} image; "
            "25 questions and both mechanics are required."
        )
    if isinstance(error, NotFoundError):
        return "Verified materials for this topic are unavailable."
    if isinstance(error, (InvalidGeneratedPackageError, ValidationError)):
        return "Materials or generated questions did not pass validation."
    return "Generation failed. Retry the job."


class GenerationWorker:
    def __init__(
        self, service: GenerationService, *, poll_interval: float = 0.5
    ) -> None:
        self.service = service
        self.poll_interval = poll_interval

    async def _reconcile_saved(
        self, job: GenerationJobORM, repository: QuizRepository
    ) -> bool:
        """I03 could persist a complete package before job lifecycle existed."""
        quizzes = await repository.list_for_job(job.id, for_update=True)
        if not quizzes:
            return False
        valid = {quiz.variant for quiz in quizzes} == {1, 2, 3, 4, 5}
        for quiz in quizzes:
            questions = await repository.list_questions(quiz.id)
            valid = valid and len(questions) == 5
            for question in questions:
                options = await repository.list_options(question.id)
                valid = (
                    valid
                    and len(options) == 4
                    and sum(o.is_correct for o in options) == 1
                )
                valid = valid and bool(await repository.list_sources(question.id))
        if valid:
            complete(job)
        else:
            fail(job, "Existing saved results are incomplete. Contact the editor.")
        return True

    async def recover_interrupted(self) -> None:
        # Exactly one worker process is supported. No other active run exists
        # when this method executes at startup or after a database failure.
        async with get_session_factory().begin() as session:
            for job in await GenerationJobRepository(session).running():
                if not await self._reconcile_saved(job, QuizRepository(session)):
                    fail(job, "Generation interrupted by restart. Retry the job.")

    async def claim(self) -> ClaimedJob | None:
        async with get_session_factory().begin() as session:
            job = await GenerationJobRepository(session).next_pending()
            if job is None:
                return None
            if await self._reconcile_saved(job, QuizRepository(session)):
                return None
            if job.generator_type == GeneratorType.LLM and self.service.llm is None:
                job.generator_type = GeneratorType.RULES
            job.status = GenerationStatus.RUNNING
            job.stage = GenerationStage.FETCHING_SOURCES
            job.progress = STAGE_PROGRESS[GenerationStage.FETCHING_SOURCES]
            job.started_at = now()
            job.finished_at = None
            job.error_message = None
            return ClaimedJob(job.id, job.retry_count)

    async def run_once(self) -> bool:
        claimed = await self.claim()
        if claimed is None:
            return False
        try:
            await self.service.generate(claimed.id, attempt=claimed.attempt)
        except Exception as error:
            # The service transaction has rolled back. Report failure in a new
            # transaction and avoid logging arbitrary external error text.
            logger.warning(
                "Generation failed", job_id=claimed.id, error_type=type(error).__name__
            )
            async with get_session_factory().begin() as session:
                job = await GenerationJobRepository(session).get_by_id(
                    claimed.id, for_update=True
                )
                if (
                    job is not None
                    and job.status == GenerationStatus.RUNNING
                    and job.retry_count == claimed.attempt
                ):
                    fail(job, safe_error(error))
        return True

    async def run(self) -> None:
        recovery_needed = True
        while True:
            try:
                if recovery_needed:
                    await self.recover_interrupted()
                    recovery_needed = False
                if await self.run_once():
                    continue
            except SQLAlchemyError:
                logger.warning("Generation queue database unavailable")
                recovery_needed = True
            await asyncio.sleep(self.poll_interval)
